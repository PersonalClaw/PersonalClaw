import { test, expect, type Page } from '@playwright/test'
import { gotoRoute } from './helpers'

// ── THE SCHEDULES LIST KEEPS ITS ROWS READABLE BESIDE ITS PANEL ──────────────────────────────────────
//
// Automations' list is a list page on the shared side panel (`ui/ListBesideDetail`): the automation you
// open slides out beside the list, and the list takes the rest of the room, never less than the 384 px
// it keeps (`LIST_MIN`). Its rows were squeezed when a panel opened beside them. jsdom lays nothing out,
// so this asks a browser: with an automation open at 1280 and at 1024, the list keeps its room, every
// row keeps its icon and a readable name, no row runs past the list, and the panel stays in the window.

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
  return page.evaluate(() => {
    const box = (el: Element | null): Box | null => {
      if (!el) return null
      const r = el.getBoundingClientRect()
      return { left: r.left, right: r.right, width: r.width }
    }
    const list = document.querySelector('[data-capability-list]')
    const rows = [...(list?.querySelectorAll('button[aria-label]') ?? [])]
      .filter((b) => b.closest('[data-capability-list]') === list && b.querySelector('.truncate'))
      .map((b) => ({ name: b.getAttribute('aria-label') ?? '', row: box(b)!, title: box(b.querySelector('.truncate'))! }))
    return {
      viewport: window.innerWidth,
      list: box(list),
      panel: box(document.querySelector('[data-list-panel]')),
      rows,
    }
  })
}

for (const [width, height] of [[1280, 900], [1024, 768]] as const) {
  test(`at ${width}: an open automation leaves the list its room, and every row readable`, async ({ page }) => {
    await pinTheList(page)
    await page.setViewportSize({ width, height })
    await gotoRoute(page, 'automations')
    await page.getByRole('button', { name: ROWS[2].name }).click()
    await expect(page.locator('[data-list-panel]')).toBeVisible()
    await page.waitForTimeout(600) // the slide
    const m = await measure(page)
    const report = JSON.stringify(m)
    expect(m.list, report).not.toBeNull()
    expect(m.panel, report).not.toBeNull()
    expect(m.list!.width, `the list keeps its 384 px: ${report}`).toBeGreaterThanOrEqual(383)
    expect(m.panel!.right, `the panel stays in the window: ${report}`).toBeLessThanOrEqual(m.viewport + 1)
    expect(m.list!.right, `the list stops where the panel starts: ${report}`).toBeLessThanOrEqual(m.panel!.left + 1)
    expect(m.rows.length, `every automation has its row: ${report}`).toBe(ROWS.length)
    for (const r of m.rows) {
      expect(r.row.right, `${r.name} runs past the list`).toBeLessThanOrEqual(m.list!.right + 1)
      expect(r.title.width, `${r.name}'s name is squeezed to ${Math.round(r.title.width)} px`).toBeGreaterThanOrEqual(120)
    }
  })
}
