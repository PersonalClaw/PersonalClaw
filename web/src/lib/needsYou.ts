import type { InboxItem, SkillProposal, WaitingItem, WaitingList } from './api'
import {
  firstLine, inboxRaisedBy, isOpenStatus, isoSeconds, mirroredProposalId, named, proposalSummary,
  proposalTitle, sentenceStart,
} from './attentionLanes'

// ── Home's Needs you: the waiting list, then the Inbox's own asks ─────────────────────────────────
//
// Needs you is `GET /api/waiting` (#3888) in the order it is served: by consequence, then age, the
// one order Home, the buddy, the tray and the phone keep. Nothing here sorts those items again.
// After them come the two asks no work waits on, which the list leaves to the Inbox: a skill
// proposal waiting on a yes or no, and a note you wrote yourself. They follow every waiting item
// because answering them lets nothing run, oldest first, as the Inbox's own asks always were.
//
// A source the gateway could not read is carried as `unreadable`, so the view says it could not
// read it instead of drawing an empty group: an empty Needs you is this page's "all clear".

/** A skill proposal as Needs you reads it: its card, when the gateway wrote one, leads its card. */
export type ProposalInput = Pick<SkillProposal, 'id' | 'slug' | 'description' | 'created_at'>
  & Partial<Pick<SkillProposal, 'kind' | 'card' | 'accept_target' | 'target_resolves'>>

/** An Inbox row as Needs you reads it. */
export type NoteInput = Pick<
  InboxItem,
  'id' | 'item_kind' | 'status' | 'message' | 'context_summary' | 'created_at' | 'refs' | 'sender_name' | 'channel_name'
>

interface RowBase {
  /** Unique across the three origins: `${origin}:${id}`. */
  key: string
  title: string
  /** What raised it, in words: "Workflow · release", "Loop · Fix the README", "Skills". */
  raisedBy: string
  subtitle: string
}

/** One row of Needs you, carrying the one source object its answer acts on. */
export type NeedsYouRow =
  | (RowBase & { origin: 'waiting'; item: WaitingItem })
  | (RowBase & { origin: 'proposal'; proposal: ProposalInput; at: number | null })
  | (RowBase & { origin: 'note'; note: NoteInput; at: number | null })

function text(v: unknown): string {
  return typeof v === 'string' ? v : ''
}

function record(v: unknown): Record<string, unknown> {
  return v !== null && typeof v === 'object' && !Array.isArray(v) ? v as Record<string, unknown> : {}
}

/** The first question an agent's question card asks. */
function firstQuestion(brief: Record<string, unknown>): string {
  const qs = Array.isArray(brief.questions) ? brief.questions : []
  const q = record(qs[0])
  return firstLine(q.question) || firstLine(q.header)
}

/** A folder as a person reads it: under the home folder, from `~`. */
export function homeShort(dir: string): string {
  return dir.replace(/^\/(?:Users|home)\/[^/]+(?=\/|$)/, '~')
}

/** An Inbox row's two parts as its raiser wrote its body: the work's name, then what happened
 *  ("Release — investigate escalated"). A body with no name in it is all what happened. */
function nameAndWhat(body: unknown): { name: string; what: string } {
  const line = firstLine(body)
  const cut = line.indexOf(' \u2014 ')
  return cut === -1 ? { name: '', what: line } : { name: line.slice(0, cut).trim(), what: line.slice(cut + 3).trim() }
}

/** A waiting item's title, read off its own brief, in its source's words: a stalled or blocked loop
 *  and the asks only the Inbox raised from their own fields, never a kind-first title. */
export function waitingTitle(item: WaitingItem): string {
  const b = record(item.brief)
  switch (item.kind) {
    case 'approval': return firstLine(b.tool) || 'a tool'
    case 'question': return firstQuestion(b) || 'A question for you'
    case 'loop_question':
      if ('merge' in b) return 'Merge what the loop made?'
      if ('conflict' in b) return 'The loop’s work conflicts: redo it or drop it?'
      if (b.status === 'stagnant') return `${firstLine(b.name) || 'The loop'} has stalled`
      if (b.status === 'blocked') return `${firstLine(b.name) || 'The loop'} is blocked`
      return firstLine(b.question) || 'The loop asks you something'
    case 'folder_trust': return text(b.dir) ? `Trust ${homeShort(text(b.dir))}?` : 'Trust this folder?'
    case 'held_action': return firstLine(b.title) || 'An action waits for your OK'
    case 'declined_wait': {
      const { name } = nameAndWhat(b.body)
      return `${name || 'A run'} waits after you declined one of its steps`
    }
    case 'escalated_run': {
      const { name } = nameAndWhat(b.body)
      return `${name || 'A run'} stopped before it finished`
    }
    case 'gate': return firstLine(record(b.ask).prompt) || 'The run waits on you'
    case 'park': return firstLine(b.question) || firstLine(record(b.card).title) || 'The trigger waits on you'
    case 'browse_grant': return firstLine(b.task) || 'A browser task asks to go on'
    case 'plan_review': {
      const step = record(b.step)
      const what = firstLine(step.title) || firstLine(b.task) || firstLine(b.name)
      return what ? `Review the plan: ${what}` : 'Review the plan'
    }
    case 'bridge_confirmation': return firstLine(b.action) || 'An action asks to run'
    default: return firstLine(b.title) || 'Something waits on you'
  }
}

/** What raised a waiting item, in words. */
export function waitingRaisedBy(item: WaitingItem): string {
  const b = record(item.brief)
  switch (item.kind) {
    case 'approval': return sentenceStart(text(b.source_label))
    case 'question': return firstLine(b.asked_by)
    case 'loop_question': return named('Loop', b.name)
    case 'gate': return named('Workflow', b.workflow)
    case 'park': return named('Trigger', b.trigger_name)
    case 'browse_grant': return 'Browser'
    case 'plan_review': return item.work.startsWith('chat:') ? 'Chat' : named('Loop', b.name)
    case 'bridge_confirmation': return firstLine(b.asked_by) || 'Control bridge'
    case 'folder_trust': return 'Folder trust'
    case 'held_action': return named('Held for your OK', b.action_type)
    case 'declined_wait':
    case 'escalated_run': return b.loop_kind ? 'Loop' : 'Workflow run'
    default: return ''
  }
}

/** A waiting item's second line: what an approval is for, why a loop asks, what a grant reaches. */
export function waitingSubtitle(item: WaitingItem): string {
  const b = record(item.brief)
  switch (item.kind) {
    case 'approval': return firstLine(b.tool_purpose)
    case 'loop_question': return firstLine(b.why)
    case 'browse_grant': {
      // What the browse panel's grant card said, which this card now carries alone: the sites it
      // asks for (a list, which `firstLine` would read as nothing), and that silence refuses it.
      const sites = Array.isArray(b.scope) ? b.scope.filter((h): h is string => typeof h === 'string' && h.trim() !== '') : []
      return sites.length > 0
        ? `It acts as you in your own browser, on ${sites.join(', ')}. Not answering refuses it.`
        : 'It acts as you in your own browser, and names no site. Not answering refuses it.'
    }
    case 'plan_review': return firstLine(record(b.step).objective)
    case 'folder_trust':
    case 'held_action': return firstLine(b.body)
    case 'declined_wait':
    case 'escalated_run': return nameAndWhat(b.body).what
    default: return ''
  }
}

/** A note's one line under its headline, where its card has none (a row filed before cards): its
 *  message's next line (an Inbox row's message is its title, then its body), else its context when
 *  that says something other than the headline. */
function noteLine(note: NoteInput, title: string): string {
  const rest = typeof note.message === 'string' ? note.message.trim() : ''
  const cut = rest.indexOf('\n')
  const next = cut === -1 ? '' : firstLine(rest.slice(cut + 1))
  if (next && next !== title) return next
  const context = firstLine(note.context_summary)
  return context && context !== title ? context : ''
}

/** Every row of Needs you: the waiting items in the list's order, then the skill proposals and your
 *  notes, oldest first. Defended as if each argument came off a failed read: a non-array or a
 *  non-object element is skipped, never thrown on, since this runs on a render path. */
export function needsYou(
  list: WaitingList | null | undefined,
  items: NoteInput[] = [],
  proposals: ProposalInput[] = [],
): NeedsYouRow[] {
  const rows: NeedsYouRow[] = []
  for (const item of Array.isArray(list?.waiting) ? list.waiting : []) {
    if (item === null || typeof item !== 'object' || typeof item.id !== 'string' || item.id === '') continue
    rows.push({
      key: `waiting:${item.id}`,
      origin: 'waiting',
      title: waitingTitle(item),
      raisedBy: waitingRaisedBy(item),
      subtitle: waitingSubtitle(item),
      item,
    })
  }
  const asks: NeedsYouRow[] = []
  const proposalIds = new Set<string>()
  for (const p of Array.isArray(proposals) ? proposals : []) {
    if (p === null || typeof p !== 'object' || typeof p.id !== 'string' || p.id === '') continue
    if (typeof p.slug !== 'string' || p.slug === '') continue
    proposalIds.add(p.id)
    // It leads with what it changes, in the gateway's words (`card`); a proposal read before the
    // card existed says its slug and description, as it did.
    const card = p.card && typeof p.card === 'object' ? p.card : null
    asks.push({
      key: `proposal:${p.id}`,
      origin: 'proposal',
      title: card?.headline || proposalTitle(p),
      raisedBy: 'Skills',
      subtitle: card ? card.detail : proposalSummary(p),
      at: isoSeconds(p.created_at),
      proposal: p,
    })
  }
  for (const note of Array.isArray(items) ? items : []) {
    if (note === null || typeof note !== 'object' || typeof note.id !== 'string' || note.id === '') continue
    if (!isOpenStatus(note.status)) continue
    // A proposal's own Inbox row while the proposal is listed: the proposal is the card.
    if (note.item_kind === 'proposal' && proposalIds.has(mirroredProposalId(note))) continue
    if (note.item_kind !== 'user_note' && note.item_kind !== 'proposal') continue
    // A learning proposal's row carries its card (`refs.card`): its headline and its one line. A row
    // filed before it reads its message's first line, as it did.
    const card = record(record(note.refs).card)
    const learned = typeof card.headline === 'string' && card.headline !== ''
    const title = learned ? String(card.headline) : firstLine(note.message) || firstLine(note.context_summary) || '(no message)'
    asks.push({
      key: `note:${note.id}`,
      origin: 'note',
      title,
      raisedBy: note.item_kind === 'user_note' ? 'Your note' : inboxRaisedBy(note),
      subtitle: learned && typeof card.detail === 'string' ? card.detail : noteLine(note, title),
      at: typeof note.created_at === 'number' && Number.isFinite(note.created_at) ? note.created_at : null,
      note,
    })
  }
  asks.sort((a, b) => {
    const at = (r: NeedsYouRow) => (r.origin === 'waiting' ? null : r.at)
    const x = at(a)
    const y = at(b)
    if (x === null && y === null) return a.key < b.key ? -1 : a.key > b.key ? 1 : 0
    if (x === null) return 1
    if (y === null) return -1
    return x !== y ? x - y : a.key < b.key ? -1 : a.key > b.key ? 1 : 0
  })
  return [...rows, ...asks]
}
