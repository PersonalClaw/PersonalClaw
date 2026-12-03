// @module-tag tree-scan
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'
import { filesUnder, readSource } from '../test/sourceTree'

// ── No text a person reads is set under 12 px ─────────────────────────────────────────────────────
//
// 12 px is the caption step (`[data-type="caption"]`, 0.75rem), the smallest text the type scale
// has. A few places sat under it at 11 px (0.6875rem): ArtifactCard's chip and meta line,
// RewindDivider's uppercase labels, the Learning and identity report counts, AgentDetail's two
// warnings and the terminal's hint pill. On a phone 11 px is the floor, and the uppercase labels at
// that size were the hardest text in the app to read (UI review). They're 12 px now.
//
// One exception, by what it is: ArtifactCard's preview is an `aria-hidden` miniature of the
// artifact's own text, drawn as a picture of the page rather than text to read, so it keeps its
// 10 px.

const SRC = join(process.cwd(), 'src')
const relOf = (path: string) => path.slice(SRC.length + 1).split('\\').join('/')
const SOURCES = filesUnder(SRC, (name) => /\.tsx?$/.test(name) && !/\.(test|spec)\.tsx?$/.test(name)).map(relOf).sort()

/** A Tailwind arbitrary size under 12 px: 11 or 10 px, or 0.6875 or 0.625 rem. */
const UNDER_12 = /\btext-\[(?:1[01]px|0\.6875rem|0\.625rem)\]/
/** The one file whose hidden miniature may keep 10 px: an `aria-hidden` line anywhere else is still
 *  text under the step, hidden or not, so the exemption is this file's line and no other. */
const MINIATURE = 'pages/artifacts/ArtifactCard.tsx'
/** A miniature of a page, drawn as a picture: hidden from assistive tech, not text to read. */
const PICTURE = /aria-hidden(?:="true")?/

describe('no text a person reads is set under 12 px', () => {
  it('walked the source tree', () => {
    expect(SOURCES.length).toBeGreaterThan(500)
    expect(SOURCES).toContain('pages/chat/transcript/RewindDivider.tsx')
  })

  it('no class sets text under the caption step', () => {
    const found = SOURCES.flatMap((rel) => readSource(join(SRC, rel)).split('\n')
      .map((line, i) => ({ line, at: `${rel}:${i + 1}` }))
      .filter(({ line }) => UNDER_12.test(line) && !(rel === MINIATURE && PICTURE.test(line)))
      .map(({ at }) => at))
    expect(found).toEqual([])
  })

  it('the one exception is still the hidden miniature, so the rule above has nothing else to pass', () => {
    const card = readSource(join(SRC, MINIATURE)).split('\n').filter((l) => UNDER_12.test(l))
    expect(card).toHaveLength(1)
    expect(card[0]).toMatch(PICTURE)
  })
})
