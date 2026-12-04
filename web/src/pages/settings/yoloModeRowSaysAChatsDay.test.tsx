// @tier deep — past the quick budget, like its siblings theCornerSaysWhenYoloIsOn and yoloTileAsksFirst
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, cleanup } from '@testing-library/react'

// ── Settings' YOLO mode is the lasting state of the one YOLO ─────────────────────────────────────
//
// A chat turns YOLO on for a day; this switch keeps it on until you turn it off. While a chat's day
// runs, the row says so beside its hint, so the switch reading Off is never read as YOLO being off.

const status = vi.fn()

beforeEach(() => {
  vi.resetModules()
  sessionStorage.clear()
  status.mockReset()
  vi.doMock('../../lib/api', async (orig) => ({
    ...(await orig<Record<string, unknown>>()),
    api: {
      ...(await orig<{ api: Record<string, unknown> }>()).api,
      personalclawConfig: async () => ({ agent: { approval_mode: 'auto', yolo: false, approval_timeout_minutes: 120 } }),
      agents: async () => ({ agents: [], default_agent: '' }),
      savedAgents: async () => [],
      agentProviders: async () => [],
      status: (...a: unknown[]) => status(...a),
      skills: async () => [],
      tools: async () => [],
      hooks: async () => [],
    },
  }))
})
afterEach(() => { cleanup(); vi.restoreAllMocks() })

describe('YOLO mode', () => {
  it('🔑 says a chat\'s day while one runs', async () => {
    status.mockResolvedValue({ yolo: true, yolo_expires_in: 3600, yolo_lasting: false })
    const { AgentDefaultsPanel } = await import('./AgentDefaultsPanel')
    render(<AgentDefaultsPanel />)
    expect(await screen.findByText(/Use it only in a sandbox\. Now on for a day from a chat, until /)).toBeTruthy()
  })

  it('says only what it does while YOLO is off', async () => {
    status.mockResolvedValue({ yolo: false })
    const { AgentDefaultsPanel } = await import('./AgentDefaultsPanel')
    render(<AgentDefaultsPanel />)
    expect(await screen.findByText('Runs every tool without asking, over Tool approvals, until you turn it off. Use it only in a sandbox.')).toBeTruthy()
  })

  it('says it could not read the status, never that no day runs', async () => {
    status.mockRejectedValue(new Error('gateway down'))
    const { AgentDefaultsPanel } = await import('./AgentDefaultsPanel')
    render(<AgentDefaultsPanel />)
    expect(await screen.findByText(/Use it only in a sandbox\. Couldn't read whether a chat has YOLO on for a day\./)).toBeTruthy()
  })
})
