import { useState, useRef, useEffect, useMemo, useCallback } from 'react'
import { createPortal } from 'react-dom'
import { fvs } from '../../design/fontWeight'
import { motion, AnimatePresence } from 'framer-motion'
import { Maximize2, Minimize2, ExternalLink, Download, Bookmark, Pin, Sliders } from 'lucide-react'
import { useMode } from '../../app/theme'
import { api } from '../../lib/api'
import { isStaleWrite } from '../../lib/staleWrite'
import { notify } from '../../app/appSdk'
import { buildSrcdoc, readThemeVars } from './widgetSrcdoc'
import { useWidgetCss } from './widgetStyles'
import { effectiveWidgetSlug } from './widgetSlug'
import { useWidgetWire } from './useWidgetActionBridge'
import { useArtifactIteration } from './useArtifactIteration'
import { ArtifactIterationRail } from './ArtifactIterationRail'
import { BlueprintSkeleton } from './BlueprintSkeleton'
import type { KeptChanges } from './keptValues'
import { unsavedLine } from './widgetChanges'
import { SquareIconButton } from '../SquareIconButton'
import { cx } from '../cx'
import { spring } from '../../design/motion'
import { invalidateKeys } from '../../lib/data'

const MIN_HEIGHT = 80
// The iframe body's own padding (16px each side) — added to the reported
// natural content width to get the iframe width that fits it exactly.
const BODY_PAD = 32
// Floating only makes sense when the text column keeps a readable measure.
const MIN_TEXT_COL = 300

// Height/width caches are theme-independent (theme vars are colors, not sizes).
const heightCache = new Map<string, number>()
const widthCache = new Map<string, number>()
function contentHash(html: string): string {
  let h = 0
  for (let i = 0; i < html.length; i++) h = ((h << 5) - h + html.charCodeAt(i)) | 0
  return String(h)
}

interface Props {
  html: string
  title?: string
  /** explicit `<widget slug="...">`, if supplied. */
  slug?: string
  /** message ts + widget ordinal → stable derived slug when none is explicit. */
  messageTs?: string
  widgetIndex?: number
  /** still streaming — render the partial HTML, defer the host script. */
  streaming?: boolean
  /** What the widget keeps at this moment, and who stores what changes in it. Only a host that does
   *  store it passes this (a tile on Home). A new object draws the frame again. */
  kept?: { now: () => Record<string, string>; onKeep: (changes: KeptChanges) => void }
  /** Set by a host that keeps this widget as a card of its own (a tile on Home): the element in the
   *  host's one row of controls where the widget's own go, in place of the hover pill, so the card
   *  has one row and not two. Save and Pin are left out there: a kept widget is saved and pinned
   *  already, and taking it off is the host's own control. `null` while the host's row mounts. */
  controlsIn?: HTMLElement | null
}

/** Dynamic layout for the inline widget: float when the visual is narrow enough
 *  that the text column beside it stays readable; otherwise block (full-width). */
function computeWidgetLayout(naturalW: number | null, hostW: number | null): React.CSSProperties {
  if (!naturalW || !hostW || hostW < 500) return { width: '100%' }
  // Widget fills ≥ 90% of the column → full-width block (no float, no gap).
  if (naturalW >= hostW * 0.9) return { width: '100%' }
  // Widget is narrow enough: float left, clamp to natural width (with a ceiling).
  const w = Math.min(naturalW, hostW * 0.7)
  const textRemaining = hostW - w - 24 // gap
  if (textRemaining < MIN_TEXT_COL) return { width: '100%' }
  return { float: 'left', clear: 'left', width: w, maxWidth: '100%', marginRight: 24, marginBottom: 12 }
}

/** Renders an agent-emitted `<widget>` as a sandboxed, theme-aware blob-iframe.
 *  Full feature set: live-theme injection, auto height-sync, action→chat bridge,
 *  expand, download, open-in-tab, and save-as-artifact. The iframe is
 *  sandbox="allow-scripts" off a blob (null) origin, so widget content cannot
 *  reach the parent app — see widgetSrcdoc.ts for the security model. */
export function WidgetFrame({ html, title = 'Widget', slug, messageTs, widgetIndex = 0, streaming, kept, controlsIn }: Props) {
  const hosted = controlsIn !== undefined
  const { mode } = useMode()
  const iframeRef = useRef<HTMLIFrameElement>(null)
  const wrapRef = useRef<HTMLDivElement>(null)
  const [expanded, setExpanded] = useState(false)
  // Expanding dims the page behind a click-away scrim — a MOUSE-only collapse. Escape gives the
  // keyboard the same exit, scoped to `expanded` so a collapsed widget does not consume Escape.
  useEffect(() => {
    if (!expanded) return
    const onEsc = (e: KeyboardEvent) => { if (e.key === 'Escape') { e.stopPropagation(); setExpanded(false) } }
    document.addEventListener('keydown', onEsc)
    return () => document.removeEventListener('keydown', onEsc)
  }, [expanded])
  const key = useMemo(() => contentHash(html), [html])
  // A widget that can lose what a person changes in it says so under its frame (`widgetChanges`).
  // Where its changes are stored, that is for its frame to report, and nothing is said until it has.
  const [reported, setReported] = useState<{ of: string; line: string | null }>({ of: '', line: null })
  const unsaved = useMemo(() => unsavedLine(html), [html])
  const line = !kept ? unsaved : reported.of === html ? reported.line : null
  const [height, setHeight] = useState(() => heightCache.get(key) ?? 200)
  // The widget's NATURAL content width (reported by the child) + the host
  // column's width (measured) → drives the dynamic layout decision below.
  const [naturalW, setNaturalW] = useState<number | null>(() => widthCache.get(key) ?? null)
  const [hostW, setHostW] = useState<number | null>(null)
  useEffect(() => {
    const el = wrapRef.current?.parentElement
    if (!el) return
    // The column's content width: a body's padding, where it has one (Safari's `.md-clip`), is not column.
    const content = () => {
      const s = getComputedStyle(el)
      return el.clientWidth - (parseFloat(s.paddingLeft) || 0) - (parseFloat(s.paddingRight) || 0)
    }
    const ro = new ResizeObserver(([e]) => setHostW(e ? e.contentRect.width : content()))
    ro.observe(el)
    setHostW(content())
    return () => ro.disconnect()
  }, [])

  // Re-read theme vars when the resolved mode flips; rebuild srcdoc on html/theme.
  // Inline chat renders FRAMELESS (transparent iframe body, straight against the
  // app canvas); download/open-in-tab build a solid-bg standalone doc instead.
  const themeVars = useMemo(() => readThemeVars(), [mode])
  // Tailwind for the widget's classes, compiled here (`widgetStyles`) — not while it streams,
  // when its HTML changes with every chunk and nothing is shown but the skeleton.
  const css = useWidgetCss(streaming ? null : html)
  // The iteration script rides the INLINE document only (the standalone download /
  // open-in-tab documents below deliberately keep the byte-identical body they had —
  // there is no parent to talk to outside the app).
  const srcdoc = useMemo(() => buildSrcdoc({ html, css, themeVars, mode, includeHost: !streaming, transparentBody: true, editMode: !streaming, kept: kept?.now() }), [html, css, themeVars, mode, streaming, kept])
  const standaloneSrcdoc = useCallback(() => buildSrcdoc({ html, css, themeVars, mode, includeHost: false }), [html, css, themeVars, mode])

  // blob: URL (own opaque origin) instead of srcdoc — srcdoc inherits the parent
  // CSP (script-src 'self' would block the widget's inline scripts).
  const [blobUrl, setBlobUrl] = useState<string | null>(null)
  useEffect(() => {
    const url = URL.createObjectURL(new Blob([srcdoc], { type: 'text/html;charset=utf-8' }))
    setBlobUrl(url)
    return () => URL.revokeObjectURL(url)
  }, [srcdoc])

  // ── save-as-artifact (bookmark) — stable slug reconciles across refresh ──
  const effSlug = useMemo(() => effectiveWidgetSlug({ explicitSlug: slug, messageTs, widgetIndex }), [slug, messageTs, widgetIndex])
  const [saved, setSaved] = useState(false)
  // Live ref of (saved, slug) so the message bridge (bound once on `key`) reads the
  // latest without re-binding — used to name the artifact for the living-view refresh.
  const liveSlugRef = useRef<{ saved: boolean; slug: string }>({ saved: false, slug: effSlug })
  liveSlugRef.current = { saved, slug: effSlug }

  // ── artifact iteration ──
  // Saving an EDITMODE tweak cuts a new artifact VERSION, so it needs the widget to
  // BE an artifact: an unsaved widget is saved first (its stable effectiveWidgetSlug),
  // exactly as pinning does, and thereafter each save snapshots.
  //
  // 🔴 A TWEAK IS A WHOLE NEW BODY built from THIS widget's source — the chat message's copy, not a
  // read of the artifact. So it snapshots only over an artifact whose body still IS that source,
  // named by the revision of the same read (`lib/staleWrite.ts`): an edit made to the artifact
  // since — on the Artifacts page, or by the agent — is refused rather than written over. The
  // rail keeps the tweak and says why (`useArtifactIteration`'s error line).
  const persistVersion = useCallback(async (next: string) => {
    if (!liveSlugRef.current.saved) {
      await api.createArtifact({ name: title, content: next, kind: 'widget', source: 'chat', slug: effSlug })
      setSaved(true)
      return
    }
    const moved = new Error('the saved artifact changed since this widget was shown, and saving would undo that change')
    const current = await api.artifact(effSlug)
    if ((current.content ?? '') !== html || !current.content_revision) throw moved
    try { await api.snapshotArtifactBody(effSlug, next, current.content_revision) }
    catch (e) { throw isStaleWrite(e) ? moved : e }
  }, [effSlug, title, html])
  const [railOpen, setRailOpen] = useState(false)
  const iteration = useArtifactIteration(iframeRef, {
    source: html,
    target: { slug: effSlug, persistVersion },
  })

  // height-sync + action forwarding, over the shared (provenance-validated) wire.
  // This child document carries HOST_SCRIPT's `e.isTrusted` click gate, so it is
  // entitled to forward actions, which the owner then sees unsent — see
  // useWidgetActionBridge.ts for the contract.
  useWidgetWire(iframeRef, {
    forwardActions: true,
    title,
    // 🔴 THE ERROR CHANNEL HAD A PRODUCER AND NO CONSUMER HERE. `widget-error` is part of the
    // documented wire contract and three things in the child post it (the react error boundary, a
    // script failure, and now a form submit the sandbox cannot deliver) — but this host passed no
    // `onError`, so `h.onError?.()` dropped every one of them. A widget whose script threw, or whose
    // Submit could never post, failed in total silence (#2263). `notify` is this file's own form for
    // a failure the user must see (its save/pin paths use it for the same reason).
    onError: (message) => notify(message, 'error'),
    onHeight: (h, w) => {
      // No max cap — the frameless inline widget grows to fit its content; the
      // page (chat scroll pane) is the scroll container, not the widget.
      const capped = Math.max(h, MIN_HEIGHT)
      setHeight(capped); heightCache.set(key, capped)
      if (w) { setNaturalW(w + BODY_PAD); widthCache.set(key, w + BODY_PAD) }
    },
    liveArtifact: () => liveSlugRef.current,
    onKeep: kept?.onKeep,
    onKeepReport: (report) => {
      const now = unsavedLine(html, report)
      setReported((had) => (had.of === html && had.line === now ? had : { of: html, line: now }))
    },
    ...iteration.wire,
  })
  const [savePending, setSavePending] = useState(false)
  useEffect(() => {
    if (streaming) return
    let alive = true
    api.artifactExists(effSlug).then((ex) => { if (alive) setSaved(ex) }).catch(() => {})
    return () => { alive = false }
  }, [effSlug, streaming])

  const toggleSave = useCallback(async () => {
    if (savePending) return
    setSavePending(true)
    // 🪤 THE SIBLING `pin` BELOW ALREADY STATES THE RULE — "roll back on failure (a swallowed error
    // would look like a success)" — and this function was the counter-example: both branches
    // `.catch(() => {})`d the write and then flipped `saved` regardless. A failed delete left the
    // artifact on disk under a button that now offered to save it again; a failed create left the
    // widget claiming it was saved. The flag now moves only after the write it describes returns.
    try {
      if (saved) {
        await api.deleteArtifact(effSlug)
        setSaved(false)
      } else {
        await api.createArtifact({ name: title, content: html, kind: 'widget', source: 'chat', slug: effSlug })
        setSaved(true)
      }
      // Both directions change the artifact collection, and the composer's attach picker — a sibling
      // on THIS surface — caches it. Without this, saving a widget from a chat turn left the picker
      // unable to offer it, and deleting one left it offering something gone.
      invalidateKeys('artifacts:', true)
    } catch (e) {
      notify(`Couldn't ${saved ? 'remove' : 'save'} this widget: ${String((e as Error)?.message || e)}`, 'error')
    } finally { setSavePending(false) }
  }, [saved, savePending, effSlug, title, html])

  // ── pin-to-dashboard — save-then-POST a tile ──
  // Pinning IMPLIES saving: an unpinned-unsaved widget is first saved via the same
  // createArtifact path (its stable effectiveWidgetSlug), THEN POSTed as an
  // artifact:<slug> tile onto the Overview home. Optimistic: flip the pin state
  // immediately, roll back on failure (a swallowed error would look like a success).
  const [pinned, setPinned] = useState(false)
  const [pinPending, setPinPending] = useState(false)
  const pin = useCallback(async () => {
    if (pinPending || pinned) return
    setPinPending(true)
    setPinned(true) // optimistic
    try {
      if (!saved) {
        await api.createArtifact({ name: title, content: html, kind: 'widget', source: 'chat', slug: effSlug })
        setSaved(true)
      }
      await api.pinTile('overview', { slug: effSlug, size: 'm' })
    } catch (e) {
      setPinned(false) // roll back — the tile did not persist
      notify(`Couldn't pin to dashboard: ${String((e as Error)?.message || e)}`, 'error')
    } finally {
      setPinPending(false)
    }
  }, [pinPending, pinned, saved, effSlug, title, html])

  const openInNewTab = useCallback(() => {
    // Build the wrapper via DOM API (browser handles escaping) so agent srcdoc/
    // title can't break out; the inner iframe stays sandboxed. Standalone doc
    // (solid theme bg) — outside the app there's no canvas behind it.
    const doc = document.implementation.createHTMLDocument(title)
    const charset = doc.createElement('meta'); charset.setAttribute('charset', 'utf-8')
    doc.head.insertBefore(charset, doc.head.firstChild)
    doc.body.style.margin = '0'; doc.body.style.height = '100vh'
    const f = doc.createElement('iframe')
    f.setAttribute('sandbox', 'allow-scripts'); f.setAttribute('srcdoc', standaloneSrcdoc())
    f.style.cssText = 'width:100%;height:100%;border:none'
    doc.body.appendChild(f)
    const url = URL.createObjectURL(new Blob([`<!DOCTYPE html>\n${doc.documentElement.outerHTML}`], { type: 'text/html;charset=utf-8' }))
    window.open(url, '_blank')
    setTimeout(() => URL.revokeObjectURL(url), 60_000)
  }, [standaloneSrcdoc, title])

  const download = useCallback(() => {
    const a = document.createElement('a')
    a.href = URL.createObjectURL(new Blob([standaloneSrcdoc()], { type: 'text/html' }))
    a.download = `${title.replace(/[^a-zA-Z0-9-_ ]/g, '') || 'widget'}.html`
    document.body.appendChild(a); a.click(); document.body.removeChild(a)
    setTimeout(() => URL.revokeObjectURL(a.href), 60_000)
  }, [standaloneSrcdoc, title])

  // `tip={hosted}`: beside a host's own controls these say what they do in the same themed tooltip
  // (a tile's have one), not in the browser's.
  const actionCluster = (
    <>
      {/* The rail is revealed content (`{railOpen && !streaming && …}` below), so this announces
          expansion. Bookmark and Pin beneath it keep `on`: those are states, not disclosures. */}
      <SquareIconButton label={railOpen ? 'Close the iteration rail' : 'Iterate — tweak parameters or mark elements'}
        onClick={() => setRailOpen((v) => !v)} ariaExpanded={railOpen} tip={hosted}>
        <Sliders size={13} />
      </SquareIconButton>
      {/* Save is purely in flight → `loading`. Pin is a COMPOUND gate and splits: `pinned` is
          genuine unavailability (it is already on the dashboard, and `on` shows that), `pinPending`
          is the request → `loading`. OR-ed together, a pin that had just been clicked was
          indistinguishable from one that could never be clicked again. */}
      {!hosted && <>
        <SquareIconButton label={saved ? 'Saved — click to remove' : 'Save as artifact'} onClick={toggleSave} loading={savePending} on={saved} iconSize={13}>
          <Bookmark size={13} fill={saved ? 'currentColor' : 'none'} />
        </SquareIconButton>
        <SquareIconButton label={pinned ? 'Pinned to dashboard' : 'Pin to dashboard'} onClick={pin} disabled={pinned} loading={pinPending} on={pinned} iconSize={13}>
          <Pin size={13} fill={pinned ? 'currentColor' : 'none'} />
        </SquareIconButton>
      </>}
      <SquareIconButton label="Download as HTML" onClick={download} tip={hosted}><Download size={13} /></SquareIconButton>
      <SquareIconButton label="Open in new tab" onClick={openInNewTab} tip={hosted}><ExternalLink size={13} /></SquareIconButton>
      <SquareIconButton label={expanded ? 'Minimize' : 'Expand'} onClick={() => setExpanded((v) => !v)} tip={hosted}>{expanded ? <Minimize2 size={13} /> : <Maximize2 size={13} />}</SquareIconButton>
    </>
  )

  return (
    <motion.div
      ref={wrapRef}
      initial={{ opacity: 0, scale: 0.98 }} animate={{ opacity: 1, scale: 1 }}
      className={expanded
        // `--z-content` IS 50: spelling migration, byte-identical computed value. An expanded widget
        // is a full-bleed content panel, which is the rung tokens.css calls the content ceiling.
        //
        // `flex flex-col` is what lets the iframe below size itself from what is LEFT rather than
        // from a hardcoded guess at the title bar's height. It used to be `calc(100% - 36px)`, and
        // the bar measures 41px — so the frame ran 5px past the panel and `overflow-hidden` ate the
        // difference, clipping the bottom of every expanded widget's own content. The rail was worse
        // off: it started below an already-overflowing frame and was clipped away entirely.
        ? 'fixed inset-4 z-[var(--z-content)] flex flex-col overflow-hidden rounded-xl border border-outline-variant/50 bg-surface shadow-2xl'
        // Frameless inline render. Layout is DYNAMIC based on the natural content
        // width vs the host column: ≤ ~70% of host + text column keeps readable
        // measure → float left (prose wraps beside); wider → full-width block.
        : 'group/widget relative my-3'}
      style={!expanded ? computeWidgetLayout(naturalW, hostW) : undefined}>
      {expanded && (
        // `shrink-0`: the bar states its own height (padding + the 28px action buttons) and the
        // frame beneath it takes the remainder — never the other way round.
        <div className="flex shrink-0 items-center gap-2 border-b border-outline-variant/40 bg-surface-container px-3 py-1.5">
          <span data-type="label-s" className="truncate text-on-surface" style={fvs(500)}>{title}</span>
          {!streaming && <div className="ml-auto flex items-center gap-0.5">{actionCluster}</div>}
        </div>
      )}
      <AnimatePresence mode="wait">
        {streaming ? (
          <BlueprintSkeleton key="bp" height={240} />
        ) : blobUrl ? (
          <motion.iframe
            key="frame"
            ref={iframeRef} src={blobUrl} sandbox="allow-scripts" title={title}
            // Expanded: `flex-1` claims the panel's remaining height and `min-h-0` lets it actually
            // shrink to that (a flex item's `min-height: auto` floors at its content and is what
            // makes an iframe overflow its column). Inline `height` stays the frameless path's, where
            // the value is a MEASURED pixel height synced from the widget's own content.
            className={cx('w-full border-none bg-transparent', expanded && 'min-h-0 flex-1')}
            style={expanded ? undefined : { height }}
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            transition={spring.effects}
          />
        ) : null}
      </AnimatePresence>
      {line && !streaming && (
        <p data-type="caption" className={cx('px-s pt-xs text-on-surface-low', expanded && 'shrink-0 pb-xs')}>{line}</p>
      )}
      {railOpen && !streaming && (
        <ArtifactIterationRail it={iteration} onClose={() => setRailOpen(false)}
          className="w-full rounded-b-md border-t" />
      )}
      {/* hover-revealed action pill (frameless mode) — also keyboard-reachable
          via focus-within so the controls aren't mouse-only. */}
      {/* A host that keeps the widget as its card draws these in its own row (`controlsIn`). */}
      {!expanded && !streaming && hosted && controlsIn && createPortal(actionCluster, controlsIn)}
      {!expanded && !streaming && !hosted && (
        <div className="absolute right-2 top-2 z-10 flex items-center gap-0.5 rounded-pill border border-outline-variant/40 bg-surface-container/90 px-1 py-0.5 opacity-0 backdrop-blur-sm transition-opacity duration-(--duration-short) focus-within:opacity-100 group-hover/widget:opacity-100 hover-none:opacity-100">
          {actionCluster}
        </div>
      )}
      {expanded && <div className="fixed inset-0 -z-10 bg-black/55 backdrop-blur-sm" onClick={() => setExpanded(false)} />}
    </motion.div>
  )
}

