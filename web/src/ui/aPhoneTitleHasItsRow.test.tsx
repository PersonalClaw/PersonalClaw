// @tier quick
import { afterEach, describe, expect, it } from 'vitest'
import { render, cleanup } from '@testing-library/react'
import { TopBar, PHONE_MAX } from './TopBar'
import { titleReserveFor, PHONE_TITLE_SHARE } from './HeaderActions'

// why: docs/architecture/testing.md#a-phone-title-has-its-row

/** The chat header's slot (`headerTitleReserve.test.tsx`): back, gaps, padding and regenerate are
 *  73 px it cannot shed; its title would like 490. */
const CHAT = { hasContent: true, minWidth: 73, naturalWidth: 490 }
/** The cluster at its narrowest when everything folds: the `…` alone. */
const DOTS_ONLY = 44

describe('on a phone the title slot keeps 60% of its row', () => {
  it('is a share a phone row can give', () => {
    expect(PHONE_TITLE_SHARE).toBe(0.6)
    expect(PHONE_MAX).toBe(640)
  })

  it.each([[390, 358, 215], [360, 328, 197]])('🔴 a %s px window: a long title is owed 60 percent of its %s px row, %s px', (_w, inner, owed) => {
    expect(titleReserveFor({ ...CHAT, inner, floor: DOTS_ONLY, phone: true })).toBe(owed)
    // why: docs/architecture/testing.md#the-title-split-off-a-phone
    expect(titleReserveFor({ ...CHAT, inner, floor: DOTS_ONLY })).toBe(73 + 96)
  })

  it('🔴 a title that fits whole is owed its own width, no more', () => {
    expect(titleReserveFor({ hasContent: true, minWidth: 0, naturalWidth: 150, inner: 358, floor: DOTS_ONLY, phone: true })).toBe(150)
  })

  it('🔴 what never folds still keeps its place: the floor wins over the share', () => {
    // why: docs/architecture/testing.md#the-floor-wins-over-the-share
    expect(titleReserveFor({ ...CHAT, inner: 358, floor: 140, phone: true })).toBe(202)
  })

  it('an empty slot is owed nothing on a phone either', () => {
    expect(titleReserveFor({ hasContent: false, naturalWidth: 49, inner: 358, phone: true })).toBe(0)
  })
})

/** matchMedia answering as a window `width` px wide does, for the `max-width` queries the bar reads. */
function windowOf(width: number) {
  const prev = window.matchMedia
  window.matchMedia = ((query: string) => {
    const max = /max-width:\s*(\d+(?:\.\d+)?)px/.exec(query)
    return {
      matches: max ? width <= Number(max[1]) : false,
      media: query, onchange: null,
      addEventListener: () => {}, removeEventListener: () => {}, addListener: () => {}, removeListener: () => {},
      dispatchEvent: () => false,
    } as unknown as MediaQueryList
  }) as typeof window.matchMedia
  return () => { window.matchMedia = prev }
}

let restore: (() => void) | null = null
afterEach(() => { cleanup(); restore?.(); restore = null })

describe("on a phone every bar's row is below the shell corners", () => {
  it.each([390, 360])('🔴 %s px: a bar with a title and no cluster puts its row under the corners', (width) => {
    restore = windowOf(width)
    const { container } = render(<TopBar left={<h1>Good afternoon</h1>} />)
    expect(container.querySelector('header')?.hasAttribute('data-stacked'), 'the row is under the corners').toBe(true)
  })

  it('at 640 px and wider, a bar with room keeps its row between the corners', () => {
    restore = windowOf(PHONE_MAX)
    const { container } = render(<TopBar left={<h1>Good afternoon</h1>} />)
    expect(container.querySelector('header')?.hasAttribute('data-stacked')).toBe(false)
  })
})
