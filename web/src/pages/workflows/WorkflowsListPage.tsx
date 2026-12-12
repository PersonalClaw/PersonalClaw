import { useCallback, useMemo } from 'react'
import { ExternalLink, Search, Sparkles, Workflow } from 'lucide-react'
import { TopBar } from '../../ui/TopBar'
import { EmptyState, ListRow, Loading, LoadError } from '../../ui/ListScaffold'
import { WindowedList } from '../../ui/WindowedList'
import { ListStatus } from '../../ui/ListControls'
import { HeaderSearch } from '../../ui/HeaderSearch'
import { HeaderActions, HeaderControl, HeaderSegmented } from '../../ui/HeaderActions'
import { Button } from '../../ui/Button'
import { ListBesideDetail, type CapabilityDetail } from '../../ui/ListBesideDetail'
import { PresetEmptyState } from '../../ui/PresetEmptyState'
import { api, ApiError, type WorkflowDef, type WorkflowSurfacingFinding, type WorkflowSurfacingRow } from '../../lib/api'
import { useQueryParam, type RouteProps } from '../../app/useQueryState'
import { useQuery, invalidateKeys } from '../../lib/data'
import { refreshKinds, useChatSocket, type WsMessage } from '../../lib/useChatSocket'
import { confirmDelete, promptForm, promptInput } from '../../ui/dialog'
import { notify } from '../../app/appSdk'
import { fmtElapsed, runLook } from './workflowMeta'
import { attentionLine, stoppedAtBudget } from './attentionMeta'
import { chatRunMark } from './chatRunMark'
import { coerceInputs, inputFields, intentInput, startsWithoutInput } from './templateStart'
import { preflightRemediations } from './preflightRemediation'
import { suggestTemplate } from './templateSuggest'
import { workflowPresets } from './workflowPresets'
import { findingsByDef, needsAttention } from './surfacingMeta'
import { WorkflowDefDetail } from './WorkflowDefDetail'
import { WorkflowDefFacts } from './WorkflowDefFacts'
import { WorkflowRunPanel } from './WorkflowRunPanel'
import { PageTitle } from '../../ui/PageTitle'
import { DiscoverTip } from '../discover/DiscoverTip'

const TABS = [
  { key: 'runs', label: 'Runs' },
  { key: 'defs', label: 'Definitions' },
]

/** Workflows — the list surface.
 *
 *  Runs are the DEFAULT tab, not definitions: a user coming here is far more often asking
 *  "what is happening / what needs me" than "what templates exist". Runs needing input sort
 *  to the top for the same reason — that is the only row they can act on.
 *
 *  A row opens its run or its definition in the side panel beside the list (`?open=`), and each
 *  row is one line: its mark, its name and one fact.
 *
 *  Toolbar state is URL-backed so a filtered view is shareable, matching the other entity
 *  pages. */
export function WorkflowsListPage({ navigate, query: routeQuery, setQuery }: RouteProps) {
  const [tab, setTab] = useQueryParam(routeQuery, setQuery, 'tab', 'runs', { replace: true })
  const [q, setQ] = useQueryParam(routeQuery, setQuery, 'q', '', { replace: true })

  // ── Three reads through the ONE data layer ──────────────────────────────────────────────────
  //
  // This page hand-rolled its own fetch-and-cache: four `useState`s, a `Promise.all` in a
  // `useCallback`, a mount effect, and its own `loading` flag. It therefore had NO cache at all —
  // every visit to `#/workflows` paid a cold three-request load and flashed a skeleton, while the
  // rest of the app read through a shared cache. That is the other half of the change's "two caches
  // over one endpoint": one surface with a cache and one without, over the same collections,
  // disagreeing about what is current. It was never a `useCachedData` call site, so no census of
  // that helper could see it.
  //
  // The per-read error split is PRESERVED, deliberately: a definitions failure must not be
  // announced on the Runs tab. Three keys means three independent `error`s, which is what the old
  // hand-rolled pair of `useState`s was emulating.
  const { data: defsData, error: defsErr, loading: defsLoading, stale: defsStale } =
    useQuery('workflows:defs', () => api.workflowDefs().then((d) => d.defs))
  const { data: runsData, error: runsErr, loading: runsLoading, stale: runsStale } =
    useQuery('workflows:runs', () => api.workflowRuns({ limit: 100 }).then((r) => r.runs))
  // The surfacing read keeps its fallback on purpose (see the note above): it is a freshness
  // column, and a plain startable list is a better answer than an error for it.
  const surfacingQ = useQuery('workflows:surfacing', () => api.workflowSurfacing()
    .catch(() => ({ defs: [] as WorkflowSurfacingRow[], total: 0, findings: [] as WorkflowSurfacingFinding[] })))

  const defs = defsData ?? []
  const runs = runsData ?? []
  const findings = surfacingQ.data?.findings ?? []
  const surfacing = useMemo(
    () => Object.fromEntries((surfacingQ.data?.defs ?? []).map((row) => [row.name, row])),
    [surfacingQ.data],
  ) as Record<string, WorkflowSurfacingRow>
  // `loading` is the layer's: nothing cached for the tab's own read yet. Not `revalidating` — a
  // revalidation over rows already on screen must not flash this page back to a skeleton.
  const loading = tab === 'defs' ? defsLoading : runsLoading
  // The tab's rows are cached and past their window. `workflows` is a LIVE namespace, so this
  // fires on a revisit more than a second or two old — which is honest: a run list ages fast.
  const stale = tab === 'defs' ? defsStale : runsStale

  const load = useCallback(() => {
    // Bust all three keys rather than calling three `refresh()`es: the layer then re-reads them
    // for every mounted reader, so the run-detail panel beside this list moves too.
    invalidateKeys('workflows:', true)
  }, [])

  // A run starting, changing status or ending reaches the socket as the gateway's listing hint
  // (`refresh` naming `workflow_runs`, `workflows/watchdog`), so the Runs tab follows it while it
  // is open. It was read once: a run that finished still read "running" here until a reload. The
  // socket coming back re-reads everything: what changed while it was down sent no hint it heard.
  useChatSocket((m: WsMessage) => {
    if (refreshKinds(m).includes('workflow_runs')) invalidateKeys('workflows:runs')
  }, load)

  const filteredRuns = useMemo(() => {
    const needle = q.trim().toLowerCase()
    const matched = needle
      ? runs.filter((r) => `${r.workflow_name}\n${r.id}\n${r.status}`.toLowerCase().includes(needle))
      : runs
    // needs_input first: it is the only status a user can act on. Everything else keeps the
    // server's newest-first order.
    const rank = (s: string) => (s === 'needs_input' ? 0 : s === 'running' || s === 'paused' ? 1 : 2)
    return [...matched].sort((a, b) => rank(a.status) - rank(b.status))
  }, [runs, q])

  const byDef = useMemo(() => findingsByDef(findings), [findings])

  // The Runs empty state's on-ramp cards. Derived from the LOADED definitions, not from
  // a frozen list, so a card can never offer a template this install does not ship — and so the
  // grid is empty on an install with no bundled templates, which the render branches on.
  const presets = useMemo(() => workflowPresets(defs), [defs])

  const filteredDefs = useMemo(() => {
    const needle = q.trim().toLowerCase()
    const matched = needle
      ? defs.filter((d) => `${d.name}\n${d.description}\n${d.tags.join(' ')}`.toLowerCase().includes(needle))
      : defs
    // Overdue-and-broken first, matching the backend's own overdue-first order (`sort_key`) — a
    // template that needs attention below thirty that do not is one nobody sees. Ties keep the
    // server's name order rather than being re-sorted here.
    const rank = (name: string) =>
      needsAttention(surfacing[name] ?? { overdue: false }, (byDef[name] ?? []).length) ? 0 : 1
    return [...matched].sort((a, b) => rank(a.name) - rank(b.name))
  }, [defs, q, surfacing, byDef])

  const start = useCallback(async (name: string, intent = '') => {
    // Every bundled template declares a required input, and starting with none is refused by the
    // engine (`WF_RUN_MISSING_INPUTS`) — so before this, every shipped template was unstartable
    // from the UI. Fetch the definition, ask for what it declares, then start.
    //
    // `intent` is what the user already typed into "Start from template". It opens in the input
    // the template takes its job in (`intentInput`): the form used to open with that field empty,
    // so the question had to be typed a second time.
    let def: WorkflowDef | null = null
    try {
      def = (await api.workflowDef(name)).definition
    } catch {
      // A definition that cannot be read still gets a start attempt: the engine's own error is
      // more informative than one this page could invent, and a transient read failure should not
      // block a run the user asked for.
    }

    let inputs: Record<string, unknown> | undefined
    const into = def && intent ? intentInput(def.inputs) : ''
    // A template with nothing required still shows the form when it has somewhere to put the
    // intent, so what was typed is on screen before it runs rather than started with unseen.
    if (def && (!startsWithoutInput(def.inputs) || into)) {
      const fields = inputFields(def.inputs).map((f) => (f.name === into ? { ...f, initial: intent } : f))
      const example = def.metadata?.steering_examples?.find((e) => e.event === 'kickoff')
      const answers = await promptForm({
        title: `Run ${name}`,
        // The template's own kickoff example, shown as the body: it is a concrete instance of
        // what this workflow is for, which is far more use than the description at the moment of
        // filling the form in.
        body: example?.description ? `For example: ${example.description}` : def.description,
        fields,
        confirmLabel: 'Run',
      })
      if (answers === null) return  // cancelled
      inputs = coerceInputs(answers, def.inputs)
    }

    try {
      const res = await api.startWorkflowRun(inputs ? { name, inputs } : { name })
      navigate(`workflows/runs/${res.run_id}`)
    } catch (e) {
      // A preflight refusal is the common case and it is ACTIONABLE (missing credential, no
      // model) — surfacing the message is the whole point of failing at start.
      //
      // 🔑 The message is only the DIAGNOSIS. Each finding also carries a `remediation` naming
      // where to fix it ("select a model for background in Settings → Models, or change the
      // node's model_tier"), and that half reached no surface until `ApiError` began carrying
      // `detail` — so a user learned that no model resolves and not that Settings → Models is
      // the answer, though the server had said so. Appended rather than substituted: which
      // requirement is unmet is what makes the instruction make sense.
      const base = e instanceof Error ? e.message : 'Could not start the workflow'
      const fixes = preflightRemediations(e instanceof ApiError ? e.detail : undefined)
      notify(fixes.length ? `${base} — ${fixes.join('; ')}` : base, 'error')
    }
  }, [navigate])

  // "Start from template": a user who knows what they want to
  // DO ("fix a bug", "research a topic") should not have to already know that a coding job is
  // called `code-project` and a research one `deep-research`. Ask for the intent in
  // plain language, resolve it to a shipped template through the same alias table the cockpit
  // uses, then fall into the ordinary `start` flow for that template's inputs. Falls back to
  // the browse list — never a wrong workflow — when nothing matches, because starting a run the
  // user did not choose is worse than starting none.
  const startFromTemplate = useCallback(async () => {
    const intent = await promptInput({
      title: 'Start from template',
      label: 'What do you want to do?',
      placeholder: 'e.g. fix the login bug, or research vector databases',
      required: true,
      // Not "Save" (the dialog default) — nothing is saved, and not "Run" either, because this
      // step only RESOLVES the intent to a template and the next dialog still asks for its
      // inputs. `promptForm` below already labels its own button "Run"; this one is the step
      // before it.
      confirmLabel: 'Continue',
    })
    if (!intent) return
    const template = suggestTemplate(intent, defs.map((d) => d.name))
    if (!template) {
      // No confident match. Filtering the list by the intent is more honest than guessing a
      // template — it puts the user one glance from choosing, without starting the wrong thing.
      setTab('defs')
      setQ(intent)
      notify('No single template matched — showing the closest ones to pick from.')
      return
    }
    await start(template, intent)
  }, [defs, setTab, setQ, start])

  const remove = useCallback(async (name: string) => {
    const ok = await confirmDelete('workflow definition', name, {
      body: 'Existing runs keep their own copy of the spec and are unaffected.',
    })
    if (!ok) return false
    try {
      await api.deleteWorkflowDef(name)
      load()
      return true
    } catch (e) {
      notify(e instanceof Error ? e.message : 'Could not delete the definition', 'error')
      return false
    }
  }, [load])

  const removeRun = useCallback(async (id: string) => {
    try {
      await api.deleteWorkflowRun(id)
      setQuery({ open: null })
      load()
    } catch (e) {
      // The 409 ("cancel it before deleting") is the informative case — a run the user thought
      // was finished is still moving, and that is worth reading.
      notify(e instanceof Error ? e.message : 'Could not delete the run', 'error')
    }
  }, [load, setQuery])

  const needingInput = runs.filter((r) => r.status === 'needs_input').length

  // ── The side panel: `?open=def:<name>` or `?open=run:<id>` ─────────────────────────────────────
  //
  // A row opens its definition or its run beside the list, in the address, so Back closes it and a
  // copied link opens it. Each one's page stays where it was (`#/workflows/defs/<name>`,
  // `#/workflows/runs/<id>`): Edit and Open run go there.
  const open = routeQuery.open ?? ''
  const close = () => setQuery({ open: null })
  const openDef = open.startsWith('def:') ? open.slice(4) : ''
  const openRunId = open.startsWith('run:') ? open.slice(4) : ''
  const openRun = openRunId ? runs.find((r) => r.id === openRunId) : undefined
  const ownDef = (name: string) => defs.some((d) => d.name === name && d.source !== 'bundled')
  const detail: CapabilityDetail | null = openDef ? {
    id: open, title: openDef, icon: <Workflow size={18} aria-hidden="true" />, onClose: close,
    body: (
      <WorkflowDefDetail framed="panel" name={openDef} onBack={close}
        onStarted={(runId) => navigate(`workflows/runs/${runId}`)}
        onEdit={(version) => navigate(`workflows/defs/${encodeURIComponent(openDef)}/edit${version ? `?from=${version}` : ''}`)}
        onDelete={ownDef(openDef) ? () => { void remove(openDef).then((gone) => { if (gone) close() }) } : undefined}
        facts={<WorkflowDefFacts row={surfacing[openDef]} findings={byDef[openDef] ?? []} />} />
    ),
  } : openRunId && !runsLoading ? {
    id: open, title: openRun?.workflow_name ?? `Run ${openRunId}`, onClose: close,
    body: openRun
      ? <WorkflowRunPanel run={openRun} onOpen={() => navigate(`workflows/runs/${openRun.id}`)}
        onOpenRun={(id) => navigate(`workflows/runs/${id}`)} onDelete={() => { void removeRun(openRun.id) }} />
      : (
        // Older than the list's newest 100, or gone: its page says which.
        <div className="flex flex-col gap-m">
          <p data-type="body-s" className="text-on-surface-low">Not in the latest runs.</p>
          <div><Button size="sm" variant="secondary" onClick={() => navigate(`workflows/runs/${openRunId}`)}><ExternalLink size={14} aria-hidden="true" /> Open run</Button></div>
        </div>
      ),
  } : null

  return (
    <ListBesideDetail noun="workflows" panelKey="workflows" detail={detail} expandable header={
      <TopBar
        left={<div className="flex min-w-0 items-center gap-m">
          {/* NOT `shrink-0`: that opted the title out of the slot's truncation and it ran 56px
              under the control row at 390px. The "waiting on you" badge keeps its own
              `shrink-0`, so the title is what yields — which is the right order anyway. */}
          <PageTitle>Workflows</PageTitle>
          {needingInput > 0 && (
            <span data-type="caption" className="shrink-0 text-warning">{needingInput} waiting on you</span>
          )}
        </div>}
        // Every page-level control in the header, in its one order: the search, the view switch, the
        // primary action last. The search sheds with the row (a narrower field, then a button that
        // opens it), so it no longer competes with the view switch for the header's width.
        right={<HeaderActions>
          <HeaderSearch value={q} onChange={setQ} placeholder="Search runs and definitions" label="Search workflows" />
          <HeaderSegmented options={TABS} value={tab} onChange={setTab} ariaLabel="Workflows view" />
          <HeaderControl icon={Sparkles} label="Start from template" variant="primary" priority="primary"
            onClick={startFromTemplate} hint="Describe what you want to do; we'll pick the template" />
        </HeaderActions>}
      />
    }>
      <ListStatus results={{ count: tab === 'defs' ? filteredDefs.length : filteredRuns.length, noun: tab === 'defs' ? 'definitions' : 'runs', active: !!q.trim() }}
        stale={stale} />
      <div className="p-l">
        {loading ? <Loading what="workflows" /> : tab === 'defs' ? (
          defsErr ? (
            <LoadError what="workflow definitions" error={defsErr} onRetry={load} />
          ) : filteredDefs.length === 0 ? (
            // The action is on the genuinely-empty branch only. A search that matched nothing
            // gets the fact and nothing else: offering "Start from template" to someone who
            // mistyped a filter answers a question they did not ask, and the header already
            // carries that control for when they do.
            q ? (
              <EmptyState icon={Search} title="No matching definitions" hint="Try a different search." />
            ) : (
              <EmptyState
                icon={Workflow}
                title="No workflow definitions yet"
                hint="A workflow is a repeatable plan an agent runs step by step. Start from a template and describe what you want, or ask in chat to author one."
                action={{ label: 'Start from template', onClick: startFromTemplate, icon: Sparkles }}
                footer={<DiscoverTip here="workflows" />}
              />
            )
          ) : (
            <div className="flex flex-col gap-xs">
              {/* Rows are keyed by source AND name. A name is unique per PROVIDER, not across
                  them, and an install that already carries a user def shadowing a bundled one
                  (possible before issue 764 closed that off at the save path) lists both — which
                  under a name-only key is a duplicate-key collision, so React reconciles two
                  distinct rows as one and the delete button can act on the wrong record. New
                  shadows are refused now; the ones already on disk still have to render, and be
                  deletable, or they would be stranded. */}
              {filteredDefs.map((d) => {
                // One fact under its name: its finding when it has one ("no channel can reach this
                // def" matters more than what it is for), else what it is for. The rest is its panel's.
                const finding = (byDef[d.name] ?? [])[0]
                return (
                  <ListRow key={`${d.source}:${d.name}`} onClick={() => setQuery({ open: `def:${d.name}` })} label={d.name}
                    selected={open === `def:${d.name}`}>
                    <div className="flex min-w-0 flex-1 items-center gap-m">
                      <Workflow size={15} className="shrink-0 text-on-surface-low" />
                      <div className="min-w-0 flex-1">
                        <div data-type="body-m" className="truncate text-on-surface">{d.name}</div>
                        {finding
                          ? <div data-type="caption" className="truncate text-warning">{finding.detail}</div>
                          : d.description ? <div data-type="caption" className="truncate text-on-surface-low">{d.description}</div> : null}
                      </div>
                    </div>
                  </ListRow>
                )
              })}
            </div>
          )
        ) : runsErr ? (
          <LoadError what="workflow runs" error={runsErr} onRetry={load} />
        ) : filteredRuns.length === 0 ? (
          q ? (
            <EmptyState icon={Search} title="No matching runs" hint="Try a different search." />
          ) : presets.length > 0 ? (
            // GENUINELY EMPTY, and this is the tab a newcomer lands on — Runs is the default.
            // The previous single CTA went to the Definitions LIST, so the first thing they met
            // was twenty-odd machine names: a signpost to the ontology rather than a way in.
            // The cards seed the SAME start flow (`start(name)` → the template's own input
            // dialog); nothing about it changes, and the browse path is repeated in the footer.
            <PresetEmptyState
              title="No workflow runs yet"
              hint="A run is one execution of a workflow — every step, its output, and where it stopped. Pick a starting point and the next screen asks for what it needs."
              presets={presets}
              onPick={(template) => { void start(template) }}
              footer={<>
                <Button variant="ghost" size="sm" onClick={() => setTab('defs')}>
                  <Workflow size={15} /> Browse all definitions
                </Button>
                <DiscoverTip here="workflows" />
              </>}
            />
          ) : (
            // No bundled templates on this install, so there is nothing to offer as a card.
            // The older empty state, kept verbatim: a preset grid with nothing in it would be
            // worse than the fact plus the browse path.
            <EmptyState
              icon={Workflow}
              title="No workflow runs yet"
              hint="A run is one execution of a workflow — every step, its output, and where it stopped. Pick a definition to start your first."
              action={{ label: 'Browse definitions', onClick: () => setTab('defs'), icon: Workflow }}
              footer={<DiscoverTip here="workflows" />}
            />
          )
        ) : (
          // The run ledger is the list that grows on its own — every workflow
          // execution adds a row and nothing removes one. The client asks for 100 today
          // (`api.workflowRuns({ limit: 100 })`, and the handler caps there too), so the
          // window engages on a full first page rather than waiting for a cap change.
          <WindowedList
            items={filteredRuns}
            rowKey={(r) => r.id}
            // VARIABLE: `ListRow`'s padding rides `--space-scale`. This is the most nearly
            // uniform of the five (both text lines are `truncate`), but "nearly" is not a
            // constraint worth declaring — measured 34-76px on the sibling knowledge list.
            rowHeights="variable"
            estimateRowHeight={64}
            gap={4}
            noun="runs"
            findHint="use the Search runs and definitions field above."
            className="flex flex-col gap-xs"
          >
            {(r) => {
              const look = runLook(r.status, r.held, stoppedAtBudget(r.status, r.attention))
              const Icon = look.icon
              const elapsed = fmtElapsed(r.elapsed_seconds)
              // A chat's own run (a batch, or a Temporary or Incognito chat's) says whose it is, in
              // place of how long it ran: under a machine name, nothing else would say so.
              const mark = chatRunMark(r.chat)
              // One fact under its name: what it waits on you for, else its state and whose it is or
              // how long it ran. Its error, id and Delete are its panel's.
              const waits = r.status === 'needs_input'
              // index=0 while windowed — see ui/WindowedList's ctx.windowed doc.
              return (
                <ListRow key={r.id} onClick={() => setQuery({ open: `run:${r.id}` })} label={`${r.workflow_name} — run ${r.id}`}
                  selected={open === `run:${r.id}`}>
                  <div className="flex min-w-0 flex-1 items-center gap-m">
                    <Icon size={15} className={`shrink-0 ${look.tone}${look.spin ? ' animate-spin' : ''}`} />
                    <div className="min-w-0 flex-1">
                      <div data-type="body-m" className="truncate text-on-surface">{r.workflow_name}</div>
                      <div data-type="caption" className={`truncate ${waits ? 'text-on-surface' : 'text-on-surface-low'}`}>
                        {waits ? attentionLine(r.attention) : <>
                          {look.label}
                          {mark ? <> · <span title={mark.hint}>{mark.label}</span></> : elapsed ? <span className="tabular-nums"> · {elapsed}</span> : null}
                        </>}
                      </div>
                    </div>
                  </div>
                </ListRow>
              )
            }}
          </WindowedList>
        )}
      </div>
    </ListBesideDetail>
  )
}
