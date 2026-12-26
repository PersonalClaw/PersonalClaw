// @tier quick
import { Profiler } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, render, screen, waitFor } from '@testing-library/react'
import { writeQuery } from '../../lib/data'
import type { WsMessage } from '../../lib/useChatSocket'
import { runningState } from '../../test/runState'
import { assistantTurn, userTurn, withLiveParts, type ChatTurn, type SkillUsed } from './chatTypes'

// ── After a Retry, the chat page shows the failed try until the new one shows something ──────────
//
// The gateway serves the failed try with the chat until then, and tells every open page when it goes
// (`attempt_replaced`). The page reads the chat again on it: a second window used to keep the old
// error above the new answer. Drives the whole chat page over the tab's real shared socket.
//
// Closest test: `historyPageReadsAgainAfterAReconnect.test.tsx`, whose peek cuts the try itself.

const CHAT = 'chat-7-x'
const FAILED = 'The model did not answer: HTTP 503.'
const question = { role: 'user', content: 'When does the lease end?', ts: '2026-09-26T09:00:00+00:00' }
const failed = { role: 'error', content: FAILED, ts: '2026-09-26T09:00:20+00:00' }
const moved = { role: 'notice', content: 'Another model answers now.', ts: '2026-09-26T09:01:00+00:00' }

const h = vi.hoisted(() => ({ detail: vi.fn() }))

vi.mock('../../lib/api', async () => {
  const actual = await vi.importActual<typeof import('../../lib/api')>('../../lib/api')
  const base: Record<string, unknown> = {
    chatSessionDetail: h.detail,
    agents: () => Promise.resolve({ agents: [] }),
    dashboardConfig: () => Promise.resolve({ show_thinking_inline: true }),
  }
  const api = new Proxy(base, {
    get(t, p: string) { return p in t ? t[p] : (t[p] = () => Promise.resolve([])) },
  })
  return { ...actual, api }
})

class FakeSocket {
  static all: FakeSocket[] = []
  onopen: (() => void) | null = null
  onmessage: ((e: { data: string }) => void) | null = null
  onclose: (() => void) | null = null
  onerror: (() => void) | null = null
  readyState = 1
  constructor(public url: string) { FakeSocket.all.push(this); setTimeout(() => this.onopen?.(), 0) }
  send(): void {}
  close(): void { this.readyState = 3 }
  frame(m: WsMessage): void { act(() => { this.onmessage?.({ data: JSON.stringify(m) }) }) }
}

/** The chat as the gateway serves it now, its turn running. */
const served = (...messages: unknown[]) => ({
  key: CHAT, title: 'Lease', run_state: runningState({ session: CHAT }), queue: [], messages,
  task_mode: 'agent', approval: 'normal', memory_mode: 'persistent',
})

let ChatPage: typeof import('../ChatPage')['ChatPage']
let AppearanceProvider: typeof import('../../app/appearance')['AppearanceProvider']

beforeEach(async () => {
  FakeSocket.all = []
  vi.stubGlobal('WebSocket', FakeSocket as unknown as typeof WebSocket)
  Element.prototype.scrollIntoView = vi.fn() as unknown as Element['scrollIntoView']
  if (typeof globalThis.IntersectionObserver === 'undefined') {
    vi.stubGlobal('IntersectionObserver', class {
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
      takeRecords(): [] { return [] }
    })
  }
  h.detail.mockReset().mockResolvedValue(served(question, failed))
  ;({ ChatPage } = await import('../ChatPage'))
  ;({ AppearanceProvider } = await import('../../app/appearance'))
})
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

/** The page of the chat, its failed try on it, and the socket it listens on. `drawn` is called each
 *  time the page draws a change. */
async function openChat(drawn: () => void = () => {}): Promise<FakeSocket> {
  render(
    <Profiler id="page" onRender={drawn}>
      <AppearanceProvider>
        <ChatPage sub={CHAT} navigate={vi.fn()} query={{}} setQuery={() => {}} />
      </AppearanceProvider>
    </Profiler>,
  )
  await screen.findByText(FAILED, { exact: false })
  await waitFor(() => expect(FakeSocket.all.length).toBeGreaterThan(0))
  return FakeSocket.all[FakeSocket.all.length - 1]
}

/** A quarter of a second in which nothing is sent, so what the page does in it is its own. */
function aQuietWhile(): Promise<void> {
  const over = Date.now() + 250
  return waitFor(() => expect(Date.now()).toBeGreaterThan(over))
}

describe('a chat page whose failed try is run again', () => {
  // Closest test: 'shows the failed try until it is told that it went', about what goes.
  it('keeps what the new try thought and the skills it used, which no read brings', async () => {
    // Known from an earlier visit: the page drops thinking until it knows this person shows it.
    writeQuery('chat:show-thinking-inline', true)
    const socket = await openChat()
    socket.frame({ type: 'activity_event', data: { session: CHAT, kind: 'skills', skills: [{ name: 'lease-reader', state: 'admitted' }] } })
    expect(screen.getByText(/used skill lease-reader/)).toBeTruthy()
    // Each frame is sent once: one sent inside `waitFor` changes the page, which wakes it again.
    // The page draws what was thought ahead of a step, so a step follows.
    socket.frame({ type: 'chat_thinking', data: { session: CHAT, seq: 1, content: 'The garden has its own lease.' } })
    socket.frame({ type: 'chat_message', data: { session: CHAT, ...moved } })
    expect(screen.getByText('The garden has its own lease.')).toBeTruthy()

    h.detail.mockResolvedValue(served(question, moved))
    socket.frame({ type: 'attempt_replaced', data: { session: CHAT } })

    await waitFor(() => expect(screen.queryByText(FAILED, { exact: false })).toBeNull())
    expect(screen.getByText(/used skill lease-reader/), 'the skills it used went with the failed try').toBeTruthy()
    expect(screen.getByText('The garden has its own lease.'), 'its thinking went with the failed try').toBeTruthy()
  })

  it('shows the failed try until it is told that it went', async () => {
    const socket = await openChat()

    h.detail.mockResolvedValue(served(question))
    const reads = h.detail.mock.calls.length
    socket.frame({ type: 'attempt_replaced', data: { session: CHAT } })

    await waitFor(() => expect(screen.queryByText(FAILED, { exact: false }),
      'the replaced try’s error still stands in this window').toBeNull())
    expect(h.detail.mock.calls.length, 'the chat was not read again').toBeGreaterThan(reads)
    expect(screen.getByText(question.content)).toBeTruthy()
  })

  // Closest test: 'keeps what the new try thought and the skills it used, which no read brings',
  // about what the page shows then, not whether it is done.
  it('comes to rest once it was told, while the new try thinks', async () => {
    writeQuery('chat:show-thinking-inline', true)
    let drawn = 0
    const socket = await openChat(() => { drawn += 1 })

    h.detail.mockResolvedValue(served(question))
    socket.frame({ type: 'chat_thinking', data: { session: CHAT, seq: 1, content: 'Which lease?' } })
    socket.frame({ type: 'attempt_replaced', data: { session: CHAT } })
    socket.frame({ type: 'chat_thinking', data: { session: CHAT, seq: 2, content: ' The one on the garden.' } })
    await waitFor(() => expect(screen.queryByText(FAILED, { exact: false })).toBeNull())

    await aQuietWhile()
    const [reads, draws] = [h.detail.mock.calls.length, drawn]
    await aQuietWhile()
    expect(h.detail.mock.calls.length, 'the chat is read again and again').toBe(reads)
    expect(drawn - draws, 'the page draws itself again and again').toBeLessThan(10)
  })
})

// Closest test: 'keeps what the new try thought and the skills it used, which no read brings', which
// goes through the page, where a read may hold a part of the answer or none.
describe('an answer read again while it is under way', () => {
  const skills = [{ name: 'lease-reader', state: 'admitted' }] as SkillUsed[]
  const live: ChatTurn = { role: 'assistant', skillsUsed: skills, segments: [
    { kind: 'thinking', text: 'Which lease?' }, { kind: 'error', text: FAILED },
    { kind: 'thinking', text: 'Two leases.' }, { kind: 'text', text: 'It' },
  ] }

  it('has its thinking ahead of what the read holds of it, and its skills', () => {
    const read = [userTurn('When?'), assistantTurn('It ends in March.')]
    expect(withLiveParts(read, [userTurn('When?'), live])).toEqual([
      read[0], { ...read[1], skillsUsed: skills, segments: [{ kind: 'thinking', text: 'Two leases.' }, ...read[1].segments] },
    ])
  })

  it('is there though the read holds nothing of it yet, and nothing is made up for one that never thought', () => {
    const read = [userTurn('When?')]
    expect(withLiveParts(read, [userTurn('When?'), live])[1]).toMatchObject({ role: 'assistant', skillsUsed: skills })
    expect(withLiveParts(read, [userTurn('When?'), assistantTurn('It ends')])).toBe(read)
    expect(withLiveParts(read, [userTurn('When?')])).toBe(read)
  })
})
