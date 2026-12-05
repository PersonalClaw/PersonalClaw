// @tier quick
import { describe, expect, it } from 'vitest'
import { nextCard } from './NeedsYouPage'

// ── A key moves the focus along Needs you's one column ───────────────────────────────────────────
//
// The list is one column of cards, so the arrow keys follow it: ↑ and ← to the card before, ↓ and →
// to the card after, Home and End to the first and the last, and nothing past either end. The grid
// it replaced moved ↑ and ↓ by a row of columns; nothing held the key map once the column logic went,
// so ← stepping forward stayed green (review, item 2).

const cards = ['a', 'b', 'c'].map((id) => Object.assign(document.createElement('div'), { id }))
const at = (i: number, key: string) => nextCard(cards, i, key)?.id ?? null

describe('nextCard, in the column\'s order', () => {
  it.each(['ArrowUp', 'ArrowLeft'])('🔴 %s goes to the card before', (key) => {
    expect(at(1, key)).toBe('a')
  })

  it.each(['ArrowDown', 'ArrowRight'])('🔴 %s goes to the card after', (key) => {
    expect(at(1, key)).toBe('c')
  })

  it('Home and End go to the first and the last, from anywhere', () => {
    expect(at(1, 'Home')).toBe('a')
    expect(at(0, 'End')).toBe('c')
  })

  it('🔴 goes nowhere past either end', () => {
    expect(at(0, 'ArrowUp')).toBeNull()
    expect(at(0, 'ArrowLeft')).toBeNull()
    expect(at(2, 'ArrowDown')).toBeNull()
    expect(at(2, 'ArrowRight')).toBeNull()
  })
})
