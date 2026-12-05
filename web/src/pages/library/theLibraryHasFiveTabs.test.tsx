// @tier quick
/** The Library has five tabs: Artifacts, Memory, Files, Apps and More.
 *
 *  Artifacts is what the Library tab was, at the same address; Apps is the apps you installed; More
 *  holds the Power user view, its switch and its tabs, each at the address it always had. The
 *  switch is More's alone: Artifacts' header draws none. With the view off, More says what it adds
 *  and offers to turn it on. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { answer, answers, resetGateway, route, row } from '../../test/libraryHarness'

vi.mock('../../lib/useChatSocket', () => ({ useChatSocket: () => {} }))
vi.mock('../../lib/api', async (orig) => {
  const { gatewayApi } = await import('../../test/libraryHarness')
  return { ...(await orig<typeof import('../../lib/api')>()), api: gatewayApi() }
})
const { LibraryPage } = await import('./LibraryPage')
const { LIBRARY_TABS, libraryTabOf } = await import('./libraryTabs')
const { resetDataStore } = await import('../../lib/data/store')

beforeEach(() => {
  resetDataStore(); resetGateway(); localStorage.clear()
  answers.library = answer([row('knowledge:k1', 'Router manual')])
  answers.knowledgeIntents = { intents: [] }
  answers.researchReports = { reports: [] }
  answers.knowledgeStats = { items: 1, entities: 0, relations: 0, embeddings: { enabled: false } }
  answers.librarySettings = { power_user_view: false }
})
afterEach(cleanup)

const mount = (query: Record<string, string> = {}) => {
  const r = route(query)
  render(<LibraryPage sub="" navEpoch={0} query={r.state.query} setQuery={r.setQuery} navigate={r.navigate} />)
  return r
}

describe('the Library\'s tabs', () => {
  it('are Artifacts, Memory, Files, Apps and More, each at its address', () => {
    expect(LIBRARY_TABS.map((t) => [t.label, t.address])).toEqual([
      ['Artifacts', 'library'], ['Memory', 'memory'], ['Files', 'files'], ['Apps', 'apps'], ['More', 'library?view=more'],
    ])
  })

  it('More is its own address and every Power user tab\'s; the rest is each route\'s tab', () => {
    expect(libraryTabOf('library', {})).toBe('artifacts')
    expect(libraryTabOf('library', { view: 'more' })).toBe('more')
    for (const view of ['graph', 'items', 'tags', 'conflicts', 'decisions', 'settings']) expect(libraryTabOf('library', { view })).toBe('more')
    expect(libraryTabOf('knowledge', {})).toBe('artifacts')
    expect(libraryTabOf('apps', {})).toBe('apps')
    expect(libraryTabOf('files', {})).toBe('files')
  })
})

describe('the Power user view\'s switch is More\'s', () => {
  it('Artifacts\' header has none', async () => {
    mount()
    await screen.findByRole('button', { name: /^Router manual/ })
    expect(screen.getByRole('heading', { level: 1, name: 'Artifacts' })).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Power user view' })).toBeNull()
  })

  it('More, with the view off, says what it adds and offers to turn it on', async () => {
    mount({ view: 'more' })
    expect(await screen.findByRole('heading', { level: 1, name: 'More' })).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Power user view' })).toHaveAttribute('aria-pressed', 'false')
    expect(screen.getByText(/Adds the graph/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Turn on' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Router manual/ }), 'More is not the list').toBeNull()
  })
})
