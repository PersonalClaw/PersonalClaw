import { useEffect, useState } from 'react'
import { ExternalLink, Trash2 } from 'lucide-react'
import { api, type WorkflowNodeState, type WorkflowRunSummary } from '../../lib/api'
import { Button } from '../../ui/Button'
import { InlineLoadError, Loading } from '../../ui/ListScaffold'
import { attentionLine, stoppedAtBudget } from './attentionMeta'
import { chatRunMark } from './chatRunMark'
import { fmtElapsed, isTerminal, runLook } from './workflowMeta'

/** How many of a run's steps its panel lists, latest last. */
export const LAST_STEPS = 5

/** A run in the Workflows list's side panel: its state, how long it has run and whose it is, what
 *  it waits on or why it stopped, its last steps, and Open run for its page, where it is answered,
 *  retried and steered. Delete is a terminal run's, and asks again before it deletes. */
export function WorkflowRunPanel({ run, onOpen, onDelete }: {
  run: WorkflowRunSummary
  /** Its page (`#/workflows/runs/<id>`). */
  onOpen: () => void
  /** Delete it; offered for a run that ended. */
  onDelete?: () => void
}) {
  const look = runLook(run.status, run.held, stoppedAtBudget(run.status, run.attention))
  const Icon = look.icon
  const elapsed = fmtElapsed(run.elapsed_seconds)
  const mark = chatRunMark(run.chat)
  const waits = run.status === 'needs_input'
  const [steps, setSteps] = useState<WorkflowNodeState[] | null>(null)
  const [stepsErr, setStepsErr] = useState<unknown>(null)
  const [armed, setArmed] = useState(false)
  const [nonce, setNonce] = useState(0)
  useEffect(() => {
    let alive = true
    setSteps(null); setStepsErr(null)
    api.workflowRun(run.id).then((d) => { if (alive) setSteps(d.nodes ?? []) }).catch((e) => { if (alive) setStepsErr(e) })
    return () => { alive = false }
  }, [run.id, run.status, nonce])
  useEffect(() => {
    if (!armed) return
    const t = window.setTimeout(() => setArmed(false), 4000)
    return () => window.clearTimeout(t)
  }, [armed])
  const last = (steps ?? []).slice(-LAST_STEPS)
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
      {waits && <p data-run-asks="" data-type="body-m" className="text-on-surface">{attentionLine(run.attention)}</p>}
      {run.error_message && <p data-type="body-s" className="break-words text-danger">{run.error_message}</p>}
      <div className="flex flex-col gap-xs">
        {stepsErr !== null ? (
          <InlineLoadError what="its steps" error={stepsErr} onRetry={() => setNonce((n) => n + 1)} />
        ) : steps === null ? (
          <Loading what="its steps" />
        ) : last.length === 0 ? null : (
          <ol className="flex flex-col gap-xs">
            {last.map((n) => (
              <li key={n.instance_path} className="flex items-baseline gap-m">
                <span data-type="body-s" className="min-w-0 flex-1 truncate text-on-surface">{n.label || n.node_id}</span>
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
