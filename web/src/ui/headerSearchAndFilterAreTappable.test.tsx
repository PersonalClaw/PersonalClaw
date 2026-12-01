// @vitest-environment jsdom
import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { HeaderFilter } from './HeaderFilter'
import { HeaderSearch } from './HeaderSearch'
import { SearchField } from './SearchField'
import { TOUCH_TARGET } from './Toggle'

// ── The header's search and filter take the compact widths' 44 px hit box by default ─────────────
//
// Each page passed `TOUCH_TARGET` or did not, so the UI matrix's 44 px check found the filter and
// the search under 44 px on most surfaces below 1024 px, and the baselines accepted them. The two
// members carry it themselves now, so those entries leave the baselines.

const classes = (el: Element) => el.getAttribute('class')?.split(/\s+/) ?? []

/** The px a compact-width class (`max-lg:<prop>-N`, Tailwind's 1 = 4 px) sets, or null when there is none. */
const compactPx = (el: Element, prop: string) => {
  const m = classes(el).map((c) => new RegExp(`^max-lg:${prop}-(\\d+(?:\\.\\d+)?)$`).exec(c)).find(Boolean)
  return m ? Number(m[1]) * 4 : null
}

/** Under 1024 px: the clear button's box is at least 44 px with its paint the 24 px circle inside it, and the
 *  input's end padding is at least that box plus the box's offset from the input's end. */
function expectClearWithRoom(input: HTMLElement, clear: HTMLElement) {
  const box = compactPx(clear, 'size')
  expect(box, 'the clear button is a 44 px box under 1024 px').not.toBeNull()
  expect(box!).toBeGreaterThanOrEqual(44)
  expect(classes(clear.querySelector('[data-clear-paint]')!), 'its paint stays the 24 px circle').toContain('size-6')
  const end = clear.closest('[data-search-end]')!
  const offset = compactPx(end, 'right')
  expect(offset, 'the clear sits at a set offset from the end under 1024 px').not.toBeNull()
  const room = compactPx(input, 'pr')
  expect(room, 'the input keeps end room under 1024 px').not.toBeNull()
  expect(room!, 'the end room covers the clear box and its offset').toBeGreaterThanOrEqual(box! + offset!)
}

describe('the header filter', () => {
  it('has the hit box with no className from the page', () => {
    render(<HeaderFilter sections={[{ title: 'Status', value: 'open', defaultKey: 'open', onChange: () => {}, options: [{ key: 'open', label: 'Open' }] }]} />)
    const trigger = screen.getByRole('button', { name: 'Show: Open' })
    for (const c of TOUCH_TARGET.split(' ')) expect(classes(trigger)).toContain(c)
  })
})

describe('the header search', () => {
  it("has it on its field's input", () => {
    render(<HeaderSearch value="" onChange={() => {}} placeholder="Search tasks" />)
    const wrap = screen.getByRole('searchbox', { name: 'Search tasks' }).closest('div[class*="max-lg:[&_input]:min-h-11"]')
    expect(wrap, 'the field sits in the hit-box wrapper').not.toBeNull()
  })

  it("🔴 and on the clear button a typed query shows in the field, with room for it", () => {
    // At 768 px the Library's search, with a query in it, had a 24 px clear button (the baseline refresh
    // for the list-plus-panel pages measured it). Under 1024 px it is a 44 px box, its paint still the
    // 24 px circle, and the input keeps end room for the whole box so it covers none of the query.
    render(<HeaderSearch value="garden" onChange={() => {}} placeholder="Search tasks" />)
    expectClearWithRoom(screen.getByRole('searchbox', { name: 'Search tasks' }), screen.getByRole('button', { name: 'Clear search tasks' }))
  })

  it.each(['sm', 'md', 'lg'] as const)('🔴 a %s search field elsewhere (Files\' content search is sm) does the same', (size) => {
    render(<SearchField value="notes" onChange={() => {}} size={size} placeholder="Search file contents" />)
    expectClearWithRoom(screen.getByRole('searchbox', { name: 'Search file contents' }), screen.getByRole('button', { name: 'Clear search file contents' }))
  })

  it('and on its shed form, the Search button', () => {
    const src = readFileSync(join(process.cwd(), 'src/ui/HeaderSearch.tsx'), 'utf8')
    const button = src.slice(src.indexOf('<button type="button" onClick={toggle} aria-haspopup="dialog"'))
    expect(button.slice(0, button.indexOf('</button>'))).toContain('TOUCH_TARGET,')
  })
})
