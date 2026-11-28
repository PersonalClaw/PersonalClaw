import { describe, expect, it } from 'vitest'
import type { WaitingItem, WaitingList } from './api'
import { needsYou, waitingTitle, type NoteInput } from './needsYou'

// ── Needs you is the waiting list, in its order, then the Inbox's own asks ─────────────────────────
//
// The ids an answer posts with are read by the one parser every surface shares,
// `waitingAnswer.ts`, and held to its own test.

function waitingItem(over: Partial<WaitingItem> = {}): WaitingItem {
  return {
    id: 'approval:a1', kind: 'approval', work: 'chat:c1', session: 'c1',
    brief: { tool: 'shell.run', tool_purpose: 'List the folder', source_label: 'chat “Release notes”' },
    consequence: 'changes', risk: 'caution', asked_at: '2026-10-21T10:00:00Z', age_secs: 60,
    expires_at: null, current: true, interrupt: 'deliver', project_id: '', loop_kind: '',
    answer: { method: 'POST', path: '/api/approvals/a1/{answer}', takes: ['approve', 'reject'], body: {} },
    route: '#/chat/c1',
    ...over,
  }
}

const list = (...waiting: WaitingItem[]): WaitingList => ({ waiting, unreadable: [] })

const note = (over: Partial<NoteInput> = {}): NoteInput => ({
  id: 'n1', item_kind: 'user_note', status: 'pending', message: 'Call the bank', context_summary: '',
  created_at: 100, refs: {}, sender_name: '', channel_name: '', ...over,
})

describe('Needs you', () => {
  it('keeps the waiting list in the order it is served, never sorting it again', () => {
    // The list serves the broad-reach new item before the low-risk old one: consequence first.
    const destructive = waitingItem({ id: 'approval:new', consequence: 'destructive', age_secs: 5, answer: { method: 'POST', path: '/api/approvals/new/{answer}', takes: [], body: {} } })
    const old = waitingItem({ id: 'question:old', kind: 'question', consequence: 'asks', age_secs: 9000, brief: { questions: [{ question: 'Which branch?' }] } })
    const rows = needsYou(list(destructive, old))
    expect(rows.map((r) => r.key)).toEqual(['waiting:approval:new', 'waiting:question:old'])
    expect(rows[1].title).toBe('Which branch?')
  })

  it('puts the skill proposals and your notes after every waiting item, oldest first', () => {
    const rows = needsYou(
      list(waitingItem()),
      [note({ id: 'late', created_at: 300 }), note({ id: 'early', created_at: 200 })],
      [{ id: 'p1', slug: 'release-notes', description: 'Writes the notes', created_at: '1970-01-01T00:04:10Z' }],
    )
    expect(rows.map((r) => r.key)).toEqual(['waiting:approval:a1', 'note:early', 'proposal:p1', 'note:late'])
  })

  it('leaves out what the waiting list holds and what is not an ask', () => {
    const rows = needsYou(list(), [
      note({ id: 'mirror', item_kind: 'agent_request' }),
      note({ id: 'digest', item_kind: 'digest' }),
      note({ id: 'done', status: 'handled' }),
      note({ id: 'proposal-row', item_kind: 'proposal', refs: { skill_proposal: 'p1' } }),
    ], [{ id: 'p1', slug: 's', description: '', created_at: '' }])
    expect(rows.map((r) => r.key)).toEqual(['proposal:p1'])
  })

  it('names each kind by its own brief', () => {
    expect(waitingTitle(waitingItem({ kind: 'gate', brief: { workflow: 'release', ask: { prompt: 'Ship it?' } } }))).toBe('Ship it?')
    expect(waitingTitle(waitingItem({ kind: 'loop_question', brief: { name: 'Docs', merge: {} } }))).toBe('Merge what the loop made?')
    expect(waitingTitle(waitingItem({ kind: 'plan_review', brief: { step: { title: 'Split the module' } } }))).toBe('Review the plan: Split the module')
  })

  it('survives a list that is not one', () => {
    expect(needsYou(undefined)).toEqual([])
    expect(needsYou({ waiting: [null, 7, { id: '' }] } as unknown as WaitingList)).toEqual([])
  })
})

// A browser grant's card in Attention is where it is answered now that Home's Browse live view
// shows only while a browse runs (a run parked on a grant takes no step), so it says what the
// panel's card said: the sites the task asks for, and that not answering refuses it.
describe("a browser grant's card", () => {
  const grant = (scope: unknown) => waitingItem({
    id: 'browse_grant:g1', kind: 'browse_grant', work: '', session: '',
    brief: { task: 'Download my October invoices', scope, group: 'Download my October invoices' },
    route: '#/mission-control',
  })

  it('names the sites it asks for, and that silence refuses it', () => {
    const [row] = needsYou(list(grant(['billing.example.com', 'files.example.com'])))
    expect(row.title).toBe('Download my October invoices')
    expect(row.subtitle).toBe('It acts as you in your own browser, on billing.example.com, files.example.com. Not answering refuses it.')
  })

  it('says when it names no site, rather than listing none', () => {
    const [row] = needsYou(list(grant([])))
    expect(row.subtitle).toBe('It acts as you in your own browser, and names no site. Not answering refuses it.')
  })
})

describe('a note to review has one line under its headline', () => {
  it('a learning proposal reads its card\'s line', () => {
    const [row] = needsYou(list(), [note({ id: 'lp', item_kind: 'proposal', message: 'New template proposed\n\nNew template proposed · 3 steps',
      refs: { learning_proposal: 'p1', card: { headline: 'Draft the Friday status email', detail: '3 steps: Fetch → Group → Draft' } } })])
    expect(row.title).toBe('Draft the Friday status email')
    expect(row.subtitle).toBe('3 steps: Fetch → Group → Draft')
  })

  it('a row filed before cards reads its message\'s next line, its body', () => {
    const [row] = needsYou(list(), [note({ id: 'old', item_kind: 'proposal', message: 'Lessons to review\n\n3 lessons about git and Slack replies', refs: { learning_proposal: 'p2' } })])
    expect(row.title).toBe('Lessons to review')
    expect(row.subtitle).toBe('3 lessons about git and Slack replies')
  })

  it('one whose message is a single line reads its context, when that says something else', () => {
    const [row] = needsYou(list(), [note({ id: 'c', item_kind: 'proposal', message: 'Keep a weekly digest', context_summary: 'From your Monday chats' })])
    expect(row.subtitle).toBe('From your Monday chats')
    const [same] = needsYou(list(), [note({ id: 's', message: 'Call the bank', context_summary: 'Call the bank' })])
    expect(same.subtitle).toBe('')
  })

  it('🔴 one whose next line repeats its headline reads its context instead, or nothing when that repeats too', () => {
    // The next line says nothing the headline did not: the line under it is the context, when that
    // says something else, and else none, so the card never says one thing twice.
    const [row] = needsYou(list(), [note({ id: 'r', message: 'Call the bank\nCall the bank', context_summary: 'About the mortgage' })])
    expect(row.title).toBe('Call the bank')
    expect(row.subtitle).toBe('About the mortgage')
    const [both] = needsYou(list(), [note({ id: 'b', message: 'Call the bank\nCall the bank', context_summary: 'Call the bank' })])
    expect(both.subtitle).toBe('')
  })
})
