import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { HOME_LIVING_FPS, LIVING_REST_FPS, ORB_FPS, TICK_GUARD_MS, runDots } from '../orbDots'

// ── A living rest's clock lands on its rate, evenly, and never over it ───────────────────────────
//
// The orb's capped clock waited its whole gap after a tick and then asked for a frame, so each tick
// landed up to a frame late: measured in a browser at 60 Hz, a 20 cap drew about 19 a second, 3 and 4
// frames apart, and a 30 cap about 20. A living rest is judged by eye (golani's review page,
// 2026-11-28): the home page's hero rests at 30, any other living orb at 20. Its clock aims early, so
// it lands on every 2nd frame at 60 Hz at 30 and every 3rd at 20. A screen whose frames don't divide
// its gap would bring a tick in short of it, over the rate: there the frame that comes too soon draws
// nothing, and the clock aims later from then on, so it settles at the most that screen allows under
// the cap. The plain clocks (thinking, tools, done at 30) keep waiting their whole gap: a change there
// is a separate visual call. These run the clock on a frame source of each common refresh under a
// fake clock: each frame starts on its grid, and a frame's callbacks run 1 ms into it, as a
// browser's do.

const LATE_MS = 1
const SCREENS = [60, 75, 90, 100, 120, 144, 165, 240]

/** The page's frames at `hz`: a callback runs in the next frame that starts after it was asked
 *  for, `late(n)` ms into it (1 ms unless said), and is handed that frame's start, or the start of
 *  the one `behind(n)` frames before it (none unless said). Counts every frame asked for. */
function screenAt(hz: number, late: (n: number) => number = () => LATE_MS, behind: (n: number) => number = () => 0) {
  const frameMs = 1000 / hz
  const asked = new Map<number, ReturnType<typeof setTimeout>>()
  const counted = { frames: 0 }
  let id = 0
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
    counted.frames++
    const now = performance.now()
    const start = (Math.floor(now / frameMs + 1e-9) + 1) * frameMs
    const n = ++id
    asked.set(n, setTimeout(() => { asked.delete(n); cb(start - behind(n) * frameMs) }, start + late(n) - now))
    return n
  })
  vi.stubGlobal('cancelAnimationFrame', (n: number) => { clearTimeout(asked.get(n)); asked.delete(n) })
  return counted
}

/** A clock at `fps` on a screen at `hz` over `ms`, aimed (a living rest's) unless said: each paint,
 *  from its start or once it has settled (a second in), and how many frames it asked for then. */
function run(hz: number, fps: number, { aimed = true, ms = 10_000, settled = true, late = undefined as ((n: number) => number) | undefined, behind = undefined as ((n: number) => number) | undefined } = {}) {
  const screen = screenAt(hz, late, behind)
  const at: number[] = []
  const stop = runDots(() => at.push(performance.now()), { running: true, fps, aimed, speed: 1, retint: () => {} })
  if (settled) vi.advanceTimersByTime(1_000)
  at.length = 0
  const before = screen.frames
  vi.advanceTimersByTime(ms)
  stop()
  // From its start, the first paint is the one runDots makes at once, outside any frame.
  return { at: settled ? at : at.slice(1), asked: screen.frames - before }
}
const gapsOf = (at: number[]) => at.slice(1).map((t, i) => t - at[i])
const perSecond = (at: number[], ms: number) => at.length / (ms / 1000)
/** How many a window of `ms` may hold at `fps`: the probe's own rule (`e2e/idleCost.ts`). */
const allowance = (fps: number, ms: number) => Math.ceil((fps * ms) / 1000) + 1
/** The frames a tick at `fps` takes on a screen at `hz`: the first whole frame its gap allows. */
const framesPerTick = (fps: number, hz: number) => Math.ceil((1000 / fps - TICK_GUARD_MS) / (1000 / hz) - 1e-9)

beforeEach(() => { vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance', 'Date'] }) })
afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers() })

describe('the rates each placement rests at', () => {
  it('the home page’s hero at 30, any other living orb at 20, and thinking, tools and done at 30 on a plain clock', () => {
    expect(HOME_LIVING_FPS).toBe(30)
    expect(LIVING_REST_FPS).toBe(20)
    expect(ORB_FPS).toBe(30)
  })
})

describe.each([HOME_LIVING_FPS, LIVING_REST_FPS])('a living rest at %i a second', (fps) => {
  describe.each(SCREENS)('on a %i Hz screen', (hz) => {
    const k = framesPerTick(fps, hz)
    const gap = (k * 1000) / hz

    it(`settles on every ${k === 1 ? '' : `${k}${k === 2 ? 'nd' : k === 3 ? 'rd' : 'th'} `}frame: the most this screen allows under its cap, evenly`, () => {
      const { at } = run(hz, fps)
      expect(perSecond(at, 10_000)).toBeCloseTo(1000 / gap, 0)
      expect(perSecond(at, 10_000)).toBeLessThanOrEqual(fps)
      // Every gap the same number of frames: the fake clock counts whole milliseconds.
      for (const g of gapsOf(at)) expect(Math.abs(g - gap)).toBeLessThanOrEqual(1)
    })

    it('from its start, no tick comes in short of its gap, and no five seconds hold more than its cap allows', () => {
      const { at } = run(hz, fps, { settled: false })
      for (const g of gapsOf(at)) expect(g).toBeGreaterThanOrEqual(1000 / fps - TICK_GUARD_MS)
      for (let i = 0; i < at.length; i++) {
        expect(at.filter((t) => t >= at[i] && t < at[i] + 5_000).length).toBeLessThanOrEqual(allowance(fps, 5_000))
      }
    })

    it('once settled, asks for no frame it doesn’t draw in', () => {
      const { at, asked } = run(hz, fps)
      // The frame it waits for at the end of the window is asked for and not yet drawn.
      expect(asked - at.length).toBeLessThanOrEqual(1)
    })
  })

  it('a frame is judged on when it started, not when its callback ran: callbacks 0 to 2 ms in keep it on its frame at 60 Hz', () => {
    // A busy page runs a frame's callbacks later on some frames than on others: read by when they
    // ran, two frames a gap apart could read 2 ms short and be taken for one that came too soon.
    const k = framesPerTick(fps, 60)
    const { at } = run(60, fps, { late: (n) => (n % 2 ? 0 : 2) })
    expect(perSecond(at, 10_000)).toBeGreaterThanOrEqual(60 / k - 1)
    for (const g of gapsOf(at)) expect(g).toBeLessThan((k + 0.5) * (1000 / 60))
  })

  it('a frame handed the start of one before it (a busy page, a headless host) is still drawn in once its gap is up', () => {
    // Measured on the idle-cost check's host, 2026-11-29: under load the browser hands some frames
    // the start of the frame before, so by start times a tick read a frame short of its gap while a
    // whole gap had passed since the last tick ran. The clock drew nothing in that frame and asked
    // for the next, 12 to 17 empty frames in 5 s, each counted against the page. A tick is too soon
    // only when it is short of its gap both by its frame's start and by when it runs.
    const k = framesPerTick(fps, 60)
    // Which frames are handed the one before is irregular, as it was there: about one in three.
    const behind = (n: number) => (Math.imul(n, 2654435761) >>> 0) % 3 === 0 ? 1 : 0
    const { at, asked } = run(60, fps, { behind })
    expect(asked - at.length, 'a frame it asked for and drew nothing in').toBeLessThanOrEqual(1)
    expect(perSecond(at, 10_000)).toBeGreaterThanOrEqual(60 / k - 1)
    for (const g of gapsOf(at)) expect(g).toBeGreaterThanOrEqual(1000 / fps - TICK_GUARD_MS)
    for (let i = 0; i < at.length; i++) {
      expect(at.filter((t) => t >= at[i] && t < at[i] + 5_000).length).toBeLessThanOrEqual(allowance(fps, 5_000))
    }
  })
})

describe('a headless host: its frames come as soon as they are asked for, its timers by whole milliseconds', () => {
  // Measured on the idle-cost check's host, 2026-12-01: headless Chromium draws a frame soon after
  // one is asked for, on no screen's grid, and a timer's delay is a whole number of milliseconds (a
  // `long`: 32.9 is 32), so a timer could fire up to a millisecond before the time it was aimed at.
  // Aimed at the end of its gap, the clock's timer then fired short of it, the frame came at once,
  // and the tick was too soon: the clock drew nothing in it and asked for the next, 6 and 17 empty
  // frames in two 5 s windows, over the hero's allowance. Its timer now waits whole milliseconds
  // rounded up, so it never fires before its aim.
  /** A host whose timers fire `Math.trunc(ms)` after they are set, as a browser's do, and whose
   *  frames run `late(n)` ms after they are asked for, handed that time as their start. Time moves
   *  a twentieth of a millisecond at a time. Counts every frame asked for. */
  function headless(late: (n: number) => number) {
    type Due = { at: number; id: number; run: (at: number) => void }
    const timers: Due[] = []
    const frames: Due[] = []
    const counted = { frames: 0 }
    let id = 0
    const drop = (list: Due[], n: number) => { const i = list.findIndex((d) => d.id === n); if (i >= 0) list.splice(i, 1) }
    const setT = (fn: () => void, ms?: number) => { timers.push({ at: performance.now() + Math.trunc(Number(ms) || 0), id: ++id, run: () => fn() }); return id }
    const clearT = (n?: number) => { if (n) drop(timers, n) }
    vi.stubGlobal('setTimeout', setT)
    vi.stubGlobal('clearTimeout', clearT)
    Object.assign(window, { setTimeout: setT, clearTimeout: clearT })
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
      counted.frames++
      const n = ++id
      frames.push({ at: performance.now() + late(n), id: n, run: cb })
      return n
    })
    vi.stubGlobal('cancelAnimationFrame', (n: number) => drop(frames, n))
    const step = (ms: number) => {
      for (let t = 0; t < ms; t += 0.05) {
        vi.advanceTimersByTime(0.05)
        for (const list of [timers, frames]) {
          for (const d of list.filter((d) => d.at <= performance.now())) {
            drop(list, d.id)
            d.run(d.at)
          }
        }
      }
    }
    return { counted, step }
  }
  const PAINT_MS = 0.45
  /** Each frame's latency, irregular as a loaded host's: 0.05 to 0.95 ms. */
  const jitter = (n: number) => 0.05 + ((Math.imul(n, 2654435761) >>> 0) % 19) * 0.05

  it.each([HOME_LIVING_FPS, LIVING_REST_FPS])('at %i a second: no frame asked for and passed over, and never over its cap', (fps) => {
    const host = headless(jitter)
    const at: number[] = []
    // Each paint takes the hero's measured half a millisecond (0.44 to 0.49 ms a frame), so the
    // clock asks for its next timer that much after its tick began.
    const paint = () => { at.push(performance.now()); vi.advanceTimersByTime(PAINT_MS) }
    const stop = runDots(paint, { running: true, fps, aimed: true, speed: 1, retint: () => {} })
    host.step(1_000)
    at.length = 0
    const before = host.counted.frames
    host.step(5_000)
    stop()
    expect(host.counted.frames - before - at.length, 'frames it asked for and drew nothing in').toBeLessThanOrEqual(1)
    expect(at.length).toBeLessThanOrEqual(allowance(fps, 5_000))
    expect(perSecond(at, 5_000)).toBeGreaterThanOrEqual(fps - 2)
    for (const g of gapsOf(at)) expect(g).toBeGreaterThanOrEqual(1000 / fps - TICK_GUARD_MS)
  })
})

describe('every other clock waits its whole gap, as it always has', () => {
  it(`the plain ${ORB_FPS} a second clock lands on every 3rd frame at 60 Hz, the first frame after its whole gap`, () => {
    // 33.3 ms after a tick that ran 1 ms into its frame, the next frame is the third: an unchanged
    // clock draws 20 a second on this screen, as it did before the living rest's aim.
    const { at } = run(60, ORB_FPS, { aimed: false, ms: 5_000 })
    for (const g of gapsOf(at)) expect(g).toBeCloseTo(3 * (1000 / 60), 3)
  })

  it('a living rest at 30 and a plain clock at 30 are two clocks: each keeps its own way', () => {
    screenAt(60)
    const living: number[] = [], plain: number[] = []
    const a = runDots(() => living.push(performance.now()), { running: true, fps: HOME_LIVING_FPS, aimed: true, speed: 1, retint: () => {} })
    const b = runDots(() => plain.push(performance.now()), { running: true, fps: ORB_FPS, speed: 1, retint: () => {} })
    vi.advanceTimersByTime(1_000)
    living.length = 0; plain.length = 0
    vi.advanceTimersByTime(5_000)
    a(); b()
    // To the fake clock's whole millisecond.
    for (const g of gapsOf(living)) expect(Math.abs(g - 2 * (1000 / 60))).toBeLessThanOrEqual(1)
    for (const g of gapsOf(plain)) expect(Math.abs(g - 3 * (1000 / 60))).toBeLessThanOrEqual(1)
  })
})
