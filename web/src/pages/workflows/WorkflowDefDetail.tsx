import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import { ArrowLeft, Pencil, Play, Sparkles, RotateCcw, Trash2 } from 'lucide-react'
import { TopBar } from '../../ui/TopBar'
import { Button } from '../../ui/Button'
import { Segmented } from '../../ui/Segmented'
import { Loading, LoadError, InlineLoadError } from '../../ui/ListScaffold'
import { QuietButton } from '../../ui/QuietButton'
import { TextLink } from '../../ui/TextLink'
import { HeaderActions, HeaderControl, HeaderSegmented } from '../../ui/HeaderActions'
import { Toggle } from '../../ui/Toggle'
import {
  buildArgs,
  declaredInputsSchema,
  missingRequired,
  schemaProps,
  seedArgs,
  SchemaField,
  SchemaFields,
} from '../tools/schema'
import { PageTitle } from '../../ui/PageTitle'
import {
  api,
  type WorkflowDef,
  type WorkflowNode,
  type WorkflowVersionRow,
  type WorkflowVersionOp,
  type WorkflowMaturity,
  type WorkflowLedgerRow,
  type WorkflowAutomation,
} from '../../lib/api'
import { notify } from '../../app/appSdk'
import { savedByWords } from './savedBy'

interface FlatNode { depth: number; kind: string; id: string; label: string; summary: string }

/** Flatten a spec tree for display, one row per node.
 *
 *  Rendered as an indented list rather than a graph: a workflow's shape IS a tree (the
 *  engine's own model), and a force-directed graph of six nodes communicates less than six
 *  indented lines. The label carries what a reader needs to identify the node; the summary
 *  carries the one config field that says what it DOES. */
function flatten(node: WorkflowNode, depth = 0, label = ''): FlatNode[] {
  const cfg = node.config ?? {}
  const summary =
    typeof cfg.prompt === 'string' ? cfg.prompt
      : typeof cfg.expr === 'string' ? cfg.expr
      : typeof cfg.provider === 'string' ? `provider: ${cfg.provider}`
      : typeof cfg.kind === 'string' ? `${cfg.kind} gate`
      : ''
  const out: FlatNode[] = [{
    depth,
    kind: node.kind,
    id: node.id ?? '',
    label,
    summary: typeof summary === 'string' ? summary.replace(/\s+/g, ' ').slice(0, 140) : '',
  }]
  for (const child of node.children ?? []) out.push(...flatten(child, depth + 1))
  if (node.body) out.push(...flatten(node.body, depth + 1, 'body'))
  for (const [caseLabel, caseNode] of Object.entries(node.cases ?? {})) {
    out.push(...flatten(caseNode, depth + 1, `case ${caseLabel}`))
  }
  if (node.default) out.push(...flatten(node.default, depth + 1, 'default'))
  return out
}

/** The maturity badge. Level and label come from the backend; the tone rises with it so a
 *  glance says "proven" vs "draft" — a check that has never rejected a bad run is not yet proven,
 *  and the badge is honest about that. */
function MaturityBadge({ maturity }: { maturity: WorkflowMaturity }) {
  const strong = maturity.level >= 2
  const tone = strong ? 'var(--color-primary)' : 'var(--color-on-surface-low)'
  return (
    <span
      data-type="caption" className="inline-flex shrink-0 items-center rounded-pill px-2 py-0.5"
      style={{ background: `color-mix(in srgb, ${tone} 14%, transparent)`, color: tone }}
      title={`Maturity L${maturity.level}: ${maturity.clean_runs} clean run${maturity.clean_runs === 1 ? '' : 's'}`
        + (maturity.evaluator_rejected ? ', gate has rejected a bad run' : ', gate not yet proven')}
    >
      {maturity.label} · L{maturity.level}
    </span>
  )
}

/** Which version of the workflow `name` an automation runs, in one line for its page: as the
 *  automation's own action, or as a step of the workflow `a.via` names. */
export function automationVersionLine(a: WorkflowAutomation, name: string): string {
  if (a.needs_grant.length > 0) return 'not allowed to run yet'
  const v = a.workflow_version
  if (!v) return ''
  if (a.via) {
    const step = v.steps.find((s) => s.workflow === name)
    if (!step) return `runs it as a step of “${a.via}”`
    if (step.problem) return step.problem
    const line = `runs v${step.runs} as a step of “${a.via}”`
    return step.newer ? `${line} · v${step.newer} waits for you on the automation` : line
  }
  if (v.problem) return v.problem
  if (v.follows) return `runs v${v.runs}, the workflow as it is`
  return v.newer ? `runs v${v.runs} · v${v.newer} waits for you on the automation` : `runs v${v.runs}`
}

/** One workflow definition — its tree, its declared inputs, its version history and run ledger,
 *  and a way to run, refine or edit it.
 *
 *  An honest view of what the workflow DOES plus the ability to supply inputs and start it. The
 *  editing itself is its own page (`WorkflowDefEditor`, reached by `onEdit`): a shipped template is
 *  read-only, so its Edit makes a copy, and a past version is restored by editing from it — the
 *  save makes it the newest version, which is the one a run executes. */
export function WorkflowDefDetail({ name, onBack, onStarted, onEdit, framed = 'page', onDelete, facts }: {
  name: string
  onBack: () => void
  onStarted: (runId: string) => void
  /** Open the editor: on the current definition, or — with a version — on that recorded version. */
  onEdit: (version?: number) => void
  /** Its own page (a header with Back, its name and its actions), or the Workflows list's side
   *  panel, whose header names it: its actions and its view switch then lead its body. */
  framed?: 'page' | 'panel'
  /** Delete it, asking first (the list's own delete); offered in the panel for your own definitions. */
  onDelete?: () => void
  /** What the list knows of it (its findings, freshness and surfacing), under the panel's actions. */
  facts?: ReactNode
}) {
  const [def, setDef] = useState<WorkflowDef | null>(null)
  const [loading, setLoading] = useState(true)
  // `unknown`, not `string`: a declared `boolean` holds a real boolean and a `number` a real
  // number, all the way from the control to the POST body. Typing this as `string` was the whole
  // defect — it made a free-text box the only control the form could render (#327).
  const [inputs, setInputs] = useState<Record<string, unknown>>({})
  const [starting, setStarting] = useState(false)
  const [tab, setTab] = useState<'steps' | 'versions' | 'ledger'>('steps')
  const [versions, setVersions] = useState<WorkflowVersionRow[]>([])
  const [maturity, setMaturity] = useState<WorkflowMaturity | null>(null)
  const [diffOps, setDiffOps] = useState<WorkflowVersionOp[] | null>(null)
  const [ledger, setLedger] = useState<WorkflowLedgerRow[] | null>(null)
  // #532 / #2940: the ledger read used to `.catch(() => setLedger([]))`, and the tab's empty branch
  // then rendered "This template has no recorded runs yet." — a claim about the server's records
  // made out of the fact that we could not reach them. `null` already means "not loaded", so the
  // rejection needs its own slot rather than a substitute value.
  const [ledgerErr, setLedgerErr] = useState<unknown>(null)
  // #532: the SECOND false-empty in this file, and the one the issue's line citation did not reach.
  // `versions` starts `[]` and cannot distinguish "no versions" from "we could not read them", so a
  // failed `workflowVersions` rendered "No version history yet." for a template with a dozen.
  const [versionsErr, setVersionsErr] = useState<unknown>(null)
  // The automations that run it, each with the version it runs: loaded with the Versions tab, and
  // `null` until then, so "none" is never said of a list nobody read.
  const [automations, setAutomations] = useState<WorkflowAutomation[] | null>(null)
  const [automationsErr, setAutomationsErr] = useState<unknown>(null)
  const [refining, setRefining] = useState(false)
  // Named for the census's in-flight vocabulary (`disabledReasonCensus`'s BUSY list): the
  // switch is only ever unavailable while its OWN write is in flight, which is the one class
  // that stays natively disabled rather than carrying a `disabledReason`.
  const [publishSaving, setPublishSaving] = useState(false)

  const loadVersions = useCallback(() => {
    setVersionsErr(null)
    api.workflowVersions(name)
      .then((v) => {
        setVersions(v.versions)
        setMaturity(v.maturity)
        // A typed-op diff of the two most recent versions — the shape the refiner proposes and
        // the user rolls back. Only meaningful once a second version exists.
        if (v.versions.length >= 2) {
          const [a, b] = [v.versions[v.versions.length - 2].version, v.versions[v.versions.length - 1].version]
          api.workflowVersionDiff(name, a, b).then((d) => setDiffOps(d.ops)).catch(() => setDiffOps(null))
        } else {
          setDiffOps(null)
        }
      })
      .catch((e) => { setVersionsErr(e); setVersions([]); setMaturity(null) })
  }, [name])

  useEffect(() => {
    let alive = true
    setLoading(true)
    api.workflowDef(name)
      .then((d) => {
        if (!alive) return
        setDef(d.definition)
        // Seeded from the declared defaults, so the form opens showing the values a run would
        // actually use. They were placeholders before — grey text that looks like an empty field,
        // which is why `apply: false` read as "nothing set" rather than "off".
        setInputs(seedArgs(declaredInputsSchema(d.definition.inputs)))
      })
      .catch(() => { if (alive) setDef(null) })
      .finally(() => { if (alive) setLoading(false) })
    loadVersions()
    return () => { alive = false }
  }, [name, loadVersions])

  // The Run Ledger tab is a per-run history read; load it lazily the first time it is opened.
  // `ledgerErr` gates the retry as well as the render: without it the effect would re-fire on every
  // re-render while `ledger` stayed null, hammering a failing endpoint.
  useEffect(() => {
    if (tab === 'ledger' && ledger === null && ledgerErr === null) {
      api.workflowLedger(name).then((l) => setLedger(l.runs)).catch(setLedgerErr)
    }
  }, [tab, ledger, ledgerErr, name])
  useEffect(() => {
    if (tab === 'versions' && automations === null && automationsErr === null) {
      api.workflowAutomations(name).then((a) => setAutomations(a.automations)).catch(setAutomationsErr)
    }
  }, [tab, automations, automationsErr, name])

  const rows = useMemo(() => (def ? flatten(def.root) : []), [def])
  // The declared inputs as the JSON Schema the shared renderer speaks. One schema drives all
  // three: which control renders, which values are required, and how they coerce on submit.
  const paramSchema = useMemo(() => declaredInputsSchema(def?.inputs), [def])
  const declared = useMemo(() => schemaProps(paramSchema), [paramSchema])
  const missing = useMemo(
    () => missingRequired(inputs, declared.required),
    [inputs, declared],
  )
  // Read with `=== true`, matching the backend's `is True`: an absent key is UNPUBLISHED, which
  // is what every template authored before A2A existed looks like.
  const published = def?.metadata?.a2a_published === true
  // Anything that is not the user's own (a shipped template, a pack's) is read-only here.
  const readOnly = !!def && def.source !== 'user'
  const handoffs = useMemo(
    () => (def?.metadata?.hands_off_to ?? []).filter((h) => (h?.target_def ?? '').trim()),
    [def],
  )

  const start = useCallback(async () => {
    // Coerced through the SAME schema that rendered the controls, so what is posted is what the
    // template declared: a `boolean` goes over the wire as `true`, not `"true"`, and an `array`
    // textarea is parsed before it leaves. `buildArgs` also drops the empty optionals the old
    // hand-rolled `value !== ''` loop dropped, so that behaviour is kept, not reimplemented.
    const { args, error } = buildArgs(paramSchema, inputs)
    if (error) { notify(error, 'error'); return }
    setStarting(true)
    try {
      const res = await api.startWorkflowRun({ name, inputs: args })
      onStarted(res.run_id)
    } catch (e) {
      notify(e instanceof Error ? e.message : 'Could not start the workflow', 'error')
    } finally {
      setStarting(false)
    }
  }, [inputs, name, onStarted, paramSchema])

  // "Refine now": fire the propose-only refiner over this template. It launches a run that
  // proposes a diff for review — it never edits the template — so we navigate to that run.
  const refine = useCallback(async () => {
    if (refining) return
    setRefining(true)
    try {
      const res = await api.refineWorkflow(name)
      if (res.run_id) onStarted(res.run_id)
      else notify('Refiner started')
    } catch (e) {
      notify(e instanceof Error ? e.message : 'Could not start the refiner', 'error')
    } finally {
      setRefining(false)
    }
  }, [name, onStarted, refining])

  // Publish/unpublish this template as an A2A skill.
  //
  // The optimistic flip is reverted on failure rather than left standing: this switch is the
  // user's only view of whether an external agent can reach this workflow, and a control that
  // shows "on" after the write failed is worse than one that lags, because it claims an exposure
  // decision that did not happen (or hides one that did).
  const togglePublish = useCallback(async (next: boolean) => {
    const previous = def?.metadata?.a2a_published === true
    setPublishSaving(true)
    setDef((d) => (d ? { ...d, metadata: { ...(d.metadata ?? {}), a2a_published: next } } : d))
    try {
      const res = await api.publishWorkflowToA2A(name, next)
      setDef((d) => (d ? { ...d, metadata: { ...(d.metadata ?? {}), a2a_published: res.a2a_published } } : d))
    } catch (e) {
      setDef((d) => (d ? { ...d, metadata: { ...(d.metadata ?? {}), a2a_published: previous } } : d))
      notify(e instanceof Error ? e.message : 'Could not change A2A publication', 'error')
    } finally {
      setPublishSaving(false)
    }
  }, [def, name])

  const content = (
    loading ? <Loading what="this workflow" /> : !def ? (
          <p data-type="body-s" className="text-on-surface-low">This definition could not be loaded.</p>
        ) : (
          <div className="mx-auto flex flex-col gap-l">
            {def.description && <p data-type="body-s" className="text-on-surface">{def.description}</p>}

            {tab === 'steps' && (
              <>
                {declared.props.length > 0 && (
                  <div className="flex flex-col gap-s">
                    <span data-type="title-m" className="text-on-surface">Inputs</span>
                    <SchemaFields
                      fields={declared.props}
                      required={declared.required}
                      values={inputs}
                      advancedFieldClassName="flex flex-col gap-s"
                      renderField={(key, schema, isRequired) => (
                        <SchemaField
                          name={key}
                          schema={schema}
                          required={isRequired}
                          value={inputs[key]}
                          onChange={(v) => setInputs((p) => ({ ...p, [key]: v }))}
                        />
                      )}
                    />
                  </div>
                )}

                <div className="flex items-start justify-between gap-m">
                  <div className="min-w-0">
                    <span data-type="title-m" className="text-on-surface">Publish to A2A</span>
                    <p data-type="caption" className="text-on-surface-low">
                      {published
                        ? 'External agents with an A2A token can see and start it.'
                        : 'Off: external agents can\'t see or start it.'}
                    </p>
                  </div>
                  {/* The accessible name states the TEMPLATE, not just the action: the switch's
                      name is read out of context in a screen-reader's forms list, where four
                      "Publish to A2A" switches would be indistinguishable. */}
                  <Toggle
                    on={published}
                    onChange={togglePublish}
                    disabled={publishSaving}
                    label={`Publish ${name} to A2A`}
                  />
                </div>

                <div className="flex flex-col gap-xs">
                  <span data-type="title-m" className="text-on-surface">Steps</span>
                  {rows.map((r, i) => (
                    <div
                      key={`${r.depth}-${r.id || r.kind}-${i}`}
                      className="flex items-baseline gap-m py-2xs"
                      style={{ paddingLeft: `calc(${r.depth} * 1rem)` }}
                    >
                      <span data-type="caption" className="shrink-0 font-mono text-on-surface-low">{r.kind}</span>
                      <div className="min-w-0 flex-1">
                        {r.id && <span data-type="body-s" className="text-on-surface">{r.id}</span>}
                        {r.label && <span data-type="caption" className="ml-s text-on-surface-low">{r.label}</span>}
                        {r.summary && <div data-type="caption" className="truncate text-on-surface-low">{r.summary}</div>}
                      </div>
                    </div>
                  ))}
                </div>

                {handoffs.length > 0 && (
                  <div className="flex flex-col gap-xs">
                    <span data-type="title-m" className="text-on-surface">Hands off to</span>
                    {handoffs.map((h) => (
                      <div key={h.target_def} className="flex items-baseline gap-m py-2xs">
                        <span data-type="body-s" className="shrink-0 text-on-surface">{h.target_def}</span>
                        <div className="min-w-0 flex-1">
                          {h.condition && <span data-type="caption" className="text-on-surface-low">{h.condition}</span>}
                          {!!h.context_fields?.length && (
                            <div data-type="caption" className="text-on-surface-low">
                              carries {h.context_fields.join(', ')}
                            </div>
                          )}
                        </div>
                        {h.requires_user_request && (
                          <span data-type="caption" className="shrink-0 text-on-surface-low">only on request</span>
                        )}
                      </div>
                    ))}
                  </div>
                )}

                {def.metadata?.requirements && Object.keys(def.metadata.requirements).length > 0 && (
                  <div className="flex flex-col gap-xs">
                    <span data-type="title-m" className="text-on-surface">Requires</span>
                    {Object.entries(def.metadata.requirements).map(([group, items]) => (
                      <span key={group} data-type="caption" className="text-on-surface-low">
                        {group}: {items.join(', ')}
                      </span>
                    ))}
                  </div>
                )}
              </>
            )}

            {tab === 'versions' && (
              <div className="flex flex-col gap-l">
                <div className="flex flex-col gap-xs">
                  <span data-type="title-m" className="text-on-surface">Versions</span>
                  {/* Issue 532 — error BEFORE empty: a rejection leaves `versions` at `[]`, so the
                      empty test below is also true on failure and would win if it came first.
                      Spelled out rather than hash-prefixed because `tokenLint`'s comment skip is
                      line-based over `//` / `*` / `/*` and a JSX `{/*` opener matches none of them,
                      so a three-digit issue number written with a hash reads as a hex colour on ANY
                      line of a JSX comment. The file's other two citations sit on `//` lines, which
                      the skip does cover, so they keep the hash form. */}
                  {versionsErr !== null ? (
                    <InlineLoadError what="version history" error={versionsErr} onRetry={loadVersions} />
                  ) : versions.length === 0 ? (
                    <p data-type="caption" className="text-on-surface-low">No versions yet.</p>
                  ) : (
                    [...versions].reverse().map((v) => (
                      <div key={v.version} className="flex items-baseline gap-m py-2xs">
                        <span data-type="body-s" className="shrink-0 font-mono text-on-surface">v{v.version}</span>
                        <div className="min-w-0 flex-1">
                          <span data-type="caption" className="text-on-surface-low">{savedByWords(v.saved_by)}</span>
                          {v.created_at && <span data-type="caption" className="ml-s text-on-surface-low">{v.created_at}</span>}
                        </div>
                        {/* "current" is the definition's own version — the one a run executes. A
                            restore opens the editor on that version, and its save becomes the
                            newest version; the history itself is never rewritten. */}
                        {v.version === def.version ? (
                          <span data-type="caption" className="shrink-0 text-on-surface-low">current</span>
                        ) : (
                          <QuietButton onClick={() => onEdit(v.version)} title={`Open v${v.version} in the editor; saving it makes it the current version`}>
                            <RotateCcw size={12} /> Restore
                          </QuietButton>
                        )}
                      </div>
                    ))
                  )}
                </div>

                {/* What each automation of it runs: the version its owner allowed, or a newer one
                    she saved here in the editor. A newer version anything else saved waits for her
                    Use vN on the automation itself. */}
                <div className="flex flex-col gap-xs">
                  <span data-type="title-m" className="text-on-surface">Automations</span>
                  {automationsErr !== null ? (
                    <InlineLoadError what="the automations that run it" error={automationsErr} onRetry={() => setAutomationsErr(null)} />
                  ) : automations === null ? (
                    <Loading what="the automations that run it" />
                  ) : automations.length === 0 ? (
                    <p data-type="caption" className="text-on-surface-low">No automation runs this workflow.</p>
                  ) : (
                    automations.map((a) => (
                      <div key={a.id} className="flex items-baseline gap-m py-2xs">
                        <TextLink href={a.status_url} ink="emphasis" size="sm" className="min-w-0 truncate">{a.name}</TextLink>
                        <span data-type="caption" className="min-w-0 flex-1 text-on-surface-low">{automationVersionLine(a, name)}</span>
                      </div>
                    ))
                  )}
                </div>

                {diffOps && diffOps.length > 0 && (
                  <div className="flex flex-col gap-xs">
                    <span data-type="title-m" className="text-on-surface">Latest change</span>
                    {diffOps.map((op, i) => (
                      <div key={`${op.op}-${op.node_id ?? ''}-${i}`} className="flex items-baseline gap-m py-2xs">
                        <span data-type="caption" className="shrink-0 font-mono text-on-surface-low">{op.op}</span>
                        <div data-type="body-s" className="min-w-0 flex-1 text-on-surface">
                          {op.node_id}
                          {op.fields?.length ? <span className="text-on-surface-low"> — {op.fields.join(', ')}</span> : null}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}

            {tab === 'ledger' && (
              // No title of its own: the view switch above names it.
              <div className="flex flex-col gap-xs">
                {ledgerErr !== null ? (
                  <LoadError what="run ledger" error={ledgerErr} onRetry={() => setLedgerErr(null)} />
                ) : ledger === null ? (
                  <Loading what="the run ledger" />
                ) : ledger.length === 0 ? (
                  <p data-type="caption" className="text-on-surface-low">No runs yet.</p>
                ) : (
                  ledger.map((run) => (
                    <div key={run.run_id} className="flex items-baseline gap-m py-2xs">
                      <span data-type="caption" className="shrink-0 font-mono text-on-surface-low">{run.run_id}</span>
                      <div className="min-w-0 flex-1">
                        <span data-type="body-s" className="text-on-surface">{run.status}</span>
                        <span data-type="caption" className="ml-s text-on-surface-low">v{run.spec_version}</span>
                      </div>
                      <span data-type="caption" className="shrink-0 text-on-surface-low">
                        {run.totals?.steps_completed ?? 0} done
                        {run.totals?.steps_failed ? `, ${run.totals.steps_failed} failed` : ''}
                      </span>
                    </div>
                  ))
                )}
              </div>
            )}
          </div>
        )
  )
  const pickView = (k: string) => setTab(k as 'steps' | 'versions' | 'ledger')
  const VIEWS = [{ key: 'steps', label: 'Steps' }, { key: 'versions', label: 'Versions' }, { key: 'ledger', label: 'Run Ledger' }]

  if (framed === 'panel') {
    // The Workflows list's side panel: its header names the definition, so its actions (Run first,
    // as the page's primary) and its view switch lead the body, with what the page's title row says.
    return (
      <div className="flex flex-col gap-l">
        {def && (
          <div className="flex flex-col gap-s">
            <div className="flex flex-wrap items-center gap-s">
              <Button size="sm" variant="primary" onClick={() => void start()} loading={starting}
                disabled={missing.length > 0} disabledReason={missing.length ? `Fill in: ${missing.join(', ')}` : undefined}>
                <Play size={14} aria-hidden="true" /> Run
              </Button>
              <Button size="sm" variant="secondary" onClick={() => onEdit()}>
                <Pencil size={14} aria-hidden="true" /> {readOnly ? 'Edit a copy' : 'Edit'}
              </Button>
              <Button size="sm" variant="ghost" onClick={() => void refine()} disabled={refining} disabledReason="A refinement is already in flight">
                <Sparkles size={14} aria-hidden="true" /> {refining ? 'Refining…' : 'Refine now'}
              </Button>
              {onDelete && (
                <Button size="sm" variant="ghost" onClick={onDelete} ariaLabel={`Delete ${name}`}>
                  <Trash2 size={14} aria-hidden="true" className="text-danger" /> Delete
                </Button>
              )}
              {def.source === 'bundled' && <span data-type="caption" className="text-on-surface-low">bundled</span>}
              {maturity && <MaturityBadge maturity={maturity} />}
            </div>
            {facts}
            <Segmented ariaLabel="Definition view" value={tab} onChange={pickView} options={VIEWS} size="sm" />
          </div>
        )}
        {content}
      </div>
    )
  }

  return (
    <div className="flex h-full flex-col">
      <TopBar
        keepCornerPadding
        left={<div className="flex min-w-0 items-center gap-m">
          <QuietButton onClick={onBack} title="Back to workflows"><ArrowLeft size={13} /> Workflows</QuietButton>
          <PageTitle className="truncate">{name}</PageTitle>
          {def?.source === 'bundled' && <span data-type="caption" className="shrink-0 text-on-surface-low">bundled</span>}
          {maturity && <MaturityBadge maturity={maturity} />}
        </div>}
        right={def ? (
          <HeaderActions>
            {/* The definition's view switch is the page's, so it sits in the header with its actions. */}
            <HeaderSegmented ariaLabel="Definition view" value={tab} onChange={pickView} options={VIEWS} />
            {/* 🪤 Same shape OutboxPanel had: `refine` opens with `if (refining) return`, so a second
                click through the whole refine round-trip was a silent no-op while the button stayed
                lit — and it sits beside the Run control, which DOES carry `disabled`, so the two
                halves of one header row disagreed about what "in flight" looks like. */}
            <HeaderControl icon={Sparkles} label={refining ? 'Refining…' : 'Refine now'} onClick={refine}
              title="Propose an improvement to this template from its run history"
              disabled={refining} disabledReason="A refinement is already in flight" />
            {/* A shipped template is read-only: its edit is saved as a copy under the user's own
                name, and the label says so before the click rather than after it. */}
            <HeaderControl icon={Pencil} label={readOnly ? 'Edit a copy' : 'Edit'} onClick={() => onEdit()}
              title={readOnly ? `Make your own copy of ${name} and edit it` : `Edit ${name}`} />
            {/* Off while a required input is blank, and it SAYS which one. Before this the
                button stayed lit through a blank required field and through a mistyped one: the
                run was refused by the service, so the only feedback was a toast after the
                round-trip. `missingRequired` is the same emptiness rule the tool inspector and
                the app config form use — a legitimate `false` or `0` is present, not missing. */}
            <HeaderControl icon={Play} label={starting ? 'Starting…' : 'Run'} variant="primary" priority="primary" onClick={start}
              disabled={starting || missing.length > 0}
              disabledReason={missing.length ? `Fill in: ${missing.join(', ')}` : undefined} />
          </HeaderActions>
        ) : undefined}
      />
      <div className="min-h-0 flex-1 overflow-y-auto p-l">
        {content}
      </div>
    </div>
  )
}
