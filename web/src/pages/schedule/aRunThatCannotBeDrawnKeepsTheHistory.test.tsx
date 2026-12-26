// @tier quick
// closest: "opened, says the whole sentence above the trace the row cuts it from" (historyRowKeepsTheSentence.test.tsx); not extended: its runs all draw
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'

const { REFUSED } = vi.hoisted(() => ({ REFUSED: 'refused-by-the-parser' }))

type Node = { value?: string; children?: Node[] }

vi.mock('rehype-raw', async (orig) => {
  const { default: rehypeRaw } = await orig<typeof import('rehype-raw')>()
  return {
    default: (options?: Parameters<typeof rehypeRaw>[0]) => {
      const run = rehypeRaw(options)
      return (...args: Parameters<typeof run>) => {
        const walk = (node: Node) => {
          if (node.value?.includes(REFUSED)) throw new Error('planted: this text is refused')
          node.children?.forEach(walk)
        }
        walk(args[0] as unknown as Node)
        return run(...args)
      }
    },
  }
})

const RUN = { run_id: 'r1', status: 'success', outcome: 'ran', summary: 'Relayed the hook', started_at: '2026-12-01T10:00:00Z' }

vi.mock('../../lib/api', async (orig) => ({
  ...(await orig<Record<string, unknown>>()),
  api: {
    triggerHistory: () => Promise.resolve({ runs: [RUN, { ...RUN, run_id: 'r2', summary: 'Archived the message' }], total: 2, supported: true }),
    triggerRunDetail: () => Promise.resolve({ ...RUN, trace: `the hook said ${REFUSED}` }),
  },
}))

const { RunHistory } = await import('./ScheduleDetail')

let consoleError: MockInstance<typeof console.error>
beforeEach(() => { consoleError = vi.spyOn(console, 'error').mockImplementation(() => {}) })
afterEach(() => { consoleError.mockRestore() })

describe("an automation's history", () => {
  it('keeps every other run when one result cannot be drawn, and that one can be read plain', async () => {
    render(<RunHistory triggerId="schedule:clock:hook" />)
    fireEvent.click(await screen.findByRole('button', { name: /Relayed the hook/ }))
    expect((await screen.findByRole('alert')).textContent).toContain("Couldn't show this text with its formatting.")
    fireEvent.click(screen.getByRole('button', { name: 'Read it as plain text' }))
    expect(screen.getByText(`the hook said ${REFUSED}`)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Archived the message/ })).toBeInTheDocument()
  })
})
