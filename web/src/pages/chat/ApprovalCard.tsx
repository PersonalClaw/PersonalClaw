import { useState, type ReactNode } from 'react'
import { withWeight } from '../../design/fontWeight'
import { Check, Ban, ShieldCheck, ShieldAlert, ShieldQuestion, AlertTriangle } from 'lucide-react'
import { ApprovalPrompt, type ApprovalForm } from '../../ui/ApprovalPrompt'
import { Segmented } from '../../ui/Segmented'
import { Checkbox } from '../../ui/forms'
import { TextLink } from '../../ui/TextLink'
import { Tooltip } from '../../ui/Tooltip'
import { expiryStamp, untilSentence } from '../../lib/epoch'
import { approvalOutcome } from './approvalOutcome'
import { confirmsOf, establishedFacets, mayDestroy, type BlastRadius } from './approvalMeta'
import type { ApprovalSegment } from './chatTypes'
import type { ApprovalDensity } from '../../ui/ApprovalPrompt'

// Risk indicator (tool risk taxonomy): a purely INFORMATIONAL chip so the human
// can weigh the decision — it does not gate (an explicit trust/YOLO still
// auto-approves everything). safe = established as a read; caution = a change, or an
// unclassified external tool; destructive = established to delete, or a tool that declares
// so; unchecked = a shell command the screen could not vouch for, so it can do anything the
// shell can — it is said to be exactly that, never "Safe" and never "Destructive".
const RISK_META = {
  safe: { label: 'Safe', icon: ShieldCheck, color: 'var(--color-ok)' },
  caution: { label: 'Caution', icon: AlertTriangle, color: 'var(--color-warn)' },
  destructive: { label: 'Destructive', icon: ShieldAlert, color: 'var(--color-danger)' },
  unchecked: { label: 'Not checked', icon: ShieldQuestion, color: 'var(--color-warn)' },
} as const

/** A chip's height: a floor its text sets, so text at 200% grows it rather than spilling out. */
const CHIP_HEIGHT = 'min-h-[1.125rem] py-px'

function RiskChip({ risk, themedTip = false }: { risk: NonNullable<ApprovalSegment['risk']>; themedTip?: boolean }) {
  const m = RISK_META[risk]
  if (!m) return null
  const Icon = m.icon
  const chip = (title?: string) => (
    // No aria-label: on a role-less span it is a PROHIBITED attribute (discarded, and axe
    // reports aria-prohibited-attr), and it was redundant anyway — the chip renders
    // `m.label` as visible text below, so the risk level is already in the a11y tree. The
    // `title` stays as the hover affordance that spells out "Risk: …" (the queue form's tip is
    // the themed `Tooltip` instead).
    <span data-type="caption" className={`inline-flex items-center gap-1 rounded-pill px-1.5 ${CHIP_HEIGHT} shrink-0`}
      title={title}
      style={withWeight({ background: `color-mix(in srgb, ${m.color} 16%, transparent)`, color: m.color }, 600)}>
      <Icon size={11} aria-hidden /> {m.label}
    </span>
  )
  if (!themedTip) return chip(`Risk: ${m.label}`)
  return (
    <Tooltip text={`Risk: ${m.label}`} describes={false}>
      {({ ref, onPointerEnter, onPointerLeave }) => (
        <span ref={ref} onPointerEnter={onPointerEnter} onPointerLeave={onPointerLeave} className="inline-flex">{chip()}</span>
      )}
    </Tooltip>
  )
}

/** Zone 3 of the brief — WHAT THIS CAN TOUCH.
 *
 *  Renders the ESTABLISHED facets of the radius the backend composed for this call
 *  (`approvalMeta.establishedFacets`), and renders nothing at all when it established
 *  nothing. Four "no" chips from an all-false radius would be a confident all-clear derived
 *  from zero evidence, so the renderer must not enumerate the facets with on/off states. The
 *  list is NAMED, and its name says these are the facts established rather than a full
 *  audit, because the absence of a chip is not a guarantee about the tool.
 */
function BlastRadiusChips({ radius, themedTip = false }: { radius?: BlastRadius; themedTip?: boolean }) {
  const facets = establishedFacets(radius)
  if (facets.length === 0) return null
  const look = `inline-flex items-center rounded-pill bg-surface-high px-1.5 ${CHIP_HEIGHT} text-on-surface-var`
  return (
    <ul aria-label="What this can touch, as far as we can establish"
      className="mt-1.5 flex list-none flex-wrap items-center gap-1 p-0">
      {facets.map((f) => (themedTip && f.detail ? (
        <Tooltip key={f.key} text={f.detail} describes={false}>
          {({ ref, onPointerEnter, onPointerLeave }) => (
            <li ref={ref} onPointerEnter={onPointerEnter} onPointerLeave={onPointerLeave} data-type="caption" className={look}>
              {f.label}
            </li>
          )}
        </Tooltip>
      ) : (
        <li key={f.key} title={themedTip ? undefined : f.detail} data-type="caption" className={look}>
          {f.label}
        </li>
      )))}
    </ul>
  )
}

// One vocabulary — a per-approval SCOPE choice (resolved with the user), not a mode
// toggle. `approved` = allow once; `trust` = allow all tools for THIS chat (session
// trust); `trust_agent` = always allow all tools for this agent (persists
// AgentProfile.approval_mode="auto") + this chat; `rejected` = deny.
type Action = 'approved' | 'rejected' | 'trust' | 'trust_agent'

/** Zone 4 of the brief — HOW FAR THE ANSWER REACHES.
 *
 *  `promise` is the load-bearing string: it is what the user is told will be remembered,
 *  so it must describe the backend action EXACTLY and claim nothing more. Each row cites
 *  the action it posts (`chat_handlers.api_chat_session_approve`).
 *
 *  The approval design names three scopes — `session`, `tool_always`, `no`. Two of them ship here.
 *  `tool_always` does NOT, because nothing in this codebase remembers a decision per TOOL:
 *  `trust`/`trust_agent`/`yolo` are all "every tool" at a widening blast radius, and
 *  `config.hooks.auto_approve_tools` (the one per-tool matcher, hooks.py:394) is pinned into
 *  a `HookManager` at gateway construction (gateway.py:662) with no write path, so writing
 *  it would keep asking until a restart. Labelling any of those "always allow this tool"
 *  would be a security-relevant lie about what a click did, so the option is absent and
 *  recorded as a remainder in the plan instead. Widening it into `trust` was the
 *  alternative, and it is the worse of the two by a distance.
 */
/** What no standing grant covers (`run_bounds`): said with every promise of "without asking". */
const STILL_ASKS = 'A command that reaches a host off your allowed hosts, or that deletes your home folder, the filesystem root or the working folder, still asks.'

const REMEMBER_SCOPES = [
  {
    key: 'once',
    label: 'Just this once',
    action: 'approved' as const,
    promise: () => 'Nothing is remembered. The next tool call asks again.',
  },
  {
    key: 'chat',
    label: 'This chat',
    action: 'trust' as const,
    // `trust` sets session._trust AND set_approval_policy(dashboard:<key>, "auto") — it is
    // not scoped to this tool, and saying "this tool" here would be the lie above.
    promise: () => `Every tool in this chat runs without asking, until you change it back. ${STILL_ASKS}`,
  },
  {
    key: 'agent',
    label: 'This agent',
    action: 'trust_agent' as const,
    // `trust_agent` additionally persists AgentProfile.approval_mode="auto" — WHEN it can.
    //
    // This promise is a FUNCTION of `seg.grantAgent` because the backend has two outcomes for
    // one click and used to state only the good one (#541). It persists onto the bound agent's
    // profile for an editable agent (including the implicit default, which IS the agent
    // running the chat) and degrades to session scope for a reserved system agent, a name with
    // no profile, or an ACP-bound chat — where it told `logger.info` and nothing else. So the
    // card said "in this chat and future ones" for a grant that expired with the session.
    //
    // Fixed on the COPY side, not by making the write path persist regardless: a reserved
    // agent's config is fixed by design and a nameless agent has no profile to write, so the
    // backend was right and the sentence was wrong. `chat_runner` now resolves the target at
    // prompt time and `api_chat_session_approve` reports what it actually did.
    //
    // Empty/absent ⇒ claim LESS. The degraded wording describes `trust`'s effect, which is
    // exactly what a non-persistable `trust_agent` does, so nothing is over- or under-stated.
    promise: (grantAgent: string) =>
      grantAgent
        ? `Saved on ${grantAgent}: every tool runs without asking, in this chat and future ones. ${STILL_ASKS}`
        : `This chat only — this chat has no saved agent profile, so nothing carries to future chats. ${STILL_ASKS}`,
  },
] as const

type RememberScope = (typeof REMEMBER_SCOPES)[number]['key']

/** Whose words the scopes are said in: a chat's, or a loop's (`pages/loops/LoopApprovals`). */
export type ScopeWords = 'chat' | 'loop'

/** The same three scopes and the same actions, said for a loop's worker or planner. `trust` on one
 *  reaches every worker of this run of the loop, and its planner's later passes, and ends with the
 *  run, a launch included (`loop/manager.grant_every_worker`); `trust_agent` saves on the agent as
 *  it does from a chat, and without a profile to save on it is that same run-long grant. */
const LOOP_SCOPE_WORDS: Record<RememberScope, { label: string; promise: (grantAgent: string) => string }> = {
  once: { label: 'Just this once', promise: () => 'Nothing is remembered. The next tool call asks again.' },
  chat: {
    label: 'This loop',
    promise: () => `Every worker of this loop, and its planner, runs its tools without asking until this run ends. A launch, a pause, a stop or a restart asks again. ${STILL_ASKS}`,
  },
  agent: {
    label: 'This agent',
    promise: (grantAgent: string) =>
      grantAgent
        ? `Saved on ${grantAgent}: every tool runs without asking, in this loop and in future chats and loops. ${STILL_ASKS}`
        : `This run of the loop only — its agent has no saved profile, so nothing carries past this run. ${STILL_ASKS}`,
  },
}

function wordsFor(scope: (typeof REMEMBER_SCOPES)[number], words: ScopeWords) {
  return words === 'loop' ? LOOP_SCOPE_WORDS[scope.key] : scope
}

/** Which scopes the card OFFERS for this call — the #506 rule on the approval surface.
 *
 *  The risk chip described and nothing gated: widening to a standing grant cost one click on a
 *  `destructive` tool exactly as it did on a `safe` read. A standing grant is the consequential
 *  half of this decision — it is what stops asking about every LATER call — so on a destructive
 *  call the two standing-grant scopes are withheld until the user unlocks them deliberately.
 *
 *  Allow-once is never withheld. The prompt must always be answerable at its narrowest scope in
 *  one click, or the gate becomes the outage: a permission surface a user cannot answer is worse
 *  than one that remembers too much. And the vocabulary stays a CLOSED set of three — this
 *  filters what is offered, it does not invent a fourth option.
 *
 *  `destructive` and `unchecked` (a shell command the screen could not vouch for), matching the
 *  route's own gate. An absent tier keeps every scope: legacy transcript rows and risk-less
 *  external tools must not be harder to answer than `bash`.
 *
 *  `alone`: no standing grant would answer the next call like it, so none is offered — a call
 *  that reaches a host off the allowed hosts or deletes a protected folder, and one someone else
 *  asked for. */
function offeredScopes(risk: ApprovalSegment['risk'], widened: boolean, alone: boolean) {
  if (alone) return [REMEMBER_SCOPES[0]]
  if (mayDestroy(risk) && !widened) return [REMEMBER_SCOPES[0]]
  return REMEMBER_SCOPES
}

/** Inline approval prompt — appears when the agent needs permission to run a tool.
 *
 *  The one approval card: the chat's transcript, a loop's cockpit, the workflow run page, Mission
 *  Control, Home's To triage and the Inbox all render it (the queue surfaces through
 *  `app/PendingApprovalCard`), so a call is shown the same way wherever it is answered: its tool
 *  and risk, what it can touch, its whole input a click away, and, away from the work that asked,
 *  where it came from.
 *
 *  A four-zone decision brief: WHAT (tool +
 *  arguments) · WHY (the runner's one-line purpose, when it supplied one) · WHAT IT CAN
 *  TOUCH (established blast-radius facets) · HOW FAR THE ANSWER REACHES (the
 *  remember-scope picker). Then one Allow and one Deny. Wires to
 *  POST /api/chat/sessions/{s}/approve {action, request_id}; once resolved it collapses to
 *  a quiet outcome line.
 *
 *  **The brief describes; it never advocates.** No zone says a call looks fine, nothing is
 *  recommended, no approve control is the visual primary, and nothing is focused or
 *  pre-submitted on arrival — the only thing preselected is the NARROWEST scope, which
 *  remembers nothing. A prompt that nudges is worse than no prompt: it trains the reflex it
 *  exists to interrupt. `ApprovalCard.test.tsx` holds that line mechanically.
 *
 *  The card CHROME (warn-tinted shell, the role=group/role=alert announcement, the tool +
 *  argument line, the action row) is `ui/ApprovalPrompt` — shared with the phone companion's
 *  approvals queue so the two surfaces that ask for permission cannot drift. What stays here
 *  is what is genuinely chat's: the transcript segment shape, the settled-outcome collapse,
 *  the risk chip, the blast-radius chips, and the chat-scoped trust vocabulary.
 */
export function ApprovalCard({
  seg, onAct, scopeWords = 'chat', answers = 'scoped', source, sourceHref, subject, busy, density, form = 'chat', tagEnd,
  answersReplacedBy, waitsUntil,
}: {
  seg: ApprovalSegment
  /** Returns the request when there is one: until it settles, a key press sends nothing more. */
  onAct: (id: string, action: Action) => void | Promise<unknown>
  /** The scopes' words: a chat's, or a loop's on the loop's own page. */
  scopeWords?: ScopeWords
  /** `scoped`: the remember-scope picker, for a surface that answers through the asking chat's
   *  own approve route. `once`: Allow and Deny for this call alone, for a surface that answers
   *  through the approvals queue (`POST /api/approvals/{id}/{action}`), which remembers nothing. */
  answers?: 'scoped' | 'once'
  /** Where the call came from (`PendingApproval.source_label`), on a surface that is not it. */
  source?: string
  /** Where that work opens, when this surface is not already it. */
  sourceHref?: string
  /** What the verbs' accessible names call this call, when the tool alone would not tell it from
   *  the cards beside it. */
  subject?: string
  /** An answer for this card is on its way. */
  busy?: boolean
  density?: ApprovalDensity
  /** `queue`: one card of a list (`ApprovalPrompt`'s queue form), its chips' tips themed. */
  form?: ApprovalForm
  /** The queue form's tag row end: the card's project chip and its time left. */
  tagEnd?: ReactNode
  /** The queue form only: what stands where its answers were (`ApprovalPrompt`). */
  answersReplacedBy?: ReactNode
  /** When it stops waiting for an answer, which then counts as no (`workPhase.waitsUntil`). A queue
   *  says its own time left (`tagEnd`). */
  waitsUntil?: string
}) {
  // The narrowest scope is the initial one: a click on Allow with nothing else touched
  // grants once and remembers nothing. Broadening is always a deliberate act.
  const [scope, setScope] = useState<RememberScope>('once')
  // The destructive-call unlock (#506). Starts closed, so the standing-grant scopes are not
  // merely un-selected but un-offered until the user asks for them.
  const [widened, setWidened] = useState(false)
  // No autonomy rung here. A rung is declared per ACTION PROVIDER, the thing a trigger or hook
  // dispatches (`lib/rungs.providerRungIndex`), and a tool call dispatches none, so no rung
  // describes it. Looking the tool's name up in the ladder is what put "runs on its own" on a
  // `bash` call waiting for this very answer: `bash` is also an action provider's name.
  if (seg.resolved) {
    // Every outcome the backend persists is mapped EXPLICITLY (approvalOutcome), not
    // inferred from `!== 'approved'`: the trust/YOLO grants are approvals, and testing
    // inequality against one value collapsed all three into "denied" — the transcript
    // misreporting a security decision it is the permanent record of.
    const { label, icon: Icon, tone } = approvalOutcome(seg.resolved)
    return (
      <div data-type="caption" className="my-1 flex items-center gap-1.5" style={{ color: tone }}>
        <Icon size={13} aria-hidden />
        <span>{seg.tool} — {label}{seg.detail ? ` · ${seg.detail}` : ''}</span>
      </div>
    )
  }
  // Resolve against what is actually OFFERED, not the whole vocabulary. That is what makes
  // un-ticking the unlock fall back to Allow-once instead of leaving a withdrawn standing
  // grant selected — a scope the user can no longer see must not be the one Allow posts.
  // A call reaching a host off the allowed hosts, or deleting a protected folder, is asked about
  // whatever a grant says, so no standing grant is offered for it: one would promise a "without
  // asking" it cannot keep.
  // So is a call someone else asked for: none of her standing grants would answer the next one.
  // An ask for a project's secret file has two answers, Allow for this session and Deny
  // (`secret_file_grants`): no scope is offered, and its Allow is the backend's plain approve.
  const once = answers === 'once' || Boolean(seg.secretFile)
  const offered = once
    ? [REMEMBER_SCOPES[0]]
    : offeredScopes(seg.risk, widened, Boolean(seg.reach || seg.askedFor))
  const chosen = offered.find((s) => s.key === scope) ?? offered[0]
  const chosenWords = wordsFor(chosen, scopeWords)
  const promise = chosenWords.promise(seg.grantAgent || '')
  const named = subject || seg.tool
  return (
    <ApprovalPrompt
      // One prompt per request: a decision it keeps (`ApprovalChoice.onClick`) never carries over to
      // another request drawn in the same place.
      key={seg.id}
      density={density}
      form={form}
      tagEnd={tagEnd}
      answersReplacedBy={answersReplacedBy}
      // A segment built without the field (an older build's) fails closed (`confirmsOf`).
      confirms={seg.confirms ?? confirmsOf(undefined, seg.risk)}
      tool={seg.tool}
      args={seg.input}
      purpose={seg.purpose}
      source={source}
      sourceHref={sourceHref}
      badge={seg.risk ? <RiskChip risk={seg.risk} themedTip /> : undefined}
      meta={<>
        <BlastRadiusChips radius={seg.blastRadius} themedTip />
        {seg.reach && <p data-type="caption" className="mt-xs text-on-surface-var">{seg.reach}</p>}
        {/* Who asked for the turn when it was not her, on every surface the call is asked on. */}
        {seg.askedFor && <p data-type="caption" className="mt-xs text-on-surface-var">{seg.askedFor}</p>}
        {/* What a Deny does when it is more than declining this call — an agent CLI that can
            refuse it only by ending its turn — read before either verb, on every surface. */}
        {seg.denyEffect && <p data-type="caption" className="mt-xs text-on-surface-low">{seg.denyEffect}</p>}
        {/* A time of day, not a countdown: it stands still, so nothing is read out again. */}
        {expiryStamp(waitsUntil) && (
          <p data-type="caption" className="mt-xs text-on-surface-low">
            {untilSentence('It waits for your answer', waitsUntil, ' until ')} Unanswered by then, it counts as no.{' '}
            <TextLink href="#/settings/agent" ink="emphasis">Change how long approvals wait</TextLink>
          </p>
        )}
      </>}
      scope={
        once ? undefined : <div className="mt-2 flex flex-col gap-1">
          <div className="flex flex-wrap items-center gap-2">
            <span data-type="caption" className="text-on-surface-low">Remember this choice</span>
            <Segmented size="sm" ariaLabel="Remember this choice"
              options={offered.map((s) => {
                const w = wordsFor(s, scopeWords)
                return { key: s.key, label: w.label, title: w.promise(seg.grantAgent || '') }
              })}
              value={chosen.key} onChange={(k) => setScope(k as RememberScope)} />
          </div>
          {/* The promise, in plain sight rather than only in a tooltip: a scope the user
              cannot read is a scope they cannot consent to. Announced politely (not
              assertively) because the user caused the change by choosing it. */}
          <p aria-live="polite" data-type="caption" className="text-on-surface-low">{promise}</p>
          {mayDestroy(seg.risk) && !seg.reach && !seg.askedFor && (
            // The extra rung, and it states the CONSEQUENCE rather than the risk — the chip
            // above already names the tier, and "destructive" is not what the user is
            // deciding here. What they are deciding is whether future destructive calls stop
            // asking. Not advocacy: it describes what ticking it makes possible and
            // recommends nothing.
            <label className="mt-0.5 flex items-start gap-1.5 text-on-surface-low" data-type="caption">
              <Checkbox checked={widened} onChange={setWidened}
                ariaLabel={`Offer standing grants for this ${seg.risk === 'unchecked' ? 'unchecked' : 'destructive'} call`} />
              <span>Remember beyond this one call — later destructive calls would then run without asking.</span>
            </label>
          )}
        </div>
      }
      choices={[
        // Neither verb is the primary tier. `tone: 'primary'` would paint Allow as the
        // recommended action — the advocacy this surface must not do — so Allow is neutral
        // and Deny keeps the tinted danger edge it has always had. The accessible name
        // carries the scope, because "Allow" alone does not say how far the answer reaches.
        {
          key: 'allow', icon: Check, label: seg.secretFile ? 'Allow for this session' : 'Allow', approves: true,
          // The SAME promise string the visible line shows, not a second copy of it: a
          // truthful sentence beside an over-claiming accessible name is the same defect for
          // the user who only hears one of them (#541).
          // With no picker (`once`) there is no scope to name: the call alone is answered, or for
          // a secret file, this file for this chat until it ends.
          name: seg.secretFile ? `Allow ${named} for this session`
            : once ? `Allow ${named}` : `Allow ${named} — ${chosenWords.label.toLowerCase()}: ${promise}`,
          busy,
          onClick: () => onAct(seg.id, chosen.action),
        },
        {
          key: 'rejected', icon: Ban, label: 'Deny', tone: 'danger',
          // Deny is single-shot whatever the scope says: no backend action persists a
          // refusal, so the name states that rather than letting the picker imply it. And when
          // a Deny ends the agent's turn, the name says so too, as the visible line does.
          name: (once ? `Deny ${named}` : `Deny ${named} — nothing is remembered`)
            + (seg.denyEffect ? `. ${seg.denyEffect}` : ''),
          busy,
          onClick: () => onAct(seg.id, 'rejected'),
        },
      ]}
    />
  )
}

// Exported for the test that enumerates the scope vocabulary as a CLOSED set: every option
// must map to a distinct action `api_chat_session_approve` already implements, and no
// option may promise a persistence the backend does not perform.
export { REMEMBER_SCOPES, LOOP_SCOPE_WORDS, type RememberScope }
