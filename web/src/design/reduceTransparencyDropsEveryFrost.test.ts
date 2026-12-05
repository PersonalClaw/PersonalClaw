// @tier deep — reads the source tree: every frosted surface in the stylesheets
// @module-tag tree-scan
import { describe, it, expect } from 'vitest'
import { join, relative } from 'node:path'
import { filesUnder, readSource } from '../test/sourceTree'

// ── Reduce Transparency turns every frosted layer solid ─────────────────────────────────────────
//
// `prefers-reduced-transparency` appeared nowhere in web/src, so someone who turned on Reduce
// Transparency (System Settings › Accessibility › Display) still got every frosted layer: the
// dialog scrims, the slash and mention menus, the glass surfaces and the chips over the memory
// graph (the UI review's F3; HIG materials: materials "can differ in response to … accessibility
// settings that reduce transparency"; apple-design-motion § 14: raise the opacity, drop the blur).
//
// Now one `@media (prefers-reduced-transparency: reduce)` block in design/tokens.css answers it:
// no element whose classes carry a `backdrop-blur` utility blurs what is behind it, and `.glass`
// is the solid surface it already falls back to. This rail holds the block and holds every frost
// in the tree to it, so a new blur inherits the answer or reds here.
//
// jsdom evaluates no media query, so this reads the CSS the browser would.

const SRC = join(process.cwd(), 'src')
const TOKENS = join(SRC, 'design', 'tokens.css')
const css = readSource(TOKENS)

/** The body of the first `@media` block whose condition matches `condition`, braces balanced. */
function mediaBlock(text: string, condition: RegExp): string | null {
  const m = condition.exec(text)
  if (!m) return null
  let i = text.indexOf('{', m.index)
  const start = i + 1
  for (let depth = 1; depth > 0 && ++i < text.length;) {
    if (text[i] === '{') depth++
    else if (text[i] === '}') depth--
  }
  return text.slice(start, i)
}

/** The declarations of every rule in `block` whose selector list includes `selector`, joined. */
function ruleFor(block: string, selector: string): string {
  const rules = [...block.matchAll(/([^{}]+)\{([^{}]*)\}/g)]
  return rules
    .filter((r) => r[1].split(',').map((s) => s.trim().replace(/"/g, "'")).includes(selector))
    .map((r) => r[2])
    .join(';')
}

const REDUCE = /@media\s*\(\s*prefers-reduced-transparency\s*:\s*reduce\s*\)/g
const block = mediaBlock(css, new RegExp(REDUCE.source))
const strip = (s: string) => s.replace(/\/\*[\s\S]*?\*\//g, '')

describe('Reduce Transparency turns every frosted layer solid', () => {
  it('🔴 design/tokens.css answers it, once', () => {
    expect(block, 'no @media (prefers-reduced-transparency: reduce) block in design/tokens.css').not.toBeNull()
    expect(strip(css).match(REDUCE)?.length, 'one block, so there is one place to read the answer').toBe(1)
  })

  it('🔴 no backdrop-blur utility blurs what is behind it', () => {
    const decls = ruleFor(strip(block ?? ''), "[class*='backdrop-blur']")
    expect(decls, "a rule for [class*='backdrop-blur'] inside the block").not.toBe('')
    expect(decls).toMatch(/(^|;|\s)backdrop-filter\s*:\s*none/)
    expect(decls).toMatch(/-webkit-backdrop-filter\s*:\s*none/)
  })

  it('🔴 a glass surface is its solid fallback', () => {
    const decls = ruleFor(strip(block ?? ''), '.glass')
    expect(decls, 'a rule for .glass inside the block').not.toBe('')
    expect(decls).toMatch(/(^|;|\s)backdrop-filter\s*:\s*none/)
    expect(decls).toMatch(/-webkit-backdrop-filter\s*:\s*none/)
    // The same solid surface `.glass` falls back to where backdrop-filter is unsupported.
    expect(decls).toMatch(/background\s*:\s*var\(--color-surface-container\)/)
  })

  // ── every frost in the tree is one the block answers ──────────────────────────────────────────
  const code = filesUnder(SRC, (n) => /\.tsx?$/.test(n) && !/\.(test|doc)\./.test(n))
  const sheets = filesUnder(SRC, (n) => n.endsWith('.css'))

  it('the frost is real: the tree has backdrop-blur utilities and the glass surface', () => {
    // The vacuity guard: a walk that found nothing would pass the rows below over an empty tree.
    const uses = code.flatMap((f) => readSource(f).match(/\bbackdrop-blur(-[a-z0-9]+)?\b/g) ?? [])
    expect(uses.length, 'backdrop-blur utilities in the tree').toBeGreaterThanOrEqual(20)
    expect(strip(css)).toMatch(/\.glass\s*\{/)
  })

  it('no stylesheet frosts outside .glass and the block', () => {
    const found: string[] = []
    for (const f of sheets) {
      // The block itself, and `.glass`'s own rules, are the answer, not a frost to answer.
      // An `@supports (backdrop-filter: …)` condition asks; it frosts nothing.
      let text = strip(readSource(f)).replace(/@supports[^{]*\{/g, '{')
      if (f === TOKENS) {
        if (block) text = text.replace(block, '')
        text = text.replace(/\.glass\s*\{[^}]*\}/g, '')
      }
      for (const m of text.matchAll(/(?:-webkit-)?backdrop-filter\s*:\s*([^;}]+)/g)) {
        if (m[1].trim() !== 'none') found.push(`${relative(SRC, f)}: backdrop-filter: ${m[1].trim()}`)
      }
    }
    expect(found, 'a backdrop-filter the Reduce Transparency block does not reach').toEqual([])
  })

  /** Inline blurs the block cannot reach, each with why it stays. */
  const INLINE_KEPT: Record<string, string> = {
    'pages/loops/DesignCockpitPage.tsx':
      "the design cockpit's blur specimen: each swatch is the token's own value, shown to read it",
  }

  /** An arbitrary-property frost in a class (`[backdrop-filter:blur(8px)]`, `backdrop-[…]`): the block's
   *  `[class*='backdrop-blur']` selector does not reach it, so the tree may not hold one. */
  const ARBITRARY_FROST = /\[(?:-webkit-)?backdrop-filter:|\bbackdrop-\[/

  it('🔴 an arbitrary-property frost in a class is refused: the block cannot reach it', () => {
    // The rail's own reach, checked on specimens first, so a clean tree means something.
    for (const s of ['className="[backdrop-filter:blur(8px)]"', 'className="[-webkit-backdrop-filter:blur(4px)]"', 'className="backdrop-[blur(2px)]"']) {
      expect(ARBITRARY_FROST.test(s), s).toBe(true)
    }
    expect(ARBITRARY_FROST.test('className="backdrop-blur-sm"'), 'a utility the block reaches is not this').toBe(false)
    const found = code.filter((f) => ARBITRARY_FROST.test(readSource(f))).map((f) => relative(SRC, f)).sort()
    expect(found, 'an arbitrary backdrop-filter class: give the element a backdrop-blur utility instead').toEqual([])
  })

  it('an inline backdrop-filter is a listed specimen, not a surface', () => {
    const found = code
      .filter((f) => /\b(Webkit)?[bB]ackdropFilter\s*:/.test(readSource(f)))
      .map((f) => relative(SRC, f))
      .sort()
    expect(found, 'an inline backdropFilter in a style prop: give the element a backdrop-blur utility instead')
      .toEqual(Object.keys(INLINE_KEPT).sort())
  })
})
