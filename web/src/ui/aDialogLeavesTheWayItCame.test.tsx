// @tier quick
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, act } from '@testing-library/react'
import type { ElementType } from 'react'

// ── A dialog leaves the way it came ─────────────────────────────────────────────────────────────
//
// Every raised sheet rose from one place and sank to another: it entered from `scale: 0.96–0.97`
// and 9–18 px low, and left to `scale: 0.98, y: 6`, so the way out was not the way in (the UI
// review's F2, apple-design-motion § 7: "Enter and exit along the same path"). Now each sheet
// spreads `samePath` (design/motion.ts) and leaves to the values it rose from.
//
// The sheets are Modal, DialogShell (every confirm, prompt and alert), SnipOverlay and the update
// sheet. Each is RENDERED, and the props framer was handed are recorded: `initial` and `exit` are
// not DOM attributes, so `framer-motion` is wrapped and every `motion.*` logs what it received.

const { rendered } = vi.hoisted(() => ({ rendered: [] as { tag: string; props: Record<string, unknown> }[] }))
const sockets: Array<(m: { type: string; data: unknown }) => void> = []

vi.mock('framer-motion', async (importOriginal) => {
  const actual = await importOriginal<typeof import('framer-motion')>()
  const React = await import('react')
  const wrapped = new Map<string, unknown>()
  const motion = new Proxy(actual.motion, {
    get(target, key, receiver) {
      const real = Reflect.get(target, key, receiver) as unknown
      if (typeof key !== 'string' || real == null) return real
      if (!wrapped.has(key)) {
        wrapped.set(key, React.forwardRef<unknown, Record<string, unknown>>((props, ref) => {
          rendered.push({ tag: key, props })
          return React.createElement(real as ElementType, { ...props, ref })
        }))
      }
      return wrapped.get(key)
    },
  })
  return { ...actual, motion }
})
vi.mock('../lib/useChatSocket', () => ({
  useChatSocket: (onMessage: (m: { type: string; data: unknown }) => void) => { sockets.push(onMessage) },
}))
vi.mock('../lib/api', async (importOriginal) => {
  const mod = await importOriginal<typeof import('../lib/api')>()
  return { ...mod, api: { ...mod.api, status: vi.fn(async () => ({})) } }
})

const { Modal } = await import('./Modal')
const { DialogShell } = await import('./dialog/DialogShell')
const { SnipOverlay } = await import('./SnipOverlay')
const { UpdateProgressOverlay } = await import('./UpdateProgressOverlay')

beforeEach(() => { rendered.length = 0; sockets.length = 0 })

/** The last-rendered props of the sheet itself: the motion element carrying the dialog role. */
function sheet(): Record<string, unknown> {
  const all = rendered.filter((r) => r.props.role === 'dialog' || r.props.role === 'alertdialog')
  expect(all.length, 'a dialog was rendered through motion').toBeGreaterThan(0)
  return all.at(-1)!.props
}

/** What a sheet's way out must be: its way in, and a lift it actually had (not a fade alone). */
function expectSamePath(props: Record<string, unknown>) {
  const initial = props.initial as Record<string, number>
  expect(initial, 'the sheet rises from somewhere').toMatchObject({ opacity: 0 })
  expect(initial.scale, 'it rises scaled down').toBeLessThan(1)
  expect(initial.y, 'it rises from below').toBeGreaterThan(0)
  expect(props.exit, 'it leaves to where it rose from').toEqual(initial)
}

describe('a dialog leaves the way it came', () => {
  it('🔴 Modal', () => {
    render(<Modal title="Rename this chat" onClose={() => {}}><p>body</p></Modal>)
    expectSamePath(sheet())
  })

  it('🔴 DialogShell (every confirm, prompt and alert)', () => {
    render(<DialogShell request={{ kind: 'confirm', title: 'Delete "Q3 plan"?', tone: 'danger' }} onClose={() => {}} />)
    expectSamePath(sheet())
  })

  it('🔴 SnipOverlay', () => {
    render(<SnipOverlay frame="data:image/png;base64,AAAA" width={1600} height={900} onCancel={() => {}} onConfirm={() => {}} />)
    expectSamePath(sheet())
  })

  it('🔴 the update sheet', () => {
    render(<UpdateProgressOverlay />)
    act(() => { sockets.at(-1)!({ type: 'update_progress', data: { step: 'pulling', detail: 'Fast-forwarding main…' } }) })
    expectSamePath(sheet())
  })
})
