// @tier quick
// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import { resetDataStore } from '../../lib/data'
import { NeedsYouHarness, waitingItem, waitingList } from '../../test/needsYouHarness'

// ── Needs you is one column of cards ────────────────────────────────────────────────────────────
//
// Each group's cards sit in one column, whether or not a panel is open, so opening one changes no
// card's shape but its width. Every card shows, however many wait: no group is cut behind a
// "Show all". Each card leads with its headline and one line under it, and its answers sit at its
// right edge while the list is 48rem wide or more, under its text below that (a panel beside the
// list leaves it narrower). The all-clear stands centred on the list's area. A focused card keeps
// an outline under forced colours, which drop its ring.

const waiting = vi.fn()
const skillProposals = vi.fn()
vi.mock('../../lib/api', async (orig) => ({
  ...(await orig<Record<string, unknown>>()),
  api: {
    waiting: () => waiting(),
    inboxOpen: () => Promise.resolve([]),
    skillProposals: () => skillProposals(),
    projects: () => Promise.resolve([]),
  },
}))
vi.mock('../../lib/useChatSocket', async (orig) => ({ ...(await orig<Record<string, unknown>>()), useChatSocket: () => {} }))

const proposals = (n: number) => Array.from({ length: n }, (_, i) => ({ id: `p${i}`, slug: `skill-${i}`, description: `Proposal ${i}`, created_at: `2026-11-13T09:0${i}:00Z` }))

beforeEach(() => {
  vi.clearAllMocks()
  resetDataStore()
  sessionStorage.clear()
  waiting.mockResolvedValue(waitingList([waitingItem({ consequence: 'asks', risk: '' })]))
  skillProposals.mockResolvedValue({ proposals: proposals(5), lastReview: null })
})
afterEach(() => { vi.restoreAllMocks() })

const group = (name: 'waiting' | 'review') => document.querySelector<HTMLElement>(`[data-need-group="${name}"]`)!
const classes = (el: Element) => el.className.split(/\s+/)
const reviewCards = () => within(group('review')).getAllByRole('button', { name: /^Show the details of / })

describe('one column', () => {
  it('with nothing open, each group is one column of cards, across the list', async () => {
    render(<NeedsYouHarness />)
    await waitFor(() => expect(group('waiting')).not.toBeNull())
    for (const g of [group('waiting'), group('review')]) {
      expect(classes(g)).toEqual(expect.arrayContaining(['flex', 'flex-col']))
      expect(g.className, 'no grid of columns').not.toMatch(/\bgrid(-cols)?\b/)
    }
    expect(classes(screen.getByRole('region', { name: 'Needs you' }))).toContain('w-full')
  })

  it('with a panel open, the same column, beside it', async () => {
    render(<NeedsYouHarness query={{ open: 'waiting:approval:appr-1' }} />)
    await screen.findByRole('region', { name: 'shell.run' })
    expect(classes(group('waiting'))).toEqual(expect.arrayContaining(['flex', 'flex-col']))
    expect(group('waiting').className).not.toMatch(/\bgrid(-cols)?\b/)
  })
})

describe('every card shows', () => {
  it('To review shows all of them beside what waits, with nothing to unfold', async () => {
    render(<NeedsYouHarness />)
    await waitFor(() => expect(reviewCards()).toHaveLength(5))
    expect(screen.queryByRole('button', { name: /^Show (all|fewer|the first)/ })).toBeNull()
  })

  it('past 25 waiting, every one of them', async () => {
    waiting.mockResolvedValue(waitingList(Array.from({ length: 30 }, (_, i) => waitingItem({
      id: `question:q${i}`, kind: 'question', consequence: 'asks', brief: { questions: [{ question: `Question ${i}` }] },
    }))))
    render(<NeedsYouHarness />)
    await screen.findByText('Question 29')
    expect(group('waiting').contains(screen.getByText('Question 29'))).toBe(true)
    expect(within(group('waiting')).getAllByRole('button', { name: /^Show the details of / })).toHaveLength(30)
    expect(screen.queryByRole('button', { name: /^Show (all|fewer|the first)/ })).toBeNull()
  })
})

describe('a card', () => {
  it('has one line under its headline', async () => {
    render(<NeedsYouHarness />)
    await waitFor(() => expect(reviewCards()).toHaveLength(5))
    for (const card of group('review').querySelectorAll<HTMLElement>('[data-need-card]')) {
      const summary = card.querySelector<HTMLElement>('[data-card-summary]')
      expect(summary, 'every card has its summary line').not.toBeNull()
      expect(summary!.textContent?.trim()).not.toBe('')
      expect(classes(summary!)).toContain('line-clamp-1')
    }
  })

  it('keeps its answers at its right edge from a 48rem list, and under its text below that', async () => {
    render(<NeedsYouHarness />)
    await waitFor(() => expect(reviewCards()).toHaveLength(5))
    for (const card of document.querySelectorAll<HTMLElement>('[data-need-card]')) {
      const answers = card.querySelector<HTMLElement>('[data-card-answers]')
      expect(answers, 'every open card has its answers').not.toBeNull()
      const row = answers!.parentElement!
      expect(classes(row), 'text and answers side by side from 48rem, stacked below it')
        .toEqual(expect.arrayContaining(['flex', 'flex-col', '@3xl:flex-row']))
      expect(classes(answers!)).toEqual(expect.arrayContaining(['@3xl:ml-auto', '@3xl:shrink-0']))
    }
  })

  it('the all-clear stands centred on the list’s area', async () => {
    waiting.mockResolvedValue(waitingList())
    skillProposals.mockResolvedValue({ proposals: [], lastReview: null })
    render(<NeedsYouHarness />)
    const said = await screen.findByText('Nothing needs you')
    const centred = said.closest('.place-items-center')
    expect(centred, 'the all-clear is in its centred area').not.toBeNull()
    expect(classes(centred!)).toEqual(expect.arrayContaining(['grid', 'flex-1']))
  })
})

describe('forced colours', () => {
  it('a focused card keeps an outline, since forced colours drop its ring', async () => {
    render(<NeedsYouHarness />)
    await waitFor(() => expect(group('waiting')).not.toBeNull())
    for (const card of document.querySelectorAll('[data-need-card]')) {
      expect(classes(card)).toEqual(expect.arrayContaining([
        'forced-colors:has-[>button:focus-visible]:outline-2', 'forced-colors:has-[>button:focus-visible]:outline-[Highlight]',
      ]))
    }
  })
})
