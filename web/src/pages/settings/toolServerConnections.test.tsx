import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { render, screen } from '@testing-library/react'
import { ToolServerConnections } from './ToolServerConnections'
import type { McpPoolStats } from '../../lib/api'

// ── The pool facts the tile dropped ────────────────────────────────────────────
//
// (The tile was above the Tools list; it is Settings › Diagnostics' "Tool server connections" now, in
// people's words: Servers, Connected now, Started, Closed when idle, Closed with their chat.)
//
// `pool_stats()` returns 9 metrics. The tile rendered 6. Of the three it dropped:
//
//   configured_servers   REAL and load-bearing — it is the DENOMINATOR the others are read
//                        against. "0 live" means something different out of 1 configured than out
//                        of 6. Worse, it was missing from the tile's GATE
//                        (`live_connections || spawns`), so a pool with servers configured and none
//                        spawned yet rendered nothing at all — precisely the state where "knows
//                        about N, opened none" is the useful answer. Same shape as #1003's
//                        tokens-only gate.
//   evicted              REAL, and the only counter here tied to SESSION lifecycle rather than
//                        pooling: `evict_session` drops a session's isolated connections on expiry
//                        while leaving shared ones alone. Shown only when non-zero.
//   served               a DISTINCTION, deliberately left unrendered. `reused = max(0, served -
//                        spawns)`, so the tile already shows the derived pooling payoff; the raw
//                        total adds a number without adding a fact. Pinned below so a later
//                        "surface every unread field" pass does not add it back.
//
// Both real fields were verified writer-first before any UI: `configured_servers` is
// `len(self._specs)` (live pool state) and `evicted` is incremented in `evict_session`, which the
// session-expire callback calls on a real path.

const base: McpPoolStats = {
  live_connections: 2,
  shared_conns: 1,
  session_conns: 1,
  configured_servers: 4,
  spawns: 3,
  reaps: 1,
  served: 9,
  evicted: 0,
  reused: 6,
}

const shown = (stats: McpPoolStats | null) => render(<ToolServerConnections stats={stats} />)
const labels = (c: HTMLElement) =>
  [...c.querySelectorAll('[data-connection-cell]')].map((d) => d.querySelector('[data-type="caption"]')?.textContent)

describe('the servers count is shown and gates the section', () => {
  it('renders the servers count, first', () => {
    const { container } = shown(base)
    expect(labels(container)[0]).toBe('Servers')  // the denominator leads
  })

  it('renders for a pool with servers configured but nothing started yet', () => {
    // The old gate (`live_connections || spawns`) hid this entirely. "4 servers, 0 connected" is a
    // real answer to "are my tool servers set up?", not an empty state.
    const { container } = shown({ ...base, live_connections: 0, shared_conns: 0, session_conns: 0, spawns: 0, reaps: 0, served: 0, reused: 0 })
    expect(screen.getByRole('heading', { name: 'Tool server connections' })).toBeInTheDocument()
    expect(labels(container)).toContain('Servers')
  })

  it('still renders nothing for a genuinely empty pool', () => {
    // Nothing configured and nothing ever started: the one state worth hiding.
    const { container } = shown({ ...base, live_connections: 0, shared_conns: 0, session_conns: 0, configured_servers: 0, spawns: 0, reaps: 0, served: 0, reused: 0 })
    expect(container.textContent).toBe('')
  })

  it('renders nothing when the pool could not be read', () => {
    expect(shown(null).container.textContent).toBe('')
  })
})

describe('"Closed with their chat" appears only once a chat’s connections were closed with it', () => {
  it('shows the count when non-zero', () => {
    const { container } = shown({ ...base, evicted: 3 })
    expect(labels(container)).toContain('Closed with their chat')
  })

  it('is absent at zero', () => {
    // On a single-chat install this is permanently 0, and a zero cell beside the others reads as a
    // broken reading rather than one that has not happened yet.
    expect(shown(base).container.textContent, 'nowhere in the section, not only as a cell').not.toContain('Closed with their chat')
  })
})

describe('served stays unrendered: it is derivable, not dropped', () => {
  it('shows the calls reusing a connection rather than the raw served total', () => {
    // reused = max(0, served - spawns). Showing both is a number without a fact.
    const { container } = shown(base)
    expect(labels(container)).toContain('Calls reusing a connection')
    expect(labels(container)).not.toContain('Served')
  })
})

describe('it is a diagnostic, so it is on Diagnostics and not above the Tools list', () => {
  const here = dirname(fileURLToPath(import.meta.url))
  const read = (rel: string) => readFileSync(join(here, rel), 'utf8')
  it('every cell is in people’s words, with no hint to read', () => {
    const { container } = shown({ ...base, evicted: 1 })
    expect(labels(container)).toEqual(['Servers', 'Connected now', 'Shared by chats', 'One per chat',
      'Calls reusing a connection', 'Started', 'Closed when idle', 'Closed with their chat'])
    expect(container.querySelectorAll('[title]')).toHaveLength(0)
  })

  it('Diagnostics draws it, and the Tools page no longer reads the pool', () => {
    expect(read('./DiagnosticsPanel.tsx')).toMatch(/<ToolServerConnectionsSection \/>/)
    expect(read('../tools/ToolsPage.tsx')).not.toMatch(/mcpPoolStats|McpPoolTile|connection pool/i)
  })
})
