// @tier quick
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'

// ── The slash list scrolls the option the cursor is on into view ──────────────────────────────────
//
// The list takes no Tab stop: the box keeps focus, and its arrows move the cursor, which the box names
// with `aria-activedescendant`. That is how the keyboard reaches every command, and it holds only
// while each move also scrolls the chosen option into view, since nothing else scrolls a list the
// keyboard never enters. axe reports the list as `scrollable-region-focusable`, and its golden records
// that as known on exactly this reason (SlashMenu's note above the listbox). This row is that reason,
// held: two ArrowDowns in the box scroll the option they land on into view, the nearest way.

const COMMANDS = Array.from({ length: 24 }, (_, i) => ({ name: `/cmd${String(i).padStart(2, '0')}`, description: `Command ${i}` }))

vi.mock('../../lib/api', async (orig) => {
  const real = await orig<typeof import('../../lib/api')>()
  return { ...real, api: { ...real.api, slashCommands: async () => COMMANDS } }
})

let host: HTMLDivElement
let editor: HTMLDivElement
const scrolled = vi.fn()
beforeEach(() => {
  host = document.createElement('div')
  editor = document.createElement('div')
  editor.contentEditable = 'true'
  editor.tabIndex = 0
  host.append(editor)
  document.body.append(host)
  scrolled.mockClear()
  Element.prototype.scrollIntoView = scrolled
})
afterEach(() => { host.remove() })

describe('the slash list', () => {
  it('scrolls the option two ArrowDowns land on into view', async () => {
    const { SlashMenu } = await import('./SlashMenu')
    render(<SlashMenu query="" anchorRef={{ current: host }} open idPrefix="t-scroll"
      onSelect={() => {}} onClose={() => {}} onActiveIndex={() => {}} />)
    expect((await screen.findAllByRole('option')).length, 'premise: more commands than a list shows').toBe(COMMANDS.length)
    editor.focus()
    act(() => { fireEvent.keyDown(editor, { key: 'ArrowDown' }) })
    act(() => { fireEvent.keyDown(editor, { key: 'ArrowDown' }) })
    const selected = screen.getAllByRole('option').find((o) => o.getAttribute('aria-selected') === 'true')
    expect(selected, 'an option is the cursor').toBeTruthy()
    const last = scrolled.mock.calls.length - 1
    expect(last, 'a move scrolls the list').toBeGreaterThanOrEqual(0)
    expect(scrolled.mock.contexts[last], 'the option the cursor is on').toBe(selected)
    expect(scrolled.mock.calls[last][0]).toEqual({ block: 'nearest' })
  })
})
