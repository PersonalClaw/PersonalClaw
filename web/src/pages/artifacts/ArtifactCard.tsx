import { memo, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import type { LucideIcon } from 'lucide-react'
import { fvs } from '../../design/fontWeight'
import { api, type Artifact } from '../../lib/api'
import { artifactKindMeta, relTime } from '../files/fileMeta'
import { buildSrcdoc, buildReactSrcdoc, readThemeVars } from '../../ui/widget/widgetSrcdoc'
import { useWidgetCss } from '../../ui/widget/widgetStyles'
import { useReactPreview } from '../../ui/widget/reactPreview'
import { resolveContentType, isSandboxed } from '../../ui/content/contentTypes'
import { TileButton } from '../../ui/TileButton'
import { useMode } from '../../app/theme'
import { SignedImg } from '../../ui/SignedMedia'
import { Markdown } from '../../ui/Markdown'
import { looksLikeMarkdown } from '../../ui/content/looksLikeMarkdown'
import { cutMarkdown } from '../../lib/cutMarkdown'

/** Live-preview card for the artifacts library grid (ARTIFACTS S2).
 *
 *  Soul guardrail: previews are sandboxed EXACTLY like chat widgets — the same
 *  `sandbox="allow-scripts"` srcdoc contract (`widgetSrcdoc`), theme tokens
 *  injected, scaled down (not re-implemented). Three cost controls keep a big
 *  library smooth:
 *    • LAZY — the preview mounts only once the card is near the viewport
 *      (IntersectionObserver); off-screen cards hold a flat placeholder.
 *    • LRU CAP — at most `IFRAME_CAP` live iframes at once, coordinated through a
 *      module-level registry; older previews demote back to placeholders.
 *    • INERT — the preview is pointer-events-none (the card is one click target),
 *      so a script-bearing widget can't capture grid scroll/clicks.
 *  Markdown renders through the app's one markdown renderer, drawn still (no iframe at all), as a
 *  document saved with a markdown body does; other text kinds render a cheap excerpt; images use
 *  the raw URL. */

// At most this many LIVE preview iframes across the grid (LRU-evicted).
export const IFRAME_CAP = 12

// ── Module-level LRU of live iframe cards ───────────────────────────────────
// Each visible iframe card registers itself; when the pool exceeds the cap, the
// least-recently-activated card is told to demote to a placeholder.
const _live = new Map<number, () => void>() // id → demote()
let _nextId = 1

function acquireLiveSlot(demote: () => void): number {
  const id = _nextId++
  _live.set(id, demote)
  if (_live.size > IFRAME_CAP) {
    const oldest = _live.keys().next().value
    if (oldest !== undefined) {
      const fn = _live.get(oldest)
      _live.delete(oldest)
      fn?.()
    }
  }
  return id
}

function releaseLiveSlot(id: number) {
  _live.delete(id)
}

/** The scale factor for the mini preview: render the srcdoc at ~2.5x the card size
 *  and scale down, so widget layouts built for full width don't collapse. */
const PREVIEW_SCALE = 0.4

/** Whether this artifact's mini preview renders as a live sandboxed iframe.
 *  Derived from the content-type REGISTRY (no hand-rolled kind Sets): every
 *  registry-sandboxed type (widget/html/react/infographic) previews live, plus
 *  document + svg — which the full-page registry renders in-DOM sanitized (so the
 *  comment layer attaches), but the MINI card sandboxes through the same themed
 *  srcdoc instead: at card scale there is no comment layer, and one isolation
 *  path is cheaper + safer than a scaled in-DOM sanitizer render. */
function previewsAsIframe(ctype: ReturnType<typeof resolveContentType>): boolean {
  return isSandboxed(ctype) || ctype.id === 'document' || ctype.id === 'svg'
}

/** How much of a body a markdown face parses: more than a card shows, so the parse stays cheap. */
const FACE_CHARS = 1500

/** The scale a markdown face draws at: the body laid out at 1/0.6 of the card's width, so its
 *  headings and lists read as a page's, at a size the eye still reads. */
const FACE_SCALE = 0.6

/** A markdown body as its full view draws it (`Markdown`), still: headings, lists, quotes and
 *  fences, and nothing in it to press, since the whole card is one click target. Inert and hidden
 *  from the accessible tree, like every face: the tile's name is the artifact's (`TileButton`). */
function MarkdownFace({ content }: { content: string }) {
  return (
    <div inert aria-hidden="true" className="pointer-events-none h-full w-full overflow-hidden">
      <div className="origin-top-left px-m py-s" style={{ width: `${100 / FACE_SCALE}%`, transform: `scale(${FACE_SCALE})` }}>
        <Markdown still>{cutMarkdown(content, FACE_CHARS)}</Markdown>
      </div>
    </div>
  )
}

function ExcerptPreview({ content }: { content: string }) {
  return (
    // aria-hidden: this is a decorative THUMBNAIL of the content, not the content —
    // the TileButton around it already carries the artifact's name as its aria-label.
    // Without it, AT content-walk reads up to 600 chars of raw markdown (`##`, `**`)
    // per card as if it were the card (issue 631).
    <pre aria-hidden="true" className="h-full w-full overflow-hidden whitespace-pre-wrap break-words px-3 py-2 font-mono text-[0.625rem] leading-relaxed text-on-surface-low">
      {content.slice(0, 600)}
    </pre>
  )
}

function Placeholder({ tone, label }: { tone: string; label: string }) {
  return (
    <div className="flex h-full w-full items-center justify-center">
      <span className="rounded-pill px-2.5 py-1 text-[0.6875rem]" style={{ background: `color-mix(in srgb, ${tone} 14%, transparent)`, color: tone }}>{label}</span>
    </div>
  )
}

/** The preview for a binary artifact with no browser-renderable thumbnail — a Word
 *  document, a spreadsheet, a deck, a pdf, a video: its KIND ICON, tinted with the
 *  kind's own tone.
 *
 *  This is what the card showed a broken-image glyph for until now: an image element
 *  was pointed at the /raw bytes of every `binary` kind, and a browser cannot decode
 *  OOXML or a pdf as an image, so the grid rendered the failed-decode glyph — the least
 *  informative pixel available — on top of a document that had generated perfectly.
 *
 *  `aria-hidden` + no text: the icon duplicates the kind label already in the card
 *  footer, and the tile's accessible name is the artifact name (see `TileButton`). */
function KindTile({ icon: Icon, tone }: { icon: LucideIcon; tone: string }) {
  return (
    <div className="flex h-full w-full items-center justify-center" aria-hidden>
      <span className="grid size-14 place-items-center rounded-xl"
        style={{ background: `color-mix(in srgb, ${tone} 12%, transparent)` }}>
        <Icon size={26} style={{ color: tone }} />
      </span>
    </div>
  )
}

/** The live iframe preview — srcdoc per kind, sandboxed + inert + scaled. A react artifact's
 *  document waits for its component to be compiled (`reactPreview`): *pending* shows until then,
 *  and a component that does not compile says so instead of drawing a frame. */
function LivePreview({ art, content, mode, pending }: { art: Pick<Artifact, 'kind' | 'name'>; content: string; mode: 'dark' | 'light'; pending: ReactNode }) {
  const isReact = art.kind === 'react'
  // widget/html/infographic/document/svg all render through the standard themed
  // srcdoc (document/svg get readable theme colors; scripts stay sandboxed).
  const html = art.kind === 'svg' ? `<div style="display:grid;place-items:center;height:100vh">${content}</div>` : content
  const css = useWidgetCss(html)
  const react = useReactPreview(isReact ? content : null)
  const srcdoc = useMemo(() => {
    const themeVars = readThemeVars()
    if (!isReact) return buildSrcdoc({ html, css, themeVars, mode })
    return react && 'code' in react
      ? buildReactSrcdoc({ code: react.code, runtime: react.runtime, css, themeVars, mode })
      : null
  }, [isReact, html, css, react, mode])
  if (react && 'error' in react) return <Placeholder tone="var(--color-danger)" label="Does not compile" />
  if (srcdoc === null) return <>{pending}</>
  return (
    <div className="pointer-events-none h-full w-full overflow-hidden" aria-hidden>
      <iframe
        srcDoc={srcdoc}
        sandbox="allow-scripts"
        tabIndex={-1}
        title={`Preview of ${art.name}`}
        className="origin-top-left border-none bg-surface"
        style={{ width: `${100 / PREVIEW_SCALE}%`, height: `${100 / PREVIEW_SCALE}%`, transform: `scale(${PREVIEW_SCALE})` }}
      />
    </div>
  )
}

/** An artifact's face as a card draws it: its live page (one of `IFRAME_CAP` live at once, LRU), its
 *  image, an excerpt of its text, or its kind's tile, fetched once the card is near the viewport.
 *  `tone` draws the placeholder and the tile in one ink (the library's cards, whose kinds are words,
 *  `web/DESIGN.md`'s Kind-Is-A-Word Rule); without it each kind keeps its tone, as the artifact grid
 *  draws it. `onDirty` hears whether the file it was snapshotted from changed since. */
export function ArtifactFace({ art, tone, onDirty }: {
  art: Pick<Artifact, 'slug' | 'kind' | 'version' | 'name'>
  tone?: string
  onDirty?: (dirty: boolean) => void
}) {
  const { mode } = useMode()
  const km = artifactKindMeta(art.kind)
  const ink = tone ?? km.tone
  const rootRef = useRef<HTMLDivElement>(null)
  // near: the card is close to the viewport (IntersectionObserver) → fetch + mount.
  const [near, setNear] = useState(false)
  // live: this card currently holds one of the capped iframe slots.
  const [live, setLive] = useState(false)
  const [content, setContent] = useState<string | null>(null)
  // The lazy detail fetch also carries live_dirty (computed by get(), not list) —
  // the drift badge on file-backed cards rides the same request as the preview (`onDirty`).
  const slotRef = useRef<number | null>(null)

  const ctype = useMemo(() => resolveContentType({ kind: art.kind }), [art.kind])
  const isIframeKind = previewsAsIframe(ctype)
  // A binary artifact's `content` is a raw-URL ref, never bytes — so neither of these
  // two fetches its body. They split on whether a BROWSER can draw those bytes as an
  // image: only `image` can. This used to be one flag (`!!ctype.binary`), which pointed
  // an image element at the /raw bytes of Word documents, spreadsheets, decks, pdfs and
  // videos alike and rendered a broken-image glyph for every one of them.
  const isThumbnail = ctype.id === 'image'
  const isKindTile = !!ctype.binary && !isThumbnail
  const isMarkdownKind = ctype.id === 'markdown'
  const isExcerpt = !isIframeKind && !isThumbnail && !isKindTile && !isMarkdownKind // text/json
  // A markdown body draws as markdown: a markdown artifact's, and a document's saved with a
  // markdown body, as its full view (`DocumentPreview`) sniffs it. It takes no iframe slot.
  const asMarkdown = useMemo(
    () => content !== null && (isMarkdownKind || (ctype.id === 'document' && looksLikeMarkdown(content))),
    [content, isMarkdownKind, ctype.id],
  )

  // Observe viewport proximity (one observer per card is fine at grid scale; the
  // 200-artifact perf proof measures this).
  useEffect(() => {
    const el = rootRef.current
    if (!el || typeof IntersectionObserver === 'undefined') { setNear(true); return }
    const obs = new IntersectionObserver((entries) => {
      for (const e of entries) if (e.isIntersecting) { setNear(true); obs.disconnect() }
    }, { rootMargin: '200px' })
    obs.observe(el)
    return () => obs.disconnect()
  }, [])

  // Fetch content once near (list payloads are content-free by design — the card
  // fetches its own body lazily). Binary kinds skip it entirely: their `content` is
  // only a raw-URL ref, so a thumbnail goes straight to /raw and a kind tile needs
  // nothing at all. Skipping it also keeps a stray ref string out of the excerpt path.
  useEffect(() => {
    if (!near || isThumbnail || isKindTile || content !== null) return
    let alive = true
    api.artifact(art.slug)
      .then((a) => { if (alive) { setContent(a.content ?? ''); onDirty?.(!!a.live_dirty) } })
      .catch(() => { if (alive) setContent('') })
    return () => { alive = false }
  }, [near, isThumbnail, isKindTile, content, art.slug])

  // Acquire an LRU slot for iframe kinds once content is in; demote when evicted.
  useEffect(() => {
    if (!near || !isIframeKind || content === null || asMarkdown) return
    setLive(true)
    const id = acquireLiveSlot(() => setLive(false))
    slotRef.current = id
    return () => { releaseLiveSlot(id); slotRef.current = null }
  }, [near, isIframeKind, content, asMarkdown])

  // Theme switch: srcdoc rebuilds via `mode` in LivePreview's memo — nothing to do here.

  const preview = (() => {
    // The kind tile is FINAL and needs neither viewport proximity nor a fetch, so it
    // renders ahead of the `near` gate: there is nothing better arriving later, and
    // swapping a label pill for an icon on scroll would be motion with no meaning.
    if (isKindTile) return <KindTile icon={km.icon} tone={ink} />
    if (!near) return <Placeholder tone={ink} label={km.label} />
    if (isThumbnail) {
      // The version's own URL: a page keeps the image one URL gave it, so an unversioned /raw
      // left the card on the first version after the artifact had its next.
      return <SignedImg src={`/api/artifacts/${encodeURIComponent(art.slug)}/raw?version=${art.version}`} alt={art.name} loading="lazy" className="h-full w-full object-cover" />
    }
    if (content === null) return <Placeholder tone={ink} label={km.label} />
    if (asMarkdown) return <MarkdownFace content={content} />
    if (isExcerpt) return <ExcerptPreview content={content} />
    if (live) return <LivePreview art={art} content={content} mode={mode} pending={<Placeholder tone={ink} label={km.label} />} />
    return <Placeholder tone={ink} label={km.label} />
  })()
  return <div ref={rootRef} className="h-full w-full">{preview}</div>
}

export const ArtifactCard = memo(function ArtifactCard({ art, onOpen }: {
  art: Artifact
  onOpen: (a: Artifact) => void
}) {
  const km = artifactKindMeta(art.kind)
  const [dirty, setDirty] = useState(false)
  const Icon = km.icon
  return (
    <div>
    <TileButton onClick={() => onOpen(art)} title={art.name} ariaLabel={art.name}
      className="h-full w-full">
      <div className="h-36 w-full shrink-0 overflow-hidden border-b border-outline-variant/30 bg-surface">
        <ArtifactFace art={art} onDirty={setDirty} />
      </div>
      <div className="flex min-w-0 flex-col gap-0.5 px-3 py-2">
        <div className="flex items-center gap-1.5">
          <Icon size={13} style={{ color: km.tone }} className="shrink-0" />
          <span className="truncate text-on-surface text-[0.8125rem]" style={fvs(500)}>{art.name}</span>
        </div>
        <div className="flex items-center gap-1.5 text-on-surface-low text-[0.6875rem]">
          <span>{km.label}</span>
          <span>· v{art.version}</span>
          {art.collection && <span className="truncate rounded-pill bg-surface-high px-1.5">{art.collection}</span>}
          {dirty && <span className="shrink-0 rounded-pill px-1.5" title="The source file changed since the last snapshot" style={{ background: 'color-mix(in srgb, var(--color-warning) 16%, transparent)', color: 'var(--color-warning)' }}>source changed</span>}
          <span className="ml-auto shrink-0">{relTime(art.updated_at || art.created_at)}</span>
        </div>
      </div>
    </TileButton>
    </div>
  )
})
