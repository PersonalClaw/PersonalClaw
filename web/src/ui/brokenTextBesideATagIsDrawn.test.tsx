// @tier quick
// closest: "leaves nothing live from a hostile body" (Markdown.still.test.tsx); not extended: it holds what a body may draw, not text the HTML parser fails on
import type { ReactElement } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import type { InboxItem } from '../lib/api'
import type { Segment, ToolSegment } from '../pages/chat/chatTypes'

const { BLOCK, handed } = vi.hoisted(() => ({
  BLOCK: '<details>\n<summary>More</summary>\nkept \udc00\udc00 words\n</details>',
  handed: [] as string[],
}))

type Node = { type: string; value?: string; children?: Node[] }

vi.mock('rehype-raw', async (orig) => {
  const { default: rehypeRaw } = await orig<typeof import('rehype-raw')>()
  return {
    default: (options?: Parameters<typeof rehypeRaw>[0]) => {
      const run = rehypeRaw(options)
      return (...args: Parameters<typeof run>) => {
        const walk = (node: Node) => {
          if (node.type === 'raw') handed.push(node.value ?? '')
          node.children?.forEach(walk)
        }
        walk(args[0] as unknown as Node)
        return run(...args)
      }
    },
  }
})

const RUN = { run_id: 'r1', status: 'success', outcome: 'ran', summary: 'Relayed the hook', started_at: '2026-12-01T10:00:00Z' }

vi.mock('../lib/api', async (orig) => ({
  ...(await orig<Record<string, unknown>>()),
  api: {
    artifactExists: () => Promise.resolve(false),
    triggerHistory: () => Promise.resolve({ runs: [RUN, { ...RUN, run_id: 'r2', summary: 'Archived the message' }], total: 2, supported: true }),
    triggerRunDetail: () => Promise.resolve({ ...RUN, trace: BLOCK }),
  },
}))

const { Markdown } = await import('./Markdown')
const { ContentTypeOutput } = await import('../pages/chat/toolRenderers/primitives')
const { AssistantSegments } = await import('../pages/chat/transcript/AssistantSegments')
const { InboxMessageBody } = await import('../pages/inbox/ForeignContent')
const { RunHistory } = await import('../pages/schedule/ScheduleDetail')

beforeEach(() => { handed.length = 0 })

const reply = { kind: 'text', text: BLOCK } as Segment
const result = { kind: 'tool', id: 't1', tool: 'lookup', output: BLOCK, contentType: 'markdown', done: true } as ToolSegment
const message = {
  id: 'C1_1', channel: 'C1', message: BLOCK, sender_id: 'U1', sender_name: 'Sender', owner_username: 'owner-b',
  classification: 'needs_reply', status: 'pending', created_at: 1700000000, item_kind: 'message',
} as unknown as InboxItem

const SINKS: [string, () => ReactElement][] = [
  ['a chat reply', () => (
    <AssistantSegments segments={[reply]} liveCards={new Set()} isLast={false} onApprove={vi.fn()} onAnswerQuestion={vi.fn()}
      onSwitchToAgent={vi.fn()} onOpenFile={vi.fn()} onSetupModel={vi.fn()} />
  )],
  ["a tool's result", () => <ContentTypeOutput seg={result} />],
  ['an inbox message', () => <InboxMessageBody item={message} owner="owner-a" />],
  ['an excerpt', () => <Markdown inline>{BLOCK}</Markdown>],
  ['an excerpt with search hits', () => <Markdown inline hits>{BLOCK}</Markdown>],
]

describe('two broken halves of a character, in a row, beside a formatting tag', () => {
  it.each(SINKS)('%s draws the words around them, and its tags as formatting', (_sink, draw) => {
    const { container } = render(draw())
    expect(container.textContent).toContain('kept ')
    expect(container.textContent).toContain(' words')
    expect(container.textContent, 'the body is formatted, not shown as its source').not.toContain('<details>')
  })

  it("an automation's result draws them too, and the other runs stay in the list", async () => {
    render(<RunHistory triggerId="schedule:clock:hook" />)
    fireEvent.click(await screen.findByRole('button', { name: /Relayed the hook/ }))
    await waitFor(() => expect(document.body.textContent).toContain(' words'))
    expect(document.body.textContent, 'the body is formatted, not shown as its source').not.toContain('<details>')
    expect(screen.getByRole('button', { name: /Archived the message/ })).toBeInTheDocument()
  })
})

describe('what the HTML parser is handed', () => {
  const BODY = '<details>\n<summary>More &amp; more</summary>\nwords beside the tags\n</details>\n\nand <kbd>K</kbd> inline'
  const TAG_OR_REFERENCE = /^(?:<\/?[a-z]+\s*\/?>|&[#\w]+;)$/i

  it.each([
    ['a body', <Markdown key="b">{BODY}</Markdown>],
    ['an excerpt', <Markdown key="i" inline>{BODY}</Markdown>],
    ['an excerpt with search hits', <Markdown key="h" inline hits>{BODY}</Markdown>],
  ])('in %s: formatting tags and character references by themselves, never the text beside them', (_what, body) => {
    render(body)
    expect(handed, 'the inline tag reached the parser').toContain('<kbd>')
    expect(handed.filter((value) => !TAG_OR_REFERENCE.test(value))).toEqual([])
    expect(handed, 'the block reached it too, taken apart').toEqual(expect.arrayContaining(['<details>', '&amp;', '</details>']))
  })
})

describe('a details block', () => {
  it('still opens and closes, and its character references are read', () => {
    const { container } = render(<Markdown>{'<details>\n<summary>Terms &amp; notes</summary>\nfirst &lt;b&gt; &#39;x&#39; &hellip;\n</details>'}</Markdown>)
    const details = container.querySelector('details')!
    const summary = details.querySelector('summary')!
    expect(summary.textContent).toBe('Terms & notes')
    expect(details.textContent).toContain("first <b> 'x' …")
    expect(details.open).toBe(false)
    fireEvent.click(summary)
    expect(details.open).toBe(true)
    fireEvent.click(summary)
    expect(details.open).toBe(false)
  })
})
