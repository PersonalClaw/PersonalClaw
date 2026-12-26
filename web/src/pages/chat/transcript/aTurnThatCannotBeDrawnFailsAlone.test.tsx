// @tier quick
// closest: "puts a notice with Retry in the widget's place and leaves its neighbours rendered" (app/widgetBoundary.test.tsx); not extended: it mounts no transcript
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import type { ComponentProps } from 'react'
import type { ChatTurn, Segment } from '../chatTypes'

const { REFUSED } = vi.hoisted(() => ({ REFUSED: 'the words of the turn that throws' }))

vi.mock('./AssistantSegments', () => ({
  AssistantSegments: ({ segments }: { segments: Segment[] }) => {
    const text = (segments[0] as { text: string }).text
    if (text === REFUSED) throw new Error('planted: this turn is refused')
    return <p>{text}</p>
  },
}))
vi.mock('./SelectionQuote', () => ({ SelectionQuote: () => null }))
vi.mock('./QuestionInView', () => ({ QuestionInView: () => null }))
vi.mock('../../../ui/ModelWaitNotice', () => ({ ModelWaits: () => null }))
vi.mock('../MessageActions', () => ({ AssistantActions: () => null, UserActions: () => null }))
vi.mock('../../../lib/api', async (orig) => ({
  ...(await orig<Record<string, unknown>>()),
  api: { dashboardConfig: () => Promise.resolve({ show_timestamps: false }) },
}))

const { Transcript } = await import('./Transcript')

const turn = (text: string) => ({ role: 'assistant', segments: [{ kind: 'text', text }] } as unknown as ChatTurn)

const transcript = {
  scrollRef: { current: null }, endRef: { current: null }, followTurnRef: { current: false }, turnNodes: { current: new Map() },
  holdTheView: vi.fn(), findOpen: false, setFindOpen: vi.fn(), findSeed: '', isMobile: true, mapOpen: false, sessionEntries: [],
  jumpToTurn: vi.fn(), toggleBookmark: vi.fn(), liveCards: new Set(), answerQuestion: vi.fn(), approve: vi.fn(),
  editingTurn: null, setEditingTurn: vi.fn(), editFailure: null, setEditFailure: vi.fn(), editResend: vi.fn(), rewindTo: vi.fn(),
  forkAt: vi.fn(), forkRewound: vi.fn(), regenerate: vi.fn(), switchVariant: vi.fn(), switchToAgentAndRun: vi.fn(),
  attributionForNode: vi.fn(), widgetWordsIn: vi.fn(), react: vi.fn(),
} as unknown as ComponentProps<typeof Transcript>['transcript']

const chat = (turns: string[], streaming = false) => {
  const stream = {
    sessionRef: { current: 's1' }, turns: turns.map(turn), streaming, srAnnounce: '',
    followups: [], setFollowups: vi.fn(), followupsNeed: '', checkWorkOffer: null, setCheckWorkOffer: vi.fn(), subagents: [],
  } as unknown as ComponentProps<typeof Transcript>['stream']
  return (
    <Transcript transcript={transcript} stream={stream} sessionId="s1" memoryMode="persistent" navigate={vi.fn()} onOpenFile={vi.fn()}
      onQuote={vi.fn()} onPickFollowup={vi.fn()} send={() => Promise.resolve()} speak={vi.fn()} speakingTurn={null} />
  )
}

let consoleError: MockInstance<typeof console.error>
beforeEach(() => { consoleError = vi.spyOn(console, 'error').mockImplementation(() => {}) })
afterEach(() => {
  consoleError.mockRestore()
  vi.useRealTimers()
})

describe('one reply that cannot be drawn', () => {
  it('leaves the rest of the chat drawn, says so in its place, and can be read plain', () => {
    render(chat(['the first reply', REFUSED, 'the last reply']))
    expect(screen.getByText('the first reply')).toBeInTheDocument()
    expect(screen.getByText('the last reply')).toBeInTheDocument()
    expect(screen.getByRole('alert').textContent).toContain("Couldn't show this message. The rest of the chat is fine.")
    fireEvent.click(screen.getByRole('button', { name: 'Read it as plain text' }))
    expect(screen.getByText(REFUSED)).toBeInTheDocument()
  })

  it('is drawn again once what has arrived of it rests for a second', () => {
    vi.useFakeTimers()
    const { rerender } = render(chat(['the first reply', REFUSED], true))
    rerender(chat(['the first reply', `${REFUSED}, and more`], true))
    expect(screen.getByRole('alert')).toBeInTheDocument()
    act(() => { vi.advanceTimersByTime(1_000) })
    expect(screen.queryByRole('alert')).toBeNull()
    expect(screen.getByText(`${REFUSED}, and more`)).toBeInTheDocument()
  })
})
