// @tier quick
// closest: "puts a notice with Retry in the widget's place and leaves its neighbours rendered" (app/widgetBoundary.test.tsx); not extended: it holds the boundary, not the markdown bodies drawn in one
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import type { InboxItem } from '../lib/api'

const { REFUSED, parser } = vi.hoisted(() => ({ REFUSED: 'refused-by-the-parser', parser: { refuses: true } }))

type Node = { value?: string; children?: Node[] }

vi.mock('rehype-raw', async (orig) => {
  const { default: rehypeRaw } = await orig<typeof import('rehype-raw')>()
  return {
    default: (options?: Parameters<typeof rehypeRaw>[0]) => {
      const run = rehypeRaw(options)
      return (...args: Parameters<typeof run>) => {
        const walk = (node: Node) => {
          if (parser.refuses && node.value?.includes(REFUSED)) throw new Error('planted: this text is refused')
          node.children?.forEach(walk)
        }
        walk(args[0] as unknown as Node)
        return run(...args)
      }
    },
  }
})

const { Markdown } = await import('./Markdown')
const { InboxMessageBody } = await import('../pages/inbox/ForeignContent')

let consoleError: MockInstance<typeof console.error>
beforeEach(() => { consoleError = vi.spyOn(console, 'error').mockImplementation(() => {}) })
afterEach(() => {
  consoleError.mockRestore()
  parser.refuses = true
  vi.useRealTimers()
})

const pass = (ms: number) => act(() => { vi.advanceTimersByTime(ms) })
const failures = () => consoleError.mock.calls.filter(([first]) => String(first).startsWith('[ui] this text')).length

const item = (id: string, message: string) => ({
  id, channel: 'C1', message, sender_id: 'U1', sender_name: 'Sender', owner_username: 'owner-b',
  classification: 'needs_reply', status: 'pending', created_at: 1700000000, item_kind: 'message',
} as unknown as InboxItem)

describe('a text the parser refuses', () => {
  it('leaves its neighbours drawn, says so in one sentence, and can be read plain', () => {
    render(
      <div>
        <Markdown>{'before **it**'}</Markdown>
        <Markdown>{`one ${REFUSED} two`}</Markdown>
        <Markdown>{'the one after'}</Markdown>
      </div>,
    )
    expect(screen.getByText('it').tagName).toBe('STRONG')
    expect(screen.getByText('the one after')).toBeInTheDocument()
    expect(screen.getByRole('alert').textContent).toContain("Couldn't show this text with its formatting.")
    expect(screen.getByRole('alert').textContent, 'a text may sit outside any chat').not.toContain('the chat')
    const read = screen.getByRole('button', { name: 'Read it as plain text' })
    expect(read).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByText(`one ${REFUSED} two`)).toBeNull()
    fireEvent.click(read)
    expect(read).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByText(`one ${REFUSED} two`)).toBeInTheDocument()
  })

  it('fails alone among the messages of the Inbox', () => {
    render(
      <div>
        <InboxMessageBody item={item('1', `hello ${REFUSED}`)} owner="owner-a" />
        <InboxMessageBody item={item('2', 'the next message')} owner="owner-a" />
      </div>,
    )
    expect(screen.getAllByRole('alert')).toHaveLength(1)
    fireEvent.click(screen.getByRole('button', { name: 'Read it as plain text' }))
    expect(screen.getByText(`hello ${REFUSED}`)).toBeInTheDocument()
    expect(screen.getByText('the next message')).toBeInTheDocument()
  })

  it('is drawn again once its changed words have rested for a second', () => {
    vi.useFakeTimers()
    const { rerender } = render(<Markdown>{`so far ${REFUSED}`}</Markdown>)
    rerender(<Markdown>{'so far **so good**'}</Markdown>)
    expect(screen.getByRole('alert'), 'the notice waits for the words to rest').toBeInTheDocument()
    pass(1_000)
    expect(screen.queryByRole('alert')).toBeNull()
    expect(screen.getByText('so good').tagName).toBe('STRONG')
  })

  it('keeps one notice, and its opened plain text, while more words it cannot draw arrive', () => {
    vi.useFakeTimers()
    const { rerender } = render(<Markdown>{'one'}</Markdown>)
    rerender(<Markdown>{`one ${REFUSED}`}</Markdown>)
    pass(2_000)
    expect(failures(), 'words that just failed are not tried again by themselves').toBe(1)
    const notice = screen.getByRole('alert')
    const read = screen.getByRole('button', { name: 'Read it as plain text' })
    fireEvent.click(read)
    for (const more of ['two', 'two three', 'two three four']) {
      rerender(<Markdown>{`one ${REFUSED} ${more}`}</Markdown>)
      pass(900)
    }
    expect(screen.getByRole('alert')).toBe(notice)
    expect(read.isConnected, 'still the one the person opened').toBe(true)
    expect(read).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByText(`one ${REFUSED} two three four`)).toBeInTheDocument()
    expect(failures(), 'not tried while the words still arrive').toBe(1)
    pass(1_000)
    expect(failures(), 'tried once more when they rested').toBe(2)
    expect(screen.getByRole('button', { name: 'Read it as plain text' }), 'still open after that try').toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByText(`one ${REFUSED} two three four`)).toBeInTheDocument()
    pass(10_000)
    expect(failures(), 'and never again for the same words').toBe(2)
    expect(screen.getAllByRole('alert')).toHaveLength(1)
  })

  it('folds its opened plain text away for other words, and once it has been drawn in between', () => {
    vi.useFakeTimers()
    const read = () => screen.getByRole('button', { name: 'Read it as plain text' })
    const { rerender } = render(<Markdown>{`one ${REFUSED} [SWITCH`}</Markdown>)
    fireEvent.click(read())
    rerender(<Markdown>{`one ${REFUSED}`}</Markdown>)
    expect(read(), 'the same words with their end taken off').toHaveAttribute('aria-expanded', 'true')
    rerender(<Markdown>{`another ${REFUSED}`}</Markdown>)
    expect(read(), "another message's words").toHaveAttribute('aria-expanded', 'false')

    fireEvent.click(read())
    expect(read()).toHaveAttribute('aria-expanded', 'true')
    parser.refuses = false
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(screen.queryByRole('alert')).toBeNull()
    parser.refuses = true
    rerender(<Markdown>{`another ${REFUSED} again`}</Markdown>)
    expect(read(), 'it was drawn in between').toHaveAttribute('aria-expanded', 'false')
  })

  it('in a row, shows its words themselves, with no control inside the row', () => {
    const { container } = render(<button type="button"><Markdown line>{`**row** ${REFUSED}`}</Markdown></button>)
    expect(container.textContent).toBe(`**row** ${REFUSED}`)
    expect(container.querySelectorAll('button')).toHaveLength(1)
  })

  it("on a card's face, shows its lines as lines, with no control inside the card", () => {
    const words = `first **line** ${REFUSED}\nsecond line`
    const { container } = render(<button type="button"><Markdown still>{words}</Markdown></button>)
    const face = screen.getByTitle("Couldn't show this text with its formatting.")
    expect(face.textContent).toBe(words)
    expect(face).toHaveClass('whitespace-pre-wrap')
    expect(container.querySelectorAll('button')).toHaveLength(1)
  })
})
