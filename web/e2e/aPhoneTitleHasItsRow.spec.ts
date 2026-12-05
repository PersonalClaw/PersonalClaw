// @tier deep — a browser journey: a phone-width page in the built app
import { test, expect, type Page } from '@playwright/test'
import { gotoRoute } from './helpers'
import { idleRunState } from '../src/lib/workPhase'

// ── On a phone, the page's title has its row ─────────────────────────────────────────────────────
//
// At 390 px Home's greeting read "Goo…" and a chat's title "A plan for …" (the UI review's F10,
// `coord/review/ui-review-2026-11/shots/home-390-dark-title-truncated.jpg`): the shell's corner
// cluster floats over the right of the header row, so a row between the corners left the title the
// band's leftover, and a row below them owed the title a third of it.
//
// Under 640 px every bar's row is now below the corners, and a title keeps 60% of its row before the
// cluster's controls fold into `…` (`ui/TopBar.tsx` PHONE_MAX, `ui/HeaderActions.tsx`
// PHONE_TITLE_SHARE). jsdom lays nothing out, so this asks a real browser, at 390 and 360 px.

const WIDTHS = [390, 360] as const

const KEY = 'phone-title-1790000000'
const TITLE = 'A plan for the reading digest, the garden sensors and the newsletter that goes out on Fridays'
const DETAIL = {
  key: KEY,
  title: TITLE,
  messages: [
    { role: 'user', content: 'Write the newsletter.', ts: '2026-09-26T09:00:00+00:00' },
    { role: 'assistant', content: 'Here is a short version.', ts: '2026-09-26T09:00:20+00:00' },
  ],
  run_state: idleRunState(KEY),
  queue: [],
  task_mode: 'agent',
  approval: 'normal',
  memory_mode: 'persistent',
}

async function pinTheChat(page: Page): Promise<void> {
  await page.route(`**/api/chat/sessions/${KEY}?all=1`, (route) =>
    route.request().method() === 'GET'
      ? route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(DETAIL) })
      : route.fallback())
}

/** The header row, its title slot and the shell's corner cluster, read in one layout pass. */
async function readRow(page: Page, title: string) {
  return page.evaluate((sel) => {
    const header = document.querySelector('header')
    if (!header) throw new Error('no <header>')
    const left = header.querySelector<HTMLElement>('[data-header-left]')
    const name = header.querySelector<HTMLElement>(sel)
    const corner = document.querySelector<HTMLElement>('[data-shell-corner-cluster]')
    if (!left || !name || !corner) throw new Error(`missing: ${[!left && 'title slot', !name && 'title', !corner && 'corner'].filter(Boolean).join(', ')}`)
    const pad = (el: HTMLElement) => { const s = getComputedStyle(el); return parseFloat(s.paddingLeft) + parseFloat(s.paddingRight) }
    const row = left.parentElement as HTMLElement
    return {
      stacked: header.hasAttribute('data-stacked'),
      rowInner: row.getBoundingClientRect().width - pad(row),
      slot: left.getBoundingClientRect().width,
      truncated: name.scrollWidth > name.clientWidth + 1,
      nameTop: name.getBoundingClientRect().top,
      cornerBottom: corner.getBoundingClientRect().bottom,
    }
  }, title)
}

test.describe('on a phone, the page title has its row', () => {
  for (const width of WIDTHS) {
    test(`🔴 ${width}px — Home's greeting is whole, under the corner cluster`, async ({ page }) => {
      await page.setViewportSize({ width, height: 800 })
      await gotoRoute(page, 'dashboard')
      const h1 = page.locator('header [data-header-left] h1')
      await expect(h1, 'Home never opened').toHaveText(/^Good (morning|afternoon|evening)/)
      const r = await readRow(page, '[data-header-left] h1')
      expect(r.stacked, 'the row is under the shell corners').toBe(true)
      expect(r.nameTop, 'the greeting sits below the corner cluster, not beside it').toBeGreaterThanOrEqual(r.cornerBottom - 1)
      expect(r.truncated, `the greeting is cut to "…" at ${width}px`).toBe(false)
    })

    test(`🔴 ${width}px — a chat's long title keeps 60% of its row`, async ({ page }) => {
      await page.setViewportSize({ width, height: 800 })
      await pinTheChat(page)
      await gotoRoute(page, `chat/${KEY}`)
      await expect(page.locator('header [data-type="title-l"]'), 'the chat never opened').toHaveText(TITLE)
      const r = await readRow(page, '[data-type="title-l"]')
      expect(r.stacked, 'the row is under the shell corners').toBe(true)
      // The slot (back, title, regenerate) is owed 60% of the row; a pixel or two of rounding.
      expect(r.slot, `the title slot is ${Math.round(r.slot)} of ${Math.round(r.rowInner)} px at ${width}px`)
        .toBeGreaterThanOrEqual(Math.round(r.rowInner * 0.6) - 2)
    })
  }
})
