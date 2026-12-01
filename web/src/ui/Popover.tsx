import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { Check } from 'lucide-react'
import { fvs } from '../design/fontWeight'
import { createPortal } from 'react-dom'
import { AnimatePresence, motion } from 'framer-motion'
import { FramesMayHaveMovedWhenGone } from './framesMayHaveMoved'
import { overlayEnter } from '../design/motion'
import { useIsMobile } from '../app/useIsMobile'
import { PhoneSheet, useInPhoneSheet } from './PhoneSheet'
import { Toggle } from './Toggle'

/** Vertical room a menu needs before a side is considered viable. Matches the
 *  composer SlashMenu/MentionMenu flip threshold (`roomAbove < 160`) so every
 *  composer flyout flips at the same point rather than disagreeing by a few px. */
const MENU_ROOM = 160

/** Tabbable candidates inside a flyout, in DOM order — the first one is where keyboard entry lands.
 *  `[tabindex="-1"]` is excluded deliberately: it is programmatically focusable but held OUT of the
 *  tab sequence on purpose, so it is not where a menu's entry belongs. */
const FOCUSABLE = 'button:not([disabled]),[href],input:not([disabled]),select:not([disabled])'
  + ',textarea:not([disabled]),[tabindex]:not([tabindex="-1"])'

/** Anchored flyout — opaque NE surface, 20px radius, soft ambient shadow, an
 *  opacity-only entrance (`overlayEnter`: a menu is opened too often to drop or scale
 *  in). Opens above the trigger by default (composer sits low); pass
 *  ``placement="bottom"`` for a top-anchored trigger (e.g. a top-bar control).
 *  Pass ``portal`` when the trigger lives inside an overflow-clipping container
 *  (e.g. a scrolling kanban column): the flyout renders into document.body with
 *  position:fixed, anchored to the trigger's rect, viewport-clamped, and closes
 *  on a scroll outside it (the fixed menu would drift off its anchor otherwise; a
 *  scroll inside it, through its own long list, keeps it open) — mirrors
 *  ui/motion/ContextMenu. Default off so existing consumers are untouched. With
 *  ``followWhileTyping`` it follows its trigger instead while a text field in it
 *  has focus (the narrow header search).
 *
 *  ``placement`` is a PREFERENCE, not a promise: on open the trigger's position is
 *  measured, and if the preferred side lacks room the menu flips to the other one.
 *  The same composer renders in two very different places — docked low in a chat
 *  (open upward) and high on the dashboard launcher (upward would clip off the top
 *  of the page) — so a fixed direction is wrong for one of them no matter which is
 *  chosen. Mirrors the flip the composer's own SlashMenu/MentionMenu already do.
 *
 *  ``placement="right"`` is the SIDE form: the flyout sits beside the trigger,
 *  vertically CENTRED on it, rather than above or below. It exists for a trigger in
 *  a dense vertical list — `pages/chat/SessionMapRail`'s marks sit on a 10px pitch,
 *  so a flyout placed below one covers the twenty under it and the list stops being
 *  sweepable. Unlike `top`/`bottom` it does not flip: a vertical list's neighbours are
 *  the thing being avoided, so flipping to `bottom` would reintroduce exactly the
 *  occlusion the side placement is for. Horizontal overflow is handled the way it
 *  already is for the other two — `portalPos` clamps `left` into the viewport. */
export function Popover({
  trigger, children, align = 'left', width, placement = 'top', openSignal, portal = false, className,
  followWhileTyping = false, phoneSheet = false, tabWalks = false,
}: {
  trigger: (open: boolean, toggle: () => void) => ReactNode
  children: (close: () => void) => ReactNode
  align?: 'left' | 'right'
  width?: number
  placement?: 'top' | 'bottom' | 'right'
  /** Monotonic counter — each increment forces the popover open. Lets a host
   *  open it programmatically (e.g. a "/model" slash command opening the model
   *  pill) without making it fully controlled. */
  openSignal?: number
  /** Render the flyout via a body portal (see doc above). */
  portal?: boolean
  /** With `portal`: while a text field in the flyout has focus, a scroll follows the trigger
   *  instead of closing it. For a flyout someone types into (the narrow header search); every
   *  other portaled flyout closes on a scroll outside it. */
  followWhileTyping?: boolean
  /** Extra classes on the wrapper, e.g. `flex min-w-0` so a trigger in a tight row can shrink. */
  className?: string
  /** From 320 to 768 px, open as a `PhoneSheet` (a bottom sheet over a scrim, named by the trigger,
   *  its rows 44 px) in place of the anchored flyout. Off by default; wider, it is the flyout. */
  phoneSheet?: boolean
  /** With `portal`: the flyout holds more than one popup (the chat's gear: two menus and a button),
   *  each its own tab stop, so Tab walks between them as it walks any flyout's stops, though they
   *  own their arrows. Each must then leave Tab alone (`TaskModeMenu`'s `walkedByTab`). */
  tabWalks?: boolean
}) {
  const [open, setOpen] = useState(false)
  const isMobile = useIsMobile()
  const asSheet = phoneSheet && isMobile
  const ref = useRef<HTMLDivElement>(null)
  // Portaled mode: the trigger's viewport rect, measured when the menu opens.
  const [anchor, setAnchor] = useState<DOMRect | null>(null)
  const menuRef = useRef<HTMLDivElement>(null)
  // The side actually used this time — `placement` flipped when it wouldn't fit.
  const [side, setSide] = useState<'top' | 'bottom' | 'right'>(placement)
  // Open on each new signal value (ignore the initial mount / 0).
  const lastSignal = useRef(openSignal ?? 0)
  useEffect(() => {
    if (openSignal === undefined || openSignal === lastSignal.current) return
    lastSignal.current = openSignal
    if (openSignal > 0) setOpen(true)
  }, [openSignal])
  // Restore focus to the trigger when the menu closes via Escape or selection, so
  // keyboard focus isn't dropped to <body> (which strands keyboard navigation).
  // Skip restore on outside-CLICK (the user's pointer is already elsewhere).
  const triggerFocusRef = useRef<HTMLElement | null>(null)

  useEffect(() => {
    if (!open) return
    triggerFocusRef.current = ref.current?.querySelector<HTMLElement>('button, [tabindex]') ?? null
    // A sheet owns its Escape, its scrim and its focus (`PhoneSheet`).
    if (asSheet) return
    // Portaled flyout lives OUTSIDE ref — a click inside it must not count as
    // an outside-click, so check both containers.
    const onDoc = (e: MouseEvent) => {
      const t = e.target as Node
      if (ref.current && !ref.current.contains(t) && !(menuRef.current && menuRef.current.contains(t))) setOpen(false)
    }
    // Escape closes THIS popover and stops there — without stopPropagation the same
    // keydown bubbles to other document-level Esc handlers (e.g. a docked SidePanel),
    // so one press would close two layers. Consuming it keeps Escape single-layer.
    const onEsc = (e: KeyboardEvent) => { if (e.key === 'Escape') { e.stopPropagation(); setOpen(false); triggerFocusRef.current?.focus() } }
    document.addEventListener('mousedown', onDoc)
    document.addEventListener('keydown', onEsc)
    // Portaled mode: the menu is position:fixed while its anchor scrolls with the
    // container — close on a scroll OUTSIDE it (capture) so it never drifts off its trigger. A
    // scroll inside the flyout moves nothing it is anchored to, so it stays: a header filter's long
    // sections scroll in a capped box, and closing on their own scroll left their last rows out of
    // reach. With `followWhileTyping` (the narrow header search), while a text field in it has
    // focus, a scroll elsewhere moves it with its trigger instead, so it does not close under the
    // reader's typing.
    const onScroll = (e: Event) => {
      const menu = menuRef.current
      if (menu && e.target instanceof Node && menu.contains(e.target)) return
      const typing = followWhileTyping && menu && document.activeElement instanceof HTMLInputElement
        && menu.contains(document.activeElement)
      if (typing) {
        setAnchor(ref.current?.getBoundingClientRect() ?? null)
        return
      }
      setOpen(false)
    }
    if (portal) window.addEventListener('scroll', onScroll, true)
    return () => {
      document.removeEventListener('mousedown', onDoc)
      document.removeEventListener('keydown', onEsc)
      if (portal) window.removeEventListener('scroll', onScroll, true)
    }
  }, [open, portal, followWhileTyping, asSheet])

  /** The side that actually has room for this menu.
   *
   *  Measured from the trigger, not assumed: `MENU_ROOM` is the space a typical
   *  menu needs, and a preferred side with less than that flips. Only flips when
   *  the OTHER side is genuinely roomier, so a menu taller than both sides keeps
   *  its caller's preference rather than thrashing.
   */
  const resolveSide = (): 'top' | 'bottom' | 'right' => {
    // The side form is not a preference — see the prop doc. A dense list's neighbours are what it
    // exists to avoid, so there is no roomier alternative to flip to.
    if (placement === 'right') return 'right'
    const rect = ref.current?.getBoundingClientRect()
    if (!rect) return placement
    const above = rect.top
    const below = window.innerHeight - rect.bottom
    if (placement === 'top' && above < MENU_ROOM && below > above) return 'bottom'
    if (placement === 'bottom' && below < MENU_ROOM && above > below) return 'top'
    return placement
  }

  const toggle = () => setOpen((o) => {
    if (!o) {
      setSide(resolveSide())
      if (portal) setAnchor(ref.current?.getBoundingClientRect() ?? null)
    }
    return !o
  })
  // openSignal-forced opens skip `toggle`, so they need the side measured too.
  useEffect(() => { if (open) setSide(resolveSide()) }, [open])  // eslint-disable-line react-hooks/exhaustive-deps
  // openSignal-forced opens need the anchor too.
  useEffect(() => { if (open && portal && !anchor) setAnchor(ref.current?.getBoundingClientRect() ?? null) }, [open, portal, anchor])
  // Portaled mode: after the flyout renders, measure its REAL height and nudge
  // it back inside the viewport if it overflows the bottom/top fold. An
  // estimate-based clamp (à la ContextMenu) over-shifts small menus, and the
  // menu height here varies with folders/tags count. A flyout taller than the
  // window is held to it and scrolls inside, so its last rows stay reachable (a
  // scroll inside it keeps it open); one that fits is left exactly as it was.
  useEffect(() => {
    if (!open || !portal || side === 'right') return
    const el = menuRef.current
    if (!el) return
    const r = el.getBoundingClientRect()
    const pad = 8
    const room = window.innerHeight - 2 * pad
    if (r.height > room) { el.style.maxHeight = `${room}px`; el.style.overflowY = 'auto' }
    const height = Math.min(r.height, room)
    if (r.bottom > window.innerHeight - pad) { el.style.top = `${Math.max(pad, window.innerHeight - pad - height)}px`; el.style.bottom = 'auto' }
    if (r.top < pad) { el.style.top = `${pad}px`; el.style.bottom = 'auto' }
  }, [open, portal, anchor, side])

  /** `placement="right"`: centre the flyout on its anchor, then clamp into the viewport.
   *
   *  🔑 A LAYOUT EFFECT, AND `offsetHeight` RATHER THAN A RECT — both for reasons the effect above
   *  records the other half of. Centring needs the flyout's REAL height, which only exists after it
   *  mounts, so `portalPos` cannot compute it; running the correction in `useEffect` would place the
   *  flyout at its anchor's top for one painted frame and then jump it. And `getBoundingClientRect`
   *  is measured THROUGH any transform on the flyout (`overlayEnter` scaled it in until menus went to
   *  opacity alone), so on an entrance frame it can report a height the flyout is animating out of —
   *  `offsetHeight` ignores transforms and reports the laid-out one.
   *
   *  Separate from the clamp above rather than folded into it: that effect governs 30 call sites, and
   *  promoting it to a layout effect to serve one new placement would change when all of them run. */
  useLayoutEffect(() => {
    if (!open || !portal || side !== 'right' || !anchor) return
    const el = menuRef.current
    if (!el) return
    const pad = 8
    const centred = anchor.top + anchor.height / 2 - el.offsetHeight / 2
    el.style.top = `${Math.max(pad, Math.min(centred, window.innerHeight - pad - el.offsetHeight))}px`
    el.style.bottom = 'auto'
  }, [open, portal, anchor, side])

  // ── Portaled mode only: move focus INTO the flyout on open ───────────────────────────────────────
  //
  // 🔑 THE PORTAL SILENTLY CHANGED THE KEYBOARD CONTRACT. `portal` was added to fix CLIPPING — a
  // visual problem — but `createPortal(flyout, document.body)` appends the menu after the entire
  // `#root` subtree, so it stops being the trigger's DOM neighbour. Sequential focus order follows
  // DOM order, so Tab from the trigger went to the next control ON THE PAGE and straight past the
  // open menu: the flyout floated over the transcript while focus walked along behind it, and
  // nothing dismissed on Tab either. Ten portaled call sites were not keyboard-operable, including
  // the composer's PERMISSION MODE pill, which governs what the agent may do without asking.
  //
  // 🪤 THE PROJECT ALREADY DIAGNOSED THIS EXACT MECHANISM AND THE RAIL STILL COULD NOT SEE IT.
  // `lib/menuCursorAdoption.test.tsx` records the portaled HeaderModePill's "four mode options were
  // unreachable in practice", and the fix landed as `useMenuCursor`. But that rail's scan key is
  // `role="menu"|"listbox"`, and these flyouts are deliberately ROLE-LESS (`ui/popupItemRoles.test.tsx`:
  // a bare button is correct in a role-less popover). The scan key is narrower than the defect shape —
  // THE DEFECT IS CAUSED BY PORTALING, NOT BY DECLARING A ROLE. `ui/Segmented` is portaled too and is
  // correctly exempt precisely because it declares a role and adopts the hook.
  //
  // Borrowed rather than re-spelled: this is `lib/useMenuCursor.ts`'s autoFocus effect, down to
  // `{ preventScroll: true }` — which is load-bearing here, not decorative. The flyout is
  // `position: fixed`, and focusing into it without that flag can scroll an ancestor, which trips the
  // capture-phase scroll handler below and closes the menu in the same frame it opened.
  //
  // Keyed on `anchor`, not just `open`: an `openSignal`-forced open sets the anchor in a LATER commit
  // (see the effect above), so the flyout does not exist yet on the `open` render. `[open, portal,
  // anchor]` is the dep set the measure-nudge effect already proved means "the flyout is mounted".
  //
  // Inline mode is UNTOUCHED — its flyout already is the trigger's next sibling, so Tab reaches it.
  //
  // 🪤 AND IT MUST STAND DOWN FOR A POPUP THAT OWNS ITS OWN KEYBOARD, or it breaks the one portaled
  // call site that was already correct. `ui/Segmented` renders a `role="listbox"` child that adopts
  // `useMenuCursor` with `initialIndex` = the SELECTED option. Child effects run BEFORE parent
  // effects, so an unconditional focus-in here would land after the cursor's and move focus from the
  // selected option to the FIRST one — reintroducing verbatim the defect `useMenuCursor` records
  // measuring ("one ArrowDown from a trigger showing 'Agent' focused 'Ask'"). Guarding on `portal`
  // alone is therefore NOT sufficient.
  //
  // The discriminator is the container role, which is deliberately the SAME key
  // `lib/menuCursorAdoption.test.tsx` scans on. So the two mechanisms partition the popups on one
  // axis rather than two overlapping ones, and any future popover that adopts a role + the hook opts
  // out of this automatically instead of having to be remembered here.
  /** True when the flyout declares a popup container role, i.e. it adopts `useMenuCursor` and owns
   *  its own focus entry and Tab handling. Both behaviours below stand down for it, so exactly one
   *  mechanism governs each popup rather than two racing to set focus.
   *
   *  🪤 READS THE ATTRIBUTE INSTEAD OF MATCHING A `[role="menu"]` SELECTOR STRING, DELIBERATELY.
   *  `lib/menuCursorAdoption.test.tsx` builds its population by scanning source for
   *  `role="(menu|listbox)"`, and a CSS selector containing that text is indistinguishable from a
   *  JSX attribute declaring it — so the literal form enrolled this file in the adopters census and
   *  reded two of its assertions, demanding `Popover` route arrows through `menuCursorKeydown`. That
   *  was the scanner reading a QUERY as a DECLARATION. Re-quoting to `[role='menu']` would have
   *  dodged the regex while leaving the same ambiguity for the next reader; naming the values in an
   *  array says what this actually is. */
  const POPUP_ROLES = ['menu', 'listbox']
  const ownsItsKeyboard = () => {
    const el = menuRef.current
    if (!el) return false
    return [...el.querySelectorAll('[role]')].some((n) => POPUP_ROLES.includes(n.getAttribute('role') ?? ''))
  }

  useEffect(() => {
    if (!open || !portal || ownsItsKeyboard()) return
    menuRef.current?.querySelector<HTMLElement>(FOCUSABLE)?.focus({ preventScroll: true })
  }, [open, portal, anchor])

  /** Tab walks a portaled flyout's own stops, and Tab out of it closes it and hands focus back to
   *  the trigger.
   *
   *  The flyout sits at the end of `<body>`, so its stops are contiguous there: inside it, the
   *  browser's own Tab and Shift+Tab move between them. A header filter holds the choices that were
   *  the page's own Tab stops before they moved into the header (the Store rail, a project's task
   *  lists, Knowledge's rows), and closing on any Tab left a keyboard user only its first row.
   *
   *  🔑 Tab on the LAST stop is DELIBERATELY NOT `preventDefault`ed, and that is the whole trick —
   *  verbatim the reasoning in `menuCursorKeydown`'s Tab branch: focus returns to the trigger, then
   *  the browser's OWN Tab carries on from there, landing on the control after the trigger. So the
   *  natural sequence the portal broke is RESTORED rather than simulated. Shift+Tab on the FIRST stop
   *  is: the stop before the flyout is its trigger, so focus lands there and stays.
   *
   *  Stands down for a role-declaring popup for the same reason the focus-in effect does: those
   *  already route Tab through `menuCursorKeydown`, whose Tab branch is where this reasoning comes
   *  from in the first place.
   */
  const onFlyoutKeyDown = (e: React.KeyboardEvent) => {
    if (e.key !== 'Tab' || (!tabWalks && ownsItsKeyboard())) return
    const stops = [...(menuRef.current?.querySelectorAll<HTMLElement>(FOCUSABLE) ?? [])]
      .filter((el) => el.tabIndex >= 0 && !el.closest('[inert],[aria-hidden="true"]'))
    const at = stops.indexOf(document.activeElement as HTMLElement)
    if (e.shiftKey ? at > 0 : at >= 0 && at < stops.length - 1) return // a stop inside: the browser's own
    if (e.shiftKey) e.preventDefault()
    setOpen(false)
    triggerFocusRef.current?.focus({ preventScroll: true })
  }

  const flyout = (
    <AnimatePresence>
      {open && (portal ? anchor != null : true) && (
        <motion.div
          ref={menuRef}
          data-flyout=""
          onKeyDown={portal ? onFlyoutKeyDown : undefined}
          variants={overlayEnter} initial="initial" animate="animate" exit="exit"
          className={portal
            ? 'glass fixed z-[var(--z-menu)] rounded-lgi p-s'
            : `glass absolute z-30 rounded-lgi p-s ${inlineSide(side)} ${side === 'right' ? '' : align === 'right' ? 'right-0' : 'left-0'}`}
          style={{
            transformOrigin: side === 'right'
              ? 'left center'
              : `${side === 'bottom' ? 'top' : 'bottom'} ${align === 'right' ? 'right' : 'left'}`,
            width, minWidth: 200,
            ...(portal && anchor ? portalPos(anchor, side, align, width ?? 200) : null),
          }}
        >
          {/* A flyout gone from over the page's widget frames: they are coming to rest again. */}
          <FramesMayHaveMovedWhenGone />
          {children(() => { setOpen(false); triggerFocusRef.current?.focus() })}
        </motion.div>
      )}
    </AnimatePresence>
  )

  const close = () => { setOpen(false); triggerFocusRef.current?.focus() }
  // The sheet is named by its trigger, as the dialog it is.
  const sheetName = () => {
    const t = ref.current?.querySelector<HTMLElement>('button, [tabindex]')
    return t?.getAttribute('aria-label') || t?.title || t?.textContent?.trim() || 'Menu'
  }
  return (
    <div ref={ref} className={className ? `relative ${className}` : 'relative'}>
      {trigger(open, toggle)}
      {asSheet
        ? open && (
          <PhoneSheet name={sheetName()} onClose={() => setOpen(false)} returnTo={ref.current?.querySelector<HTMLElement>('button, [tabindex]')}>
            {children(close)}
          </PhoneSheet>
        )
        : portal ? createPortal(flyout, document.body) : flyout}
    </div>
  )
}

/** The inline (non-portaled) flyout's own offset from the trigger, per side. */
function inlineSide(side: 'top' | 'bottom' | 'right'): string {
  if (side === 'right') return 'left-full ml-s top-1/2 -translate-y-1/2'
  return side === 'bottom' ? 'top-full mt-s' : 'bottom-full mb-s'
}

/** Fixed-position coordinates for a portaled flyout: same placement/align
 *  semantics as the inline mode (relative to the trigger rect), horizontally
 *  clamped to the viewport with an 8px gutter. Vertical overflow is corrected
 *  after mount by the measure-nudge effect (real height beats an estimate).
 *
 *  `right` seeds `top` with the anchor's own top and leaves the CENTRING to the layout effect,
 *  which is the only place the flyout's real height exists. `align` does not apply: a side flyout's
 *  horizontal edge is the anchor, not a choice. */
function portalPos(anchor: DOMRect, placement: 'top' | 'bottom' | 'right', align: 'left' | 'right', w: number) {
  const gap = 6, pad = 8
  const left = placement === 'right' ? anchor.right + gap : align === 'right' ? anchor.right - w : anchor.left
  const pos: React.CSSProperties = { left: Math.min(Math.max(pad, left), Math.max(pad, window.innerWidth - w - pad)) }
  if (placement === 'right') pos.top = anchor.top
  else if (placement === 'bottom') pos.top = anchor.bottom + gap
  else pos.bottom = window.innerHeight - anchor.top + gap
  return pos
}

/** A row inside a popover menu/list. Hover and press show by colour, at once: a menu
 *  is a high-frequency surface, and the icon nudge and press squish it used to have only
 *  made a dense list wobble under the pointer. */
export function MenuRow({
  icon, label, hint, selected, onClick, role, tabIndex, disabled, title, nameIsLabel, checkMark, name, pressed,
}: {
  icon?: ReactNode; label: string; hint?: string; selected?: boolean; onClick?: () => void
  /** The ITEM role required by the popup's container role, when it declares one.
   *
   *  A bare `<button>` is right inside a role-less popover — 28 of the 30 call sites — but a
   *  container that says `role="menu"` or `role="listbox"` promises children of a matching type,
   *  and this row is what those two containers are made of. Measured before this prop existed:
   *  the collapsed `Segmented` announced "View, list box" with **0 options** and the row context
   *  menu a `menu` with **0 menuitems**, while every popup NOT built from this row
   *  (`ProjectPicker`, `SlashMenu`, `HeaderActions`, `MentionMenu`) marked its items correctly.
   *  The shared row was the reason those two were the outliers. */
  role?: 'menuitem' | 'menuitemradio' | 'option'
  /** Roving-tabindex slot, for a container that moves focus row to row (see
   *  `lib/useMenuCursor`): `0` on the cursor row, `-1` on the rest, so the menu is ONE tab stop
   *  instead of one per row. Omit inside a click-driven popover — a bare button's default 0 is
   *  right there. */
  tabIndex?: number
  /** A row that cannot act right now. Announced as `aria-disabled` (never the `disabled`
   *  attribute) because a focus-driven menu must still be able to land on it — APG: a disabled
   *  item stays reachable so the user learns it exists and is unavailable, rather than finding a
   *  gap in the list. Dims at the kit's control level (40). */
  disabled?: boolean
  /** The whole sentence behind a hint the row can only show the start of (it truncates). */
  title?: string
  /** Name the row by its label alone, so the hint is not run into its name ("Normala tool that
   *  only reads…"): with `title`, the hint is then read as the row's description. For a pick-one
   *  row whose label is the value a reader is choosing. */
  nameIsLabel?: boolean
  /** A check at the row's end, for a row whose label already says the state it marks ("Default
   *  project" while it is, "Make default project" while it is not). Decoration only, `aria-hidden`:
   *  the label carries the state, so the row announces no `aria-checked` and its name stays its
   *  label. Off by default. */
  checkMark?: boolean
  /** The row's accessible name, for a short label that names a specific thing out of sight: a
   *  "Delete project…" row named "Delete project: Garden". Wins over `nameIsLabel`. Unset, the
   *  name is computed from what the row shows. */
  name?: string
  /** A row that turns a setting on and off (a page's "Power user view" in its `…`): it announces
   *  `aria-pressed` with the setting's state and draws a decorative switch at its end, so its words
   *  and its switch say the same thing. Unset, the row is an action, as before. */
  pressed?: boolean
}) {
  // A 44 px row in a phone sheet (`PhoneSheet`), its usual height elsewhere.
  const inSheet = useInPhoneSheet()
  return (
    <button
      onClick={onClick}
      title={title}
      aria-label={name ?? (nameIsLabel ? label : undefined)}
      role={role}
      tabIndex={tabIndex}
      aria-disabled={disabled || undefined}
      // The selected state goes in the vocabulary the role actually supports: `aria-selected`
      // for an option, `aria-checked` for a radio item. A plain `menuitem` has neither, which is
      // correct for an action row (Peek / Open / Pin) — nothing there is "on".
      aria-selected={role === 'option' ? !!selected : undefined}
      aria-checked={role === 'menuitemradio' ? !!selected : undefined}
      aria-pressed={pressed}
      className={`group flex items-center gap-s w-full rounded-md px-m py-s text-left text-on-surface hover:bg-surface-high active:bg-surface-high transition-colors aria-disabled:opacity-40 aria-disabled:cursor-not-allowed${inSheet ? ' min-h-11' : ''}`}
    >
      {icon && <span className="shrink-0 text-on-surface-var">{icon}</span>}
      <span className="flex-1 min-w-0">
        <span data-type="label-s" className="block truncate" style={fvs(selected ? 500 : 400)}>{label}</span>
        {hint && <span data-type="caption" className="block text-on-surface-low truncate">{hint}</span>}
      </span>
      {checkMark && <Check size={14} aria-hidden data-menu-check className="shrink-0 text-on-surface-var" />}
      {pressed !== undefined && <Toggle on={pressed} decorative size="sm" />}
      {selected && <span className="size-1.5 shrink-0 rounded-pill bg-primary" />}
    </button>
  )
}
