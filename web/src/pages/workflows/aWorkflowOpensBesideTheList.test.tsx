// @tier quick
/** Workflows is a list page: a row opens its run or its definition in the side panel beside the list
 *  (`?open=run:<id>`, `?open=def:<name>`), and each one's own page stays where it was.
 *
 *  A row is one line: its mark, its name and one fact. A run's fact is what it waits on you for, else
 *  its state and how long it ran; a definition's is its finding, else what it is for. The rest (the
 *  surfacing chips, the version, the run id, Run and Delete) is the panel's. The panel's actions lead
 *  it: a run's Open run and, once it ended, a Delete that asks again; a definition's Run, Edit and,
 *  for your own, a Delete that asks first. One press never deletes. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { route } from '../../test/libraryHarness'

const confirmDelete = vi.fn((..._a: unknown[]) => Promise.resolve(false))
const deleteWorkflowRun = vi.fn((..._a: unknown[]) => Promise.resolve({}))
const deleteWorkflowDef = vi.fn((..._a: unknown[]) => Promise.resolve({}))

vi.mock('../../ui/dialog', async (orig) => ({
  ...(await orig<Record<string, unknown>>()),
  confirmDelete: (...a: unknown[]) => confirmDelete(...a),
}))
vi.mock('../../lib/useChatSocket', async (orig) => ({ ...(await orig<Record<string, unknown>>()), useChatSocket: () => {} }))
vi.mock('./RunToolApprovals', () => ({ RunToolApprovals: () => null }))

const DEFS = [
  { name: 'nightly-digest', description: 'Summarise the day', version: 3, source: 'user', tags: [] },
  { name: 'code-project', description: 'Build a project', version: 1, source: 'bundled', tags: [] },
]
const RUNS = [
  { id: 'r-ask', workflow_name: 'code-project', status: 'needs_input', spec_version: 1, created_at: '2026-11-27T09:00:00Z',
    elapsed_seconds: 90, attention: { kind: 'approval', prompt: 'Which branch should it use?' } },
  { id: 'r-done', workflow_name: 'nightly-digest', status: 'complete', spec_version: 3, created_at: '2026-11-27T08:00:00Z', elapsed_seconds: 125 },
]

vi.mock('../../lib/api', async (orig) => ({
  ...(await orig<Record<string, unknown>>()),
  api: {
    workflowDefs: () => Promise.resolve({ defs: DEFS, total: DEFS.length }),
    workflowRuns: () => Promise.resolve({ runs: RUNS, total: RUNS.length }),
    workflowSurfacing: () => Promise.resolve({
      defs: [{ name: 'nightly-digest', cadence_days: 1, freshness: 'overdue', overdue: true, surface_mode: 'suggest', escalation: '', packs: ['daily'] }],
      total: 1,
      findings: [{ name: 'nightly-digest', code: 'no_channel', detail: 'No channel can reach this workflow' }],
    }),
    workflowDef: (name: string) => Promise.resolve({
      definition: { ...DEFS.find((d) => d.name === name), root: { kind: 'sequence', id: 'root' }, metadata: {} },
      provider: 'user',
    }),
    workflowVersions: () => Promise.resolve({ versions: [], maturity: null }),
    workflowLedger: () => Promise.resolve({ runs: [] }),
    workflowAutomations: () => Promise.resolve({ automations: [] }),
    workflowRun: (id: string) => Promise.resolve({ run_id: id, workflow: 'nightly-digest', status: 'complete', spec_version: 3, nodes: [{ instance_path: 'root/a', node_id: 'a', label: 'Plan', state: 'complete' }] }),
    workflowContinuations: () => Promise.resolve({ continuations: [] }),
    deleteWorkflowRun: (...a: unknown[]) => deleteWorkflowRun(...a),
    deleteWorkflowDef: (...a: unknown[]) => deleteWorkflowDef(...a),
    startWorkflowRun: () => Promise.resolve({ run_id: 'r-new' }),
  },
}))

const { WorkflowsListPage } = await import('./WorkflowsListPage')
const { resetDataStore } = await import('../../lib/data')

beforeEach(() => { resetDataStore(); localStorage.clear(); vi.clearAllMocks() })
afterEach(cleanup)

const panel = () => document.querySelector<HTMLElement>('[data-list-panel]')
function page(query: Record<string, string>) {
  const r = route(query)
  render(<WorkflowsListPage sub="" navEpoch={0} query={query} setQuery={r.setQuery} navigate={r.navigate} />)
  return r
}
const rowOf = (name: RegExp | string) => screen.findByRole('button', { name })
/** A row's words: `ListRow`'s button names it, and what it shows sits beside the button. */
const says = (row: HTMLElement) => row.parentElement!.textContent ?? ''

describe('a row of the Workflows list', () => {
  it('opens its run beside the list, not its page', async () => {
    const r = page({})
    fireEvent.click(await rowOf('nightly-digest — run r-done'))
    expect(r.state.query.open).toBe('run:r-done')
    expect(r.navigate).not.toHaveBeenCalled()
  })

  it('opens its definition beside the list, not its page', async () => {
    const r = page({ tab: 'defs' })
    fireEvent.click(await rowOf('nightly-digest'))
    expect(r.state.query.open).toBe('def:nightly-digest')
    expect(r.navigate).not.toHaveBeenCalled()
  })

  it("a run waiting on you says what it asks, in place of how long it ran", async () => {
    page({})
    const row = await rowOf('code-project — run r-ask')
    expect(says(row)).toContain('Which branch should it use?')
    expect(says(row)).not.toMatch(/1m|90s/)
  })

  it('is one line under its name: no id, no Run, no Delete', async () => {
    page({})
    const row = await rowOf('nightly-digest — run r-done')
    expect(says(row)).not.toContain('r-done')
    expect(within(row.parentElement!).queryByRole('button', { name: /Delete/ })).toBeNull()
  })

  it("a definition's row says its finding, and its chips and version are its panel's", async () => {
    page({ tab: 'defs' })
    const row = await rowOf('nightly-digest')
    expect(says(row)).toContain('No channel can reach this workflow')
    expect(says(row)).not.toMatch(/Overdue|Suggests|v3|daily/)
    expect(within(row.parentElement!).queryByRole('button', { name: /Run nightly-digest|Delete/ })).toBeNull()
  })
})

describe("a run's panel", () => {
  it('leads with Open run, which opens its page', async () => {
    const r = page({ open: 'run:r-done' })
    const region = await screen.findByRole('region', { name: 'nightly-digest' })
    expect(panel()!.contains(region)).toBe(true)
    fireEvent.click(within(region).getByRole('button', { name: /Open run/ }))
    expect(r.navigate).toHaveBeenCalledWith('workflows/runs/r-done')
    expect(await within(region).findByText('Plan')).toBeInTheDocument()
  })

  it('deletes a run that ended only on a second press', async () => {
    page({ open: 'run:r-done' })
    const region = await screen.findByRole('region', { name: 'nightly-digest' })
    fireEvent.click(within(region).getByRole('button', { name: 'Delete run r-done' }))
    expect(deleteWorkflowRun).not.toHaveBeenCalled()
    fireEvent.click(within(region).getByRole('button', { name: 'Delete run r-done and its artifacts' }))
    expect(deleteWorkflowRun).toHaveBeenCalledWith('r-done')
  })

  it('says what a waiting run asks, and offers no Delete while it runs', async () => {
    page({ open: 'run:r-ask' })
    const region = await screen.findByRole('region', { name: 'code-project' })
    expect(within(region).getByText('Which branch should it use?')).toBeInTheDocument()
    expect(within(region).queryByRole('button', { name: /Delete/ })).toBeNull()
  })
})

describe("a definition's panel", () => {
  it('leads with Run and Edit; Edit opens its editor', async () => {
    const r = page({ tab: 'defs', open: 'def:nightly-digest' })
    const region = await screen.findByRole('region', { name: 'nightly-digest' })
    expect(await within(region).findByRole('button', { name: /^Run/ })).toBeInTheDocument()
    fireEvent.click(within(region).getByRole('button', { name: /^Edit/ }))
    expect(r.navigate).toHaveBeenCalledWith('workflows/defs/nightly-digest/edit')
  })

  it('says its findings, freshness, how it surfaces and its packs', async () => {
    page({ tab: 'defs', open: 'def:nightly-digest' })
    const region = await screen.findByRole('region', { name: 'nightly-digest' })
    await within(region).findByRole('button', { name: /^Run/ })
    for (const fact of ['No channel can reach this workflow', 'Overdue', 'Suggests', 'daily']) {
      expect(within(region).getByText(fact, { exact: false }), fact).toBeInTheDocument()
    }
  })

  it('asks before it deletes your own definition: one press never deletes', async () => {
    page({ tab: 'defs', open: 'def:nightly-digest' })
    const region = await screen.findByRole('region', { name: 'nightly-digest' })
    fireEvent.click(await within(region).findByRole('button', { name: 'Delete nightly-digest' }))
    expect(confirmDelete).toHaveBeenCalledWith('workflow definition', 'nightly-digest', expect.anything())
    await Promise.resolve()
    expect(deleteWorkflowDef).not.toHaveBeenCalled()
  })

  it('offers no Delete for a shipped template', async () => {
    page({ tab: 'defs', open: 'def:code-project' })
    const region = await screen.findByRole('region', { name: 'code-project' })
    await within(region).findByRole('button', { name: /^Run/ })
    expect(within(region).queryByRole('button', { name: /Delete/ })).toBeNull()
  })
})
