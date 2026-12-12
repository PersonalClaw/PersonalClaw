// @tier quick
/** On #/tools, the focus ring of the last row of tools is not cut.
 *
 *  The Tools grid sits in the list column of the page's list and side panel (`ui/ListBesideDetail`).
 *  That layout's row clipped on both axes to hold the panel's slide, and it cut the 2 px ring (2 px
 *  out) of the grid's last row by about 4 px (#6542's attempt 1: artifact_list and artifact_save,
 *  e2e/surfaceChecks.ts's CLIPPED_RING). Between a tool's button and the page, nothing may clip on
 *  the vertical axis: the row clips sideways only, and the list scrolls, which keeps a ring
 *  reachable. jsdom lays nothing out, so this reads the classes and inline styles the browser
 *  check measures by. */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'

const { poolStats } = vi.hoisted(() => ({
  poolStats: vi.fn(() =>
    Promise.resolve({ configured_servers: 4, live_connections: 2, spawns: 3, served: 9 })),
}))

vi.mock('../../lib/api', async (orig) => ({
  ...(await orig<Record<string, unknown>>()),
  api: {
    toolsIndex: () => Promise.resolve({
      tools: [
        { name: 'artifact_list', description: 'List artifacts', provider: 'native', risk_level: 'safe' },
        { name: 'artifact_save', description: 'Save an artifact', provider: 'native', risk_level: 'safe' },
      ],
      load_failures: [],
    }),
    mcpServers: () => Promise.resolve([]),
    importableMcp: () => Promise.resolve({ servers: [], unreadable: [] }),
    mcpPoolStats: poolStats,
    toolGroups: () => Promise.resolve(null),
    mcpElicitationServers: () => Promise.resolve([] as string[]),
  },
}))

const { ToolsPage } = await import('./ToolsPage')

beforeEach(() => { sessionStorage.clear(); localStorage.clear(); poolStats.mockClear() })

/** The classes that clip vertically: overflow hidden or clip on both axes, or on the vertical one,
 *  plain or behind a variant (`md:`, `@xl:`, `hover:`), which clips at that width or state. */
const CLIPS_DOWN = /(^|:)overflow-(hidden|clip|y-hidden|y-clip)$/

/** An inline style that clips vertically: `overflow-y`, or the vertical half of `overflow` (its one
 *  value, or the second of two), hidden or clip. jsdom keeps inline styles as written. */
function inlineClipsDown(el: HTMLElement): string | null {
  const [x = '', y = x] = el.style.overflow.split(/\s+/).filter(Boolean)
  for (const v of [el.style.overflowY, y]) if (v === 'hidden' || v === 'clip') return `style overflow ${el.style.overflow || `-y ${el.style.overflowY}`}`
  return null
}

describe('#/tools keeps the last row\'s focus ring whole', () => {
  it('🔴 nothing between a tool\'s button and the page clips it vertically', async () => {
    render(<ToolsPage query={{}} setQuery={() => {}} />)
    const name = await screen.findByText('artifact_save')
    const button = name.closest('button')!
    expect(button, 'the tool is a button').not.toBeNull()
    const row = button.closest<HTMLElement>('[data-list-row]')
    expect(row, 'the tools sit in the list and side panel\'s row').not.toBeNull()
    expect(row!.className.split(/\s+/), 'the row clips sideways, for the panel\'s slide').toContain('overflow-x-clip')
    const cutters: string[] = []
    for (let el: HTMLElement | null = button.parentElement; el; el = el.parentElement) {
      const hits = (el.getAttribute('class') ?? '').split(/\s+/).filter((c) => CLIPS_DOWN.test(c))
      const inline = inlineClipsDown(el)
      if (inline) hits.push(inline)
      if (hits.length) cutters.push(`<${el.tagName.toLowerCase()}> ${hits.join(' ')}`)
    }
    expect(cutters, 'a vertical clip between the button and the page').toEqual([])
  })
})

describe('#/tools leaves the tool server pool to Diagnostics', () => {
  // closest: "nothing between a tool's button and the page clips it vertically"; not extended
  // because that test reads the last row's ring, and this one what the page reads and draws
  it('never reads the pool and draws no Tool server connections section, with servers in it', async () => {
    render(<ToolsPage query={{}} setQuery={() => {}} />)
    await screen.findByText('artifact_save')
    expect(screen.queryByRole('heading', { name: 'Tool server connections' })).toBeNull()
    expect(screen.queryByText(/tool server connections/i)).toBeNull()
    expect(poolStats).not.toHaveBeenCalled()
  })
})
