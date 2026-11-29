/** A project's Recent lists every chat, with no Show more: it stopped at six, and a project with a
 *  month of chats hid the rest behind a button. An untitled chat is named by enough of its first
 *  message to fill a wide row: a 60-character cut ended it in "…" with half the row empty. */
import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import type { Thread } from '../../lib/useThreads'
import type { RecentRow } from './projectPageModel'
import { RecentGroup } from './ProjectWork'
import { sessionTitle } from '../../lib/sessionTitle'

const thread = (n: number): Thread => ({
  key: `chat:c${n}`, kind: 'chat', id: `c${n}`, title: `Planting plan ${n}`, projectId: 'garden', route: `chat/c${n}`,
} as unknown as Thread)
const rows: RecentRow[] = Array.from({ length: 9 }, (_, i) => ({ kind: 'thread', key: `chat:c${i}`, thread: thread(i), at: 9 - i, pinned: false }))

describe("a project's Recent", () => {
  it('lists every chat, with no Show more', () => {
    render(<RecentGroup rows={rows} threadsFailed={false} runsFailed={false} onRetry={() => {}} onOpen={vi.fn()} />)
    for (let i = 0; i < 9; i++) expect(screen.getByRole('button', { name: `Chat: Planting plan ${i}` })).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Show more' })).toBeNull()
  })

  it("names an untitled chat by enough of its first message for a wide row", () => {
    const first = 'Sketch a planting plan for the raised beds along the south fence, with the tomatoes at the back and the herbs where the hose reaches'
    expect(sessionTitle({ key: 'chat-9-1788314931', prompt_preview: first })).toBe(first)
  })
})
