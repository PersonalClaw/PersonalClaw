import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { PinnedTiles, artifactTiles } from './PinnedTiles'
import { WidgetFrame } from '../../ui/widget/WidgetFrame'
import { api, type DashboardView, type DashboardTile } from '../../lib/api'
import { invalidateKeys, resetDataStore } from '../../lib/data'
import { MD_BLOCK, rendersBlock } from '../../test/markdownSinks'
import { registerBuiltinContentTypes } from '../../ui/content/registerBuiltins'

// The tile a mounted band shows: its kind and body are each test's.
const pinned = vi.hoisted(() => ({ kind: 'markdown', content: '', added_by: 'user' }))
const toasts = vi.hoisted(() => [] as { message: string; action?: { label: string; run: () => void } }[])
vi.mock('../../app/appSdk', () => ({
  launchChat: () => {},
  notify: (message: string) => { toasts.push({ message }) },
  notifyWithAction: (message: string, action: { label: string; run: () => void }) => { toasts.push({ message, action }) },
}))
/** The page's own fetch, which here only the save on leaving uses. */
const leaving = vi.hoisted(() => vi.fn(async (_url: string, _init: RequestInit) => ({ ok: true })))
vi.mock('../../lib/pair', async (importOriginal) => ({ ...await importOriginal<typeof import('../../lib/pair')>(), pairFetch: leaving }))
vi.mock('../../lib/api', () => ({
  api: {
    dashboardViews: vi.fn(async () => [{ id: 'overview', tiles: [{ ref: 'artifact:notes', size: 'm', order: 0, added_by: pinned.added_by,
      refresh: { mode: 'manual', ttl_secs: 0, skeleton: '', data: [] } }] }]),
    artifact: vi.fn(async () => ({ slug: 'notes', name: 'Notes', kind: pinned.kind, content: pinned.content })),
    artifactExists: vi.fn(async () => true),
    createArtifact: vi.fn(async () => ({})),
    deleteArtifact: vi.fn(async () => ({})),
    pinTile: vi.fn(async () => ({})),
    resolveTile: vi.fn(async () => ({})),
    tileKept: vi.fn(async () => ({})),
    keepInTile: vi.fn(async () => ({})),
    restoreTile: vi.fn(async () => ({ ok: true })),
    refreshTile: vi.fn(async () => ({ refreshed: false, reason: 'manual', ok: true, nodes: [], row: {} })),
    tileLedgerHref: (viewId: string, ref: string) => `/api/dashboard/views/${viewId}/tiles/refresh?ref=${ref}`,
  },
}))
// The app registers its content types at startup (`main.tsx`); the band reads them through that registry.
registerBuiltinContentTypes()
if (typeof URL.createObjectURL !== 'function') {
  URL.createObjectURL = () => 'blob:pinned-tiles-test'
  URL.revokeObjectURL = () => {}
}

// ── The byte-identical-safety property ───────────────────────────────────────
// artifactTiles() is what PinnedTiles renders. An EMPTY registry (or a preset with
// only core widgets) must yield ZERO artifact tiles, so the band renders null and the
// dashboard is byte-identical to today's fixed layout. The tile schema carries a ref +
// size + order + added_by and NEVER a coordinate.

// The tile's `refresh` is a DATA seam (where a tile's content comes from), never a spatial one.
const tile = (ref: string, order = 0, added_by: 'user' | 'agent' = 'user'): DashboardTile =>
  ({ ref, size: 'm', order, added_by, refresh: { mode: 'manual', ttl_secs: 0, skeleton: '', data: [] } })

const overview = (tiles: DashboardTile[]): DashboardView =>
  ({ id: 'overview', name: 'Overview', nav_pinned: true, preset: true, tiles })

describe('artifactTiles — the additive-over-fixed-layout contract', () => {
  it('an empty registry yields no tiles (dashboard stays byte-identical to today)', () => {
    expect(artifactTiles(undefined)).toEqual([])
    expect(artifactTiles([])).toEqual([])
  })

  it('a preset with only core widgets yields no tiles (core stays hard-imported)', () => {
    const coreOnly = overview([tile('core:hero-pulse'), tile('core:tasks', 1)])
    expect(artifactTiles([coreOnly])).toEqual([])
  })

  it('returns only artifact:<slug> tiles, sorted by order', () => {
    const v = overview([
      tile('core:hero-pulse'),
      tile('artifact:b', 2),
      tile('artifact:a', 1),
    ])
    expect(artifactTiles([v]).map((t) => t.ref)).toEqual(['artifact:a', 'artifact:b'])
  })

  it('agent-proposed rows are surfaced (so the band can render an accept/dismiss chip)', () => {
    const v = overview([tile('artifact:proposed', 0, 'agent')])
    const tiles = artifactTiles([v])
    expect(tiles).toHaveLength(1)
    expect(tiles[0].added_by).toBe('agent')
  })
})

describe('the tile schema carries no coordinates (the retired grid stays retired)', () => {
  it('a tile has exactly ref/size/order/added_by/refresh — no x/y/w/h', () => {
    const t = tile('artifact:x')
    expect(Object.keys(t).sort()).toEqual(['added_by', 'order', 'ref', 'refresh', 'size'])
    for (const banned of ['x', 'y', 'w', 'h', 'col', 'row', 'width', 'height']) {
      expect(banned in t).toBe(false)
      expect(banned in t.refresh).toBe(false)
    }
  })
})

/** The one tile's body: everything under its header row (the band's own "Pinned" heading is ours). */
async function tileBody(): Promise<HTMLElement> {
  const refresh = await screen.findByLabelText('Refresh tile')
  return refresh.closest('[data-pinned-tile]')!.lastElementChild as HTMLElement
}

describe("a pinned artifact's body renders in the form its kind holds", () => {
  beforeEach(() => {
    invalidateKeys('dashboard:views')
    invalidateKeys('dashboard:tile:notes')
  })

  it('a markdown artifact renders through the content registry, with no frame', async () => {
    Object.assign(pinned, { kind: 'markdown', content: MD_BLOCK })
    render(<PinnedTiles />)
    await waitFor(async () => expect((await tileBody()).querySelector('h2')).not.toBeNull())
    const body = await tileBody()
    expect(rendersBlock(body)).toEqual([])
    expect(body.querySelector('iframe')).toBeNull()
  })

  // closest: the markdown case above; not extended because it has no frame, so no controls to place.
  // Two bodies, because a widget that keeps what is changed in it is drawn by another component.
  it.each([
    ['that keeps what is changed in it', '<div><h3>World Clock</h3><input id="city"></div>', 1],
    ['with nothing to change in it', '<table><tr><td>Tokyo</td></tr></table>', 0],
  ])('a widget %s is one card: one row of controls, no second box and no second title', async (_which, content, reads) => {
    // Not only stale: a tile painted from the case before would show that one's controls.
    resetDataStore(); sessionStorage.clear(); localStorage.clear()
    vi.mocked(api.tileKept).mockClear()
    Object.assign(pinned, { kind: 'widget', content })
    render(<PinnedTiles />)
    await waitFor(async () => expect((await tileBody()).querySelector('iframe')).not.toBeNull())
    expect(api.tileKept, 'premise: which of the two draws it').toHaveBeenCalledTimes(reads)
    const refresh = await screen.findByRole('button', { name: 'Refresh tile' })
    const row = refresh.parentElement as HTMLElement
    // The widget's own controls are in the tile's row, beside Refresh and Remove.
    const expand = await screen.findByRole('button', { name: 'Expand' })
    expect(row.contains(expand), "the widget's controls stand in the tile's row").toBe(true)
    expect(row.contains(screen.getByRole('button', { name: 'Download as HTML' }))).toBe(true)
    expect(row.contains(screen.getByRole('button', { name: 'Remove from Home' }))).toBe(true)
    // A kept widget is saved and pinned already: taking it off is Remove from Home.
    expect(screen.queryByRole('button', { name: /Save as artifact|Saved — click to remove/ }), 'no Save on a saved widget').toBeNull()
    expect(screen.queryByRole('button', { name: /Pin to dashboard|Pinned to dashboard/ }), 'no Pin on a pinned widget').toBeNull()
    expect(row.querySelector('[data-widget-controls] [title]'), 'one kind of tooltip in the row').toBeNull()
    // No second box around the widget's own, and its name said rather than drawn as a second title.
    const card = refresh.closest('[data-pinned-tile]') as HTMLElement
    expect(card.className, 'no second box').not.toMatch(/\bborder\b|\brounded-lg\b/)
    expect(screen.getByText('Notes').className).toContain('sr-only')
  })

  // closest: the one-card case above, whose other side this and the two like it below are; not
  // extended because each of the three bodies is drawn by another component.
  it('a markdown body keeps the tile\'s box and title, having no card of its own', async () => {
    Object.assign(pinned, { kind: 'markdown', content: MD_BLOCK })
    render(<PinnedTiles />)
    const refresh = await screen.findByRole('button', { name: 'Refresh tile' })
    await waitFor(async () => expect((await tileBody()).querySelector('h2')).not.toBeNull())
    expect((refresh.closest('[data-pinned-tile]') as HTMLElement).className).toContain('rounded-lg')
    expect(screen.getByText('Notes').className).not.toContain('sr-only')
  })

  it('an HTML artifact stays in its sandboxed frame, and nothing in it is rendered as markdown', async () => {
    Object.assign(pinned, { kind: 'html', content: MD_BLOCK })
    render(<PinnedTiles />)
    await waitFor(async () => expect((await tileBody()).querySelector('iframe')).not.toBeNull())
    expect((await tileBody()).querySelector('h1, h2, h3, ul, strong')).toBeNull()
  })

  it('a genui body keeps the tile\'s box and title, having no card of its own', async () => {
    Object.assign(pinned, { kind: 'widget', content: '<widget kind="genui" title="Sales">\nb = Button(label: "Recheck sales", action: "refresh")\n</widget>' })
    render(<PinnedTiles />)
    const refresh = await screen.findByRole('button', { name: 'Refresh tile' })
    await screen.findByRole('button', { name: 'Recheck sales' })
    const card = refresh.closest('[data-pinned-tile]') as HTMLElement
    expect(card.className).toContain('rounded-lg')
    // The tile's own title, in its header row (the genui card names itself too).
    expect(within(refresh.parentElement as HTMLElement).getByText('Notes').className).not.toContain('sr-only')
  })

  it('an HTML page keeps the tile\'s box and title, and its frame keeps its own controls: it is a document, not a card', async () => {
    Object.assign(pinned, { kind: 'html', content: '<h1>Trip plan</h1><p>Ferry at 9.</p>' })
    render(<PinnedTiles />)
    const refresh = await screen.findByRole('button', { name: 'Refresh tile' })
    await waitFor(async () => expect((await tileBody()).querySelector('iframe')).not.toBeNull())
    const card = refresh.closest('[data-pinned-tile]') as HTMLElement
    expect(card.className, "a page keeps the tile's box").toContain('rounded-lg')
    expect(screen.getByText('Notes').className).not.toContain('sr-only')
    // Its frame is not hosted: its pill is its own, inside the body, not in the tile's row.
    const expand = await screen.findByRole('button', { name: 'Expand' })
    expect((refresh.parentElement as HTMLElement).contains(expand)).toBe(false)
  })
})

describe('a widget frame with no host keeps its own controls', () => {
  // closest: the HTML page above; not extended because its frame is still a tile's.
  it('shows Save as artifact, Pin to dashboard and Expand in its own pill', async () => {
    // In a chat, nothing hosts the widget, so its pill holds all three: the branch that leaves Save
    // and Pin out is the hosted one only (a tile on Home, which is saved and pinned already).
    render(<WidgetFrame html="<div><h3>World Clock</h3></div>" title="World Clock" slug="world-clock" />)
    expect(await screen.findByRole('button', { name: /^(Save as artifact|Saved — click to remove)$/ })).toBeTruthy()
    expect(screen.getByRole('button', { name: /^(Pin to dashboard|Pinned to dashboard)$/ })).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Expand' })).toBeTruthy()
  })
})

describe('a widget kept on Home keeps what is changed in it', () => {
  // closest: the frame test above; it draws the same tile, and nothing is changed in it there.
  const FAILED = "Couldn't load what you changed here. Refresh this tile to try again."
  const TOO_MUCH = Object.assign(new Error('A widget keeps at most 64 values and 32 KB.'), { status: 409, code: 'tile_keeps_too_much' })
  const NOT_THERE = Object.assign(new Error('view or tile not found'), { status: 404, code: 'tile_not_found' })

  beforeEach(() => {
    vi.clearAllMocks()
    toasts.length = 0
    // Not only stale: a tile painted from an earlier case would be the person's where this one's
    // is a proposal.
    resetDataStore(); sessionStorage.clear(); localStorage.clear()
    Object.assign(pinned, { kind: 'widget', content: '<input id="city">', added_by: 'user' })
  })

  const frame = () => waitFor(() => {
    const found = document.querySelector('iframe')
    if (!found) throw new Error('no frame yet')
    return found
  })
  /** What the widget's own script says when the person changed something in it. */
  const change = (from: HTMLIFrameElement, changes: Record<string, string | null>) => act(async () => {
    window.dispatchEvent(new MessageEvent('message', { data: { type: 'widget-keep', changes }, source: from.contentWindow }))
  })
  const press = async (label: string) => { await act(async () => { fireEvent.click(await screen.findByLabelText(label)) }) }
  const hide = async () => {
    Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true })
    try {
      await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
    } finally { delete (document as { visibilityState?: unknown }).visibilityState }
  }
  /** The saves sent in a way that outlives the page. */
  const partings = () => leaving.mock.calls.map(([, init]) => JSON.parse(String(init.body)))

  it('waits for what it keeps before it is drawn, and saves what changes', async () => {
    let answer = (_kept: Record<string, string>) => {}
    vi.mocked(api.tileKept).mockReturnValueOnce(new Promise((done) => { answer = done }))
    render(<PinnedTiles />)
    await waitFor(() => expect(api.tileKept).toHaveBeenCalledWith('overview', 'artifact:notes'))
    expect(document.querySelector('iframe'), 'not drawn as if it kept nothing').toBeNull()
    await act(async () => { answer({ 'field:city': 'Oslo' }) })
    await change(await frame(), { 'field:city': 'Bergen' })
    expect(api.keepInTile).toHaveBeenCalledWith('overview', expect.objectContaining({ ref: 'artifact:notes', changes: { 'field:city': 'Bergen' } }))
  })

  it('says when what it keeps could not be read, saves nothing over it, and reads it again on Refresh', async () => {
    vi.mocked(api.tileKept).mockRejectedValueOnce(new TypeError('Failed to fetch'))
    render(<PinnedTiles />)
    expect(await screen.findByText(FAILED)).toBeTruthy()
    await change(await frame(), { 'field:city': 'Bergen' })
    expect(api.keepInTile).not.toHaveBeenCalled()
    await press('Refresh tile')
    await waitFor(() => expect(screen.queryByText(FAILED)).toBeNull())
    await change(await frame(), { 'field:city': 'Bergen' })
    expect(api.keepInTile).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['it keeps too much', TOO_MUCH, "The last changes here aren't saved: A widget keeps at most 64 values and 32 KB."],
    ['the gateway is gone', new TypeError('Failed to fetch'), "The last changes here aren't saved. Trying again."],
  ])('says under the widget that the last changes are not saved when %s, until a save goes through', async (_when, failure, line) => {
    // The frame shows every change at once, so without the line this one would look saved.
    vi.mocked(api.keepInTile).mockRejectedValueOnce(failure)
    render(<PinnedTiles />)
    const drawn = await frame()
    await change(drawn, { 'field:city': 'Bergen' })
    expect((await screen.findByTestId('tile-unsaved')).textContent).toBe(line)
    expect(document.querySelector('iframe'), 'the widget stays as it is').toBe(drawn)
    await change(drawn, { 'field:city': 'Oslo' })
    await hide()
    expect(partings()).toEqual([expect.objectContaining({ changes: { 'field:city': 'Oslo' }, number: 2 })])
    await waitFor(() => expect(screen.queryByTestId('tile-unsaved')).toBeNull())
  })

  it.each<[string, (leave: () => void) => Promise<void>]>([
    ['is hidden', () => hide()],
    ['is closed', async () => { await act(async () => { window.dispatchEvent(new Event('pagehide')) }) }],
    ['shows something else', async (leave) => { leave() }],
  ])('saves what waits when Home %s', async (_how, go) => {
    const { unmount } = render(<PinnedTiles />)
    const drawn = await frame()
    await change(drawn, { 'field:city': 'Bergen' })
    await change(drawn, { 'field:city': 'Oslo' }) // waits out the gap after the first
    expect(api.keepInTile).toHaveBeenCalledTimes(1)
    await go(unmount)
    expect(partings()).toEqual([{ ref: 'artifact:notes', changes: { 'field:city': 'Oslo' }, page: expect.any(String), number: 2 }])
  })

  it('stays on the page with what is typed in it when a later read of the list or the widget fails', async () => {
    render(<PinnedTiles />)
    const drawn = await frame()
    await change(drawn, { 'field:city': 'Bergen' })
    await change(drawn, { 'field:city': 'Oslo' }) // waits
    vi.mocked(api.dashboardViews).mockRejectedValueOnce(new TypeError('Failed to fetch'))
    vi.mocked(api.artifact).mockRejectedValueOnce(Object.assign(new Error('HTTP 502'), { status: 502 }))
    await act(async () => { invalidateKeys('dashboard:views'); invalidateKeys('dashboard:tile:notes') })
    expect([api.dashboardViews, api.artifact].map((read) => vi.mocked(read).mock.calls.length)).toEqual([2, 2])
    expect(document.querySelector('iframe')).toBe(drawn)
    await hide()
    expect(partings().map((body) => body.changes)).toEqual([{ 'field:city': 'Oslo' }])
  })

  it('does not move under the hand when another client saved something in it', async () => {
    render(<PinnedTiles />)
    const drawn = await frame()
    const built = vi.spyOn(URL, 'createObjectURL')
    try {
      vi.mocked(api.tileKept).mockResolvedValue({ 'field:city': 'from the phone' })
      await act(async () => { invalidateKeys('dashboard:views'); invalidateKeys('dashboard:tile:notes') })
      expect(api.dashboardViews, 'premise: Home was read again').toHaveBeenCalledTimes(2)
      expect(document.querySelector('iframe')).toBe(drawn)
      expect(built, 'and its document is the one it had').not.toHaveBeenCalled()
      await press('Refresh tile') // the person asks for it
      await waitFor(() => expect(built).toHaveBeenCalled())
    } finally {
      built.mockRestore()
      vi.mocked(api.tileKept).mockResolvedValue({})
    }
  })

  it('with nothing to change in it is drawn without waiting for a read', async () => {
    pinned.content = '<table><tr><td>Tokyo</td></tr></table>'
    render(<PinnedTiles />)
    await frame()
    expect(api.tileKept).not.toHaveBeenCalled()
  })

  it('reads the list again when another client took it off Home', async () => {
    vi.mocked(api.tileKept).mockRejectedValueOnce(NOT_THERE)
    render(<PinnedTiles />)
    await waitFor(() => expect(api.dashboardViews).toHaveBeenCalledTimes(2))
  })

  it('is removed once, however often the button is pressed, and the button shows it', async () => {
    let answer = () => {}
    vi.mocked(api.resolveTile).mockReturnValueOnce(new Promise((done) => { answer = () => done({} as DashboardView) }))
    render(<PinnedTiles />)
    await frame()
    const button = screen.getByLabelText('Remove from Home')
    expect(button.getAttribute('aria-busy')).toBeNull()
    await press('Remove from Home')
    await press('Remove from Home')
    expect(api.resolveTile).toHaveBeenCalledTimes(1)
    expect(button.getAttribute('aria-busy')).toBe('true')
    await act(async () => { answer() })
    expect(document.querySelector('iframe')).toBeNull()
    expect(toasts.map((t) => t.message)).toEqual(['Removed “Notes” from Home.'])
  })

  it('is off the page when the gateway says it was off Home already', async () => {
    vi.mocked(api.resolveTile).mockRejectedValueOnce(NOT_THERE)
    render(<PinnedTiles />)
    await frame()
    await press('Remove from Home')
    await waitFor(() => expect(document.querySelector('iframe')).toBeNull())
    expect(toasts.map((t) => t.message)).toEqual(['Removed “Notes” from Home.'])
  })

  it('says in the notice, and only there, that a refused change goes with it', async () => {
    vi.mocked(api.keepInTile).mockRejectedValueOnce(TOO_MUCH)
    render(<PinnedTiles />)
    await change(await frame(), { 'field:city': 'Bergen' })
    await screen.findByTestId('tile-unsaved')
    await press('Remove from Home')
    await waitFor(() => expect(document.querySelector('iframe')).toBeNull())
    await act(async () => { await new Promise((r) => setTimeout(r, 0)) })
    expect(toasts.map((t) => t.message)).toEqual(['Removed “Notes” from Home. Its last changes may not be saved.'])
    expect(partings(), 'nothing is sent for a tile that is gone').toEqual([])
  })

  it('leaves Home with one press, what waits saved first, and Undo brings it back', async () => {
    render(<PinnedTiles />)
    const drawn = await frame()
    await change(drawn, { 'field:city': 'Bergen' })
    await change(drawn, { 'field:city': 'Oslo' }) // waits
    await press('Remove from Home')
    await waitFor(() => expect(toasts).toHaveLength(1))
    expect(api.keepInTile).toHaveBeenLastCalledWith('overview', expect.objectContaining({ changes: { 'field:city': 'Oslo' } }))
    expect(api.resolveTile).toHaveBeenCalledWith('overview', { ref: 'artifact:notes', keep: false })
    const [saved, removed] = [api.keepInTile, api.resolveTile].map((call) => vi.mocked(call).mock.invocationCallOrder.at(-1) ?? 0)
    expect(saved).toBeLessThan(removed)
    expect(api.tileKept, 'its values are not read for the removal').toHaveBeenCalledTimes(1)
    expect([toasts[0].message, toasts[0].action?.label]).toEqual(['Removed “Notes” from Home.', 'Undo'])
    // This gateway still lists the tile, as one does whose list was read just before.
    expect(document.querySelector('iframe'), 'off the page at once').toBeNull()

    await act(async () => { toasts[0].action?.run() })
    expect(api.restoreTile).toHaveBeenCalledWith('overview', 'artifact:notes')
    // Drawn anew from a fresh read, it saves again.
    await change(await frame(), { 'field:city': 'Bergen' })
    expect(api.tileKept).toHaveBeenCalledTimes(2)
    expect(api.keepInTile).toHaveBeenLastCalledWith('overview', expect.objectContaining({ changes: { 'field:city': 'Bergen' }, number: 1 }))
    expect(toasts).toHaveLength(1)
  })

  it('offers an Undo that failed again, until the gateway has nothing to put back', async () => {
    const forgotten = "This can't be undone any more. Pin the widget again instead."
    vi.mocked(api.restoreTile).mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockRejectedValueOnce(Object.assign(new Error(forgotten), { status: 409, code: 'tile_is_forgotten' }))
    render(<PinnedTiles />)
    await frame()
    await press('Remove from Home')
    await waitFor(() => expect(toasts).toHaveLength(1))
    await act(async () => { toasts[0].action?.run() })
    expect([toasts[1].message, toasts[1].action?.label]).toEqual(['Couldn\'t put “Notes” back on Home.', 'Try again'])
    expect(document.querySelector('iframe'), 'it is not back, so it is not shown').toBeNull()
    await act(async () => { toasts[1].action?.run() })
    expect(toasts.slice(2)).toEqual([{ message: `Couldn't put “Notes” back on Home: ${forgotten}` }])
  })

  it('says it when a change was made while the removal was under way', async () => {
    let answer = () => {}
    vi.mocked(api.resolveTile).mockReturnValueOnce(new Promise((done) => { answer = () => done({} as DashboardView) }))
    render(<PinnedTiles />)
    const drawn = await frame()
    await press('Remove from Home')
    vi.mocked(api.keepInTile).mockReturnValueOnce(new Promise(() => {})) // may come before or after it
    await change(drawn, { 'field:city': 'Bergen' })
    await act(async () => { answer() })
    expect(toasts.map((t) => t.message)).toEqual(['Removed “Notes” from Home. Its last changes may not be saved.'])
  })

  it('stays, says why, and can be removed again when the removal fails', async () => {
    vi.mocked(api.resolveTile).mockRejectedValueOnce(new Error('the store is read-only'))
    render(<PinnedTiles />)
    await frame()
    await press('Remove from Home')
    await waitFor(() => expect(toasts).toEqual([{ message: 'Couldn\'t remove “Notes” from Home: the store is read-only' }]))
    expect(document.querySelector('iframe')).not.toBeNull()
    await press('Remove from Home')
    await waitFor(() => expect(document.querySelector('iframe')).toBeNull())
  })

  it('a proposal keeps nothing: it is not asked for, and a failed answer to it is said', async () => {
    pinned.added_by = 'agent'
    render(<PinnedTiles />)
    await change(await frame(), { 'field:city': 'Bergen' })
    expect(api.tileKept).not.toHaveBeenCalled()
    expect(api.keepInTile).not.toHaveBeenCalled()
    vi.mocked(api.resolveTile).mockRejectedValueOnce(new TypeError('Failed to fetch'))
    await press('Dismiss proposal')
    await waitFor(() => expect(toasts).toEqual([{ message: 'Couldn\'t dismiss “Notes”.' }]))
  })
})
