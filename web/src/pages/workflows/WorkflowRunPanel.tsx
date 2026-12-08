import { useEffect, useMemo, useRef, useState } from 'react'
import { ExternalLink, Trash2 } from 'lucide-react'
import type { WorkflowRunSummary } from '../../lib/api'
import { Button } from '../../ui/Button'
import { Loading } from '../../ui/ListScaffold'
import { attentionLine, capsHaveRoom, readEscalations, stoppedAtBudget } from './attentionMeta'
import { chatRunMark } from './chatRunMark'
import { EscalationPanel } from './EscalationPanel'
import { byInstancePath } from './instancePathOrder'
import { RunToolApprovals } from './RunToolApprovals'
import { useRunControls } from './useRunControls'
import { WorkflowAsk } from './WorkflowAsk'
import { fmtElapsed, isTerminal, runLook, stepName } from './workflowMeta'

/** How many of a run's steps its panel lists, latest last. */
export const LAST_STEPS = 5

/** A run in the Workflows list's side panel: its state, how long it has run and whose it is, what it
 *  asks you with its answer, why it stopped with Retry, its last steps, and Open run for its page.
 *  The asks, Retry and the spend-cap read are the run page's own (`useRunControls`, `WorkflowAsk`,
 *  `EscalationPanel`), so an answer here carries that ask's own resume token and a Retry waits on
 *  the same window and caps the page's does. Delete is a terminal run's, and asks again before it
 *  deletes. */
export function WorkflowRunPanel({ run, onOpen, onOpenRun, onDelete }: {
  run: WorkflowRunSummary
  /** Its page (`#/workflows/runs/<id>`). */
  onOpen: () => void
  /** Another run's page: where a Retry lands, on the new run it makes. */
  onOpenRun: (runId: string) => void
  /** Delete it; offered for a run that ended. */
  onDelete?: () => void
}) {
  const controls = useRunControls(run.id, onOpenRun)
  const { run: detail, conts, loading, busy, refetch, answer, retry, retryable, capStop, capBudget, capResetsAt, retryWaitSecs } = controls
  // why: docs/architecture/workflows.md#the-run-panel-reads-again-on-a-status-change
  const seen = useRef(run.status)
  useEffect(() => {
    if (seen.current === run.status) return
    seen.current = run.status
    void refetch()
  }, [run.status, refetch])

  const look = runLook(run.status, run.held, stoppedAtBudget(run.status, run.attention))
  const Icon = look.icon
  const elapsed = fmtElapsed(run.elapsed_seconds)
  const mark = chatRunMark(run.chat)
  // why: docs/architecture/workflows.md#an-ended-run-is-deleted-in-two-clicks
  const [armed, setArmed] = useState(false)
  useEffect(() => {
    if (!armed) return
    const t = window.setTimeout(() => setArmed(false), 4000)
    return () => window.clearTimeout(t)
  }, [armed])

  const nodes = useMemo(() => [...(detail?.nodes ?? [])].sort(byInstancePath), [detail])
  const nameOf = useMemo(() => {
    const names = new Map<string, string>()
    for (const n of nodes) if (n.node_id && !names.has(n.node_id)) names.set(n.node_id, stepName(n))
    return (nodeId: string) => names.get(nodeId) || nodeId
  }, [nodes])
  const escalations = useMemo(() => readEscalations(detail?.escalations), [detail])
  const last = nodes.slice(-LAST_STEPS)
  const error = detail ? detail.error : run.error_message
  // why: docs/architecture/workflows.md#the-asks-line-stands-in-until-the-asks-are-read
  const asksLine = run.status === 'needs_input' && conts.length === 0

  return (
    <div className="flex flex-col gap-l">
      <div className="flex flex-wrap items-center gap-s">
        <Button size="sm" variant="primary" onClick={onOpen}>
          <ExternalLink size={14} aria-hidden="true" /> Open run
        </Button>
        {onDelete && isTerminal(run.status) && (
          armed
            ? <Button size="sm" variant="ghost" onClick={onDelete} ariaLabel={`Delete run ${run.id} and its artifacts`}><Trash2 size={14} aria-hidden="true" className="text-danger" /> Delete?</Button>
            : <Button size="sm" variant="ghost" onClick={() => setArmed(true)} ariaLabel={`Delete run ${run.id}`}><Trash2 size={14} aria-hidden="true" /> Delete</Button>
        )}
      </div>
      <p data-type="body-m" className="flex flex-wrap items-center gap-x-s gap-y-xs text-on-surface">
        <Icon size={16} aria-hidden="true" className={`shrink-0 ${look.tone}${look.spin ? ' animate-spin' : ''}`} />
        <span>{look.label}</span>
        {elapsed && <span className="text-on-surface-low tabular-nums">· {elapsed}</span>}
        {mark && <span className="text-on-surface-low" title={mark.hint}>· {mark.label}</span>}
      </p>
      {asksLine && <p data-run-asks="" data-type="body-m" className="text-on-surface">{attentionLine(run.attention)}</p>}
      {conts.map((c) => (
        <WorkflowAsk key={c.resume_token} continuation={c} runId={run.id} busy={busy} onAnswer={answer}
          stepName={nameOf(c.node_id)} />
      ))}
      {!isTerminal(run.status) && <RunToolApprovals runId={run.id} />}
      {error && <p data-type="body-s" className="break-words text-danger">{error}</p>}
      {detail && escalations.length > 0 && (
        <EscalationPanel
          reads={escalations}
          runStatus={detail.status}
          runError={detail.error ?? ''}
          retry={retryable || capStop ? { onRetry: retry, busy, waitSecs: retryWaitSecs } : undefined}
          editHref={detail.workflow ? `#/workflows/defs/${encodeURIComponent(detail.workflow)}/edit` : undefined}
          nameOf={nameOf}
          atBudget={stoppedAtBudget(detail.status, detail.attention)}
          spendCap={capStop ? {
            fix: capStop.fix,
            room: capBudget ? capsHaveRoom(capBudget) : null,
            resetsAt: capResetsAt,
          } : undefined}
        />
      )}
      <div className="flex flex-col gap-xs">
        {loading && !detail ? <Loading what="its steps" /> : last.length === 0 ? null : (
          <ol className="flex flex-col gap-xs">
            {last.map((n) => (
              <li key={n.instance_path} className="flex items-baseline gap-m">
                <span data-type="body-s" className="min-w-0 flex-1 truncate text-on-surface">{stepName(n)}</span>
                <span data-type="caption" className="shrink-0 text-on-surface-low">{n.state}</span>
              </li>
            ))}
          </ol>
        )}
      </div>
      <p data-type="caption" className="font-mono text-on-surface-low">{run.id}</p>
    </div>
  )
}
