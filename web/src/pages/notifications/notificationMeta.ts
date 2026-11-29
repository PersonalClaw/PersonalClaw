import { Bell, BellRing, CheckCircle2, Clock, Webhook, Bot, Server, HeartPulse, Info, AlertTriangle, Target, XCircle, Newspaper, MessageSquare, MessageCircle, Activity, Lightbulb, Archive, Route, HelpCircle, PauseCircle, ShieldQuestion, ShieldOff, ShieldX, RefreshCw, Receipt, UserRound, StickyNote, CalendarClock } from 'lucide-react'
import type { LucideIcon } from 'lucide-react'
import type { NotificationItem } from '../../lib/api'
import { epochSeconds } from '../../lib/epoch'
import { phaseColor } from '../../lib/workPhase'

// ── kind → icon + tone (the `kind`s the backend actually emits) ──
//
// Every key here is a wire string reachable from `src/personalclaw/notification_kinds.py`
// — i.e. a registered kind's bare `kind`, plus the `_LEGACY_FLAT` / `_ATTENTION_FLAT`
// strings emitters actually pass to `state.notify()`. Labels are the registry's own
// declared display names, NOT invented here: a kind whose label this map lacks used to
// fall through to the raw lowercase key, so the filter row read "Info", "Subagent",
// "Success" beside a bare "proposal". The registry is the authority for the wording; if
// you add a kind there, add its row here with the SAME label.
export interface KindMeta { label: string; icon: LucideIcon; tone: string }
//: A kind that is a phase of some work (an agent's request for her yes, a loop running, finishing
//: or failing, a job failing) is painted in that phase's tone (`lib/workPhase`, #3833).
const KINDS: Record<string, KindMeta> = {
  cron: { label: 'Scheduled job result', icon: Clock, tone: 'var(--color-info)' },
  schedule: { label: 'Scheduled job result', icon: Clock, tone: 'var(--color-info)' },
  result: { label: 'Scheduled job result', icon: CheckCircle2, tone: 'var(--color-ok)' },
  // cron/failed's own wire string (#415). The kind had no emitter after the ScheduleService
  // removal — scheduled-job failures arrived as `error` and were indistinguishable from any other
  // system error — so the trigger substrate now emits this pair for a CLOCK trigger that breaks.
  cron_failed: { label: 'Scheduled job failed', icon: XCircle, tone: phaseColor('error') },
  // cron/trigger_import — the triggers an upgrade brought over from an older version and left
  // switched off until the owner reviews them. Warn tone: they have stopped, and only the owner
  // can start them again.
  trigger_import: { label: 'Triggers brought over for review', icon: ShieldQuestion, tone: 'var(--color-warn)' },
  // cron/run_review — what a restart, a stop or a sleep left undone: missed slots and runs cut off, each
  // waiting on the Triggers page's review. Warn tone: they did not run, and only the owner decides
  // whether they run now.
  run_review: { label: 'Missed or interrupted runs to review', icon: Clock, tone: 'var(--color-warn)' },
  hook: { label: 'Trigger fired', icon: Webhook, tone: 'var(--color-primary)' },
  fired: { label: 'Trigger fired', icon: Webhook, tone: 'var(--color-primary)' },
  agent: { label: 'Agent message', icon: Bot, tone: 'var(--color-primary)' },
  subagent: { label: 'Subagent update', icon: Bot, tone: 'var(--color-primary)' },
  message: { label: 'Agent message', icon: MessageSquare, tone: 'var(--color-on-surface-low)' },
  agent_request: { label: 'Agent request', icon: ShieldQuestion, tone: phaseColor('approval') },
  // system/auto_denied: a call denied with no answer — an approval nobody answered in time,
  // or one an unattended run could not ask about. Warn: work the user asked for did not happen.
  auto_denied: { label: 'Skipped: no one answered', icon: ShieldX, tone: 'var(--color-warn)' },
  // agent/room_paused. Its bare kind IS its wire string — no legacy flat
  // name existed — so one row covers both. Info tone, not warn: the room reached the round
  // budget the user configured, so nothing failed and nothing is at risk, and it resumes on
  // their next message. Warn is reserved here for rows where something has already gone wrong.
  room_paused: { label: 'Agents waiting for you in a room', icon: PauseCircle, tone: 'var(--color-info)' },
  heartbeat: { label: 'Heartbeat', icon: HeartPulse, tone: 'var(--color-info)' },
  status: { label: 'Heartbeat', icon: HeartPulse, tone: 'var(--color-info)' },
  inbox_alert: { label: 'Inbox alert', icon: BellRing, tone: 'var(--color-warn)' },
  alert: { label: 'Inbox alert', icon: BellRing, tone: 'var(--color-warn)' },
  loop: { label: 'Loop progress', icon: Target, tone: phaseColor('thinking') },
  complete: { label: 'Loop complete', icon: CheckCircle2, tone: phaseColor('done') },
  // The loop watchdog's OWN wire strings (#341). It used to pass `success`/`error`, so a loop
  // outcome was labelled "Success"/"System error" here and governed by a `system/*` rule; these
  // are the strings it emits now, and the rows that make the `loop/*` matrix controls real.
  loop_complete: { label: 'Loop complete', icon: CheckCircle2, tone: phaseColor('done') },
  loop_failed: { label: 'Loop failed', icon: XCircle, tone: phaseColor('error') },
  // The bare kind is registered under BOTH loop/failed ("Loop failed") and cron/failed
  // ("Scheduled job failed"), and keyed by bare kind alone this map cannot express both. The loop
  // wording wins because its sibling bare kinds (complete/progress) are both loop-domain.
  // Neither pair emits the bare form any more — both have a distinct wire string above — so this
  // row exists for notifications persisted by an older build, and the log is append-only.
  failed: { label: 'Loop failed', icon: XCircle, tone: 'var(--color-danger)' },
  needs_input: { label: 'Loop needs your input', icon: HelpCircle, tone: 'var(--color-warn)' },
  progress: { label: 'Loop progress', icon: Activity, tone: 'var(--color-info)' },
  proposal: { label: 'Skill proposal', icon: Lightbulb, tone: 'var(--color-primary)' },
  // guardrails/autonomy_revocation (mechanical revocation). Warn tone, like the other
  // rows the user has to act on: the floor has already dropped and only they can re-grant it.
  autonomy_revocation: { label: 'Autonomy taken back', icon: ShieldOff, tone: 'var(--color-warn)' },
  // Their own rows, because the backend now emits distinct wire strings for them. Without an
  // entry each would fall to `kindMeta`'s default and display the raw wire value.
  learning_proposal: { label: 'Learning proposal', icon: Lightbulb, tone: 'var(--color-primary)' },
  planning_proposal: { label: 'Planning proposal', icon: Lightbulb, tone: 'var(--color-primary)' },
  digest: { label: 'Daily digest', icon: Newspaper, tone: 'var(--color-on-surface-low)' },
  // system/usage_recap. Its bare kind IS its wire string, so one row covers both.
  usage_recap: { label: 'Monthly usage recap', icon: Receipt, tone: 'var(--color-on-surface-low)' },
  // approval/requested. Its wire string is `approval`, and it is the
  // row that makes "send blocked runs to my phone" a tickable choice in the rules matrix.
  // `ShieldQuestion` + warn to match `ApprovalPrompt`'s own chrome — the same event, so it
  // must not be a different colour in the feed than it is on the card.
  approval: { label: 'Approval needed', icon: ShieldQuestion, tone: 'var(--color-warn)' },
  // tasks/due — a task's due date is coming. Its wire string is `task_due`. Info tone: a
  // reminder, not a warning; nothing has failed yet.
  task_due: { label: 'Task due', icon: CalendarClock, tone: 'var(--color-info)' },
  // mcp/description_changed — a server whose read-only labels she does not trust changed what one
  // of its tools says. Info tone: nothing ran and nothing failed; a description is text the model
  // reads, and the note opens the Tools page on that server.
  mcp_description_changed: { label: "A tool's description changed", icon: Server, tone: 'var(--color-info)' },
  // The four decisions that were plain `warning`s: each waits on her (Allow or Deny, a raised
  // budget, a sign-in, an approval). The approval tone for the two she answers, warn for the two
  // where work has stopped.
  // channel/unknown_sender — an unpaired sender waiting on her Allow or Deny.
  unknown_sender: { label: 'Someone new wrote to you', icon: UserRound, tone: phaseColor('approval') },
  // cron/budget_paused — automations paused by the spend ceiling until it resets or she raises it.
  budget_paused: { label: 'Automations paused by the budget', icon: PauseCircle, tone: 'var(--color-warn)' },
  // mcp/sign_in_ended — a server's sign-in ended; its tools stop until she signs in again.
  mcp_sign_in_ended: { label: 'A tool server signed out', icon: Server, tone: 'var(--color-warn)' },
  // guardrails/action_held — an unattended action the denylist held for her approval.
  action_held: { label: 'Action held for your approval', icon: ShieldQuestion, tone: phaseColor('approval') },
  // knowledge/research_finding. Newspaper like the digest — both are written
  // output — but the primary tone, not the low one: a finding is a thing to read, whereas
  // the digest is the wrapper it may arrive in.
  research_finding: { label: 'Research report finding', icon: Newspaper, tone: 'var(--color-primary)' },
  // learning/report — the periodic identity report. Its bare kind IS its wire
  // string (no legacy flat name existed), so one row covers both. UserRound rather than a
  // Newspaper: the digest and a research finding are output ABOUT the world, this one is
  // about the reader.
  report: { label: 'Identity report', icon: UserRound, tone: 'var(--color-primary)' },
  // apps/update — bare kind `update` (persisted history) + the `app_update` wire string
  // emit_attention_item actually hands state.notify(). Both map to the registry's label.
  update: { label: 'App update available', icon: RefreshCw, tone: 'var(--color-primary)' },
  app_update: { label: 'App update available', icon: RefreshCw, tone: 'var(--color-primary)' },
  // user/note. ONLY the `user_note` wire string, not a bare `note` row: the
  // registry maps `user_note` to the pair, and `kind_for_legacy_pair` therefore never
  // emits the bare kind for it. A `note` row would be a key nothing can resolve.
  // Defaults to `badge` server-side, so this label is read in the notification LIST rather
  // than a toast — which is why it says whose note it is.
  user_note: { label: 'Note you captured', icon: StickyNote, tone: 'var(--color-primary)' },
  session: { label: 'Session notice', icon: MessageCircle, tone: 'var(--color-on-surface-low)' },
  retire: { label: 'Forgot something it learned', icon: Archive, tone: 'var(--color-primary)' },
  feedback_retire: { label: 'Forgot something it learned', icon: Archive, tone: 'var(--color-primary)' },
  route_drift: { label: "An app's pages changed", icon: Route, tone: 'var(--color-primary)' },
  'app.route.drift': { label: "An app's pages changed", icon: Route, tone: 'var(--color-primary)' },
  success: { label: 'Success', icon: CheckCircle2, tone: 'var(--color-ok)' },
  warning: { label: 'System warning', icon: AlertTriangle, tone: 'var(--color-warn)' },
  error: { label: 'System error', icon: AlertTriangle, tone: 'var(--color-danger)' },
  info: { label: 'Notice', icon: Info, tone: 'var(--color-on-surface-low)' },
  generic: { label: 'Other', icon: Bell, tone: 'var(--color-on-surface-low)' },
}
// The fallback is KEPT deliberately: the backend registry is fail-OPEN (an unregistered
// pair still delivers, as system/generic), so a kind added backend-side before this map
// learns about it must still render something usable rather than crash or vanish.
export function kindMeta(kind: string): KindMeta {
  return KINDS[kind] ?? { label: kind || 'Notification', icon: Bell, tone: 'var(--color-primary)' }
}

/** What a notification is, for a surface that shows one: its kind's row above, or, for a kind this
 *  map has no row for, the name its registration declares, which the note carries (`kind_label`).
 *  An app's proposal kind is one per app (`app:<name>/proposal:<suffix>`, named in the words its
 *  manifest declared), so no row here could name it, and its raw wire string is what the page
 *  used to show. A proposal wears the proposal icon whichever app raised it. */
export function noteMeta(n: Pick<NotificationItem, 'kind' | 'kind_label' | 'item_kind'>): KindMeta {
  const known = KINDS[n.kind]
  if (known) return known
  const fallback = kindMeta(n.kind)
  return {
    label: n.kind_label || fallback.label,
    icon: n.item_kind === 'proposal' ? Lightbulb : fallback.icon,
    tone: fallback.tone,
  }
}

// ── shared visual helpers (consolidation) ──
// The tinted icon-chip background was duplicated verbatim across NotificationsPage
// (Row) and NotificationBell (ShadeRow). Centralize the EXACT same value so the
// pattern has one home. `tone` is a kindMeta().tone (already a CSS var / color
// token), so this stays token-routed.
//
// The rail that used to live here as `unreadRail()` moved to `UnreadRail.tsx`: it had
// to stop being an inline box-shadow, which was silently suppressing both rows' focus
// ring. Same two consumers, same one home, a property that no longer collides.

/** Tinted background for a kind's icon chip (16% of the tone over transparent). */
export function toneChipBg(tone: string): string {
  return `color-mix(in srgb, ${tone} 16%, transparent)`
}

/** Distinct kinds present in a list, for the filter row: each kind's key and the first note of it,
 *  whose `noteMeta` names the kind. */
export function kindsPresent(items: NotificationItem[]): Array<{ kind: string; note: NotificationItem }> {
  const seen = new Map<string, NotificationItem>()
  for (const n of items) {
    const kind = n.kind || 'info'
    if (!seen.has(kind)) seen.set(kind, n)
  }
  return [...seen].map(([kind, note]) => ({ kind, note }))
}

// ── time bucketing for grouped display ──
export type Bucket = 'Today' | 'Yesterday' | 'Earlier'
/** A note's `ts` in epoch MILLISECONDS, or NaN — through the canonical reading (`epochSeconds`). */
function noteMs(iso: string): number {
  const secs = epochSeconds(iso)
  return secs === undefined ? NaN : secs * 1000
}
export function bucketOf(iso: string, now: number): Bucket {
  const t = noteMs(iso)
  if (Number.isNaN(t)) return 'Earlier'
  const startOfToday = new Date(now); startOfToday.setHours(0, 0, 0, 0)
  if (t >= startOfToday.getTime()) return 'Today'
  if (t >= startOfToday.getTime() - 86400_000) return 'Yesterday'
  return 'Earlier'
}
export const BUCKET_ORDER: Bucket[] = ['Today', 'Yesterday', 'Earlier']

export function relTime(iso: string, now: number): string {
  const t = noteMs(iso); if (Number.isNaN(t)) return ''
  const s = Math.max(0, (now - t) / 1000)
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.floor(s / 60)}m ago`
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`
  return `${Math.floor(s / 86400)}d ago`
}
export function clockTime(iso: string): string {
  const t = noteMs(iso); if (Number.isNaN(t)) return ''
  return new Date(t).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
}

/** Where a notification's `statusUrl` leads, as an in-app route plus the words for the button —
 *  or null when it names nowhere this app can go.
 *
 *  🔴 WHY THIS EXISTS. Every trigger fire's note has carried `statusUrl: "#/triggers?open=…"`,
 *  and nothing in the SPA read it: the detail panel offered Mark read and Delete, so a note
 *  about an automation was a dead end with no way back to the automation.
 *
 *  🔴 IN-APP ROUTES ONLY, BY CONSTRUCTION. `statusUrl` rides the note's `meta`, and `notify` is the
 *  choke point for every emitter — app bundles included — so this is caller-controlled text. Only
 *  a value that begins `#/` is accepted, and what is returned is the route AFTER it, which
 *  `navigate` re-prefixes with `#/`: there is no branch that can produce a scheme, a host, or a
 *  `javascript:` href, because nothing here ever becomes an href at all. */
export function notificationLink(n: Pick<NotificationItem, 'statusUrl'>): { label: string; path: string } | null {
  const raw = typeof n.statusUrl === 'string' ? n.statusUrl : ''
  if (!raw.startsWith('#/')) return null
  const path = raw.slice(2)
  const route = path.split(/[/?]/)[0]
  if (!route) return null
  if (route === 'triggers') return { label: /[?&]open=/.test(path) ? 'Open trigger' : 'Open triggers', path }
  if (route === 'tasks') return { label: /[?&]open=/.test(path) ? 'Open task' : 'Open tasks', path }
  if (path.startsWith('workflows/runs/')) return { label: 'Open run', path }
  return { label: 'Open', path }
}

/** The Inbox's filter that lists this feed (#3818). The feed had a page of its own,
 *  `#/notifications`, and is a filter of the Inbox now: `#/inbox?filter=notifications`, its own
 *  narrowing (unread, or one kind) under `show`, and the note it has open under `open`, as an
 *  item's is. The old address and its keys retire to it through `app/routeRedirects.ts`. */
export const NOTIFICATIONS_FILTER = 'notifications'

/** The Notifications filter's address, after `#/`, on the note `ts` names when given. */
export function notificationsAddress(ts?: string): string {
  return `inbox?filter=${NOTIFICATIONS_FILTER}${ts ? `&open=${encodeURIComponent(ts)}` : ''}`
}

/** A note body's first line that says something: a blank line and a bare fence line (```lang) are
 *  skipped. Uncut by default: a row renders it whole and its CSS cuts it; a caller that has to cut
 *  a string itself passes `max`. */
export function firstLine(body: string, max = Infinity): string {
  const line = (body || '').split('\n').find((l) => l.trim() && !/^\s{0,3}(?:`{3,}|~{3,})[^`]*$/.test(l)) ?? ''
  return line.length > max ? line.slice(0, max) + '…' : line
}
