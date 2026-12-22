// @vitest-environment jsdom
// @tier deep — past the quick budget, like its sibling installedAppSaysWhyItStopped
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, cleanup, waitFor, within } from '@testing-library/react'
import type { AppSummary } from '../../lib/api'

// ── An app's panel says its running backend refuses the gateway's signed requests ──────────────
//
// A backend that answers every request the gateway signs with 401 (an app built on an SDK that
// does not read the key the gateway hands it, or one that kept an old key) ran on, and the panel
// said only "running on port …" while each of its pages and routes failed. The gateway now marks
// the app when its running backend refuses a signed request, and the panel says the gateway's
// sentence beneath the port. It says what was seen, not why.
//
// Only the API is mocked; the Library and its detail panel are the shipped components.

const REFUSED =
  "The app's backend refused PersonalClaw's signed requests and may need an update or a restart."

function app(over: Partial<AppSummary> = {}): AppSummary {
  return {
    name: 'fixture-feeds', displayName: 'Fixture Feeds', version: '0.1.0',
    description: 'Reads feeds.',
    enabled: true, origin: 'local', source: '/apps/fixture-feeds', icon: '', hasBackend: true,
    hasUI: false, uiPages: [], isProvider: false, providerType: '', hasConfig: false,
    permissions: {}, tags: [], backendRunning: true, backendPort: 8798, disclosure: null,
    ...over,
  }
}

async function openInLibrary(apps: AppSummary[]) {
  vi.doMock('../../lib/api', async (orig) => ({
    ...(await orig<Record<string, unknown>>()),
    api: {
      apps: () => Promise.resolve([...apps]),
      appCatalog: () => Promise.resolve({ bundled: [], gitSources: [], localSources: [], localApps: [], remoteApps: [], gitApps: [] }),
    },
  }))
  const { AppsSection } = await import('./AppsSection')
  render(<AppsSection query={{ view: 'library', open: apps[0].name }} setQuery={() => {}} navigate={() => {}} />)
  await waitFor(() => expect(screen.getByRole('button', { name: /Deactivate/ })).toBeTruthy())
}

beforeEach(() => {
  vi.resetModules()
  sessionStorage.clear()
  vi.doMock('../../lib/useChatSocket', () => ({ useChatSocket: () => {} }))
})
afterEach(() => { cleanup(); vi.restoreAllMocks() })

describe("an app's panel, for a running backend that refuses the gateway", () => {
  it("says the gateway's sentence beneath the port", async () => {
    await openInLibrary([app({ backendRefused: REFUSED })])
    const backend = screen.getByRole('region', { name: 'Backend' })
    expect(backend.textContent).toContain('running on port 8798')
    expect(within(backend).getByRole('status').textContent).toBe(REFUSED)
  })

  it('says nothing more while the backend answers', async () => {
    await openInLibrary([app({ backendRefused: '' })])
    const backend = screen.getByRole('region', { name: 'Backend' })
    expect(backend.textContent).toContain('running on port 8798')
    expect(within(backend).queryByRole('status'), 'no sentence while it answers').toBeNull()
  })

  it('says nothing of a refusal once the backend is not running', async () => {
    await openInLibrary([app({ backendRunning: false, backendPort: null, backendRefused: REFUSED })])
    const backend = screen.getByRole('region', { name: 'Backend' })
    expect(backend.textContent).toContain('not running')
    expect(backend.textContent).not.toContain(REFUSED)
  })
})
