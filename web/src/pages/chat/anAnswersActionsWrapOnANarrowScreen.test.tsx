/** A turn's actions wrap below the large breakpoint rather than run off a narrow screen: with
 *  React a 44 px target there, an answer's widest row (time, reaction, pager, five actions) measured
 *  348 px, past a 320 px screen's 288 px column. A user turn's row is right-aligned, so where a
 *  docked inspector squeezed the thread it ran off the LEFT edge, where nothing scrolls, and its
 *  Copy, Edit & resend and Rewind could not be reached. At 1024 and up both keep one line. jsdom has
 *  no layout, so the classes are what is pinned; the UI matrix measures the boxes. */
import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { AssistantActions, UserActions } from './MessageActions'

const classes = (el: Element | null) => (el as HTMLElement).className.split(/\s+/)

describe("an answer's actions", () => {
  it('wrap onto a second line below the large breakpoint, and only there', () => {
    // A row that can wrap at 1024 and up is narrower at its narrowest, and a panel docked beside
    // the chat then pushes the chat column narrower, down to where the composer's own controls wrap
    // out of their focus order.
    const { container } = render(<AssistantActions text="Done." isLast variantCount={3} variantIdx={1} onSwitchVariant={() => {}} reaction="thumbs_up"
      onCopy={() => {}} onRegenerate={() => {}} onFork={() => {}} onSpeak={() => {}} onReact={vi.fn()} />)
    const row = classes(container.firstElementChild)
    const group = classes(screen.getByRole('button', { name: 'Copy' }).parentElement)
    for (const [what, cls] of [['the row', row], ['the group', group]] as const) {
      expect(cls, what).toContain('max-lg:flex-wrap')
      expect(cls, what).not.toContain('flex-wrap')
    }
  })

  it('are each a 44 px target below the large breakpoint, around the same 32 px face', () => {
    render(<AssistantActions text="Done." isLast onCopy={() => {}} onRegenerate={() => {}} onFork={() => {}} onSpeak={() => {}} onReact={vi.fn()} />)
    for (const name of ['Copy', 'React', 'Regenerate', 'Branch from here', 'Speak']) {
      const b = screen.getByRole('button', { name })
      expect(classes(b), name).toEqual(expect.arrayContaining(['max-lg:min-h-11', 'max-lg:min-w-11']))
      expect(classes(b.querySelector('[data-act-face]')), `${name}'s face`).toEqual(expect.arrayContaining(['inline-flex', 'h-8', 'rounded-md', 'px-2']))
    }
  })

  it("wrap a user turn's actions there too, on the right, each a 44 px target", () => {
    const { container } = render(<UserActions text="Hi." canRewind onEdit={() => {}} onRewind={() => {}} onFork={() => {}} />)
    const row = classes(container.firstElementChild)
    const group = classes(screen.getByRole('button', { name: 'Edit & resend' }).parentElement)
    for (const [what, cls] of [['the row', row], ['the group', group]] as const) {
      expect(cls, what).toContain('max-lg:flex-wrap')
      expect(cls, what).not.toContain('flex-wrap')
      expect(cls, `${what}'s lines stay under the bubble`).toContain('justify-end')
    }
    for (const name of ['Copy', 'Edit & resend', 'Rewind to here', 'Branch from here']) {
      const b = screen.getByRole('button', { name })
      expect(classes(b), name).toEqual(expect.arrayContaining(['max-lg:min-h-11', 'max-lg:min-w-11']))
      // The same 32 px face its neighbours draw, inside the 44 px box.
      expect(classes(b.querySelector('[data-act-face]')), `${name}'s face`).toEqual(expect.arrayContaining(['inline-flex', 'h-8', 'rounded-md', 'px-2']))
    }
  })
})
