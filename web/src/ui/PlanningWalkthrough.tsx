import { useEffect, useId, useRef, useState } from 'react'
import { unavailableWhen } from './unavailable'
import { motion, AnimatePresence } from 'framer-motion'
import { Loader2, Wrench, FileSearch, Check, MessageSquarePlus, CircleDot, Pencil, X, RefreshCw, AlertTriangle, Square } from 'lucide-react'
import { TopBar } from './TopBar'
import { listItemEnter, stagger, spring, expr } from '../design/motion'
import { fvs, withWeight } from '../design/fontWeight'
import { confirm } from './dialog'
import { useChatSocket, type WsMessage } from '../lib/useChatSocket'
import { cleanSay, toolDetail } from '../lib/agentFeed'
import { HELD_CHANGE_REASON, rebaseText, type Revisioned } from '../lib/staleWrite'
import { useStaleWriteGuard } from '../lib/useStaleWriteGuard'
import { planningTarget, type CommentTarget } from './content/commentTarget'
import { StaleWriteNotice } from './StaleWriteNotice'
import { SpendCapPause } from './SpendCapPause'
import type { PlanSession, PlanStep } from '../lib/api'

/** A step's prose body as the page shows it — the markdown an edit replaces — with the revision the
 *  same read reported. */
function draftOf(step: PlanStep): Revisioned<string> {
  return { value: typeof step.artifact?.markdown === 'string' ? step.artifact.markdown : '', revision: step.revision ?? '' }
}

/** The shared live-breakdown + stepwise gated planning walkthrough — used by BOTH
 *  the Code feature and Goal Loop (the vision's "factored once, serves both").
 *
 *  Split view: LEFT streams the planner agent's loop events from the hidden planner
 *  session over the shared WS; RIGHT is the ordered step rail the planner designed,
 *  with the CURRENT step's artifact + an Approve / Comment gate. Approve advances;
 *  a comment sends the step back for a re-draft. When every step is approved the
 *  plan finalizes (status → review) and the host hands off to Plan Review / launch.
 *
 *  Everything feature-specific is injected via `cfg`: the planner WS key, the four
 *  plan API calls, the copy, and the per-kind artifact renderer. */
export interface WalkthroughConfig {
  /** Hidden planner session key, e.g. `code-plan-<id>` / `goal-plan-<id>`. */
  planSessionKey: (id: string) => string
  api: {
    getSession: (id: string) => Promise<PlanSession | null>
    start: (id: string) => Promise<unknown>
    /** Approve a step as it was shown: `base` is its `review_revision` as read, and a step changed
     *  since is refused, not approved as it now is. */
    approve: (id: string, stepId: string, base: string) => Promise<unknown>
    comment: (id: string, stepId: string, text: string) => Promise<unknown>
    /** Direct in-place edit of an artifact's markdown body (no planner round-trip). It replaces
     *  the whole body, so it names the draft it was made on — `base`, the step's `revision` as read
     *  — and a draft the planner or another tab replaced since is refused, not saved over. */
    edit: (id: string, stepId: string, markdown: string, base: string) => Promise<{ session: PlanSession }>
    /** True once the host's entity has flipped to `review` (planning complete). */
    isReady: (id: string) => Promise<boolean>
    /** Explicit retry of a FAILED design pass — clears the failure marker, then
     *  re-runs design. Distinct from `start` (which must NOT clear, so a passive
     *  auto-start/remount can't re-spawn a stuck planner). Optional: hosts without a
     *  retry endpoint fall back to `start`. */
    retry?: (id: string) => Promise<unknown>
  }
  copy: {
    subtitle: string          // TopBar subtitle
    activityLabel: string     // left-panel header
    activityEmpty: string     // left-panel empty state
    cancel: string            // bottom cancel link
  }
  /** Per-kind artifact renderer (Code vs Goal Loop differ here). Receives a
   *  `commentTarget` that routes a text-highlight comment to THIS step's planning
   *  agent (the same path as the prose comment box) — so selecting a passage in a
   *  planning artifact and commenting sends it to the planner. */
  renderArtifact: (kind: string, artifact: Record<string, unknown>, commentTarget?: CommentTarget) => React.ReactNode
}

type Line = { kind: 'tool'; label: string; detail?: string }

/** The latest sentence of a streaming agent message — the one-liner the ticker
 *  shows. We keep the raw accumulation to re-split as more arrives, then surface
 *  only the trailing (current) sentence so the rail reads as a live progress
 *  ticker rather than a growing wall of thinking. */
function lastSentence(raw: string): string {
  const clean = cleanSay(raw).replace(/\s+/g, ' ').trim()
  if (!clean) return ''
  // Split on sentence terminators; the last non-empty segment is what's "current".
  const parts = clean.split(/(?<=[.!?])\s+/)
  return (parts[parts.length - 1] || '').trim()
}

export function PlanningWalkthrough({ id, cfg, onReady, onBack, onCancel, onStop, approvals, planned = false, actions }: {
  id: string
  cfg: WalkthroughConfig
  /** The plan has landed and is in review beside this walkthrough: the header says so, in place of
   *  the planner's state, since no planner is working any more. */
  planned?: boolean
  /** Controls the host adds before Stop in the header (its way back to the review it hid). */
  actions?: React.ReactNode
  /** The planner's tool calls waiting on you (an Attended loop's planner asks for them as a chat
   *  does), answered here above the plan. */
  approvals?: React.ReactNode
  onReady: () => void
  /** The loop is gone (deleted elsewhere): leave. */
  onBack: () => void
  /** The Cancel control (`cfg.copy.cancel`): stop this planning and go back to editing the task.
   *  Resolves true once the host has left (it deletes the draft, which ends the planner), false
   *  when the cancel did not go through and the walkthrough stays. */
  onCancel: () => Promise<boolean>
  /** Stop: end this loop where it is, plan kept (the host confirms and stops it). Resolves true
   *  once the host has left for the stopped loop's page, false when it did not stop. */
  onStop: () => Promise<boolean>
}) {
  // The Investigation rail shows the concrete TOOL CALLS (what the planner is
  // actually doing) as a list…
  const [lines, setLines] = useState<Line[]>([])
  // …plus a single one-liner TICKER of the agent's current sentence, which
  // updates in place as the message streams — instead of dumping the whole
  // accumulating "thinking" prose into the rail.
  const [ticker, setTicker] = useState('')
  // Bumped on EVERY WS frame for this plan session (incl. unrendered work_phase), so
  // the stall-retry timer treats a silent-but-alive planner as progress (see below).
  const [heartbeat, setHeartbeat] = useState(0)
  // Raw streamed prose since the last tool call, re-split each chunk to surface
  // only the trailing sentence. A tool call resets it (a new thought begins).
  const sayBuf = useRef('')
  const [session, setSession] = useState<PlanSession | null>(null)
  const [comment, setComment] = useState('')
  const commentFieldId = useId()
  const [busy, setBusy] = useState(false)
  // In-flight guard: the action buttons use disabled={busy}, but setBusy is async —
  // two rapid clicks (e.g. double-click Retry, which RE-SPAWNS a planner pass) both
  // pass before the disabled prop re-renders → a double approve/comment/retry/edit.
  // A synchronous ref short-circuits the 2nd call immediately (the cockpit pattern).
  const inFlight = useRef(false)
  // Surfaces a failed approve/comment/edit/retry instead of silently swallowing it
  // (the action handlers had a finally-only try, so a 409/5xx/network error left the
  // user clicking with no feedback). Cleared when a new action starts.
  const [err, setErr] = useState<string | null>(null)
  // In-place edit of the current artifact's markdown body (null = not editing).
  const [editText, setEditText] = useState<string | null>(null)
  const editFieldId = useId()
  // 🔴 AN EDIT REPLACES THE WHOLE BODY, so it names the draft it was made on: the step's markdown
  // when Edit was clicked, with the revision the same poll reported. A redraft landing while the
  // editor was open — a comment sent from another tab — used to be overwritten by this save, the old
  // draft plus the edit put back without a word. Now it is refused and offered back
  // (`ui/StaleWriteNotice`), and the change is kept until the user reapplies or drops it.
  const [editBase, setEditBase] = useState<(Revisioned<string> & { step: string; title: string }) | null>(null)
  // The step the last edit was saved to (id and title): what a refused edit's recovery re-reads,
  // writes and names, even after the walkthrough has moved on to another step.
  const editedStep = useRef({ id: '', title: '' })
  const guard = useStaleWriteGuard<string>({
    read: async () => {
      const stored = (await cfg.api.getSession(id))?.steps.find((s) => s.id === editedStep.current.id)
      if (!stored) throw new Error('this step is no longer in the plan')
      return draftOf(stored)
    },
    write: async (next, revision) => {
      const r = await cfg.api.edit(id, editedStep.current.id, next, revision)
      if (r?.session) setSession(r.session)
    },
    onSaved: () => setEditText(null),
    // Dropping the change shows the step as stored: the session poll below keeps it on screen.
    onDiscard: () => setEditText(null),
  })
  const held = guard.conflict !== null
  const planKey = cfg.planSessionKey(id)
  const feedRef = useRef<HTMLDivElement>(null)
  const started = useRef(false)
  // Set while a Cancel is deleting the draft: the poll below stops, so the draft's own 404 is not
  // read as "deleted elsewhere" and sent through `onBack` while the host is leaving for the
  // composer.
  const leaving = useRef(false)

  // live planner activity over the shared WS (same shape the worker emits)
  useChatSocket((m: WsMessage) => {
    if (String(m.data?.session ?? '') !== planKey) return
    // ANY frame for this plan session proves the planner is alive — bump a heartbeat
    // so the stall-retry timer resets even during a long SILENT reasoning phase that
    // emits no tool_call / chat_chunk (just its work_phase, which the gateway says again
    // every fifteen seconds while the turn runs). Without this, a legitimate >3-min
    // silent think falsely surfaced "Retry planning", and clicking it KILLS the healthy
    // planner. work_phase stays unrendered (feed noise) but counts.
    setHeartbeat((h) => h + 1)
    if (m.type === 'tool_call') {
      // Prefer the concrete input (the file read, the search query, the command) —
      // that's what makes the investigation legible — falling back to the purpose.
      const detail = toolDetail(String(m.data.input_preview ?? ''), String(m.data.purpose ?? ''))
      sayBuf.current = ''  // a new action → the prior thought is done; reset the ticker buffer
      setTicker('')
      setLines((l) => [...l, { kind: 'tool' as const, label: String(m.data.tool ?? 'tool'), detail }].slice(-200))
    } else if (m.type === 'chat_chunk') {
      const piece = String(m.data.content ?? '')
      if (piece) {
        // Accumulate raw (un-sanitized) so a tag split across chunks re-sanitizes
        // once whole; show only the trailing sentence as the live ticker.
        sayBuf.current = (sayBuf.current + piece).slice(-4000)
        setTicker(lastSentence(sayBuf.current))
      }
    }
    // work_phase (the coarse "Thinking" lines) is intentionally NOT surfaced — the
    // tool list + sentence ticker convey progress without the noise.
  }, null)  // a live feed: nothing replays it, and the plan session itself is polled below

  // poll the plan session; auto-start it the first time if none exists yet.
  // onReady is held in a ref (not a dep): the parent passes it as a fresh arrow each
  // render, so depending on it tore down + recreated the 3s interval on every parent
  // re-render — and tick() runs on each recreate, firing extra getSession calls. Keying
  // the effect on `id` alone keeps one stable interval; the ref calls the latest onReady.
  const onReadyRef = useRef(onReady); onReadyRef.current = onReady
  useEffect(() => {
    let alive = true
    let gone = false
    const tick = async () => {
      let s: PlanSession | null = null
      if (leaving.current) return
      try {
        s = await cfg.api.getSession(id)
      } catch (e) {
        // A 404 means the loop was deleted (or stopped+removed) out from under the
        // walkthrough — exit to the list instead of polling a dead loop forever. A
        // transient error (5xx/network) is ignored; the next tick recovers.
        if ((e as { status?: number })?.status === 404 && !leaving.current) { gone = true; if (alive) onBack() }
        return
      }
      if (!alive || gone) return
      if (s) setSession(s)
      if (!s && !started.current) {
        started.current = true
        await cfg.api.start(id).catch(() => {})
        return
      }
      if (await cfg.api.isReady(id).catch(() => false)) { if (alive) onReadyRef.current() }
    }
    tick()
    const iv = setInterval(tick, 3000)
    return () => { alive = false; clearInterval(iv) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id])

  useEffect(() => { feedRef.current?.scrollTo({ top: feedRef.current.scrollHeight }) }, [lines])

  // Reset per-step input when the walkthrough moves to a different step, so a
  // typed-but-unsent comment (or an open in-place edit) from the prior step can't
  // bleed onto the next one — e.g. approving step N with text still in the box
  // would otherwise show that text on step N+1's gate (and a stray "redraft" would
  // send N's feedback to N+1). Keyed on the current step id; clears on advance.
  const currentId = session?.steps?.find((s) => s.status !== 'approved')?.id ?? null
  useEffect(() => { setComment(''); setEditText(null) }, [currentId])

  // Stall detection: a planner pass that errors/times out leaves the step running
  // (or no session) with no new activity — track quiet time + offer Retry after a
  // threshold so it's never a forever-spinner. A real session change or a live WS
  // beat counts as progress and resets the clock; merely LOADING the page does not.
  // 🔴 THE CLOCK IS SERVER-SOURCED, AND DERIVED RATHER THAN STORED. It used to be
  // `useRef(Date.now())` — seeded at MOUNT — so `quietMs` measured "how long since this page
  // loaded", not "how long since the session progressed". A planner dead for hours restarted its
  // 3-minute countdown on every reload and NEVER offered Retry, while three spinners claimed work
  // was in flight (issue 488 — measured against a live gateway, not inferred).
  //
  // Quiet time is now `now - max(serverProgress, localProgress)`:
  //   * `serverProgress` is `session.updated_at`, stamped by every mutator in
  //     `planning/session.py` (epoch SECONDS, hence ×1000). It is the only thing that survives a
  //     reload. `created_at` is the fallback for a session written before that field existed.
  //   * `localProgress` is set ONLY when something really changed while mounted (a step
  //     transition on an already-loaded session, or a WS beat) — never by the page load itself.
  //
  // `max` is load-bearing in BOTH directions: a live WS line must beat a stale server stamp, and
  // the server stamp must win on load even though it is OLDER than mount time. An earlier draft
  // adopted the server value only when it was NEWER than what it held, which silently reproduced
  // the original bug. Drive this surface in a browser when changing it: the jsdom suite went green
  // over that draft, because a polling assertion can catch a transient frame the user never sees.
  const serverProgressMs = (session?.updated_at || session?.created_at || 0) * 1000
  const [localProgressMs, setLocalProgressMs] = useState(0)
  const [nowMs, setNowMs] = useState(() => Date.now())
  // The ONE case where mount time is the honest clock rather than the defect: there is no
  // session at all (or one so corrupt it carries no stamp), so nothing has progressed and there
  // is nothing server-side to measure from. "How long have we been waiting since we opened" is
  // then the only true statement available, and it keeps the no-session Retry reachable — the
  // `steps.length === 0` branch below exists precisely for a start that never produced a session,
  // and without this floor `max(0, 0)` would leave it spinning forever with no escape.
  const mountedAtMs = useRef(Date.now())
  const sessionSig = JSON.stringify(session?.steps?.map((s) => [s.id, s.status, !!s.artifact?.markdown]) ?? [])
  // 🪤 The trap that makes a server-sourced clock hard: it is not enough to skip the effect's
  // FIRST run. That run happens while `session` is still null — the poll has not landed yet — so
  // the poll's ARRIVAL looks like a change (`sessionSig` goes from "[]" to the real steps) and the
  // effect stamps NOW. In a browser the poll lands within a second of mount, so a 5.6h-dead
  // session measured ~0ms of quiet and the Retry still never appeared: the original bug walking
  // back in through a different door. Measured that way against a live gateway — a jsdom test can
  // pass on the transient frame between the poll resolving and this effect running, so the browser
  // is the only place the difference shows.
  //
  // Only a change observed AFTER a session is in hand is progress. `seenSig` is therefore seeded
  // on the session's arrival and compared from then on; a `steps: []` session that later gains
  // steps (the design pass landing) still registers, because arrival recorded "[]" first.
  const seenSig = useRef<string | null>(null)
  useEffect(() => {
    if (!session) return
    const prev = seenSig.current
    seenSig.current = sessionSig
    if (prev !== null && prev !== sessionSig) setLocalProgressMs(Date.now())
  }, [session, sessionSig])
  // Live planner chatter is unambiguously progress: ANY frame on the plan session's WS proves the
  // planner is alive, including the silent `work_phase` beats that emit no tool call or prose.
  // Kept separate from the session signature above because the two answer different questions —
  // one is "the server says the plan moved", the other is "the planner is talking right now" — and
  // conflating them is what let a mere page-load masquerade as activity.
  const wsBeat = `${lines.length}|${ticker}|${heartbeat}`
  const seenBeat = useRef<string | null>(null)
  useEffect(() => {
    const prev = seenBeat.current
    seenBeat.current = wsBeat
    if (prev !== null) setLocalProgressMs(Date.now())
  }, [wsBeat])
  useEffect(() => {
    const iv = setInterval(() => setNowMs(Date.now()), 5000)
    return () => clearInterval(iv)
  }, [])
  const lastProgressMs = Math.max(serverProgressMs || mountedAtMs.current, localProgressMs)
  const quietMs = nowMs - lastProgressMs
  // Offer Retry only after a LONG quiet stretch. A planner legitimately investigating
  // a brownfield repo can be quiet for a while — especially a native agent that may
  // not stream tool events, or one deep in a single long operation — so a tight
  // threshold (was 90s) false-fired "Retry" mid-work, and clicking it kills a healthy
  // in-flight pass. 3min tolerates real investigation while still rescuing a dead pass
  // well before the planner's own 600s server-side timeout.
  const STALL_MS = 180_000
  const stalled = quietMs > STALL_MS

  const steps = session?.steps ?? []
  const current = steps.find((s) => s.status !== 'approved') ?? null

  // A typed-but-unsent comment is refinement the user wrote for THIS step. Approve
  // ignores it (only "Send comment & redraft" uses it), so the prominent primary
  // Approve would silently discard it → confirm first (themed dialog, not native
  // confirm()), so the feedback can't vanish unnoticed.
  async function requestApprove(step: PlanStep) {
    if (comment.trim()) {
      if (!(await confirm({
        title: 'Approve this step?',
        body: 'You have an unsent comment for this step. Approving as-is discards it and moves on. Send the comment instead if you want it folded into a redraft.',
        confirmLabel: 'Approve as-is',
      }))) return
    }
    void doApprove(step)
  }
  async function doApprove(step: PlanStep) {
    if (inFlight.current) return
    inFlight.current = true
    setBusy(true); setErr(null)
    try { await cfg.api.approve(id, step.id, step.review_revision ?? ''); setComment('') }
    catch (e) { setErr(`Couldn't approve this step: ${(e as Error).message || 'unknown error'}`) }
    finally { setBusy(false); inFlight.current = false }
    const s = await cfg.api.getSession(id).catch(() => null); if (s) setSession(s)
  }
  async function sendComment(step: PlanStep) {
    const text = comment.trim(); if (!text) return
    if (inFlight.current) return
    inFlight.current = true
    setBusy(true); setErr(null)
    try { await cfg.api.comment(id, step.id, text); setComment('') }
    catch (e) { setErr(`Couldn't send that comment: ${(e as Error).message || 'unknown error'}`) }
    finally { setBusy(false); inFlight.current = false }
    const s = await cfg.api.getSession(id).catch(() => null); if (s) setSession(s)
  }
  // Escape hatch when a pass stalls/fails (planner errored / model unavailable /
  // timed out). Uses the dedicated `retry` hook when available — it CLEARS a recorded
  // design failure so design re-runs; `start` deliberately doesn't (so a passive
  // remount can't re-spawn). Falls back to `start` for hosts without retry.
  async function retry() {
    if (inFlight.current) return
    inFlight.current = true
    setBusy(true); setErr(null)
    try { await (cfg.api.retry ?? cfg.api.start)(id) }
    catch (e) { setErr(`Couldn't restart planning: ${(e as Error).message || 'unknown error'}`) }
    finally { setBusy(false); inFlight.current = false }
    const s = await cfg.api.getSession(id).catch(() => null); if (s) setSession(s)
  }
  // Cancel and Stop both end the planner and leave this page; while either is under way the poll
  // stands still (`leaving`), and a refusal brings the walkthrough back as it was.
  async function leave(how: () => Promise<boolean>) {
    if (inFlight.current) return
    inFlight.current = true
    leaving.current = true
    setBusy(true); setErr(null)
    try { if (!(await how())) leaving.current = false }
    catch { leaving.current = false }
    finally { setBusy(false); inFlight.current = false }
  }
  async function saveEdit() {
    if (editText === null || !editBase) return
    if (inFlight.current) return
    inFlight.current = true
    setBusy(true); setErr(null)
    editedStep.current = { id: editBase.step, title: editBase.title }
    // A refusal keeps the editor and its text, with the notice below offering the way back.
    try { await guard.save(editBase, editText, rebaseText(editBase.value, editText)) }
    catch (e) { setErr(`Couldn't save your edit: ${(e as Error).message || 'unknown error'}`) }
    finally { setBusy(false); inFlight.current = false }
  }

  const approvedCount = steps.filter((s) => s.status === 'approved').length

  // The header should tell the truth about who's working: the walkthrough is GATED most
  // of the time, waiting on the user to approve/comment each step — during which the
  // planner is idle. A perpetual "Planning…" + spinner implied active background work
  // and nudged the user to wait instead of act. Spin only while the planner is actually
  // drafting (current step pending/running); when a step awaits review, say so plainly. A step
  // whose pass failed (it carries the server's reason) has no planner working on it either.
  const awaitingReview = current?.status === 'awaiting_review'
  const stepFailed = current?.status === 'pending' && !!current?.error
  // A spend ceiling refused the planner: paused, not failed, and nothing runs again until Resume.
  const capPaused = session?.paused?.by === 'spend_cap'
  const paused = stalled || stepFailed || capPaused
  const headerLabel = planned ? 'Plan ready' : awaitingReview ? 'Awaiting your review' : paused ? 'Planning paused' : 'Planning…'

  return (
    <div className="relative flex h-full flex-col overflow-hidden">
      <TopBar
        left={<div className="flex items-center gap-2">
          {planned
            ? <Check size={16} className="text-primary" />
            : awaitingReview
            ? <CircleDot size={16} className="text-primary" />
            : <Loader2 size={16} className={paused ? 'text-on-surface-low' : 'animate-spin text-primary'} />}
          <span data-type="title-l" className="text-on-surface">{headerLabel}</span>
          {/* Once planned, the subtitle's "approve or comment on each" is done; the review is beside. */}
          {!planned && <span data-type="body-s" className="text-on-surface-low">{cfg.copy.subtitle}</span>}
        </div>}
        right={<div className="flex items-center gap-xs">
          {actions}
          <button type="button" onClick={() => void leave(onStop)} disabled={busy}
            data-type="body-s" title="End this loop where it is; its plan so far is kept"
            className="inline-flex items-center gap-xs rounded-pill px-m h-9 text-on-surface-low transition-colors hover:bg-surface-high hover:text-on-surface">
            <Square size={13} /> Stop
          </button>
          <button type="button" onClick={() => void leave(onCancel)} disabled={busy}
            data-type="body-s"
            className="rounded-pill px-3 h-9 text-on-surface-low transition-colors hover:bg-surface-high hover:text-on-surface">{cfg.copy.cancel}</button>
        </div>}
      />
      {/* Fixed shell: the row fills the remaining height and NEITHER the page nor
          the grid scrolls — only each pane scrolls internally. The PLAN is the
          hero (wide main column); the planner's live activity is a secondary side
          rail (narrow, full-height) since the events matter less than the plan. */}
      <div className="min-h-0 flex-1 px-l py-l">
        <div className="mx-auto flex h-full min-h-0 w-full flex-col gap-4 lg:flex-row">
          {/* MAIN: the plan — compact steps rail + the current step's artifact gate */}
          <div className="flex min-h-0 min-w-0 flex-1 flex-col gap-3 overflow-y-auto pr-1">
            {approvals}
            <div className="rounded-xl border border-outline-variant/50 bg-surface-container/60 p-3.5">
              <div data-type="label-s" className="mb-2 text-on-surface-var" style={fvs(550)}>
                Planning steps {steps.length ? `(${approvedCount}/${steps.length} approved)` : ''}
              </div>
              {steps.length === 0 ? (
                // A persisted design failure is a DEFINITIVE failed state (the planner
                // ran + produced nothing) — surface it immediately with the reason +
                // an explicit Retry, instead of the indefinite "preparing…" spinner
                // that used to mask a stuck planner silently re-spawning.
                capPaused ? (
                  <SpendCapPause reason={session?.design_error ?? ''} settings={session?.paused?.settings}
                    onResume={retry} busy={busy} resumeLabel="Resume planning" />
                ) : session?.design_error ? (
                  <div data-type="body-s" className="flex flex-col items-start gap-1.5">
                    <p className="inline-flex items-center gap-1.5" style={withWeight({ color: 'var(--color-warn)' }, 550)}>
                      <AlertTriangle size={14} /> Planning didn't produce a plan
                    </p>
                    <p className="text-on-surface-low">{session.design_error}</p>
                    <button type="button" disabled={busy} onClick={retry}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-outline-variant/60 px-3 py-1.5 text-on-surface-var disabled:opacity-50">
                      <RefreshCw size={13} /> Retry planning
                    </button>
                  </div>
                ) : stalled ? (
                  <div data-type="body-s" className="flex flex-col items-start gap-1.5">
                    <p className="text-on-surface-low">The planner has been quiet for a while — it may still be investigating, or it may have hit an error or an unavailable model. Retry only if it seems stuck.</p>
                    <button type="button" disabled={busy} onClick={retry}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-outline-variant/60 px-3 py-1.5 text-on-surface-var disabled:opacity-50">
                      <RefreshCw size={13} /> Retry planning
                    </button>
                  </div>
                ) : (
                  <p data-type="body-s" className="text-on-surface-low">The planner is preparing the steps…</p>
                )
              ) : (
                <motion.ol className="flex flex-col gap-1"
                  variants={{ animate: { transition: stagger() } }} initial="initial" animate="animate">
                  {steps.map((s, i) => (
                    <motion.li key={s.id} variants={listItemEnter} data-type="body-s" className="flex items-center gap-2">
                      {s.status === 'approved' ? <Check size={14} className="shrink-0 text-ok" />
                        : s.status === 'awaiting_review' ? <CircleDot size={14} className="shrink-0 text-primary" />
                        // A RUNNING step spins only while the planner is actually alive. `running`
                        // is the persisted status of a step whose pass DIED, so on a stalled
                        // session this glyph kept animating next to a header that already said
                        // "Planning paused" and a gate already offering Retry — one live spinner
                        // still claiming in-flight work (issue 488). Same treatment the header
                        // above already gives itself when stalled: still, dimmed, no motion.
                        : s.status === 'running' ? <Loader2 size={13} className={stalled ? 'shrink-0 text-on-surface-low' : 'shrink-0 animate-spin text-primary'} />
                        : <span className="ml-0.5 mr-0.5 h-2.5 w-2.5 shrink-0 rounded-full border border-outline-variant" />}
                      <span className={s.status === 'approved' ? 'text-on-surface-low line-through' : 'text-on-surface'}>{i + 1}. {s.title}</span>
                      <span data-type="caption" className="text-on-surface-low">{s.kind.replace(/_/g, ' ')}</span>
                    </motion.li>
                  ))}
                </motion.ol>
              )}
            </div>

            {/* Step-advance choreography: as each step is approved and the next
                becomes current, the artifact gate slides out left / the next slides
                in from the right — the SAME directional step-swap idiom the
                downstream Plan Review uses, so moving through the plan reads
                consistently. Keyed on the current step id; mode="wait" so the
                outgoing step finishes before the next enters (one clear signal). */}
            <AnimatePresence mode="wait" initial={false}>
              {current && (
              // step-advance slide distance scales with expressiveness — bold slides
              // the artifact gate further (a clearer "next step" gesture), refined
              // barely. Reduced-motion neutralizes the transform via root MotionConfig.
              <motion.div key={current.id}
                initial={{ opacity: 0, x: expr(16, 0.4) }} animate={{ opacity: 1, x: 0 }} exit={{ opacity: 0, x: -expr(16, 0.4) }}
                transition={spring.spatialFast}
                className="rounded-xl border border-outline-variant/50 bg-surface-container/60 p-3.5">
                <div className="mb-1.5 flex items-center gap-2">
                  <span data-type="title-s" className="text-on-surface">{current.title}</span>
                  <span data-type="caption" className="rounded-pill bg-surface-high px-2 py-0.5 text-on-surface-var">{current.kind.replace(/_/g, ' ')}</span>
                </div>
                {current.objective && <p data-type="body-s" className="mb-2 text-on-surface-low">{current.objective}</p>}
                {current.status === 'awaiting_review' ? (
                  <>
                    {editText !== null ? (
                      // Direct edit of the artifact's markdown body — the user
                      // finalizes it themselves (no planner round-trip). The backend
                      // edits ONLY the markdown body; structured fields (stories,
                      // decisions, entities — the executable projection source) are
                      // preserved. When the artifact has no markdown body (its content
                      // lives entirely in those structured fields), the box opens empty
                      // — say so, so a blank box doesn't read as "the content is gone".
                      <div className="flex flex-col gap-2">
                        {!(typeof current.artifact?.markdown === 'string' && current.artifact.markdown.trim()) && (
                          <p data-type="caption" className="text-on-surface-low">
                            This step's structured detail is preserved — this box only adds/edits a prose summary alongside it.
                          </p>
                        )}
                        {/* Read-only while a refused edit is held: what the notice reapplies is the
                            text as it was refused, so typing on would be dropped by the reapply. */}
                        <textarea autoFocus id={editFieldId} value={editText} onChange={(e) => setEditText(e.target.value)} rows={14} readOnly={held}
                          onKeyDown={(e) => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); if (!busy && !held) void saveEdit() } }}
                          placeholder="Write the step's prose body in markdown…"
                          data-type="caption"
                          className="w-full resize-y rounded-lg border border-outline-variant/60 bg-surface px-3 py-2 font-mono text-on-surface outline-none focus:border-primary placeholder:text-on-surface-low" />
                        <div className="flex items-center gap-2">
                          <button type="button" onClick={() => saveEdit()}
                            {...unavailableWhen(held, HELD_CHANGE_REASON, { busy })}
                            data-type="body-s"
                            className="inline-flex items-center gap-1.5 rounded-lg bg-primary px-3 py-1.5 text-on-primary disabled:opacity-50 aria-disabled:opacity-50 aria-disabled:cursor-not-allowed">
                            <Check size={14} /> Save edits
                          </button>
                          {/* Cancelling a refused edit drops the kept change, exactly as "Discard my change" does. */}
                          <button type="button" disabled={busy} onClick={() => { if (held) guard.discard(); else setEditText(null) }}
                            data-type="body-s"
                            className="inline-flex items-center gap-1.5 rounded-lg border border-outline-variant/60 px-3 py-1.5 text-on-surface-var">
                            <X size={14} /> Cancel
                          </button>
                        </div>
                        {err && (
                          <p role="alert" data-type="body-s" style={{ color: 'var(--color-danger)' }}>{err}</p>
                        )}
                      </div>
                    ) : (
                      <div className="group/art relative">
                        {/* Edit the artifact body in place (finalize it yourself). Faintly
                            visible by default (opacity-60), full on hover/focus — a pure
                            opacity-0 hid this action from touch users entirely (no hover,
                            no easy focus), so editing a step's artifact was reachable only
                            with a mouse (the WorkspacePicker "Use" fix, same class). */}
                        <button type="button" title="Edit this artifact"
                          onClick={() => { const d = draftOf(current); setEditBase({ ...d, step: current.id, title: current.title }); setEditText(d.value) }}
                          data-type="caption"
                          className="absolute right-0 top-0 z-10 inline-flex items-center gap-1 rounded-md px-1.5 py-1 text-on-surface-low opacity-60 transition-opacity hover:bg-surface-high hover:text-on-surface hover:opacity-100 focus-visible:opacity-100 group-hover/art:opacity-100 hover-none:opacity-100">
                          <Pencil size={12} /> Edit
                        </button>
                        {cfg.renderArtifact(current.kind, current.artifact ?? {}, planningTarget((message) => { void cfg.api.comment(id, current.id, message) }))}
                      </div>
                    )}
                    {/* The feedback you've already given on this step — shown so a
                        re-drafted artifact can be checked against what you asked for,
                        instead of your comment vanishing the moment it's sent. */}
                    {editText === null && !!current.comments?.length && (
                      <motion.div className="mt-3 flex flex-col gap-1.5"
                        variants={{ animate: { transition: stagger() } }} initial="initial" animate="animate">
                        {current.comments.map((c, i) => (
                          <motion.div key={i} variants={listItemEnter} data-type="caption" className="flex items-start gap-1.5 rounded-lg border border-outline-variant/40 bg-surface-container/40 px-2.5 py-1.5">
                            <MessageSquarePlus size={12} className="mt-0.5 shrink-0 text-on-surface-low" />
                            <span className="min-w-0 whitespace-pre-wrap text-on-surface-var">{c.text}</span>
                          </motion.div>
                        ))}
                      </motion.div>
                    )}
                    {editText === null && <div className="mt-3 flex flex-col gap-2">
                      <textarea id={commentFieldId} value={comment} onChange={(e) => setComment(e.target.value)}
                        onKeyDown={(e) => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); if (!busy && comment.trim()) void sendComment(current) } }}
                        placeholder="Comment to refine this step (⌘↵ to send), or approve as-is…" rows={2}
                        data-type="body-s"
                        className="w-full resize-none rounded-lg border border-outline-variant/60 bg-surface px-3 py-2 text-on-surface outline-none focus:border-primary" />
                      <div className="flex items-center gap-2">
                        <button type="button" disabled={busy} onClick={() => requestApprove(current)}
                          data-type="body-s"
                          className="inline-flex items-center gap-1.5 rounded-lg bg-primary px-3 py-1.5 text-on-primary disabled:opacity-50">
                          <Check size={14} /> Approve & continue
                        </button>
                        <button type="button" onClick={() => sendComment(current)}
                          {...unavailableWhen(!comment.trim(), 'Write a comment first', { busy })}
                          data-type="body-s"
                          className="inline-flex items-center gap-1.5 rounded-lg border border-outline-variant/60 px-3 py-1.5 text-on-surface-var disabled:opacity-40 aria-disabled:opacity-40 aria-disabled:cursor-not-allowed">
                          <MessageSquarePlus size={14} /> Send comment & redraft
                        </button>
                      </div>
                      {err && (
                        <p role="alert" data-type="body-s" style={{ color: 'var(--color-danger)' }}>{err}</p>
                      )}
                    </div>}
                  </>
                ) : capPaused && current.status === 'pending' ? (
                  <div className="flex flex-col items-start gap-xs">
                    <SpendCapPause reason={current.error ?? ''} settings={session?.paused?.settings}
                      onResume={retry} busy={busy} resumeLabel="Resume planning" />
                    {err && (
                      <p role="alert" data-type="body-s" style={{ color: 'var(--color-danger)' }}>{err}</p>
                    )}
                  </div>
                ) : stepFailed ? (
                  // The step's last pass ended with nothing usable and the server said why (the
                  // planner ran out of time, or wrote a file that is not valid JSON): say it now,
                  // rather than wait out the quiet clock below and guess.
                  <div data-type="body-s" className="flex flex-col items-start gap-xs">
                    <p className="inline-flex items-center gap-xs" style={withWeight({ color: 'var(--color-warn)' }, 550)}>
                      <AlertTriangle size={14} /> This step didn't produce a draft
                    </p>
                    <p className="text-on-surface-low">{current.error}</p>
                    <button type="button" disabled={busy} onClick={retry}
                      className="inline-flex items-center gap-xs rounded-lg border border-outline-variant/60 px-m py-xs text-on-surface-var disabled:opacity-50">
                      <RefreshCw size={13} /> Retry this step
                    </button>
                    {err && (
                      <p role="alert" data-type="body-s" style={{ color: 'var(--color-danger)' }}>{err}</p>
                    )}
                  </div>
                ) : stalled ? (
                  <div data-type="body-s" className="flex flex-col items-start gap-1.5">
                    <p className="text-on-surface-low">This step has been quiet for a while — the planner may still be working, or it may have errored / the model is unavailable. Retry only if it seems stuck.</p>
                    <button type="button" disabled={busy} onClick={retry}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-outline-variant/60 px-3 py-1.5 text-on-surface-var disabled:opacity-50">
                      <RefreshCw size={13} /> Retry this step
                    </button>
                    {err && (
                      <p role="alert" data-type="body-s" style={{ color: 'var(--color-danger)' }}>{err}</p>
                    )}
                  </div>
                ) : (
                  <div data-type="body-s" className="flex items-center gap-2 text-on-surface-low">
                    <Loader2 size={14} className="animate-spin text-primary" />
                    {current.comments?.length ? 'Re-drafting with your feedback…' : 'Drafting this step…'}
                  </div>
                )}
              </motion.div>
              )}
            </AnimatePresence>
            {/* Outside the step card: a refused edit is kept until the user reapplies or drops it,
                including after a redraft closed the editor or the walkthrough moved on — so it
                names its step rather than borrowing whichever card is current. */}
            <StaleWriteNotice guard={guard} what={`The step “${editedStep.current.title}”`} />
          </div>

          {/* SIDE RAIL: the planner's live activity — secondary, full-height, scrolls
              on its own. On narrow screens it drops below the plan, height-bounded. */}
          <aside className="flex min-h-0 shrink-0 flex-col rounded-xl border border-outline-variant/50 bg-surface-container/60 lg:w-[340px] max-lg:max-h-[34vh]">
            <div data-type="label-s" className="flex items-center gap-1.5 border-b border-outline-variant/40 px-3.5 py-2.5 text-on-surface-var" style={fvs(550)}>
              <FileSearch size={14} className="text-primary" /> {cfg.copy.activityLabel}
            </div>
            {/* Tool calls — the concrete steps — followed INLINE by the live message
                ticker (the agent's current sentence) where regular prose used to
                appear: a single shimmering line that swaps its text as the message
                streams. `overflow-x-hidden` + min-w-0/truncation keep the rail from
                ever scrolling sideways on a long tool detail or sentence. */}
            <div ref={feedRef} className="flex min-h-0 flex-1 flex-col gap-1 overflow-y-auto overflow-x-hidden px-3.5 py-3 text-[0.8125rem]">
              {lines.length === 0 && !ticker ? (
                <p className="text-on-surface-low">{cfg.copy.activityEmpty}</p>
              ) : (
                <>
                  {lines.map((l, i) => (
                    // Each concrete tool call rises+fades in as it lands — one signal
                    // per appended row (the streaming sentence ticker below is
                    // deliberately NOT re-mounted; it shimmers in place).
                    <motion.div key={i} variants={listItemEnter} initial="initial" animate="animate"
                      className="flex min-w-0 items-start gap-1.5">
                      <Wrench size={12} className="mt-0.5 shrink-0 text-on-surface-low" />
                      <span className="min-w-0 flex-1 break-words text-on-surface-low">
                        <b className="text-on-surface-var">{l.label}</b>{l.detail ? <> · <code data-type="caption" className="break-all text-on-surface-low/90">{l.detail}</code></> : ''}
                      </span>
                    </motion.div>
                  ))}
                  {ticker && (
                    <div className="flex min-w-0 items-start gap-1.5">
                      <Loader2 size={12} className="mt-0.5 shrink-0 animate-spin text-primary" />
                      <span key={ticker} data-type="body-s" className="text-shimmer min-w-0 flex-1 truncate" title={ticker}>{ticker}</span>
                    </div>
                  )}
                </>
              )}
            </div>
          </aside>
        </div>
      </div>
    </div>
  )
}

/** A labelled structured section within an artifact — shared by both features'
 *  artifact renderers. */
export function ArtifactSection({ icon, label, children }: { icon: React.ReactNode; label: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-1.5">
      <div data-type="caption" className="flex items-center gap-1.5 text-on-surface-var" style={fvs(600)}>{icon} {label}</div>
      {children}
    </div>
  )
}

/** Coercion helpers shared by the per-kind artifact renderers. */
export const artifactList = (v: unknown): Record<string, unknown>[] =>
  Array.isArray(v) ? v.filter((x) => x && typeof x === 'object') as Record<string, unknown>[] : []
export const artifactStrings = (v: unknown): string[] =>
  Array.isArray(v) ? (v as unknown[]).map((x) => typeof x === 'string' ? x : String((x as Record<string, unknown>)?.title ?? (x as Record<string, unknown>)?.text ?? '')).filter(Boolean) : []
