import { createContext, useContext, useEffect, useId, useLayoutEffect, useRef, useState, type Dispatch, type ReactNode, type SetStateAction } from 'react'
import { ChevronDown, X } from 'lucide-react'
import { cx } from './cx'
import { Eyebrow } from './Eyebrow'

// ── Shared form-field family ───────────────────────────────────────────────────
// The canonical form primitives, extracted from pages/tasks/formControls.tsx so
// they live under ui/ alongside the other primitives (Button, Modal, Segmented).
// This is the SAME shape the app already uses — a byte-identical relocation, not
// a redesign — now with a single home. The task-specific editors that were once
// co-located (DependencyEditor/ChecklistEditor/NotesEditor) stay in
// pages/tasks/formControls.tsx because they depend on task domain code (dag,
// taskMeta, TaskNote); a ui/ → pages/ dependency would be backwards.
//
// A Field publishes the id of its (visible, uppercase) label so the single
// control it wraps can point back to it with aria-labelledby — turning the
// sighted-only label into a real accessible name for screen readers, with zero
// call-site changes. Controls fall back to this when they have no id/name of
// their own. Only the FIRST control in a Field should claim it (multi-control
// Fields like Variables keep their own per-input aria-labels).
const FieldLabelCtx = createContext<string | undefined>(undefined)
export function useFieldLabelId() { return useContext(FieldLabelCtx) }

/** A local draft of a value its owner commits, re-seeded when that value MOVES — never on mount.
 *
 *  The draft starts AS the value, so the mount run of the usual `useEffect(() => setDraft(value),
 *  [value])` can only write the same thing back — except when an edit lands between the mount commit
 *  and that effect's flush, a window React's scheduler leaves open whenever a panel's load resolves
 *  outside `act`. Then it writes the STALE initial value over the edit, and a save that compares the
 *  draft with the value sees nothing to send. So the draft is re-seeded only once the value has
 *  really changed after mount (a save, a rollback, another tab's write), or — with *key* — once the
 *  thing being edited is a different one (another item, another agent), from the value it has then.
 *  Every "edit a copy of a stored value" control uses this rather than its own effect
 *  (`ui/draftResyncIsGated.test.tsx`). */
export function useSyncedDraft<T>(value: T, key: unknown = value): [T, Dispatch<SetStateAction<T>>] {
  const [draft, setDraft] = useState<T>(value)
  const seen = useRef<unknown>(key)
  useEffect(() => {
    if (Object.is(seen.current, key)) return
    seen.current = key
    setDraft(value)
    // Keyed on `key` alone: the value is read as it stands when the key moves, and a value that
    // moves under an unchanged key is the owner's to re-seed, not this hook's.
  }, [key])
  return [draft, setDraft]
}
/** Publish a label id to the controls inside, so a NON-`Field` wrapper can still give them an
 *  accessible name.
 *
 *  Only the reader (`useFieldLabelId`) was exported before, which made this contract one-directional:
 *  any other label+control wrapper — `settingsUI`'s settings-row `Field`, for one — silently produced
 *  unnamed controls, because a control claims its name via `aria-labelledby` and there was nothing to
 *  claim. Exporting the provider is what lets a second layout own the label without owning the a11y
 *  bug. */
export const FieldLabelProvider = FieldLabelCtx.Provider

/** And a Field publishes the id of its visible HINT, so the control can point at it with
 *  `aria-describedby`.
 *
 *  🔴 Measured on `#/settings/account`: all six inputs were correctly NAMED (the label contract above
 *  works) and not one had `aria-describedby` — so every hint was sighted-only. That includes a
 *  CONSTRAINT ("At least 12 characters") and a consequence ("Leave it empty to keep records
 *  unattributed"): a screen-reader user heard "Username, edit text" and none of the rule they were
 *  expected to follow. **397** hinted publishers render today — **344** DIRECT call sites (Field 175,
 *  settingsUI's Row 98, NumberRow 71) plus **53** that arrive through seven local wrappers which
 *  forward a hint into one of those three (ToggleRow 34, StrListField 5, SelectRow 4, TextRow 4,
 *  CheckList 3, SegRow 2, EnumRow 1). Recounted **2026-10-21** with the depth-tracking scan
 *  `fieldHintCounts.test.ts` runs; the 377/323 reading of 2026-09-29 (Field 163, Row 92, NumberRow 68)
 *  is stale — three weeks of feature work added 20 hinted publishers, one of them Settings › Chat's
 *  "Keep my question in view". The 357/305 reading of 2026-09-26 (Field 152, Row 87, NumberRow 66) is
 *  staler, three days of work before that having added 20 more, one of them the settings list
 *  editor's. The 336/284 reading of 2026-09-19 (Field 133, Row 84, NumberRow 67) is staler, and the
 *  289/253 (Field 132, Row 82, NumberRow 39) reading before it staler again — closing the nine config
 *  sections that were PATCH-editable with no Settings control (#752,
 *  #2801) added 46 hinted rows in one change and two new wrappers, `SegRow` and `SelectRow`, which is
 *  NumberRow's +28 by itself. The 271/236 and 196/99/69/28 readings before that are staler still, the
 *  last one's "69" being the number of hinted `Row` CALL SITES rather than of switches.
 *
 *  🪤 THESE NUMBERS ROT IN A DAY, so treat them as a dated observation, not a fact. The previous line
 *  here read 260/229 (Field 118, NumberRow 34) and was recounted **the day before** — one tick of
 *  ordinary feature work moved Field +2 and NumberRow +5. `fieldHintCounts.test.ts` therefore asserts
 *  a FLOOR, not an equality: an exact pin would red the gate on every new hinted row, and a rail that
 *  reds on healthy growth is a rail someone weakens. The floor catches the failure that matters — the
 *  scan breaking, or publishers disappearing — and the test names the command to refresh the prose.
 *
 *  None of the 397 has to change — the id is published here and claimed by the same controls that
 *  already claim the label. axe cannot see this: an unassociated paragraph is valid HTML. */
const FieldHintCtx = createContext<string | undefined>(undefined)
export function useFieldHintId() { return useContext(FieldHintCtx) }
export const FieldHintProvider = FieldHintCtx.Provider

/** The third id a Field publishes: its ERROR's, while the value would be refused.
 *
 *  🔴 Before this, no form-family control ever set `aria-invalid`, and `FieldError` was tied to no
 *  control: an error was a paragraph that announced itself once (`role="alert"`) and then belonged
 *  to nothing. A screen-reader user who tabbed back to the field heard its name and its hint and not
 *  the reason it was refused. Two raw inputs hand-rolled the wiring (the schedule form's cron field,
 *  the security panel's add-a-host box); this is that shape, generalised.
 *
 *  Published only while an error is SHOWN. An advisory that warns but does not refuse (the schedule
 *  interval floor) is a hint, not an error: the save accepts the value, so the control is not
 *  invalid. */
const FieldErrorCtx = createContext<string | undefined>(undefined)
export function useFieldErrorId() { return useContext(FieldErrorCtx) }
export const FieldErrorProvider = FieldErrorCtx.Provider

/** What a form-family control renders from the hint and the error published around it:
 *  `aria-describedby` naming the hint first and then the error, and `aria-invalid` only while an
 *  error is shown — never `aria-invalid="false"`, which some screen readers announce. */
export function useFieldDescription(): { describedBy?: string; invalid?: true } {
  const hintId = useFieldHintId()
  const errorId = useFieldErrorId()
  return {
    describedBy: [hintId, errorId].filter(Boolean).join(' ') || undefined,
    invalid: errorId ? true : undefined,
  }
}

/** Field wrapper — label row (optional right slot for a SoonTag) + control.
 *  The label carries a stable id and is exposed via context so the wrapped
 *  control associates with it for accessibility. */
/** The one-line failure message under a control or beside an action — the shape 30 call sites
 *  had hand-rolled as a danger-tinted body-s paragraph.
 *
 *  Byte-identical on screen; what it adds is `role="alert"`. Measured on `#/settings/design`
 *  with `POST /api/themes` forced to 500: the failure text appeared on screen and the page
 *  held **zero** live regions, so a screen-reader user pressed Save, watched the button return
 *  to idle, and was told nothing. The app's other two failure surfaces — `InlineError` (the
 *  danger band) and `LoadError` — both announce; this line was the family's silent member.
 *
 *  `InlineError` stays the choice for a banner ABOVE a body (a tinted, dismissible strip).
 *  Reach for FieldError for the terse line that belongs to one control or one action. */
export function FieldError({ children, className, id }: {
  children: ReactNode
  /** Per-site spacing only (e.g. `mt-2`, `mb-m`, `shrink-0`); the tone and size are fixed. */
  className?: string
  /** The id a control's `aria-describedby` names (`FieldErrorProvider`). */
  id?: string
}) {
  return <p role="alert" id={id} data-type="body-s" className={cx('text-danger', className)}>{children}</p>
}

export function Field({ label, hint, error, right, children }: {
  label: string
  /** A node, not just a string, because a hint can be AUTHORED prose rather than ours — an
   *  app's `meta.help` is markdown its author wrote, and it renders through `<Markdown inline>`
   *  at the call site. Deliberately not parsed HERE: the 300-odd hints this component already
   *  carries are our own sentences, and running them through a markdown parser would turn a
   *  `snake_case` field name into emphasis. The publisher knows whether its text is markdown. */
  hint?: ReactNode
  /** Why the value would be refused, while it would be. The control inside is then
   *  `aria-invalid` and described by the message (after the hint), which renders as a
   *  `FieldError` under the hint. Only a value the save refuses is an error: an advisory the save
   *  accepts belongs in `hint`, or the control announces "invalid" for a value that works. */
  error?: ReactNode
  right?: ReactNode
  children: ReactNode
}) {
  const labelId = useId()
  const hintId = useId()
  const errorId = useId()
  return (
    <FieldLabelCtx.Provider value={labelId}>
      {/* The hint id is published only when there IS a hint — an `aria-describedby` pointing at a
          missing element is worse than none, because assistive tech resolves it to nothing while the
          attribute claims a description exists. The error id follows the same rule. */}
      <FieldHintCtx.Provider value={hint ? hintId : undefined}>
      <FieldErrorCtx.Provider value={error ? errorId : undefined}>
      <div>
        <div className="mb-1.5 flex items-center gap-s">
          <Eyebrow as="span" id={labelId}>{label}</Eyebrow>
          {right}
        </div>
        {children}
        {hint && <p id={hintId} data-type="caption" className="mt-1 text-on-surface-low">{hint}</p>}
        {/* Under the hint, so the hint never moves when an error comes and goes. It keeps
            `role="alert"` although the control's description also names it: a description is read
            when the control gains focus, and an error that arrives LATER — a check that settles after
            typing stops, a save the server refuses — lands while focus is already there, where only
            the live region tells anyone. */}
        {error && <FieldError id={errorId} className="mt-1">{error}</FieldError>}
      </div>
      </FieldErrorCtx.Provider>
      </FieldHintCtx.Provider>
    </FieldLabelCtx.Provider>
  )
}

// ── The standard-field size/surface scale ──────────────────────────────────
// The single canonical shape for a labeled standard field, expressed as a small
// principled scale rather than the h-7…h-11 / four-surface / 15-text-size spread
// that pages hand-rolled. This is *codification, not redesign*: every step below
// is a shape the app already ships, and every size uses a DESIGN.md-blessed type
// step (0.8125rem / 0.9375rem — 0.875rem/14px is 1px off the ramp and is drift we
// normalize onto `sm`/`md`, never a tier we bless).
//
//  • size   sm → h-8  (dense in-panel fields)      — pairs with Button/Segmented sm
//           md → h-9  (default rows, side panels)
//           lg → h-10 (page forms; the DESIGN.md canonical Input)   ← DEFAULT
//  • surface container (sits in a panel)            ← DEFAULT
//           high      (sits on a panel / toolbar)
//           base      (sits on the raw surface)
//
// Defaults are lg/container so the fields already adopting this family stay
// byte-identical. `INPUT_BASE` is TextInput's invariant chrome; the size/surface
// tables are the only axes that vary. TextArea/DateInput/Select will join this
// scale as adopters need them. Locked by forms.test.tsx.
type FieldSize = 'sm' | 'md' | 'lg'
type FieldSurface = 'container' | 'high' | 'base'

const FIELD_SIZE: Record<FieldSize, string> = {
  sm: 'h-8',
  md: 'h-9',
  lg: 'h-10',
}
// The typed text's type role per size — body-* (wght 400), the weight a field's
// text always rendered at; the role now carries the size + line-height pairing.
const FIELD_ROLE: Record<FieldSize, string> = { sm: 'body-s', md: 'body-s', lg: 'body-m' }
const FIELD_SURFACE: Record<FieldSurface, string> = {
  container: 'bg-surface-container',
  high: 'bg-surface-high',
  base: 'bg-surface',
}
// Shared invariant chrome. Rounding, focus ring, text/placeholder tone, no
// outline — everything a standard field has regardless of size or surface.
// Inline padding is NOT baked in here: it is `px-m` normally, or `pl-9 pr-m`
// when a leadingIcon is present (pl-9 clears the fixed left-3 icon; pr-m keeps
// the canonical right pad). Applied conditionally so px-m and pl-9 never both
// emit — a `padding-inline` + `padding-left` cascade race — the same split the
// prior leading-icon primitive used.
const INPUT_BASE = 'w-full rounded-md text-on-surface placeholder:text-on-surface-low outline-none focus:ring-2 focus:ring-inset focus:ring-primary'

/** The one standard text field. Chrome is fixed; the only axes are `size`
 *  (sm/md/lg) and `surface` (container/high/base) — the family variants the app's
 *  height/fill spread collapses onto. Defaults reproduce the prior fixed h-10 /
 *  container / 0.9375rem field exactly, so every existing call-site is byte-
 *  identical. Behavioral/structural props (type, mono, leadingIcon, …) are grown
 *  in lockstep with the first real adopter — never ahead of one. */
/** `required` publishes `aria-required` and nothing else — no asterisk, no colour, no layout. Measured
 *  before this: **`aria-required` appeared 0 times in the whole app** and no `<input>`/`<textarea>`
 *  carried the platform `required`, while **40 buttons** carried a `disabledReason` of the shape "Enter a
 *  … first". So the app enforced mandatory fields and explained them ONLY at the submit button — a
 *  screen-reader user tabbing the field heard nothing about it and discovered the requirement by failing.
 *  (WCAG 3.3.2, level A: instructions are provided when content requires user input.) A VISIBLE marker is
 *  a separate, owner-facing decision; this is the invisible half, which is unambiguous. */
export function TextInput({ value, onChange, placeholder, autoFocus, onKeyDown, onBlur, name, id, ariaLabel, required, size = 'lg', surface = 'container', type, mono, spellCheck, leadingIcon, trailingSlot, disabled, disabledReason, maxLength, minLength, pattern, min, max, step, autoComplete = 'off', className }: {
  value: string
  onChange: (v: string) => void
  placeholder?: string
  autoFocus?: boolean
  onKeyDown?: (e: React.KeyboardEvent<HTMLInputElement>) => void
  /** Leaving the field. For a field whose entry commits when focus moves on (a condition or a
   *  title typed and not Enter'd would otherwise be lost to the next click), which had to drop to a
   *  raw `<input>` for want of it. */
  onBlur?: () => void
  name?: string
  /** An explicit DOM id, for a call-site that publishes its OWN visible `<label htmlFor>` rather
   *  than wrapping the control in a `Field`. Without it the id is internal (`name` or a generated
   *  one), so such a label resolved to nothing and the visible text named the control for sighted
   *  users only — measured exactly that in the schema-driven provider form. Wins over `name`. */
  id?: string
  ariaLabel?: string
  /** Publishes `aria-required`. Visual treatment is deliberately unchanged. */
  required?: boolean
  /** The native `autocomplete` token. Defaults to `off`: this is the app's configuration field —
   *  names of things, paths, commands, endpoints, keys — where the browser offering a person's
   *  saved name, address or an earlier entry is wrong, and for a secret it is a leak. A field that
   *  really asks for the person's own details passes the token that says which (`name`,
   *  `username`, `email`, `new-password`), so autofill can offer exactly that. */
  autoComplete?: string
  /** Native `maxlength`. For a field the BACKEND bounds, pass the same limit here so the cap is
   *  reachable before a save instead of only as a rejection afterwards. */
  maxLength?: number
  /** Native `minlength` — `maxLength`'s pair, for the same reason. A schema that states a floor
   *  (a key of at least N chars) can surface it at the field instead of only as a save rejection. */
  minLength?: number
  /** Native `pattern`. Same reasoning as the length bounds: a schema-declared shape belongs on the
   *  control, not only in the handler that rejects it. */
  pattern?: string
  /** Native `min`/`max` — the numeric bounds, meaningful only with `type="number"`. */
  min?: number
  max?: number
  /** Native `step`, with `type="number"`: the granularity a value must have to be valid. Unset, the
   *  browser's is 1, so a field that takes fractions (a price, $0.075 per million tokens) marked
   *  every fractional value invalid although it saved — `'any'` for those. */
  step?: number | 'any'
  size?: FieldSize
  surface?: FieldSurface
  /** `password` masks a secret (API keys, tokens); `number` is the full-width numeric text field.
   *
   *  `number` is NOT a second home for `NumberField`, the compact stepper below: that one owns the
   *  dense fixed-width right-aligned role AND clamp-on-commit, and its `value: number` deliberately
   *  cannot represent "unset" (an empty entry reverts to the last good value). A schema-driven
   *  OPTIONAL numeric setting must be clearable back to absent and sits full-width in a stacked
   *  form, so it is the text field's shape with a numeric keyboard — not a stepper. Pick
   *  `NumberField` for a stepper beside a label; pick this for a nullable schema field. */
  type?: 'text' | 'password' | 'number'
  /** Monospace — technical values (commands, endpoints, keys). Mirrors TextArea's. */
  mono?: boolean
  /** Native `spellcheck`. Off for a shell command, a path or a key, where the browser's red
   *  underline marks every flag as a misspelling. Unset, the browser's default. */
  spellCheck?: boolean
  /** A leading glyph (typically a search icon) pinned inside the left edge. Adds
   *  the canonical left inset (pl-9) that clears the fixed left-3 icon; the caller
   *  passes the raw icon (e.g. `<Search size={14} />`) and it inherits the muted
   *  tone from the icon span. */
  leadingIcon?: ReactNode
  /** An interactive affordance pinned inside the RIGHT edge — a show/hide-secret eye, a spinner.
   *  Adds the canonical right inset (pr-10) that clears it. Unlike `leadingIcon` this is not
   *  pointer-transparent: it holds a real control, so the caller passes the button itself.
   *  Mirrors `ui/SearchField`'s `trailingSlot`, the same affordance on the search field. */
  trailingSlot?: ReactNode
  /** Dim + block the field. Grown for an editing surface behind a consent gate (the
   *  document/sheet/deck editors), where a text field that could still be typed into
   *  would make the gate a notice instead of a mechanism. */
  disabled?: boolean
  /** Why the field is off, for a CONDITIONALLY disabled one. Same carrier `Select` and
   *  `Button` have, for the same reason: a natively disabled control leaves the tab order,
   *  so without it a keyboard user tabs past a dead field with no way to learn what is
   *  missing. Applied only WHILE disabled — a tooltip on a working field would be noise. */
  disabledReason?: string
  /** Classes on the input itself, after the size and surface: for a box the size scale has no
   *  tier for, such as the compact widths' 44 px target (`TOUCH_TARGET`) in a dialog. */
  className?: string
}) {
  const labelId = useFieldLabelId()
  const { describedBy, invalid } = useFieldDescription()
  const autoId = useId()
  // Accessible name: a labelless, name-less control that sits in a Field claims
  // that Field's published label via aria-labelledby. Otherwise (a control with
  // its own name — a multi-control Field member or an autofill-suppressed picker —
  // or one outside any Field) an explicit ariaLabel provides the name. A `name`
  // attribute is NOT an accessible name, so it must never suppress ariaLabel.
  // An explicit ariaLabel WINS over the Field's published label. The comment above always promised
  // this ("a multi-control Field member … an explicit ariaLabel provides the name") but the condition
  // did not honour it, so a caller could not override: two password inputs in one "Set a password"
  // Field both announced "Set a password" and were indistinguishable. `ariaLabel` is the caller
  // saying "this control is not the Field", which only the caller can know.
  const claimsFieldLabel = !!labelId && !name && !ariaLabel
  // Inline padding, kept as a single exclusive choice so `px-m` never emits beside a `pl-*`/`pr-*`
  // (the padding-inline + padding-left cascade race the INPUT_BASE note above warns about). With no
  // affordance this is the plain `px-m`, so every prior call-site stays byte-identical; a
  // leadingIcon alone still yields exactly `pl-9 pr-m`.
  const padX = leadingIcon || trailingSlot
    ? cx(leadingIcon ? 'pl-9' : 'pl-m', trailingSlot ? 'pr-10' : 'pr-m')
    : 'px-m'
  const input = (
    <input value={value} type={type} autoFocus={autoFocus} name={name} id={id || name || autoId} autoComplete={autoComplete}
      aria-labelledby={claimsFieldLabel ? labelId : undefined} aria-label={claimsFieldLabel ? undefined : ariaLabel}
      aria-describedby={describedBy} aria-invalid={invalid}
      aria-required={required || undefined}
      maxLength={maxLength} minLength={minLength} pattern={pattern} min={min} max={max} step={step}
      disabled={disabled}
      title={disabled ? disabledReason || undefined : undefined}
      onChange={(e) => onChange(e.target.value)} onKeyDown={onKeyDown} onBlur={onBlur} spellCheck={spellCheck} placeholder={placeholder}
      data-type={FIELD_ROLE[size]}
      className={cx(INPUT_BASE, FIELD_SIZE[size], FIELD_SURFACE[surface], padX, mono && 'font-mono', disabled && 'opacity-50', className)} />
  )
  if (!leadingIcon && !trailingSlot) return input
  // The canonical leading-icon geometry (icon at left-3, input pl-9) — the shape
  // the prior form primitive defined; the app's leading-icon search fields
  // converge onto it. The trailing affordance mirrors it at right-1.5, the inset
  // the app's show/hide-secret eye already sat at.
  return (
    <div className="relative w-full">
      {leadingIcon && <span className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-on-surface-low">{leadingIcon}</span>}
      {input}
      {trailingSlot && <span className="absolute right-1.5 top-1/2 -translate-y-1/2">{trailingSlot}</span>}
    </div>
  )
}

// DateInput / Select keep the prior fixed chrome. They will adopt the shared
// size/surface scale above when — and only when — a real migration needs a
// non-default variant (grown in lockstep with the adopter, never ahead of one).

// TextArea's typographic size axis — the same FIELD_ROLE type steps as TextInput,
// minus the height rung (a textarea's height comes from `rows`, not a fixed h-*).
// sm/md share the dense body-s (matching TextInput, where those tiers differ
// only in height); lg is the page-form body-m. Default lg keeps every prior
// call-site byte-identical; a real adopter that needs the dense size opts into
// `sm`. A mono textarea always rides body-s, the dense technical size the mono
// branch has always pinned regardless of `size`.

export function TextArea({ value, onChange, placeholder, rows = 4, mono, ariaLabel, autoFocus, size = 'lg', surface = 'container', disabled, disabledReason, id, onKeyDown, maxLength }: { value: string; onChange: (v: string) => void; placeholder?: string; rows?: number; mono?: boolean; ariaLabel?: string; autoFocus?: boolean; size?: FieldSize
  /** The same fill axis `TextInput` carries. TextArea and Select were the family's two
   *  fixed-FILL fields, which showed up as drift inside a single form: the provider form's
   *  JSON rows rendered `container` while every sibling text field rendered `high`, so the
   *  one multi-line row in the stack did not match the fields above it. */
  surface?: FieldSurface
  /** Dim + block the field, and why — TextInput's pair, same reasoning (an editor behind a
   *  consent gate needs the gate to be a mechanism, and a dead control owes a reason). */
  disabled?: boolean
  disabledReason?: string
  /** An explicit DOM id for a call-site publishing its own visible `<label htmlFor>`, exactly
   *  `TextInput`'s. The id was internal-only, so such a label pointed at nothing — the provider
   *  form's JSON fields had a visible caption that named them for sighted users alone. */
  id?: string
  /** Keydown passthrough, exactly `TextInput`'s. TextArea was the family's only field with no
   *  key hook, so any surface needing a send shortcut (⌘/Ctrl+Enter on a multi-line message
   *  box) had to drop to a raw `<textarea>` — which is what `primitiveAdoption` exists to
   *  prevent. The handler runs BEFORE the field's own behaviour and may `preventDefault`. */
  onKeyDown?: (e: React.KeyboardEvent<HTMLTextAreaElement>) => void
  /** Native `maxlength`, exactly `TextInput`'s: for a field the BACKEND bounds, the same limit here
   *  makes the cap reachable while typing instead of only as a rejection afterwards. */
  maxLength?: number }) {
  const labelId = useFieldLabelId()
  const { describedBy, invalid } = useFieldDescription()
  const autoId = useId()
  // Prefer a Field's published label (aria-labelledby); else an explicit ariaLabel
  // for call-sites that wrap the control in their own (non-Field) section label.
  // The mono branch keeps its meaning — a mono textarea pins the dense body-s
  // role whatever `size` says, so every existing (default-size) mono adopter
  // renders as before.
  // Same precedence as TextInput: an explicit ariaLabel WINS, so a multi-control Field can name each
  // member. `aria-labelledby={labelId}` used to be unconditional, silently ignoring a caller's
  // ariaLabel.
  return (
    <textarea value={value} rows={rows} autoFocus={autoFocus} id={id || autoId} aria-describedby={describedBy} aria-invalid={invalid} aria-labelledby={!ariaLabel ? labelId : undefined} aria-label={!labelId || ariaLabel ? ariaLabel : undefined} onChange={(e) => onChange(e.target.value)} onKeyDown={onKeyDown} placeholder={placeholder}
      maxLength={maxLength}
      disabled={disabled} title={disabled ? disabledReason || undefined : undefined}
      data-type={mono ? 'body-s' : FIELD_ROLE[size]}
      className={cx('w-full rounded-md px-m py-2 text-on-surface placeholder:text-on-surface-low outline-none resize-y focus:ring-2 focus:ring-inset focus:ring-primary', FIELD_SURFACE[surface], mono && 'font-mono')} />
  )
}

// ── The canonical numeric stepper ─────────────────────────────────────────────
// A small right-aligned <input type="number"> with clamp-on-commit: the settings
// panels hand-rolled this THREE times verbatim (ChatPanel, AgentDefaultsPanel,
// InboxSettingsPanel) — the SAME chrome AND the same fiddly behavior (local string
// state so a half-typed value isn't clobbered mid-edit; on blur/Enter, parse →
// clamp to [min,max] → commit only if changed; revert an empty/NaN entry to the
// last good value). This is the one home for that role. It is deliberately NOT the
// standard TextInput scale: a stepper is a distinct role (fixed-width, right-
// aligned, tabular-nums) that must not be forced onto the full-width text field.
//
// `width` is the only visual axis (the panels ship w-20/w-24); the rest of the
// chrome is invariant. Defaults reproduce the prior hand-rolled field exactly, so
// every migrated call-site is byte-identical.
export function NumberField({ value, onChange, min, max, step, width = 'w-24', ariaLabel, touchTarget = false }: {
  value: number
  /** Commit a parsed, clamped number. A caller whose save can be refused returns how it went —
   *  `false`, or a promise that settles `false` or rejects, when nothing was stored — and the box
   *  then shows `value`, the stored number, again. 🔴 It used to keep what was typed: a consent the
   *  owner declined, or a save the gateway refused, left the box reading a number that was never
   *  in effect, while the value it was given (what is stored) had not moved, so nothing re-synced. */
  onChange: (n: number) => unknown
  min?: number
  max?: number
  step?: number
  /** Tailwind width class — the one axis the steppers vary (w-20/w-24). */
  width?: string
  ariaLabel?: string
  /** A 44 px tall box at the compact widths (under 1024 px; `Toggle`'s `TOUCH_TARGET` height),
   *  the kit's own above them. Set on a field the UI quality matrix holds no allowance under 44 px
   *  for; the fields it already holds under it keep their box until every one moves at once. */
  touchTarget?: boolean
}) {
  const labelId = useFieldLabelId()
  const { describedBy, invalid } = useFieldDescription()
  // Re-synced when the committed value CHANGES out from under us (external patch, clamp, another
  // editor), never on mount — see `useSyncedDraft` (the #624 rollback rail flaked ~7% on that).
  const [local, setLocal] = useSyncedDraft(String(value))
  // A commit that was not stored: the text it sent, for the effect below to put the stored value
  // back over — only while the box still holds that text, never over a new edit.
  const [unstored, setUnstored] = useState<{ sent: string } | null>(null)
  useEffect(() => {
    if (unstored) setLocal((cur) => (cur === unstored.sent ? String(value) : cur))
    // Read when the refusal lands, against the value as it then stands (a rollback included).
  }, [unstored])
  // Every field carries an id: without an id or a name the browser cannot tell one field from
  // another (for autofill, or for a `<label for>`), and flags the form for it.
  const fieldId = useId()
  const commit = () => {
    const n = Number(local)
    if (local === '' || Number.isNaN(n)) { setLocal(String(value)); return }
    const clamped = Math.min(max ?? Infinity, Math.max(min ?? -Infinity, n))
    const sent = String(clamped)
    setLocal(sent)
    if (clamped === value) return
    const putBack = () => setUnstored({ sent })
    const outcome = onChange(clamped)
    if (outcome === false) putBack()
    else if (outcome instanceof Promise) outcome.then((stored) => { if (stored === false) putBack() }, putBack)
  }
  return (
    <input type="number" id={fieldId} autoComplete="off" value={local} min={min} max={max} step={step ?? 1}
      aria-labelledby={!ariaLabel ? labelId : undefined} aria-label={ariaLabel} aria-describedby={describedBy} aria-invalid={invalid}
      onChange={(e) => setLocal(e.target.value)} onBlur={commit}
      onKeyDown={(e) => { if (e.key === 'Enter') (e.target as HTMLInputElement).blur() }}
      data-type="body-s"
      className={cx('h-8 rounded-md bg-surface-high px-2 text-right text-on-surface tabular-nums outline-none focus:ring-2 focus:ring-inset focus:ring-primary', width, touchTarget && 'max-lg:min-h-11')} />
  )
}

export function DateInput({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  const labelId = useFieldLabelId()
  const { describedBy, invalid } = useFieldDescription()
  const autoId = useId()
  return (
    <input type="date" value={value} id={autoId} aria-labelledby={labelId} aria-describedby={describedBy} aria-invalid={invalid} onChange={(e) => onChange(e.target.value)}
      data-type="body-m"
      className="h-10 rounded-md bg-surface-container px-m text-on-surface outline-none focus:ring-2 focus:ring-inset focus:ring-primary" />
  )
}

/** Styled native select — matches the TextInput chrome. */
export function Select({ value, onChange, options, disabled, name, id, ariaLabel, disabledReason, size = 'lg', surface = 'container', required }: { value: string; onChange: (v: string) => void
  /** Per-option `disabled`/`title` ride through to the native `<option>` — a fixed choice set
   *  can carry individually unavailable entries (with the reason on hover) without the caller
   *  dropping to a raw `<select>`. */
  options: { value: string; label: string; disabled?: boolean; title?: string }[]; disabled?: boolean; name?: string
  /** The accessible name for a Select OUTSIDE any `Field` (a floating toolbar control, or a
   *  second control in a multi-control Field). Mirrors `TextInput`/`ChipInput`, which both
   *  already take one — Select was the odd primitive out, so an unlabelled select was the
   *  only way to render one here. An explicit ariaLabel WINS over the Field's label, same
   *  precedence as TextInput's. */
  ariaLabel?: string
  /** Why this select is off, for a CONDITIONALLY disabled one. `Button` has carried this
   *  since `unavailable.ts` (a natively disabled control leaves the tab order, so a
   *  keyboard user tabs straight past it with no way to learn what is missing); Select was
   *  the odd primitive out again, and a caller's only options were an unexplained dead
   *  control or wrapping it in something that could hold a `title`. Applied only WHILE
   *  disabled — a tooltip on a working select would be noise. */
  disabledReason?: string
  /** Same scale TextInput carries (`sm` h-8 / `md` h-9 / `lg` h-10): a Select inline in a dense
   *  toolbar row needs the sm height, and hardcoding lg here made this the family's only
   *  fixed-height field. */
  size?: FieldSize
  /** The same fill axis `TextInput` carries (container / high / base). Select hardcoded
   *  `bg-surface-container`, which made it the family's only fixed-FILL field — so a panel-on-panel
   *  form whose text fields ride `high` had to drop to bespoke chrome to keep its select matching. */
  surface?: FieldSurface
  /** An explicit DOM id for a call-site publishing its own visible `<label htmlFor>`, exactly
   *  `TextInput`'s. Wins over `name`. */
  id?: string
  /** Publishes `aria-required`, exactly like `TextInput`'s. Visual treatment is deliberately
   *  unchanged — a caller marks the label. Select was the odd primitive out here too (it had no
   *  way to state a required choice), so a schema-driven form rendering a required enum could only
   *  announce it as optional. */
  required?: boolean }) {
  const labelId = useFieldLabelId()
  const { describedBy, invalid } = useFieldDescription()
  const autoId = useId()
  const claimsFieldLabel = !!labelId && !name && !ariaLabel
  return (
    // `appearance-none` removes the platform's own dropdown arrow, and the `pr-8` below has
    // always RESERVED the gutter for a replacement that was never drawn — so this control
    // looked exactly like a read-only text field, and the only way to discover it opens a menu
    // was to click it. The glyph is the affordance; the reserved gutter is where it goes.
    // Geometry mirrors `TextInput`'s trailing slot (`top-1/2 -translate-y-1/2`), so a Select and
    // a TextInput in the same row put their trailing marks on one line.
    <div className="relative w-full">
      <select value={value} onChange={(e) => onChange(e.target.value)} disabled={disabled} name={name} id={id || name || autoId}
        aria-labelledby={claimsFieldLabel ? labelId : undefined} aria-label={claimsFieldLabel ? undefined : ariaLabel}
        aria-describedby={describedBy} aria-invalid={invalid} aria-required={required || undefined}
        title={disabled ? disabledReason || undefined : undefined}
        data-type={FIELD_ROLE[size]}
        className={cx('w-full appearance-none rounded-md pl-m pr-8 text-on-surface outline-none focus:ring-2 focus:ring-inset focus:ring-primary disabled:opacity-50', FIELD_SURFACE[surface], FIELD_SIZE[size])}>
        {options.map((o) => <option key={o.value} value={o.value} disabled={o.disabled} title={o.title}>{o.label}</option>)}
      </select>
      {/* Decorative: the `<select>` is the control, and a click here must reach it —
          `pointer-events-none` keeps the glyph out of hit-testing entirely. Dims WITH the
          control, or a disabled field would advertise a menu it will not open. */}
      <ChevronDown size={16} aria-hidden="true"
        className={cx('pointer-events-none absolute right-2.5 top-1/2 -translate-y-1/2 text-on-surface-low', disabled && 'opacity-50')} />
    </div>
  )
}

// The canonical Segmented lives in ui/Segmented.tsx; re-exported here so the
// existing form call-sites (status/priority pickers) keep a single form-family
// import path.
export { Segmented, type SegOption } from './Segmented'

const LIST_ITEM_SRC = String.raw`"[^"]*"|'[^']*'|-?\d+(?:\.\d+)?`
/** A JSON-style list of strings or numbers, `["a@x.example", 'b', 12]`, and nothing else. */
const LIST_SYNTAX = new RegExp(String.raw`^\[\s*(?:(?:${LIST_ITEM_SRC})\s*(?:,\s*(?:${LIST_ITEM_SRC})\s*)*,?\s*)?\]$`)
const LIST_ITEM = /"([^"]*)"|'([^']*)'|(-?\d+(?:\.\d+)?)/g

/** The entries in *text* when it is a list rather than one entry, else `null`.
 *
 *  A list is a JSON-style array of strings or numbers, or entries separated by commas or line
 *  breaks ("a, b", or one per line). Each entry is trimmed and loses a pair of quotes around it.
 *  Read as TEXT and never parsed as JSON, so a long number keeps every digit: `JSON.parse` turns
 *  the ID `1289011223344556677` into `1289011223344556800`. One entry typed with brackets of its
 *  own ("[draft]") is not list syntax, and stays as typed. */
export function chipEntries(text: string): string[] | null {
  const t = text.trim()
  if (LIST_SYNTAX.test(t)) return [...t.matchAll(LIST_ITEM)].map((m) => m[1] ?? m[2] ?? m[3] ?? '')
  if (!/[,\r\n]/.test(t)) return null
  return t.split(/[,\r\n]+/).map((e) => e.trim().replace(/^(["'])(.*)\1$/, '$2').trim()).filter(Boolean)
}

/** Tag / chip input — type + Enter (or comma) to add, × to remove. A paste (or drop) of several
 *  entries adds each one (`chipEntries`): a list of addresses pasted from anywhere is that list.
 *
 *  🔴 THE FIELD WAS 19.5px TALL INSIDE A 40px WELL. Measured on `#/tasks/new` and `#/prompts/new`
 *  (834×1112, and identical at 1440): every other input in this family renders 36-40px — `TextInput`
 *  40, `NumberField` 40, `DateInput` 40, the plain-textarea rows 36 — and this one was **19.5px**,
 *  `min-height: auto`, the family's only sub-24px field. WCAG 2.2 SC 2.5.8 wants 24px, and the
 *  undersized-target spacing exception cannot rescue it once a chip exists: chips are `h-7` (28px)
 *  sitting `gap-1.5` (6px) away, so the 24px circles intersect. **12 call sites** — knowledge (×3),
 *  prompts (×2), reports (×2), settings (×3), schedule, tasks.
 *
 *  Two things were wrong, and they are one defect: the control's own box was under the floor, and the
 *  40px well that LOOKS like the field was not a way into it — 20 of its 40 pixels did nothing.
 *
 *   · `min-h-6` raises the hit box to 24px while the drawn text stays 13px. It is PIXEL-NEUTRAL: the
 *     well is `min-h-10` with `py-2`, so its content box is already exactly 24px, and a chip row is
 *     28px, which 24 still fits inside. Same move as the `sm` Toggle's 36×20 → 36×24 and the loop
 *     composer's Scratch label — grow the target, leave the drawn size alone.
 *   · clicking the well focuses the field, which is what the well's own `focus-within:ring` already
 *     promises. Guarded to the well itself so a click on a chip's remove button is not hijacked; that
 *     button removes its chip and focus then lands in the field, which is where typing should go next.
 *     `preventDefault` on mousedown keeps the caret from being placed and then stolen. */
export function ChipInput({ values, onChange, placeholder, max, suggestions, ariaLabel }: { values: string[]; onChange: (v: string[]) => void; placeholder?: string; max?: number; suggestions?: string[]; ariaLabel?: string }) {
  const [draft, setDraft] = useState('')
  const fieldRef = useRef<HTMLInputElement>(null)
  const listId = useId()
  const labelId = useFieldLabelId()
  const { describedBy, invalid } = useFieldDescription()
  // Each entry once, up to `max`, after the ones already there.
  const addAll = (entries: string[]) => {
    const next = [...values]
    for (const v of entries) if (v && !next.includes(v) && (!max || next.length < max)) next.push(v)
    if (next.length > values.length) onChange(next)
    setDraft('')
  }
  const add = () => addAll(chipEntries(draft) ?? [draft.trim().replace(/,$/, '')])
  // Suggest existing values the user hasn't already added (autocomplete to avoid
  // near-duplicate fragments like "Kubernetes" vs "kubernetes").
  const remaining = suggestions?.filter((s) => !values.includes(s)) ?? []
  return (
    <div
      className="flex flex-wrap items-center gap-1.5 rounded-md bg-surface-container px-2 py-2 min-h-10 focus-within:ring-2 focus-within:ring-inset focus-within:ring-primary"
      onMouseDown={(e) => { if (e.target === e.currentTarget) { e.preventDefault(); fieldRef.current?.focus() } }}
    >
      {values.map((v) => (
        <span key={v} data-type="body-s" className="inline-flex items-center rounded-pill bg-surface-high pl-2 pr-0 h-7 text-on-surface-var">
          {v}
          {/* One per chip, icon-only: without a name every remove button is announced as bare
              "button" — N identical ones, each destructive. Named from the chip's own text, which is
              also what makes them distinct. The input below already resolves a name carefully; this
              row never did. */}
          {/* 🔴 AND IT WAS A 12×12 TARGET — half of SC 2.5.8's 24px. Measured on `#/settings/voice`
              (834×1112): three chips, each remove button `12x12` inside a 28px chip, sitting `gap-1`
              (4px) from the chip's text, so the undersized-target spacing exception cannot rescue it
              either. Twelve call sites render this chip.
              The chip's own trailing space pays for the fix exactly. Before, the right side was
              `gap 4 + glyph 12 + padding-right 8` = 24px from the text to the chip's edge; now it is
              `gap 0 + a 24px button (glyph centred, 6px each side) + padding-right 0` = the same 24px,
              so THE CHIP'S WIDTH DOES NOT CHANGE and the glyph lands 2px further right. That is why
              `gap-1` and the right half of `px-2` go: they are not decoration being dropped, they are
              the budget being spent on the target. */}
          <button type="button" aria-label={`Remove ${v}`} onClick={() => onChange(values.filter((x) => x !== v))} className="inline-flex size-6 shrink-0 items-center justify-center text-on-surface-low hover:text-on-surface"><X size={12} /></button>
        </span>
      ))}
      <input ref={fieldRef} value={draft} placeholder={values.length ? '' : placeholder}
        // Typing a comma adds the entry (onKeyDown), so a comma that reaches the value came with a
        // drop or a fill of several entries at once: each is added, as a paste would add them.
        onChange={(e) => { const entries = chipEntries(e.target.value); if (entries) addAll(entries); else setDraft(e.target.value) }}
        // A paste is read from the clipboard, where its line breaks still are: a text field drops
        // them, which would run one-per-line entries together into one.
        onPaste={(e) => {
          const el = e.currentTarget
          const text = draft.slice(0, el.selectionStart ?? draft.length) + e.clipboardData.getData('text') + draft.slice(el.selectionEnd ?? draft.length)
          const entries = chipEntries(text)
          if (!entries) return  // one entry: it goes into the field to be finished, as typing does
          e.preventDefault()
          addAll(entries)
        }}
        list={remaining.length ? listId : undefined} name={`chip-${listId}`} aria-describedby={describedBy} aria-invalid={invalid} aria-labelledby={labelId} aria-label={labelId ? undefined : ariaLabel ?? 'Add a tag'}
        onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ',') { e.preventDefault(); add() } else if (e.key === 'Backspace' && !draft && values.length) onChange(values.slice(0, -1)) }}
        onBlur={add}
        data-type="body-s"
        className="flex-1 min-h-6 min-w-[80px] bg-transparent text-on-surface placeholder:text-on-surface-low outline-none" />
      {remaining.length > 0 && <datalist id={listId}>{remaining.map((s) => <option key={s} value={s} />)}</datalist>}
    </div>
  )
}

/** Checkbox — a single boolean tick, for row selection and inline opt-ins.
 *
 *  Distinct from `Switch`: a switch applies a SETTING immediately (and reads as
 *  on/off state), while a checkbox marks a SELECTION the user then acts on. The
 *  multi-select bars that drive bulk actions want the latter.
 *
 *  `stopPropagation` is built in, not left to callers: these live inside clickable
 *  rows, and every call site forgetting it would make ticking a row also open it. */
export function Checkbox({ checked, onChange, ariaLabel, className, indeterminate = false }: {
  checked: boolean
  onChange: (v: boolean) => void
  /** Required in practice — a bare tick has no accessible name of its own. */
  ariaLabel: string
  /** Extra classes for visibility rules (e.g. reveal-on-hover in a list row). */
  className?: string
  /** The MIXED state, for a tick that stands for a group only partly chosen. Pass `checked`
   *  false alongside it: a click on a mixed box then fires `onChange(true)`, which is the
   *  convention (mixed → all) a tri-state parent is expected to follow. */
  indeterminate?: boolean
}) {
  // 🔑 A DOM PROPERTY, NOT AN ATTRIBUTE. There is no `indeterminate` content attribute to render,
  // and `aria-checked` on a native checkbox is non-conforming (ARIA in HTML) — the property is what
  // browsers expose as "mixed" and what `:indeterminate` styles. Re-applied after EVERY render, not
  // only when the prop changes: a click clears the property natively, so a parent that answers the
  // click by staying mixed would otherwise leave the box showing a state the prop no longer says.
  const ref = useRef<HTMLInputElement>(null)
  const fieldId = useId()
  // The error and not the hint: a Checkbox is a per-row tick that names itself with its item, so a
  // hint would describe every row identically (`fieldHintConsumed.test.tsx`). An error is different —
  // it says the choice as it stands is refused, which is true of the tick it sits beside.
  const errorId = useFieldErrorId()
  useLayoutEffect(() => {
    if (ref.current) ref.current.indeterminate = indeterminate
  })
  return (
    <input
      ref={ref}
      id={fieldId}
      type="checkbox"
      checked={checked}
      aria-label={ariaLabel}
      aria-describedby={errorId}
      aria-invalid={errorId ? true : undefined}
      onClick={(e) => e.stopPropagation()}
      onChange={(e) => { e.stopPropagation(); onChange(e.target.checked) }}
      className={cx(
        // 🔑 `hit-24` and NOT a bigger box. WCAG 2.2 SC 2.5.8 wants a 24px target and this
        // draws 16 — measured on the seeded fixture at `#/knowledge`, all five instances
        // 16×16 reachable, 8px short in both axes. Growing it to `size-6` would change the
        // drawn tick across all fifteen call sites (a visual-language decision), and the
        // app's usual negative-margin trick needs slack the tightest of those rows does not
        // have. The pseudo-element idiom expands only what the POINTER can reach: measured
        // 16×16 → 24×24 with zero layout shift on all five, position and box byte-identical.
        //
        // ⚠️ axe will keep reporting `target-size` on this control, and that is not a
        // regression — every `getBoundingClientRect` check reads the element's own box,
        // which this deliberately leaves alone. The tempting "fix" for that report is to
        // inflate the input, which moves layout in fifteen places.
        //
        // The 8px it gains comes from the surrounding row, not from a neighbouring control
        // (checked on all four sides: what sits just outside the band is the row itself).
        // That is a second improvement rather than a cost — a near-miss on the tick used to
        // hit the row and NAVIGATE, and now it toggles, because the input already stops
        // propagation.
        'hit-24 size-4 shrink-0 cursor-pointer accent-primary',
        'focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary',
        className,
      )}
    />
  )
}
