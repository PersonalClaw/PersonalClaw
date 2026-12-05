// @tier quick
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, act } from '@testing-library/react'
import type { ElementType } from 'react'

// ── A dialog, a confirm, a toast and a switch come to rest without overshoot ─────────────────────
//
// Dialogs and destructive confirms entered on `physics.playful` (stiffness 420, damping 14: ratio
// 0.34), so at the default bounciness they grew about 32% past their size and rang before they
// settled; the toasts rose on 380/30 (ratio 0.77) or `playful`, and a switch's knob ran on 800/34
// (ratio 0.60). The UI review's F1 (apple-design-motion § 4: "Start most UI at damping 1.0 …
// Overshoot on a menu that just faded in feels wrong"), shown side by side before it was built.
//
// Now each enters on `spring.settle`: critically damped (ratio 1.0), response 0.3 s (stiffness
// (2π / 0.3)² ≈ 439, damping 2√439 ≈ 41.9), at rest in about 0.4 s and never past it. Their start
// positions are unchanged; only the spring is. Each surface is RENDERED, and the transition framer
// was handed is recorded: `framer-motion` is wrapped so every `motion.*` logs its props.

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
const { Toaster } = await import('./Toaster')
const { Toggle } = await import('./Toggle')
const { CockpitToast } = await import('../pages/code/CodeToast')

beforeEach(() => { rendered.length = 0; sockets.length = 0 })

type Spring = { type?: string; stiffness?: number; damping?: number; mass?: number }

/** The last-rendered props of the motion element `pick` accepts. */
function propsOf(pick: (p: Record<string, unknown>) => boolean, what: string): Record<string, unknown> {
  const all = rendered.filter((r) => pick(r.props))
  expect(all.length, `${what} was rendered through motion`).toBeGreaterThan(0)
  return all.at(-1)!.props
}

const isSheet = (p: Record<string, unknown>) => p.role === 'dialog' || p.role === 'alertdialog'

/** A spring that never passes where it rests: damping ratio 1.0 (to rounding), response 0.3 s. */
function expectCriticallyDamped(t: unknown, what: string) {
  const s = t as Spring
  expect(s?.type, `${what} moves on a spring`).toBe('spring')
  const k = s.stiffness ?? 0, c = s.damping ?? 0, m = s.mass ?? 1
  const ratio = c / (2 * Math.sqrt(k * m))
  expect(ratio, `${what}'s damping ratio (${k}/${c}): under 1 it passes where it rests`).toBeGreaterThanOrEqual(0.999)
  expect(ratio, `${what} is not slowed past critical damping`).toBeLessThanOrEqual(1.001)
  const response = (2 * Math.PI) / Math.sqrt(k / m)
  expect(response, `${what}'s response, in seconds`).toBeCloseTo(0.3, 2)
}

describe('a dialog, a confirm, a toast and a switch come to rest without overshoot', () => {
  it('🔴 Modal', () => {
    render(<Modal title="Rename this chat" onClose={() => {}}><p>body</p></Modal>)
    expectCriticallyDamped(propsOf(isSheet, 'the dialog').transition, 'Modal')
  })

  it('🔴 DialogShell (a destructive confirm)', () => {
    render(<DialogShell request={{ kind: 'confirm', title: 'Delete "Q3 plan"?', tone: 'danger' }} onClose={() => {}} />)
    expectCriticallyDamped(propsOf(isSheet, 'the confirm').transition, 'DialogShell')
  })

  it('🔴 SnipOverlay', () => {
    render(<SnipOverlay frame="data:image/png;base64,AAAA" width={1600} height={900} onCancel={() => {}} onConfirm={() => {}} />)
    expectCriticallyDamped(propsOf(isSheet, 'the crop sheet').transition, 'SnipOverlay')
  })

  it('🔴 the update sheet', () => {
    render(<UpdateProgressOverlay />)
    act(() => { sockets.at(-1)!({ type: 'update_progress', data: { step: 'pulling', detail: 'Fast-forwarding main…' } }) })
    expectCriticallyDamped(propsOf(isSheet, 'the update sheet').transition, 'the update sheet')
  })

  it('🔴 a toast', () => {
    render(<Toaster />)
    act(() => { window.dispatchEvent(new CustomEvent('ne:toast', { detail: { level: 'info', message: 'Saved to Library' } })) })
    const toast = propsOf((p) => typeof p.className === 'string' && p.className.includes('cursor-grab'), 'the toast')
    expectCriticallyDamped(toast.transition, 'a toast')
  })

  it("🔴 the code cockpit's toast", () => {
    render(<CockpitToast toast={{ kind: 'ok', text: 'Saved' }} answerOnScreen={false} onDismiss={() => {}} onRespond={() => {}} />)
    const variants = propsOf((p) => p.role === 'alert', "the cockpit's toast").variants as { animate: () => { transition: unknown } }
    expectCriticallyDamped(variants.animate().transition, "the cockpit's toast")
  })

  it("🔴 a switch's knob", () => {
    render(<Toggle on={false} onChange={() => {}} label="Notifications" />)
    const knob = propsOf((p) => typeof (p.animate as { x?: unknown } | undefined)?.x === 'number', "the switch's knob")
    expectCriticallyDamped(knob.transition, "a switch's knob")
  })
})
