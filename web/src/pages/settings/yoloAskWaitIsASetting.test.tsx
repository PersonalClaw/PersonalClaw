import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, cleanup, fireEvent, waitFor } from '@testing-library/react'

// ── While YOLO is on, an ask waits minutes, not the whole approval wait ──────────────────────────
//
// What YOLO doesn't answer still asks, and each such ask held a night's work for the whole approval
// wait. `agent.yolo_ask_wait_minutes` is how long it waits instead (5 by default, never longer than
// the approval wait), and this is its control: it shows the stored value and writes that path.

const patchConfig = vi.fn()

beforeEach(() => {
  vi.resetModules()
  sessionStorage.clear()
  patchConfig.mockReset().mockResolvedValue({ ok: true })
  vi.doMock('../../lib/api', async (orig) => ({
    ...(await orig<Record<string, unknown>>()),
    api: {
      ...(await orig<{ api: Record<string, unknown> }>()).api,
      personalclawConfig: async () => ({
        agent: { approval_mode: 'auto', yolo: false, approval_timeout_minutes: 120, yolo_ask_wait_minutes: 5 },
      }),
      agents: async () => ({ agents: [], default_agent: '' }),
      savedAgents: async () => [],
      agentProviders: async () => [],
      patchConfig: (...a: unknown[]) => patchConfig(...a),
      skills: async () => [],
      tools: async () => [],
      hooks: async () => [],
    },
  }))
})
afterEach(() => { cleanup(); vi.restoreAllMocks() })

describe('While YOLO is on, an ask waits', () => {
  it('🔑 shows the stored wait and saves a new one to agent.yolo_ask_wait_minutes', async () => {
    const { AgentDefaultsPanel } = await import('./AgentDefaultsPanel')
    render(<AgentDefaultsPanel />)
    const field = await screen.findByRole('spinbutton', { name: 'While YOLO is on, an ask waits' })
    expect((field as HTMLInputElement).value).toBe('5')
    expect(screen.getByText(/then is declined and the agent carries on without it\. Never longer than the approval wait/)).toBeInTheDocument()

    fireEvent.change(field, { target: { value: '15' } })
    fireEvent.blur(field)
    await waitFor(() => expect(patchConfig).toHaveBeenCalled())
    expect(patchConfig.mock.calls.at(-1)?.slice(0, 2)).toEqual(['agent.yolo_ask_wait_minutes', 15])
  })
})
