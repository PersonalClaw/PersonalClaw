import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, waitFor, within, act } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { runState } from '../../../test/runState'
import { describedBy } from '../../../test/describedBy'

// ── Bring in helpers is the chat's switch, in its gear ────────────────────────────────────────────
//
// The gear at the composer's right edge holds "Bring in helpers" (the owner's pick A, 2026-11-27)
// under the task mode and the Execution Boundary: whether the chat's agent may start helpers on its
// own. It is on unless she turns it off. A pick is written once (`PATCH
// /api/chat/sessions/{session}/helpers`), the switch shows what the gateway holds, and a refused
// pick goes back to it and says why. Off, the gear says so beside itself ("No helpers"), as it says
// every other choice that is not the default, and its description says it at all times.

const SESSION = 'chat-9-edge'
const REFUSED = 'The gateway could not save that switch.'

const h = vi.hoisted(() => ({
  calls: [] as Array<[string, unknown[]]>,
  detail: {} as Record<string, unknown>,
  setSessionHelpers: (_s: unknown, on: unknown): Promise<unknown> => Promise.resolve({ ok: true, helpers: on }),
}))

vi.mock('../../../lib/api', async (orig) => {
  const real = await orig<typeof import('../../../lib/api')>()
  const answers: Record<string, (...args: unknown[]) => unknown> = {
    chatSessionDetail: () => Promise.resolve({ ...h.detail }),
    chatBoundary: () => Promise.resolve({
      sandbox: { confined: true, label: 'Sandboxed', said: 'The commands it runs are sandboxed on this computer.' },
      reach: { tier: 'all', label: 'Network on', said: 'Its web tools reach public hosts.' },
    }),
    setSessionHelpers: (...a: unknown[]) => h.setSessionHelpers(a[0], a[1]),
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
  h.setSessionHelpers = (_s, on) => Promise.resolve({ ok: true, helpers: on })
  ;({ ChatPage } = await import('../../ChatPage'))
  ;({ AppearanceProvider } = await import('../../../app/appearance'))
})

afterEach(() => { vi.unstubAllGlobals() })

const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 60)) })

async function open() {
  const user = userEvent.setup()
  render(<AppearanceProvider><ChatPage sub={SESSION} navigate={() => {}} query={{}} setQuery={() => {}} /></AppearanceProvider>)
  await screen.findByText(/Two of them, both in the parser/)
  await settle()
  return user
}

const composer = () => document.querySelector<HTMLElement>('[data-tour="chat"]')!
const gear = () => within(composer()).getByRole('button', { name: 'Chat preferences' })
const standing = () => composer().querySelector('[data-chat-standing]')?.textContent ?? null
/** The switch, the gear opened first if it is shut. */
async function theSwitch(user: ReturnType<typeof userEvent.setup>) {
  if (gear().getAttribute('aria-expanded') !== 'true') await user.click(gear())
  return screen.findByRole('switch', { name: 'Bring in helpers' })
}
const writes = () => h.calls.filter(([n]) => n === 'setSessionHelpers').map(([, a]) => a)

describe('in the gear', () => {
  it('is on for a chat that says nothing, says what it does, and nothing is named beside the gear', async () => {
    const user = await open()
    expect(describedBy(gear())).toContain('Helpers: On')
    expect(standing()).toBeNull()
    const sw = await theSwitch(user)
    expect(sw).toHaveAttribute('aria-checked', 'true')
    expect(describedBy(sw)).toBe('PersonalClaw may start helpers on its own in this chat.')
  })

  it('sits under the Execution Boundary, and Tab reaches it between the menus and the window’s button', async () => {
    const user = await open()
    gear().focus()
    await user.keyboard('{Enter}')
    await waitFor(() => expect(document.activeElement).toHaveAccessibleName(/^Agent\b/))
    await user.keyboard('{Tab}')
    expect(screen.getByRole('menu', { name: 'Execution boundary' }).contains(document.activeElement)).toBe(true)
    await user.keyboard('{Tab}')
    expect(document.activeElement).toBe(screen.getByRole('switch', { name: 'Bring in helpers' }))
    await user.keyboard('{Tab}')
    expect(document.activeElement).toHaveAccessibleName('Reply style, explanations, Optimize')
  })

  it('a chat that has it off opens with it off, named beside the gear', async () => {
    h.detail = chat({ helpers: false })
    const user = await open()
    await waitFor(() => expect(standing()).toBe('No helpers'))
    expect(describedBy(gear())).toContain('Helpers: Off')
    expect(await theSwitch(user)).toHaveAttribute('aria-checked', 'false')
  })
})

describe('a pick', () => {
  it('is written once, and the gear says it', async () => {
    const user = await open()
    await user.click(await theSwitch(user))
    await waitFor(() => expect(writes()).toEqual([[SESSION, false]]))
    await settle()
    expect(screen.getByRole('switch', { name: 'Bring in helpers' })).toHaveAttribute('aria-checked', 'false')
    expect(standing()).toBe('No helpers')
    expect(describedBy(gear())).toContain('Helpers: Off')
    await user.click(screen.getByRole('switch', { name: 'Bring in helpers' }))
    await waitFor(() => expect(writes()).toEqual([[SESSION, false], [SESSION, true]]))
    await settle()
    expect(standing()).toBeNull()
  })

  it('one the gateway refuses goes back to what it holds, and says why', async () => {
    h.setSessionHelpers = () => Promise.reject(new Error(REFUSED))
    const user = await open()
    await user.click(await theSwitch(user))
    expect(await screen.findByText(REFUSED)).toHaveAttribute('role', 'alert')
    expect(screen.getByRole('switch', { name: 'Bring in helpers' })).toHaveAttribute('aria-checked', 'true')
    expect(standing()).toBeNull()
  })

  it('is shown only as the gateway took it: an answer that keeps it on keeps the switch on', async () => {
    h.setSessionHelpers = () => Promise.resolve({ ok: true, helpers: true })
    const user = await open()
    await user.click(await theSwitch(user))
    await waitFor(() => expect(writes()).toHaveLength(1))
    await settle()
    expect(screen.getByRole('switch', { name: 'Bring in helpers' })).toHaveAttribute('aria-checked', 'true')
  })
})
