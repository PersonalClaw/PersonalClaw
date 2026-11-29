/** Settings › Appearance shows a backdrop dial only when the chosen Background uses it. With no
 *  backdrop (the default) the dot and glow dials tuned nothing and filled the Backdrop & motion
 *  section; they show again once a Background that draws them is picked. Which Background uses which
 *  dial follows what `ui/DotGlow` draws for each: the dot lattice for waves and still, the halo for
 *  waves and glow. */
import { describe, it, expect } from 'vitest'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { BG_STYLES, TOKENS, dialApplies } from '../../design/tokenRegistry'

const DOT_DIALS = ['--surface-angle', '--surface-distance', '--dot-size', '--dot-density', '--dot-shape', '--dot-pattern', '--wave-amount']

describe('a backdrop dial shows only for a Background that uses it', () => {
  it.each(DOT_DIALS)('%s is the dot lattice\'s: waves and still', (dial) => {
    expect(BG_STYLES.filter((bg) => dialApplies(dial, bg))).toEqual(['waves', 'still'])
  })

  it("the glow is the halo's: waves and glow", () => {
    expect(BG_STYLES.filter((bg) => dialApplies('--glow', bg))).toEqual(['waves', 'glow'])
  })

  it('no Background hides the Background itself, or a dial every Background shares', () => {
    for (const dial of ['--bg-style', '--anim-speed', '--bounciness', '--expressiveness', '--duration-short']) {
      expect(BG_STYLES.every((bg) => dialApplies(dial, bg)), dial).toBe(true)
    }
  })

  it('every 3D surface dial but Background is one the lattice draws, so a new one is not left showing', () => {
    const surface = TOKENS.filter((t) => t.group === '3D surface' && t.varName !== '--bg-style').map((t) => t.varName)
    expect(surface.length).toBeGreaterThan(0)
    for (const dial of surface) expect(dialApplies(dial, 'none'), dial).toBe(false)
  })

  it("Appearance's sections read the chosen Background", () => {
    const panel = readFileSync(join(process.cwd(), 'src/pages/settings/DesignPanel.tsx'), 'utf8')
    expect(panel).toMatch(/TOKENS\.filter\(\(t\) => groups\.includes\(t\.group\) && dialApplies\(t\.varName, bg\)\)/)
  })
})
