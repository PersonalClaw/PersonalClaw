/** `still` mode: the block renderer drawn as a picture, for a body's face inside a click target.
 *  Every block is kept, and nothing in it can be pressed, opened or fetched. */
import { describe, it, expect } from 'vitest'
import { render } from '@testing-library/react'
import { Markdown } from './Markdown'
import { HOSTILE_BODY, MD_BLOCK, inert, rendersBlock } from '../test/markdownSinks'
import { registerBuiltinContentTypes } from './content/registerBuiltins'

// The widget embed resolves through the content registry: registered, so a widget block left to run
// would draw its frame.
registerBuiltinContentTypes()

const draw = (md: string, props: { widgets?: boolean } = {}) => render(<Markdown still {...props}>{md}</Markdown>).container

describe('Markdown still', () => {
  it("keeps a body's blocks", () => {
    expect(rendersBlock(draw(MD_BLOCK))).toEqual([])
  })

  it('draws a fence as its plain code, with no Copy', () => {
    const el = draw('```sh\nmake test\n```')
    expect(el.querySelector('pre')?.textContent).toBe('make test')
    expect(el.querySelector('button')).toBeNull()
  })

  it('draws a diagram fence as its source, not a diagram', () => {
    const el = draw('```mermaid\ngraph TD; A-->B\n```')
    expect(el.querySelector('pre')?.textContent).toBe('graph TD; A-->B')
    expect(inert(el)).toEqual([])
  })

  it('draws a link as its words and an image as its alt text', () => {
    const el = draw('See [the notes](https://example.com/notes) and ![the chart](https://images.example.com/c.png).')
    expect(el.textContent).toContain('the notes')
    expect(el.textContent).toContain('the chart')
    expect(inert(el)).toEqual([])
  })

  it("leaves a task's checkbox out and keeps its words", () => {
    const el = draw('- [x] book the train')
    expect(el.querySelector('li')?.textContent?.trim()).toBe('book the train')
    expect(inert(el)).toEqual([])
  })

  it('runs no widget block, even when asked to', () => {
    const el = draw('Before\n\n<widget title="Chart"><p>x</p></widget>\n\nAfter', { widgets: true })
    expect(inert(el)).toEqual([])
  })

  it('leaves nothing live from a hostile body', () => {
    expect(inert(draw(HOSTILE_BODY))).toEqual([])
  })
})
