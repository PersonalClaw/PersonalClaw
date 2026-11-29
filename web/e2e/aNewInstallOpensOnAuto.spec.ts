import { test, expect } from '@playwright/test'
import { gotoRoute } from './helpers'

// ── A new install opens on Auto ───────────────────────────────────────────────────────────────────
//
// The harness's gateway runs on a home made empty for the run: a new install. It stamps its document
// with the start mode Auto (`personalclaw/appearance_start.py`), settled at its own first start. The
// page the harness opens is `vite preview`'s copy of index.html, which only proxies the API to that
// gateway and carries no stamp, so a browser with no theme saved opens on Auto there too: the
// system's light or dark, from the inline script before it paints and from the theme provider once
// the app is up. The rows for an install that ran before, which opens on Dark, are the unit tests'
// (`theStoredThemeIsOnThePageBeforeItPaints.test.ts`, `test_a_new_install_starts_on_auto.py`).

test("the run's new home serves its document stamped Auto", async ({ request }) => {
  const port = process.env.PW_GATEWAY_PORT
  expect(port, "premise: the harness names its gateway's port (runPlaces.ts)").toBeTruthy()
  const html = await (await request.get(`http://localhost:${port}/`)).text()
  expect(html).toContain('<meta name="pclaw-start-mode" content="auto">')
})

for (const scheme of ['light', 'dark'] as const) {
  test.describe(`a ${scheme} system`, () => {
    test.use({ colorScheme: scheme })

    test(`a browser with no theme saved opens a new install ${scheme}`, async ({ page }) => {
      // Nothing saved: the sign-in's storage may carry a theme the setup page wrote.
      await page.addInitScript(() => { try { localStorage.removeItem('mode') } catch { /* ignore */ } })
      await gotoRoute(page, 'dashboard')
      const opened = await page.evaluate(() => ({
        mode: document.documentElement.dataset.mode,
        preference: document.documentElement.dataset.modePreference,
        light: document.documentElement.classList.contains('light'),
        saved: localStorage.getItem('mode'),
      }))
      expect(opened).toEqual({ mode: scheme, preference: 'auto', light: scheme === 'light', saved: 'auto' })
    })
  })
}
