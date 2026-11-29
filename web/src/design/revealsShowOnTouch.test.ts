// @module-tag tree-scan
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'
import { filesUnder, readSource } from '../test/sourceTree'

// ── A control that shows on hover shows on a touch screen, and to the keyboard ────────────────────
//
// Controls that wait for the pointer (`opacity-0 … group-hover:opacity-100`) are invisible where
// nothing hovers. On a phone they stayed full size and took a tap: a thumb could Rewind or
// Regenerate a chat without seeing either button. At 390 px, 18 buttons in an open chat sat under
// 0.05 opacity (UI review, a phone in dark and light). Each such reveal now also answers a screen
// that can't hover with the `hover-none` variant (`@media (hover: none)`, declared once in
// tokens.css), and answers focus, so the keyboard sees what it reaches.
//
// A reveal that takes no pointer (`pointer-events-none`, a hover halo or a hint) hides no control,
// so it may stay hover-only.

const SRC = join(process.cwd(), 'src')
const relOf = (path: string) => path.slice(SRC.length + 1).split('\\').join('/')
const SOURCES = filesUnder(SRC, (name) => /\.tsx?$/.test(name) && !/\.(test|spec)\.tsx?$/.test(name)).map(relOf).sort()

/** A group's hover answer: a reveal wherever it stands, since a group's children start hidden. */
const GROUP_HOVER = /\bgroup-hover(?:\/[\w-]+)?:(?:opacity-100|visible)\b/
/** The element's own hover answer, a reveal only on a line that starts it hidden (`opacity-80
 *  hover:opacity-100` is a dim control brightening, not a hidden one). */
const DIRECT_HOVER = /(?:^|[\s'"`])hover:(?:opacity-100|visible)\b/
const HIDDEN = /(?:^|[\s'"`])(?:opacity-0|invisible)(?=[\s'"`]|$)/
const TOUCH = /(?:^|[\s'"`])(?:hover-none:(?:opacity-100|visible)|\[@media\(hover:none\)\]:(?:opacity-100|visible))\b/
const FOCUS = /\b(?:focus-within|focus-visible|focus|group-focus-within(?:\/[\w-]+)?):(?:opacity-100|visible)\b/
const NO_POINTER = /\bpointer-events-none\b/

/** A line that hides a control until it is hovered, by either form. *before* is the two lines above
 *  it: a class string built over lines (MessageActions' REVEAL) starts it hidden on one and answers
 *  the hover on the next. */
const isReveal = (line: string, before = '') => (GROUP_HOVER.test(line) || (DIRECT_HOVER.test(line) && (HIDDEN.test(line) || HIDDEN.test(before))))
  && !NO_POINTER.test(line) && !/^\s*(\/\/|\*)/.test(line)

function reveals(): { at: string; line: string }[] {
  return SOURCES.flatMap((rel) => {
    const lines = readSource(join(SRC, rel)).split('\n')
    return lines.map((line, i) => ({ at: `${rel}:${i + 1}`, line, before: lines.slice(Math.max(0, i - 2), i).join('\n') }))
      .filter(({ line, before }) => isReveal(line, before))
  })
}

describe('a control that shows on hover shows on a touch screen, and to the keyboard', () => {
  it('the hover-none variant is declared once, in tokens.css', () => {
    const sheet = readSource(join(SRC, 'design/tokens.css'))
    expect(sheet.match(/@custom-variant hover-none \(@media \(hover: none\)\);/g)).toHaveLength(1)
  })

  it('found the reveals (not vacuously green)', () => {
    expect(reveals().length).toBeGreaterThan(30)
    expect(reveals().map((r) => r.at.split(':')[0])).toContain('pages/chat/MessageActions.tsx')
  })

  it('reads both forms of a reveal, and each answer, on lines made for it (the rule is not vacuous)', () => {
    // Each form the tree could write, hidden until hovered, with and without its answers.
    expect(isReveal("'opacity-0 group-hover:opacity-100'")).toBe(true)
    expect(isReveal("'opacity-0 group-hover/row:opacity-100'")).toBe(true)
    expect(isReveal("'opacity-0 hover:opacity-100'")).toBe(true)
    expect(isReveal("'invisible hover:visible'")).toBe(true)
    // A class string built over lines: hidden on one, the hover answered on the next.
    expect(isReveal("  + ' hover:opacity-100'", "const REVEAL = 'flex opacity-0 transition'")).toBe(true)
    // Not a reveal: a dim control that brightens, a hover halo that takes no pointer, a comment.
    expect(isReveal("'opacity-80 hover:opacity-100'")).toBe(false)
    expect(isReveal("'pointer-events-none opacity-0 group-hover:opacity-100'")).toBe(false)
    expect(isReveal("  // opacity-0 hover:opacity-100")).toBe(false)
    // The answers, for opacity and for visibility.
    expect(TOUCH.test("'opacity-0 hover:opacity-100'")).toBe(false)
    expect(TOUCH.test("'opacity-0 hover:opacity-100 hover-none:opacity-100'")).toBe(true)
    expect(TOUCH.test("'invisible hover:visible hover-none:visible'")).toBe(true)
    expect(FOCUS.test("'invisible hover:visible focus-within:visible'")).toBe(true)
    expect(FOCUS.test("'opacity-0 hover:opacity-100 hover-none:opacity-100'")).toBe(false)
  })

  it('every hover reveal of a control also shows where nothing hovers', () => {
    expect(reveals().filter(({ line }) => !TOUCH.test(line)).map(({ at }) => at)).toEqual([])
  })

  it('every hover reveal of a control also shows to the keyboard', () => {
    expect(reveals().filter(({ line }) => !FOCUS.test(line)).map(({ at }) => at)).toEqual([])
  })
})
