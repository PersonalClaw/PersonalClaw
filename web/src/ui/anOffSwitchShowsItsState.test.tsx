import { describe, expect, it } from 'vitest'
import { render } from '@testing-library/react'
import { Toggle } from './Toggle'
import { tokenValue } from '../design/tokenSheet'

// ── An off switch shows where it is and what it is ───────────────────────────────────────────────
//
// A switch's state is the knob's place on its track, so the knob has to stand out from the track,
// and the track's edge from the page, at the 3:1 a control needs (WCAG 1.4.11). Off, the knob was
// drawn in the on-primary ink and the track had no edge: in dark the knob read 1.32:1 on the track
// (#3f1008 on #333537) and the track 1.56:1 on the page, in light 1.21:1 both, so an off switch was
// an empty pill in dark and close to nothing in light (UI review, Settings at 390 and 1280).
//
// Off, the knob and a 1 px ring round the track are both the muted ink, `--color-on-surface-low`:
// 4.42:1 on the track in dark and 7.77:1 in light, and the ring at least 5.17:1 on every ground a
// switch sits on. The review's first pick for the ring, `--color-outline`, is the same grey in both
// modes and reads under 3:1 on the light canvas (2.88), surface-low (2.94) and surface-high (2.81).
// The rows below read what the component paints and measure it on each ground, in both modes.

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

/** SC 1.4.11, non-text contrast: a control's parts and the state they show. */
const NON_TEXT = 3
/** The grounds a switch is drawn on: the page, a card, a row and a raised panel. */
const GROUNDS = ['--color-canvas', '--color-surface', '--color-surface-low', '--color-surface-container', '--color-surface-high']
const MODES = ['dark', 'light'] as const

/** The one token a `var(--x)` paint names. */
function tokenOf(paint: string | undefined, what: string): string {
  const m = /var\((--[a-z0-9-]+)\)/.exec(paint ?? '')
  if (!m) throw new Error(`${what} paints no token: ${paint}`)
  return m[1]
}

/** What an off switch paints: its track, the ring on the track's edge and its knob. */
function offPaint(props: Partial<Parameters<typeof Toggle>[0]> = {}) {
  const { container } = render(<Toggle on={false} onChange={() => {}} label="Timestamps" {...props} />)
  const knob = container.querySelector<HTMLElement>('.rounded-full')!
  const track = knob.parentElement!
  const ring = /inset 0 0 0 1px (var\(--[a-z0-9-]+\))/.exec(track.style.boxShadow)?.[1]
  return {
    track: tokenOf(track.style.background, 'the track'),
    ring: ring ? tokenOf(ring, 'the ring') : null,
    knob: tokenOf(knob.style.background, 'the knob'),
  }
}

describe('an off switch shows its state, in both modes', () => {
  for (const mode of MODES) {
    it(`the knob stands out from the track at ${NON_TEXT}:1 (${mode})`, () => {
      const p = offPaint()
      const ratio = contrast(tokenValue(p.knob, mode), tokenValue(p.track, mode))
      expect(ratio, `${p.knob} on ${p.track}, ${mode}`).toBeGreaterThanOrEqual(NON_TEXT)
    })

    it(`the track's ring stands out from every ground at ${NON_TEXT}:1 (${mode})`, () => {
      const p = offPaint()
      expect(p.ring, 'the off track has a 1 px ring').not.toBeNull()
      const low = GROUNDS.map((g) => ({ g, ratio: contrast(tokenValue(p.ring!, mode), tokenValue(g, mode)) }))
        .filter((r) => r.ratio < NON_TEXT)
        .map((r) => `${r.g} ${r.ratio.toFixed(2)}`)
      expect(low, `${p.ring} as the ring, ${mode}`).toEqual([])
    })
  }

  it('paints the same off state at both sizes and as a display-only switch', () => {
    const md = offPaint()
    expect(offPaint({ size: 'sm' })).toEqual(md)
    expect(offPaint({ onChange: undefined, readOnly: true })).toEqual(md)
  })

  it('leaves the on state as it was: the knob in on-primary on the primary track, with no ring', () => {
    const { container } = render(<Toggle on onChange={() => {}} label="Timestamps" />)
    const knob = container.querySelector<HTMLElement>('.rounded-full')!
    const track = knob.parentElement!
    expect(tokenOf(track.style.background, 'the track')).toBe('--color-primary')
    expect(tokenOf(knob.style.background, 'the knob')).toBe('--color-on-primary')
    expect(track.style.boxShadow).toBe('')
  })
})
