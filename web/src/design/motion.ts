// PersonalClaw motion presets for Framer Motion.
//
// TWO families, and only two — pick by whether the move carries personality:
//   • `spring` — the raw tiers. Fixed-damping spatial defaults + `effects`, the
//     critically-damped transition for opacity/color/content (no overshoot ever).
//   • `physics` — the four named PRESETS (snappy/smooth/fluid/playful). Every one
//     is built by `bouncy()`, so every one scales with the user's `--bounciness`
//     slider.
// Reach for `physics` for anything spatial with character; reach for `spring.effects`
// for a fade. There is deliberately no third set of names — see docs/design/motion.md.
//
// The two dials divide cleanly, and the division is the module's contract:
//   • `prefers-reduced-motion` — an A11Y OFF-SWITCH, so it binds on EVERY family. Both
//     exit through `gated()`; there is exactly one place it is decided and one answer
//     (`instant`). No member of either family can escape it, which is why every one of
//     them is a getter or a function rather than a value.
//   • `--bounciness` — a TASTE dial, so it binds on `physics` alone. `spring` is
//     bounciness-invariant by design; see the note on `spring` for why widening it is a
//     taste decision and not a bug fix.
// `motion.test.ts` enumerates the module's exports and pins both halves, so a family
// added later is covered without anyone remembering to cover it.

import type { Transition, Variants } from 'framer-motion'

import { runtime } from './runtime'

/** True when the user has asked the platform for less motion.
 *
 *  Read at CALL time, never cached: the presets below are getters, so a mid-session
 *  OS change (or a test flipping the query) is honored on the next animation instead
 *  of whatever the media query happened to say at import. `matchMedia` is guarded for
 *  non-browser callers (SSR, a bare-node test importing this module). */
export function prefersReducedMotion(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false
  return window.matchMedia('(prefers-reduced-motion: reduce)').matches
}

/** The terminal reduced-motion transition: an instant swap with ZERO spring.
 *
 *  `type: 'tween'` is explicit on purpose. Several call sites spread a preset and
 *  override one field (`{ ...physics.fluid, stiffness: 240 }`); without an explicit
 *  type, a leftover `stiffness` would let Framer infer a spring again and the
 *  reduced-motion collapse would leak right back through the spread. */
export const instant: Transition = { type: 'tween', duration: 0 }

/** THE reduced-motion gate. Every transition this module hands out exits through here,
 *  and `instant` is the only answer it gives.
 *
 *  It exists one level ABOVE the families because that claim used to be made one level
 *  below and was false of the module. `bouncy()` documented itself as "the single place
 *  `prefers-reduced-motion` zeroes it" — true of the four `physics` presets that route
 *  through it, and untrue of `spring`, which was a static object literal routing through
 *  nothing. The ungated family was the LARGER one (72 non-test files import `spring`
 *  against 27 for `physics`), so the app's most-used transitions ignored the setting
 *  outright.
 *
 *  `<MotionConfig reducedMotion="user">` at the app root is not a substitute and never
 *  was: it neutralises framer TRANSFORMS while continuing to animate non-transform
 *  properties, so a spring on opacity/height/color still springs underneath it.
 *
 *  Read at CALL time, never cached — which is what forces every member of `spring` to be
 *  a getter and both preset-bearing variants to be functions. A value would freeze
 *  whatever the media query said at import. */
function gated(t: Transition): Transition {
  return prefersReducedMotion() ? instant : t
}

// The spatial tiers' constants, lifted out of the getters below so the three numbers
// that ARE the tiers stay one glance apart and each getter is only plumbing. Shared
// module constants rather than fresh objects per read, which keeps the reference
// identity these presets have always had.
const SPATIAL_DEFAULT: Transition = { type: 'spring', stiffness: 380, damping: 30, mass: 1 }
const SPATIAL_FAST: Transition = { type: 'spring', stiffness: 800, damping: 34, mass: 1 }
const SPATIAL_SLOW: Transition = { type: 'spring', stiffness: 200, damping: 26, mass: 1 }
/** A raised surface coming to rest: critically damped (damping ratio 1.0), response 0.3 s, so it
 *  reaches its place in about 0.4 s and never passes it. Stiffness (2π / 0.3)² ≈ 439, damping
 *  2√stiffness ≈ 41.9: the values the side-by-side review page showed before this was built. */
const SETTLE_STIFFNESS = (2 * Math.PI / 0.3) ** 2
const SETTLE: Transition = { type: 'spring', stiffness: SETTLE_STIFFNESS, damping: 2 * Math.sqrt(SETTLE_STIFFNESS), mass: 1 }
const EFFECTS_EASE: [number, number, number, number] = [0.2, 0, 0, 1]
/** The effects tween, rebuilt only when `--duration-effects` moves: its length is read per call,
 *  and the reference stays the same between moves, as the spatial tiers' do. */
let effectsLength = -1
let effectsTween: Transition = {}
function currentEffects(): Transition {
  const length = duration.effects
  if (length !== effectsLength) {
    effectsLength = length
    effectsTween = { duration: length, ease: EFFECTS_EASE }
  }
  return effectsTween
}

/** A token's number as a length in seconds, never negative. */
const seconds = (n: number, perSecond = 1): number => Math.max(0, n) / perSecond

/** The duration tokens, in seconds: the JS face of the `--duration-*` custom properties in
 *  `tokens.css`, so a CSS rule, a Tailwind class (`duration-(--duration-short)`) and a framer
 *  transition take one length from one name. Each member reads `runtime`, which the appearance
 *  store fills from the token's registry entry, so the slider in Settings → Design → Motion moves
 *  all three. Read at CALL time, never cached, for the reason the presets are getters: a variant
 *  that carries one must be a function, or it keeps the length it read at import.
 *
 *  These are raw lengths, not transitions, and they carry no reduced-motion answer of their own.
 *  A fade takes its length through `spring.effects`, which `gated()` collapses; a loop is not
 *  started at all under reduced motion (`ui/WavyProgress` says why a zero-length loop is worse).
 *  `design/noLiteralDuration.test.ts` fails on a length written as a number anywhere else. */
export const duration = {
  /** press and hover feedback: a colour, a focus ring, a chevron */
  get short(): number { return seconds(runtime.durationShort, 1000) },
  /** a fade, and a small move that settles like one; `spring.effects` takes it */
  get effects(): number { return seconds(runtime.durationEffects, 1000) },
  /** an entrance, the route crossfade */
  get medium(): number { return seconds(runtime.durationMedium, 1000) },
  /** a progress fill, a slow fade, a single earned beat */
  get long(): number { return seconds(runtime.durationLong, 1000) },
  // One cycle of a loop:
  /** a loading placeholder: the wavy progress crest; one lap of `sweep()` */
  get loading(): number { return seconds(runtime.durationLoading) },
  /** something live that waits on you: a drop target's ring and hint, a running task's ring */
  get beat(): number { return seconds(runtime.durationBeat) },
  /** a working glow breathing */
  get breath(): number { return seconds(runtime.durationBreath) },
  /** slow idle motion: the mark's sway */
  get drift(): number { return seconds(runtime.durationDrift) },
  /** an outward pulse ring: a live status dot's, and the tour's halo (`--status-pulse-speed`) */
  get statusPulse(): number { return seconds(runtime.statusPulse) },
}

/** The RAW tiers — the fixed-damping counterpart to `physics`.
 *
 *  These are deliberately BOUNCINESS-INVARIANT, and that invariance is the line between
 *  the two families rather than an oversight. `physics` is the personality family: its
 *  four presets exist precisely so one slider dials the app's whole character. `spring`
 *  is the neutral one — "gentle settle" / "snappy" / "soft" tiers an author reaches for
 *  when the move carries no character to dial, plus one fade. Widening them to
 *  `--bounciness` would mean inventing three calm-damping constants here (endpoints
 *  are specified for the four `physics` presets and for nothing else), would change
 *  the feel of ~112 call sites at every slider position below 1, and would leave the
 *  module with two families doing the same job under two sets of names — the
 *  parallel-vocabulary defect the physics reconciliation deleted. So: the a11y off-switch
 *  is a contract and is closed here; the taste dial stays where the taste lives.
 *
 *  Every member is a getter so `gated()` runs at animation time. Nothing destructures
 *  this object and nothing reads a member during module evaluation inside this file, both
 *  of which would snapshot the gate — see the note on `overlayEnter.exit`. */
export const spring = {
  /** default.spatial — gentle settle */
  get spatialDefault(): Transition { return gated(SPATIAL_DEFAULT) },
  /** fast.spatial — snappy with a little overshoot */
  get spatialFast(): Transition { return gated(SPATIAL_FAST) },
  /** slow.spatial — soft, expressive */
  get spatialSlow(): Transition { return gated(SPATIAL_SLOW) },
  /** settle — a dialog, a confirm, a toast or a switch coming to rest: critically damped,
   *  response 0.3 s, no overshoot (the UI review's F1; apple-design-motion § 4, "Start most UI at
   *  damping 1.0"). `physics.playful` overshoots by about a third, which is right for something
   *  the person threw and wrong for a sheet that just appeared: a confirm that wobbles undercuts
   *  a delete. Fixed, like the tiers above: at damping 1.0 there is no overshoot for
   *  `--bounciness` to scale. */
  get settle(): Transition { return gated(SETTLE) },
  /** effects — critically damped, no bounce (opacity/color/content).
   *
   *  A TWEEN, not a spring, so `--bounciness` has no overshoot to scale here and must
   *  not reach it: bounciness means overshoot, and stretching a fade's duration with it
   *  would make one dial mean two things (speed already has its own).
   *
   *  Reduced motion still collapses it, because a 0.2s crossfade is 0.2s of motion the
   *  user asked not to have, and because `instant` is this module's one reduced-motion
   *  answer everywhere else (`bouncy`, `swipeDismiss`, `viewTransition`). A 200ms fade
   *  here would be a second doctrine in the file whose whole job is to hold one.
   *
   *  Its length is `duration.effects`, the `--duration-effects` token, so the Fade slider
   *  reaches every fade that takes it. */
  get effects(): Transition { return gated(currentEffects()) },
}

/** A bounce spring whose overshoot scales with `runtime.bounciness` (0 → critically
 *  damped, 1 → the given playful damping). Lets one slider dial the whole app's
 *  personality without touching call sites. Lower damping = more overshoot.
 *
 *  This is THE gate for the BOUNCINESS dial: the single place the slider enters the
 *  spring family, so no preset can be added that silently ignores it. Reduced motion is
 *  gated one level out, in `gated()`, which both families exit through — this function
 *  used to own that check too, and owning it here is exactly what let `spring` escape
 *  it. The damping is computed before the gate and discarded under reduced motion; two
 *  arithmetic ops are cheaper than a second early return that would have to be
 *  remembered. */
function bouncy(stiffness: number, dampingAtPlayful: number, calmDamping: number): Transition {
  const b = Math.max(0, Math.min(1, runtime.bounciness))
  // Interpolate damping from calm (high, no overshoot) → playful (low, overshoot).
  const damping = calmDamping + (dampingAtPlayful - calmDamping) * b
  return gated({ type: 'spring', stiffness, damping, mass: 1 })
}

/** The named physics presets — the ONE set an author picks from.
 *
 *  All four are `bouncy()` springs, so all four track `--bounciness` and all four go
 *  `instant` under reduced motion. Named by FEEL, not by use case, so the choice is
 *  "how should this move?" rather than "which component am I in?".
 *
 *  The constants are the taste surface: retuning the
 *  app's whole personality is four numbers here, not a sweep of call sites. */
export const physics = {
  /** quick, minimal overshoot — controls, chevrons, press/hover feedback */
  get snappy(): Transition { return bouncy(520, 30, 46) },
  /** default UI — reach for this when nothing argues for another tier */
  get smooth(): Transition { return bouncy(320, 34, 38) },
  /** liquid, generous settle — large surfaces, layout shifts, morphs */
  get fluid(): Transition { return bouncy(180, 26, 34) },
  /** the most overshoot at bounciness=1 — the ~3-4 earned personality moments (the buddy's
   *  done flourish, something the person threw or dragged). Never a menu, a list or a count: those
   *  repeat too often to bounce, and never a dialog, a confirm or a toast: those settle
   *  (`spring.settle`).
   *  Two keyframes at most: motion springs between two values only, and throws on three. */
  get playful(): Transition { return bouncy(420, 14, 41) },
}

export const ease = {
  // PersonalClaw curves — smooth, NOT the literal Material M3 values.
  emphasized: [0.22, 0.61, 0.13, 1] as [number, number, number, number],
  emphasizedDecel: [0.08, 0.7, 0.12, 1] as [number, number, number, number],
  emphasizedAccel: [0.34, 0, 0.75, 0.12] as [number, number, number, number],
}

/** Message entrance — rise + fade with emphasized-decelerate (entrances). `animate` is a
 *  function so the length is read per animation, not once at import. */
export const messageEnter: Variants = {
  initial: { opacity: 0, y: 8 },
  animate: () => ({ opacity: 1, y: 0, transition: { duration: duration.medium, ease: ease.emphasizedDecel } }),
}

/** The entrance for what the owner opens many times an hour: a menu, the command palette,
 *  the rows of a list she keeps coming back to. Opacity alone, on the critically damped
 *  `smooth` preset, with no scale, no rise and no overshoot, and rows arrive together
 *  rather than one after another. Motion repeated that often explains nothing, so all it
 *  may do is not flash.
 *
 *  `animate` is a FUNCTION, not an object literal, and that is load-bearing. A
 *  module-level `{ transition: physics.smooth }` reads the getter ONCE at import and
 *  freezes whatever bounciness (and whatever reduced-motion answer) happened to be true
 *  then. Framer resolves a variant function per animation, so the preset is read fresh
 *  each time. */
export const fadeEnter: Variants = {
  initial: { opacity: 0 },
  animate: () => ({ opacity: 1, transition: physics.smooth }),
}

/** Menu / palette entrance — `fadeEnter`, plus an exit that fades on the effects curve.
 *
 *  It used to scale and rise in on `playful`, as one of the sanctioned bounce moments; a
 *  menu opening is the most frequent of those by far, so it no longer is one. A toast that
 *  wants to arrive with weight has its own variant (`pages/code/CodeToast.tsx`).
 *
 *  `exit` is a function for the same reason `animate` is. While `spring.effects` was a
 *  static literal an object here was harmless; now that it is a getter, a literal would
 *  read the reduced-motion gate once at import and every overlay in the app would exit on
 *  whatever the media query happened to say then. This is the one shape that turns the
 *  gate back into a snapshot, so it is the shape to look for when adding anything to this
 *  file. */
export const overlayEnter: Variants = {
  ...fadeEnter,
  exit: () => ({ opacity: 0, transition: spring.effects }),
}

/** A raised sheet's way in and its way out, along one path (apple-design-motion § 7, "Enter
 *  and exit along the same path"): it rises from `from` and leaves to the very same values, so
 *  closing retraces opening. Modal, DialogShell, SnipOverlay and the update sheet spread it on
 *  the sheet; each keeps its own `transition`. They used to leave to `scale: 0.98, y: 6` whatever
 *  they rose from, so the way out was not the way in. Values only, no transition in them, so
 *  nothing here reads the reduced-motion gate at import (see `overlayEnter`). */
export function samePath(from: { scale: number; y: number }): {
  initial: { opacity: number; scale: number; y: number }
  animate: { opacity: number; scale: number; y: number }
  exit: { opacity: number; scale: number; y: number }
} {
  return {
    initial: { opacity: 0, scale: from.scale, y: from.y },
    animate: { opacity: 1, scale: 1, y: 0 },
    exit: { opacity: 0, scale: from.scale, y: from.y },
  }
}

/** Thinking glow — slow opacity/scale pulse, one `duration.breath` per cycle. */
export const thinkingPulse: Variants = {
  animate: () => ({
    opacity: [0.45, 0.85, 0.45],
    scale: [1, 1.04, 1],
    transition: { duration: duration.breath, ease: 'easeInOut', repeat: Infinity },
  }),
}

/** Stagger a container's children by a fixed step. For FIRST-RUN moments only — the
 *  onboarding steps, Try one — and the rare walkthrough: something seen once, where the
 *  order things arrive in tells the story. A list the owner opens repeatedly renders its
 *  rows together (`fadeEnter`), and `design/highFrequencySurfacesDoNotSpring.test.ts`
 *  holds every other call site to an allowlist with its reason. */
export function stagger(step = 0.04, delayChildren = 0): Transition {
  return { staggerChildren: step, delayChildren }
}

/** A list-item entrance variant pair — rise+fade on the `smooth` preset. Pair with
 *  a parent `variants={{ animate: { transition: stagger() } }}`.
 *
 *  A function for the same reason `overlayEnter.animate` is one: an object literal
 *  would freeze the preset at import. `smooth` is critically damped at every slider
 *  position, so a list still arrives without wobble — the discipline lives in the
 *  preset choice, not in a hardcoded tween. */
export const listItemEnter: Variants = {
  initial: { opacity: 0, y: 8 },
  animate: () => ({ opacity: 1, y: 0, transition: physics.smooth }),
}

/** The step a SURFACE's regions cascade by, at maximum expressiveness. 50ms lands on
 *  `stagger()`'s own 40ms default once `expr()` has scaled it for the bold-leaning
 *  default (0.8) — so the app's region cascade IS the house step, arrived at through
 *  the dial rather than hardcoded past it. */
const REGION_STEP = 0.05
/** The fraction of `REGION_STEP` kept at expressiveness 0 — refined is a TIGHTER
 *  cascade (20ms), not a dead one. Zeroing it here would make the dial an on/off
 *  switch and duplicate what `prefers-reduced-motion` already decides. */
const REGION_STEP_FLOOR = 0.4

/** The entrance choreography for a SURFACE's REGIONS — the top-level bands of a page
 *  cascading in on arrival instead of all landing at once.
 *  Pair with `listItemEnter` on each region; `ui/motion/Entrance` is the one consumer.
 *
 *  Returns `null` under `prefers-reduced-motion`, and `null` means NO ENTRANCE AT ALL —
 *  not a shorter step. The setting asks for less motion, not quicker motion, so a
 *  faster cascade would still be a cascade; the caller's contract is to render its
 *  regions plain, with no hidden initial state and no transition. Read at CALL time
 *  like every other gate in this file, so a mid-session OS change is honored.
 *
 *  Deliberately PARAMETERLESS. A `step` argument would let each surface pick its own
 *  cascade and the app would drift back into per-page motion; one function with no
 *  inputs is what makes "every surface cascades identically" checkable rather than
 *  aspirational. It composes `stagger()` rather than computing delays of its own —
 *  there is exactly one stagger in this app and this is a caller of it. */
export function regionStagger(): Transition | null {
  if (prefersReducedMotion()) return null
  return stagger(expr(REGION_STEP, REGION_STEP_FLOOR))
}

/** The sweep: one linear turn of a thin arc per Loading sweep (`duration.loading`), repeated for
 *  as long as the arc turns. The composer's Stop control wears it while a turn runs, and holds it
 *  still while the turn waits on the owner (`ui/composer/StopSweep`).
 *
 *  Returns `null` under `prefers-reduced-motion`, and `null` means NO SWEEP AT ALL: the caller
 *  draws no arc. A loop has no shorter version to fall back to, since a zero-length lap repeated
 *  forever is still a loop (`ui/WavyProgress` says why), so this answers with an absence, as
 *  `regionStagger()` does. Read at CALL time, so a mid-session OS change and the Loading sweep
 *  slider are both honored on the next turn. Parameterless, so no call site picks its own pace. */
export function sweep(): Transition | null {
  if (prefersReducedMotion()) return null
  return { duration: duration.loading, ease: 'linear', repeat: Infinity }
}

// ─────────────────────────────────────────────────────────────────────────
// Gesture physics. Direct manipulation is not decoration:
// reduced motion zeroes the transitions a gesture RESOLVES with, and never the
// drag itself — taking the drag away would remove a function, not an effect.
// ─────────────────────────────────────────────────────────────────────────

/** The spring a dragged element settles with when the finger lets go — snapping
 *  back inside its constraints, or landing after a reorder.
 *
 *  Stiffer than `physics.snappy` on purpose: a return that loses a race with the
 *  hand that threw it reads as lag, not as softness. Same `bouncy()` family, so it
 *  still tracks the slider and still zeroes under reduced motion. */
export function dragSpring(): Transition {
  return bouncy(620, 24, 44)
}

/** How far a dragged element may stretch PAST its constraints (Framer's
 *  `dragElastic`), from `--drag-elastic`.
 *
 *  Deliberately NOT reduced-motion gated and NOT `expr()`-scaled: with elastic 0 and
 *  a zero-width constraint box the element cannot move at all, so a swipe-to-dismiss
 *  would stop being performable. The rubber band is how the gesture answers the
 *  finger; only its release transition is decoration. */
export function dragElastic(): number {
  return Math.max(0, Math.min(1, runtime.dragElastic))
}

/** Verdict + transition for a swipe-to-dismiss gesture, from Framer's
 *  `onDragEnd(_, info)`: pass `info.velocity.x` and `info.offset.x` (or the y pair).
 *
 *  Dismiss on either a fast FLICK (`--swipe-dismiss-velocity`, px/s) or a deliberate
 *  slow HAUL past `--swipe-dismiss-distance` (px) — velocity alone would make a
 *  careful drag all the way across do nothing, which reads as broken. Both thresholds
 *  are user-tunable tokens rather than magic numbers at the call site.
 *
 *  A dismissed element LEAVES on an accelerating curve (it must not overshoot back
 *  into the surface it is leaving); a kept one springs home on `dragSpring()`. */
export function swipeDismiss(velocity: number, offset = 0): { dismiss: boolean; transition: Transition } {
  const dismiss = Math.abs(velocity) >= runtime.swipeVelocity || Math.abs(offset) >= runtime.swipeDistance
  if (prefersReducedMotion()) return { dismiss, transition: instant }
  return {
    dismiss,
    transition: dismiss
      ? { duration: duration.medium, ease: ease.emphasizedAccel }
      : dragSpring(),
  }
}

// ─────────────────────────────────────────────────────────────────────────
// v2 — Expressiveness: the primary intensity dial (runtime.expressiveness,
// 0 refined … 1 bold; default 0.8). EVERY expressive treatment scales through
// `expr()` so one Design-panel knob governs the whole motion/morph/3D language.
// Reduced-motion overrides this to near-static independently (MotionConfig +
// the global CSS rule) — expr() is the *aesthetic* dial, not the a11y switch.
// ─────────────────────────────────────────────────────────────────────────

/** Scale an intensity value by the current expressiveness (0..1). `floor` is the
 *  fraction kept at expressiveness 0 (so refined ≠ dead — e.g. a control still
 *  gets a hint of its move). `expr(x)` → x·(floor + (1-floor)·expressiveness).
 *  Examples: `expr(3, 0.3)` = hover-lift px (keeps 30% when refined); `expr(0.05, 0.4)`
 *  = press-scale bonus; `expr(1.06, 0.5)` = hover scale that halves its *bonus*
 *  when refined. */
export function expr(max: number, floor = 0.35): number {
  const e = Math.max(0, Math.min(1, runtime.expressiveness))
  return max * (floor + (1 - floor) * e)
}

/** True when expressiveness is high enough to warrant a HEAVY effect (gooey
 *  merge, big 3D flip, particle burst). Below the threshold those effects are
 *  skipped entirely (the refined tier shouldn't just shrink them, it drops them).
 *  Default gate 0.5 → heavy effects are on for the bold-leaning default (0.8). */
export function exprHeavy(threshold = 0.5): boolean {
  return runtime.expressiveness >= threshold
}

/** Run a DOM update inside a View Transition when the platform supports it, else
 *  run it synchronously (progressive enhancement).
 *
 *  **`update` is never gated on the transition — it runs exactly once on every
 *  path.** That is the whole contract, because callers pass their *state* change in
 *  here: a transition that swallowed or delayed it would turn decoration into a lost
 *  navigation. The three paths that would otherwise drop it:
 *   1. **No API** — jsdom, and any browser without View Transitions: run it directly.
 *      Note which layer actually carries survival here: the `catch` below would
 *      recover this case too (calling `undefined` throws a `TypeError`), so the
 *      `typeof` guard is a FAST PATH and a statement of intent, not the safety net.
 *      It is here so a third of browsers don't drive normal control flow through an
 *      exception on every navigation.
 *   2. **A throwing `startViewTransition`** — a detached document, an implementation
 *      that refuses: recovered in the `catch`, hence the run-once latch (the throw
 *      may have come *after* the callback was invoked). An error thrown by `update`
 *      itself is re-raised, never recovered — see the comment on the `catch`.
 *   3. **An animation that never settles** — the returned transition's promises are
 *      never awaited. Awaiting `.finished`/`.ready` before the update is exactly the
 *      bug this function exists to make unwritable, so this function is not `async`
 *      and returns `void`. Its two decoration promises get a no-op `catch`: the
 *      platform rejects them when it skips the transition (a second navigation, a
 *      reload), and unhandled they surfaced as an uncaught InvalidStateError on every
 *      quick pair of navigations. `updateCallbackDone` is left alone, so an update that
 *      fails after the call returned still surfaces.
 *  The one mode not defended is an implementation that never invokes the callback at
 *  all; the spec requires it to run even when the transition is *skipped* (hidden
 *  document, a second transition starting), so a timer to second-guess that would be
 *  a shim guarding nothing.
 *
 *  Reduced motion is gated HERE and nowhere else, read at CALL time via
 *  `prefersReducedMotion()` — the reduced-motion answer is "no transition at all",
 *  the instant swap. There is deliberately no `reduce` parameter: a caller could
 *  forget it, or pass `false` and quietly overrule the user's OS setting. */
export function viewTransition(update: () => void): void {
  // `lib.dom` types this as always present, which is a lie on any browser without View
  // Transitions — hence the `| undefined` and the runtime check rather than a bare call.
  const start = document.startViewTransition as Document['startViewTransition'] | undefined
  if (prefersReducedMotion() || typeof start !== 'function') { update(); return }
  let ran = false
  let updateFailed = false
  const once = () => {
    if (ran) return
    ran = true
    try { update() } catch (err) { updateFailed = true; throw err }
  }
  try {
    const transition = start.call(document, once) as Partial<ViewTransition> | undefined
    transition?.ready?.catch(() => {})
    transition?.finished?.catch(() => {})
  } catch (err) {
    // Two very different throws surface at the same place, and conflating them is a
    // real defect: `update` failing (a render error travelling out through the
    // callback) must reach the caller, or a broken page goes silently blank. Only a
    // refusal to START the transition is recovered here — and the latch makes that
    // recovery a no-op when the implementation had already invoked the callback.
    if (updateFailed) throw err
    once()
  }
}
