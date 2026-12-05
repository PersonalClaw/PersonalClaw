// @tier quick
/** A run's panel beside the Workflows list answers and retries as the run's page does, through the
 *  controls the two share (`useRunControls`): an answer carries the ask's own resume token to its own
 *  run, a Retry waits out the provider's window and reads the run again first, and a run a spend cap
 *  stopped says so and holds Retry until the day's caps have room, reading them again on Retry. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { UsageBudget, WorkflowContinuation, WorkflowRunDetailData } from '../../lib/api'
import { route } from '../../test/libraryHarness'
import { describedBy } from '../../test/describedBy'

const workflowRun = vi.fn<(id: string) => Promise<WorkflowRunDetailData>>()
const workflowContinuations = vi.fn<(id: string) => Promise<{ continuations: WorkflowContinuation[] }>>()
const usageBudget = vi.fn<() => Promise<UsageBudget>>()
const resumeWorkflowRun = vi.fn((..._a: unknown[]) => Promise.resolve({}))
const forkWorkflowRun = vi.fn()
const startDraftWorkflowRun = vi.fn()

const now = () => Date.now() / 1000
const summary = (id: string, name: string, status: string, attention: unknown = null) => ({
  id, workflow_name: name, status, spec_version: 1, created_at: '2026-11-27T09:00:00Z', elapsed_seconds: 60, attention,
})
const RUNS = [
  summary('r-a', 'deploy-a', 'needs_input', { kind: 'approval', prompt: 'Ship A?' }),
  summary('r-b', 'deploy-b', 'needs_input', { kind: 'approval', prompt: 'Ship B?' }),
  summary('r-fail', 'best-of-n', 'failed'),
  summary('r-cap', 'best-of-n', 'failed'),
]

vi.mock('../../lib/api', async (orig) => {
  const actual = await orig<typeof import('../../lib/api')>()
  return {
    ...actual,
    api: {
      ...actual.api,
      workflowDefs: () => Promise.resolve({ defs: [], total: 0 }),
      workflowRuns: () => Promise.resolve({ runs: RUNS, total: RUNS.length }),
      workflowSurfacing: () => Promise.resolve({ defs: [], total: 0, findings: [] }),
      workflowRun: (id: string) => workflowRun(id),
      workflowContinuations: (id: string) => workflowContinuations(id),
      usageBudget: () => usageBudget(),
      resumeWorkflowRun: (...a: unknown[]) => resumeWorkflowRun(...a),
      forkWorkflowRun: (...a: unknown[]) => forkWorkflowRun(...a),
      startDraftWorkflowRun: (...a: unknown[]) => startDraftWorkflowRun(...a),
    },
  }
})
vi.mock('../../lib/useChatSocket', async (orig) => ({ ...(await orig<Record<string, unknown>>()), useChatSocket: () => {} }))
vi.mock('./RunToolApprovals', () => ({ RunToolApprovals: () => null }))

const { WorkflowsListPage } = await import('./WorkflowsListPage')
const { resetDataStore } = await import('../../lib/data')

/** A gate waiting on you, with the token only this run's ask carries. */
const gate = (run: string, prompt: string): WorkflowContinuation => ({
  resume_token: `tok-${run}`, node_id: 'gate', instance_path: 'root.children[0]',
  ask: { kind: 'approval', prompt }, handoff: {}, expires_at: now() + 3600, expired: false,
})
const waiting = (run: string): WorkflowRunDetailData => ({
  run_id: run, workflow: `deploy-${run.slice(2)}`, status: 'needs_input', spec_version: 1,
  nodes: [{ instance_path: 'root.children[0]', node_id: 'gate', state: 'waiting' }],
})
/** A step whose calls failed, retryable, inside a provider's breaker window while `retryAt` is ahead. */
function failed(retryAt?: number): WorkflowRunDetailData {
  const escalation = {
    kind: 'escalation', node_id: 'sample', instance_path: 'root.children[0]', reason: 'not_retried',
    detail: 'no candidate: all 2 sampling calls failed', attempts: [{ attempt: 1, failure_class: 'network', error: 'down' }],
  }
  return {
    run_id: 'r-fail', workflow: 'best-of-n', status: 'failed', spec_version: 1, error: '',
    attention: escalation, escalations: [escalation],
    nodes: [{
      instance_path: 'root.children[0]', node_id: 'sample', state: 'failed',
      failure: { class: 'network', cause_plain: 'no candidate', retryable: true, ...(retryAt === undefined ? {} : { retry_at: retryAt }) },
    }],
  }
}
const FIX = 'raise Max dollars / day in Settings → Security → Guardrails (0 removes the cap), or wait for it to reset at midnight, then Retry'
function capped(): WorkflowRunDetailData {
  const escalation = {
    kind: 'escalation', node_id: 'sample', instance_path: 'root.children[0]', reason: 'not_retried',
    detail: 'The daily dollar budget is spent ($33.79 of $33.50)',
    attempts: [{ attempt: 1, failure_class: 'budget', error: 'The daily dollar budget is spent ($33.79 of $33.50)' }],
  }
  return {
    run_id: 'r-cap', workflow: 'best-of-n', status: 'failed', spec_version: 1, error: '',
    attention: escalation, escalations: [escalation],
    nodes: [{
      instance_path: 'root.children[0]', node_id: 'sample', state: 'failed',
      failure: { class: 'budget', cause_plain: 'The daily dollar budget is spent', remediation: FIX, retryable: false },
    }],
  }
}
function caps(spent: number, cap: number): UsageBudget {
  const d = new Date(); d.setHours(24, 0, 0, 0)
  return { spent_dollars: spent, spent_tokens: 0, unpriced_calls: 0, max_dollars_per_day: cap, max_tokens_per_day: null, cap_unreadable: false, resets_at: d.getTime() / 1000 }
}

beforeEach(() => {
  resetDataStore(); localStorage.clear(); vi.clearAllMocks()
  workflowRun.mockImplementation((id) => Promise.resolve(id === 'r-fail' ? failed() : id === 'r-cap' ? capped() : waiting(id)))
  workflowContinuations.mockImplementation((id) => Promise.resolve({ continuations: id === 'r-a' ? [gate('r-a', 'Ship A?')] : id === 'r-b' ? [gate('r-b', 'Ship B?')] : [] }))
  forkWorkflowRun.mockResolvedValue({ child_run_id: 'child-9', shared_axes: [] })
  startDraftWorkflowRun.mockResolvedValue({ ok: true, run_id: 'child-9', started: true })
})
afterEach(cleanup)

function page(open: string) {
  const r = route({ open })
  const view = (q: Record<string, string>) => <WorkflowsListPage sub="" navEpoch={0} query={q} setQuery={r.setQuery} navigate={r.navigate} />
  const out = render(view({ open }))
  return { ...r, show: (next: string) => out.rerender(view({ open: next })) }
}

describe('an answer from the panel', () => {
  it('reaches its own run, with its own ask\'s token', async () => {
    page('run:r-b')
    const region = await screen.findByRole('region', { name: 'deploy-b' })
    await within(region).findByText('Ship B?')
    fireEvent.click(within(region).getByRole('button', { name: /^Approve/ }))
    await waitFor(() => expect(resumeWorkflowRun).toHaveBeenCalledTimes(1))
    expect(resumeWorkflowRun).toHaveBeenCalledWith('r-b', expect.objectContaining({ resume_token: 'tok-r-b' }))
  })

  it('never carries the run opened before it: a new run shows only its own asks', async () => {
    const r = page('run:r-a')
    await within(await screen.findByRole('region', { name: 'deploy-a' })).findByText('Ship A?')
    // The next run's asks are still being read when it opens.
    workflowContinuations.mockImplementation(() => new Promise(() => {}))
    r.show('run:r-b')
    const region = await screen.findByRole('region', { name: 'deploy-b' })
    expect(within(region).queryByText('Ship A?')).toBeNull()
    expect(within(region).queryByRole('button', { name: /^Approve/ })).toBeNull()
  })
})

describe("a failed run's Retry in the panel", () => {
  it('is held, with its countdown, inside the provider\'s window', async () => {
    workflowRun.mockImplementation(() => Promise.resolve(failed(now() + 25)))
    page('run:r-fail')
    const region = await screen.findByRole('region', { name: 'best-of-n' })
    const button = await within(region).findByRole('button', { name: /retry/i })
    expect(button.getAttribute('aria-disabled')).toBe('true')
    expect(describedBy(button)).toMatch(/Retry becomes available in 2[456]s/)
    fireEvent.click(button)
    expect(forkWorkflowRun).not.toHaveBeenCalled()
  })

  it('outside it, reads the run again, forks, starts the new run and lands on it', async () => {
    workflowRun.mockImplementation(() => Promise.resolve(failed(now() - 5)))
    const r = page('run:r-fail')
    const region = await screen.findByRole('region', { name: 'best-of-n' })
    fireEvent.click(await within(region).findByRole('button', { name: /retry/i }))
    await waitFor(() => expect(r.navigate).toHaveBeenCalledWith('workflows/runs/child-9'))
    expect(workflowRun).toHaveBeenCalledTimes(2)
    expect(forkWorkflowRun).toHaveBeenCalledWith('r-fail', expect.anything())
    expect(startDraftWorkflowRun).toHaveBeenCalledWith('child-9')
  })
})

describe('a run a spend cap stopped, in the panel', () => {
  it('says so and holds Retry while the cap is full, as its page does', async () => {
    usageBudget.mockResolvedValue(caps(33.79, 33.5))
    page('run:r-cap')
    const region = await screen.findByRole('region', { name: 'best-of-n' })
    const panel = await within(region).findByTestId('escalation-panel')
    expect(within(panel).getByRole('heading').textContent).toBe('This run stopped at a spend cap')
    const button = within(panel).getByRole('button', { name: /retry/i })
    await waitFor(() => expect(button.getAttribute('aria-disabled')).toBe('true'))
    expect(within(panel).getByText(/Retry is offered once the cap has room\./)).toBeTruthy()
    fireEvent.click(button)
    expect(forkWorkflowRun).not.toHaveBeenCalled()
  })

  it('reads the caps again on Retry, and starts nothing when they filled up since', async () => {
    usageBudget.mockResolvedValueOnce(caps(10, 33.5)).mockResolvedValue(caps(33.6, 33.5))
    page('run:r-cap')
    const region = await screen.findByRole('region', { name: 'best-of-n' })
    await within(region).findByText(/The caps have room now/)
    fireEvent.click(within(region).getByRole('button', { name: /retry/i }))
    await within(region).findByText(/Retry is offered once the cap has room\./)
    expect(usageBudget.mock.calls.length, "the caps were read again on Retry").toBeGreaterThanOrEqual(2)
    expect(forkWorkflowRun).not.toHaveBeenCalled()
  })
})
