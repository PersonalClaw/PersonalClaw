import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, cleanup, fireEvent } from '@testing-library/react'

// Messages queued behind a turn survive a restart (#4013). The gateway rebuilds the queue from the
// chat's record and marks each message that waited through the restart (`restored`): nothing sends
// it on its own. So the strip says why it waits, "Waiting to send · PersonalClaw restarted", and
// each such message offers Send now, which starts it in the idle chat, and Remove.
let reduce = true
vi.mock('framer-motion', async (importOriginal) => ({
  ...(await importOriginal<typeof import('framer-motion')>()),
  useReducedMotion: () => reduce,
}))

import { QueueStack } from './QueueStack'

const waited = [
  { id: 'q0', content: 'Now add a test for it.', restored: true },
  { id: 'q1', content: 'And a README.', restored: true },
]
const noop = () => {}

afterEach(() => { cleanup(); reduce = true })

describe('a message that waited through a restart waits for Send now or Remove', () => {
  it('the strip says the messages wait because PersonalClaw restarted', () => {
    render(<QueueStack items={waited} onCancel={noop} onEdit={noop} onInterrupt={noop} />)
    expect(screen.getByRole('button', { name: /Waiting to send · PersonalClaw restarted/ })).toBeInTheDocument()
    expect(screen.queryByText(/sent one at a time as each turn finishes/)).toBeNull()
  })

  it('Send now starts the message it is on, and Remove removes it', () => {
    const sent: string[] = []
    const removed: string[] = []
    render(<QueueStack items={waited} onCancel={(id) => removed.push(id)} onEdit={noop} onInterrupt={(id) => sent.push(id)} />)

    fireEvent.click(screen.getAllByRole('button', { name: 'Send now' })[1])
    fireEvent.click(screen.getAllByRole('button', { name: 'Remove' })[0])

    expect(sent).toEqual(['q1'])
    expect(removed).toEqual(['q0'])
  })

  it('while a turn runs, the queue is the ordinary one: sent as each turn finishes', () => {
    render(<QueueStack items={waited} onCancel={noop} onEdit={noop} onInterrupt={noop} canInterrupt />)
    expect(screen.getByRole('button', { name: /2 queued · sent one at a time/ })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Send now' })).toBeNull()
  })

  it('a message queued since the restart says nothing of one', () => {
    render(<QueueStack items={[{ id: 'q2', content: 'Thanks.' }]} onCancel={noop} onEdit={noop} onInterrupt={noop} />)
    expect(screen.getByRole('button', { name: /1 queued · sent one at a time/ })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Send now' })).toBeNull()
    expect(screen.getByRole('button', { name: 'Cancel queued message' })).toBeInTheDocument()
  })
})
