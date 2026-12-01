import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, cleanup } from '@testing-library/react'

// ── "While YOLO is on, an ask waits" is a 44 px target on a phone ───────────────────────────────
//
// The field is new to Settings › Agent defaults, and the UI quality matrix measured it under 44 px
// at 320, 390, 412 and 768 px in both themes, with no allowance in the page's baseline. The number
// fields beside it are held there under 44 px already, so they keep their box until every field
// moves at once. This one asks for a touch target (`NumberField`'s `touchTarget`): the same field
// in a 44 px tall box at the compact widths. jsdom has no layout, so the class that sets the box
// is pinned; the matrix measures it.

beforeEach(() => {
  vi.resetModules()
  sessionStorage.clear()
  vi.doMock('../../lib/api', async (orig) => ({
    ...(await orig<Record<string, unknown>>()),
    api: {
      ...(await orig<{ api: Record<string, unknown> }>()).api,
      personalclawConfig: async () => ({
        agent: { approval_mode: 'auto', yolo: false, approval_timeout_minutes: 120, yolo_ask_wait_minutes: 10 },
      }),
      agents: async () => ({ agents: [], default_agent: '' }),
      savedAgents: async () => [],
      agentProviders: async () => [],
      skills: async () => [],
      tools: async () => [],
      hooks: async () => [],
    },
  }))
})
afterEach(() => { cleanup(); vi.restoreAllMocks() })

const classes = (el: Element) => el.className.toString().split(/\s+/)

describe('While YOLO is on, an ask waits, on a phone', () => {
  it('its field has a 44 px box below the large breakpoint', async () => {
    const { AgentDefaultsPanel } = await import('./AgentDefaultsPanel')
    render(<AgentDefaultsPanel />)
    const field = await screen.findByRole('spinbutton', { name: 'While YOLO is on, an ask waits' })
    expect(classes(field)).toContain('max-lg:min-h-11')
  })

  it('the fields the matrix already allows keep their box until every one moves', async () => {
    const { AgentDefaultsPanel } = await import('./AgentDefaultsPanel')
    render(<AgentDefaultsPanel />)
    const field = await screen.findByRole('spinbutton', { name: 'Approval wait' })
    expect(classes(field)).not.toContain('max-lg:min-h-11')
  })
})
