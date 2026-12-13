// @tier deep — a browser journey: the Schedules list and its panel in the built app
import { test, expect, type Page } from '@playwright/test'
import { gotoRoute } from './helpers'

// ── THE SCHEDULES LIST KEEPS ITS ROWS READABLE BESIDE ITS PANEL ──────────────────────────────────────
//
// Automations' list is a list page on the shared side panel (`ui/ListBesideDetail`): the automation you
// open slides out beside the list, and the list takes the rest of the room, never less than the 384 px
// it keeps (`LIST_MIN`). Its rows were squeezed when a panel opened beside them. jsdom lays nothing out,
// so this asks a browser: with an automation open at 1280 and at 1440, the list keeps its room, every
// row keeps a readable name, no row runs past the list, and the panel stays in the window; at 1024,
// where the page beside the sidebar is under 840 px, the panel takes the list's place and Back
// brings the list back.

const SCHED = (n: number, name: string) => ({
  kind: 'schedule', id: `schedule:clock:e2e-${n}`, raw_id: `clock:e2e-${n}`, name, enabled: true,
  schedule: 'every day at 09:00', action: { provider: 'run-prompt', config: {} },
  last_run_ts: null, last_run_status: '', last_status: 'ok', run_count: 0, next_run_ts: null,
  author: '', read_only: false, broken: [], group: 'not_on_a_clock', rank: n,
})
const ROWS = [
  SCHED(1, 'Morning briefing from the reading digest'),
  SCHED(2, 'Nightly backup of the project notes'),
  SCHED(3, 'Weekly review of open pull requests across every repository'),
  SCHED(4, 'Inbox triage'),
  SCHED(5, 'Monthly invoice reminder for the studio'),
]

async function pinTheList(page: Page) {
  await page.route(/\/api\/triggers(\?.*)?$/, (route) =>
    route.request().method() === 'GET'
      ? route.fulfill({ json: { triggers: ROWS, server_tz: 'UTC', unreadable: [] } })
      : route.fallback())
}

type Box = { left: number; right: number; width: number }

async function measure(page: Page) {
  return page.evaluate((names) => {
    const box = (el: Element | null): Box | null => {
      if (!el) return null
      const r = el.getBoundingClientRect()
      return { left: r.left, right: r.right, width: r.width }
    }
    const list = document.querySelector('[data-capability-list]')
    // Each row is the box its overlay button sits in (the button is the row's name, drawn under its
    // content); the row's name is the truncating span inside it.
    const rows = [...(list?.querySelectorAll('button[aria-label]') ?? [])]
      .filter((b) => names.includes(b.getAttribute('aria-label') ?? ''))
      .map((b) => ({ b, row: b.parentElement }))
      .filter(({ row }) => row && row.closest('[data-capability-list]') === list && row.querySelector('.truncate'))
      .map(({ b, row }) => {
        const name = row!.querySelector<HTMLElement>('.truncate')!
        return { name: b.getAttribute('aria-label') ?? '', row: box(row)!, title: box(name)!, natural: name.scrollWidth, cut: name.scrollWidth > name.clientWidth + 1 }
      })
    return {
      viewport: window.innerWidth,
      list: box(list),
      panel: box(document.querySelector('[data-list-panel]')),
      rows,
    }
  }, ROWS.map((r) => r.name))
}

/** Opens the third automation by pressing its row, as a person does: on its name. The row's button is
 *  its tab stop and its name, an overlay drawn under the row's content (`ui/ListScaffold`'s ListRow),
 *  so a press aimed at the button lands on the row's text above it and never reaches the button. */
async function openOne(page: Page, width: number, height: number) {
  await pinTheList(page)
  await page.setViewportSize({ width, height })
  await gotoRoute(page, 'automations')
  await page.locator('[data-capability-list]').getByText(ROWS[2].name, { exact: true }).click()
  await expect(page.locator('[data-list-panel]')).toBeVisible()
  await page.waitForTimeout(600) // the slide
  return measure(page)
}

// Beside the sidebar, the page has 840 px or more from 1280 (`ListBesideDetail`'s BESIDE_FROM): the
// panel opens beside the list.
for (const [width, height] of [[1280, 900], [1440, 900]] as const) {
  test(`at ${width}: an open automation leaves the list its room, and every row readable`, async ({ page }) => {
    const m = await openOne(page, width, height)
    const report = JSON.stringify(m)
    expect(m.list, report).not.toBeNull()
    expect(m.panel, report).not.toBeNull()
    expect(m.list!.width, `the list keeps its 384 px: ${report}`).toBeGreaterThanOrEqual(383)
    expect(m.panel!.right, `the panel stays in the window: ${report}`).toBeLessThanOrEqual(m.viewport + 1)
    expect(m.list!.right, `the list stops where the panel starts: ${report}`).toBeLessThanOrEqual(m.panel!.left + 1)
    expect(m.rows.length, `every automation has its row: ${report}`).toBe(ROWS.length)
    for (const r of m.rows) {
      expect(r.row.right, `${r.name} runs past the list`).toBeLessThanOrEqual(m.list!.right + 1)
      // A name keeps 120 px, or the whole of itself when it is shorter ("Inbox triage" is 83).
      expect(r.title.width, `${r.name}'s name is squeezed to ${Math.round(r.title.width)} of its ${r.natural} px`)
        .toBeGreaterThanOrEqual(Math.min(120, r.natural) - 1)
    }
  })
}

// Under 840 px beside the sidebar (1024, with the sidebar open, leaves 828), there is no room for both:
// the panel takes the list's place, whole, and its Back returns to the list.
test('at 1024: an open automation takes the list\'s place, and Back brings the list back', async ({ page }) => {
  const m = await openOne(page, 1024, 768)
  const report = JSON.stringify(m)
  expect(m.list?.width ?? 0, `the list gives its place to the panel: ${report}`).toBe(0)
  expect(m.panel!.right, `the panel stays in the window: ${report}`).toBeLessThanOrEqual(m.viewport + 1)
  expect(m.panel!.width, `the panel takes the page's whole width: ${report}`).toBeGreaterThanOrEqual(800)
  await page.getByRole('button', { name: 'Back to automations' }).click()
  await expect(page.locator('[data-list-panel]')).toHaveCount(0)
  const back = await measure(page)
  expect(back.list!.width, `the list is back: ${JSON.stringify(back)}`).toBeGreaterThan(800)
  expect(back.rows.length).toBe(ROWS.length)
})
