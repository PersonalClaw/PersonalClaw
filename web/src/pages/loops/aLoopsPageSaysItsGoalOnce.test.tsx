// @tier quick
// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import { invalidateKeys } from '../../lib/data'
import type { Loop } from '../../lib/api'
import type { RouteProps } from '../../app/useQueryState'

// ── A loop's page says its goal once ────────────────────────────────────────────────────────────
//
// The Prompt row is a disclosure: closed it shows the goal's first line, open the whole goal under
// it. Closed, the page also drew the goal a second time below the row, so a goal of one line stood
// there twice, one under the other.

const { STORE } = vi.hoisted(() => ({ STORE: { loop: null as Loop | null } }))

vi.mock('../../lib/api', async (orig) => ({
  ...(await orig<Record<string, unknown>>()),
  api: {
    uLoops: () => Promise.resolve(STORE.loop ? [STORE.loop] : []),
    uLoop: () => (STORE.loop ? Promise.resolve(STORE.loop) : Promise.reject(new Error('no such loop'))),
    uLoopAction: () => Promise.resolve(null),
    uLoopReport: () => Promise.resolve({ report: '', log: '' }),
    artifacts: () => Promise.resolve([]),
    task: () => Promise.resolve(null),
    project: () => Promise.resolve({ name: 'Test project' }),
    deleteULoop: () => Promise.resolve(),
    updateULoop: () => Promise.resolve(null),
    uLoopNudge: () => Promise.resolve(),
  },
}))
vi.mock('./useRunStream', () => ({ useRunStream: () => ({ connected: false }) }))

const { LoopCockpitPage } = await import('./LoopCockpitPage')

const FIRST = 'Write a packing note for a weekend trip'
const MORE = 'Leave out what the cabin already has'

/** The page under a router that keeps its query, as the app's does: the row's state is in it. */
function Routed() {
  const [query, setQuery] = useState<Record<string, string>>({})
  const set: RouteProps['setQuery'] = (patch) => setQuery((q) => {
    const next = { ...q }
    for (const [k, v] of Object.entries(patch)) { if (v == null || v === '') delete next[k]; else next[k] = v }
    return next
  })
  return <LoopCockpitPage id="g1" onBack={() => {}} query={query} setQuery={set} />
}

/** Opens the page of a loop with this goal, and returns its Prompt row. */
async function rowOf(goal: string): Promise<HTMLElement> {
  STORE.loop = {
    id: 'g1', kind: 'research', name: 'Packing note', task: goal, execution: 'solo', agent: 'claude-code',
    model: 'sonnet', attended: false, max_cycles: 30, idle_secs: 60, success_criteria: null, status: 'complete',
    total_cycles: 1, error_message: null, created_at: 1_780_000_000, started_at: 1_780_000_005,
    completed_at: 1_780_000_900, kind_config: {}, work_dir: '',
  } as unknown as Loop
  render(<Routed />)
  return screen.findByRole('button', { name: /^Prompt/ })
}

/** How often the page says `text`. */
const said = (text: string) => (document.body.textContent ?? '').split(text).length - 1

beforeEach(() => {
  invalidateKeys('loops')
  invalidateKeys('loop:', true)
})

describe("a loop's page says its goal once", () => {
  it.each([
    ['a goal of one line', FIRST],
    ['the first line of a longer goal, and not the rest', `${FIRST}\n\n${MORE}`],
  ])('closed, the Prompt row says %s', async (_what, goal) => {
    const row = await rowOf(goal)
    expect(row.textContent).toContain(FIRST)
    expect([said(FIRST), said(MORE)]).toEqual([1, 0])
  })

  it('open, the whole goal stands under the row, and the row no longer says its first line', async () => {
    const row = await rowOf(`${FIRST}\n\n${MORE}`)
    fireEvent.click(row)
    expect(row.textContent).not.toContain(FIRST)
    expect([said(FIRST), said(MORE)]).toEqual([1, 1])
  })
})
