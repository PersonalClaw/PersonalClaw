import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, waitFor, act } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { EditorView } from '@codemirror/view'
import { runState } from '../../test/runState'

// ── A Send pressed while a chat loads is sent ─────────────────────────────────────────────────
//
// An open chat shows a skeleton in its message area until its detail read lands, and then its
// transcript. The composer under it is the same one all along: it used to be built again when the
// transcript came, so a press that went down on the loading layout's Send and came up on the
// thread's sent nothing (measured 3 of 3 in a browser). Someone on a slow link types and presses
// Send on either side of that moment, or right on it. Each way, the message goes once, and the
// composer lets it go.
// The same holds before the chat's connection is open: a reloaded chat waits a moment for it
// before it reads, and a Send pressed in that moment still goes, once.
//
// Why it is pinned: chat.spec.ts's reload case typed and pressed Send across this swap on a
// loaded CI shard, and that once sent nothing (#6520's attempt 1, Backlog row 80). The e2e now
// waits for the chat to load before it types; these rows hold the page's own half, through the
// real ChatPage with its detail read held, so the swap happens exactly where each row puts it.

const h = vi.hoisted(() => {
  const detail = {
    key: 'chat-6-x', title: 'chat-6-x', messages: [] as unknown[], get run_state() { return runState({ session: 'chat-6-x' }) },
    queue: [] as unknown[], task_mode: 'agent', approval: 'normal', memory_mode: 'persistent',
  }
  return {
    detail,
    detailCalls: [] as { resolve: (d: unknown) => void }[],
    chatSessionDetail: vi.fn(),
    sendChat: vi.fn(),
  }
})

vi.mock('../../lib/api', async (orig) => {
  // The send goes through the real client, down to `fetch` (stubbed below): a gate in the request
  // path (sign-in, pairing) is under these rows too.
  const real = (await orig()) as { api: { sendChat: (...a: unknown[]) => unknown } }
  const ok = () => Promise.resolve([])
  const base: Record<string, unknown> = {
    chatSessionDetail: h.chatSessionDetail,
    sendChat: (...a: unknown[]) => { h.sendChat(...a); return real.api.sendChat(...a) },
    chatSessions: () => Promise.resolve([]),
    agents: () => Promise.resolve({ agents: [] }),
    agentProviders: () => Promise.resolve([]),
    models: () => Promise.resolve([]),
    chatSessionTemplates: () => Promise.resolve([]),
    createChatSession: () => Promise.resolve({ key: 'chat-6-x' }),
    sessionCost: () => Promise.resolve({ turns: 0, cost_usd: 0, input_tokens: 0, output_tokens: 0 }),
  }
  const api = new Proxy(base, {
    get(t, p: string) {
      if (p in t) return t[p]
      return (t[p] = (...__a: unknown[]) => ok())
    },
  })
  return { api, errText: (e: unknown) => String((e as Error)?.message ?? e) }
})

/** A WebSocket jsdom can't open. Opens on the next tick unless a test holds it closed. */
class FakeSocket {
  static last: FakeSocket | null = null
  static holdClosed = false
  onopen: (() => void) | null = null
  onmessage: ((e: { data: string }) => void) | null = null
  onclose: (() => void) | null = null
  onerror: (() => void) | null = null
  readyState = 0
  constructor(public url: string) {
    FakeSocket.last = this
    if (!FakeSocket.holdClosed) setTimeout(() => this.open(), 0)
  }
  /** The connection opens: CONNECTING (0) becomes OPEN (1). */
  open(): void { this.readyState = 1; this.onopen?.() }
  send(): void {}
  close(): void { this.readyState = 3 }
}

const SESSION = 'chat-6-x'
// The page's animation frames are queued and never run: nothing in a send waits on one, and the
// streamed-text coalescer stays still.
let rafQueue: FrameRequestCallback[] = []

let ChatPage: typeof import('../ChatPage')['ChatPage']
let AppearanceProvider: typeof import('../../app/appearance')['AppearanceProvider']

/** The bodies of the POST /api/chat requests the page made. */
const posts: string[] = []
beforeEach(async () => {
  posts.length = 0
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input instanceof Request ? input.url : input)
    if (init?.method === 'POST' && url.includes('/api/chat?ws=1')) {
      posts.push(String(init.body))
      const b = JSON.parse(String(init.body)) as { client_message_id: string; session: string }
      return new Response(JSON.stringify({ ok: true, disposition: 'started', message_id: b.client_message_id, session: b.session, accepted_at: 't' }),
        { status: 200, headers: { 'Content-Type': 'application/json' } })
    }
    return new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } })
  })
  vi.stubGlobal('WebSocket', FakeSocket as unknown as typeof WebSocket)
  rafQueue = []
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { rafQueue.push(cb); return rafQueue.length })
  vi.stubGlobal('cancelAnimationFrame', () => {})
  Element.prototype.scrollIntoView ??= () => {}
  if (typeof globalThis.IntersectionObserver === 'undefined') {
    vi.stubGlobal('IntersectionObserver', class {
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
      takeRecords(): [] { return [] }
    })
  }
  FakeSocket.last = null
  FakeSocket.holdClosed = false
  h.detailCalls.length = 0
  h.sendChat.mockReset()
  h.chatSessionDetail.mockReset().mockImplementation(
    () => new Promise((resolve) => { h.detailCalls.push({ resolve }) }),
  )
  ;({ ChatPage } = await import('../ChatPage'))
  ;({ AppearanceProvider } = await import('../../app/appearance'))
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

const page = () => (
  <AppearanceProvider>
    <ChatPage sub={SESSION} navigate={() => {}} query={{}} setQuery={() => {}} />
  </AppearanceProvider>
)

const FIRST = [
  { role: 'user', content: 'Establish the chat session.', ts: 't-user' },
  { role: 'assistant', content: 'The first answer.', ts: 't-asst' },
]
const SECOND = 'Exercise the terminal flush batch.'
/** The chat's detail: idle, its first turn done. */
const LOADED = { ...h.detail, run_state: runState({ session: SESSION }), messages: FIRST, stream_seq: 0 }

/** Mount the chat; its detail read stays in flight until a row answers it. */
async function openLoading() {
  render(page())
  await waitFor(() => expect(h.detailCalls.length, 'the chat read its detail').toBeGreaterThanOrEqual(1))
  expect(loading(), 'precondition: the chat is on its loading layout').toBe(true)
}
const loading = () => document.querySelector('[role="status"][aria-busy="true"]') !== null
const answerDetail = () => { h.detailCalls[0].resolve(LOADED) }
const editorEl = () => document.querySelector('.cm-content') as HTMLElement | null

/** Type the second message into whichever composer is up, a key at a time. */
async function typeSecond(): Promise<HTMLElement> {
  const el = await waitFor(() => { const e = editorEl(); expect(e, 'the composer mounted its editor').toBeTruthy(); return e! })
  const view = EditorView.findFromDOM(el)!
  for (const ch of SECOND) act(() => { view.dispatch({ changes: { from: view.state.doc.length, insert: ch } }) })
  return el
}
const send = () => screen.getByRole('button', { name: 'Send message' })
/** The message went once, and the composer let it go. */
async function sentOnce() {
  await waitFor(() => expect(posts.filter((p) => p.includes(SECOND)), 'no POST /api/chat carried the message').toHaveLength(1))
  await waitFor(() => expect(h.sendChat.mock.calls.map((c) => c[0]), 'the message never reached the gateway').toEqual([SECOND]))
  await waitFor(() => expect(editorEl()?.textContent, 'the composer kept the sent message').not.toContain(SECOND))
}

describe('a Send pressed while a chat loads', () => {
  it('typed and pressed on the loading composer: sent, and still sent once the thread layout takes over', async () => {
    await openLoading()
    const before = await typeSecond()
    await userEvent.setup().click(send())
    await act(async () => { answerDetail() })
    expect(loading()).toBe(false)
    expect(editorEl(), 'the thread layout kept the composer the chat loaded with').toBe(before)
    await sentOnce()
  })

  it('typed on the loading composer, pressed on the thread one: sent with every key typed', async () => {
    await openLoading()
    const before = await typeSecond()
    await act(async () => { answerDetail() })
    expect(editorEl(), 'the thread layout kept the composer the chat loaded with').toBe(before)
    expect(editorEl()?.textContent, 'the keys typed while it loaded came across').toContain(SECOND)
    await userEvent.setup().click(send())
    await sentOnce()
  })

  it('pressed in the same render as the detail landing: sent', async () => {
    await openLoading()
    await typeSecond()
    await act(async () => { send().click(); answerDetail() })
    await sentOnce()
  })

  it('pressed the moment after the detail lands, before the thread composer has painted: sent', async () => {
    await openLoading()
    await typeSecond()
    await act(async () => { answerDetail(); await Promise.resolve(); send().click() })
    await sentOnce()
  })
})

describe('a Send pressed while the chat\'s connection is not open yet', () => {
  // A reloaded chat waits a moment for its connection before it reads (`streamedAnswerRendersOnce`:
  // "reads only once the chat is listening"), so on a slow link the composer is up, on the loading
  // layout, with no connection and no detail read yet.
  it('typed and pressed before the connection opens: the message is not lost', async () => {
    FakeSocket.holdClosed = true
    render(page())
    await waitFor(() => expect(FakeSocket.last, 'the chat opened its connection').toBeTruthy())
    await typeSecond()
    await userEvent.setup().click(send())
    act(() => { FakeSocket.last?.open() })
    await waitFor(() => expect(h.detailCalls.length).toBeGreaterThanOrEqual(1))
    await act(async () => { answerDetail() })
    await sentOnce()
  })

  it('typed before the connection opens, pressed once it is up and the chat has loaded: sent', async () => {
    FakeSocket.holdClosed = true
    render(page())
    await waitFor(() => expect(FakeSocket.last).toBeTruthy())
    await typeSecond()
    act(() => { FakeSocket.last?.open() })
    await waitFor(() => expect(h.detailCalls.length).toBeGreaterThanOrEqual(1))
    await act(async () => { answerDetail() })
    await userEvent.setup().click(send())
    await sentOnce()
  })
})

describe('the composer stays put while the chat loads', () => {
  it('its Send button is the same element before and after the detail lands', async () => {
    await openLoading()
    await typeSecond()
    const before = send()
    await act(async () => { answerDetail() })
    expect(loading()).toBe(false)
    expect(send(), 'the thread layout built a second Send: a press across the swap is lost').toBe(before)
  })

  it('the editor keeps its focus, its caret and its own view across the swap', async () => {
    await openLoading()
    const el = await typeSecond()
    const view = EditorView.findFromDOM(el)!
    act(() => { view.focus(); view.dispatch({ selection: { anchor: 4 } }) })
    expect(document.activeElement, 'precondition: typing in the loading composer').toBe(el)
    await act(async () => { answerDetail() })
    expect(editorEl(), 'the editor is the one typed in').toBe(el)
    expect(EditorView.findFromDOM(editorEl()!), 'the same view, so a composition under way goes on').toBe(view)
    expect(document.activeElement, 'focus stays in the editor').toBe(el)
    expect(view.state.selection.main.head, 'the caret stays where it was').toBe(4)
  })
})
