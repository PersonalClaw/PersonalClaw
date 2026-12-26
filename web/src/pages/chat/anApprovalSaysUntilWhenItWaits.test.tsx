import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { ApprovalCard } from './ApprovalCard'
import type { ApprovalSegment } from './chatTypes'
import { expiryStamp } from '../../lib/epoch'
import { askEndOf, waitsUntil } from '../../lib/workPhase'
import { runningState } from '../../test/runState'

// ── An approval says until when it waits, and where that is set ─────────────────────────────────
//
// An unanswered approval held its turn for the whole approval wait, two hours unless changed, and
// then counted as no. The card said neither. The gateway had always sent the end of the wait with
// the chat's run state (`wait.deadline_at`), and the page dropped it. The end is said as a time of
// day, which stands still: a countdown would be read out again and again.
//
// Closest test for the cases that name none: ApprovalCard.test.tsx, 'renders what, why,
// what-it-can-touch and how-far-it-reaches', which draws the card without an end.
//
// @tier quick

const NOW = new Date(2026, 0, 5, 12, 0, 0)
const AT = new Date(2026, 0, 5, 14, 0, 0).toISOString()
const seg: ApprovalSegment = { kind: 'approval', id: '900', tool: 'Run command', risk: 'safe' }

const waitingOn = (ref: string, over: { reason?: 'owner_answer' | 'input'; deadline_at?: string | null } = {}) => runningState({
  phase: 'approval',
  wait: {
    reason: over.reason ?? 'owner_answer',
    resume_condition: { kind: 'answered', ref },
    deadline_at: over.deadline_at === undefined ? AT : over.deadline_at,
    evidence_source: over.reason === 'input' ? 'question_registry' : 'approval_registry',
  },
})

beforeEach(() => { vi.useFakeTimers(); vi.setSystemTime(NOW) })
afterEach(() => { vi.useRealTimers() })

describe('the end of the wait, from the chat’s run state', () => {
  it('is the one card’s it names, by the queue’s id or its request’s', () => {
    const end = askEndOf(waitingOn('approval:dashboard:chat-2:900'))
    expect(waitsUntil(end, '900')).toBe(AT)
    expect(waitsUntil(end, 'dashboard:chat-2:900')).toBe(AT)
    expect(waitsUntil(end, '00')).toBeUndefined()
    expect(waitsUntil(end, '901')).toBeUndefined()
  })

  it('is none for a question, for a wait with no end, and once nothing waits', () => {
    expect(askEndOf(waitingOn('question:q1', { reason: 'input' }))).toBeNull()
    expect(askEndOf(waitingOn('approval:a:900', { deadline_at: null }))).toBeNull()
    expect(askEndOf(runningState())).toBeNull()
  })
})

describe('the card', () => {
  it('says until when it waits, what happens then, and where to change it', () => {
    const { container } = render(<ApprovalCard seg={seg} onAct={() => {}} waitsUntil={AT} />)
    expect(container.textContent).toContain(`It waits for your answer until ${expiryStamp(AT, NOW.getTime())}`)
    expect(container.textContent).toContain('Unanswered by then, it counts as no.')
    expect(screen.getByRole('link', { name: 'Change how long approvals wait' }).getAttribute('href')).toBe('#/settings/agent')
  })

  // Closest test: 'says until when it waits, what happens then, and where to change it', whose end is today.
  it('names the day when that is not today, in the reader’s own time', () => {
    const at = new Date(2026, 0, 6, 9, 15, 0)
    const day = at.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
    const clock = at.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })
    const { container, rerender } = render(<ApprovalCard seg={seg} onAct={() => {}} waitsUntil={at.toISOString()} />)
    expect(container.textContent).toContain(day)
    expect(container.textContent).toContain(clock)

    // Read again after midnight, it is today's: the time alone says it.
    vi.setSystemTime(new Date(2026, 0, 6, 8, 0, 0))
    rerender(<ApprovalCard seg={{ ...seg }} onAct={() => {}} waitsUntil={at.toISOString()} />)
    expect(container.textContent).toContain(`until ${clock}`)
    expect(container.textContent).not.toContain(day)
  })

  // Closest test: 'stands still while it waits', where the gateway says the same end again.
  it('says the new end when the gateway says one, as YOLO is switched on or off', () => {
    const sooner = new Date(2026, 0, 5, 12, 5, 0).toISOString()
    const { container, rerender } = render(<ApprovalCard seg={seg} onAct={() => {}} waitsUntil={AT} />)
    rerender(<ApprovalCard seg={seg} onAct={() => {}} waitsUntil={sooner} />)
    expect(container.textContent).toContain(`until ${expiryStamp(sooner, NOW.getTime())}`)
    rerender(<ApprovalCard seg={seg} onAct={() => {}} waitsUntil={AT} />)
    expect(container.textContent).toContain(`until ${expiryStamp(AT, NOW.getTime())}`)
  })

  // Closest test: 'says nothing of a time it does not know, or once it is answered', where someone answered.
  it('says that it is over once the time has passed, and offers no answer any more', () => {
    const { container, rerender } = render(<ApprovalCard seg={seg} onAct={() => {}} waitsUntil={AT} />)
    vi.setSystemTime(new Date(2026, 0, 5, 14, 0, 1))
    rerender(<ApprovalCard seg={{ ...seg, resolved: 'expired' }} onAct={() => {}} waitsUntil={AT} />)
    expect(container.textContent).toContain('no answer in time')
    expect(container.textContent).not.toContain('It waits')
    expect(screen.queryByRole('button')).toBeNull()
    expect(screen.queryByRole('link')).toBeNull()
  })

  it('stands still while it waits', () => {
    const { container } = render(<ApprovalCard seg={seg} onAct={() => {}} waitsUntil={AT} />)
    const said = container.textContent
    vi.advanceTimersByTime(30 * 60_000)
    expect(container.textContent).toBe(said)
  })

  it('says nothing of a time it does not know, or once it is answered', () => {
    const { container, rerender } = render(<ApprovalCard seg={seg} onAct={() => {}} />)
    expect(container.textContent).not.toContain('It waits')
    rerender(<ApprovalCard seg={{ ...seg, resolved: 'approved' }} onAct={() => {}} waitsUntil={AT} />)
    expect(container.textContent).not.toContain('It waits')
  })
})
