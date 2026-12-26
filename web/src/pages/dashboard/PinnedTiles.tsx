import { Suspense, createElement, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { notifyWithAction } from '../../app/appSdk'
import { failureSentence, reportActionFailure, reportingWrite } from '../../app/reportingWrite'
import { Check, X, RefreshCw, Sparkles } from 'lucide-react'
import { api, type DashboardView, type DashboardTile, type Artifact, type TileRefreshRow } from '../../lib/api'
import { useQuery, invalidateKeys } from '../../lib/data'
import { useVisiblePoll } from '../../lib/useVisiblePoll'
import { relPast } from '../schedule/scheduleMeta'
import { WidgetFrame } from '../../ui/widget/WidgetFrame'
import { GenUiWidget } from '../../ui/genui/GenUiWidget'
import { GenUiHostCtx } from '../../ui/genui/actions'
import { findGenUiBlock } from '../../ui/widget/blocks'
import { LiquidShape } from '../../ui/motion'
import { safeMode } from '../../ui/surfaces/layers'
import { SquareIconButton } from '../../ui/SquareIconButton'
import { Tooltip } from '../../ui/Tooltip'
import { costLabel, isLive, lastRefreshFailed, sourceChips } from './tileFreshness'
import { codeOf, useTileKept, type TileKeeper } from './tileKept'
import { mayKeep } from '../../ui/widget/widgetChanges'
import { failedStatus } from '../../lib/errText'
import { SignedAnchor } from '../../ui/SignedMedia'
import { resolveContentType } from '../../ui/content/contentTypes'
import { useMode } from '../../app/theme'

// ── The Pinned tiles band ──────────────────────
// The ADDITIVE half of the dashboard-as-views registry: the Overview preset's
// CORE widgets are the fixed DashboardPage layout (rendered by DashboardPage
// itself); this band renders only the `artifact:<slug>` tiles overlaid on the
// active view. So an EMPTY registry renders NOTHING here and the page is
// byte-identical to today — the critical safety property. First-party `core:`
// tiles are never rendered here (they stay hard imports in DashboardPage).
//
// Agent-proposed tiles (added_by:agent) render with an accept/dismiss chip:
// propose-don't-pin — the agent never silently rearranges the user's home.

const VIEWS_CACHE_KEY = 'dashboard:views'

/** Only the artifact tiles of the Overview view, in order. Exported for the
 *  byte-identical-safety test: an empty registry yields NO tiles, so the band
 *  renders null and the page equals today's fixed layout. */
export function artifactTiles(views: DashboardView[] | undefined): DashboardTile[] {
  const overview = views?.find((v) => v.id === 'overview')
  if (!overview) return []
  return overview.tiles
    .filter((t) => t.ref.startsWith('artifact:'))
    .sort((a, b) => a.order - b.order)
}

/** The tiles you keep on Home, through the shared cache: SWR paint, so the band paints its
 *  last-known tiles instantly on revisit, no blank flash, and revalidates in the background. The
 *  section's empty rule (`PinnedArtifacts`) reads the same copy. */
export function useHomeTiles() {
  const { data: views, error, refresh } = useQuery<DashboardView[]>(
    // A read that fails leaves the last good list on the page: a tile that went would take what
    // is being typed in it along.
    VIEWS_CACHE_KEY, () => api.dashboardViews(), { persist: true },
  )
  const tiles = useMemo(() => artifactTiles(views), [views])
  return { tiles, error, refresh }
}

export function PinnedTiles() {
  const { tiles: listed, refresh } = useHomeTiles()
  // A tile taken off Home leaves the page at once, not when the list is read again. An Undo then
  // always draws it anew, with a fresh read of what it keeps.
  const [gone, setGone] = useState<readonly string[]>([])
  const tiles = useMemo(() => listed.filter((t) => !gone.includes(t.ref)), [listed, gone])
  useEffect(() => {
    // Read again without it: from here on the list decides, also for a pin made elsewhere.
    setGone((refs) => (refs.every((ref) => listed.some((t) => t.ref === ref)) ? refs : refs.filter((ref) => listed.some((t) => t.ref === ref))))
  }, [listed])

  const reload = useCallback(() => {
    invalidateKeys(VIEWS_CACHE_KEY)
    refresh()
  }, [refresh])

  /** Keep a proposed tile, or dismiss it. */
  const answer = useCallback((tile: DashboardTile, name: string, keep: boolean) => {
    api.resolveTile('overview', { ref: tile.ref, keep }).then(reload)
      .catch(reportActionFailure(keep ? `keep “${name}” on Home` : `dismiss “${name}”`))
  }, [reload])

  /** Take a tile off Home, with an Undo. What waits to be saved is saved first, so that the Undo
   *  brings it back too; a change that may not have made it is said. */
  const remove = useCallback(async (tile: DashboardTile, name: string, keeper: TileKeeper | null) => {
    await keeper?.settle()
    const removed = await reportingWrite(`remove “${name}” from Home`, () =>
      api.resolveTile('overview', { ref: tile.ref, keep: false })
        // Off Home already: another client was first.
        .catch((e: unknown) => { if (failedStatus(e) !== 404) throw e }))
    if (!removed) return
    // Asked now, not before: the widget could still be changed while the removal was under way.
    const saved = keeper?.saved() ?? true
    keeper?.drop()
    setGone((refs) => [...refs, tile.ref])
    reload()
    const undo = () => {
      api.restoreTile('overview', tile.ref).then(() => {
        setGone((refs) => refs.filter((ref) => ref !== tile.ref))
        reload()
      }).catch((e: unknown) => {
        const what = `put “${name}” back on Home`
        // The gateway has nothing to put back any more, and says so.
        if (codeOf(e) === 'tile_is_forgotten') reportActionFailure(what)(e)
        else notifyWithAction(failureSentence(what, e), { label: 'Try again', run: undo })
      })
    }
    notifyWithAction(`Removed “${name}” from Home.${saved ? '' : ' Its last changes may not be saved.'}`, { label: 'Undo', run: undo })
  }, [reload])

  // Empty registry ⇒ render nothing (the page stays byte-identical to today).
  if (tiles.length === 0) return null

  // Safe mode: the band renders as INERT LINKS. The tile band is L0
  // code, so the recovery route was never compromised — but a tile's BODY is a generated
  // artifact that may itself be a genui tree, it polls a refresh endpoint, and it carries
  // controls that re-fire a workflow. None of that belongs on the surface someone reached
  // BECAUSE the app was misbehaving. A link keeps the one thing recovery needs (you can
  // still find what you pinned) and drops everything that could re-break the page.
  const safe = safeMode()

  return (
    // Under the Overview section that holds what you keep on Home, whose heading it shares: no
    // heading and no name of its own, so it adds no landmark inside that section.
    <section className="flex min-w-0 flex-col gap-s" data-testid="pinned-tiles">
      {safe ? (
        <>
          {/* Said out loud, not inferred from missing controls: a band that quietly stopped
              working is indistinguishable from the breakage the user came here to escape. */}
          <p data-type="body-s" className="text-on-surface-low" data-testid="pinned-tiles-safe-note">
            Safe mode: tiles are links only. Nothing is fetched, refreshed or re-run.
          </p>
          <ul className="flex min-w-0 flex-col gap-xs">
            {tiles.map((t) => (
              <InertTile key={t.ref} tile={t} />
            ))}
          </ul>
        </>
      ) : (
        <div className="grid grid-cols-1 gap-l lg:grid-cols-2">
          {tiles.map((t) => (
            <PinnedTile key={t.ref} tile={t} onAnswer={answer} onRemove={remove} onMissing={reload} />
          ))}
        </div>
      )}
    </section>
  )
}

/** One tile in safe mode: a link to the artifact and nothing else.
 *
 *  A separate component rather than a branch inside `PinnedTile` on purpose — `PinnedTile`
 *  opens with `useQuery` and `useVisiblePoll`, and hooks cannot be skipped by a conditional,
 *  so an early return there would still have fetched and polled. The point of the inert
 *  treatment is that NOTHING is fetched. */
function InertTile({ tile }: { tile: DashboardTile }) {
  const slug = tile.ref.slice('artifact:'.length)
  return (
    <li className="min-w-0">
      <a
        href={`#/artifacts/${encodeURIComponent(slug)}`}
        data-testid="pinned-tile-inert"
        data-type="body-m"
        className="block truncate rounded-lg border border-outline-variant/40 bg-surface-low/60 px-s py-xs text-on-surface underline decoration-dotted underline-offset-2"
      >
        {slug}
      </a>
    </li>
  )
}

// ── Freshness + per-source chips ─────────────────────────────────────────────
// One dot per data node, its title carrying the source's own error. `title` is the hover
// affordance AND the accessible name here on purpose: a coloured dot with no text is invisible
// to a screen reader, and colour alone would carry the ok/error distinction.
const TONE_CLASS = {
  ok: 'bg-success',
  error: 'bg-error',
  pending: 'bg-outline',
} as const

function FreshnessBar({ tile, row }: { tile: DashboardTile; row: TileRefreshRow | undefined }) {
  const chips = sourceChips(tile, row)
  const failed = lastRefreshFailed(row)
  const cost = costLabel(row)
  return (
    <div className="flex min-w-0 items-center gap-xs" data-testid="tile-freshness">
      <Tooltip text={row?.ts
        ? `Refreshed ${row.ts}${cost ? ` · ${cost}` : ''}${row.error ? ` · ${row.error}` : ''}. Open the ledger row`
        : 'Never refreshed. Open the ledger row'}>
        {(tip) => (
          <SignedAnchor
            {...tip}
            href={api.tileLedgerHref('overview', tile.ref)}
            target="_blank"
            rel="noreferrer"
            data-type="label-s"
            data-testid="tile-ledger-link"
            className={`truncate underline decoration-dotted underline-offset-2 ${failed ? 'text-error' : 'text-on-surface-low'}`}
          >
            {row?.ts ? relPast(row.ts) : 'never refreshed'}
          </SignedAnchor>
        )}
      </Tooltip>
      {chips.map((c) => (
        <Tooltip key={c.id} text={c.title} describes={false}>
          {(tip) => (
            <span
              ref={tip.ref}
              onPointerEnter={tip.onPointerEnter}
              onPointerLeave={tip.onPointerLeave}
              role="img"
              aria-label={c.title}
              data-testid={`tile-source-${c.tone}`}
              className={`size-2 shrink-0 rounded-full ${TONE_CLASS[c.tone]}`}
            />
          )}
        </Tooltip>
      ))}
    </div>
  )
}

/** Shape-character amplitude for the tile's composure silhouette. A PLAIN number on purpose: `LiquidShape` multiplies through
 *  `expr()` itself, so passing `expr(1)` here would scale the expressiveness knob
 *  twice. Small, because this is decoration beside a title, not a hero graphic.
 *  Exported so the call-site test can render the primitive standalone at the SAME
 *  amplitude and pin the state→silhouette mapping by exact geometry (same reason
 *  `artifactTiles` above is exported). */
export const TILE_COMPOSURE_INTENSITY = 0.5

function TileLoading() {
  return <div data-type="body-s" className="px-s py-l text-center text-on-surface-low">Loading tile…</div>
}

/** A widget you keep on Home, in its frame, with what it keeps (`tileKept`). The frame waits for a
 *  fresh read: it opens with the values, and a copy from an earlier visit can be older than a
 *  change made in another client. */
function KeptWidget({ tile, html, title, slug, asked, keeper, missing, controlsIn }: {
  tile: DashboardTile; html: string; title: string; slug: string; asked: number; keeper: { current: TileKeeper | null }
  missing: () => void; controlsIn?: HTMLElement | null
}) {
  const { kept, unsaved } = useTileKept(tile, title, asked, keeper, missing)
  if (kept === null) return <TileLoading />
  return (
    <>
      {kept === 'failed' && (
        <p data-type="caption" className="px-s text-on-surface-low" data-testid="tile-kept-failed">
          Couldn't load what you changed here. Refresh this tile to try again.
        </p>
      )}
      {/* Without the values the frame has no storage, so nothing can be saved over them. */}
      <WidgetFrame html={html} title={title} slug={slug} kept={kept === 'failed' ? undefined : kept} controlsIn={controlsIn} />
      {/* Under the frame, so the widget doesn't move under the person's hand as the line comes. */}
      {unsaved && (
        <p role="status" data-type="caption" className="px-s text-warn" data-testid="tile-unsaved">{unsaved}</p>
      )}
    </>
  )
}

// ── One tile: an artifact rendered live, with a header + (for proposals) chips ──
function PinnedTile({ tile, onAnswer, onRemove, onMissing }: {
  tile: DashboardTile
  onAnswer: (tile: DashboardTile, name: string, keep: boolean) => void
  onRemove: (tile: DashboardTile, name: string, keeper: TileKeeper | null) => Promise<void>
  onMissing: () => void
}) {
  const slug = tile.ref.slice('artifact:'.length)
  const isProposal = tile.added_by === 'agent'
  const live = isLive(tile)
  const keeper = useRef<TileKeeper | null>(null)
  // Goes up with each press of Refresh, which reads what the widget keeps again too.
  const [asked, setAsked] = useState(0)
  const [removing, setRemoving] = useState(false)

  // Cached SWR paint of the artifact body — instant on revisit, revalidates behind.
  // `revalidating` is the in-flight leg and it is what makes the composure silhouette below
  // depict something a user can actually see happen: MEASURED, body-presence alone never
  // transitions in practice — on localhost the artifact resolves before the silhouette
  // first mounts (0 of 276 sampled frames had the tile in its loading state), so the blob
  // would be a shape that is always already settled. Revalidation keeps the cached body
  // painted while it is true, so the two together read as "settled, and not
  // currently being re-read".
  const { data: artifact, refresh, revalidating: reReading } = useQuery<Artifact | null>(
    // Gone is an answer. Any other failure leaves the last good body, and its frame, on the page.
    `dashboard:tile:${slug}`,
    () => api.artifact(slug).catch((e: unknown) => { if (failedStatus(e) === 404) return null; throw e }),
    { persist: true },
  )
  const [reloadKey, setReloadKey] = useState(0)
  useEffect(() => { if (reloadKey) refresh() }, [reloadKey, refresh])

  // The tile's newest ledger row — the only source of the freshness stamp and the chips.
  const [row, setRow] = useState<TileRefreshRow | undefined>(undefined)

  // The unattended leg: ask the gateway to refresh. It is TTL-GATED there, so this poll is a
  // "is it due?" check rather than a fetch — a tile with a 15-minute TTL polled every minute
  // still re-runs its data workflow four times an hour, not sixty. It also carries the tile's
  // CURRENT row back on a within-TTL answer, which is why one call feeds both the cadence and
  // the header. A manual tile polls NOTHING: it has no bound workflow and no ledger row.
  const tick = useCallback(() => {
    api.refreshTile('overview', { ref: tile.ref })
      .then((r) => { if (r.row?.ts) setRow(r.row); if (r.refreshed) refresh() })
      .catch(() => {})
  }, [tile.ref, refresh])
  useVisiblePoll(tick, live ? 60_000 : null)

  // The button FORCES past the TTL for a live tile (a human asked) and is a plain reload for a
  // static one.
  const onRefreshClick = useCallback(() => {
    setAsked((n) => n + 1)
    if (!live) { setReloadKey((k) => k + 1); return }
    // A human asked, so a failure is theirs to know about. The 60s `tick` above deliberately keeps its
    // silent catch: nobody asked for it, and one toast per failed poll would be a defect of its own.
    api.refreshTile('overview', { ref: tile.ref, force: true })
      .then((r) => { if (r.row?.ts) setRow(r.row); refresh() })
      .catch(reportActionFailure('refresh this tile'))
  }, [live, tile.ref, refresh])

  // The body the tile currently has, if any. ONE expression feeds both the composure
  // silhouette in the header and the frame at the bottom, so the two cannot disagree
  // about whether this tile has settled.
  const body = artifact?.content
  const name = artifact?.name || slug
  // A tile whose rendered projection IS a genui tree renders in the host tree instead of
  // the widget iframe. Detected from the BODY (the same block seam chat uses), not from an
  // artifact kind: `genui` is an inline-embed content type with no saved-artifact kind, so
  // a kind check here would be a comparison that can never be true.
  const genuiBody = findGenUiBlock(body || '')
  // A pinned or proposed artifact can be any saved kind (an agent pins any slug): a markdown body
  // renders through the content registry's own markdown preview, and a widget or HTML body stays in
  // the sandboxed frame. One dispatcher, the registry's.
  const { mode } = useMode()
  const bodyType = artifact ? resolveContentType({ kind: artifact.kind, name: artifact.name }) : null
  const MarkdownBody = bodyType?.id === 'markdown' ? bodyType.preview?.render : undefined
  // A widget is a card of its own: its tile draws no second box and no second title around it, and
  // its controls join the tile's in one row (`WidgetFrame`'s `controlsIn`), as Home shows a kept
  // widget once. Any other body keeps the tile's box and title: markdown and genui have no card of
  // their own, and an HTML page is a document, not a card, whose name only the tile says.
  const framed = !!body && !genuiBody && bodyType?.id === 'widget'
  const [controls, setControls] = useState<HTMLElement | null>(null)

  return (
    <div data-pinned-tile className={framed ? 'flex min-w-0 flex-col gap-xs' : 'flex min-w-0 flex-col gap-xs rounded-lg border border-outline-variant/40 bg-surface-low/60 p-s'}>
      <div className="flex items-center gap-s">
        {/* The tile's COMPOSURE as a silhouette: `blob` (unsettled, organic) while the
            body has not painted yet, morphing to `squircle` (settled, deliberate) once
            it has — the primitive's own vocabulary for loading→loaded. `active` is
            therefore read as "settled", which is the polarity that lets `from`/`to`
            stay in the primitive's stated direction (`from` = unsettled resting form)
            instead of inverting it at the call site.

            Settled means "there is a body AND nothing is re-reading it". Body-presence
            alone was the first version and it was MEASURED not to transition at all: on
            localhost the artifact resolves before the silhouette first mounts (0 of 276
            sampled frames caught the tile in its loading state), so the blob was a shape
            that had always already settled. the in-flight read is what a user can see happen —
            press Refresh and the silhouette unsettles while the read is in flight.

            Hosted HERE, in the always-rendered header row, and deliberately NOT inside
            the body ternary below: a morph is only observable if its host survives the
            state change, and that ternary swaps its whole subtree at exactly the moment
            the state flips — a silhouette placed inside it would be created
            already-settled and would never animate. `pinnedTileLiquid.test.tsx` fails
            if it is moved there.

            Decorative by the primitive's contract (aria-hidden + pointer-events-none,
            both applied by the primitive). The state it depicts is carried in TEXT by
            this header's own `FreshnessBar` — its labelled source chips and ledger
            stamp — and by the "Loading tile…" line below, so the silhouette is never
            the only place a user could learn something. */}
        <LiquidShape
          from="blob"
          to="squircle"
          active={Boolean(body) && !reReading}
          intensity={TILE_COMPOSURE_INTENSITY}
          className="size-4 shrink-0"
        />
        {/* A widget shows its own title, so the tile's is said, not drawn, once one is in. */}
        <span data-type="label-m" className={framed ? 'sr-only' : 'min-w-0 flex-1 truncate text-on-surface-var'}>
          {artifact?.name || slug}
        </span>
        {framed && <span aria-hidden className="flex-1" />}
        {live && <FreshnessBar tile={tile} row={row} />}
        {isProposal && (
          <span data-type="label-s" className="inline-flex items-center gap-1 rounded-pill bg-primary-container px-2 py-0.5 text-on-primary-container">
            <Sparkles size={11} /> Proposed
          </span>
        )}
        {/* The widget's own controls, drawn here by its frame. */}
        {framed && <span ref={setControls} data-widget-controls className="contents" />}
        <SquareIconButton label="Refresh tile" tip onClick={onRefreshClick}>
          <RefreshCw size={12} />
        </SquareIconButton>
        {isProposal ? (
          <>
            <SquareIconButton label="Keep on Home" tip onClick={() => onAnswer(tile, name, true)}>
              <Check size={13} />
            </SquareIconButton>
            <SquareIconButton label="Dismiss proposal" tip onClick={() => onAnswer(tile, name, false)}>
              <X size={13} />
            </SquareIconButton>
          </>
        ) : (
          <SquareIconButton label="Remove from Home" tip loading={removing} onClick={() => {
            setRemoving(true)
            void onRemove(tile, name, keeper.current).finally(() => setRemoving(false))
          }}>
            <X size={13} />
          </SquareIconButton>
        )}
      </div>
      {body
        ? (genuiBody
          // A GENUI tile renders in the host tree (registry-validated), not in the widget
          // iframe — and it declares itself as the ACTION PRODUCER, so a control inside it
          // re-fires THIS tile's bound workflow server-side, inside the tile's frozen
          // capability set. `onResolved` re-reads the body the re-fire rewrote.
          ? (
            <GenUiHostCtx.Provider
              value={{ producer: { kind: 'tile', viewId: 'overview', ref: tile.ref }, onResolved: refresh }}
            >
              <GenUiWidget content={genuiBody.html} title={artifact?.name || slug} slug={slug} />
            </GenUiHostCtx.Provider>
          )
          : MarkdownBody
            ? <Suspense fallback={null}>{createElement(MarkdownBody, { content: body, mode, title: artifact?.name || slug })}</Suspense>
            : isProposal || !mayKeep(body)
              ? <WidgetFrame html={body} title={name} slug={slug} controlsIn={framed ? controls : undefined} />
              : <KeptWidget tile={tile} html={body} title={name} slug={slug} asked={asked} keeper={keeper} missing={onMissing}
                  controlsIn={framed ? controls : undefined} />)
        : <TileLoading />}
    </div>
  )
}
