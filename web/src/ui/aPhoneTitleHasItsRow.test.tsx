// @tier quick
import { afterEach, describe, expect, it } from 'vitest'
import { render, cleanup } from '@testing-library/react'
import { TopBar, PHONE_MAX } from './TopBar'
import { titleReserveFor, PHONE_TITLE_SHARE } from './HeaderActions'

// ── On a phone, the page's title has its row ─────────────────────────────────────────────────────
//
// At 390 px Home's greeting read "Goo…" and a chat's title "A plan for …" (the UI review's F10,
// seen on screen). The shell's corner cluster (more, Needs you, the bell, the buddy) floats over the
// right of the header row, so a bar that stayed between the corners left its title the band's
// leftover; and where the row did go below them, the title was owed a third of it while four icons
// beside it kept their places.
//
// Now, under `PHONE_MAX` (640 px), every bar's row is below the corners, and the title slot is owed
// `PHONE_TITLE_SHARE` (60%) of the row before the cluster's controls fold into its `…`. The cluster's
// floor (what never folds, and the `…`) still wins over the share. The rows below are at the review's
// 390 px and at 360 px: the row is the width less the bar's 16 px edges, 358 and 328 px. jsdom lays
// nothing out, so the split is read off its own function and the stacking off the bar's attribute;
// `e2e/aPhoneTitleHasItsRow.spec.ts` measures both in a browser.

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
    // Not on a phone, the old split: what the slot cannot shed plus a third of the row, at most 96.
    expect(titleReserveFor({ ...CHAT, inner, floor: DOTS_ONLY })).toBe(73 + 96)
  })

  it('🔴 a title that fits whole is owed its own width, no more', () => {
    expect(titleReserveFor({ hasContent: true, minWidth: 0, naturalWidth: 150, inner: 358, floor: DOTS_ONLY, phone: true })).toBe(150)
  })

  it('🔴 what never folds still keeps its place: the floor wins over the share', () => {
    // A 140 px floor at 390 px: the slot yields to 358 − 16 − 140 = 202 px, short of its 215.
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
