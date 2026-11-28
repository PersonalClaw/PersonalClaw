/** An answer's actions wrap below the large breakpoint rather than run off a narrow screen: with
 *  React a 44 px target there, the widest row (time, reaction, pager, five actions) measured 348 px,
 *  past a 320 px screen's 288 px column. At 1024 and up they keep one line, and a user turn's
 *  actions keep one line at every width. jsdom has no layout, so the classes are what is pinned. */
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

  it("leave a user turn's actions on one line, as they were", () => {
    const { container } = render(<UserActions text="Hi." canRewind onEdit={() => {}} onRewind={() => {}} onFork={() => {}} />)
    const row = classes(container.firstElementChild)
    const group = classes(screen.getByRole('button', { name: 'Edit & resend' }).parentElement)
    for (const [what, cls] of [['the row', row], ['the group', group]] as const) {
      expect(cls.filter((c) => c.endsWith('flex-wrap')), what).toEqual([])
    }
  })
})
