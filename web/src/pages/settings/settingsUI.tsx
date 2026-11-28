import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { AnimatePresence, motion } from 'framer-motion'
import { AlertTriangle, Plus, X } from 'lucide-react'
import type { LucideIcon } from 'lucide-react'
import { Button } from '../../ui/Button'
import { SquareIconButton } from '../../ui/SquareIconButton'
import { physics } from '../../design/motion'
import { fvs } from '../../design/fontWeight'
import { Toggle, TOUCH_TARGET } from '../../ui/Toggle'
import { toolbarKeys, useToolbarStop } from '../../lib/toolbarKeys'
import { confirm } from '../../ui/dialog'
import { Surface } from '../../ui/Surface'
import { FieldHintProvider, FieldLabelProvider, NumberField, Select, TextInput, useSyncedDraft } from '../../ui/forms'
import { headingDepth, useHeadingTag, useInSection } from '../../ui/headingDepth'

/** Shared settings-subpage primitives for consistent layout across panels. */

/** The container-surface slab that a run of `Row`/`Field`/`ToggleRow`/`NumberRow` sits on — one
 *  tonal step, one radius, one padding, for the whole `Section > RowGroup > Row` hierarchy.
 *
 *  Measured before this: `rounded-lg bg-surface-container px-4 py-1` appeared **43 times verbatim**
 *  — 42 across `pages/settings/**` and a 43rd mirroring it in `ui/ListScaffold.tsx`'s `FormSkeleton`
 *  — as a bare `<div>` with no other class at any of the 42 settings sites. Four more sites were the
 *  same shape (a group whose only child is a self-padding row) at a different vertical padding:
 *  `GuardrailsPanel:70` (`py-3`, wrapping one `Field`), `AgentDefaultsPanel:165` (`py-2`),
 *  `PacksPanel:262` and `:394` (`py-3`). `GuardrailsPanel` carried both spellings **26 lines apart**
 *  in one file, which is the tightest available proof this was drift rather than intent.
 *
 *  🪤 WHY THE PADDING MOVES TO TOKENS. `px-4 py-1` are Tailwind's own defaults, so they are FROZEN
 *  against the user's density and space-scale sliders (`web/DESIGN.md` §6). Measured on
 *  `#/settings/agent`: those groups stayed 16px/4px at comfortable AND dense AND cli AND at
 *  `--space-scale: 1.4`, while the token-spelled sibling in the same subtree moved 24 → 19.2 →
 *  16.32 → 33.6px. `--spacing-l` is `16px * --space-scale` and `--spacing-xs` is `4px * --space-scale`,
 *  so `px-l py-xs` is byte-for-byte the same 16px/4px at default and starts tracking the sliders
 *  everywhere else. 43 of the 47 adopted sites are therefore ZERO-pixel changes; the four near-misses
 *  converge onto the 42-site majority.
 *
 *  NO `pad` / `className` / `tone` PROP, deliberately. All 42 exact sites pass only children, and the
 *  ~38 remaining `py-3` groups in this tree are a genuinely different shape — free-form content
 *  (a paragraph, a `Loading…` line, a flex cluster) where nothing inside pads itself, so 12px is
 *  doing real work there. A variant with no adopter would be speculative API. */
export function RowGroup({ children }: { children: ReactNode }) {
  return <Surface tone="container" radius="lg" className="px-l py-xs">{children}</Surface>
}

/** How deep a panel sits: 0 on a page of its own, 1 as one section of a page that holds several
 *  (#5897). A folded page draws the section's heading itself (an `h2`, the section's name), so the
 *  panel's own headings each move one level down (`useHeadingTag`) and its title gives way to that
 *  one. The depth lives in `ui/headingDepth` because the shared empty and failure states read it too. */
export const SectionDepthProvider = headingDepth.Provider
export { useHeadingTag }

/** A settings sub-route's page title, and therefore the TOP-LEVEL heading of that page — an `h1`.
 *  Measured before this: every `#/settings/*` route had **ZERO** `h1`s and its outline began at `h2`
 *  with nothing above it, while `#/settings` itself (`h1: Settings`) and every other destination
 *  (`h1: Tasks`, …) had one. 30 call sites, one per panel.
 *
 *  No `level` prop: the only settings panel also mounted elsewhere is Inbox, and `#/inbox` renders its
 *  OWN copy (`pages/inbox/InboxSettingsPanel.tsx`), which does not use this component — so no caller
 *  needs a lower level, and a prop for a hypothetical one would be speculative.
 *
 *  As a section of a folded page (#5897) the title is the section heading the page already draws,
 *  so only the hint is left here: two headings saying one name would be one too many.
 *
 *  The tag changes; the size does not — `data-type="title-l"` drives that, so this is pixel-identical. */
export function PanelHeader({ title, hint }: { title: string; hint?: string }) {
  if (useInSection()) return hint ? <p data-type="body-s" className="mb-l text-on-surface-low">{hint}</p> : null
  return (
    <div className="mb-l">
      <h1 className="text-on-surface" data-type="title-l">{title}</h1>
      {hint && <p data-type="body-s" className="mt-1 text-on-surface-low">{hint}</p>}
    </div>
  )
}

export function Section({ title, hint, icon: Icon, iconTone = 'primary', right, children }: {
  /** ReactNode, not string: a count badge belongs INSIDE the heading, where it reads as part of the
   *  section's name rather than as a control parked at the far edge. `ui/PageTitle` already sanctions
   *  exactly that for the page h1 ("lets the title own trailing chrome"). A plain string is still a
   *  ReactNode, so every existing caller is untouched. */
  title?: ReactNode
  /** ReactNode, not string: `DiagnosticsPanel`'s "Live logs" hint carries a live connection dot and
   *  a count, which is why that panel hand-rolled its heading rather than adopt this. */
  hint?: ReactNode
  /** Leading glyph inside the heading — `DesignPanel`'s three control sections each have one. */
  icon?: LucideIcon
  /** Tone for that glyph. `primary` is right where the icon marks a live, primary thing (Design's
   *  three control sections). It is WRONG for a decorative category glyph: coral in this app means
   *  "active / primary", and `ProvidersPanel` has NINE entity glyphs down one page — rendering them
   *  coral would make the accent decorative, which the design system forbids. Default keeps every
   *  existing adopter byte-identical. */
  iconTone?: 'primary' | 'muted'
  /** Trailing slot on the title row (a mode switcher, a log toolbar). Keeps a bespoke header row
   *  from being the reason a panel opts out of the primitive. */
  right?: ReactNode
  children: ReactNode
}) {
  // `h2`, not `h3`: the panel title above is an `h1`, so a level-3 section would skip a level
  // (axe `heading-order`). Size is set by the class, not the tag — pixel-identical.
  //
  // 🪤 The three new slots must not disturb the 23 panels that already use this. Measured while
  // adding them: wrapping the header in a flex row unconditionally and moving the title→hint gap
  // from the h2's `mb-s` to the hint's `mt-0.5` moved `#/settings/chat` by 8% and
  // `#/settings/guardrails` by 13.5%. So the extra markup appears ONLY when its slot is used —
  // no `right`, no wrapper; no `icon`, no flex on the heading — and those two panels went back to
  // 0%. A primitive gaining an option must be inert for everyone who does not pass it.
  // One level deeper as a section of a folded page (#5897): `h3` under the page's section `h2`.
  const Heading = useHeadingTag(2)
  const heading = title && (
    <Heading data-type="title-m" className={`mb-s text-on-surface${Icon ? ' flex items-center gap-s' : ''}`} style={fvs(600)}>
      {Icon && <Icon size={16} className={`shrink-0 ${iconTone === 'muted' ? 'text-on-surface-low' : 'text-primary'}`} />}
      {title}
    </Heading>
  )
  // The hint stays raw (ratchet): it is a ReactNode slot, and DesignPanel passes a <strong>
  // that a role's inherited wght would flatten.
  const hintEl = hint && <p className="mb-m text-on-surface-low text-[0.8125rem]">{hint}</p>
  return (
    <section className="mb-2xl">
      {right ? (
        <div className="flex items-start justify-between gap-s">
          <div className="min-w-0">{heading}{hintEl}</div>
          <div className="shrink-0">{right}</div>
        </div>
      ) : (<>{heading}{hintEl}</>)}
      {children}
    </section>
  )
}

/** A labeled row — label/description on the left, control on the right.
 *
 *  🪤 THE CONTROL SHARES THE LABEL'S LINE, NOT THE LABEL+HINT BLOCK'S CENTRE. This was a two-column
 *  flex with `items-center`, which centres the control against the WHOLE left block — so the longer
 *  the hint, the further the control drifted from the thing it belongs to. Measured live on a
 *  `demo-home` gateway across all 34 `#/settings/*` routes, control centre-y minus label centre-y
 *  over the 103 rendered rows in 18 panels:
 *
 *    viewport      rows off by >1px    median      worst
 *    390x844       100 of 103          30.25px     225.25px  durability "Encrypt shards"
 *    834x1112      100 of 103          20.50px      79.00px  documents "Edit documents in place"
 *    1280x900      100 of 103          10.75px      40.00px  documents "Edit documents in place"
 *    1440x1000     100 of 103          10.75px      40.00px  documents "Edit documents in place"
 *
 *  93 of the 103 wrap their hint at 390px, so this was the normal case on a phone, not an edge one.
 *  It was also already shaping product copy: the Evaluations panel trimmed its own hint from 456 to
 *  148 characters to work around the drift rather than touch the primitive.
 *
 *  The fix is a 2x2 grid: label and control share ROW 1 and are both centred in it, and the hint
 *  takes row 2 of the label's column. The control is therefore centred on the LABEL — measured 0.00px
 *  on all 103 rows at all four viewports and all seven control kinds present (switch, button, `a`,
 *  `select`, number, text, and the four rows whose right side is plain text). That is `delta == 0` by
 *  construction at every control height, hint length, viewport and density, rather than "small enough
 *  at the widths we happened to check". `items-center` is safe on the container because row 2's track
 *  is exactly the hint's own height, so centring is a no-op there.
 *
 *  Plain `items-start` was the cheaper alternative and is not a fix: it leaves the control
 *  (controlHeight − lineHeight)/2 BELOW the label's line, which is 10.25px on the 40px controls
 *  measured here and grows with the control. Grid reaches zero for the same markup budget.
 *
 *  What moves: a row whose control is taller than its label+hint block grows by the difference,
 *  because the control no longer overlaps the hint's vertical band — 89 of 103 rows at 390px
 *  (+629.5px over the whole tree, worst single row +16.5px) and 94 of 103 at 1440px (worst +20.5px,
 *  the one 40px `Select`). One row SHRANK 51 → 48px: a hintless switch, where the removed line box
 *  was the only thing making the row taller than its control. Hint wrapping is untouched — the hint's
 *  line count is identical on every one of the 103 rows at every viewport, because `minmax(0,1fr)` on
 *  column 1 carries exactly the `min-w-0` the old left wrapper had. Nothing overflows or clips that
 *  did not already: the three clipping rows on `#/settings/agent` at 390px measure byte-identical
 *  before and after.
 *
 *  DOM order is unchanged — label, hint, control — because the control is placed explicitly at
 *  `col-start-2 row-start-1` instead of by auto-placement, which would have required moving the
 *  control ahead of the hint in the markup. Explicitly-placed items are positioned before
 *  auto-placed ones, so the hint lands on row 2 rather than colliding with the control.
 *
 *  NOT the same shape as the three settings record rows (`DevicesPanel`'s device list,
 *  `GuardrailsPanel`'s autonomy ladder and its `HealthRow`), which spell out this container's old
 *  class string but hold an icon plus two to four sublines rather than one label and one hint — so
 *  "centre the control on the label" is not a well-formed request there. Their right-hand alignment is
 *  a separate list-row question, and the three already disagree with each other (two `items-center`,
 *  one `items-start`). `rowAlignsControlToLabel.test.tsx` ratchets their count at three so a fourth
 *  cannot appear quietly.
 *
 *  `hint` is a ReactNode, as `Section`'s is: a hint that names a command shows it as `<code>`. A
 *  string sink printed markdown's backticks around it literally.
 *
 *  Below the settings page's phone breakpoint (`sm`, as `SettingsPage`'s header uses it) the row
 *  stacks: its label and hint full width on top, its control under them. Two columns at 390 left
 *  the label a few characters once a control took its own width, and pushed a wide control past
 *  the screen (`e2e/settingsRowsFitAPhone.spec.ts`). From `sm` up it is the two columns it was. */
export function Row({ label, hint, children }: { label: string; hint?: ReactNode; children: ReactNode }) {
  const hintId = useId()
  // 🪤 A `Row` deliberately does NOT publish a label id — its control names itself (104 hinted rows, and
  // the divided-row layout is a deliberate distinction, not drift). The hint is independent of
  // that: a control with its own `aria-label` still needs the sentence beside it to be its description,
  // so this provides the hint id without claiming to name anything.
  return (
    <FieldHintProvider value={hint ? hintId : undefined}>
      <div className="grid grid-cols-1 items-center gap-x-l border-b border-outline-variant/30 py-3 last:border-0 sm:grid-cols-[minmax(0,1fr)_auto]">
        <div data-type="body-s" className="text-on-surface">{label}</div>
        {hint && <div id={hintId} data-type="body-s" className="mt-0.5 text-on-surface-low">{hint}</div>}
        {/* `flex items-center`, not a plain block: a block slot builds a LINE BOX around an
            inline-level control, so the control sits on the text baseline with the strut's
            descender space below it and ends up low of centre even inside a correctly centred
            grid track. A flex slot has no inline formatting context, so its height IS the
            control's height and the grid centres the real thing. */}
        <div className="mt-s flex items-center sm:col-start-2 sm:row-start-1 sm:mt-0">{children}</div>
      </div>
    </FieldHintProvider>
  )
}

/** Stacked variant for controls that need full width under their label.
 *
 *  Publishes its label id through `FieldLabelProvider` exactly as `ui/forms`' `Field` does. That is
 *  not decoration: a form-family control (`TextInput`/`TextArea`/`Select`) gets its accessible name by
 *  claiming the surrounding Field's label via `aria-labelledby`, and with no provider it claims
 *  nothing. Measured before this change — six inputs on `#/settings/account`, including "New password"
 *  and "Confirm password", had NO accessible name, because this Field owned the visible label and
 *  published nothing.
 *
 *  This is the same defect the ToolsPage local `Field` had, in a second place: the label is on screen,
 *  so it looks correct, and only assistive tech sees the gap. Publishing here fixes every consumer of
 *  this Field at once rather than asking each call site to remember an `ariaLabel`. `hint` is a
 *  ReactNode for the reason `Row`'s is. */
export function Field({ label, hint, children }: { label: string; hint?: ReactNode; children: ReactNode }) {
  const labelId = useId()
  const hintId = useId()
  // This row already publishes its LABEL through the shared provider, which is what gives its control
  // an accessible name. The hint rides the same mechanism: measured on `#/settings/account`, all six
  // inputs were named and NONE was described, so sentences like "At least 12 characters" and "Leave it
  // empty to keep records unattributed" existed only for sighted users.
  return (
    <FieldLabelProvider value={labelId}>
      <FieldHintProvider value={hint ? hintId : undefined}>
        <div className="border-b border-outline-variant/30 py-3 last:border-0">
          <div id={labelId} data-type="body-s" className="text-on-surface">{label}</div>
          {hint && <div id={hintId} data-type="body-s" className="mt-0.5 mb-2 text-on-surface-low">{hint}</div>}
          <div className="mt-2">{children}</div>
        </div>
      </FieldHintProvider>
    </FieldLabelProvider>
  )
}

// Toggle now lives in ui/ as the canonical app-wide switch; re-export so existing
// `import { Toggle } from '../settingsUI'` call sites keep working (no dual impl).
export { Toggle } from '../../ui/Toggle'

/** 🔴 `ariaLabel` is REQUIRED, and it is the dimension this group sets ("Scan mode", "Widget
 *  density") — not a value. Measured on the live DOM across four settings routes before it existed:
 *  **34 groups, 126 options, 0 with the dimension in any name and 0 with a pressed state.** The
 *  notification matrix alone renders 26 identical `[Never | Badge | Notify | Digest]` groups, so a
 *  screen-reader user heard 26 indistinguishable sets of four bare buttons with no way to tell which
 *  rule they belonged to or which mode was live (WCAG 4.1.2, level A).
 *
 *  This is the form `SegToggle`, `TokenControls` and `HeaderModePill` already ship —
 *  `<dimension>: <value>` plus `aria-pressed` — and it is required for the same reason SegToggle's is:
 *  typecheck stops an unnamed new call site before a rail has to. The VISIBLE label is untouched.
 *
 *  The group is ONE Tab stop, a `role="toolbar"` named by `ariaLabel` (`lib/toolbarKeys`): Tab lands
 *  on the pressed option, Left/Right and Home/End move between the options without changing the
 *  value, and Enter or Space presses the focused one.
 *
 *  Below `sm` the options wrap onto more lines when the row is too narrow for them, with the gap
 *  they have, and the track's corners are `rounded-lg`, which draws a one-line track as the pill it
 *  is from `sm` up and keeps a wrapped one from rounding into a capsule. */
export function SegPills<T extends string>({ value, onChange, options, ariaLabel, touchTarget = false }: {
  /** `disabled` keeps an option shown (a stored value that is no longer offered) without letting it
   *  be picked; `title` says why. */
  value: T; onChange: (v: T) => void; options: { key: T; label: string; disabled?: boolean; title?: string }[]; ariaLabel: string
  /** Each option a 44 px hit box at the compact widths (`TOUCH_TARGET`, 320 to 768 px), the pill's
   *  own 28 px above them. Set on a group that has no baselined allowance under 44 px (#3905); the
   *  groups the UI quality matrix already holds under it keep their pills until every one moves at
   *  once, as `Toggle`'s switches do. */
  touchTarget?: boolean
}) {
  // One Tab stop for the group (`lib/toolbarKeys`): the arrows move between the options.
  const { tabIndexFor, onFocusOf } = useToolbarStop(options.map((o) => o.key), value, (k) => !!options.find((o) => o.key === k)?.disabled)
  return (
    <div role="toolbar" aria-label={ariaLabel} onKeyDown={toolbarKeys}
      className="inline-flex flex-wrap rounded-lg bg-surface-container p-0.5 sm:flex-nowrap sm:rounded-pill">
      {options.map((o) => {
        const on = o.key === value
        return (
          <button key={o.key} type="button" onClick={() => onChange(o.key)} disabled={o.disabled} title={o.title}
            aria-label={`${ariaLabel}: ${o.label}`} aria-pressed={on} tabIndex={tabIndexFor(o.key)} onFocus={onFocusOf(o.key)}
            data-type="body-s" className={`relative rounded-pill px-3 h-7 transition-colors disabled:cursor-not-allowed${touchTarget ? ` ${TOUCH_TARGET}` : ''}`}
            style={{ color: on ? 'var(--color-on-surface)' : 'var(--color-on-surface-low)' }}>
            {/* The active option's fill. It moves to the new option at once: an option change is
                a high-frequency action, and a pill sliding over says nothing the fill does not. */}
            {on && <span className="absolute inset-0 rounded-pill" style={{ background: 'var(--color-surface-highest)' }} />}
            <span className="relative">{o.label}</span>
          </button>
        )
      })}
    </div>
  )
}

/** The shared "your change was saved" confirmation for a settings control.
 *
 *  It is the ONLY confirmation these controls give: a config PATCH has no other success surface, so
 *  a user who cannot see this span has no way to know the setting persisted (WCAG 4.1.3 Status
 *  Messages). The visual "Saved ✓" springs in — a small earned confirmation rather than a flat fade
 *  — and a polite live region carries the same fact to assistive tech.
 *
 *  Two details that are load-bearing, not stylistic:
 *
 *  · The region is ALWAYS MOUNTED and empty at rest. A live region created at the same moment its
 *    content appears is not reliably observed — the same reasoning `ResultAnnouncement` records, and
 *    the reason this is not simply an `aria-live` attribute on the animated span below (which
 *    `AnimatePresence` mounts and unmounts).
 *  · The visual span is `aria-hidden`. The live region already carries the message, so leaving it in
 *    the accessibility tree would announce the confirmation twice and read the "✓" as "check mark".
 *
 *  This is deliberately NOT `ResultAnnouncement`: that component is list-specific
 *  (`count`/`noun`/`active`) and renders "N tasks" / "No matching tasks". Its doc's warning is
 *  against a second copy of the LIST-RESULT region on a page, which is why `AudioRecorder` and
 *  `Onboarding` also carry their own regions for their own messages.
 */
export function SavedToast({ show }: { show: boolean }) {
  return (
    <>
      <span role="status" aria-live="polite" className="sr-only">{show ? 'Saved' : ''}</span>
      <AnimatePresence>
        {show && (
          <motion.span aria-hidden="true" initial={{ opacity: 0, scale: 0.8, y: 2 }} animate={{ opacity: 1, scale: 1, y: 0 }} exit={{ opacity: 0, scale: 0.8 }}
            transition={physics.playful} data-type="caption" style={{ color: 'var(--color-success)' }}>Saved ✓</motion.span>
        )}
      </AnimatePresence>
    </>
  )
}

/** A row's "Saved" confirmation: `saved` reads true for 1.5 s after `flash()`. The timer is
 *  cleared when the row unmounts, so a row that goes away mid-confirmation never sets state
 *  afterwards (in a test, after the page and its `window` are already gone). Chat preferences'
 *  sections confirm a pick with it too. */
export function useSavedFlash(): [boolean, () => void] {
  const [saved, setSaved] = useState(false)
  const timer = useRef<number | undefined>(undefined)
  useEffect(() => () => window.clearTimeout(timer.current), [])
  const flash = () => {
    setSaved(true)
    window.clearTimeout(timer.current)
    timer.current = window.setTimeout(() => setSaved(false), 1500)
  }
  return [saved, flash]
}

/** A labelled config switch that patches one key and flashes its own "Saved ✓".
 *
 *  Five panels had declared this privately — Sources, Legibility, Ambient, Packs and
 *  AgentDefaults — and four of the five were BYTE-IDENTICAL across all 12 lines, down to the
 *  1500ms flash timeout. Their `cfg` prop wore five different names (`SourcesCfg`, `LegibilityCfg`,
 *  `AmbientCfg`, `PacksCfg`, `AgentCfg`) that are each literally `Record<string, unknown>`, so even
 *  the apparent type variation was five aliases for one type.
 *
 *  The fifth (AgentDefaults) adds `danger`: a warning glyph shown only while the switch is ON, for
 *  a setting that loosens a safety default. That is a real distinction, so it lives here as an
 *  opt-in prop rather than being flattened away — every other panel simply omits it.
 *
 *  Owning the flash state here is the point: five copies of "toggle, patch, flash for 1500ms" is
 *  five places for that timing to drift, on rows that sit in the same settings tree and are read
 *  as one family. */
export function ToggleRow({ label, hint, cfg, field, patch, danger, confirmOn }: {
  label: string
  hint?: string
  cfg: Record<string, unknown>
  field: string
  /** `(key, value, onSaved, label)` — the panel's own config PATCH. Typed at its widest shape so a
   *  panel whose callback declares `v: boolean` or a required `cb` still satisfies it.
   *
   *  🪤 THE LABEL IS THE FOURTH ARGUMENT BECAUSE THE FAILURE TOAST NEEDS IT. This row holds both the
   *  control's visible name and its config key, and used to hand the patch only the key — so a
   *  rejected save said "Couldn't save soft_stop_budget_secs" about a control the UI calls "Subagent
   *  timeout". The user has never seen that string anywhere on screen. Optional, so a panel that has
   *  not adopted it still type-checks and still shows the key.
   *
   *  The FIFTH argument is `true` exactly when this row's `confirmOn` dialog was just accepted: the
   *  panel forwards it to `api.patchConfig(…, confirmed)` so the gateway, which asks its own consent
   *  for a loosening write, does not ask the owner a second time. */
  patch: (k: string, v: never, cb: () => void, label?: string, confirmed?: boolean) => void
  /** Show a warning glyph while ON — for a switch that relaxes a safety default. */
  danger?: boolean
  /** Confirm before turning this switch ON — for the one direction that relaxes a security/safety
   *  default (issue #753). Opt-in per row, not a `ToggleRow`-wide default: most switches in this
   *  family are harmless, and a dialog on every one would be friction with no security value.
   *  Cancel leaves the switch untouched and writes nothing; turning it back OFF never prompts. */
  confirmOn?: { title: string; body: React.ReactNode; confirmLabel?: string }
}) {
  const [saved, flash] = useSavedFlash()
  const on = Boolean(cfg[field])
  const onChange = async (next: boolean) => {
    const asks = next && confirmOn !== undefined
    if (asks && !(await confirm({
      title: confirmOn.title, body: confirmOn.body, confirmLabel: confirmOn.confirmLabel ?? 'Turn on', danger: true,
    }))) return
    if (asks) patch(field, next as never, flash, label, true)
    else patch(field, next as never, flash, label)
  }
  return (
    <Row label={label} hint={hint}>
      <div className="flex items-center gap-2">
        <SavedToast show={saved} />
        {/* 🔴 THE ONLY THING SAYING "THIS SWITCH IS RELAXING A SAFETY DEFAULT", and it said it in a
            14px glyph with no name. The `Toggle` beside it announces the row's label ("YOLO mode",
            "Propose fix branches") and its on/off state — but not that being on is a relaxation, which
            is the whole reason the glyph exists. Both shipped consumers are consequential: YOLO mode
            *"skips every tool-approval confirmation"*, and fix-branches opens branches on a failure.

            `role="img"` + `aria-label` is the settled form for a glyph whose label is its only text
            (`design/ariaProhibitedAttr.test.ts` declares it; six sites already do it — see
            `tools/approvalShieldNamed.test.ts`). No `title`: lucide's `LucideProps` rejects it (TS2322),
            which is why none of those six carries one.

            The wording is this prop's OWN doc sentence, so the label and the contract cannot drift. */}
        {danger && on && <AlertTriangle size={14} className="text-warn" role="img" aria-label="Relaxes a safety default" />}
        <Toggle on={on} onChange={onChange} label={label} />
      </div>
    </Row>
  )
}

/** A labelled numeric config field that patches one key and flashes its own "Saved ✓" — the
 *  `ToggleRow` sibling for a clamped number.
 *
 *  Sources and Ambient had declared this privately, BYTE-IDENTICAL, each alongside its own copy of
 *  the same `num()` coercion helper. Both are folded in here.
 *
 *  SCOPE — this is the `cfg`/`field`/`patch` contract only, NOT every `NumberRow` in settings.
 *  Three other panels declare a `NumberRow` on a genuinely different contract: Guardrails,
 *  Durability and Chat take `{value, onCommit}` and are TOLD what to save, with the flash state
 *  owned by the panel (and Guardrails' `onSave` returns a Promise it flashes off). Those are told
 *  a value; this one patches by key. Picking a winner between the two shapes is a judgement about
 *  which contract the settings panels should standardise on, so it stays an open question rather
 *  than something a dedup decides quietly. AgentDefaults' `NumberRow` is cfg-driven too but adds
 *  `suffix` + optional min/max/step and uses `Row` rather than `Field`; it is left alone here for
 *  the same reason — its shape is a superset, and folding it in would mean changing its layout. */
export function NumberRow({ label, hint, cfg, field, min, max, step = 1, patch }: {
  label: string
  hint?: string
  cfg: Record<string, unknown>
  field: string
  min: number
  max: number
  /** Stepper increment. Defaults to 1, so every existing adopter is byte-identical — this exists
   *  because a FRACTIONAL field cannot use this row otherwise. `evals.judge_agreement_floor` is a
   *  rate in 0…1 whose default is 0.6: at step 1 the only reachable values are 0 and 1, so the
   *  control could not express the value it was displaying. That is the same class of defect as a
   *  min/max that disagrees with the backend allowlist — an offer the save path refuses.
   *
   *  Deliberately NOT the `suffix` prop `AgentDefaultsPanel`'s private NumberRow also carries: that
   *  one uses `Row` rather than `Field`, so folding it in here would change this row's layout for
   *  its two existing adopters. The step is layout-neutral; the suffix is not. */
  step?: number
  /** `(key, value, onSaved, label)` — the panel's own config PATCH, typed at its widest shape. The
   *  label travels so a rejected save can name the control rather than its config key; see
   *  `ToggleRow` for the measurement. A panel that paints only what is stored (it rolls nothing
   *  back) returns the save's outcome, and the field shows the stored number again when it is
   *  `false` (`NumberField`): a declined consent must not leave the unsaved number in the box. */
  patch: (k: string, v: never, cb: () => void, label?: string) => unknown
}) {
  const [saved, flash] = useSavedFlash()
  // A key the backend has not written yet reads as NaN through Number(); fall back to `min` so the
  // stepper starts at a legal value instead of showing NaN.
  const raw = Number(cfg[field])
  const value = Number.isFinite(raw) ? raw : min
  return (
    <Field label={label} hint={hint}>
      <div className="flex items-center gap-2">
        <NumberField value={value} min={min} max={max} step={step} onChange={(n) => patch(field, n as never, flash, label)} ariaLabel={label} />
        <SavedToast show={saved} />
      </div>
    </Field>
  )
}

/** A labelled config ENUM rendered as a pill group — the `ToggleRow`/`NumberRow` sibling for
 *  `_EDITABLE_CONFIG`'s `{type: 'enum'}` with a SMALL closed vocabulary (2-4 values).
 *
 *  Why a second enum row exists beside `SelectRow`: the house rule the rest of this tree already
 *  follows is "3 options → a Segmented, 5 options (>4) → a Select" (`RoutingPanel`'s two selectors
 *  state it verbatim, and `GuardrailsPanel`'s three-value `scan_mode` is a `SegPills`). Collapsing
 *  both into one component would mean picking one shape for both sizes, which is the drift this
 *  family exists to prevent.
 *
 *  `AgentDefaultsPanel`'s private `EnumRow` is this component under another name, plus a legacy
 *  passthrough that shows an unrecognised stored value as its own option. It is left private for the
 *  reason `NumberRow` records: its fallback is `options[0].key` rather than a declared default, so
 *  folding it in would silently change which value two shipped controls display when the key is
 *  absent. Converging the two is a separate, testable change.
 *
 *  `fallback` is REQUIRED, not defaulted: a config key the backend has not written yet reads as
 *  `undefined`, and `SegPills` with no matching option renders every pill unpressed — a group that
 *  shows no current value while the backend has a real default. The caller knows the dataclass
 *  default; this row cannot. */
export function SegRow<T extends string>({ label, hint, cfg, field, options, fallback, patch, touchTarget }: {
  label: string
  hint?: string
  cfg: Record<string, unknown>
  field: string
  options: { key: T; label: string }[]
  /** The dataclass default, shown when the key is absent from the read. */
  fallback: T
  /** `(key, value, onSaved, label)` — the panel's own config PATCH, typed at its widest shape. */
  patch: (k: string, v: never, cb: () => void, label?: string) => void
  /** Its pills a 44 px hit box at the compact widths (`SegPills`' `touchTarget`). */
  touchTarget?: boolean
}) {
  const [saved, flash] = useSavedFlash()
  const raw = cfg[field]
  const value = options.some((o) => o.key === raw) ? (raw as T) : fallback
  return (
    <Row label={label} hint={hint}>
      <div className="flex items-center gap-2">
        <SavedToast show={saved} />
        {/* 🪤 NO EXPLICIT TYPE ARGUMENT (`<SegPills<T> …>`), even though it type-checks: the
            `exclusiveChoiceNamed` rail slices a tag's props at the first `>` outside braces, and
            `<T>` IS such a `>`, so the sliced props read as empty and the call site scores as
            unnamed. `T` infers from `options` anyway. Same class as the depth-tracking undercount
            `fieldHintCounts` documents — a JSX shape a scanner cannot see. */}
        <SegPills ariaLabel={label} value={value} options={options} touchTarget={touchTarget}
          onChange={(v) => patch(field, v as never, flash, label)} />
      </div>
    </Row>
  )
}

/** A labelled config ENUM rendered as a dropdown — the `SegRow` sibling for a vocabulary too long
 *  for pills (5+ values, e.g. the six model use cases a workflow tier or a loop judge can ride).
 *
 *  The `Select` claims this row's published label through `FieldLabelCtx`, so it needs no
 *  `ariaLabel` — the same mechanism `MemoryPanel`'s vault-mode select relies on. `fallback` is
 *  required for the reason `SegRow`'s is: an unwritten key must still show the real default. */
export function SelectRow<T extends string>({ label, hint, cfg, field, options, fallback, patch }: {
  label: string
  hint?: string
  cfg: Record<string, unknown>
  field: string
  options: { value: T; label: string }[]
  /** The dataclass default, shown when the key is absent from the read. */
  fallback: T
  /** `(key, value, onSaved, label)` — the panel's own config PATCH, typed at its widest shape. */
  patch: (k: string, v: never, cb: () => void, label?: string) => void
}) {
  const [saved, flash] = useSavedFlash()
  const raw = cfg[field]
  const value = options.some((o) => o.value === raw) ? (raw as T) : fallback
  return (
    <Field label={label} hint={hint}>
      <div className="flex items-center gap-2">
        <Select value={value} options={options} onChange={(v) => patch(field, v as never, flash, label)} />
        <SavedToast show={saved} />
      </div>
    </Field>
  )
}

/** A labelled free-text config field — the `ToggleRow`/`NumberRow` sibling for `_EDITABLE_CONFIG`'s
 *  `{type: 'str'}`.
 *
 *  🪤 IT COMMITS ON ENTER OR ON AN EXPLICIT SAVE, NEVER PER KEYSTROKE, and that is the whole reason
 *  this is a component rather than a `TextInput` in a `Field`. `SourcesPanel`'s scratchpad path
 *  already records the measurement: a per-keystroke PATCH sends a request per letter AND lets the
 *  server normalise a half-typed value, so the field fights the user as they type. A partial
 *  `22:0` quiet window would be REJECTED by the allowlist mid-typing, which surfaces an error
 *  toast for a value the user had not finished entering. The Enter-plus-Save pair is the shape
 *  `SourcesPanel` and `CompanionPanel` already ship, borrowed rather than re-derived.
 *
 *  🪤 `surface="high"` IS NOT COSMETIC. `TextInput`'s at-rest chrome is its fill alone and its
 *  default fill is `container` — the exact tone `RowGroup` paints — so a default field inside a
 *  settings row group has no visible edge at all (measured at 1.00:1 in both themes on three
 *  panels; see `fieldOnContainerSurface.test.ts`). Baked in here so a call site cannot forget it.
 *
 *  SCOPE — this is the `cfg`/`field`/`patch` contract on a `Field`, NOT every text row in settings.
 *  `AgentDefaultsPanel` and `PacksPanel` each declare a private `TextRow`, and the same reasoning
 *  `NumberRow` records above applies unchanged: AgentDefaults' uses `Row` (inline, `size="sm"`,
 *  trimmed, a primary Save) rather than `Field`, so folding it in would change its layout, and
 *  picking a winner between the inline and stacked shapes is a judgement about which contract the
 *  settings panels should standardise on — not something a dedup decides quietly. Packs' is this
 *  shape with an always-enabled ghost Save; converging it is a one-line behaviour change to a panel
 *  this change does not otherwise touch. Both are left alone deliberately. */
export function TextRow({ label, hint, cfg, field, patch, placeholder, mono }: {
  label: string
  hint?: string
  cfg: Record<string, unknown>
  field: string
  /** `(key, value, onSaved, label)` — the panel's own config PATCH, typed at its widest shape. */
  patch: (k: string, v: never, cb: () => void, label?: string) => void
  placeholder?: string
  /** Monospace for a value with meaningful punctuation (a time window, a path). */
  mono?: boolean
}) {
  const [saved, flash] = useSavedFlash()
  const stored = typeof cfg[field] === 'string' ? (cfg[field] as string) : ''
  // A commit the server REFUSES must not leave the refused text in the box: the panel's `patch`
  // rolls `cfg` back, and the draft follows `stored` back with it. Keeping a refused value is
  // exactly what `settingsWriteReported` forbids, and it is the reason the draft follows `stored`
  // rather than only initialising from it — once it moves, never on mount (`useSyncedDraft`).
  const [draft, setDraft] = useSyncedDraft(stored)
  const dirty = draft !== stored
  const commit = () => { if (dirty) patch(field, draft as never, flash, label) }
  return (
    <Field label={label} hint={hint}>
      <div className="flex items-center gap-2">
        <TextInput value={draft} onChange={setDraft} surface="high" mono={mono} placeholder={placeholder}
          onKeyDown={(e) => { if (e.key === 'Enter') commit() }} />
        <Button variant="secondary" size="sm" onClick={commit} disabled={!dirty}
          disabledReason={dirty ? undefined : 'No changes to save'}>Save</Button>
        <SavedToast show={saved} />
      </div>
    </Field>
  )
}

/** A labelled list-of-strings config field — chips you can remove, one input that appends. The
 *  `ToggleRow`/`NumberRow` sibling for `_EDITABLE_CONFIG`'s `str_list` type.
 *
 *  Declared HERE rather than a second time in a second panel: `AgentDefaultsPanel` had the only
 *  copy, module-private, and `panelFieldNames.test.tsx` already anticipated "a second call site".
 *
 *  🔴 AN EDIT IS ONE NAME IN OR OUT, NEVER THE LIST. This used to commit the whole list, built from
 *  the panel's copy — so a second tab opened before a path was added here dropped that path the
 *  next time it touched any chip, with nothing on either screen to say so. `editList` receives the
 *  list as this field would leave it, and the panel sends only the difference
 *  (`api.saveListEdits`), which the gateway applies to what is stored at that moment.
 *
 *  `placeholder` is a prop because the add input is the only vendor-specific pixel: "Add path…"
 *  and "Add host…" are the same control over different nouns. The `aria-label` is NOT a prop —
 *  it derives from `label`, so a raw input inside a `Field` (which cannot claim the Field's
 *  published label; only the form-family components read `FieldLabelCtx`) still names itself
 *  correctly at every call site. */
export function StrListField({ label, hint, cfg, field, editList, placeholder = 'Add…' }: {
  label: string
  hint?: string
  cfg: Record<string, unknown>
  field: string
  /** `(key, next, onSaved, label)` — the panel's list writer: it sends the edits from the stored
   *  list to `next`, never `next` itself. */
  editList: (k: string, next: string[], cb: () => void, label?: string) => void
  placeholder?: string
}) {
  const [saved, flash] = useSavedFlash()
  const list = Array.isArray(cfg[field]) ? (cfg[field] as string[]) : []
  const [adding, setAdding] = useState('')
  const addId = `list-add-${useId()}`
  const commit = (next: string[]) => editList(field, next, flash, label)
  const add = () => { commit([...list, adding.trim()]); setAdding('') }
  return (
    <Field label={label} hint={hint}>
      <div className="flex flex-wrap items-center gap-1.5">
        {list.map((v) => (
          <span key={v} data-type="caption" className="inline-flex items-center gap-1 rounded-pill bg-surface-high px-2.5 py-1 text-on-surface font-mono">
            {v}
            <button type="button" onClick={() => commit(list.filter((x) => x !== v))} aria-label={`Remove ${v}`} className="text-on-surface-low hover:text-on-surface"><X size={12} /></button>
          </span>
        ))}
        {/* A RAW input inside this module's Field cannot claim the Field's published label — only the
            form-family components read FieldLabelCtx. So it names itself, from `label`, which keeps
            it correct across every call site. */}
        <input id={addId} autoComplete="off" value={adding} onChange={(e) => setAdding(e.target.value)} placeholder={placeholder}
          aria-label={`Add to ${label.toLowerCase()}`}
          onKeyDown={(e) => { if (e.key === 'Enter' && adding.trim()) add() }}
          data-type="caption" className="h-8 w-40 rounded-md bg-surface-high px-2 text-on-surface placeholder:text-on-surface-low outline-none focus:ring-2 focus:ring-inset focus:ring-primary" />
        {adding.trim() && (
          <SquareIconButton icon={Plus} iconSize={15} label={`Add ${label.toLowerCase()}`} onClick={add} />
        )}
        <SavedToast show={saved} />
      </div>
    </Field>
  )
}
