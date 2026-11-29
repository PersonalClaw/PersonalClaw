import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import { InboxPage } from './InboxPage'
import type { InboxItem, InboxStatus } from '../../lib/api'
import { findHeaderFilter } from '../../test/headerFilter'
import { ELSEWHERE_KINDS, isYourInboxes } from './inboxMeta'

// ── The Inbox is for the inboxes you connect ─────────────────────────────────────────────────────
//
// An app's update notice and the questions, requests and proposals Needs you already holds were
// all listed in the Inbox too: a second nudge for each, crowding out the mail, mentions and notes
// the Inbox is for. They are left out by default now, the header counts what is shown, and the
// Kind filter brings them back ("Every kind", or a kind of its own).

function row(id: string, over: Partial<InboxItem> & { item_kind?: string }): InboxItem {
  return {
    id, channel: 'agent', channel_name: '', thread_ts: null,
    message: `row ${id}`, sender_id: 's', sender_name: 'Sender',
    classification: 'needs_reply', confidence: 'high', draft: '', status: 'pending',
    created_at: 1000, source: 'native', can_reply: false, refs: {},
    ...over,
  } as unknown as InboxItem
}

const ITEMS: InboxItem[] = [
  row('mail', { item_kind: 'email', message: 'Can you send the slides by Friday?', can_reply: true, sender_name: 'Pat Example' }),
  row('note', { item_kind: 'user_note', message: 'Buy stamps on the way home', sender_name: 'user' }),
  row('update', { item_kind: 'system', message: 'Update available for Weather', sender_name: 'apps' }),
  row('question', { item_kind: 'needs_input', message: 'Which branch should the release go out from?', sender_name: 'loop' }),
  row('request', { item_kind: 'agent_request', message: 'Allow npm publish in Rooftop?', sender_name: 'agent' }),
  row('proposal', { item_kind: 'proposal', message: 'A release checklist template', sender_name: 'learning' }),
]

/** What the inbox read answers; a test may narrow it. */
let current = ITEMS
beforeEach(() => { current = ITEMS })

const STATUS: InboxStatus = {
  enabled: true, open_count: ITEMS.length, total_count: ITEMS.length, health: { running: true },
  sources: [], watched_channels: [],
}

vi.mock('../../lib/api', () => ({
  api: {
    inbox: () => Promise.resolve(current),
    inboxStatus: () => Promise.resolve(STATUS),
    markInboxSeen: () => Promise.resolve({ ok: true, seen: 0 }),
    openInboxItem: () => Promise.resolve({ ok: true }),
    dismissAllInbox: () => Promise.resolve({ ok: true, dismissed: 0 }),
    restartInbox: () => Promise.resolve({ ok: true }),
  },
}))
vi.mock('../../lib/useChatSocket', () => ({ useChatSocket: () => {} }))
vi.mock('./InboxDetail', () => ({ InboxDetail: () => null }))
vi.mock('./InboxSettingsPanel', () => ({ InboxSettingsPanel: () => null }))
vi.mock('./ProposalsLens', () => ({ ProposalsLens: () => null }))
vi.mock('./TriageDigestCard', () => ({ TriageDigestCard: () => null }))

const renderInbox = (query: Record<string, string> = {}) => render(<InboxPage query={query} setQuery={vi.fn()} navigate={() => {}} />)
const shown = (...ids: string[]) => ids.filter((id) => screen.queryByText(ITEMS.find((it) => it.id === id)!.message))

describe('the Inbox by default', () => {
  it('lists the inboxes you connect and your notes, not notices or what Needs you holds', async () => {
    renderInbox()
    await screen.findByText('Buy stamps on the way home')
    expect(shown('mail', 'note', 'update', 'question', 'request', 'proposal')).toEqual(['mail', 'note'])
  })

  it('counts in its header what it shows', async () => {
    renderInbox()
    await screen.findByText('Buy stamps on the way home')
    expect(screen.getByText('2 open · 2 total')).toBeTruthy()
  })

  it('offers the rest behind its Kind filter', async () => {
    renderInbox()
    await screen.findByText('Buy stamps on the way home')
    fireEvent.click(await findHeaderFilter())
    expect(await screen.findByRole('button', { name: /Your inboxes/ })).toBeTruthy()
    expect(screen.getByRole('button', { name: /Every kind/ })).toBeTruthy()
  })
})

describe('the Kind filter brings them back', () => {
  it('Every kind lists every row, and the header counts every row', async () => {
    renderInbox({ kind: 'all' })
    await screen.findByText('Update available for Weather')
    expect(shown('mail', 'note', 'update', 'question', 'request', 'proposal')).toEqual(['mail', 'note', 'update', 'question', 'request', 'proposal'])
    expect(screen.getByText(`${ITEMS.length} open · ${ITEMS.length} total`)).toBeTruthy()
  })

  it('a kind of its own lists that kind', async () => {
    renderInbox({ kind: 'system' })
    await screen.findByText('Update available for Weather')
    expect(shown('mail', 'note', 'update')).toEqual(['update'])
  })

  it('keeps a notice reachable when it is the only kind there', async () => {
    // One kind present, and it is left out: without the Kind filter it could not be reached at all.
    current = ITEMS.filter((it) => it.id === 'update')
    renderInbox()
    await waitFor(() => expect(screen.getByText('0 open · 0 total')).toBeTruthy())
    expect(shown('update')).toEqual([])
    fireEvent.click(await findHeaderFilter())
    expect(await screen.findByRole('button', { name: /Every kind/ })).toBeTruthy()
  })

  it('leaves out exactly the notices and what Needs you holds', () => {
    expect(ELSEWHERE_KINDS).toEqual(['system', 'needs_input', 'agent_request', 'proposal'])
    for (const kind of ['message', 'mention', 'email', 'digest', 'user_note'] as const) expect(isYourInboxes({ item_kind: kind })).toBe(true)
  })
})
