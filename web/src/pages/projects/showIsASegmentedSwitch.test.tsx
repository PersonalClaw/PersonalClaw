/** The Projects list's Show (Active, Archived, All) is a segmented switch: three fixed choices, all
 *  in view, where a menu had to be opened to see them. */
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { resetDataStore } from '../../lib/data'
import { mountList, navigate, project } from '../../test/projectListHarness'

const GARDEN = project('p-garden', 'Garden')
const TAXES = project('p-taxes', 'Taxes 2025', { status: 'archived' })

beforeEach(() => { localStorage.clear(); sessionStorage.clear(); resetDataStore(); navigate.mockReset() })
afterEach(() => { resetDataStore() })

const cards = async () => (await screen.findAllByRole('heading', { level: 2 })).map((h) => h.textContent)

describe("the Projects list's Show", () => {
  it('is a switch of Active, Archived and All, on Active at rest', async () => {
    mountList({ projects: [GARDEN, TAXES], waiting: [], running: [] })
    const show = await screen.findByRole('radiogroup', { name: 'Show' })
    expect(within(show).getAllByRole('radio').map((r) => r.textContent)).toEqual(['Active', 'Archived', 'All'])
    expect(within(show).getByRole('radio', { name: 'Active' }).getAttribute('aria-checked')).toBe('true')
    expect(await cards()).toEqual(['Garden'])
  })

  it('draws an icon on each choice, so a short header can draw the icons alone and fold it', async () => {
    // With three words and no icons the switch could not give up its labels, and at 390 it took the
    // room the "Projects" title needed (e2e/theProjectsTitleReadsWholeOnAPhone.spec.ts).
    mountList({ projects: [GARDEN, TAXES], waiting: [], running: [] })
    const show = await screen.findByRole('radiogroup', { name: 'Show' })
    for (const r of within(show).getAllByRole('radio')) expect(r.querySelector('svg'), r.textContent ?? '').not.toBeNull()
  })

  it('lists the archived, then every project, as each is chosen', async () => {
    const user = userEvent.setup()
    mountList({ projects: [GARDEN, TAXES], waiting: [], running: [] })
    const show = await screen.findByRole('radiogroup', { name: 'Show' })
    await user.click(within(show).getByRole('radio', { name: 'Archived' }))
    await waitFor(async () => expect(await cards()).toEqual(['Taxes 2025']))
    await user.click(within(show).getByRole('radio', { name: 'All' }))
    await waitFor(async () => expect((await cards()).sort()).toEqual(['Garden', 'Taxes 2025']))
    await user.click(within(show).getByRole('radio', { name: 'Active' }))
    await waitFor(async () => expect(await cards()).toEqual(['Garden']))
  })
})
