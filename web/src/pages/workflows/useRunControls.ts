import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api, type UsageBudget, type WorkflowContinuation, type WorkflowRunDetailData } from '../../lib/api'
import { notify } from '../../app/appSdk'
import { confirm, promptForm } from '../../ui/dialog'
import { tokenForNode } from './surfacingMeta'
import { capsHaveRoom, retryWindow, spendCapStop } from './attentionMeta'
import { capsReached, raisedCapProblem } from './runBudgetMeta'

/** One run and the controls that act on it, for its page (`WorkflowRunDetail`) and the Workflows
 *  list's run panel: its status and its asks (the continuations, each with its own resume token),
 *  Answer, Resume, Retry and a gate's Approve and Deny, with the retry window, the day's spend caps
 *  and the countdown Retry waits on. One implementation, so the panel answers and retries exactly
 *  as the page does. Every action runs through `act`, which reads the run again once it lands.
 *
 *  `onOpenRun` opens another run: Retry makes a new one and lands on it. */
export function useRunControls(runId: string, onOpenRun: (runId: string) => void) {
  const [run, setRun] = useState<WorkflowRunDetailData | null>(null)
  const [conts, setConts] = useState<WorkflowContinuation[]>([])
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  // The day's spend caps, read for a run a spend cap stopped (`spendCapStop`).
  const [capBudget, setCapBudget] = useState<UsageBudget | null>(null)

  // Coalesce refetches: a fan-out completing fires many node_done events at once, and one
  // request per event would hammer the gateway for the same answer.
  const pending = useRef<number | null>(null)

  const refetch = useCallback(async () => {
    try {
      const [status, continuations] = await Promise.all([
        api.workflowRun(runId),
        api.workflowContinuations(runId).catch(() => ({ continuations: [] })),
      ])
      setRun(status)
      setConts(continuations.continuations)
    } catch {
      /* a transient read failure keeps the last good view rather than blanking it */
    } finally {
      setLoading(false)
    }
  }, [runId])

  useEffect(() => { refetch() }, [refetch])

  const scheduleRefetch = useCallback(() => {
    if (pending.current !== null) return
    pending.current = window.setTimeout(() => { pending.current = null; refetch() }, 250)
  }, [refetch])

  useEffect(() => () => { if (pending.current !== null) window.clearTimeout(pending.current) }, [])

  const act = useCallback(async (label: string, fn: () => Promise<unknown>) => {
    setBusy(true)
    try {
      await fn()
      await refetch()
    } catch (e) {
      notify(e instanceof Error ? e.message : `${label} failed`, 'error')
    } finally {
      setBusy(false)
    }
  }, [refetch])

  // Resume. A run paused at a cap it reached goes on only with that cap raised, which its owner
  // sets here (the server refuses a resume that would only pause it again, and one from anyone else);
  // one whose dollar budget could not count a step that had no price goes on past that step.
  const resume = useCallback(async () => {
    if (!run) return
    // Paused because its earlier token use was not recorded: it goes on only with no token budget,
    // which its owner sets here (the server refuses a plain resume, which would only pause it
    // again).
    if (run.tokens_unrecorded) {
      const yes = await confirm({
        title: 'Resume with no token budget?',
        body: `${run.error ? `${run.error} ` : ''}Its dollar budget, if it has one, still counts.`,
        confirmLabel: 'Resume with no token budget',
      })
      if (yes) await act('Resume', () => api.resumeWorkflowRun(runId, { budget: { max_tokens: 0 } }))
      return
    }
    const hit = capsReached(run)
    if (!hit.tokens && !hit.dollars) {
      await act('Resume', () => api.resumeWorkflowRun(runId, {}))
      return
    }
    const spent = run.spend ?? { tokens: 0, dollars: 0, unpriced_steps: 0 }
    const caps = run.budget ?? { max_tokens: 0, max_cost: 0 }
    const answers = await promptForm({
      title: 'Raise its budget to resume',
      body: run.error ? `${run.error} Set more than it has spent, or 0 for no budget.` : undefined,
      fields: [
        ...(hit.dollars ? [{
          name: 'max_cost', label: 'Dollar budget', initial: String(caps.max_cost), required: true,
          validate: (v: string) => raisedCapProblem(v, spent.dollars, 'dollars'),
        }] : []),
        ...(hit.tokens ? [{
          name: 'max_tokens', label: 'Token budget', initial: String(caps.max_tokens), required: true,
          validate: (v: string) => raisedCapProblem(v, spent.tokens, 'tokens'),
        }] : []),
      ],
      confirmLabel: 'Resume',
    })
    if (answers === null) return
    const budget: { max_tokens?: number; max_cost?: number } = {}
    if (hit.dollars) budget.max_cost = Number(String(answers.max_cost).trim().replace(/^\$/, ''))
    if (hit.tokens) budget.max_tokens = Number(String(answers.max_tokens).trim())
    await act('Resume', () => api.resumeWorkflowRun(runId, { budget }))
  }, [act, run, runId])

  const answer = useCallback(async (cont: WorkflowContinuation, value: unknown, alwaysAllow: boolean) => {
    await act('Answer', () => api.resumeWorkflowRun(runId, {
      answer: value, resume_token: cont.resume_token, always_allow: alwaysAllow,
    }))
  }, [act, runId])

  // Retry = a NEW attempt. A finished run never runs again (`models.RESUMABLE_ENDED_RUN_STATUSES` is
  // empty by design) and rewind needs a live controller, so the verbs that apply are fork + start:
  // the child keeps every step the parent finished and re-runs what did not. Offered only for
  // failures the engine itself calls retryable (`retryWindow`), where the same work can succeed
  // once its cause clears. If the start is refused the user still lands on the child's draft,
  // whose Start button is the same call, with the refusal in the notice.
  //
  // The run is read again first. A provider's circuit breaker can open after this page loaded,
  // because every call to that provider counts toward it, and a Retry inside the window started a
  // run that failed in microseconds without a call. The fresh read shows when it can run instead,
  // so a read that FAILS stops the Retry and says so: treating it as "no window" started the very
  // run the read exists to hold back.
  //
  // A run a spend cap stopped reads the caps the same way: a Retry while they are still full would
  // start a run the same cap refuses before its first call.
  const retry = useCallback(async () => {
    setBusy(true)
    let child = ''
    try {
      const fresh = await api.workflowRun(runId)
      setRun(fresh)
      if ((retryWindow(fresh)?.retryAt ?? 0) > Date.now() / 1000) return
      if (spendCapStop(fresh)) {
        const caps = await api.usageBudget()
        setCapBudget(caps)
        if (!capsHaveRoom(caps)) return
      }
      child = (await api.forkWorkflowRun(runId, { note: 'retry after a transient failure' })).child_run_id
      await api.startDraftWorkflowRun(child)
    } catch (e) {
      notify(e instanceof Error ? e.message : 'Retry failed', 'error')
    } finally {
      setBusy(false)
    }
    if (child) onOpenRun(child)
  }, [runId, onOpenRun])

  // Whether Retry is offered, and from when (`retryWindow`: every escalated step's own
  // `failure.retryable`, and `retry_at` while a provider's breaker refuses calls).
  const retryable = useMemo(() => retryWindow(run), [run])

  // A run a spend cap stopped is retried once the cap has room: raised or removed in Settings →
  // Guardrails (read again when the page is shown again), or reset at the end of the day (read
  // again then).
  const capStop = useMemo(() => spendCapStop(run), [run])
  const readCaps = useCallback(() => {
    api.usageBudget().then(setCapBudget, () => setCapBudget(null))
  }, [])
  useEffect(() => {
    if (!capStop) return
    readCaps()
    const onShow = () => { if (document.visibilityState === 'visible') readCaps() }
    window.addEventListener('focus', onShow)
    document.addEventListener('visibilitychange', onShow)
    return () => {
      window.removeEventListener('focus', onShow)
      document.removeEventListener('visibilitychange', onShow)
    }
  }, [capStop, readCaps])
  const capResetsAt = capBudget?.resets_at ?? 0
  useEffect(() => {
    if (!capStop || capResetsAt <= 0) return
    const timer = window.setTimeout(readCaps, Math.max(0, capResetsAt * 1000 - Date.now()) + 1000)
    return () => window.clearTimeout(timer)
  }, [capStop, capResetsAt, readCaps])

  // The countdown to `retryAt`, ticking once a second from the moment it is known and stopping
  // when it lapses.
  const [clock, setClock] = useState(() => Date.now() / 1000)
  const retryAt = retryable?.retryAt ?? 0
  useEffect(() => {
    if (retryAt <= 0) return
    const tick = () => {
      const now = Date.now() / 1000
      setClock(now)
      if (now >= retryAt) window.clearInterval(timer)
    }
    const timer = window.setInterval(tick, 1000)
    tick()
    return () => window.clearInterval(timer)
  }, [retryAt])
  const retryWaitSecs = Math.max(0, Math.ceil(retryAt - clock))

  const resolveGate = useCallback(
    async (instancePath: string, approved: boolean) => {
      // `tokenForNode` matches on `node_id`, so the continuation's INSTANCE PATH is passed as that
      // key: a DAG node is identified by its instance path (two iterations of one node share a
      // node_id and would collide), and the layout uses the same id.
      const token = tokenForNode(
        conts.map((c) => ({ node_id: c.instance_path, resume_token: c.resume_token, expired: c.expired })),
        instancePath,
      )
      // No token means nothing to answer. Guarded rather than sent: the backend reads an ABSENT
      // token as "the newest pending gate", which is right for a chat user saying "approve it" and
      // wrong for a click on a specific node.
      if (!token) { notify('That gate has no pending question.'); return }
      await act(approved ? 'Approve' : 'Deny', async () => {
        const res = await api.confirmWorkflowRun(runId, {
          verb: approved ? 'approve' : 'reject',
          resume_token: token,
        })
        if (res.ok === false) notify(res.message ?? 'Could not resolve the gate.', 'error')
        else notify(`Gate ${res.verb}d.`)
      })
    },
    [act, conts, runId],
  )

  return {
    run, setRun, conts, loading, setLoading, busy, setBusy, capBudget, refetch, scheduleRefetch,
    act, resume, answer, retry, retryable, capStop, capResetsAt, retryWaitSecs, resolveGate,
  }
}
