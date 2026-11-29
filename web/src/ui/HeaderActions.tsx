import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { menuCursorKeydown, useMenuCursor } from '../lib/useMenuCursor'
import { createPortal } from 'react-dom'
import { AnimatePresence, motion } from 'framer-motion'
import { Check, ChevronDown, MoreHorizontal, type LucideIcon } from 'lucide-react'
import { cx } from './cx'
import { CURRENT_OUTLINE } from './RowHitTarget'
import { useIsMobile, useNarrowerThan } from '../app/useIsMobile'
import { overlayEnter, spring } from '../design/motion'
import { fvs, withWeight } from '../design/fontWeight'
import { Popover, MenuRow } from './Popover'
import { Segmented, type SegOption } from './Segmented'
import { PHONE_MAX, TOP_BAR_BAND, useStackBelowCorners } from './TopBar'
import { TOUCH_TARGET, Toggle } from './Toggle'

/** Responsive header controls — the ONE 4-tier cluster (`responsive-header-controls.md`).
 *  The row of controls degrades TOGETHER (whole-cluster) as horizontal space
 *  shrinks, on one ladder:
 *
 *    FULL      icon + label
 *    TEXT      label only          (drop icons)
 *    ICON      icon only           (label → tooltip + aria; frees width for the title)
 *    OVERFLOW  a `…` menu          (too tight even for icons: highest-priority controls
 *                                   stay icon-only, the rest fall into the menu)
 *
 *  The container measures each tier's natural width via offscreen `aria-hidden`
 *  probes + a `ResizeObserver`, then picks the richest tier that fits. In OVERFLOW
 *  it keeps the held controls (`heldInRow`: the primary action, and what has no menu-row form)
 *  and greedily the highest-`priority` others visible (icon-only), and pushes the remainder,
 *  lowest priority first, into an internal auto-`…` menu. No page
 *  hand-builds a header overflow menu anymore; it falls out of the same child list.
 *
 *  Because the cluster narrows as it sheds tiers, the TopBar's flexing `left` slot
 *  (the title) reclaims the freed width — satisfying "frees up space for the title".
 *
 *  Every page-level control lives here, so no page draws a controls bar under its header: the
 *  page's search is a `HeaderSearch`, its main view switch its one `HeaderSegmented`, and every
 *  other choice set (scope, status, kind, owner, sort) a section of its `HeaderFilter`
 *  (`app/pageControlsAreInTheHeader.test.ts`).
 *
 *  ORDERING TENET (children render left→right in DOM order — order accordingly):
 *    search · filter and sort · the view switch · secondary actions · the primary action.
 *    • Among the secondary actions, a DESTRUCTIVE control (Delete) sits leftmost and a
 *      control that OPENS A SIDE PANEL (a `<SidePanel>`/detail/inspector rail, e.g.
 *      "Details", "Activity", "Inbox settings") rightmost.
 *    • The primary action (New, Add, Install, Run) is the rightmost control, after the
 *      cluster's own `…` too: a `variant="primary"` control, or a `priority="primary"` one with no
 *      `ariaExpanded` (`isThePrimary`), draws in the row's trailing slot (`usePlaced`). So a way
 *      back or elsewhere (All projects, Back) is not marked `priority="primary"`: it would end the
 *      row as if it were the page's action. `app/pageControlsAreInTheHeader.test.ts` holds every
 *      cluster to the order.
 *  `priority` (primary/default/low) governs OVERFLOW shedding, and `priority="primary"` with no
 *  `ariaExpanded` also moves a control to the row's end (`isThePrimary`). That is why Delete stays
 *  `priority="low"`: "primary" would end the row with it. A panel opener stays low too, so it sheds
 *  first; with `ariaExpanded` it keeps its place under any priority, but "primary" would hold it in
 *  the row (`heldInRow`). */
export type Tier = 'full' | 'text' | 'icon' | 'overflow'
export type Priority = 'primary' | 'default' | 'low'

/** A child registers itself so the container knows its capabilities + can render it
 *  as a `…`-menu row when it overflows. `render(tier)` draws the visible control at a
 *  given tier; `menu` is the OverflowAction shape for the collapsed menu row. */
interface ChildReg {
  id: number
  priority: Priority
  /** Can this control shed its label to become icon-only (needs an icon)? A
   *  label-only Button can't reach the ICON tier — the container must know. */
  canIcon: boolean
  /** This control can never be pushed into the `…` menu (it has no meaningful single-
   *  row form — e.g. a Segmented mode-slider). It always stays visible; in OVERFLOW it
   *  renders icon-only. It still participates in the tier decision. */
  neverOverflow?: boolean
  /** This control is ALWAYS a row of the `…` menu, at every tier: an action the header keeps one
   *  click away without spending a visible slot on it (a thread's Save as starter). Its presence
   *  keeps the `…` on the row. */
  inOverflow?: boolean
  /** Overflow menu row descriptor (used when this control is pushed into `…`). */
  menu: OverflowRow & { rows?: OverflowRow[] }
  /** The page's primary action (`isThePrimary`): drawn after the `…`, outside the rail. */
  trailing?: boolean
  /** How narrow this member gets folded (a view switch's pill), where that is narrower than its
   *  icon form. Only the title's kept part reads it (`titleReserveFor`'s `keptFloor`). */
  foldsTo?: number
}

/** One row of the `…` menu. A control that opens a menu of its own (`HeaderMenu`) lists its rows
 *  there instead of itself, since a menu row cannot open a second menu. */
interface OverflowRow {
  label: string; icon?: LucideIcon; hint?: string; danger?: boolean; disabled?: boolean; onSelect?: () => void
  /** The row's group in the `…`: a break is drawn between two rows whose group differs, never at the
   *  menu's top or foot. Unset on every row, the menu has no break (as before groups). */
  group?: string
  /** A row that turns a setting on and off: its state, announced as `aria-pressed`, with a
   *  decorative switch at the row's end (`MenuRow`'s `pressed`). Unset, the row is an action. */
  checked?: boolean
}

interface ClusterCtx {
  tier: Tier
  /** True inside the cluster's offscreen measuring probes. A member that holds a live field (the
   *  header search) draws a box of the same width there instead of a second input with the same id. */
  probe?: boolean
  /** In OVERFLOW: the set of child ids that stay VISIBLE (icon-only); the rest are
   *  rendered by the container as menu rows. Empty/!overflow → all visible. */
  visibleIds: Set<number> | null
  register: (reg: ChildReg) => void
  unregister: (id: number) => void
  /** The live row's slot after the `…` for the member *id*: the page's primary actions draw there
   *  (`trailing`), each in a target of its own laid out in the row's order, so the `…` sits left of
   *  them and they end the row. Unset in the probes. */
  trailing?: (id: number) => HTMLElement | null
}

const Cluster = createContext<ClusterCtx | null>(null)

/** A probe's marked members by name (`useHeaderChild`'s mark), in the row's order. Two members of
 *  one cluster with the same name would share one mark: a row should not hold two like that. */
function membersIn(probe: HTMLElement | null): Map<string, HTMLElement> {
  const out = new Map<string, HTMLElement>()
  for (const el of probe?.querySelectorAll<HTMLElement>('[data-header-member]') ?? []) {
    const name = el.getAttribute('data-header-member') ?? ''
    if (!out.has(name)) out.set(name, el)
  }
  return out
}

function samePlaces(a: Map<number, number>, b: Map<number, number>): boolean {
  if (a.size !== b.size) return false
  for (const [k, v] of a) if (b.get(k) !== v) return false
  return true
}

/** *regs* in the row's order, as *place* (id → position) last read it from the DOM; one it has
 *  not placed yet keeps its place among the rest by registration. */
export function inRowOrder<T extends { id: number }>(regs: T[], place: Map<number, number>): T[] {
  return regs
    .map((r, i) => ({ r, at: place.get(r.id) ?? Number.MAX_SAFE_INTEGER, i }))
    .sort((a, b) => a.at - b.at || a.i - b.i)
    .map(({ r }) => r)
}
const PRIORITY_RANK: Record<Priority, number> = { primary: 0, default: 1, low: 2 }

let _uid = 0
const nextId = () => ++_uid

/** Read the cluster's current tier from inside a child (drives its own render). */
export function useHeaderTier(): Tier {
  return useContext(Cluster)?.tier ?? 'full'
}

/** Whether this render is one of the cluster's offscreen measuring probes (see `ClusterCtx.probe`). */
export function useHeaderProbe(): boolean {
  return useContext(Cluster)?.probe === true
}

/** Register a child control with the cluster. Returns whether this child should
 *  render itself VISIBLY (false → the container is showing it as a `…`-menu row in
 *  OVERFLOW, so the child renders nothing). Stable across renders for a given child. */
export function useHeaderChild(reg: Omit<ChildReg, 'id'>): { visible: boolean; tier: Tier; mark: (node: ReactNode) => ReactNode; id: number } {
  const ctx = useContext(Cluster)
  const idRef = useRef<number>(0)
  if (!idRef.current) idRef.current = nextId()
  const id = idRef.current
  // Keep the latest descriptor registered (priority/menu can change across renders,
  // e.g. a disabled/relabelled control). Register on mount, refresh on change.
  const regRef = useRef(reg)
  regRef.current = reg
  useLayoutEffect(() => {
    if (!ctx) return
    // A row of the `…` runs what the control does NOW: the descriptor is re-registered only when
    // what the menu shows changes, so a row holding the handler of the render that registered it
    // would act on that render's state (Save as starter saving the agent picked before the last).
    const { menu } = regRef.current
    ctx.register({
      id, ...regRef.current,
      menu: {
        ...menu,
        onSelect: menu.onSelect && (() => regRef.current.menu.onSelect?.()),
        rows: menu.rows?.map((r, i) => ({ ...r, onSelect: () => regRef.current.menu.rows?.[i]?.onSelect?.() })),
      },
    })
    return () => ctx.unregister(id)
    // Re-register when the descriptor's identity-bearing fields change so the
    // container's overflow math + menu labels stay correct.
  }, [ctx, id, reg.priority, reg.canIcon, reg.inOverflow, reg.trailing, reg.foldsTo, reg.menu.label, reg.menu.danger, reg.menu.hint, reg.menu.disabled,
    // A switch row's state is what the menu shows: a setting read after the first render turns it on.
    reg.menu.checked,
    reg.menu.rows?.map((r) => `${r.label}\u0000${r.hint ?? ''}`).join('\u0001')])
  if (!ctx) return { visible: !reg.inOverflow, tier: 'full', mark: (node) => node, id }
  const visible = !reg.inOverflow && (ctx.tier !== 'overflow' || !ctx.visibleIds || ctx.visibleIds.has(id))
  // In the probes a member is marked with its name (`menu.label`), so the cluster reads its width,
  // and its place among the others, from the DOM rather than from the order it registered in
  // (`measure`). By name, not by id: each probe draws its own copy of the member, with an id of
  // its own. One that draws nothing there (a row of the `…`) still leaves its mark, for its place.
  const mark = (node: ReactNode): ReactNode => (ctx.probe
    ? <span className="contents" data-header-member={reg.menu.label}>{node}</span>
    : node)
  return { visible, tier: ctx.tier, mark, id }
}

/** Whether a member is the page's primary action, which ends the row after the `…`: a
 *  `variant="primary"` control, or one that holds the row by `priority="primary"` and opens no
 *  region (a disclosure such as the Session map keeps its place). The rule
 *  `app/pageControlsAreInTheHeader.test.ts` holds every cluster's order to. */
export function isThePrimary(variant: string | undefined, priority: string | undefined, ariaExpanded?: boolean): boolean {
  return variant === 'primary' || (priority === 'primary' && ariaExpanded === undefined)
}

/** Draws a control where the cluster puts it: the page's primary action after the `…` (the live
 *  row's trailing slot, in the target the cluster keeps for member *id*), so the `…` never follows
 *  it; everything else, and every probe, in place. A portal keeps the React tree, and the slot
 *  follows the `…` in the DOM, so the tab order is the visual order. A target of its own per member,
 *  laid out in the row's order, means one that mounts late lands at its place rather than last. */
function usePlaced(trailing: boolean, mark: (node: ReactNode) => ReactNode, id: number): (node: ReactNode) => ReactNode {
  const ctx = useContext(Cluster)
  const slot = trailing && ctx && !ctx.probe ? ctx.trailing?.(id) ?? null : null
  return (node) => (slot ? createPortal(node, slot) : mark(node))
}

const TIER_ORDER: Tier[] = ['full', 'text', 'icon', 'overflow']

/** The title (left slot) keeps a floor before the cluster eats into it — but the floor must
 *  scale DOWN on narrow headers, else on a phone (~360px, inner ~154px) reserving a fixed 96px
 *  leaves the cluster almost nothing and forces it to overflow far too early. Reserve at most
 *  ~1/3 of the inner width (the title truncates), clamped to a legible [48, 96] band. This is
 *  "shedding frees width for the title" in reverse: when space is scarce the TITLE yields so
 *  the controls stay usable. */
export const titleFloor = (inner: number): number =>
  Math.round(Math.min(96, Math.max(48, inner * 0.34)))

/** The gap the width split keeps between the title slot and the cluster. */
export const GAP_TO_TITLE = 16

/** The narrowest a title may get and still be read — `titleFloor`'s own lower clamp. */
export const TITLE_MIN = 48

/** On a phone (under `PHONE_MAX`), the share of the row the title slot keeps before the cluster's
 *  controls fold into its `…`. The phone row is under the shell corners, so the row is the whole
 *  width, and a third of it ("A plan for …" at 390 px) left a chat's title unread while four icons
 *  beside it stayed: on a phone the page's name is what the row is for (the UI review's F10). */
export const PHONE_TITLE_SHARE = 0.6

/** A view switch folded to its pill at the compact widths: `TOUCH_TARGET`'s 44 px box. */
const FOLDED_PILL = 44

/** The `…` trigger's box: `TOUCH_TARGET`'s 44 px below the large breakpoint (`compact`), the kit's
 *  40 px above it. The row counts it at this box and its gap; it took 40 px and a 4 px gap at every
 *  width, so a 44 px `…` and its 8 px gap overran the room the row had left for it by 8 px. */
export const overflowTriggerBox = (compact: boolean): number => (compact ? 44 : 40)

/** Below the large breakpoint, where `TOUCH_TARGET`'s `max-lg:` box applies (Tailwind's `lg`, 64rem). */
const compactNow = (): boolean =>
  typeof window !== 'undefined' && typeof window.matchMedia === 'function' && window.matchMedia('(max-width: 1023.98px)').matches

/** What the title slot is ACTUALLY owed: nothing when it holds no visible content; otherwise
 *  what it cannot shed (`minWidth`) plus the title's floor, never more than its natural width —
 *  and when the cluster's own floor (`floor`) would not fit beside that, the title yields
 *  (truncates further) so the controls stay usable, down to what the slot cannot shed; a kept part
 *  of the heading yields below that, to `hardWidth`, where the row at its narrowest (`keptFloor`)
 *  cannot fit beside it.
 *
 *  Exported and pure so the arithmetic can be tested. It cannot be exercised through a render:
 *  jsdom reports every box as 0, so the whole width computation collapses to zeros there and a
 *  component test would pass against any implementation — which is exactly what happened when
 *  this was first written as a render assertion.
 *
 *  `hasContent` is the load-bearing input. Several headers render `left={undefined}` (`#/chat`
 *  on a new chat is one), and an empty flex slot still reports a non-zero `scrollWidth` from
 *  its own padding/gap — so keying on width alone would keep reserving for a title that does
 *  not exist. Measured cost of that phantom reserve at 390px: the rail capped at 58px for 88px
 *  of mode pills, and the permission-mode pill collided with the `…` and became unclickable.
 *
 *  🔴 `minWidth` IS THE OTHER HALF, AND ITS ABSENCE WAS THE CHAT HEADER'S OVERLAP. The floor used
 *  to be reserved for the WHOLE slot, as if it held only a title. The chat's slot also holds a back
 *  button, the regenerate affordance and — until they moved to `TopBar.below` — its chips, none of
 *  which can shrink. Reserving 96px for a slot that cannot get narrower than 97px let the cluster
 *  claim the rest, and the slot painted under it: measured on `0b487d9c7`, the back button under
 *  the Task pill at 320/390px and the title squeezed to 0px at every width up to 1440. */
export function titleReserveFor(
  { hasContent, naturalWidth, inner, minWidth = 0, hardWidth = minWidth, floor = 0, keptFloor = floor, phone = false }: {
    hasContent: boolean; naturalWidth: number; inner: number
    /** Under `PHONE_MAX`: the slot is owed `PHONE_TITLE_SHARE` of the row, not `titleFloor`'s third. */
    phone?: boolean
    /** The slot's width with everything shrinkable shrunk: what it cannot shed. */
    minWidth?: number
    /** The part of `minWidth` that overlaps the row when squeezed (a control, the slot's own
     *  padding), not a kept part of the heading's text, which the bar clips: `slotWidths`' `hard`. */
    hardWidth?: number
    /** The cluster's narrowest usable width (see `clusterFloor`). */
    floor?: number
    /** The cluster's floor with each member at its narrowest, a view switch folded to its pill
     *  (`foldsTo`). The kept part yields to this one only. */
    keptFloor?: number
  },
): number {
  if (!hasContent) return 0
  const owed = Math.min(naturalWidth, Math.max(minWidth + titleFloor(inner), phone ? Math.round(inner * PHONE_TITLE_SHARE) : 0))
  // A kept part of the heading's text ("› Tasks") clips before a control does: where the row at
  // its narrowest cannot fit beside it, the title yields as far as the row needs, down to what
  // would overlap the row. At 320 px a project's Tasks clipped its view switch by 13 px for it.
  // It yields to the row's narrowest form, not to its floor: that counts a view switch unfolded,
  // which fits by taking the title, and at 390 px the switch unfolded and left the title 12 px.
  const room = inner - GAP_TO_TITLE - keptFloor
  const kept = room >= minWidth ? minWidth : Math.max(hardWidth, room)
  const split = Math.max(Math.min(owed, inner - GAP_TO_TITLE - floor), Math.min(naturalWidth, kept))
  // A whole title before an unfolded view switch: where the whole title fits beside the row at its
  // narrowest (the switch folded to its pill) but not beside its floor, it is reserved whole and the
  // switch folds. With 44 px targets on a phone the Projects list's Show drew three 44 px icons
  // and left "Projects" 58 px of its 77 at 390 px; folded to its pill it leaves the title whole.
  // A title that would not be whole either way yields as above.
  return naturalWidth <= room && naturalWidth <= owed ? Math.max(split, naturalWidth) : split
}

/** The richest tier whose row fits in `avail`. A down-step fires as soon as the current tier no
 *  longer fits; an up-step needs `hyst` of slack, so a row at the exact break width cannot flip
 *  between two tiers on every resize.
 *
 *  Except a step up to a tier no wider than the cluster's `floor`. The overflow row is never
 *  narrower than the floor, so such a tier gives the title nothing back by shedding, and nothing
 *  can flip. Holding it to the slack latched the row: once the title yields to the floor, `avail`
 *  is the floor exactly, so the slack can never come. Measured on All tasks at 390 px: a row that
 *  went to overflow while the page loaded stayed there, its `…` holding New task alone, in the
 *  same width New task itself takes. */
export function pickTier(
  { full, text, icon, avail, cur, dots, floor, hyst }: {
    /** Each tier's natural width. */
    full: number; text: number; icon: number
    avail: number; cur: Tier
    /** The width of a `…` drawn at every tier (a control that always lives in it), else 0. */
    dots: number
    /** The cluster's narrowest usable width (`clusterFloor`). */
    floor: number
    hyst: number
  },
): Tier {
  const fits = (natural: number, target: Tier) => {
    const up = TIER_ORDER.indexOf(target) < TIER_ORDER.indexOf(cur)
    const margin = up && natural + dots > floor ? hyst : 0
    return natural + margin + dots <= avail
  }
  if (fits(full, 'full')) return 'full'
  if (fits(text, 'text')) return 'text'
  if (fits(icon, 'icon')) return 'icon'
  return 'overflow'
}

/** The tier to draw when the one `pickTier` chose cuts the title: the richest plainer tier that
 *  leaves the title whole, if one does, so the cluster spends no label the title pays for.
 *  Home's greeting read "Good morni…" beside New chat and its view switch at full labels, with room
 *  for the whole greeting at icons. It reads only the slot's own width and the tiers' natural
 *  widths, none of which the choice changes, so it cannot flip. The overflow tier is left alone:
 *  it is chosen because no tier fits. */
export function wholeTitleTier(
  { picked, full, text, icon, dots, inner, natural, hasContent }: {
    picked: Tier
    /** Each tier's natural width. */
    full: number; text: number; icon: number
    /** The width of a `…` drawn at every tier, else 0. */
    dots: number
    /** The header's inner width, and the title slot's natural width. */
    inner: number; natural: number; hasContent: boolean
  },
): Tier {
  if (!hasContent || picked === 'overflow') return picked
  const width: Record<Exclude<Tier, 'overflow'>, number> = { full, text, icon }
  const whole = (t: Exclude<Tier, 'overflow'>) => inner - GAP_TO_TITLE - (width[t] + dots) >= natural
  if (whole(picked)) return picked
  for (const t of ['text', 'icon'] as const) {
    if (TIER_ORDER.indexOf(t) > TIER_ORDER.indexOf(picked) && whole(t)) return t
  }
  return picked
}

/** What the `…` costs the row: its box, when a control lives in it and the row is laid out.
 *  Nothing measured is no layout to fit into (a test's document, where every width reads 0), and
 *  there the row is drawn whole and the `…` costs nothing, as it always did. A cluster whose every
 *  control lives in the `…` draws nothing in the probes, so its full probe reads 0 in a laid-out
 *  row too; its own box (`clusterBox`, the `…` itself) says the row is laid out. Counted as
 *  nothing there, the stack test left Needs you's title "Nee…" beside its `…` at 390 px. */
export function overflowCost(
  { inOverflow, fullProbe, clusterBox, dots }: { inOverflow: boolean; fullProbe: number; clusterBox: number; dots: number },
): number {
  return inOverflow && (fullProbe > 0 || clusterBox > 0) ? dots : 0
}

/** The narrowest the cluster can get and keep every control reachable: its never-overflow
 *  controls icon-only, plus the `…` when anything else can fall into it — or the whole ICON tier,
 *  when that is narrower (a cluster of two needs no `…`). */
export function clusterFloor(
  { iconTier, neverOverflow, overflowable, dots }: { iconTier: number; neverOverflow: number; overflowable: boolean; dots: number },
): number {
  return Math.min(iconTier, neverOverflow + (overflowable ? dots : 0))
}

/** Whether a control holds its place in the row at every width: a `neverOverflow` one (it has no
 *  menu-row form), and the primary action, which is the reason the page has a header. At 390 px the
 *  Inbox's Capture a note, notifications' Mark all read and a project's New fell into the `…` while
 *  the filter stayed, and the project's empty state said "use New above" to a header without it.
 *  A primary that always lives in the `…` (`inOverflow`) or has no icon form is not held. Held
 *  controls count in the cluster's floor, so where they cannot fit beside a legible title the row
 *  stacks below the shell corners instead of dropping one. */
export function heldInRow(r: { priority: Priority; canIcon: boolean; neverOverflow?: boolean; inOverflow?: boolean }): boolean {
  return !!r.neverOverflow || (r.priority === 'primary' && r.canIcon && !r.inOverflow)
}

/** Whether the header's row has to move BELOW the shell corners: the band between them cannot
 *  hold, side by side, what the title slot cannot shed plus a legible title, and the cluster's
 *  floor. At 320px that band is 85px and at 390px 155px, and the chat's floor alone is 140px. */
export function stackBelowCorners(
  { band, hasContent, minWidth, naturalWidth, floor }: {
    band: number; hasContent: boolean; minWidth: number; naturalWidth: number; floor: number
  },
): boolean {
  const title = hasContent ? Math.min(naturalWidth, minWidth + TITLE_MIN) + GAP_TO_TITLE : 0
  return title + floor > band
}

/** A slot's narrowest and natural widths, read without either state ever painting.
 *
 *  Forced to zero width, its `scrollWidth` is what would overlap the row if squeezed (`hard`) —
 *  every `shrink-0` control and gap, a truncating title's own padding — while a group that clips
 *  (the knowledge breadcrumb's `overflow-hidden` trail) counts as the zero it degrades to. `min`
 *  adds the kept parts of the heading, which the bar clips. At `max-content` it is what the slot
 *  would like, and a child with a box says whether it holds anything at all. Both reads happen in
 *  one synchronous block and the inline style is put back before the browser can render, so
 *  neither state is ever seen, and the ResizeObserver never observes a size it did not end on. */
export function slotWidths(slot: HTMLElement): { min: number; hard: number; natural: number; hasContent: boolean } {
  const { width, flex, maxWidth } = slot.style
  slot.style.flex = '0 0 auto'
  slot.style.maxWidth = 'none'
  slot.style.width = '0px'
  // A part of the title marked as one it cannot shed (`data-title-keep`: a breadcrumb's
  // "› Tasks") counts too. The bar clips every `[data-type]` descendant (`TopBar`'s
  // truncation), so a `shrink-0` part inside the heading added nothing to the slot's shrunk
  // width, and the row took its room: at 390 px a project's Tasks read a lone "›". What the
  // heading clips is added, not compared: the slot's own width holds the heading's clipped box
  // and none of what overflows it. That overflow is the kept part with the gap before it, so the
  // gap is counted too. A heading that does not clip has its overflow in the slot's width already.
  const hard = slot.scrollWidth
  const clipping = new Set<HTMLElement>()
  for (const el of slot.querySelectorAll<HTMLElement>('[data-title-keep]')) {
    const heading = el.parentElement?.closest<HTMLElement>('[data-type]')
    if (heading && slot.contains(heading) && getComputedStyle(heading).overflowX !== 'visible') clipping.add(heading)
  }
  const kept = [...clipping].reduce((w, el) => w + Math.max(0, el.scrollWidth - el.clientWidth), 0)
  const min = hard + kept
  slot.style.width = 'max-content'
  const natural = slot.scrollWidth
  const hasContent = Array.from(slot.children).some((c) => {
    const r = c.getBoundingClientRect()
    return r.width > 2 && r.height > 2
  })
  slot.style.width = width
  slot.style.flex = flex
  slot.style.maxWidth = maxWidth
  return { min, hard, natural, hasContent }
}

/** The rail's hard ceiling: the inner box minus the `…` slot minus whatever the title is owed.
 *  Keeping this in one place is what stops the two halves of the width split from disagreeing —
 *  the availability math and the ceiling were computing the title's share differently, and the
 *  ceiling's blanket floor is what starved the controls on a title-less header. */
export function railCeiling(
  { inner, dots, title }: { inner: number; dots: number; title: number },
): number {
  return Math.max(0, inner - dots - title)
}

export function HeaderActions({ children, className, overflowClassName, overflowWidth, overflowPhoneSheet }: {
  children: ReactNode
  className?: string
  /** Added to the `…` trigger. It has the compact widths' 44 px hit box (`TOUCH_TARGET`) already. */
  overflowClassName?: string
  /** The `…` menu's width, for rows whose hints need more than the default 220 px to sit whole on
   *  one line (the library's, 360). */
  overflowWidth?: number
  /** From 320 to 768 px, open the `…` as a phone sheet (`Popover`'s `phoneSheet`), its rows 44 px
   *  and its group breaks kept. Off by default. */
  overflowPhoneSheet?: boolean
}) {
  const outerRef = useRef<HTMLDivElement>(null)
  // Offscreen probe rows, one per non-overflow tier — their scrollWidth is the
  // cluster's natural width at that density.
  const probeFull = useRef<HTMLDivElement>(null)
  const probeText = useRef<HTMLDivElement>(null)
  const probeIcon = useRef<HTMLDivElement>(null)

  const [tier, setTier] = useState<Tier>('full')
  const [visibleIds, setVisibleIds] = useState<Set<number> | null>(null)

  // The probes are measurement-only chrome: aria-hidden alone still leaves
  // their real <button> children in the tab order (axe: aria-hidden-focus —
  // a keyboard user could focus an invisible control). `inert` removes the
  // whole subtree from focus/AT without affecting layout, so scrollWidth
  // stays truthful. Imperative because React 18 has no boolean `inert` prop.
  useEffect(() => {
    for (const p of [probeFull, probeText, probeIcon]) p.current?.setAttribute('inert', '')
  }, [])
  // Width cap for the rare over-full row: the TopBar right slot is `shrink-0`, so without
  // a cap the rail grows PAST the header's content box (under the floating shell corner)
  // when even the always-visible controls + `…` don't fit. null = fits (no cap, right-
  // aligned). When set (= measured `avail`), the rail fills it and scrolls; the sticky `…`
  // stays pinned in-box.
  const [maxW, setMaxW] = useState<number | null>(null)

  // Child registry: id → descriptor, in DOM/registration order. Kept in a ref (the
  // container reads it during measurement) + a version counter to re-measure when
  // the child set changes.
  const regs = useRef<Map<number, ChildReg>>(new Map())
  // Each member's place in the row, by id, as the last measure read it from the probes' marks.
  const domOrderRef = useRef<Map<number, number>>(new Map())
  const [domOrder, setDomOrder] = useState<Map<number, number>>(domOrderRef.current)
  const [regVersion, setRegVersion] = useState(0)
  const register = useCallback((r: ChildReg) => { regs.current.set(r.id, r); setRegVersion((v) => v + 1) }, [])
  const unregister = useCallback((id: number) => { regs.current.delete(id); setRegVersion((v) => v + 1) }, [])

  const tierRef = useRef<Tier>(tier)
  tierRef.current = tier
  // The bar's "put your row below the corners" switch (`TopBar`) — null outside a TopBar.
  const stackBelow = useStackBelowCorners()
  // A phone's title keeps most of its row (`PHONE_TITLE_SHARE`); read in the measure, which reruns when it flips.
  const phone = useNarrowerThan(PHONE_MAX)
  const phoneRef = useRef(phone)
  phoneRef.current = phone
  const stackRef = useRef(stackBelow)
  stackRef.current = stackBelow
  // A cluster that leaves takes its reason to stack with it.
  useEffect(() => () => stackRef.current?.(false), [])

  useLayoutEffect(() => {
    const outer = outerRef.current
    if (!outer) return
    // Hysteresis: require a small margin BEYOND a threshold before stepping back UP
    // to a richer tier, so a control hovering at the exact break width can't flip-
    // flop every RO tick. Only applied when moving up (down-steps are immediate to
    // avoid clipping).
    const HYST = 8
    const GAP = 8

    // Available width = the header's inner CONTENT box (its width minus the shell-corner
    // padding it reserves on both ends) MINUS the title's reserve — NOT the cluster's own
    // (content-collapsed) width. Measuring our own box would latch overflow: shedding
    // shrinks the box → re-measures as "no room" → never recovers.
    // The header's inner CONTENT box — its width minus the padding it reserves to clear
    // the floating shell corners. This is the hard ceiling for anything in the row: grow
    // past it and you are under the corner chrome, which swallows clicks.
    const innerBox = (header: HTMLElement): number => {
      const cs = getComputedStyle(header)
      return header.clientWidth - (parseFloat(cs.paddingLeft) || 0) - (parseFloat(cs.paddingRight) || 0)
    }
    // The band BETWEEN the corners, from the bar's probe — the row's width when it is not
    // stacked, whether or not it is right now, so the stacking decision never reads its own
    // result. A header that is not a TopBar has no band and never stacks.
    const bandBox = (header: HTMLElement): number | null => {
      const band = header.querySelector<HTMLElement>(TOP_BAR_BAND)
      if (!band) return null
      const cs = getComputedStyle(band)
      return band.clientWidth - (parseFloat(cs.paddingLeft) || 0) - (parseFloat(cs.paddingRight) || 0)
    }

    const measure = () => {
      // The `…` and its gap, at the box it is drawn at for the width the row has now.
      const DOTS = overflowTriggerBox(compactNow()) + GAP
      const header = outer.closest('header')
      const wFull = probeFull.current?.scrollWidth ?? 0
      const wText = probeText.current?.scrollWidth ?? 0
      const wIcon = probeIcon.current?.scrollWidth ?? 0
      const cur = tierRef.current

      // Per-child icon width: the icon probe's element of that member, found by its mark
      // (`useHeaderChild`), never by the order it registered in. A member re-registers when what
      // it shows changes (a filter's label on each choice), and one mounts later than those beside
      // it, so that order drifts from the row's. A control that always lives in the `…` draws
      // nothing in the probes; it costs the row the `…` instead (`dots`).
      const iconMarks = membersIn(probeIcon.current)
      const iconEl = (id: number) => {
        const name = regs.current.get(id)?.menu.label
        return (name === undefined ? undefined : iconMarks.get(name)?.firstElementChild) as HTMLElement | null | undefined
      }
      // The members' places in the row, read off the full probe's marks.
      const inFull = [...membersIn(probeFull.current).keys()]
      const placed = new Map<number, number>()
      for (const r of regs.current.values()) {
        const at = inFull.indexOf(r.menu.label)
        if (at >= 0) placed.set(r.id, at)
      }
      domOrderRef.current = placed
      setDomOrder((prev) => (samePlaces(prev, placed) ? prev : placed))
      const dots = overflowCost({
        inOverflow: [...regs.current.values()].some((r) => r.inOverflow), fullProbe: wFull, clusterBox: outer.clientWidth, dots: DOTS,
      })
      const iconW = (id: number) => (iconEl(id)?.offsetWidth ?? 40) + GAP
      // Held children (`heldInRow`: a Segmented mode-slider, the primary action) never go into the
      // `…` menu, so their icon-only width is the rail's FLOOR (see the cap below) — and, with the
      // `…`, the narrowest this cluster can ever get.
      let floorW = 0
      let foldedW = 0
      let overflowable = false
      for (const r of regs.current.values()) {
        if (heldInRow(r)) {
          floorW += iconW(r.id)
          foldedW += r.foldsTo === undefined ? iconW(r.id) : Math.min(iconW(r.id), r.foldsTo + GAP)
        } else overflowable = true
      }
      const floor = clusterFloor({ iconTier: wIcon + dots, neverOverflow: floorW, overflowable, dots: DOTS })
      const keptFloor = clusterFloor({ iconTier: wIcon + dots, neverOverflow: foldedW, overflowable, dots: DOTS })

      // The title slot: what it cannot shed, what it would like, and whether it holds anything
      // (an empty slot still reports its own padding) — the one reading both halves of the width
      // split below use, so they cannot disagree about what the title is owed.
      const left = header?.querySelector<HTMLElement>('[data-header-left]')
      const slot = left ? slotWidths(left) : { min: 0, hard: 0, natural: 0, hasContent: false }
      const band = header ? bandBox(header) : null
      if (band !== null) {
        stackRef.current?.(stackBelowCorners({
          band, hasContent: slot.hasContent, minWidth: slot.min, naturalWidth: slot.natural, floor,
        }))
      }
      const inner = header ? innerBox(header) : outer.clientWidth
      const reserve = header
        ? titleReserveFor({ hasContent: slot.hasContent, naturalWidth: slot.natural, minWidth: slot.min, hardWidth: slot.hard, inner, floor, keptFloor, phone: phoneRef.current })
        : 0
      // The title needs its reserve; give the cluster the rest. On narrow headers the floor
      // shrinks so the cluster keeps usable width.
      const avail = header ? Math.max(0, inner - reserve - GAP_TO_TITLE) : outer.clientWidth

      const picked = pickTier({ full: wFull, text: wText, icon: wIcon, avail, cur, dots, floor, hyst: HYST })
      const next = header
        ? wholeTitleTier({ picked, full: wFull, text: wText, icon: wIcon, dots, inner, natural: slot.natural, hasContent: slot.hasContent })
        : picked

      if (next !== 'overflow') {
        if (next !== cur) setTier(next)
        setVisibleIds((prev) => (prev === null ? prev : null))
        setMaxW((prev) => (prev === null ? prev : null)) // fits → no cap, right-align to content
        return
      }

      // OVERFLOW: greedy fill by priority. Reserve a slot for the `…` trigger, then
      // walk children (primary → default → low; ties keep DOM order) adding each
      // one's icon width until the next won't fit. The rest become menu rows.
      const ordered = inRowOrder([...regs.current.values()], domOrderRef.current)
        .map((r, domOrder) => ({ r, domOrder }))
        .sort((a, b) => PRIORITY_RANK[a.r.priority] - PRIORITY_RANK[b.r.priority] || a.domOrder - b.domOrder)
      const keep = new Set<number>()
      // Held children always stay visible: their icon-only width (`floorW`, totalled above) is
      // reserved up front.
      let used = DOTS + floorW
      for (const r of regs.current.values()) {
        if (heldInRow(r)) keep.add(r.id)
      }
      for (const { r } of ordered) {
        if (keep.has(r.id) || r.inOverflow) continue
        // A control that can't go icon-only can't be a bare visible item in overflow
        // — it always lives in the menu.
        if (!r.canIcon) continue
        const w = iconW(r.id)
        if (used + w <= avail) { used += w; keep.add(r.id) }
      }
      if (cur !== 'overflow') setTier('overflow')
      setVisibleIds((prev) => (sameSet(prev, keep) ? prev : keep))
      // Cap the SCROLL RAIL only when the kept controls + `…` truly exceed the space.
      // The `…` now lives OUTSIDE the rail (a flex sibling), so reserve its width here:
      // cap the rail at `avail - DOTS` so the rail + the `…` beside it together fit in
      // `avail` and the `…` stays in-box (never pushed under the shell corner). The rail
      // then fills its cap and scrolls its controls horizontally beneath the fixed `…`.
      // FLOOR the cap at the `neverOverflow` children's own total width, because capping
      // below it cannot help: those controls can't move into the `…` menu, so a too-small
      // cap only CLIPS them — and scrolling is no escape here, since scrollbars are hidden
      // app-wide by owner tenet, making a clipped control read as absent. Measured at
      // 390px: #/chat carries two mode pills (40px each = 88px) in a rail capped to 42px,
      // so the permission-mode pill was unreachable.
      //
      // But the floor is itself bounded by the header's inner box: letting the rail grow
      // past it pushes the `…` trigger under the floating shell corner, which INTERCEPTS
      // the click (verified — Playwright times out on it, while a programmatic .click()
      // still works, so a geometry-only check misses this).
      //
      // The ceiling must ALSO leave the title its floor. `availableWidth()` already promises
      // the title `titleFloor(inner)` px, but the ceiling was computed from the raw inner box
      // and so could overrule that promise: on #/prompts a 3-icon strip (108px) plus the `…`
      // (40px) exactly filled the 155px box, leaving the title slot **0px** — the page name
      // vanished rather than truncating. Subtracting the same floor keeps the two halves of
      // this file telling the same story, and the title then truncates inside a slot that is
      // never zero. The row is `justify-end` in a `min-w-0 flex-1` slot, so whatever the rail
      // does not take goes back to the title.
      //
      // Reserve what the title actually NEEDS, not a blanket floor. Using `titleFloor()`
      // unconditionally held 53px back for headers whose left slot is EMPTY (`#/chat` on a
      // new chat renders `left={undefined}`), and 53px was exactly what its two 40px mode
      // pills were short of: the rail capped at 58px for 88px of content, so the
      // permission-mode pill painted out to x=181 and collided with the `…` at x=159 — the
      // `…` is a later sibling, so it won and the pill became unclickable. The reserve is 0
      // when there is no title, which lets the pills have the room.
      const ceiling = railCeiling({ inner, dots: DOTS, title: reserve })
      // The primary draws after the `…`, outside the rail, so the rail's cap leaves its width out.
      let outsideW = 0
      for (const r of regs.current.values()) if (r.trailing && keep.has(r.id)) outsideW += iconW(r.id)
      const cap = used > avail
        ? Math.max(0, Math.min(Math.max(floorW, Math.round(avail - DOTS)), ceiling) - outsideW)
        : null
      setMaxW((prev) => (prev === cap ? prev : cap))
    }

    measure()
    // Observe the HEADER (available width changes when the header/title/sidebar/panel
    // resize), not just our own box — our box is content-sized now and wouldn't fire.
    const ro = new ResizeObserver(measure)
    ro.observe(outer)
    const header = outer.closest('header')
    if (header) ro.observe(header)
    const left = header?.querySelector<HTMLElement>('[data-header-left]')
    if (left) ro.observe(left)
    return () => ro.disconnect()
  }, [regVersion, phone])

  // The live row's trailing slot, after the `…` (`usePlaced`): one target per primary member the
  // row keeps, in the row's order. A target is laid out only for a member the last measure placed:
  // one that mounts late (a cockpit's Commit once git status arrives) draws in place for the one
  // render before the measure, which paints nothing, and its target is then inserted at its place,
  // so none of the others' targets moves (a moved one took its button, and its focus, with it). A
  // primary in the `…` has no target, so it leaves no empty one, and no gap, after the `…`.
  const trailingIds = useMemo(
    () => inRowOrder([...regs.current.values()].filter((r) => r.trailing && domOrder.has(r.id) && !r.inOverflow
      && (tier !== 'overflow' || visibleIds === null || visibleIds.has(r.id))), domOrder).map((r) => r.id),
    [regVersion, domOrder, tier, visibleIds])
  const [slots, setSlots] = useState<Map<number, HTMLElement>>(() => new Map())
  const slotRefs = useRef(new Map<number, (el: HTMLElement | null) => void>())
  const slotRef = (id: number) => {
    let set = slotRefs.current.get(id)
    if (!set) {
      set = (el) => setSlots((prev) => {
        if (el ? prev.get(id) === el : !prev.has(id)) return prev
        const next = new Map(prev)
        if (el) next.set(id, el)
        else next.delete(id)
        return next
      })
      slotRefs.current.set(id, set)
    }
    return set
  }
  const trailing = useCallback((id: number) => slots.get(id) ?? null, [slots])
  const ctx = useMemo<ClusterCtx>(() => ({ tier, visibleIds, register, unregister, trailing }), [tier, visibleIds, register, unregister, trailing])

  // The overflow menu's actions = children NOT kept visible (in overflow), lowest
  // priority first (they collapsed first, so read top-to-bottom low→high feels off —
  // keep DOM order for predictability, which mirrors the row's left→right order).
  //
  // A control that always lives in the `…` (`inOverflow`) is in it at every tier, so the `…` is on
  // the row whenever one is registered; in OVERFLOW the controls the row shed join it.
  const overflowActions = useMemo(() => {
    const shed = (r: ChildReg) => r.inOverflow || (tier === 'overflow' && (!visibleIds || !visibleIds.has(r.id)))
    return inRowOrder([...regs.current.values()], domOrder).filter(shed).map((r) => ({ id: r.id, ...r.menu }))
  }, [tier, visibleIds, regVersion, domOrder])

  return (
    <Cluster.Provider value={ctx}>
      <div ref={outerRef} className={cx('relative min-w-0 flex-1 flex items-center justify-end', className)}>
        {/* three offscreen probes — one per tier — measure the cluster's natural
            width at each density. Rendered via the same children so widths are real. */}
        <div ref={probeFull} aria-hidden className="pointer-events-none absolute right-0 top-0 opacity-0 -z-10 flex items-center gap-s whitespace-nowrap">
          <Cluster.Provider value={{ tier: 'full', probe: true, visibleIds: null, register: noop, unregister: noop }}>{children}</Cluster.Provider>
        </div>
        <div ref={probeText} aria-hidden className="pointer-events-none absolute right-0 top-0 opacity-0 -z-10 flex items-center gap-s whitespace-nowrap">
          <Cluster.Provider value={{ tier: 'text', probe: true, visibleIds: null, register: noop, unregister: noop }}>{children}</Cluster.Provider>
        </div>
        <div ref={probeIcon} aria-hidden className="pointer-events-none absolute right-0 top-0 opacity-0 -z-10 flex items-center gap-s whitespace-nowrap">
          <Cluster.Provider value={{ tier: 'icon', probe: true, visibleIds: null, register: noop, unregister: noop }}>{children}</Cluster.Provider>
        </div>
        {/* Live cluster = a scrolling rail for the CONTROLS + the `…` trigger as a
            SIBLING outside that rail. Keeping `…` out of the scroll context is what
            makes it behave: (1) its dropdown (an absolute Popover) is no longer
            clipped by the rail's `overflow` — inside the rail it opened into a 40px-
            tall scrollport and was invisible ("`…` shows but nothing opens"); (2) it
            can't scroll away or slide under the shell corner; (3) the gap between the
            last control and `…` is the flex `gap-s`, identical to every other control
            gap (no bespoke sticky/padding seam). The rail is capped (maxW) only when
            the kept controls truly exceed the space, so it scrolls horizontally
            instead of spilling; the `…` always sits flush at the right, in-box. */}
        <div className="min-w-0 flex items-center gap-s">
          <div className="min-w-0 flex items-center gap-s overflow-x-auto no-scrollbar"
            style={maxW != null ? { maxWidth: maxW } : undefined}>
            {children}
          </div>
          {/* the overflow `…` springs in when the cluster collapses to that tier
              (and out when it re-expands) rather than snapping. It sits OUTSIDE the
              measured scroll row, so animating it can't feed the ResizeObserver. The box
              only fades: its glyph carries the spring (`HeaderOverflow`), so a trigger given
              the compact widths' 44 px hit box is 44 px the moment it appears. Scaled as a
              box, it measured 30.8 px (0.7 of 44) for as long as the spring ran. */}
          <AnimatePresence>
            {overflowActions.length > 0 && (
              <motion.div key="overflow" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={spring.spatialFast}>
                <HeaderOverflow actions={overflowActions} className={overflowClassName} width={overflowWidth} phoneSheet={overflowPhoneSheet} />
              </motion.div>
            )}
          </AnimatePresence>
          {/* The page's primary actions, after the `…`: the row's last controls (`usePlaced`), each
              in a target of its own, in the row's order. */}
          <div data-header-trailing className={trailingIds.length ? 'flex items-center gap-s' : 'hidden'}>
            {trailingIds.map((id) => <span key={id} ref={slotRef(id)} className="contents" />)}
          </div>
        </div>
      </div>
    </Cluster.Provider>
  )
}

function noop() {}
function sameSet(a: Set<number> | null, b: Set<number>): boolean {
  if (!a || a.size !== b.size) return false
  for (const x of b) if (!a.has(x)) return false
  return true
}

/** The `…` menu's width, and a `HeaderMenu`'s, unless a page asks for more. */
const OVERFLOW_WIDTH = 220
const MENU_WIDTH = 260

/** Whether a break goes before row *i*: its group differs from the row before it. Never before the
 *  first row, so a menu never opens on a break, and never after the last. Rows that name no group
 *  draw no break between them. */
function breaksBefore(rows: readonly { group?: string }[], i: number): boolean {
  return i > 0 && (rows[i].group ?? '') !== (rows[i - 1].group ?? '')
}

/** A hairline between two groups of a menu's rows. In a `role="menu"` it is that menu's separator
 *  (`announced`); in the role-less `…` it is drawn only, as the rows around it say what they are. A
 *  static separator: not focusable, and the menu's cursor steps over it. */
function MenuBreak({ announced }: { announced: boolean }) {
  return announced
    ? <div role="separator" data-menu-break className="mx-m my-0.5 h-px shrink-0 bg-outline-variant" />
    : <div aria-hidden data-menu-break className="mx-m my-0.5 h-px shrink-0 bg-outline-variant" />
}

/** The internal `…` menu the container owns — the collapsed tail of the cluster. */
export function HeaderOverflow({ actions, className, width = OVERFLOW_WIDTH, phoneSheet = false }: { actions: (OverflowRow & { id: number; rows?: OverflowRow[] })[]; className?: string; width?: number; phoneSheet?: boolean }) {
  return (
    <Popover align="right" width={width} placement="bottom" phoneSheet={phoneSheet}
      trigger={(open, toggle) => (
        <button type="button" onClick={toggle} aria-label="More actions" title="More actions" aria-expanded={open}
          className={cx('inline-flex items-center justify-center size-10 rounded-pill shrink-0 transition-colors', TOUCH_TARGET,
            open ? 'bg-surface-high text-on-surface' : 'text-on-surface-var hover:bg-surface-high hover:text-on-surface', className)}>
          {/* The entrance spring, on the glyph: the trigger has no fill at rest, so it reads as the
              box's spring did, and the box keeps its size. */}
          <motion.span className="inline-flex" initial={{ scale: 0.7 }} animate={{ scale: 1 }} exit={{ scale: 0.7 }} transition={spring.spatialFast}>
            <MoreHorizontal size={20} />
          </motion.span>
        </button>
      )}>
      {(close) => (
        <div className="flex flex-col gap-0.5">
          {actions.map((a, i) => [
            // A break where the group changes; in this role-less popover it is drawn, not announced.
            breaksBefore(actions, i) ? <MenuBreak key={`break-${a.id}`} announced={false} /> : null,
            a.rows ? (
            // A control with a menu of its own lists its rows here, under its name as a heading,
            // since a row cannot open a second menu. The group carries the name for a screen reader.
            <div key={a.id} role="group" aria-label={a.label} className="flex flex-col gap-0.5">
              <div aria-hidden data-type="caption" className="px-m pb-0.5 pt-1.5 uppercase tracking-wide text-on-surface-low">{a.label}</div>
              {a.rows.map((r, j) => <OverflowItem key={j} row={r} close={close} />)}
            </div>
            ) : <OverflowItem key={a.id} row={a} close={close} />,
          ])}
        </div>
      )}
    </Popover>
  )
}

/** One row of the `…` menu. A row that cannot act stays, dimmed, and leaves the menu open when
 *  chosen, so its action is not lost. One whose control gives a reason (`disabledReason`) says it
 *  under its name, the whole reason in its tooltip. */
function OverflowItem({ row: a, close }: { row: OverflowRow; close: () => void }) {
  return (
    <div className={a.danger ? '[&_button]:text-danger' : ''}>
      <MenuRow icon={a.icon ? <a.icon size={16} /> : undefined} label={a.label} hint={a.hint}
        nameIsLabel={(a.disabled && !!a.hint) || a.checked !== undefined} title={a.disabled ? a.hint : undefined}
        disabled={a.disabled} pressed={a.checked} onClick={() => { if (a.disabled) return; a.onSelect?.(); close() }} />
    </div>
  )
}

type Variant = 'primary' | 'secondary' | 'ghost' | 'danger'
// The two solid tiers draw their focus ring in the ink, as Button's do: the global ring is coral,
// the fill's own colour on `primary` and all but the same red on `danger`. Rail:
// `design/solidButtonFocusRing.test.ts`.
const variants: Record<Variant, string> = {
  primary: 'bg-primary text-on-primary hover:bg-primary-emphasis active:bg-primary-emphasis focus-visible:outline-on-surface',
  secondary: 'bg-surface-high text-on-surface hover:bg-surface-highest active:bg-surface-highest',
  ghost: 'bg-transparent text-on-surface hover:bg-surface-high active:bg-surface-high',
  // `text-on-danger`, not `text-white` — same as Button's danger variant. Hardcoding white
  // pinned one ink across both themes, and the two themes need OPPOSITE inks: dark's danger is
  // a light red (#ff8179) where white is 2.42:1, light's is a deep red (#a62621) where white is
  // 7.19:1. This was the only site that bypassed the token, and the only one that failed.
  danger: 'bg-danger text-on-danger hover:opacity-90 active:opacity-90 focus-visible:outline-on-surface',
}

/** One responsive header control. Declares an `icon` + `label` (+ optional
 *  `priority`/`danger`); the cluster renders it at the chosen tier (icon+label →
 *  label → icon-only) OR — when the row overflows and this control's priority lost
 *  the greedy fill — as a row in the container's `…` menu (nothing is rendered here
 *  in that case; the container draws the menu row from this control's declaration). */
export function HeaderControl({
  icon: Icon, label, onClick, variant = 'ghost', active, ariaExpanded, disabled, disabledReason, danger,
  priority = 'default', hint, title, className, inOverflow, group, keep, asSwitch = false,
}: {
  icon?: LucideIcon
  label: string
  /** The tooltip, when a control says more than its label ("Pause — stops the step in flight").
   *  Defaults to the label. The accessible name stays the label either way. */
  title?: string
  onClick?: () => void
  variant?: Variant
  active?: boolean
  /** This control shows/hides an adjacent region — announces `aria-expanded`.
   *
   *  Same pair, and the same rule, as `SquareIconButton`'s `on`/`ariaExpanded`: passing this
   *  SUPPRESSES `aria-pressed`, because a control claiming both states claims one of them wrongly.
   *  `active` is for an on/off SETTING; this is for a disclosure. The distinction is not cosmetic —
   *  a screen-reader user told "pressed" looks for a mode that changed, and told "expanded" looks
   *  for content that appeared. */
  ariaExpanded?: boolean
  disabled?: boolean
  /** Why the control is unavailable. Given one, a disabled control stays REACHABLE and says so —
   *  `aria-disabled` with the reason in `title`, `Button`'s rule (`disabledReason.test.tsx`) —
   *  instead of dropping out of the tab order with a tooltip no pointer can reach. In the `…` menu
   *  the reason is the row's hint. */
  disabledReason?: string
  danger?: boolean
  priority?: Priority
  /** Secondary line shown on the `…`-menu row (not in the button). */
  hint?: string
  className?: string
  /** Always a row of the `…` menu, at every tier, never a button on the row. */
  inOverflow?: boolean
  /** Its row's group in the `…` (`OverflowRow`'s `group`): a break is drawn where the group changes. */
  group?: string
  /** `row`: never shed into the `…`, at any tier. It keeps its place, draws icon-only at the ICON and
   *  OVERFLOW tiers, and counts in the cluster's floor, as a `HeaderFilter` does. */
  keep?: 'row'
  /** A control that turns a setting on and off (the library's "Power user view"): from 769 px it
   *  draws a decorative switch from `active` inside its pill (icon, label and switch; icon and switch
   *  at the ICON tier); at 768 px and below its icon alone in a 44 px box, filled while on. It always
   *  announces `aria-pressed` and keeps its name; under forced colours its on state is outlined. As
   *  an `inOverflow` row it is one toggle row (`OverflowRow`'s `checked`). */
  asSwitch?: boolean
}) {
  const phone = useIsMobile()
  // Reachable-but-unavailable only when there is a reason to announce; otherwise stay native.
  const softOff = !!disabled && !!disabledReason
  // The page's primary action, drawn after the `…`: a `variant="primary"` control, or one that
  // holds the row by `priority="primary"` and opens no region (the rail's rule, `isThePrimary`).
  const primary = isThePrimary(variant, priority, ariaExpanded)
  const { visible, tier, mark, id } = useHeaderChild({
    priority,
    canIcon: !!Icon,
    inOverflow,
    trailing: primary,
    neverOverflow: keep === 'row' || undefined,
    menu: { label, icon: Icon, hint: softOff ? disabledReason : hint, danger, disabled, onSelect: disabled ? undefined : onClick, group, ...(asSwitch ? { checked: !!active } : {}) },
  })
  const placed = usePlaced(primary, mark, id)
  if (!visible) return mark(null) // container is showing this as a `…`-menu row
  // Rendering per tier:
  //  • FULL  → icon + label
  //  • TEXT  → icon + label if it HAS an icon (an icon'd control shouldn't drop its
  //            icon just to keep a redundant label); label-only for a control with no
  //            icon. TEXT exists to shave label-less buttons; icon'd controls treat it
  //            as FULL so the whole cluster degrades icon+label → icon-only uniformly.
  //  • ICON / OVERFLOW(kept) → icon-only (label → tooltip + aria); a label-only
  //            control can't reach here (canIcon=false → it lives in the … menu).
  const iconOnly = ((tier === 'icon' || tier === 'overflow') && !!Icon) || (asSwitch && phone && !!Icon)
  const showLabel = !iconOnly
  const showIcon = !!Icon // icon shows in full/text/icon (never dropped while visible)
  const eff: Variant = danger ? 'danger' : variant
  return placed(
    <button
      type="button" onClick={disabled ? undefined : onClick}
      disabled={softOff ? undefined : disabled}
      aria-disabled={softOff || undefined}
      title={softOff ? [title ?? label, disabledReason].join(' — ') : (title ?? label)}
      aria-label={iconOnly ? label : undefined}
      // 🔴 `active` DECIDED A COLOUR AND NOTHING ELSE. 14 call sites across 7 files pass it — the chat
      // Activity/History panels, the code cockpit's terminal, the files explorer, inbox settings, the
      // knowledge detail rail — and every one rendered an identical accessible node whether the panel it
      // controls was open or shut. `Button.ariaPressed` already carries this contract in its own doc: "a
      // button acting as a SELECTED/UNSELECTED choice must announce that state, or a screen-reader user
      // hears an identical label for the row they are on and the row they are not." `undefined` when
      // `active` is not passed, so a plain header action gains no misleading state.
      aria-pressed={ariaExpanded === undefined ? active : undefined}
      aria-expanded={ariaExpanded}
      data-type="label-s"
      className={cx(
        'inline-flex items-center justify-center gap-1.5 rounded-pill select-none shrink-0',
        'transition-colors duration-(--duration-short) disabled:opacity-40 disabled:pointer-events-none',
        // Same dim as the native attribute, without swallowing the hover that shows the reason.
        'aria-disabled:opacity-40 aria-disabled:cursor-not-allowed',
        asSwitch && phone ? 'size-11' : iconOnly ? (asSwitch ? 'h-10 gap-s px-s' : 'size-10') : 'h-10 px-l',
        // Every header control is a 44 px target below the large breakpoint, its 40 px box above it.
        TOUCH_TARGET,
        asSwitch ? (active && phone ? 'bg-primary-container text-on-primary-container' : variants.ghost) : active ? variants.secondary : variants[eff],
        asSwitch && active ? CURRENT_OUTLINE : '',
        className,
      )}
      style={fvs(470)}
    >
      {showIcon && <Icon size={16} />}
      {showLabel && <span className="whitespace-nowrap">{label}</span>}
      {asSwitch && !phone && <Toggle on={!!active} decorative size="sm" />}
    </button>
  )
}

/** A header control that opens a short menu of actions: a thread's Share, holding Copy chat link
 *  and its "Continue on <channel>" hand-offs. It takes the cluster's ladder like `HeaderControl`
 *  (icon and label, icon only), and when the row sheds it into the `…`, its rows go there under
 *  their own names, since a menu row cannot open a second menu.
 *
 *  The menu is a `role="menu"` of `menuitem`s with the shared cursor: it opens with focus on its
 *  first row, the arrows move, Enter picks, and Escape or Tab closes it with focus back on the
 *  control. Portaled, so the page body cannot paint over it. */
export function HeaderMenu({ icon: Icon, label, items, priority = 'default', variant = 'ghost', title, disabled, className, width = MENU_WIDTH, phoneSheet = false }: {
  icon: LucideIcon
  label: string
  /** The rows. A `group` on each draws a break where the group changes, never at the top or foot. */
  items: HeaderMenuItem[]
  priority?: Priority
  /** As HeaderControl's: `primary` where the menu is the page's primary action (a project's New). */
  variant?: Variant
  /** The tooltip, when the control says more than its label. Defaults to the label. */
  title?: string
  /** Unavailable for now (the Inbox's Digest while one is being written): the trigger, and its rows
   *  in the `…`. */
  disabled?: boolean
  /** Added to the trigger, as `HeaderControl`'s. Every trigger has the compact widths' 44 px box
   *  (`TOUCH_TARGET`) already. */
  className?: string
  /** The open menu's width, for hints that need more than the default 260 px to sit whole on one
   *  line (the library's Add, 384). */
  width?: number
  /** From 320 to 768 px, open as a phone sheet (`Popover`'s `phoneSheet`), its rows 44 px and its
   *  breaks kept. Off by default. */
  phoneSheet?: boolean
}) {
  const primary = isThePrimary(variant, priority)
  const { visible, tier, mark, id } = useHeaderChild({
    priority,
    canIcon: true,
    trailing: primary,
    menu: { label, icon: Icon, disabled, rows: disabled ? items.map((it) => ({ ...it, disabled: true })) : items },
  })
  const placed = usePlaced(primary, mark, id)
  if (!visible) return mark(null)
  const iconOnly = tier === 'icon' || tier === 'overflow'
  return placed(
    <Popover portal placement="bottom" align="right" width={width} phoneSheet={phoneSheet}
      trigger={(open, toggle) => (
        <button type="button" onClick={toggle} aria-haspopup="menu" aria-expanded={open} disabled={disabled}
          title={title ?? label} aria-label={iconOnly ? label : undefined}
          data-type="label-s"
          className={cx(
            'inline-flex items-center justify-center gap-1.5 rounded-pill select-none shrink-0',
            'transition-colors duration-(--duration-short) disabled:opacity-40 disabled:pointer-events-none',
            iconOnly ? 'size-10' : 'h-10 px-l',
            TOUCH_TARGET,
            open && variant === 'ghost' ? variants.secondary : variants[variant],
            className,
          )}
          style={fvs(470)}>
          <Icon size={16} />
          {!iconOnly && <span className="whitespace-nowrap">{label}</span>}
          {/* It opens a menu, which a plain control does not: the chevron says so. */}
          {!iconOnly && <ChevronDown size={12} aria-hidden className="-ml-0.5 shrink-0 opacity-70" />}
        </button>
      )}>
      {(close) => <HeaderMenuRows label={label} items={items} close={close} />}
    </Popover>
  )
}

/** One row of a `HeaderMenu`. */
export interface HeaderMenuItem {
  label: string; icon?: LucideIcon; hint?: string; onSelect: () => void
  /** The row's group: a break is drawn between two rows whose group differs. */
  group?: string
}

/** `HeaderMenu`'s open menu: its rows, with the shared keyboard cursor, and a separator where the
 *  rows' group changes. */
function HeaderMenuRows({ label, items, close }: {
  label: string
  items: HeaderMenuItem[]
  close: () => void
}) {
  const ref = useRef<HTMLDivElement>(null)
  const { move, restoreFocus, tabIndexFor } = useMenuCursor({ containerRef: ref, count: items.length, openKey: 'open' })
  const dismiss = () => { close(); restoreFocus() }
  return (
    <div ref={ref} role="menu" aria-label={label} className="flex flex-col gap-0.5"
      onKeyDown={(e) => { menuCursorKeydown(e.nativeEvent, { move, dismiss }) }}>
      {items.map((it, i) => [
        breaksBefore(items, i) ? <MenuBreak key={`break-${it.label}`} announced /> : null,
        <MenuRow key={it.label} role="menuitem" tabIndex={tabIndexFor(i)} icon={it.icon ? <it.icon size={16} /> : undefined}
          label={it.label} hint={it.hint} onClick={() => { close(); it.onSelect() }} />,
      ])}
    </div>
  )
}

/** A header control that opens a panel of its own, too rich for a row of the `…` (Artifacts'
 *  Deployed: each served page with its link, and Open and Tear down beside it). It takes the
 *  cluster's ladder like `HeaderMenu` (icon and label, icon only) and is measured with the row, but
 *  it never sheds into the `…`, since a menu row cannot open it, as `HeaderFilter` does not. */
export function HeaderPopover({ icon: Icon, label, title, width = 320, children }: {
  icon: LucideIcon
  label: string
  /** The tooltip, when the control says more than its label. Defaults to the label. */
  title?: string
  /** The panel's width in px. */
  width?: number
  children: (close: () => void) => ReactNode
}) {
  const { tier, mark } = useHeaderChild({ priority: 'low', canIcon: true, neverOverflow: true, menu: { label, icon: Icon } })
  const iconOnly = tier === 'icon' || tier === 'overflow'
  return mark(
    <Popover portal placement="bottom" align="right" width={width}
      trigger={(open, toggle) => (
        <button type="button" onClick={toggle} aria-haspopup="dialog" aria-expanded={open}
          title={title ?? label} aria-label={iconOnly ? label : undefined}
          data-type="label-s"
          className={cx(
            'inline-flex items-center justify-center gap-1.5 rounded-pill select-none shrink-0',
            'transition-colors duration-(--duration-short)',
            iconOnly ? 'size-10' : 'h-10 px-l',
            TOUCH_TARGET,
            open ? variants.secondary : variants.ghost,
          )}
          style={fvs(470)}>
          <Icon size={16} />
          {!iconOnly && <span className="whitespace-nowrap">{label}</span>}
        </button>
      )}>
      {children}
    </Popover>
  )
}

/** A `Segmented` that lives in the header cluster and degrades with it. Per the
 *  resolved model, EVERY option carries an icon + a label, so the control degrades
 *  uniformly: icon + label at FULL, icon-only at TEXT/ICON/OVERFLOW (the active
 *  segment stays highlighted, so the current value is always visible). It never
 *  drops into the `…` menu (a mode-slider has no single-row form) — it participates
 *  in the tier decision and stays visible, going icon-only when tight. Options MUST
 *  supply `icon` (dev-guard in place); label-only options can't reach the icon tier.
 *
 *  ICON-ONLY IS NOT THE LAST RUNG. A 4-option strip is still ~142px icon-only, and a
 *  phone header's whole content box is ~155px — so on a narrow screen the cluster ran
 *  out of ladder: `neverOverflow` kept the strip visible, the rail capped itself below
 *  the strip's width, and the surplus segments were simply CLIPPED. Measured at 390px
 *  before this was fixed: 6 surfaces lost 1-3 controls each — #/tasks showed 1 of its 4
 *  view buttons (Cards / Board / Graph gone, 2 of them under the `…` trigger),
 *  #/prompts lost System + Snippets, #/chat its permission-mode pill, #/workflows its
 *  Definitions tab. Horizontal scroll was NOT a rescue: scrollbars are hidden app-wide
 *  by owner tenet, so a clipped segment reads as absent.
 *
 *  So pass `collapse="menu"`: below its own fit threshold the strip becomes ONE pill
 *  showing the active option, which opens the full list in a Popover. That is the same
 *  final rung `ArtifactCompare` and `LoopComposer` already use — the canonical form
 *  existed, this wrapper just never offered it. Widening the cap instead cannot work:
 *  even with the title fully yielded the box is 39px short of strip + `…`. */
export function HeaderSegmented({ options, value, onChange, ariaLabel, disabled, markCurrent }: {
  options: SegOption[]
  value: string
  onChange: (k: string) => void
  ariaLabel?: string
  disabled?: boolean
  /** The current option draws the forced-colours outline (`Segmented`'s `markCurrent`): the
   *  library's List or Grid. Unset, the switch is as before. */
  markCurrent?: boolean
}) {
  // Register with the cluster: it's a primary, never-overflow child (always visible;
  // collapses to icon-only rather than into the menu), and it can go icon-only only when every
  // option carries an icon: an option without one would be an empty tab.
  const canIcon = options.every((o) => !!o.icon)
  const { tier, mark } = useHeaderChild({
    priority: 'primary',
    canIcon,
    neverOverflow: true,
    // Folded, an icon switch is its 44 px pill (below); a label switch's pill is its active label.
    foldsTo: canIcon ? FOLDED_PILL : undefined,
    menu: { label: ariaLabel ?? 'Options' }, // unused (neverOverflow) but required by the type
  })
  // The view switch is the row's widest member, so it gives up its labels first: icon-only from
  // the TEXT tier on, while the search narrows and the other controls keep theirs. Measured at
  // 1440 on #/tasks: with its four labels it pushed the row with a search and a filter past the
  // room beside the title, and the whole cluster fell to bare icons with 600 px to spare. A switch
  // without icons keeps its labels and folds to the pill of the active view (`collapse="menu"`).
  // The active segment stays highlighted so the current value is always visible.
  const iconOnly = canIcon && tier !== 'full'
  // Folded to its pill, it takes the compact widths' 44 px hit box, as the header's search and
  // filter do, with the width marked important as `DestinationTabs`' pill has it.
  return mark(<Segmented options={options} value={value} onChange={onChange} ariaLabel={ariaLabel} disabled={disabled} iconOnly={iconOnly} collapse="menu"
    collapsedClassName={`${TOUCH_TARGET} max-lg:min-w-11!`} optionClassName={TOUCH_TARGET} markCurrent={markCurrent} />)
}

/** A header mode control that shows ONLY the current selection, and expands on
 *  hover into the full option list, applied to a
 *  header cluster control. Collapsed it's a single pill (active icon + label, or
 *  icon-only when the cluster is tight, mirroring HeaderControl); hovering (or
 *  keyboard-focusing) expands a floating menu of every option below the trigger,
 *  and picking one applies it and collapses back to the single indicator.
 *
 *  Use for an orthogonal *mode* selector (Chat Task mode / Permission mode) where
 *  the row shouldn't spend width on all N options at rest. It participates in the
 *  responsive cluster exactly like HeaderSegmented (primary, never-overflow: it
 *  always stays visible, going icon-only when tight, never into the `…` menu). */
export function HeaderModePill({ options, value, onChange, ariaLabel, disabled, disabledReason }: {
  options: SegOption[]
  value: string
  onChange: (k: string) => void
  ariaLabel?: string
  disabled?: boolean
  /** Why the pill is unavailable. Given one, a disabled pill stays REACHABLE and says so —
   *  `aria-disabled` with the reason in `title`, `Button`'s rule (`disabledReason.test.tsx`) —
   *  instead of dropping out of the tab order with nothing to say. */
  disabledReason?: string
}) {
  const [open, setOpen] = useState(false)
  const [rect, setRect] = useState<DOMRect | null>(null)
  const wrapRef = useRef<HTMLDivElement>(null)
  const menuRef = useRef<HTMLDivElement>(null)
  // Debounced close so the pointer can cross the trigger→menu gap: leaving either
  // arms a short timer; entering either cancels it. (The portaled menu is NOT a DOM
  // child of the wrapper, so a plain wrapper onMouseLeave would fire on that hop.)
  const closeTimer = useRef<number | undefined>(undefined)
  const { tier, mark } = useHeaderChild({
    priority: 'primary',
    canIcon: true,
    neverOverflow: true,
    menu: { label: ariaLabel ?? 'Options' }, // unused (neverOverflow) but required by the type
  })
  const iconOnly = tier === 'icon' || tier === 'overflow'
  const active = options.find((o) => o.key === value) ?? options[0]
  // The menu declared `role="menu"` with `menuitemradio` options and implemented none of the
  // keyboard model: measured on `#/chat`, focus stayed on the trigger, ArrowDown did nothing, and
  // because the menu is PORTALED it sits last in the document — so Tab skipped straight past it to
  // the next header control with the menu still open. `autoFocus: false` because this popup also
  // opens on HOVER, and a pointer crossing a control must not steal focus; the first Arrow key
  // pulls focus in. The cursor starts on the CHECKED option (APG), not the top.
  const { move, restoreFocus, tabIndexFor } = useMenuCursor({
    containerRef: menuRef,
    count: options.length,
    openKey: open ? 'open' : null,
    initialIndex: Math.max(0, options.findIndex((o) => o.key === value)),
    autoFocus: false,
  })

  const measure = useCallback(() => {
    const el = wrapRef.current
    if (el) setRect(el.getBoundingClientRect())
  }, [])
  // 🪤 Set while focus is being handed BACK to the trigger on dismiss. The wrapper opens on
  // `onFocus` (the hover/keyboard-reveal contract), so restoring focus would re-open the menu the
  // instant Escape or Tab closed it — measured exactly that: `Escape closed: true → false`.
  const suppressFocusOpen = useRef(false)
  const doOpen = useCallback(() => {
    if (disabled || suppressFocusOpen.current) return
    window.clearTimeout(closeTimer.current)
    measure()
    setOpen(true)
  }, [disabled, measure])
  const armClose = useCallback(() => {
    window.clearTimeout(closeTimer.current)
    closeTimer.current = window.setTimeout(() => setOpen(false), 120)
  }, [])
  const closeNow = useCallback(() => { window.clearTimeout(closeTimer.current); setOpen(false) }, [])
  /** Close AND hand focus back to the trigger, with the reopen latch held across the focus event. */
  const dismiss = useCallback(() => {
    suppressFocusOpen.current = true
    closeNow()
    restoreFocus()
    window.setTimeout(() => { suppressFocusOpen.current = false }, 0)
  }, [closeNow, restoreFocus])

  // While open: reposition on scroll/resize (fixed portal must track the trigger),
  // close on Escape + outside pointerdown.
  useEffect(() => {
    if (!open) return
    const onScrollResize = () => measure()
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { dismiss(); return }
      menuCursorKeydown(e, { move, dismiss })
    }
    const onDown = (e: PointerEvent) => {
      const t = e.target as Node
      if (wrapRef.current?.contains(t) || menuRef.current?.contains(t)) return
      closeNow()
    }
    window.addEventListener('scroll', onScrollResize, true)
    window.addEventListener('resize', onScrollResize)
    window.addEventListener('keydown', onKey)
    window.addEventListener('pointerdown', onDown, true)
    return () => {
      window.removeEventListener('scroll', onScrollResize, true)
      window.removeEventListener('resize', onScrollResize)
      window.removeEventListener('keydown', onKey)
      window.removeEventListener('pointerdown', onDown, true)
    }
  }, [open, measure, closeNow, move, dismiss])
  useEffect(() => () => window.clearTimeout(closeTimer.current), [])

  if (!active) return mark(null)
  const ActiveIcon = active.icon
  const label = active.label ?? active.key
  // Reachable-but-unavailable only when there is a reason to announce; otherwise stay native.
  const softOff = !!disabled && !!disabledReason

  return mark(
    <div ref={wrapRef} className="relative shrink-0"
      onMouseEnter={doOpen} onMouseLeave={armClose}
      onFocus={doOpen}
      onBlur={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node)) armClose() }}>
      {/* Collapsed trigger — the current selection. Matches HeaderControl sizing so
          it sits flush beside sibling controls (h-10 pill, or size-10 icon-only). */}
      <button type="button" aria-haspopup="menu" aria-expanded={open} aria-label={`${ariaLabel ?? 'Mode'}: ${label}`}
        title={softOff ? disabledReason : (active.title ?? `${ariaLabel ?? 'Mode'}: ${label}`)}
        aria-disabled={softOff || undefined}
        disabled={softOff ? undefined : disabled}
        onClick={() => { if (disabled) return; if (open) closeNow(); else doOpen() }}
        data-type="label-s"
        className={cx(
          'inline-flex items-center justify-center gap-1.5 rounded-pill select-none shrink-0',
          'transition-colors duration-(--duration-short) disabled:opacity-40 disabled:pointer-events-none',
          // Same dim as the native attribute, without swallowing the hover that shows the reason.
          'aria-disabled:opacity-40 aria-disabled:cursor-not-allowed',
          iconOnly ? 'size-10' : 'h-10 px-l',
          open ? 'bg-surface-highest text-on-surface' : 'bg-surface-high text-on-surface',
          !disabled && !open && 'hover:bg-surface-highest',
        )}
        style={fvs(470)}>
        {ActiveIcon && <ActiveIcon size={16} className="shrink-0" />}
        {!iconOnly && <span className="whitespace-nowrap">{label}</span>}
        {!iconOnly && <ChevronDown size={13} className="shrink-0 -mr-1 text-on-surface-low transition-transform" style={{ transform: open ? 'rotate(180deg)' : 'none' }} />}
      </button>
      {/* Portal to <body> with position:fixed so the menu escapes the header's
          stacking + overflow context (the header row is painted UNDER the page
          body, so an in-flow absolute menu is invisible). Anchored to the
          trigger's rect, right-aligned to the trigger's right edge so it can't
          spill under the shell corner. */}
      {createPortal(
        <AnimatePresence>
          {open && !disabled && rect && (
            <motion.div ref={menuRef}
              variants={overlayEnter} initial="initial" animate="animate" exit="exit"
              style={{ position: 'fixed', top: rect.bottom + 4, right: Math.max(8, window.innerWidth - rect.right), transformOrigin: 'top right' }}
              role="menu" aria-label={ariaLabel}
              className="z-[var(--z-menu)]"
              onMouseEnter={doOpen} onMouseLeave={armClose}>
              {/* Match the canonical menu idiom (Popover/FilterMenu): a rounded-lgi
                  container with rounded-md rows. The inner row radius is smaller than
                  the container's, and the container padding (p-s) frames the rows so
                  the corners nest cleanly (fully-round pill rows don't sit right inside
                  a rounded-rect container). */}
              <div className="flex flex-col gap-0.5 rounded-lgi bg-surface-container p-s min-w-[11rem]" style={{ boxShadow: 'var(--shadow-menu)' }}>
                {options.map((o, i) => {
                  const on = o.key === value
                  const OptIcon = o.icon
                  return (
                    <button key={o.key} type="button" role="menuitemradio" aria-checked={on}
                      tabIndex={tabIndexFor(i)}
                      onClick={() => { onChange(o.key); dismiss() }}
                      title={o.title ?? o.label}
                      data-type="body-s"
                      className="flex items-center gap-s w-full rounded-md px-m h-9 text-left transition-colors"
                      style={on
                        ? withWeight({ background: 'var(--color-primary)', color: 'var(--color-on-primary)' }, 550)
                        : { color: 'var(--color-on-surface)' }}
                      onMouseEnter={(e) => { if (!on) e.currentTarget.style.background = 'var(--color-surface-high)' }}
                      onMouseLeave={(e) => { if (!on) e.currentTarget.style.background = 'transparent' }}>
                      {OptIcon && <OptIcon size={15} className="shrink-0" />}
                      <span className="whitespace-nowrap">{o.label ?? o.key}</span>
                      {on && <Check size={14} className="ml-auto shrink-0" />}
                    </button>
                  )
                })}
              </div>
            </motion.div>
          )}
        </AnimatePresence>,
        document.body,
      )}
    </div>
  )
}
