import { motion, AnimatePresence, useReducedMotion } from 'framer-motion'
import { Loader2, type LucideIcon } from 'lucide-react'
import { cx } from './cx'
import { TOUCH_TARGET } from './Toggle'
import { Tooltip, type TooltipTriggerProps } from './Tooltip'
import { spring, physics, exprHeavy, duration, instant } from '../design/motion'
import { phaseToken } from '../lib/workPhase'

/** Listening's tone, the one the microphone's capture chip wears (`MicCaptureChip`). */
const LISTENING_TONE = phaseToken('listening')

/** Round icon button — pill hit area, rounded outline icon (ROND feel).
 *  A press and a hover show by colour, at once (the `active:` tint is the hover's), plus a
 *  soft hover halo (bold only) so the button "lights up" under the cursor. It does not scale
 *  on press or hover: it used to, on a spring, and a control pressed that often should not
 *  wobble. Keeps the icon-morph (`iconKey`) and success `bloom` moments. Yields to
 *  reduced-motion; halo drops below the heavy-effect threshold. */
export function IconButton({
  icon: Icon, label, title, tip, onClick, active, activeTone = 'neutral', expanded, filled, size = 40, iconSize = 20, className, disabled, disabledReason, loading = false, iconKey, bloom, tone = 'neutral',
}: {
  icon: LucideIcon
  label: string
  /** Tooltip override — defaults to `label`, exactly as `ui/SquareIconButton` already does.
   *
   *  Needed when the NAME has to carry a row's subject and the tooltip should stay short: on
   *  `#/notifications` the name is `Delete: <notification title>` (83 rows, otherwise 83 identical
   *  names in the AX tree) while the hover hint stays "Delete". */
  title?: string
  /** What the control does, said before it is used: shown as a real tooltip (`ui/Tooltip`) on hover
   *  and keyboard focus, and its description at all times. With it the button carries no native
   *  title; a `disabledReason` joins the tip. */
  tip?: string
  onClick?: (e: React.MouseEvent) => void
  active?: boolean
  /** The tone `active` takes. `listening` wears the microphone capture chip's tone, for a control
   *  that is on because it is hearing the owner; `neutral` is the surface fill a hover also uses. */
  activeTone?: 'neutral' | 'listening'
  /** The button opens a disclosure (a popover, a panel): whether it is open, as `aria-expanded`.
   *  Omit it for a button that opens nothing. */
  expanded?: boolean
  filled?: boolean
  size?: number
  /** Glyph size within the hit area (default 20). Dense toolbars/inline chrome
   *  use smaller glyphs (12–16) in a compact hit area — the prop lets those
   *  sites adopt the primitive instead of hand-rolling a <button>. */
  iconSize?: number
  className?: string
  // Dim + block the button (no hover, not-allowed cursor) when its action is
  // currently unavailable — so a gated icon button reads as inert instead of a
  // silent dead-click. onClick is suppressed regardless of what's passed.
  disabled?: boolean
  // WHY it is unavailable, when `disabled` is true. This primitive already keeps its tab
  // stop (it maps `disabled` to `aria-disabled`, never the native attribute), so a keyboard
  // user CAN land on it — and until now heard only the label. An icon-only button has no
  // visible text to carry the reason either, so without this a gated one is doubly mute.
  //
  // Rides `title`, appended after an em dash — matching `Button.disabledReason`. `title` is
  // the accessible DESCRIPTION here (the name comes from `aria-label`), so the reason is
  // announced without polluting the name the action is findable by.
  //
  // Omit it when the gate is self-evident or transient (an in-flight save already reads as
  // busy); a compound gate should pass it only for the branch it actually describes.
  disabledReason?: string
  // The action is IN FLIGHT. Distinct from `disabled` on purpose — they are opposite claims:
  // `disabled` says "unavailable", `loading` says "working". Measured before this prop existed:
  // 16 async icon controls (10 of them the whole in-flight population of the two icon tiers)
  // passed `disabled={busy}` mid-flight, so they dimmed to 40% with `cursor: not-allowed` and
  // announced `aria-disabled` — a false state, and to a screen-reader user indistinguishable
  // from a gate they can never satisfy. `Button` already says this in prose and ships
  // the cross-fade; the two icon tiers never got it, and they are the ones that need it most
  // because they have no LABEL to swap — the glyph is the whole button.
  //
  // What it does: `aria-busy`, the glyph cross-fades under a centered spinner (Button's
  // treatment), the click is refused by the same `off = disabled || loading` guard, and the
  // hover halo stands down. It deliberately does NOT dim or set
  // `aria-disabled`: a busy button is not unavailable, and it will be live again shortly.
  loading?: boolean
  // When set, the icon cross-fades/scales in whenever iconKey changes (a shape
  // morph, e.g. send arrow → success check). Without it the icon swaps instantly.
  iconKey?: string
  // A one-shot success bloom: the button pops past its size and back when it
  // mounts in this state (e.g. the send→check confirmation), one `duration.long`
  // beat. Instant under reduced motion.
  bloom?: boolean
  /** `danger` = a destructive action: hover tints the glyph red, with no fill.
   *
   *  🔴 THE SIBLING HAD THIS AND THIS TIER DID NOT, and the split fell the wrong way round.
   *  `ui/SquareIconButton` has carried `tone?: 'neutral' | 'danger'` for a while, and 14 of its
   *  destructive call sites pass it — including three that only splice a row out of an UNSAVED draft
   *  array. This tier had no such prop at all, so **eight persisted destroys** wore the same neutral
   *  grey as a Copy button: Delete chat, Delete comment (×2 surfaces), Delete report, Delete template,
   *  Remove comment, and the two armed list deletes. The primitive WITH the danger affordance guarded
   *  the reversible edits; the primitive WITHOUT it guarded the irreversible ones.
   *
   *  🪤 KEEP IT FOR WHAT DESTROYS SOMETHING STORED. Two controls a verb sweep flags deliberately stay
   *  neutral: "Clear workspace" calls `setWorkspaceDir('')` and clears an INPUT FIELD, and "Remove …
   *  from chain" is a reversible settings edit. A red that also covers routine edits stops reading as
   *  a warning. The composer's remove-attachment controls ARE tinted — not by that rule, but because
   *  the shipped design already tinted them by hand and it is not this prop's place to overturn that.
   *
   *  🪤 THE CLASS IS NOT COPIED FROM THE SIBLING — only the RULE is. `SquareIconButton`'s danger branch
   *  is `text-on-surface-low hover:text-danger`, but this tier's resting ink is `text-on-surface-var`.
   *  Pasting its class would silently re-ink every danger button at rest, which is a different change
   *  from adding a hover tint. Same rule ("hover tints the glyph, no fill"), this tier's own token.
   *
   *  Ignored while `filled` or `active`: those already claim the button's colour, and a selected
   *  destructive button is not a pattern this app has — the same carve-out the sibling states. */
  tone?: 'neutral' | 'danger'
}) {
  const reduce = useReducedMotion()
  // One guard for both inert reasons, exactly as `Button` spells it (`off = !!disabled || loading`).
  // Without it, `loading` would trade a false "unavailable" for a double-fire.
  const off = !!disabled || loading
  // Soft hover halo — non-filled + live buttons at bold intensity only (filled
  // buttons carry their own emphasis; refined mode stays flat).
  const showHalo = !off && !filled && !reduce && exprHeavy(0.5)
  const tipText = tip && (disabled && disabledReason ? `${tip} ${disabledReason}.` : tip)
  const listening = !!active && activeTone === 'listening' && !disabled && !filled
  const render = (trigger?: TooltipTriggerProps) => (
    <motion.button
      type="button"
      {...trigger}
      // What the phone-width target rows find and measure (`anIconButtonIsATargetOnAPhone.spec.ts`).
      data-icon-button=""
      data-size={size}
      aria-label={label}
      aria-disabled={disabled || undefined}
      // Same contract as `HeaderControl` below/above: `active` drove a tint only. The composer's optimize
      // and mic buttons are its two `active` callers, and "recording" vs "not recording" is exactly the
      // state a screen-reader user cannot infer from a tint. `undefined` unless a caller opts in.
      aria-pressed={active}
      aria-expanded={expanded}
      // "Working", not "unavailable" — the state `disabled` was standing in for at every async
      // site. It is the ONLY signal a screen-reader user gets here: the glyph swap is decorative
      // (`aria-hidden`) and the name never changes, by design, so the action stays findable.
      aria-busy={loading || undefined}
      // With a tip, the tooltip is the description and the native title would say it twice.
      title={tipText ? undefined : disabled && disabledReason ? `${title ?? label} — ${disabledReason}` : (title ?? label)}
      onClick={off ? undefined : onClick}
      // A tween, not `physics.playful`: the pulse is three keyframes, and motion animates only two
      // on a spring, so on the spring it threw and never played. The beat is the keyframes' own
      // overshoot; reduced motion lands it at once.
      animate={bloom ? { scale: [1, 1.18, 1] } : undefined}
      transition={bloom ? (reduce ? instant : { duration: duration.long, ease: 'easeOut' }) : undefined}
      className={cx(
        // `shrink-0`: the size below is set via inline `width`/`height`, and an inline width is NOT a
        // floor for a flex child. Measured at 390px on the settings sub-routes, where this button sits in
        // a breadcrumb row, `size={36}` rendered **20x36** — under the 24px SC 2.5.8 minimum, with the
        // next target 4px away so the undersized-target spacing exception does not apply either. Same
        // shape as the `Segmented` tab fix: a declared size means nothing until something says it cannot
        // be taken away. Census at 390px across 12 surfaces: 2 squeezed sites, both this control.
        //
        // 🔑 BELOW THE LARGE BREAKPOINT THE BOX IS A 44 px TARGET (`TOUCH_TARGET`), the kit's own size
        // above it. The inline `width`/`height` below stay the declared box, and `min-h-11 min-w-11`
        // outgrow them under 1024 px, so a finger gets 44 x 44 while the FACE (below: the fill, the
        // hover, the pressed state, the halo) is still drawn at the declared size inside it, as
        // `Toggle` and a message's actions do. The review measured 22 of these at 24-26 px on a phone.
        'group/ib relative inline-flex shrink-0 items-center justify-center rounded-pill transition-colors duration-(--duration-short)',
        TOUCH_TARGET,
        disabled
          ? 'text-on-surface-var opacity-40 cursor-not-allowed'
          : filled
            // The ring is the ink, not coral: the global ring is the fill's own colour. Button's
            // solid tiers carry the rule's reasons; rail: `design/solidButtonFocusRing.test.ts`.
            ? 'text-on-primary focus-visible:outline-on-surface'
            : active
              // Listening wears its own tone, set below, instead of the fill a hover also uses.
              ? (listening ? '' : 'text-on-surface')
              : tone === 'danger'
                // This tier's own resting ink, with the sibling's danger RULE — see the prop's note.
                ? 'text-on-surface-var hover:text-danger active:text-danger'
                : 'text-on-surface-var hover:text-on-surface active:text-on-surface',
        // In flight keeps its full ink and its colour — only the cursor changes, because "wait"
        // is the honest thing to say. Dimming here is what made a working button read as dead.
        loading && !disabled && 'cursor-progress',
        className,
      )}
      style={{
        width: size,
        height: size,
        ...(listening ? { color: `var(${LISTENING_TONE})` } : {}),
      }}
    >
      {/* The face: the declared size, wherever the box is larger. It carries the fill, the hover, the
          pressed state and the listening tone, so a 44 px box draws the button it always drew. */}
      <span data-icon-face className={cx(
        'relative inline-flex items-center justify-center rounded-pill transition-colors duration-(--duration-short)',
        !disabled && (filled
          ? 'bg-primary group-hover/ib:bg-primary-emphasis group-active/ib:bg-primary-emphasis'
          : active
            ? (listening ? 'group-hover/ib:brightness-110' : 'bg-surface-high')
            : tone === 'danger' ? '' : 'group-hover/ib:bg-surface-high group-active/ib:bg-surface-high'),
      )} style={{
        width: size,
        height: size,
        ...(listening ? { background: `color-mix(in srgb, var(${LISTENING_TONE}) 16%, transparent)` } : {}),
      }}>
      {/* Hover halo — soft radial that fades in on hover (bold intensity only). */}
      {showHalo && (
        <span
          aria-hidden
          className="pointer-events-none absolute inset-0 rounded-pill opacity-0 transition-opacity duration-(--duration-short) group-hover/ib:opacity-100"
          style={{ background: 'radial-gradient(circle at center, color-mix(in srgb, var(--color-primary) 16%, transparent), transparent 70%)' }}
        />
      )}
      {/* Glyph — cross-fades out under the spinner while loading, `Button`'s treatment carried
          across. On a labelled button the label is what fades; here the glyph IS the content, so
          the swap has to happen to the icon itself. The wrapper is always mounted (never keyed on
          `loading`), so the two directions cross-fade instead of remounting. */}
      <motion.span
        className="relative inline-flex"
        animate={{ opacity: loading ? 0 : 1, scale: loading ? 0.6 : 1 }}
        transition={spring.effects}
      >
        {iconKey ? (
          <AnimatePresence mode="wait" initial={false}>
            <motion.span
              key={iconKey}
              initial={{ scale: 0.4, opacity: 0, rotate: -30 }}
              animate={{ scale: 1, opacity: 1, rotate: 0 }}
              exit={{ scale: 0.4, opacity: 0, rotate: 30 }}
              transition={physics.snappy}
              className="inline-flex"
            >
              <Icon size={iconSize} strokeWidth={2} absoluteStrokeWidth />
            </motion.span>
          </AnimatePresence>
        ) : (
          <Icon size={iconSize} strokeWidth={2} absoluteStrokeWidth />
        )}
      </motion.span>
      <AnimatePresence>
        {loading && (
          <motion.span
            aria-hidden
            className="absolute inset-0 grid place-items-center"
            initial={{ opacity: 0, scale: 0.6 }}
            animate={{ opacity: 1, scale: 1, transition: physics.snappy }}
            exit={{ opacity: 0, scale: 0.6, transition: spring.effects }}
          >
            <Loader2 size={iconSize} className="animate-spin" />
          </motion.span>
        )}
      </AnimatePresence>
      </span>
    </motion.button>
  )
  return tipText ? <Tooltip text={tipText}>{(trigger) => render(trigger)}</Tooltip> : render()
}
