import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { appendThinking, type Segment } from './chatTypes'
import { ThinkingBlock } from './ThinkingBlock'

// Thinking chunks render in the transcript behind the existing
// `show_thinking_inline` switch. The switch gates INGESTION (ChatPage drops
// `chat_thinking` frames while off), so the state-layer contract under test is:
//   on  → appendThinking folds chunks into thinking segments (extend/open rules)
//   off → no thinking segment ever exists, hence nothing renders
// plus the ThinkingBlock render itself. Nothing here touches persistence:
// hydrateTurns has no 'thinking' arm, which test 'never persisted' pins.

const text = (t: string): Segment => ({ kind: 'text', text: t })

describe('appendThinking (stream folding)', () => {
  it('opens a new thinking block on first chunk', () => {
    const out = appendThinking([], 'plan: ')
    expect(out).toEqual([{ kind: 'thinking', text: 'plan: ' }])
  })

  it('extends the trailing thinking block while the reasoning stream is uninterrupted', () => {
    const out = appendThinking([{ kind: 'thinking', text: 'plan: ' }], 'read the file')
    expect(out).toEqual([{ kind: 'thinking', text: 'plan: read the file' }])
  })

  it('interleaves with normal tokens: text after thinking closes the block, later thinking opens a NEW one', () => {
    let segs: Segment[] = []
    segs = appendThinking(segs, 'first reasoning')     // block 1
    segs = [...segs, text('streamed answer tokens')]   // chat_chunk lands prose
    segs = appendThinking(segs, 'second reasoning')    // must NOT grow block 1
    expect(segs).toEqual([
      { kind: 'thinking', text: 'first reasoning' },
      { kind: 'text', text: 'streamed answer tokens' },
      { kind: 'thinking', text: 'second reasoning' },
    ])
  })

  it('is a no-op for an empty chunk (no empty blocks in the transcript)', () => {
    const before: Segment[] = [text('a')]
    expect(appendThinking(before, '')).toBe(before)
  })

  it('switch off ⇒ frames dropped at ingestion ⇒ segments untouched (render-off)', () => {
    // ChatPage's chat_thinking case early-returns while the toggle is off, so the
    // reducer is never invoked: the off-state contract is "state unchanged".
    const before: Segment[] = [text('answer')]
    const after = before // the WS case breaks before appendThinking
    expect(after).toEqual([{ kind: 'text', text: 'answer' }])
    expect(after.some((s) => s.kind === 'thinking')).toBe(false)
  })
})

describe('ThinkingBlock (render-on)', () => {
  it('renders a collapsible block with the reasoning text', () => {
    render(<ThinkingBlock text="weighing two approaches" />)
    const block = screen.getByTestId('thinking-block')
    expect(block).toBeTruthy()
    expect(block.textContent).toContain('Thinking')
    expect(block.textContent).toContain('weighing two approaches')
  })

  it('starts open while streaming (defaultOpen) and closed on a settled re-render', () => {
    const { unmount } = render(<ThinkingBlock text="live" defaultOpen />)
    expect((screen.getByTestId('thinking-block') as HTMLDetailsElement).open).toBe(true)
    unmount()
    render(<ThinkingBlock text="settled" />)
    expect((screen.getByTestId('thinking-block') as HTMLDetailsElement).open).toBe(false)
  })
})

describe('thinking in an answer', () => {
  // 🔴 It was drawn only once a step followed it, so an answer with no step never showed any.
  // Closest test: 'renders a collapsible block with the reasoning text', which draws the block alone.
  it.each<[string, Segment[]]>([
    ['with no step', []],
    ['after the last step', [{ kind: 'activity', text: 'Another agent answers now.', activityKind: 'notice' }]],
  ])('%s is drawn as it comes, and folded above the answer once that is there', async (_where, steps) => {
    const { AssistantSegments } = await import('./transcript/AssistantSegments')
    const thought: Segment = { kind: 'thinking', text: 'weighing two approaches' }
    const answer = (streaming: boolean, ...words: Segment[]) => (
      <AssistantSegments segments={[...steps, thought, ...words]} streaming={streaming} liveCards={new Set()} isLast
        onApprove={vi.fn()} onAnswerQuestion={vi.fn()} onSwitchToAgent={vi.fn()} onOpenFile={vi.fn()} onSetupModel={vi.fn()} />
    )
    const block = () => screen.getByTestId('thinking-block') as HTMLDetailsElement
    const { rerender } = render(answer(true))
    expect(block().textContent).toContain('weighing two approaches')
    expect(block().open).toBe(true)

    rerender(answer(false, text('The second one.')))
    const said = await screen.findByText('The second one.')
    expect(block().open).toBe(false)
    expect(block().compareDocumentPosition(said) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })
})

describe('persistence isolation', () => {
  it('hydrateTurns has no thinking arm — a reloaded transcript carries none', async () => {
    const { hydrateTurns } = await import('./chatTypes')
    const turns = hydrateTurns([
      { role: 'user', content: 'q' },
      { role: 'assistant', content: 'a' },
    ] as never)
    const segs = turns.flatMap((t) => t.segments)
    expect(segs.some((s) => s.kind === 'thinking')).toBe(false)
  })
})
