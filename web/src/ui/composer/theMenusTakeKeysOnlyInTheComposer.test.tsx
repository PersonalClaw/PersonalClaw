// @tier quick
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'

// ── The composer's two menus take keys only from the composer ──────────────────────────────────────
//
// The slash and @-mention menus listen on `document`, in the capture phase, so they win over the
// editor while open. They claimed every Tab, Enter, arrow and Escape on the PAGE that way, wherever
// focus was: Shift+Tab out of the composer picked an item, the command palette opened over the menu
// lost its Enter and arrows to it, and Escape never reached a dialog that had focus. The UI matrix's
// Tab walk found it: its first press, from the top of the page, landed in the composer with "/help "
// picked. Now a key counts only when its target is inside the composer; Tab there still picks and
// keeps focus (for the command's arguments), and Shift+Tab closes the menu without picking.

vi.mock('../../lib/api', async (orig) => {
  const real = await orig<typeof import('../../lib/api')>()
  return {
    ...real,
    api: {
      ...real.api,
      slashCommands: async () => ([
        { name: '/help', description: 'List available commands' },
        { name: '/model', description: 'Switch the model' },
      ]),
      fileSearch: async () => ({ results: [{ path: 'notes/todo.md', name: 'todo.md', size: 1 }] }),
      knowledgeItems: async () => ({ items: [] }),
    },
  }
})

if (!Element.prototype.scrollIntoView) Element.prototype.scrollIntoView = () => {}

// The composer (its host, which the menus anchor to, holding the editor) and a control outside it.
let host: HTMLDivElement
let editor: HTMLDivElement
let outside: HTMLButtonElement
beforeEach(() => {
  host = document.createElement('div')
  editor = document.createElement('div')
  editor.contentEditable = 'true'
  editor.tabIndex = 0
  host.append(editor)
  outside = document.createElement('button')
  outside.textContent = 'Outside'
  document.body.append(host, outside)
})
afterEach(() => { host.remove(); outside.remove() })

const MENUS = [
  {
    name: 'the slash menu',
    mount: async (props: { onSelect: () => void; onClose: () => void; onActiveIndex: (i: number | null) => void }) => {
      const { SlashMenu } = await import('./SlashMenu')
      render(<SlashMenu query="" anchorRef={{ current: host }} open idPrefix="t-slash" {...props} />)
    },
  },
  {
    name: 'the @-mention menu',
    mount: async (props: { onSelect: () => void; onClose: () => void; onActiveIndex: (i: number | null) => void }) => {
      const { MentionMenu } = await import('./MentionMenu')
      render(<MentionMenu query="to" anchorRef={{ current: host }} open idPrefix="t-mention" {...props} />)
    },
  },
]

describe.each(MENUS)('$name', ({ mount }) => {
  async function open() {
    const handlers = { onSelect: vi.fn(), onClose: vi.fn(), onActiveIndex: vi.fn() }
    await mount(handlers)
    await screen.findAllByRole('option')
    return handlers
  }

  it('leaves a key pressed outside the composer to what has focus', async () => {
    const h = await open()
    outside.focus()
    const cursor = h.onActiveIndex.mock.calls.length
    for (const key of ['Enter', 'Tab', 'ArrowDown', 'ArrowUp']) {
      let free = false
      act(() => { free = fireEvent.keyDown(outside, { key }) })
      expect(free, `${key} on a button outside the composer is not claimed`).toBe(true)
    }
    expect(h.onSelect, 'nothing is picked from outside').not.toHaveBeenCalled()
    expect(h.onActiveIndex.mock.calls.length, 'the cursor does not move').toBe(cursor)
  })

  it('picks with Tab in the composer and keeps focus there', async () => {
    const h = await open()
    editor.focus()
    let free = true
    act(() => { free = fireEvent.keyDown(editor, { key: 'Tab' }) })
    expect(h.onSelect, 'Tab in the composer picks').toHaveBeenCalledTimes(1)
    expect(free, 'and holds the browser’s Tab, so focus stays for the arguments').toBe(false)
  })

  it('closes with Shift+Tab in the composer without picking, and lets focus go back', async () => {
    const h = await open()
    editor.focus()
    let free = false
    act(() => { free = fireEvent.keyDown(editor, { key: 'Tab', shiftKey: true }) })
    expect(h.onSelect, 'Shift+Tab picks nothing').not.toHaveBeenCalled()
    expect(h.onClose, 'it closes the menu').toHaveBeenCalledTimes(1)
    expect(free, 'and leaves the browser to move focus back').toBe(true)
  })

  it('leaves Escape to a dialog that has focus, with the menu open behind it', async () => {
    const h = await open()
    const dialog = document.createElement('div')
    dialog.setAttribute('role', 'dialog')
    const inDialog = document.createElement('button')
    dialog.append(inDialog)
    const closeDialog = vi.fn()
    dialog.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeDialog() })
    document.body.append(dialog)
    inDialog.focus()
    act(() => { fireEvent.keyDown(inDialog, { key: 'Escape' }) })
    dialog.remove()
    expect(closeDialog, 'the dialog closes').toHaveBeenCalledTimes(1)
    expect(h.onClose, 'the menu behind it stays open').not.toHaveBeenCalled()
  })

  it('has no option that is a Tab stop: the editor names the one the cursor is on', async () => {
    await open()
    const tabStops = screen.getAllByRole('option').filter((o) => o.tabIndex >= 0)
    expect(tabStops.map((o) => o.textContent)).toEqual([])
  })
})
