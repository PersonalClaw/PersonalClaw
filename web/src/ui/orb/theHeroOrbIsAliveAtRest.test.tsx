import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { cleanup, render } from '@testing-library/react'
import { ORB_SCENES } from '../../lib/orbState'
import { AgentOrb } from '../AgentOrb'
import { HOME_LIVING_FPS } from '../orbDots'
import { DOTS, SPHERE, particles, type Clock, type Inks, type Particle } from './halftone'
import { LOOPS, OVERLAP, ROUND, SPAN, START, STILL_P, envelope, livingLook, queueAt, restLook, warmth } from './livingRest'
import { SCENES } from './scenes'

// ── The hero orb is alive at rest ─────────────────────────────────────────────────────────────
//
// 🔴 Before: the new-chat hero's 64 px orb held still while nothing ran. Now it cycles four loops,
// each playing twice and rising from and settling back to the resting pose while the next rises
// (`livingRest.ts`, ported from the owner's review page). These rows hold what the page promised:
// every loop is at rest at both ends of its window, no seam moves the dots more from one frame to
// the next than the loops either side do inside, the reduced-motion still never changes, a turn
// that starts morphs the dots from wherever the queue has them, and every other state and every
// other orb draws exactly as before (golden frames, measured on the tree before the change).

const rgb = (hex: string) => { const n = parseInt(hex.slice(1), 16); return { r: (n >> 16) & 255, g: (n >> 8) & 255, b: n & 255 } }
const DARK: Inks = {
  alive: rgb('#ff6b5b'), rest: rgb('#c4c7c5'), ok: rgb('#0ebc5f'), warn: rgb('#ff8d41'), info: rgb('#629efe'), danger: rgb('#ff8179'),
  plate: rgb('#131314'), hair: rgb('#333537'), dark: true,
}
const STILL: Clock = { t: 0.9, since: 1e6, still: true }
const at = (t: number): Clock => ({ t, since: 1e6, still: false })
const living = (t: number) => particles({ ready: 1 }, at(t), DARK, false, SCENES, true)

/** How far one frame's dots moved from the last's: the largest change of any dot's place, size,
 *  alpha and ink. */
function change(a: Particle[], b: Particle[]): number {
  let worst = 0
  for (let i = 0; i < DOTS; i++) {
    const p = a[i], q = b[i]
    const d = Math.abs(p[0] - q[0]) + Math.abs(p[1] - q[1]) + 10 * Math.abs(p[2] - q[2]) + Math.abs(p[3] - q[3])
      + (Math.abs(p[6] - q[6]) + Math.abs(p[7] - q[7]) + Math.abs(p[8] - q[8])) / 255
    worst = Math.max(worst, d)
  }
  return worst
}
/** The largest frame-to-frame change over [from, to), at the rate the living rest paints. */
function largest(from: number, to: number): number {
  const dt = 1 / HOME_LIVING_FPS
  let worst = 0, last = living(from)
  for (let t = from + dt; t < to; t += dt) { const next = living(t); worst = Math.max(worst, change(last, next)); last = next }
  return worst
}

describe('each loop is at rest at both ends of its window', () => {
  it.each(LOOPS.map((l, i) => [l.name, i] as const))('%s', (_name, i) => {
    expect(envelope(0, SPAN[i])).toBe(0)
    expect(envelope(SPAN[i], SPAN[i])).toBe(0)
    for (const local of [0, SPAN[i]]) {
      const part = { loop: LOOPS[i], p: (local / LOOPS[i].loop) % 1, env: envelope(local, SPAN[i]) }
      for (const q of SPHERE) {
        const front = (q.z + 1) / 2
        expect(livingLook(q, front, [part], 0).slice(0, 4)).toEqual(restLook(q, front).slice(0, 4))
      }
    }
  })

  it('and the round is the four windows, each loop played twice, overlapping by their rise', () => {
    expect(SPAN).toEqual([8, 10, 10, 9])
    expect(ROUND).toBeCloseTo(31.8, 5)
    START.forEach((s, i) => { if (i) expect(s).toBeCloseTo(START[i - 1] + SPAN[i - 1] - OVERLAP, 9) })
  })
})

describe('no seam moves the dots more than the loops either side do', () => {
  // A seam is where one loop settles while the next rises; the last hands back to the first as the
  // round wraps. Each is read from a frame before it starts to its end, against each neighbour's
  // inside (its window without its rise and its settle).
  const inside = (i: number) => largest(START[i] + OVERLAP, START[i] + SPAN[i] - OVERLAP)
  it.each(LOOPS.map((_l, i) => [i, (i + 1) % LOOPS.length] as const))('from loop %i into loop %i', (a, b) => {
    const begins = b === 0 ? ROUND : START[b]
    const seam = largest(begins - 1 / HOME_LIVING_FPS, begins + OVERLAP)
    expect(seam).toBeLessThanOrEqual(Math.max(inside(a), inside(b)))
  })
})

describe('one low warmth runs through every loop, so the colour never drops out at a seam', () => {
  it('the front of the sphere is warm at every moment of a round, on its own 9 s breath', () => {
    const front = SPHERE.reduce((a, q) => (q.z > a.z ? q : a))
    const f = (front.z + 1) / 2
    for (let t = 0; t < ROUND; t += 0.25) {
      const look = livingLook(front, f, queueAt(t), t)
      expect(look[4], `at ${t.toFixed(2)} s`).toBeGreaterThanOrEqual(warmth(f, t))
      expect(warmth(f, t)).toBeGreaterThan(0)
    }
    expect(livingLook(front, f, [], 2.25)[4]).toBeCloseTo(warmth(f, 2.25), 12)
  })
})

describe('under reduced motion', () => {
  it('is one still, Breathe & listen mid-breath, whatever the clock', () => {
    const a = particles({ ready: 1 }, STILL, DARK, false, SCENES, true)
    const b = particles({ ready: 1 }, { ...STILL, t: 17.3 }, DARK, false, SCENES, true)
    expect(a).toEqual(b)
    const breath = LOOPS[0].dot(SPHERE[0], (SPHERE[0].z + 1) / 2, STILL_P)
    expect(a[0][0]).toBeCloseTo(breath[0], 9)
    expect(a[0][1]).toBeCloseTo(breath[1], 9)
  })
})

describe('a turn that starts morphs the dots from wherever the queue has them', () => {
  it('the first moments of the change are the living frame, not the still sphere', () => {
    const t = 3.1 // Breathe & listen's swell
    const queue = living(t)
    const still = particles({ ready: 1 }, at(t), DARK, false, SCENES, false)
    const begun = particles({ ready: 0.995, thinking: 0.005 }, at(t), DARK, false, SCENES, true)
    expect(change(begun, queue)).toBeLessThan(0.03)
    expect(change(begun, still)).toBeGreaterThan(change(begun, queue) * 3)
    // And it lands on thinking, exactly as it does from the still sphere.
    expect(particles({ thinking: 1 }, at(t), DARK, false, SCENES, true)).toEqual(particles({ thinking: 1 }, at(t), DARK, false, SCENES, false))
  })
})

/** Measured on the tree before the living rest: every state, at 64 and 20 px, still and moving. */
const GOLDEN: Record<string, string> = {
  'ready:64:0': '83e8725b',
  'ready:64:1': '83e8725b',
  'ready:64:2': '83e8725b',
  'ready:20:0': '83e8725b',
  'ready:20:1': '83e8725b',
  'ready:20:2': '83e8725b',
  'thinking:64:0': '4a791887',
  'thinking:64:1': 'c740a358',
  'thinking:64:2': '77a1f227',
  'thinking:20:0': '4a791887',
  'thinking:20:1': 'c740a358',
  'thinking:20:2': '77a1f227',
  'queued:64:0': '103542b7',
  'queued:64:1': '209db0d1',
  'queued:64:2': '856f9d7d',
  'queued:20:0': '103542b7',
  'queued:20:1': '209db0d1',
  'queued:20:2': '856f9d7d',
  'planning:64:0': '822a96fc',
  'planning:64:1': 'a4c7ecc7',
  'planning:64:2': 'af8e7585',
  'planning:20:0': '822a96fc',
  'planning:20:1': 'a4c7ecc7',
  'planning:20:2': 'af8e7585',
  'searching:64:0': '3af210ef',
  'searching:64:1': 'e643137f',
  'searching:64:2': '7c82e292',
  'searching:20:0': '3af210ef',
  'searching:20:1': 'e643137f',
  'searching:20:2': '7c82e292',
  'reading:64:0': 'c6cb0d6d',
  'reading:64:1': 'fbfe50d2',
  'reading:64:2': '37bec1ee',
  'reading:20:0': 'c6cb0d6d',
  'reading:20:1': 'fbfe50d2',
  'reading:20:2': '37bec1ee',
  'editing:64:0': '4ccf120c',
  'editing:64:1': 'b94a61df',
  'editing:64:2': '37a17423',
  'editing:20:0': '4ccf120c',
  'editing:20:1': 'b94a61df',
  'editing:20:2': '37a17423',
  'running:64:0': '3e29efe9',
  'running:64:1': '2af20a34',
  'running:64:2': '74c94e21',
  'running:20:0': '3e29efe9',
  'running:20:1': '2af20a34',
  'running:20:2': '74c94e21',
  'delegating:64:0': '5da69422',
  'delegating:64:1': '1e78c871',
  'delegating:64:2': 'afb6a465',
  'delegating:20:0': '5da69422',
  'delegating:20:1': '1e78c871',
  'delegating:20:2': 'afb6a465',
  'answering:64:0': 'fbdc055e',
  'answering:64:1': '76eaaabe',
  'answering:64:2': 'dc6eebb6',
  'answering:20:0': 'fbdc055e',
  'answering:20:1': '76eaaabe',
  'answering:20:2': 'dc6eebb6',
  'retrying:64:0': 'ed28efac',
  'retrying:64:1': 'b1cb041f',
  'retrying:64:2': '4c1c8a10',
  'retrying:20:0': 'ed28efac',
  'retrying:20:1': 'b1cb041f',
  'retrying:20:2': '4c1c8a10',
  'approval:64:0': '77227c16',
  'approval:64:1': '77227c16',
  'approval:64:2': '77227c16',
  'approval:20:0': 'b332165b',
  'approval:20:1': 'b332165b',
  'approval:20:2': 'b332165b',
  'question:64:0': '77227c16',
  'question:64:1': '77227c16',
  'question:64:2': '77227c16',
  'question:20:0': 'b332165b',
  'question:20:1': 'b332165b',
  'question:20:2': 'b332165b',
  'listening:64:0': 'a1fb1eed',
  'listening:64:1': '31c2fb4e',
  'listening:64:2': '0981ab34',
  'listening:20:0': 'a1fb1eed',
  'listening:20:1': '31c2fb4e',
  'listening:20:2': '0981ab34',
  'recording:64:0': 'f9d0951f',
  'recording:64:1': '7835401c',
  'recording:64:2': 'a7f9f2fc',
  'recording:20:0': 'f9d0951f',
  'recording:20:1': '7835401c',
  'recording:20:2': 'a7f9f2fc',
  'transcribing:64:0': 'ec66c4a0',
  'transcribing:64:1': '394d089a',
  'transcribing:64:2': '822b0709',
  'transcribing:20:0': 'ec66c4a0',
  'transcribing:20:1': '394d089a',
  'transcribing:20:2': '822b0709',
  'speaking:64:0': '7a76b56b',
  'speaking:64:1': 'b7d04e96',
  'speaking:64:2': '9f9ccfc7',
  'speaking:20:0': '7a76b56b',
  'speaking:20:1': 'b7d04e96',
  'speaking:20:2': '9f9ccfc7',
  'done:64:0': '5b2c7f59',
  'done:64:1': '7ef8b55b',
  'done:64:2': '5b2c7f59',
  'done:20:0': 'b332165b',
  'done:20:1': 'b332165b',
  'done:20:2': 'b332165b',
  'error:64:0': '5966457a',
  'error:64:1': '5966457a',
  'error:64:2': '5966457a',
  'error:20:0': 'b332165b',
  'error:20:1': 'b332165b',
  'error:20:2': 'b332165b',
  'offline:64:0': 'c23bfc3e',
  'offline:64:1': 'c23bfc3e',
  'offline:64:2': 'c23bfc3e',
  'offline:20:0': 'b332165b',
  'offline:20:1': 'b332165b',
  'offline:20:2': 'b332165b',
  'ready>thinking:64': '689543b8',
}
const CLOCKS: Clock[] = [STILL, { t: 20.37, since: 0.63, still: false }, { t: 27.2, since: 5.7, still: false }]
const fnv = (s: string) => { let h = 0x811c9dc5; for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 0x01000193) >>> 0 } return h.toString(16).padStart(8, '0') }
const shown = (P: Particle[]) => P.map((q) => (q[3] < 0.03 ? 'hidden' : q.map((v) => v.toFixed(3)).join(','))).join('|')

describe('every other state, and every other orb, draws exactly as before', () => {
  it.each(ORB_SCENES.map((s) => [s]))('%s', (s) => {
    for (const small of [false, true]) CLOCKS.forEach((c, i) => {
      const key = `${s}:${small ? 20 : 64}:${i}`
      expect(fnv(shown(particles({ [s]: 1 }, c, DARK, small, SCENES))), `${key} without the living rest`).toBe(GOLDEN[key])
      if (s !== 'ready') expect(fnv(shown(particles({ [s]: 1 }, c, DARK, small, SCENES, true))), `${key} beside it`).toBe(GOLDEN[key])
    })
  })

  it('and a change from rest into thinking, without it', () => {
    expect(fnv(shown(particles({ ready: 0.45, thinking: 0.6 }, CLOCKS[1], DARK, false, SCENES)))).toBe(GOLDEN['ready>thinking:64'])
  })
})

let MATCHING: string[] = []
const ORIGINAL_MATCH_MEDIA = window.matchMedia
beforeEach(() => {
  MATCHING = []
  Object.defineProperty(window, 'matchMedia', {
    configurable: true, writable: true,
    value: (query: string) => ({
      get matches() { return MATCHING.some((q) => query.includes(q)) },
      media: query, onchange: null, addListener: () => {}, removeListener: () => {},
      addEventListener: () => {}, removeEventListener: () => {}, dispatchEvent: () => false,
    }) as unknown as MediaQueryList,
  })
})
afterEach(() => {
  cleanup()
  Object.defineProperty(window, 'matchMedia', { configurable: true, writable: true, value: ORIGINAL_MATCH_MEDIA })
})

const orbOf = (el: HTMLElement) => el.querySelector('[data-agent-orb]') as HTMLElement

describe('only the hero is alive at rest', () => {
  it('the hero’s 64 px orb moves at rest, and holds one still under reduced motion', () => {
    const moving = orbOf(render(<AgentOrb phase="idle" size={64} living />).container)
    expect([moving.dataset.agentOrb, moving.dataset.orbLiving]).toEqual(['animated', 'rest'])
    cleanup()
    MATCHING = ['prefers-reduced-motion']
    const reduced = orbOf(render(<AgentOrb phase="idle" size={64} living />).container)
    expect(reduced.dataset.agentOrb).toBe('instant')
  })

  it('every other orb at rest holds still: the voice orb, the live line’s and the mark', () => {
    for (const size of [64, 20, 12] as const) {
      expect(orbOf(render(<AgentOrb phase="idle" size={size} />).container).dataset.agentOrb, `${size} px`).toBe('still')
      cleanup()
    }
    for (const size of [20, 12] as const) {
      expect(orbOf(render(<AgentOrb phase="idle" size={size} living />).container).dataset.agentOrb, `${size} px, living asked`).toBe('still')
      cleanup()
    }
  })

  it('a living orb that is not at rest is the state it is', () => {
    expect(orbOf(render(<AgentOrb phase="approval" size={64} living />).container).dataset.agentOrb).toBe('still')
  })
})
