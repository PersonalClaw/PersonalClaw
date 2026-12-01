/** An icon button is a 44 px target on a phone, and keeps its declared size on a desktop.
 *
 *  `ui/IconButton` drew its hit area at its drawn size, 20 to 40 px, so on a 390 px phone a chat's and
 *  a list's icon controls sat under the 44 x 44 a finger needs (UI review). Below the large breakpoint
 *  its box is now at least 44 px, with the glyph and its pressed face drawn at the declared size inside
 *  it, as a switch and a message's actions are. At 1280 every one is the size it declares. Read from a
 *  new chat, whose composer's Chat preferences, Hands-free voice and Send are icon buttons at every
 *  width, as the run's gateway answers it, and from the Projects list on the visual spec's fixed reads
 *  (whose icon controls show on a desktop); nothing is written.
 *
 *  A destination's tab strip is a target too: at 412 and 768 every tab the Capabilities strip shows
 *  is at least 44 px each way, as the Library's are, and so is the pill it folds to where six such
 *  tabs do not fit beside the corners. */
import { expect, test, type Page } from '@playwright/test'
import { FIXED_CLOCK } from './fixedClock'
import { gotoRoute } from './helpers'
import { PROJECTS_LIST, answerStubbedRead } from './stubbedReads'

const MIN = 44
const PREFS = 'Chat preferences'

/** Each page read, opened at *width* and ready. */
const PAGES: { name: string; open: (page: Page) => Promise<void> }[] = [
  {
    name: 'a new chat',
    open: async (page) => {
      await gotoRoute(page, 'chat')
      await expect(page.getByRole('button', { name: PREFS })).toBeVisible()
    },
  },
  {
    name: 'Projects',
    open: async (page) => {
      await page.clock.setFixedTime(new Date(FIXED_CLOCK.projects))
      for (const stub of PROJECTS_LIST) await page.route(stub.url, (r) => answerStubbedRead(stub, r))
      await gotoRoute(page, 'projects')
      await expect(page.getByRole('heading', { level: 2, name: /^Garden/ })).toBeVisible()
    },
  },
]

/** Every icon button shown: its name, its declared size and the box it takes. */
function iconButtons(page: Page) {
  return page.evaluate(() => [...document.querySelectorAll<HTMLElement>('[data-icon-button]')]
    .filter((el) => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden')
    .map((el) => {
      const r = el.getBoundingClientRect()
      return { name: el.getAttribute('aria-label') ?? '', size: Number(el.dataset.size), w: r.width, h: r.height }
    }))
}

for (const { name, open } of PAGES) {
  for (const width of [360, 390]) {
    test(`${name} at ${width}: every icon button is at least ${MIN} px each way`, async ({ page }) => {
      await page.setViewportSize({ width, height: 844 })
      await open(page)
      const shown = await iconButtons(page)
      if (name === 'a new chat') expect(shown.map((b) => b.name), 'premise: the composer\'s preferences is an icon button').toContain(PREFS)
      const small = shown.filter((b) => b.w < MIN - 0.5 || b.h < MIN - 0.5).map((b) => `${b.name} ${b.w}x${b.h}`)
      expect(small).toEqual([])
    })
  }

  test(`${name} at 1280: every icon button is the size it declares`, async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 900 })
    await open(page)
    const shown = await iconButtons(page)
    expect(shown.length, 'premise: the page shows icon buttons').toBeGreaterThan(0)
    const off = shown.filter((b) => Math.abs(b.w - b.size) > 0.5 || Math.abs(b.h - b.size) > 0.5).map((b) => `${b.name} ${b.w}x${b.h} (declares ${b.size})`)
    expect(off).toEqual([])
  })
}

/** What the Capabilities strip draws to tap: its tabs where they fit, else the one pill it folds to,
 *  each with its name and the box it takes. */
async function stripTargets(page: Page) {
  const boxes = (els: Element[]) => els
    .filter((el) => el.getClientRects().length > 0)
    .map((el) => {
      const r = el.getBoundingClientRect()
      return { name: el.getAttribute('aria-label') || el.textContent?.trim() || '', w: r.width, h: r.height }
    })
  const tabs = await page.getByRole('radiogroup', { name: 'Capabilities' }).getByRole('radio').evaluateAll(boxes)
  return tabs.length ? tabs : page.getByRole('button', { name: /^Capabilities: / }).evaluateAll(boxes)
}

for (const width of [412, 768]) {
  test(`the Capabilities strip at ${width}: every tab, or the pill it folds to, is at least ${MIN} px each way`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 })
    await gotoRoute(page, 'capabilities')
    const targets = await stripTargets(page)
    // Every tab where they fit, else the one pill it folds to: seven tabs since the Store became one
    // (`capabilityTabs.ts`), six before. A strip that draws only some of them is no premise.
    expect(targets.length === 1 || targets.length >= 6, `premise: the strip draws its tabs, or its one pill: ${targets.length}`).toBe(true)
    const small = targets.filter((t) => t.w < MIN - 0.5 || t.h < MIN - 0.5).map((t) => `${t.name} ${t.w}x${t.h}`)
    expect(small).toEqual([])
  })
}
