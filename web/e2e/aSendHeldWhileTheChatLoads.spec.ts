// @tier deep — a browser journey: a Send held across a reopened chat's load in the built app
import { test, expect, type Page } from '@playwright/test'
import { gotoRoute } from './helpers'
import { SCRIPTED } from '../playwright.config'

// ── A Send held down while a chat loads is sent when it is let go ────────────────────────────────
//
// A reopened chat skeletons its message area until its detail read lands, then shows its
// transcript. A person on a slow link presses Send while it loads and lets go once the transcript
// is up. The composer used to be built again at that moment, so the press went down on one Send and
// came up on another, no click fired, and the message stayed in the composer, unsent, with Send
// looking ready the whole time: 3 of 3 held presses lost in a browser. A plain click passed all
// along: Playwright's click is quick and retries on a replaced button, so only a press held across
// the moment shows it.
//
// Each case holds the chat's detail read after a reload, so the press and the moment it lands come
// in the order the case sets, and counts the POST /api/chat requests carrying the message.

const SECOND = 'Send this once the chat has loaded.'

async function onTheLoadingLayout(page: Page) {
  await gotoRoute(page, 'chat')
  const composer = page.getByRole('textbox', { name: 'Message input' })
  await composer.click()
  await composer.pressSequentially('Open a chat to come back to.', { delay: 2 })
  await page.getByRole('button', { name: 'Send message', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Regenerate', exact: true })).toBeVisible({ timeout: 30_000 })
  const key = page.url().split('#/chat/')[1]?.split(/[?&]/)[0] || ''
  expect(key, 'the first send named the chat in the address').not.toBe('')

  let holding = true
  let release!: () => void
  const released = new Promise<void>((resolve) => { release = () => { holding = false; resolve() } })
  await page.route(/\/api\/chat\/sessions\/[^/?]+(?:\?.*)?$/, async (route) => {
    const asked = decodeURIComponent(new URL(route.request().url()).pathname.split('/').pop() || '')
    if (route.request().method() === 'GET' && asked === key && holding) await released
    await route.continue()
  })
  const posts: string[] = []
  page.on('request', (r) => {
    if (r.method() === 'POST' && r.url().includes('/api/chat?ws=1') && (r.postData() || '').includes(SECOND)) posts.push(r.url())
  })
  await page.reload()
  const reply = page.getByText(SCRIPTED.reply, { exact: true })
  await expect(composer).toBeVisible()
  await expect(reply, 'precondition: the chat is still loading').toHaveCount(0)
  await composer.click()
  await composer.pressSequentially(SECOND, { delay: 2 })
  return { release, reply, posts, send: page.getByRole('button', { name: 'Send message', exact: true }) }
}

test.describe('a Send pressed while a chat loads', () => {
  test.describe.configure({ timeout: 90_000 })

  test('held down while it loads and let go once its transcript is up: sent, once', async ({ page }) => {
    const { release, reply, posts, send } = await onTheLoadingLayout(page)
    const box = (await send.boundingBox())!
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2)
    await page.mouse.down()
    release()
    await expect(reply, 'the transcript came while the press was held').toHaveCount(1, { timeout: 30_000 })
    await page.mouse.up()
    await expect.poll(() => posts.length, {
      message: 'the press went down on one Send and came up on another, and nothing was sent',
      timeout: 15_000,
    }).toBe(1)
  })

  test('clicked the moment it loads (the case a quick click always passed): sent, once', async ({ page }) => {
    const { release, posts, send } = await onTheLoadingLayout(page)
    release()
    await send.click()
    await expect.poll(() => posts.length, { message: 'the click sent nothing', timeout: 15_000 }).toBe(1)
  })
})
