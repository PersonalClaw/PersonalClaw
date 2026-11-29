/** Discover leaves Home once it is done. A band that said "You've explored every part of
 *  PersonalClaw" stayed on the dashboard for good, distracting from the bands that still had
 *  something to say. Now the band goes once every tip is used or hidden; Settings › Account is the
 *  way back (`accountBringsDiscoverBack.test.tsx`). */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'

const TIP = {
  id: 'chat', area: 'Talk to it', title: 'Start a conversation',
  lesson: 'Chat is the front door.', try_it: { route: 'chat/new', query: {}, label: 'Open Chat' },
}
const FEED = { enabled: true, areas: [{ area: 'Talk to it', tips: [TIP] }] }

/** Every slice `DashboardLiveProvider` polls on mount, so an absence below is measured on a live
 *  provider rather than one that threw. */
function mockApi(over: Record<string, unknown>) {
  vi.doMock('../../lib/api', async (orig) => ({
    ...(await orig<Record<string, unknown>>()),
    api: {
      status: () => Promise.resolve({ update_available: false }),
      system: () => Promise.resolve({ platform: 'darwin' }),
      doctor: () => Promise.resolve({ ok: true, core_ok: true, worst: '', capabilities: {} }),
      notifications: () => Promise.resolve({ notifications: [] }),
      discover: () => Promise.resolve(FEED),
      approvals: () => Promise.resolve([]),
      inboxOpen: () => Promise.resolve([]),
      skillProposals: () => Promise.resolve({ proposals: [], lastReview: null }),
      uLoops: () => Promise.resolve([]),
      triggersHistory: () => Promise.resolve({ runs: [], did_ids: [], suppressed: 0 }),
      ...over,
    },
  }))
}

async function mount() {
  const { DashboardLiveProvider, useDashboardLive } = await import('./DashboardLive')
  const { DiscoverBand } = await import('./widgets/Discover')
  function Probe() {
    return <span data-testid="probe">{useDashboardLive().discover === null ? 'unread' : 'read'}</span>
  }
  const route = { navigate: vi.fn(), sub: '', navEpoch: 0, query: {}, setQuery: () => {} }
  render(<DashboardLiveProvider><DiscoverBand {...route} /><Probe /></DashboardLiveProvider>)
}

const band = () => screen.queryByRole('heading', { name: 'Discover' })

beforeEach(() => { vi.resetModules(); sessionStorage.clear() })

describe("Discover's band on Home", () => {
  it('shows while a tip is left', async () => {
    mockApi({})
    await mount()
    await waitFor(() => expect(screen.getByText('Start a conversation')).toBeInTheDocument())
    expect(band()).toBeInTheDocument()
  })

  it('leaves Home once every tip is used or hidden', async () => {
    mockApi({ discover: () => Promise.resolve({ enabled: true, areas: [{ area: 'Talk to it', tips: [] }] }) })
    await mount()
    await waitFor(() => expect(screen.getByTestId('probe').textContent).toBe('read'))
    expect(band()).toBeNull()
    expect(screen.queryByText(/explored every part/i)).toBeNull()
  })

  it('draws nothing before its first read, so a done band never flashes in', async () => {
    mockApi({ discover: () => new Promise(() => {}) })
    await mount()
    expect(screen.getByTestId('probe').textContent).toBe('unread')
    expect(band()).toBeNull()
  })

  it('still says tips are off, and a failed read still says so', async () => {
    mockApi({ discover: () => Promise.resolve({ enabled: false, areas: [] }) })
    await mount()
    await waitFor(() => expect(screen.getByText(/Discover tips are off/i)).toBeInTheDocument())
    expect(band()).toBeInTheDocument()
    vi.resetModules()
    document.body.innerHTML = ''
    mockApi({ discover: () => Promise.reject(new Error('Failed to fetch')) })
    await mount()
    await waitFor(() => expect(screen.getByText(/Couldn’t load your tips/i)).toBeInTheDocument())
  })
})

