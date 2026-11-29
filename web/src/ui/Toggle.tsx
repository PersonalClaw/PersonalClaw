import { motion } from 'framer-motion'
import { spring } from '../design/motion'
import { useFieldDescription } from './forms'

/** The compact widths' 44 px hit box, every switch's: min-h-11 and min-w-11 are 2.75rem, and `max-lg:`
 *  is under 1024 px. */
export const TOUCH_TARGET = 'max-lg:min-h-11 max-lg:min-w-11'

/** The ONE canonical on/off switch for the whole app. A pill track + a knob that
 *  springs across on toggle and stops at its end, never past it (`spring.settle`). On: the primary
 *  track and an on-primary knob. Off: a neutral track ringed in the muted ink, with a muted knob.
 *  role="switch" + aria-checked for
 *  a11y. Replaces ~11 hand-rolled inline-styled copies scattered across pages. */
export function Toggle({
  on, onChange, label, disabled = false, disabledReason, size = 'md', readOnly = false, decorative = false,
}: {
  on: boolean
  /** Omit + set readOnly for a display-only indicator (renders a non-interactive
   *  span, so it can sit inside a larger clickable row without nesting buttons). */
  onChange?: (v: boolean) => void
  label?: string
  disabled?: boolean
  /** WHY this switch is unavailable, when `disabled` is true — the same contract `Button` carries.
   *
   *  A natively disabled switch leaves the tab order, so a keyboard user tabs straight past it and
   *  never learns the control exists, let alone what would unlock it. Measured on
   *  `#/settings/account`: both security switches were `disabled`, `title: null`, `NOT focusable`,
   *  with the precondition ("Set a password first") living only in the row's hint prose.
   *
   *  Given a reason the switch stays REACHABLE and announces it — `aria-disabled` (semantically
   *  unavailable, still focusable) with the click suppressed in the handler, plus the reason as its
   *  `title`. Omit it and nothing changes: `disabled` stays native, which is right when the
   *  unavailability is transient (in-flight, still loading) rather than a precondition to fix. */
  disabledReason?: string
  /** 'sm' for dense rows (h-5 w-9), 'md' default (h-6 w-10). */
  size?: 'sm' | 'md'
  readOnly?: boolean
  /** Purely visual — the switch sits INSIDE an already-labeled clickable control
   *  (a wrapping <button aria-label>). Hidden from the a11y tree so it doesn't
   *  surface as a second, unnamed switch node duplicating the button. */
  decorative?: boolean
}) {
  // ── THE SENTENCE BESIDE THE SWITCH BECOMES THE SWITCH'S DESCRIPTION ─────────────────────────
  //
  // `Row`, `settingsUI`'s `Field` and `ui/forms`' `Field` all publish the id of the hint they
  // render, exactly so the control inside can claim it (`Row`'s own comment says so). Six
  // form-family primitives already claim it — `TextInput`, `TextArea`, `NumberField`, `DateInput`,
  // `Select`, `ChipInput`. Toggle was the family's one non-consumer.
  //
  // 🔴 Measured on a demo-seeded home across all 34 `#/settings/*` subpages: 61 switches render, 58
  // of them sit inside a wrapper that publishes a hint id, and **0 carried any `aria-describedby`** —
  // so every one of those 58 visible sentences was sighted-only. A screen-reader user heard
  // "Timestamps, switch, off" and none of "Display a time on each message." After this, 53 of the 58
  // resolve `aria-describedby` to the hint's exact text; the other 5 are soft-off and keep their
  // reason instead (below). Nothing else changed: the switch, hint and row `getBoundingClientRect`
  // are byte-identical before and after on all 18 panels that render a hinted switch.
  //
  // axe cannot see this: a paragraph that happens to sit beside a switch is valid HTML with no
  // rule to violate. It is SC 1.3.1 (Info and Relationships) — a relationship conveyed only by
  // proximity. It is NOT 4.1.2: the name, role and state were all present and correct.
  const { describedBy: fieldDescribedBy, invalid } = useFieldDescription()
  const sm = size === 'sm'
  const knob = sm ? 14 : 16
  const travel = sm ? 16 : 18
  const trackCls = `relative inline-flex shrink-0 items-center rounded-pill transition-colors ${sm ? 'h-5 w-9' : 'h-6 w-10'}`
  // Off, the knob and a 1 px ring round the track are the muted ink, so the knob's place on the track
  // (the state) and the track's edge on the page (the control) both clear the 3:1 a control needs
  // (WCAG 1.4.11): the knob 4.42:1 on the track in dark and 7.77:1 in light, the ring at least
  // 5.17:1 on every ground a switch sits on. Off used to draw the knob in on-primary with no ring,
  // 1.32:1 and 1.21:1, an empty pill (`anOffSwitchShowsItsState.test.tsx`). The ring is an inset
  // shadow, so the switch keeps its size. On is unchanged.
  const trackStyle = on
    ? { background: 'var(--color-primary)' }
    : { background: 'var(--color-surface-highest)', boxShadow: 'inset 0 0 0 1px var(--color-on-surface-low)' }
  const knobEl = (
    <motion.span
      className="ml-0.5 inline-block rounded-full"
      style={{ width: knob, height: knob, background: on ? 'var(--color-on-primary)' : 'var(--color-on-surface-low)' }}
      animate={{ x: on ? travel : 0 }}
      transition={spring.settle}
    />
  )
  if (readOnly || !onChange) {
    // Decorative: no switch role/aria — the wrapping labeled control is the a11y
    // node. Otherwise a standalone display switch keeps role+state+label.
    // `decorative` stays undescribed on purpose — it is `aria-hidden`, so an `aria-describedby` on
    // it would point out of the a11y tree from a node the tree does not contain.
    return decorative
      ? <span aria-hidden className={trackCls} style={trackStyle}>{knobEl}</span>
      : <span role="switch" aria-checked={on} aria-label={label} aria-describedby={fieldDescribedBy} aria-invalid={invalid} className={trackCls} style={trackStyle}>{knobEl}</span>
  }
  // 🪤 THE `sm` TRACK IS 20px TALL, AND A TARGET MUST BE 24px (WCAG 2.2 SC 2.5.8).
  //
  // The button used to BE the track, so an `sm` switch was a 36×20 target. axe reported
  // `[serious] target-size: Target has insufficient size (36px by 20px, should be at least
  // 24px by 24px)` on five of them at once, on the settings hub.
  //
  // SC 2.5.8's undersized-target exception does NOT rescue it, and the reason is easy to measure
  // wrongly: switch-to-switch centres are 34–107px apart, which looks like ample spacing. But the
  // exception requires the 24px circle to clear *another target*, and on the settings hub each
  // switch sits inside a full-card nav overlay (`bento.tsx`: a `<button aria-label="Open … settings"
  // class="absolute inset-0">`). The circle is inside that button by construction, so the exception
  // can never apply to a control embedded in a larger clickable surface.
  //
  // So the button becomes a transparent 24px-tall hit box and the TRACK moves inside it. The track
  // still renders at 20px, and `-my-0.5` gives the extra 4px back to the layout, so the switch
  // occupies exactly the space it did before: same visual, same row heights, a reachable target.
  // `md` is already 24px tall and needs no correction — its wrapper is the same height as its track.
  // Reachable-but-unavailable only when there is a reason to announce; otherwise stay native.
  // 🪤 THE DIMMING HAS TO MOVE WITH THE SEMANTICS: `disabled:opacity-40` cannot match an
  // `aria-disabled` element, so a soft-off switch would look fully enabled while refusing to
  // toggle. Both selectors are named below (`Button` hit this exact trap).
  const softOff = disabled && !!disabledReason
  // 🪤 `aria-describedby` OUTRANKS `title`, so claiming the hint unconditionally would DELETE the
  // soft-off reason from what a screen reader announces. A soft-off switch carries its reason in
  // `title` — the kit's convention, confirmed on `Button`, which measured an sr-only describedby
  // target being concatenated into the accessible NAME instead. `title` is the only carrier here,
  // and per accname a resolved `aria-describedby` wins outright.
  //
  // 8 call sites pass a `disabledReason` to a switch (the "Open at login" is the 8th,
  // and it is soft-off only where Electron implements no login item — so the 5 below is unchanged:
  // on macOS, its seeded state, it is a live switch), and 5 of the 58 hinted switches were
  // soft-off in the seeded state — soft-off is a STATE, not a call site, so that 5 moves with the
  // precondition while the 7 does not. On 3 of the 5 the row hint and the reason say the same thing
  // ("No model bound for this use case — bind one in Models to use this." vs "No model is bound for
  // this use case — bind one in Models first"), so pointing at the hint would have traded a sentence
  // for its own paraphrase. On 2 — account's "Require a 2FA code" and inbox's "Auto-execute the
  // trivial tier" — the hint genuinely adds what the reason omits (the 2FA row's hint carries the
  // extra "verify a code works before requiring it", and the inbox row's the entire undo contract).
  //
  // The reason still wins there, and deliberately: it is the blocking fact, and the loss is
  // transient and self-healing — clear the precondition, the switch stops being soft-off, and the
  // hint becomes its description on the same render. Announcing why a control is unusable beats
  // describing what it would do if it were.
  const describedBy = softOff ? undefined : fieldDescribedBy
  // 🪤 EVERY SWITCH THAT TAKES A CLICK IS A 44 px TARGET BELOW THE LARGE BREAKPOINT (`TOUCH_TARGET`),
  // the kit's 24 px box above it. The track is drawn the same: only the transparent box around it
  // grows, and with it the row. It was an opt-in, set on one switch, while the UI quality matrix held
  // 102 others under 44 px on 31 surfaces; they moved at once. A read-only or decorative switch is
  // no target, so it keeps its size.
  return (
    <button
      type="button" role="switch" aria-checked={on} aria-label={label}
      aria-describedby={describedBy}
      aria-invalid={invalid}
      disabled={disabled && !softOff}
      aria-disabled={softOff || undefined}
      title={softOff ? disabledReason : undefined}
      onClick={() => { if (!softOff) onChange(!on) }}
      className={`inline-flex shrink-0 items-center justify-center rounded-pill disabled:cursor-not-allowed disabled:opacity-40 aria-disabled:cursor-not-allowed aria-disabled:opacity-40 ${sm ? 'h-6 -my-0.5' : 'h-6'} ${TOUCH_TARGET}`}
    >
      <span className={trackCls} style={trackStyle}>{knobEl}</span>
    </button>
  )
}
