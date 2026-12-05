// @tier quick
/** The Library is a list page: the list takes the page, and the item you open slides out in the side
 *  panel beside it, named by its title once, with Expand and Close. With nothing open there is no
 *  panel and nothing standing in for one. A form or a tool the list opens (Manage tags, an add form,
 *  the set-up) takes the panel with its own heading and its own way back, and the panel adds none. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { answer, answers, resetGateway, route, row } from '../../test/libraryHarness'

vi.mock('../../lib/useChatSocket', () => ({ useChatSocket: () => {} }))
vi.mock('../../lib/api', async (orig) => {
  const { gatewayApi } = await import('../../test/libraryHarness')
  return { ...(await orig<typeof import('../../lib/api')>()), api: gatewayApi() }
})
const { LibraryPage } = await import('./LibraryPage')
const { resetDataStore } = await import('../../lib/data/store')

const NOTE = row('knowledge:k1', 'Router manual')

beforeEach(() => {
  resetDataStore(); resetGateway(); localStorage.clear()
  answers.knowledgeIntents = { intents: [] }
  answers.researchReports = { reports: [] }
  answers.knowledgeSources = { sources: [], kinds: [] }
  answers.intentCandidates = { total: 0 }
  answers.knowledgeTags = { tags: [] }
  answers.library = () => answer([NOTE])
})
afterEach(cleanup)

const panel = () => document.querySelector<HTMLElement>('[data-list-panel]')
function page(query: Record<string, string>) {
  const r = route(query)
  render(<LibraryPage sub="" navEpoch={0} query={query} setQuery={r.setQuery} navigate={r.navigate} />)
  return r
}

describe('the Library list and its panel', () => {
  it('with nothing open, the list takes the page: no panel, and nothing in its place', async () => {
    page({})
    await screen.findByRole('button', { name: /^Router manual/ })
    expect(panel()).toBeNull()
    expect(screen.queryByText('Pick an item to see it here.')).toBeNull()
  })

  it('an open item is in the panel, named by its title once, with Expand and Close', async () => {
    const r = page({ item: NOTE.ref })
    const region = await screen.findByRole('region', { name: 'Router manual' })
    expect(panel()!.contains(region)).toBe(true)
    expect(within(region).getAllByRole('heading', { name: 'Router manual' }), 'one heading, the panel\'s').toHaveLength(1)
    expect(within(region).getByRole('button', { name: 'Expand' })).toBeInTheDocument()
    fireEvent.click(within(region).getByRole('button', { name: 'Close' }))
    expect(r.state.query.item).toBeUndefined()
  })

  it('a tool the list opens takes the panel with its own heading and way back, and the panel adds none', async () => {
    page({ manage: 'tags' })
    const region = await screen.findByRole('region', { name: 'Manage tags' })
    expect(panel()!.contains(region)).toBe(true)
    expect(within(region).getByRole('button', { name: 'Close Manage tags' })).toBeInTheDocument()
    expect(within(region).queryByRole('button', { name: 'Close' }), 'no second Close').toBeNull()
    expect(within(region).getAllByRole('heading', { name: 'Manage tags' })).toHaveLength(1)
  })
})
