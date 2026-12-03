// @module-tag tree-scan
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'
import { filesUnder, readSource } from '../test/sourceTree'
import { tokenValue } from './tokenSheet'

// ── A small chip's text clears AA on the chip's own fill ──────────────────────────────────────────
//
// The muted ink on the highest surface, `text-on-surface-low` on `bg-surface-highest`, reads
// 4.42:1 in dark (#9a9b9c on #333537), under the 4.5:1 that 12 px text needs; light passes at
// 7.77:1. That pairing painted five chips at rest: Apps' "Default" and "First-party", the prompt
// palette's variables count, the inbox triage digest's resting chip and a triage rule's "cooling
// off" (UI review, dark mode). Those chips' text is now `text-on-surface-var`, 7.23:1 in dark,
// on the same fill. The rows below measure the pair the chips use in both modes, and refuse a
// class string that puts the muted ink on the highest surface at rest again. A `hover:` fill
// doesn't count: every one of those also switches to `hover:text-on-surface`.

function luminance(hex: string): number {
  const h = hex.replace('#', '')
  const chan = (i: number) => {
    const c = parseInt(h.slice(i, i + 2), 16) / 255
    return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4)
  }
  return 0.2126 * chan(0) + 0.7152 * chan(2) + 0.0722 * chan(4)
}
function contrast(a: string, b: string): number {
  const la = luminance(a), lb = luminance(b)
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05)
}

/** WCAG 1.4.3 for text under 18 px, which every chip is. */
const AA = 4.5
const MODES = ['dark', 'light'] as const

const SRC = join(process.cwd(), 'src')
const relOf = (path: string) => path.slice(SRC.length + 1).split('\\').join('/')
const SOURCES = filesUnder(SRC, (name) => /\.tsx?$/.test(name) && !/\.(test|spec)\.tsx?$/.test(name)).map(relOf).sort()

/** Each string literal in *text* that holds both classes unprefixed, by line. */
function mutedOnHighest(text: string): number[] {
  const lines: number[] = []
  text.split('\n').forEach((line, i) => {
    for (const lit of line.match(/(['"`])(?:(?!\1).)*\1/g) ?? []) {
      const classes = lit.slice(1, -1).split(/\s+/)
      if (classes.includes('bg-surface-highest') && classes.includes('text-on-surface-low')) lines.push(i + 1)
    }
  })
  return lines
}

describe('a small chip\'s text clears AA on its fill', () => {
  for (const mode of MODES) {
    it(`the chips' pair, text-on-surface-var on surface-highest, clears ${AA}:1 (${mode})`, () => {
      const ratio = contrast(tokenValue('--color-on-surface-var', mode), tokenValue('--color-surface-highest', mode))
      expect(ratio).toBeGreaterThanOrEqual(AA)
    })
  }

  it('the pair it replaced is the one under AA, so the rail below guards a real failure', () => {
    expect(contrast(tokenValue('--color-on-surface-low', 'dark'), tokenValue('--color-surface-highest', 'dark'))).toBeLessThan(AA)
  })

  it('walked the source tree', () => {
    expect(SOURCES.length).toBeGreaterThan(500)
    expect(SOURCES).toContain('pages/apps/AppsSection.tsx')
  })

  it('no class string puts the muted ink on the highest surface at rest', () => {
    const found = SOURCES.flatMap((rel) => mutedOnHighest(readSource(join(SRC, rel))).map((n) => `${rel}:${n}`))
    expect(found).toEqual([])
  })
})
