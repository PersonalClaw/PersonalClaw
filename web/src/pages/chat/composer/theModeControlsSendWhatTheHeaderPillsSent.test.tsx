import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, waitFor, act, fireEvent, within } from '@testing-library/react'
import { runState } from '../../../test/runState'
import { gear, onGear } from '../../../test/chatGear'

// ── The chat's mode controls send what the header's pills sent, and nothing more ─────────────────
//
// The permission mode and the task mode left the chat header for the composer's footer. What they
// send to the gateway did not change: for every mode, picked from a chat in another mode or picked
// again from a chat already in it, one request, the same method, path and body the header's pills
// sent, and no other write, each numbered for the chat so the gateway can refuse a pick older than
// one it took (`stale_pick`). Picking the mode a chat is in still asks for it again: that is how YOLO,
// which expires, is extended ("re-enable to extend"). In an app's conversation nothing is sent.
//
// Each control is walked through every mode in one chat (`WALKS`), so one page load holds every
// mode's request: the chat loads in the control's default, and each other mode is picked from the
// default and then again from itself.
//
// Both are menus in the chat's gear at the composer's right edge now (the owner's pick A,
// 2026-11-27), and what they send is still the same. Each request is read where it leaves the page,
// at `fetch`, and every other api write is recorded beside it.

const SESSION = 'chat-9-edge'

const h = vi.hoisted(() => ({
  calls: [] as Array<[string, unknown[]]>,
  real: {} as Record<string, unknown>,
  detail: {} as Record<string, unknown>,
}))

vi.mock('../../../lib/api', async (orig) => {
  const real = await orig<typeof import('../../../lib/api')>()
  h.real = real.api as unknown as Record<string, unknown>
  const answers: Record<string, (...args: unknown[]) => unknown> = {
    chatSessionDetail: () => Promise.resolve({ ...h.detail }),
    chatBoundary: () => Promise.resolve({
      sandbox: { confined: true, label: 'Sandboxed', said: 'The commands it runs are sandboxed on this computer.' },
      reach: { tier: 'all', label: 'Network on', said: 'Its web tools reach public hosts.' },
    }),
    // The two writes under test go out through the real api, so their request is the real one.
    setApprovalMode: (...a: unknown[]) => (h.real.setApprovalMode as (...x: unknown[]) => unknown)(...a),
    setTaskMode: (...a: unknown[]) => (h.real.setTaskMode as (...x: unknown[]) => unknown)(...a),
    chatSessions: () => Promise.resolve([]),
    agents: () => Promise.resolve({ agents: [] }),
    agentProviders: () => Promise.resolve([]),
    models: () => Promise.resolve([]),
    chatSessionTemplates: () => Promise.resolve([]),
    sessionTemplates: () => Promise.resolve([]),
    sessionCost: () => Promise.resolve({ turns: 0, cost_usd: 0, input_tokens: 0, output_tokens: 0 }),
  }
  const api = new Proxy({} as Record<string, unknown>, {
    get(_t, p) {
      if (typeof p !== 'string') return undefined
      return (...args: unknown[]) => {
        h.calls.push([p, args])
        return p in answers ? answers[p](...args) : Promise.resolve([])
      }
    },
  })
  return { ...real, api }
})

class FakeSocket {
  onopen: (() => void) | null = null
  onmessage: ((e: { data: string }) => void) | null = null
  onclose: (() => void) | null = null
  onerror: (() => void) | null = null
  readyState = 1
  constructor(public url: string) { setTimeout(() => this.onopen?.(), 0) }
  send(): void {}
  close(): void { this.readyState = 3 }
}

/** A request as it left the page. */
interface Sent { method: string; path: string; body: unknown }

/** The gateway as these tests stand it in: it takes each mode request as it arrives, and answers
 *  when `answer` says (at once, unless a test holds the answers back). */
const gw = {
  sent: [] as Sent[],
  mode: '',
  hold: false,
  held: [] as Array<() => void>,
}

function fakeFetch(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
  const method = (init?.method ?? 'GET').toUpperCase()
  const path = String(input)
  const body = typeof init?.body === 'string' ? JSON.parse(init.body) : init?.body ?? null
  if (method !== 'GET') gw.sent.push({ method, path, body })
  if (path === '/api/chat/mode') gw.mode = (body as { mode: string }).mode
  const ok = () => new Response(JSON.stringify({ ok: true }), { status: 200, headers: { 'Content-Type': 'application/json' } })
  if (gw.hold && method !== 'GET') return new Promise((resolve) => { gw.held.push(() => resolve(ok())) })
  return Promise.resolve(ok())
}

let ChatPage: typeof import('../../ChatPage')['ChatPage']
let AppearanceProvider: typeof import('../../../app/appearance')['AppearanceProvider']

const chat = (over: Record<string, unknown> = {}) => ({
  key: SESSION, title: 'Tidy the parser', run_state: runState({ session: SESSION }), queue: [],
  task_mode: 'agent', approval: 'normal', memory_mode: 'persistent', workspace_dir: '/home/user/src/parser',
  messages: [
    { role: 'user', content: 'Which tests fail?', ts: '2026-10-06T09:00:00+00:00' },
    { role: 'assistant', content: 'Two of them, both in the parser.', ts: '2026-10-06T09:00:05+00:00' },
  ],
  ...over,
})

beforeEach(async () => {
  vi.stubGlobal('WebSocket', FakeSocket as unknown as typeof WebSocket)
  vi.stubGlobal('fetch', vi.fn(fakeFetch))
  Element.prototype.scrollIntoView ??= () => {}
  if (typeof globalThis.IntersectionObserver === 'undefined') {
    vi.stubGlobal('IntersectionObserver', class {
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
      takeRecords(): [] { return [] }
    })
  }
  sessionStorage.clear()
  h.calls.length = 0
  h.detail = chat()
  Object.assign(gw, { sent: [], mode: '', hold: false, held: [] })
  ;({ ChatPage } = await import('../../ChatPage'))
  ;({ AppearanceProvider } = await import('../../../app/appearance'))
})

afterEach(() => { vi.unstubAllGlobals() })

/** Whether the real api's `name` only reads: it goes through the gateway's `get` and no writer. */
const onlyReads = (name: string) => {
  const source = String(h.real[name])
  return /\bget[<(]/.test(source) && !/\b(post|put|patch|del|write)[<(]/.test(source)
}
/** Every api write the page made, by name, with its string arguments. */
const writes = () => h.calls.filter(([name]) => !onlyReads(name)).map(([name, args]) => [name, args.filter((a) => typeof a === 'string')])
const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 60)) })

async function open() {
  render(<AppearanceProvider><ChatPage sub={SESSION} navigate={() => {}} query={{}} setQuery={() => {}} /></AppearanceProvider>)
  await screen.findByText(/Two of them, both in the parser/)
  await settle()
}

/** The gear's menu that holds an axis. */
const MENUS = { permission: 'Execution boundary', task: 'Task mode' } as const
type Axis = keyof typeof MENUS
/** What the gear says the chat is on, for an axis. */
const shown = (axis: Axis) => onGear()[axis === 'permission' ? 'permission' : 'mode']

/** Pick `label` from the menu of `axis` as a pointer does: open the gear, choose the row. A menu
 *  that is not there, or a row that cannot be chosen, picks nothing. */
async function pick(axis: Axis, label: string) {
  if (gear().getAttribute('aria-expanded') !== 'true') fireEvent.click(gear())
  await settle()
  const menu = screen.queryByRole('menu', { name: MENUS[axis] })
  if (menu) {
    const row = within(menu).queryByRole('menuitemradio', { name: label })
    if (row) fireEvent.click(row)
  }
  await settle()
}

/** Each control's walk, as [mode, its row]. The chat loads in the control's default (Normal,
 *  Agent) and picks it again; then each other mode is picked from the default, again from itself,
 *  and the walk goes back to the default, as an owner's picks do. Each walk ends in its last mode
 *  (YOLO, Plan) rather than leaving it, as these picks never did. */
const WALKS = {
  permission: [['normal', 'Normal'], ['trust', 'Trust'], ['trust', 'Trust'], ['normal', 'Normal'],
    ['trust_reads', 'Trust reads'], ['trust_reads', 'Trust reads'], ['normal', 'Normal'], ['yolo', 'YOLO'], ['yolo', 'YOLO']],
  task: [['agent', 'Agent'], ['ask', 'Ask'], ['ask', 'Ask'], ['agent', 'Agent'], ['build', 'Build'], ['build', 'Build'],
    ['agent', 'Agent'], ['plan', 'Plan'], ['plan', 'Plan']],
} as const
const PATHS = { permission: '/api/chat/mode', task: '/api/chat/task-mode' } as const
const WRITERS = { permission: 'setApprovalMode', task: 'setTaskMode' } as const

/** Walk `axis` through its modes in a chat loaded in the first: each pick sends one request, the
 *  one the header's pill sent, numbered higher than the pick before, makes no other write, and is
 *  what the gear says after. */
async function walk(axis: Axis) {
  const steps = WALKS[axis]
  h.detail = chat(axis === 'permission' ? { approval: steps[0][0] } : { task_mode: steps[0][0] })
  await open()
  const numbers: number[] = []
  for (const [id, label] of steps) {
    const step = `picking ${label} (step ${numbers.length + 1})`
    const before = { sent: gw.sent.length, writes: writes().length }
    await pick(axis, label)
    await waitFor(() => expect(gw.sent.slice(before.sent), step).toHaveLength(1))
    await settle()
    expect(gw.sent.slice(before.sent), step).toEqual([{ method: 'POST', path: PATHS[axis], body: { mode: id, session: SESSION, pick: expect.any(Number) } }])
    expect(writes().slice(before.writes), step).toEqual([[WRITERS[axis], [id, SESSION]]])
    expect(shown(axis), step).toBe(label)
    numbers.push((gw.sent[before.sent].body as { pick: number }).pick)
  }
  expect(new Set(numbers).size, 'no two picks share a number').toBe(numbers.length)
  expect(numbers, 'each pick is numbered higher than the one before').toEqual([...numbers].sort((a, b) => a - b))
}

describe('the permission mode', () => {
  it('picking each mode, from another mode and again from itself, sends POST /api/chat/mode with it, and nothing else', async () => {
    await walk('permission')
  })

  it('in an app’s conversation, picking any mode sends nothing', async () => {
    h.detail = chat({ created_by_app: 'inbox-triage', created_by_app_name: 'Inbox Triage' })
    await open()
    for (const label of ['Normal', 'Trust reads', 'Trust', 'YOLO']) {
      const before = { sent: gw.sent.length, writes: writes().length }
      await pick('permission', label)
      expect(gw.sent.slice(before.sent), `picking ${label}`).toEqual([])
      expect(writes().slice(before.writes), `picking ${label}`).toEqual([])
    }
  })

  it('a pick made while the last is unanswered leaves the mode the gateway was last asked for', async () => {
    await open()
    gw.hold = true
    await pick('permission', 'Trust')
    await pick('permission', 'Normal')
    // Answered last first, the worst order: the control still ends on the mode the gateway holds.
    while (gw.held.length) {
      await act(async () => { gw.held.pop()!() })
      await settle()
    }
    await settle()
    expect(gw.mode).toBe('normal')
    expect(shown('permission')).toBe('Normal')
  })
})

describe('the task mode', () => {
  it('picking each mode, from another mode and again from itself, sends POST /api/chat/task-mode with it, and nothing else', async () => {
    await walk('task')
  })
})
