// @tier quick
/** What a source brings in is listed, or only found, by its kind unless its switch says: the new
 *  source form and the edit form send `listed` only when it changes, and `null` when it is set back
 *  to its kind's; the switch's words are its label; a feed's row reads "On by default"; the Library's
 *  count line and empty list name the source it is narrowed to; a tag's link counts what it opens,
 *  and a tag on indexed files only says so; Library settings counts what search reaches beside what
 *  the Library lists, the re-index's waiting files and the graph's untaken names included; removing
 *  a folder whose files the Library doesn't list says search still finds them; a home with only
 *  indexed files keeps its search and its upkeep, and so does an empty list whose stats read failed;
 *  an indexed file opened by its address previews, and a failed read of it says so; and a tag or a
 *  source's files picked from the pane clear the filters and the old address. */
// closest: everySetUpIsInTheRegularView.test.tsx; not extended because that walks through each set-up,
// and this is about what the Library lists and what it only finds
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { answer, answers, calls, resetGateway, route, row } from '../../test/libraryHarness'

const confirmed = vi.hoisted(() => [] as unknown[][])
vi.mock('../../ui/dialog', async (orig) => ({
  ...(await orig<typeof import('../../ui/dialog')>()),
  confirmDestructive: (...args: unknown[]) => { confirmed.push(args); return Promise.resolve(false) },
}))
vi.mock('../../lib/useChatSocket', () => ({ useChatSocket: () => {} }))
vi.mock('../../lib/api', async (orig) => {
  const { gatewayApi } = await import('../../test/libraryHarness')
  return { ...(await orig<typeof import('../../lib/api')>()), api: gatewayApi() }
})
const { SourceCreatePage } = await import('../knowledge/SourceCreatePage')
const { SetupPane } = await import('./setup/SetupPane')
const { SetupPanel } = await import('./setup/SetupPanel')
const { TagManager } = await import('../knowledge/TagManager')
const { LibrarySettingsPanel } = await import('./LibrarySettingsPanel')
const { LibraryPage } = await import('./LibraryPage')
const {
  countLine, itemsAndFiles, noRows, processAllBody, readingAgainWords, removeSourceBody, waitingWords,
} = await import('./libraryWords')
const { resetDataStore } = await import('../../lib/data/store')

const DIR_KIND = {
  provider: 'watched-dir', display_name: 'Watched folder', kind: 'dir', form: 'dir', previewable: false,
  poll_interval_secs: 300, listed_by_default: false,
}
const FEED_KIND = {
  provider: 'watched-feed', display_name: 'Watched feed', kind: 'feed', form: 'feed', previewable: false,
  poll_interval_secs: 1800, formats: ['rss'], presets: [], listed_by_default: true,
}
const SOURCE = {
  budget: {}, revision: 'v1', enrichment: 'full', poll_interval_secs: 3600, enabled: true, poll_every_secs: 3600,
  enrolled: true, last_poll_at: null, remediation: { kind: '', guidance: '', detail: '', action: '' },
}
const FOLDER = {
  ...SOURCE, id: 's2', name: 'Notes folder', provider: 'watched-dir', kind: 'dir', spec: { path: '/notes' }, item_type: '',
  listed: null, lists_its_files: false, listed_by_default: false,
}
const FEED = {
  ...SOURCE, id: 's1', name: "Simon's blog", provider: 'watched-feed', kind: 'feed', spec: { url: 'https://simon.example/feed' },
  item_type: 'bookmark', listed: null, lists_its_files: true, listed_by_default: true,
}
const WORDS = 'List what it brings in'

beforeEach(() => {
  resetDataStore(); resetGateway(); confirmed.length = 0
  answers.knowledgeSources = { sources: [FOLDER, FEED], kinds: [DIR_KIND, FEED_KIND] }
  answers.createKnowledgeSource = { source: FOLDER }
  answers.updateKnowledgeSource = { source: FOLDER }
})
afterEach(cleanup)

const press = async (name: string | RegExp) => { await userEvent.click(await screen.findByRole('button', { name })) }
const switchOn = () => screen.getByRole('switch', { name: WORDS }).getAttribute('aria-checked')
const created = () => (calls.createKnowledgeSource?.[0]?.[0] ?? {}) as Record<string, unknown>
const saved = (at: number) => (calls.updateKnowledgeSource?.[at]?.[1] ?? {}) as Record<string, unknown>

/** The new source form for *tile*, filled in with *field* set to *value*. */
async function newSource(tile: string, field: string, value: string) {
  render(<SourceCreatePage onBack={vi.fn()} onCreated={vi.fn()} />)
  await press(tile)
  await userEvent.type(screen.getByRole('textbox', { name: 'Name' }), 'Notes')
  await userEvent.type(screen.getByRole('textbox', { name: field }), value)
}
const startWatching = async () => {
  await press(/Start watching/)
  await waitFor(() => expect(calls.createKnowledgeSource).toHaveLength(1))
}
const edit = (id: string) => render(<SetupPane setup={`source:${id}`} nav={{ form: vi.fn(), item: vi.fn() }} onClose={vi.fn()} />)

describe('a new source', () => {
  it('🔑 a folder is off by default, its words turn it on, and the save sends listed', async () => {
    await newSource('Watched folder', 'Folder', '/notes')
    expect(screen.getByText('Off by default: search still finds them')).toBeTruthy()
    expect(switchOn()).toBe('false')
    await userEvent.click(screen.getByText(WORDS))
    expect(switchOn(), 'the words beside the switch are its label').toBe('true')
    await startWatching()
    expect(created()).toEqual(expect.objectContaining({ provider: 'watched-dir', listed: true }))
  })

  it('🔑 a folder left as its kind says sends no listed', async () => {
    await newSource('Watched folder', 'Folder', '/notes')
    await startWatching()
    expect(created()).not.toHaveProperty('listed')
  })

  it('🔑 a feed is on by default and sends no listed while it stays on', async () => {
    await newSource('Watched feed', 'Feed URL', 'https://simon.example/feed')
    expect(screen.getByText('On by default')).toBeTruthy()
    expect(switchOn()).toBe('true')
    await startWatching()
    expect(created()).not.toHaveProperty('listed')
  })

  it('🔑 a feed turned off sends listed false', async () => {
    await newSource('Watched feed', 'Feed URL', 'https://simon.example/feed')
    await userEvent.click(screen.getByRole('switch', { name: WORDS }))
    await startWatching()
    expect(created()).toEqual(expect.objectContaining({ provider: 'watched-feed', listed: false }))
  })
})

describe('a source edited', () => {
  it('🔑 a folder saved unchanged sends no listed, and turned on sends true', async () => {
    edit('s2')
    expect(await screen.findByText('Off by default: search still finds them')).toBeTruthy()
    await press('Save')
    await waitFor(() => expect(calls.updateKnowledgeSource).toHaveLength(1))
    expect(saved(0)).not.toHaveProperty('listed')
    await userEvent.click(screen.getByRole('switch', { name: WORDS }))
    await press('Save')
    await waitFor(() => expect(calls.updateKnowledgeSource).toHaveLength(2))
    expect(saved(1)).toEqual(expect.objectContaining({ listed: true }))
  })

  it('🔑 a folder set to list, turned back off, sends null: its kind decides again', async () => {
    answers.knowledgeSources = { sources: [{ ...FOLDER, listed: true, lists_its_files: true }], kinds: [DIR_KIND] }
    edit('s2')
    await userEvent.click(await screen.findByRole('switch', { name: WORDS }))
    await press('Save')
    await waitFor(() => expect(calls.updateKnowledgeSource).toHaveLength(1))
    expect(saved(0)).toEqual(expect.objectContaining({ listed: null }))
  })

  it('🔑 a feed set off reads "On by default", and its words turn it back to null', async () => {
    answers.knowledgeSources = { sources: [{ ...FEED, listed: false, lists_its_files: false }], kinds: [FEED_KIND] }
    edit('s1')
    expect(await screen.findByText('On by default')).toBeTruthy()
    expect(switchOn()).toBe('false')
    await userEvent.click(screen.getByText(WORDS))
    await press('Save')
    await waitFor(() => expect(calls.updateKnowledgeSource).toHaveLength(1))
    expect(saved(0)).toEqual(expect.objectContaining({ listed: null }))
  })

  it('🔑 a feed row reads "On by default" with its switch on', async () => {
    answers.knowledgeSources = { sources: [FEED], kinds: [FEED_KIND] }
    render(<SetupPanel nav={{ form: vi.fn(), item: vi.fn(), files: vi.fn() }} onClose={vi.fn()} />)
    expect(await screen.findByText('On by default')).toBeTruthy()
    expect(screen.getByRole('switch', { name: `${WORDS}: ${FEED.name}` }).getAttribute('aria-checked')).toBe('true')
  })
})

describe('the Library names the source it is narrowed to', () => {
  it('🔑 the count line says which source, with Clear', () => {
    expect(countLine({ query: { source: 's2' }, data: answer([], { total: 3 }), projectName: '', sourceName: 'Notes folder', wordsOnly: false }))
      .toEqual({ lead: '3 items from Notes folder', actions: [{ key: 'clear', label: 'Clear' }] })
    expect(countLine({ query: { source: 's2' }, data: answer([], { total: 1 }), projectName: '', wordsOnly: false }).lead)
      .toBe('1 item from this source')
  })

  it('🔑 the empty list says which source, and a search in it offers Search everything', () => {
    expect(noRows({ source: 's2' }, '', 'Notes folder'))
      .toEqual({ title: 'Nothing from Notes folder yet.', actions: [{ key: 'clear-filters', label: 'Clear filters' }] })
    expect(noRows({ q: 'plan', source: 's2' }, '').actions.map((a) => a.key), 'a source narrows the list')
      .toEqual(['search-everything', 'clear-filters'])
  })
})

describe('a count says what its link opens', () => {
  it('🔑 a tag link counts the items the Library lists under it', async () => {
    answers.knowledgeTagTree = [
      { id: 1, name: 'ops', parent_id: null, parent_name: null, usage_count: 3, listed_count: 1, reports: [] },
      { id: 2, name: 'code', parent_id: null, parent_name: null, usage_count: 2, listed_count: 0, reports: [] },
    ]
    const filter = vi.fn()
    render(<TagManager onFilter={filter} />)
    await userEvent.click(await screen.findByLabelText('Show the 1 item tagged ops'))
    expect(filter).toHaveBeenCalledWith('ops')
    expect(screen.queryByLabelText(/tagged code/), 'a tag on indexed files only opens nothing').toBeNull()
    expect(screen.getByText('2 indexed files'), 'a tag on indexed files only says what it is on').toBeTruthy()
  })

  it('🔑 Library settings counts what search reaches beside what the Library lists', async () => {
    answers.knowledgeStats = { items: 0, indexed_items: 3, entities: 0, relations: 0, embeddings: { enabled: false } }
    answers.library = answer([])
    answers.knowledgeConflicts = { conflicts: [] }
    const processAll = vi.fn()
    render(<LibrarySettingsPanel navigate={vi.fn()} openTab={vi.fn()} filterItems={vi.fn()} processAll={processAll}
      reindex={{ job: null, start: vi.fn(), starting: false }} />)
    expect(await screen.findByText('0 in your library, and 3 indexed files search can reach')).toBeTruthy()
    expect(screen.queryByText('Nothing in your library yet.')).toBeNull()
    await press('Process everything again…')
    expect(processAll).toHaveBeenCalled()
  })

  it('🔑 Library settings names the waiting files and the untaken names by what the Library lists', async () => {
    const tally = (failed: number) => ({ ran: 2, failed, running: 0, skipped: 0, not_run: 0 })
    answers.knowledgeStats = {
      items: 2, indexed_items: 3, entities: 0, relations: 0,
      embeddings: { enabled: true, embedded_items: 2, stale_items: 0, stale_indexed_items: 3 },
      enrichment: { model_available: false, entities: tally(1), entities_listed: tally(0) },
    }
    answers.library = answer([row('knowledge:k1', 'Router manual'), row('knowledge:k2', 'Garden plan')])
    answers.knowledgeConflicts = { conflicts: [] }
    render(<LibrarySettingsPanel navigate={vi.fn()} openTab={vi.fn()} filterItems={vi.fn()} processAll={vi.fn()}
      reindex={{ job: null, start: vi.fn(), starting: false }} />)
    expect(await screen.findByText('On · 2 of 2 ready. 3 indexed files are waiting.')).toBeTruthy()
    expect(screen.getByText('Not taken yet from 1 indexed file. Taking them needs a model.')).toBeTruthy()
  })

  it('🔑 a tally with no listed half reads as it did', async () => {
    answers.knowledgeStats = {
      items: 27, entities: 0, relations: 0, embeddings: { enabled: false },
      enrichment: { model_available: false, entities: { ran: 0, failed: 27, running: 0, skipped: 0, not_run: 0 } },
    }
    answers.library = answer([row('knowledge:k1', 'Router manual')], { total: 27 })
    answers.knowledgeConflicts = { conflicts: [] }
    render(<LibrarySettingsPanel navigate={vi.fn()} openTab={vi.fn()} filterItems={vi.fn()} processAll={vi.fn()}
      reindex={{ job: null, start: vi.fn(), starting: false }} />)
    expect(await screen.findByText('Not taken yet from 27 items. Taking them needs a model.')).toBeTruthy()
  })
})

describe('the words for what the Library lists and what search finds', () => {
  it('🔑 each count names listed items and indexed files, and leaves a part of 0 out', () => {
    expect(itemsAndFiles(20, 5000)).toBe('20 items and 5,000 indexed files')
    expect(itemsAndFiles(0, 1)).toBe('1 indexed file')
    expect(waitingWords(2, 0)).toBe('2 items are waiting.')
    expect(waitingWords(0, 1)).toBe('1 indexed file is waiting.')
    expect(readingAgainWords(0)).toBe('Nothing was waiting to be read.')
    expect(readingAgainWords(7, 5)).toBe('Reading 2 items and 5 indexed files again. You can keep working.')
    expect(processAllBody(0)).not.toContain('indexed')
    expect(processAllBody(3)).toContain('the 3 indexed files your sources brought in included')
  })

  it('🔑 removing a folder whose files the Library does not list says search still finds them', async () => {
    expect(removeSourceBody(true)).toBe('It stops bringing new items in. What it already added stays in your library.')
    answers.knowledgeSources = { sources: [FOLDER], kinds: [DIR_KIND] }
    render(<SetupPanel nav={{ form: vi.fn(), item: vi.fn(), files: vi.fn() }} onClose={vi.fn()} />)
    await userEvent.click(await screen.findByRole('button', { name: `More for ${FOLDER.name}` }))
    await userEvent.click(await screen.findByText('Remove…'))
    await waitFor(() => expect(confirmed).toHaveLength(1))
    expect(confirmed[0][1]).toBe(removeSourceBody(false))
    expect(String(confirmed[0][1])).toContain('Search still finds what it already added')
    expect(calls.deleteKnowledgeSource, 'a No removes nothing').toBeUndefined()
  })
})

describe('the Library page beside indexed files', () => {
  beforeEach(() => {
    localStorage.clear()
    answers.knowledgeIntents = { intents: [] }
    answers.researchReports = { reports: [] }
    answers.intentCandidates = { total: 0 }
  })
  const mount = (query: Record<string, string> = {}) => {
    const r = route(query)
    render(<LibraryPage sub="" navEpoch={0} query={r.state.query} setQuery={r.setQuery} navigate={r.navigate} />)
    return r
  }

  it('🔑 a home with only indexed files keeps its search and its upkeep, and says search finds them', async () => {
    answers.library = answer([])
    answers.knowledgeStats = { items: 0, indexed_items: 5000, entities: 0, relations: 0, embeddings: { enabled: false } }
    mount()
    expect(await screen.findByText('Nothing listed yet')).toBeTruthy()
    expect(screen.getByText('Search finds the 5,000 files your sources brought in.')).toBeTruthy()
    expect(screen.queryByText('Your library is empty')).toBeNull()
    expect(screen.getAllByLabelText('Search your library').length).toBeGreaterThan(0)
    await userEvent.click(screen.getByRole('button', { name: 'More actions' }))
    const again = screen.getAllByText('Process everything again…').map((el) => el.closest('button, [role="menuitem"]')).find(Boolean)
    expect(again, 'the row is drawn').toBeTruthy()
    expect(again?.getAttribute('aria-disabled') === 'true' || (again as HTMLButtonElement).disabled).toBe(false)
  })

  it('🔑 an indexed file opened by its address previews from its own read, and says the Library does not list it', async () => {
    answers.library = (p?: { item?: string }) => answer(p?.item ? [row('knowledge:k9', 'Router manual')] : [row('knowledge:k1', 'Garden plan')])
    mount({ item: 'knowledge:k9' })
    expect(await screen.findByText('Found by search; your Library doesn’t list this source’s files.')).toBeTruthy()
    expect(screen.queryByText('Not in your library')).toBeNull()
    expect(calls.library?.some(([p]) => (p as { item?: string } | undefined)?.item === 'knowledge:k9')).toBe(true)
  })

  it('🔑 an address whose own read fails says the item could not load, not that the Library lacks it', async () => {
    answers.library = (p?: { item?: string }) => (p?.item ? Promise.reject(new Error('no answer')) : answer([row('knowledge:k1', 'Garden plan')]))
    mount({ item: 'knowledge:k9' })
    expect(await screen.findByText(/Couldn.t load your item/)).toBeTruthy()
    expect(screen.queryByText('Not in your library')).toBeNull()
    expect(screen.queryByText('Nothing in your library has this address.')).toBeNull()
  })

  it('🔑 an empty list whose stats read failed keeps its search and its upkeep', async () => {
    answers.library = answer([])
    answers.knowledgeStats = new Error('no answer')
    mount()
    expect(await screen.findByText('Your library is empty')).toBeTruthy()
    await waitFor(() => expect(screen.getAllByLabelText('Search your library').length).toBeGreaterThan(0))
    await userEvent.click(screen.getByRole('button', { name: 'More actions' }))
    const again = screen.getAllByText('Process everything again…').map((el) => el.closest('button, [role="menuitem"]')).find(Boolean)
    expect(again, 'the row is drawn').toBeTruthy()
    expect(again?.getAttribute('aria-disabled') === 'true' || (again as HTMLButtonElement).disabled).toBe(false)
  })

  it('🔑 a tag picked in Manage tags clears the source the list was narrowed to', async () => {
    answers.library = answer([row('knowledge:k1', 'Garden plan')])
    answers.knowledgeTagTree = [{ id: 1, name: 'ops', parent_id: null, parent_name: null, usage_count: 1, listed_count: 1, reports: [] }]
    const r = mount({ manage: 'tags', source: 's2' })
    await userEvent.click(await screen.findByLabelText('Show the 1 item tagged ops'))
    expect(r.setQuery).toHaveBeenLastCalledWith(expect.objectContaining({ manage: null, q: null, source: null, tag: 'ops' }))
  })

  it('🔑 Show what it brought in, from the old Intents address, leaves that address for the list', async () => {
    answers.library = answer([row('knowledge:k1', 'Garden plan')])
    answers.knowledgeSources = { sources: [FOLDER], kinds: [DIR_KIND] }
    const r = mount({ view: 'intents' })
    await press('Show what it brought in')
    expect(r.setQuery).toHaveBeenLastCalledWith(expect.objectContaining({ setup: null, view: null, intent: null, tag: null, source: 's2' }))
  })
})
