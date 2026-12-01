/** How the agent orb is painted, in chat and in the buddy: into a canvas of its own, at most
 *  `ORB_FPS` times a second while it moves, and at once when the scheme moves the ink. It is the
 *  capped clock both orbs paint the halftone on (`AgentOrb.tsx`, `BuddyOrb.tsx`). What moves with
 *  the dots (a change of state's morph) moves on the same clock, through `cappedDriver`, so nothing
 *  about the orb asks for a frame between two of its paints. */

import { useEffect, useState, type RefObject } from 'react'
import type { ValueTransition } from 'framer-motion'
import { onEditorTokensChange } from '../design/editorTheme'

/** The instant a still frame is painted at. A still form is the same at every instant, so this is
 *  only the time the paint is handed. */
export const STILL_AT = 0.6

/** The most frames a second the orb's dots are painted at while they move, whatever the display
 *  offers: at 30 rather than 120 a working orb costs about a third of the CPU and of the GPU time
 *  (`docs/design/buddy/decisions/rig.md`, "The buddy's frame rate"). */
export const ORB_FPS = 30
/** A living orb's rest (`orb/livingRest.ts`) paints at most this many frames a second wherever it
 *  idles, but for the home page's hero (`HOME_LIVING_FPS`). Its clock aims so it lands on the rate,
 *  evenly, and never comes in short of it (`waitFor`, `tooSoon`). A change of state on it paints at
 *  `ORB_FPS`. */
export const LIVING_REST_FPS = 20
/** The home page's hero orb, the new chat's, rests at this rate: the first thing people see, and a
 *  spark round the rim judders most at low rates (the Orchestrator's call, 2026-11-28, golani: "You
 *  decide"). Idle is held to no frame at all but for it, at this rate (`e2e/idleCost.ts`,
 *  `IDLE_HERO_ORB_FPS`). */
export const HOME_LIVING_FPS = 30

/** An ink as the painter takes it. */
export function tintOf(ink: string | undefined): { r: number; g: number; b: number } | undefined {
  if (!ink) return undefined
  const hex = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(ink.trim())
  if (hex) {
    const h = hex[1].length === 3 ? hex[1].replace(/./g, (c) => c + c) : hex[1]
    const n = parseInt(h, 16)
    return { r: (n >> 16) & 255, g: (n >> 8) & 255, b: n & 255 }
  }
  const fn = /^rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)/i.exec(ink.trim())
  return fn ? { r: Number(fn[1]), g: Number(fn[2]), b: Number(fn[3]) } : undefined
}

export interface DotLoop {
  /** Whether the dots or the pose move now; otherwise one still is painted. */
  running: boolean
  /** The most frames a second: `ORB_FPS` unless set, `null` for every frame the display draws. */
  fps?: number | null
  /** A living rest's clock (`waitFor`, `tooSoon`): it lands on its rate and never short of it. Every
   *  other clock waits its whole gap, as it always has. */
  aimed?: boolean
  /** The drawing's own speed, which the time it is painted at is scaled by. */
  speed: number
  /** Reads the tokens again: called on a scheme change, before the repaint it causes. */
  retint: () => void
}

type Tick = (now: number) => void

/** One clock per rate, and a living rest's apart from the plain one at the same rate (the home orb's
 *  30 is thinking's 30 too). In each of its frames the updates run first (a pose's values), then the
 *  paints that read them, so everything on one clock shares one frame. `last` is when its last tick
 *  ran, `lastFrame` the start of the frame it ran in, and `aim` how early its timer fires (an aimed
 *  clock's only, `waitFor`, `tooSoon`). */
interface Clock {
  update: Set<Tick>; paint: Set<Tick>; wait: number; raf: number; frame: object | null
  aimed: boolean; last: number; lastFrame: number; aim: number
}
const clocks = new Map<string, Clock>()

/** How early a living rest's clock first asks for its next frame: half a 60 Hz frame. */
export const AIM_EARLY_MS = 8
/** How much short of its gap a tick of a living rest's may come: at most this, so no five seconds
 *  hold more ticks than its rate allows (`e2e/idleCost.ts`, `heroOrbAllowance`). */
export const TICK_GUARD_MS = 0.5

/** How long a clock waits before it asks for its next frame, from the start of its last tick.
 *
 *  A living rest's clock aims early, so the frame after its timer is the one its rate wants: at 20
 *  every 3rd frame at 60 Hz and every 6th at 120 Hz, at 30 every 2nd and 4th. Waiting the whole gap after a tick
 *  and then for a frame landed each tick up to a frame late, so it drew about 19 a second, 3 and 4
 *  frames apart. It aims half a 60 Hz frame early at first, and later on a screen whose frames would
 *  bring the tick in too soon (`tooSoon`). Every other clock waits its whole gap, as it always has: a
 *  change there is one the eye would see (thinking, tools, done). */
function waitFor(fps: number, c: Clock): number {
  const gap = 1000 / fps
  if (!c.aimed || !c.last) return gap
  // A timer waits whole milliseconds (its delay is a `long`: 32.9 waits 32), so the wait is rounded
  // up: rounded down, a timer aimed at the end of the gap fired up to a millisecond short of it, and
  // on a host that draws a frame as soon as one is asked for (headless Chromium, the idle-cost
  // check's) that frame came too soon and was passed over, 6 and 17 in two 5 s windows.
  return Math.max(0, Math.ceil(c.last + gap - c.aim - performance.now()))
}

/** Whether a living rest's frame came before its gap was up, on a screen whose frames don't divide
 *  it (at 20: 90, 144, 165 Hz): then it draws nothing in it and takes the next frame, and aims its
 *  timer late enough that the frame after it is no longer that one, so this happens once a screen,
 *  not each tick. Its rate is then the most this screen's frames allow under its cap (18 at 90 Hz
 *  for a 20 cap), never more. Whether it came too soon is judged on the frames' own start times (`frame`,
 *  what the browser hands each frame), which sit on the screen's grid: a callback's own time
 *  wanders by a fraction of a millisecond, which would read a 3rd frame at 60 Hz as short of its
 *  gap. A frame short by its start but a whole gap after the last tick ran is not too soon either:
 *  a busy page hands some frames the start of the one before. The aim is learnt on callback times
 *  (`now`), which the timer runs on, with a guard's more room, so a timer that fires a little early
 *  still misses that frame. */
function tooSoon(fps: number, c: Clock, frame: number, now: number): boolean {
  if (!c.aimed || !c.last) return false
  const gap = 1000 / fps
  if (frame - c.lastFrame >= gap - TICK_GUARD_MS) return false
  // A busy page (a loaded or headless host) can hand a frame the start of the one before it, so by
  // start times it reads a frame short while a whole gap has passed since the last tick ran: it is
  // drawn in, and the aim is left as it was. Too soon is short by both.
  if (now - c.last >= gap - TICK_GUARD_MS) return false
  c.aim = Math.max(0, Math.min(c.aim, c.last + gap - now - 2 * TICK_GUARD_MS))
  return true
}

/** Runs `tick` at most `fps` times a second until the returned stop is called. A capped clock waits
 *  out the gap on a timer and only then asks for a frame, so the page draws nothing at all between
 *  two ticks; with nothing left on it, it asks for no frame at all. */
function onTick(fps: number, stage: 'update' | 'paint', tick: Tick, aimed = false): () => void {
  const key = `${fps}${aimed ? ' aimed' : ''}`
  let clock = clocks.get(key)
  if (!clock) {
    clocks.set(key, (clock = { update: new Set(), paint: new Set(), wait: 0, raf: 0, frame: null, aimed, last: 0, lastFrame: 0, aim: AIM_EARLY_MS }))
  }
  const c = clock
  const idle = () => !c.update.size && !c.paint.size
  const arm = () => {
    if (c.wait || c.frame) return
    c.wait = window.setTimeout(() => {
      c.wait = 0
      // The frame this clock asked for: one it gave up on, and did not get to cancel, runs nothing.
      const frame = (c.frame = {})
      const run = (at: number) => {
        if (c.frame !== frame) return
        const now = performance.now()
        if (tooSoon(fps, c, at, now)) { c.raf = requestAnimationFrame(run); return }
        c.frame = null
        c.raf = 0
        c.last = now
        c.lastFrame = at
        for (const each of [...c.update]) each(now)
        for (const each of [...c.paint]) each(now)
        if (!idle()) arm()
      }
      c.raf = requestAnimationFrame(run)
    }, waitFor(fps, c))
  }
  c[stage].add(tick)
  arm()
  return () => {
    c[stage].delete(tick)
    if (!idle()) return
    window.clearTimeout(c.wait)
    cancelAnimationFrame(c.raf)
    c.wait = 0
    c.raf = 0
    c.frame = null
    // Started again, it waits a whole gap first and aims afresh, as a clock just started does.
    c.last = 0
    c.aim = AIM_EARLY_MS
  }
}

/** A motion-library driver on the capped clock: an animation it drives moves its value at most
 *  `fps` times a second, in the frame the dots are painted in and before they are, rather than on
 *  every frame the display draws. */
export function cappedDriver(fps: number = ORB_FPS): NonNullable<ValueTransition['driver']> {
  return (update) => {
    let stop: (() => void) | undefined
    return {
      start: () => { stop ??= onTick(fps, 'update', update) },
      stop: () => { stop?.(); stop = undefined },
      now: () => performance.now(),
    }
  }
}

/** Paints `paint` at once, and while `running` again at most `fps` times a second, on the capped
 *  clock. A scheme change repaints at once, moving or still, so the new ink shows in the frame the
 *  change lands in rather than at the next capped paint. Returns what stops it. */
export function runDots(paint: (t: number) => void, { running, fps = ORB_FPS, speed, retint, aimed = false }: DotLoop): () => void {
  const now = () => (running ? (performance.now() / 1000) * speed : STILL_AT)
  const stopRetint = onEditorTokensChange(() => { retint(); paint(now()) })
  paint(now())
  if (!running) return stopRetint
  if (fps) {
    const stop = onTick(fps, 'paint', () => paint(now()), aimed)
    return () => { stop(); stopRetint() }
  }
  let live = true
  let raf = 0
  const loop = () => {
    if (!live) return
    paint(now())
    raf = requestAnimationFrame(loop)
  }
  raf = requestAnimationFrame(loop)
  return () => { live = false; stopRetint(); cancelAnimationFrame(raf) }
}

/** Whether `ref`'s element is on screen: an orb scrolled out of view pauses. On screen wherever
 *  there is no way to tell. */
export function useOnScreen(ref: RefObject<Element | null>): boolean {
  const [onScreen, setOnScreen] = useState(true)
  useEffect(() => {
    const el = ref.current
    if (!el || typeof IntersectionObserver === 'undefined') return
    const io = new IntersectionObserver(([entry]) => setOnScreen(entry.isIntersecting))
    io.observe(el)
    return () => io.disconnect()
  }, [ref])
  return onScreen
}
