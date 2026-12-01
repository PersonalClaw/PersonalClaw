/** The hero orb's living rest: what the 64 px orb on the new-chat page does while nothing runs.
 *
 *  Four loops take turns, each playing twice: Breathe & listen (4 s), Look around (5 s), Spark &
 *  twinkle (5 s) and Beat & scan (4.5 s). Each one's motion rises from the resting pose over
 *  `OVERLAP` seconds and settles back to it over its last `OVERLAP`, while the next is already
 *  rising, so for that second or so the two motions add: there is no stop, no snap and no restart.
 *  One low warmth runs through all of them on its own 9 s breath, so the colour never drops out at
 *  a seam. A round is `ROUND` seconds (about 32).
 *
 *  Ported as drawn on the owner's review page (2026-11-27, "the queue, flowing"): the formulas are
 *  that page's, unchanged. Everything is a pure function of the dot and the page clock, as the
 *  halftone module asks. Under reduced motion it is one still, Breathe & listen at `STILL_P`. */

// The halftone module's small maths, restated so this module and the one that draws it import in
// one direction only (`halftone.ts` imports this).
const TAU = Math.PI * 2
const clamp = (x: number, a = 0, b = 1) => Math.min(b, Math.max(a, x))
const fr = (x: number) => x - Math.floor(x)
const sm = (x: number) => { const c = clamp(x); return c * c * (3 - 2 * c) }

/** A sphere dot as a loop reads it: its place on the tipped sphere and its own phase. */
export interface RestDot { x: number; y: number; z: number; h: number }
/** A dot's look: `[x, y, v (size and brightness), alpha, alive mix]`. */
export type Look = [number, number, number, number, number]

const ease = (x: number) => (1 - Math.cos(TAU * x)) / 2

/** The resting pose, as the still sphere draws it. */
export const restLook = (q: RestDot, front: number): Look => [q.x, q.y, 0.22 + 0.2 * front, 0.35 + 0.65 * front, 0]

export interface Loop { id: string; name: string; loop: number; dot: (q: RestDot, front: number, p: number) => Look }

export const LOOPS: readonly Loop[] = [
  {
    id: 'breathe', name: 'Breathe & listen', loop: 4,
    // Swells about 5% and warms; at the top of each breath one ring leaves the centre.
    dot: (q, front, p) => {
      const b = ease(p), k = 1 + 0.055 * b
      let v = 0.2 + 0.2 * front + 0.22 * b * front, m = 0.4 * b * front * front
      if (p > 0.45) {
        const s = (p - 0.45) / 0.55, d = Math.hypot(q.x, q.y)
        const w = Math.exp(-((d - s * 1.7) ** 2) / 0.02) * (1 - s)
        v += 0.36 * w * front; m = Math.max(m, 0.6 * w)
      }
      return [q.x * k, q.y * k, v, 0.35 + 0.65 * front, m]
    },
  },
  {
    id: 'look', name: 'Look around', loop: 5,
    // Turns left and right as if following you, with a soft light leading the turn.
    dot: (q, _front, p) => {
      const a = 0.3 * Math.sin(TAU * p), ca = Math.cos(a), sa = Math.sin(a)
      const x = q.x * ca + q.z * sa, z = -q.x * sa + q.z * ca, front = (z + 1) / 2
      const th = 2.2 * Math.sin(TAU * p + 0.6), lx = 0.7 * Math.sin(th), ly = -0.35, lz = 0.65
      const n = Math.hypot(lx, ly, lz), shade = Math.max(0, (x * lx + q.y * ly + z * lz) / n), s2 = shade * shade
      return [x, q.y, 0.14 + 0.12 * front + 0.5 * s2, 0.3 + 0.7 * front, 0.42 * s2 * shade]
    },
  },
  {
    id: 'spark', name: 'Spark & twinkle', loop: 5,
    // A coral spark circles the rim, and dots it passes twinkle after it.
    dot: (q, front, p) => {
      const ang = Math.atan2(q.y, q.x), rim = Math.hypot(q.x, q.y), tail = fr(p - ang / TAU + 1)
      const spark = rim > 0.75 && front > 0.3 ? Math.exp(-(tail * tail) / 0.003) : 0
      const glow = q.h < 0.32 ? Math.exp(-tail / 0.07) * (0.6 + 0.4 * Math.sin(TAU * (tail * 6 + q.h))) : 0
      return [q.x, q.y, 0.22 + 0.2 * front + 0.55 * spark + 0.34 * glow * front, 0.35 + 0.65 * front, Math.max(0.95 * spark, 0.7 * glow)]
    },
  },
  {
    id: 'beat', name: 'Beat & scan', loop: 4.5,
    // Two soft beats warm the core, then a band of light passes top to bottom.
    dot: (q, front, p) => {
      const beat = (c: number) => Math.exp(-((p - c) ** 2) / 0.0011)
      const b = beat(0.05) + 0.75 * beat(0.17), k = 1 + 0.045 * b
      const core = Math.max(0, 1 - Math.hypot(q.x, q.y) * 1.25)
      let v = 0.22 + 0.2 * front + 0.2 * b * front, m = 0.6 * b * core
      if (p > 0.33 && p < 0.88) {
        const pos = -1.3 + 2.6 * (p - 0.33) / 0.55, w = Math.exp(-((q.y - pos) ** 2) / 0.028)
        v += 0.34 * w * front; m = Math.max(m, 0.45 * w * front)
      }
      return [q.x * k, q.y * k, v, 0.35 + 0.65 * front, m]
    },
  },
]

/** How many times each loop plays, and how long its rise and its settle each take, in seconds. */
export const REPEAT = 2
export const OVERLAP = 1.3
/** Each loop's window, where it starts in the round, and the round's length, in seconds. */
export const SPAN: readonly number[] = LOOPS.map((l) => l.loop * REPEAT)
export const START: readonly number[] = SPAN.reduce<number[]>((acc, _d, i) => { acc.push(i ? acc[i - 1] + SPAN[i - 1] - OVERLAP : 0); return acc }, [])
export const ROUND = SPAN.reduce((a, d) => a + d, 0) - LOOPS.length * OVERLAP
/** Where in its loop the reduced-motion still is drawn: Breathe & listen, mid-breath. */
export const STILL_P = 0.45

/** The low warmth at the front of the sphere that runs through every loop, on its own 9 s breath. */
export const warmth = (front: number, t: number) => 0.1 * front * front * (0.55 + 0.45 * Math.sin(TAU * t / 9))

/** One loop's part of the queue at a moment: the loop, where it is in its loop, and how much of its
 *  motion shows (0 at both ends of its window, 1 inside). */
export interface Part { loop: Loop; p: number; env: number }

/** The envelope a loop's motion is scaled by, `local` seconds into its window of `span`. */
export const envelope = (local: number, span: number) => sm(local / OVERLAP) * sm((span - local) / OVERLAP)

/** Every loop whose window covers `t` (seconds), with its phase and envelope. */
export function queueAt(t: number): Part[] {
  const u = fr(t / ROUND) * ROUND
  const parts: Part[] = []
  LOOPS.forEach((loop, i) => {
    let local = u - START[i]
    if (local < 0) local += ROUND
    if (local >= SPAN[i]) return
    parts.push({ loop, p: fr(local / loop.loop), env: envelope(local, SPAN[i]) })
  })
  return parts
}

/** A dot's look at rest while the queue is `parts` at time `t`: the resting pose, every part's
 *  motion added by its envelope, and the warmth. */
export function livingLook(q: RestDot, front: number, parts: readonly Part[], t: number): Look {
  const r = restLook(q, front)
  const d: Look = [r[0], r[1], r[2], r[3], 0]
  let m = 0
  for (const part of parts) {
    const e = part.loop.dot(q, front, part.p)
    for (let j = 0; j < 4; j++) d[j] += (e[j] - r[j]) * part.env
    m = Math.max(m, e[4] * part.env)
  }
  d[4] = clamp(Math.max(m, warmth(front, t)))
  return d
}

/** A dot's look in the reduced-motion still: Breathe & listen at `STILL_P`, whole. */
export const stillLook = (q: RestDot, front: number): Look => {
  const e = LOOPS[0].dot(q, front, STILL_P)
  return [e[0], e[1], e[2], e[3], clamp(e[4])]
}
