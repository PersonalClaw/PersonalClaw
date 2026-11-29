/** Discover leaves Home once every tip is used or hidden, so Settings › Account is the way back:
 *  Guided tour restarts the tour from its first stop, and Tips on Home shows the hidden tips again,
 *  saying whether any were hidden. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

const restoreDiscoverTips = vi.fn()
const requestProductTour = vi.fn()
const notify = vi.fn()

vi.mock('../../lib/api', async (orig) => ({
  ...(await orig<typeof import('../../lib/api')>()),
  api: {
    dashboardConfig: () => Promise.resolve({ user_name: 'Ada Lovelace', username: 'lovelace' }),
    personalclawConfig: () => Promise.resolve({ agent: { bot_name: 'Astra' } }),
    authSession: () => Promise.resolve({
      login_enabled: false, credential_configured: false, username: '', totp_enabled: false,
      totp_required: false, lockout_threshold: 5, lockout_window: '15 minutes',
    }),
    restoreDiscoverTips: () => restoreDiscoverTips(),
  },
}))
vi.mock('../../app/appSdk', () => ({ notify: (...a: unknown[]) => notify(...a) }))
vi.mock('../../app/onboarding/tourLaunch', () => ({ requestProductTour: () => requestProductTour() }))
vi.mock('../../app/identity', async (orig) => ({
  ...(await orig<typeof import('../../app/identity')>()),
  useIdentity: () => ({ status: 'ready', name: 'Ada Lovelace', username: 'lovelace', onboarded: true, setName: vi.fn() }),
}))

import { AccountPanel } from './AccountPanel'

beforeEach(() => { vi.clearAllMocks() })
afterEach(cleanup)

describe('Settings › Account brings Discover back', () => {
  it('Restart and Show again are 44 px targets below the large breakpoint', async () => {
    render(<AccountPanel />)
    for (const name of ['Restart', 'Show again']) {
      const b = await screen.findByRole('button', { name })
      expect(b.className.split(/\s+/), name).toEqual(expect.arrayContaining(['max-lg:min-h-11', 'max-lg:min-w-11']))
    }
  })

  it('Guided tour restarts the tour', async () => {
    render(<AccountPanel />)
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Restart' }))
    expect(requestProductTour).toHaveBeenCalledTimes(1)
  })

  it('Tips on Home shows the hidden tips again, and says so', async () => {
    restoreDiscoverTips.mockResolvedValue({ ok: true, restored: 3 })
    render(<AccountPanel />)
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Show again' }))
    await waitFor(() => expect(notify).toHaveBeenCalledWith('Your hidden tips are back.', 'success'))
    expect(restoreDiscoverTips).toHaveBeenCalledTimes(1)
  })

  it('says when no tip was hidden, rather than claiming any came back', async () => {
    restoreDiscoverTips.mockResolvedValue({ ok: true, restored: 0 })
    render(<AccountPanel />)
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Show again' }))
    await waitFor(() => expect(notify).toHaveBeenCalledWith('No tips were hidden.', 'info'))
  })

  it('a failed restore says it failed', async () => {
    restoreDiscoverTips.mockRejectedValue(new Error('Failed to fetch'))
    render(<AccountPanel />)
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Show again' }))
    await waitFor(() => expect(notify).toHaveBeenCalledWith(expect.stringMatching(/show your hidden tips again/i), 'error'))
  })
})
