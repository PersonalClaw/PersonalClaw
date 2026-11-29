import { beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'

// ── A fire the duty gate held says whose gate held it, its working hours and its reason (#3860) ──
//
// An automation whose duty gate is an app's held its fire outside working hours, and its run read
// only the reason. Opened, a held run now says whose gate held it and the working hours it judged
// against; a run that went ahead because the gate failed says that, with why.

const HELD = {
  run_id: 'skip-1', status: 'skipped_gate', outcome: 'skipped_gate', trigger: 'skipped_gate',
  error: 'outside working hours (Mon–Fri 09:00–17:00 UTC)', started_at: '2026-01-05T20:00:00Z',
  gate: {
    gate: 'duty', provider: 'team-hours', app: 'Team Calendar', state: 'off_duty',
    hours: 'Mon–Fri 09:00–17:00 UTC', reason: 'outside working hours (Mon–Fri 09:00–17:00 UTC)',
  },
}
const FAILED_OPEN = {
  run_id: 'r2', status: 'success', outcome: 'ran',
  summary: "fired: the duty gate failed open (duty gate 'team-hours' did not answer within 2s; the fire proceeds) · Sent the digest",
  started_at: '2026-01-05T20:00:00Z',
  gate: {
    gate: 'duty', provider: 'team-hours', app: 'Team Calendar', failed_open: true,
    reason: "duty gate 'team-hours' did not answer within 2s; the fire proceeds",
  },
}

beforeEach(() => {
  cleanup()
  vi.resetModules()
})

async function mount(run: Record<string, unknown>) {
  vi.doMock('../../lib/api', async (orig) => ({
    ...(await orig<Record<string, unknown>>()),
    api: {
      triggerHistory: () => Promise.resolve({ runs: [run], total: 1, supported: true }),
      triggerRunDetail: () => Promise.resolve({ ...run, trace: String(run.summary || run.error) }),
    },
  }))
  const { RunHistory } = await import('./ScheduleDetail')
  render(<RunHistory triggerId="store:digest" />)
}

describe('a fire the duty gate held', () => {
  it('🔴 says whose gate held it, the working hours it used and its reason', async () => {
    await mount(HELD)
    // A held fire is folded under the suppressed count, as every held one is; opened, it reads.
    fireEvent.click(await screen.findByText('Show 1 suppressed'))
    fireEvent.click(await screen.findByRole('button', { name: /outside working hours/ }))
    const note = await screen.findByTestId('duty-gate-note')
    expect(note.textContent).toContain('Held by Team Calendar’s duty gate: you were off duty.')
    expect(note.textContent).toContain('Working hours: Mon–Fri 09:00–17:00 UTC')
    expect(screen.getAllByText('outside working hours (Mon–Fri 09:00–17:00 UTC)').length).toBeGreaterThan(0)
  })

  it('🔴 a fire the gate let through because it failed says so, with why', async () => {
    await mount(FAILED_OPEN)
    fireEvent.click(await screen.findByRole('button', { name: /failed open/ }))
    const note = await screen.findByTestId('duty-gate-note')
    expect(note.textContent).toBe(
      "Fired: the duty gate failed open (duty gate 'team-hours' did not answer within 2s; the fire proceeds).",
    )
  })

  it('a run no duty gate spoke about shows no note', async () => {
    await mount({ run_id: 'r3', status: 'success', outcome: 'ran', summary: 'Sent the digest', started_at: '2026-01-05T10:00:00Z' })
    fireEvent.click(await screen.findByRole('button', { name: /Sent the digest/ }))
    await screen.findAllByText('Sent the digest')
    expect(screen.queryByTestId('duty-gate-note')).toBeNull()
  })
})
