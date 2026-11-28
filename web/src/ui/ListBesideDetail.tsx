import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from 'react'
import { AnimatePresence, animate, motion, useIsPresent, useMotionValue, usePresence } from 'framer-motion'
import { ArrowLeft, Maximize2, Minimize2, X } from 'lucide-react'
import { spring } from '../design/motion'
import { IconButton } from './IconButton'
import { ScrollFade } from './ScrollFade'
import { TOUCH_TARGET } from './Toggle'
import { useFocusReturn } from './useFocusReturn'
import { useResizablePanel } from './useResizablePanel'

/** The room, in px, from which a list and its panel sit side by side; below it they show one at a
 *  time (`docs/design/information-architecture.md`, "A list beside a detail"). It is the page's own
 *  width, beside the sidebar, not the window's: an expanded sidebar at an 840 px window leaves the
 *  page about 630 px. */
export const BESIDE_FROM = 840

/** The panel's width in px: where it opens until a person resizes it, and the least it takes. */
export const PANEL_WIDTH = { def: 480, min: 320 } as const

/** The least the list keeps beside an open panel, in px (24rem). */
export const LIST_MIN = 384

/** The most a stored width may be. What is drawn is bounded by the room (`LIST_MIN`) as well. */
const PANEL_MAX = 2048

/** The selected item's detail, as the page hands it over. The page keeps the selection in its own
 *  address (`?open=`), so a reload, Back and a copied link open the same detail. */
export interface CapabilityDetail {
  /** The selection; a new id is a new detail, mounted afresh. */
  id: string
  /** What the detail is, as plain text: the pane's name and its heading's tooltip. */
  title: string
  /** The heading as drawn, where the title carries markdown (a `MarkdownLine` of it); `title` by
   *  default. */
  heading?: ReactNode
  icon?: ReactNode
  /** Clears the selection. Close, Escape and the narrow layout's Back all call it. */
  onClose: () => void
  body: ReactNode
  /** A line above the heading in the pane's fixed header (Needs you's tag row). */
  eyebrow?: ReactNode
  /** The detail follows a selection moved in the list (↑↓ with the pane open), so it takes no
   *  focus, whatever `focusOnOpen` says: the focus stays in the list. */
  followsSelection?: boolean
  /** The body is a region of its own, with its own heading and its own way out (a form with Back or
   *  Close), so the pane adds no header row and names no region. Escape still closes it. */
  ownHeader?: boolean
}

/** The opt-ins a page passes for its own panel; a page that passes none gets the plain panel. */
export interface PaneOptions {
  /** The heading is the first thing in the pane's scroller, wrapping in full (no `truncate`, no
   *  native title), rather than a line of the fixed header. */
  headingScrolls?: boolean
  /** Back and Close are 44 px targets below 1024 px (`TOUCH_TARGET`), each with its tip. */
  compactTargets?: boolean
  /** An open takes the focus to the heading at every width (`preventScroll`), not only where the
   *  detail replaces the list; a detail that `followsSelection` does not. */
  focusOnOpen?: boolean
  /** Both scrollers fade at a cut edge (`ScrollFade`): the list from the canvas, the pane from
   *  `surface`. */
  edgeFade?: boolean
  /** The pane's scroller is a size container, so a body's decide bar (`data-decide-bar`) sticks to
   *  its foot only while the pane is 32rem tall or more; with `edgeFade`, the bottom fade lies on
   *  the bar's top edge while it is stuck. */
  decideBar?: boolean
  /** The panel offers Expand, which gives it the page's whole room (the list stays mounted under
   *  it); Collapse or Escape takes it back beside the list. */
  expandable?: boolean
  /** The body fills the pane under its header and scrolls itself (a file's editor), rather than
   *  sitting padded in the pane's scroller. */
  bodyFills?: boolean
}

/** Whether `box` is narrower than `BESIDE_FROM`, and its width. It is read before the first paint
 *  and again whenever the box changes size: the window resizing, or the sidebar beside it
 *  collapsing or expanding. A box with no width (not laid out yet, or hidden while a page loads) has
 *  no room to read, so it keeps the last reading, which starts wide. */
function useNarrowerThanBeside(box: RefObject<HTMLElement | null>): [boolean, number] {
  const [narrow, setNarrow] = useState(false)
  const [room, setRoom] = useState(0)
  useLayoutEffect(() => {
    const el = box.current
    if (!el) return
    const read = () => {
      const width = el.getBoundingClientRect().width
      if (width > 0) { setNarrow(width < BESIDE_FROM); setRoom(width) }
    }
    read()
    if (typeof ResizeObserver !== 'function') return
    const watch = new ResizeObserver(read)
    watch.observe(el)
    return () => watch.disconnect()
  }, [box])
  return [narrow, room]
}

/** A list page: its header, its list, and the selected item's detail in a panel beside the list.
 *
 *  With nothing selected the list takes the whole width. With `BESIDE_FROM` of room or more a
 *  selection slides a panel out from the right edge, and the list takes the rest of the room
 *  beside it. The panel's left edge is a splitter: drag it, step it with the arrow keys (Shift for
 *  bigger steps), Home and End for its least and most, a double click for the default. The width is
 *  kept for the page (`panelKey`) on this device, and drawn narrower where the room cannot hold it
 *  beside `LIST_MIN` of list. Picking another row changes the panel's body only. Closing it slides
 *  it back out. The slide is a transform, so the list beside it lays out once as the panel opens and
 *  once as it leaves, never per frame: over 500 rows a slide by width dropped frames. Reduced motion
 *  opens and closes it at once.
 *
 *  With less room the two show one at a time: the detail in place of the list, and its Back
 *  returns to the list. The list stays mounted under a detail, so its scroll, its search and the
 *  row that opened the detail are where they were when it closes, and the focus goes back to that
 *  row.
 *
 *  The list's controls (its search, filter and secondary actions) are in the header with the one
 *  that adds, so no bar sits over the list. */
export function ListBesideDetail({ header, detail, noun, panelKey, children, ...options }: {
  /** The page's header: its title and every control of the page, the one that adds last. */
  header: ReactNode
  detail: CapabilityDetail | null
  /** What the list holds, plural ("agents"), which names the way back to it. */
  noun: string
  /** The page whose panel width this is (`needs-you`, `agents`): each page keeps its own. */
  panelKey: string
  /** The list. */
  children: ReactNode
} & PaneOptions) {
  const box = useRef<HTMLDivElement>(null)
  const [compact, room] = useNarrowerThanBeside(box)
  const size = useResizablePanel(`list-panel-${panelKey}`, {
    def: PANEL_WIDTH.def, min: PANEL_WIDTH.min, max: PANEL_MAX, side: 'right',
    ceiling: room > 0 ? Math.max(PANEL_WIDTH.min, room - LIST_MIN) : undefined,
  })
  const [expanded, setExpanded] = useState(false)
  const open = detail !== null
  useEffect(() => { if (!open) setExpanded(false) }, [open])
  const full = open && !compact && expanded && options.expandable === true
  // A panel the page opens with (an address that names it) is drawn open; one opened later slides.
  const mounted = useRef(false)
  useEffect(() => { mounted.current = true }, [])
  const target = full ? room : size.fitWidth
  const pane = (d: CapabilityDetail) => (
    <DetailPane key={d.id} detail={d} compact={compact} noun={noun} options={options}
      expanded={full} onExpand={options.expandable ? () => setExpanded((was) => !was) : undefined} />
  )
  return (
    <div ref={box} data-capability-layout className="flex h-full flex-col">
      {header}
      {/* Clips sideways only: the panel slides in past the right edge, and nothing else may spill.
          Down the page it stays open, so the list's last row keeps room under it for its focus ring
          (a clip on both axes cut the Tools grid's rings, e2e/surfaceChecks.ts's CLIPPED_RING). */}
      <div data-list-row className="relative flex min-h-0 flex-1 overflow-x-clip">
        <div data-capability-list hidden={(open && compact) || full} className="@container flex min-w-0 flex-1 flex-col">
          {options.edgeFade
            ? <ScrollFade ground="canvas">{children}</ScrollFade>
            : <div className="min-h-0 flex-1 overflow-y-auto">{children}</div>}
        </div>
        {/* One frame in both layouts, so the detail stays mounted (a reply half typed in it
            included) when the room crosses `BESIDE_FROM`. */}
        <AnimatePresence>
          {detail && (
            <PanelFrame key="panel" width={compact ? room : target} over={compact} slides={mounted.current} edge={full || compact ? null : (
                <div onPointerDown={size.onHandleDown} onKeyDown={size.onHandleKey} onDoubleClick={size.reset}
                  role="separator" aria-orientation="vertical" tabIndex={0}
                  aria-label="Resize panel — arrow keys to resize, double-click to reset"
                  aria-valuenow={Math.round(size.fitWidth)} aria-valuemin={size.min} aria-valuemax={Math.round(size.max)}
                  // Centred on the seam, so its 24 px band (`hit-24-x`) lies half over the list's edge
                  // and half over the panel's padding; nothing between them clips either half.
                  className="group absolute left-0 top-0 bottom-0 z-20 w-1.5 -translate-x-1/2 cursor-ew-resize outline-none hit-24-x">
                  <span className="absolute left-1/2 top-0 bottom-0 w-px -translate-x-1/2 bg-transparent transition-colors group-hover:bg-primary group-focus-visible:w-0.5 group-focus-visible:bg-primary" />
                </div>
              )}>
              {pane(detail)}
            </PanelFrame>
          )}
        </AnimatePresence>
      </div>
    </div>
  )
}

/** The panel's frame beside the list. It takes its width at once, so the list beside it reflows
 *  once as it opens (and once, as it leaves, when it closes); the panel itself slides in from the
 *  page's right edge by a transform, which costs no layout per frame. Once open, a new width (a
 *  drag, the room changing, Expand) is drawn at once. The splitter rides on the panel's left edge.
 *  With less room (`over`) it is a sheet over the list, sliding the same way. */
function PanelFrame({ width, over, slides, edge, children }: { width: number; over: boolean; slides: boolean; edge: ReactNode; children: ReactNode }) {
  const [present, safeToRemove] = usePresence()
  const x = useMotionValue(slides ? width : 0)
  const widthNow = useRef(width)
  widthNow.current = width
  useLayoutEffect(() => {
    if (present) {
      const into = animate(x, 0, spring.spatialDefault)
      return () => into.stop()
    }
    const out = animate(x, widthNow.current, spring.spatialDefault)
    void out.then(() => safeToRemove?.())
    return () => out.stop()
  }, [present]) // eslint-disable-line react-hooks/exhaustive-deps
  return (
    // Sliding out after its close, it is out of reach: no row of it is read or takes the focus.
    // With less room than `BESIDE_FROM` it lies over the list, which comes back under it as it goes.
    <div data-list-panel className={over ? 'absolute inset-0 z-10' : 'relative h-full shrink-0'} style={over ? undefined : { width }}
      aria-hidden={present ? undefined : true} inert={!present}>
      <motion.div data-list-panel-body className={`absolute inset-0 flex flex-col bg-surface ${over ? '' : 'border-l border-outline-variant/40'}`} style={{ x }}>
        {edge}
        {children}
      </motion.div>
    </div>
  )
}

/** The detail's pane: a region named by its title, with Close (or, with less room than
 *  `BESIDE_FROM`, Back to the list), Expand where the page offers it, and the page's body under
 *  it. */
function DetailPane({ detail, compact, noun, options, expanded, onExpand }: {
  detail: CapabilityDetail; compact: boolean; noun: string; options: PaneOptions; expanded: boolean; onExpand?: () => void
}) {
  const titleId = useId()
  const focusReturnRef = useFocusReturn<HTMLElement>()
  const headingRef = useRef<HTMLHeadingElement>(null)
  // A pane sliding out after its close answers no key: Escape there is the list's again.
  const present = useIsPresent()
  // And the focus leaves it as the close starts, back to the row it came from (`useFocusReturn`
  // does the same at the unmount the slide delays), before the frame goes inert under it.
  const opener = useRef(document.activeElement)
  useLayoutEffect(() => {
    const pane = focusReturnRef.current
    const to = opener.current
    if (present || !pane || !pane.contains(document.activeElement)) return
    if (to instanceof HTMLElement && to.isConnected && !pane.contains(to)) to.focus()
  }, [present]) // eslint-disable-line react-hooks/exhaustive-deps
  const live = useRef({ onClose: detail.onClose, expanded, onExpand, present })
  live.current = { onClose: detail.onClose, expanded, onExpand, present }
  // With less room the list leaves the screen as the detail takes its place, and with it the
  // row just chosen. The focus follows the choice to the detail's heading, so it is not left on a row
  // no one can see; a detail opened by an address, with nothing chosen, takes no focus. Back returns
  // it to the row (`useFocusReturn`).
  const chosenFromList = useRef(document.activeElement instanceof HTMLElement && !!document.activeElement.closest('[data-capability-list]'))
  // A page that opts in takes the focus to the heading on every open, at every width: its list's
  // rows hold their own controls, so Tab from the list would cross every later row first. A
  // detail that follows the list's selection (↑↓) leaves the focus in the list.
  const focusOnOpen = options.focusOnOpen === true && detail.followsSelection !== true
  useEffect(() => {
    if (focusOnOpen) headingRef.current?.focus({ preventScroll: true })
    else if (compact && chosenFromList.current) headingRef.current?.focus()
  }, [compact, focusOnOpen])
  // Escape takes an expanded panel back beside the list, and closes one beside it, as it closes a
  // side panel. A control that handles its own Escape (a menu, a dialog) stops it before it reaches
  // the window. In a field, the first Escape only leaves it, and one that ends a composition (an
  // IME) does neither: a reply half typed in the pane is never closed away.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || e.defaultPrevented || e.isComposing || !live.current.present) return
      const at = e.target
      if (at instanceof HTMLElement && (at.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(at.tagName))) {
        at.blur()
        return
      }
      if (live.current.expanded && live.current.onExpand) live.current.onExpand()
      else live.current.onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])
  const target = options.compactTargets ? { className: TOUCH_TARGET } : {}
  const back = `Back to ${noun}`
  const scrolls = options.headingScrolls === true
  const heading = scrolls
    ? <h2 ref={headingRef} id={titleId} tabIndex={-1} data-type="title-l" className="min-w-0 break-words text-on-surface">{detail.heading ?? detail.title}</h2>
    : <h2 ref={headingRef} id={titleId} tabIndex={-1} data-type="title-l" className="min-w-0 flex-1 truncate text-on-surface" title={detail.title}>{detail.heading ?? detail.title}</h2>
  const body = scrolls
    ? <div className="flex flex-col gap-l px-l py-l">{heading}{detail.body}</div>
    : <div className="mx-auto px-l py-l">{detail.body}</div>
  const grow = expanded ? 'Collapse' : 'Expand'
  if (detail.ownHeader) {
    return (
      <div ref={focusReturnRef as RefObject<HTMLDivElement>} className="flex min-h-0 min-w-0 flex-1 flex-col bg-surface">
        <div className="min-h-0 flex-1 overflow-y-auto">{detail.body}</div>
      </div>
    )
  }
  return (
    <section ref={focusReturnRef} role="region" aria-labelledby={titleId} className="flex min-h-0 min-w-0 flex-1 flex-col bg-surface">
      <div className="flex shrink-0 items-center gap-s border-b border-outline-variant/40 px-l py-m">
        {compact && <IconButton icon={ArrowLeft} label={back} tip={options.compactTargets ? back : undefined} size={34} iconSize={18} onClick={detail.onClose} {...target} />}
        {detail.icon}
        {scrolls ? <div className="min-w-0 flex-1">{detail.eyebrow}</div> : heading}
        {!compact && onExpand && <IconButton icon={expanded ? Minimize2 : Maximize2} label={grow} tip={options.compactTargets ? grow : undefined} size={34} iconSize={18} onClick={onExpand} {...target} />}
        {!compact && <IconButton icon={X} label="Close" tip={options.compactTargets ? 'Close' : undefined} size={34} iconSize={18} onClick={detail.onClose} {...target} />}
      </div>
      {options.bodyFills
        ? <div className="flex min-h-0 flex-1 flex-col">{detail.body}</div>
        : options.edgeFade
          ? <ScrollFade ground="surface" style={options.decideBar ? { containerType: 'size' } : undefined}>{body}</ScrollFade>
          : <div className="min-h-0 flex-1 overflow-y-auto" style={options.decideBar ? { containerType: 'size' } : undefined}>{body}</div>}
    </section>
  )
}
