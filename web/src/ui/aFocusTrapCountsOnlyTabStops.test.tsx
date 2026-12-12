// @tier quick
/** A focus trap's ring is its Tab stops. A control taken out of the Tab order (`tabIndex` -1, as a
 *  listbox's options under aria-activedescendant or a roving group's other items) is not where Tab
 *  lands, so it is not the ring's last stop: counting one let Tab leave the container from the real
 *  last stop, and the command palette's trap leaked once its rows left the Tab order. */
import { afterEach, beforeEach, describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useFocusTrap } from './useFocusTrap'

function Trapped() {
  const ref = useFocusTrap<HTMLDivElement>()
  return (
    <>
      <div ref={ref}>
        <button>first</button>
        <button>last stop</button>
        <button tabIndex={-1}>out of the Tab order</button>
      </div>
      <button>outside</button>
    </>
  )
}

// jsdom lays nothing out, so every element's offsetParent is null and the trap would count nothing as
// focusable: a laid-out element has one.
beforeEach(() => {
  vi.spyOn(HTMLElement.prototype, 'offsetParent', 'get').mockImplementation(function (this: HTMLElement) { return this.isConnected ? document.body : null })
})
afterEach(() => { vi.restoreAllMocks() })

describe('a focus trap', () => {
  it('wraps from its last Tab stop to its first, past a control out of the Tab order', async () => {
    render(<Trapped />)
    const user = userEvent.setup()
    screen.getByRole('button', { name: 'last stop' }).focus()
    await user.tab()
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'first' }))
    await user.tab({ shift: true })
    expect(document.activeElement, 'and back the other way').toBe(screen.getByRole('button', { name: 'last stop' }))
  })

  it('keeps a control out of the Tab order that took focus (by a click) inside the ring', async () => {
    render(<Trapped />)
    const user = userEvent.setup()
    const out = screen.getByRole('button', { name: 'out of the Tab order' })
    out.focus()
    await user.tab()
    expect(document.activeElement, 'Tab goes to the stop after it, wrapping to the first').toBe(screen.getByRole('button', { name: 'first' }))
    out.focus()
    await user.tab({ shift: true })
    expect(document.activeElement, 'Shift+Tab to the stop before it').toBe(screen.getByRole('button', { name: 'last stop' }))
  })
})
