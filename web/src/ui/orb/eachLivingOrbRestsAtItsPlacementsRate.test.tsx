import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { render } from '@testing-library/react'

// ── Each living orb rests at its placement's rate ────────────────────────────────────────────────
//
// The home page's hero orb, the new chat's, rests at 30 frames a second: the first thing people see,
// and a spark round the rim judders most at low rates (the Orchestrator's call, 2026-11-28, golani:
// "You decide"). Any other living orb rests at 20, and under reduced motion every one is a still.
// The orb's clock is read where AgentOrb hands it its rate (`runDots`), and the hero's placement in
// the page that draws it.

const loops = vi.hoisted(() => [] as Array<{ running: boolean; fps?: number | null; aimed?: boolean }>)

vi.mock('../orbDots', async (orig) => {
  const real = await orig<typeof import('../orbDots')>()
  return {
    ...real,
    runDots: (paint: (t: number) => void, opts: { running: boolean; fps?: number | null; aimed?: boolean }) => {
      loops.push({ running: opts.running, fps: opts.fps, aimed: opts.aimed })
      paint(0)
      return () => {}
    },
  }
})

const { AgentOrb } = await import('../AgentOrb')
const { HOME_LIVING_FPS, LIVING_REST_FPS } = await import('../orbDots')

const ORIGINAL = { matchMedia: window.matchMedia, getContext: HTMLCanvasElement.prototype.getContext }
function setReducedMotion(on: boolean): void {
  Object.defineProperty(window, 'matchMedia', {
    configurable: true, writable: true,
    value: ((query: string) => ({
      matches: on && query.includes('prefers-reduced-motion'), media: query, onchange: null,
      addListener: () => {}, removeListener: () => {}, addEventListener: () => {}, removeEventListener: () => {}, dispatchEvent: () => false,
    })) as unknown as typeof window.matchMedia,
  })
}

beforeEach(() => {
  loops.length = 0
  document.documentElement.style.setProperty('--color-orb-alive', '#3366cc')
  document.documentElement.style.setProperty('--color-orb-rest', '#8a8f98')
  const ctx = new Proxy({}, { get: (_t, k) => (k === 'canvas' ? undefined : () => {}), set: () => true })
  HTMLCanvasElement.prototype.getContext = (() => ctx) as never
  setReducedMotion(false)
})
afterEach(() => {
  for (const name of ['--color-orb-alive', '--color-orb-rest']) document.documentElement.style.removeProperty(name)
  Object.defineProperty(window, 'matchMedia', { configurable: true, writable: true, value: ORIGINAL.matchMedia })
  HTMLCanvasElement.prototype.getContext = ORIGINAL.getContext
})

/** The clock an orb at rest runs: the last one AgentOrb started. */
const restClock = () => loops[loops.length - 1]

describe('a living orb at rest', () => {
  it(`the home page’s hero rests at ${HOME_LIVING_FPS} a second, on a living rest’s clock`, () => {
    render(<AgentOrb phase="idle" size={64} living="home" />)
    expect(restClock()).toEqual({ running: true, fps: 30, aimed: true })
    expect(HOME_LIVING_FPS).toBe(30)
  })

  it(`any other living orb rests at ${LIVING_REST_FPS} a second`, () => {
    render(<AgentOrb phase="idle" size={64} living />)
    expect(restClock()).toEqual({ running: true, fps: 20, aimed: true })
    expect(LIVING_REST_FPS).toBe(20)
  })

  it.each([['the home page’s hero', 'home'], ['any other living orb', true]] as const)('under reduced motion %s is a still: no clock runs', (_, living) => {
    setReducedMotion(true)
    render(<AgentOrb phase="idle" size={64} living={living} />)
    expect(restClock().running).toBe(false)
  })

  it('an orb that is not living holds still at rest, as it always has', () => {
    render(<AgentOrb phase="idle" size={64} />)
    expect(restClock().running).toBe(false)
  })
})

describe('the home page’s hero is the one placed there', () => {
  it('the new chat’s hero passes living="home"', () => {
    const src = readFileSync(join(__dirname, '../../pages/chat/hero/ChatHero.tsx'), 'utf8')
    expect(src).toMatch(/<AgentOrb phase="idle" size=\{64\} living="home"/)
    expect(src.match(/<AgentOrb /g)?.length, 'one orb on the hero').toBe(1)
  })
})
