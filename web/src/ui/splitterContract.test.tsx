// @module-tag tree-scan
import { describe, it, expect } from 'vitest'
import { join } from 'node:path'
import { filesUnder, readSource } from '../test/sourceTree'

// ── `role="separator"` on a resize handle is the window-splitter promise ───────────────────────
//
// The APG splitter is a role PLUS a keyboard contract: arrow keys move it, and it reports where it
// sits (`aria-valuenow` within min/max). `ui/NavRail` declared the role and implemented none of it —
// measured before the fix: `tabindex` null, no key handler, no `aria-valuenow`, no accessible name.
// So the rail could only be resized by dragging a 1px strip with a mouse (WCAG 2.1.1, and 2.5.7 for
// the drag-only gesture) while announcing itself as a control that does none of that. Same shape as
// `aria-modal` without a trap and `aria-haspopup` with no popup: a declaration nothing stands behind.
//
// 🔑 THE CANONICAL FORM WAS ALREADY IN THE TREE — as a HOOK, `ui/useResizablePanel`. It carries the
// whole splitter: pointer-drag with pointer CAPTURE (so a drag crossing an iframe/editor can't stick),
// arrow/Home/End keyboard resize, and persisted size. `pages/code/CodeCockpitPage.tsx` uses it for its
// panel splitter and terminal drawer; `ui/NavRail` and `ui/SidePanel` converged onto it rather than
// each re-deriving the keyboard math. The hook was moved out of `pages/code/` into `ui/` for exactly
// this reason — a page-private hook cannot be a shared primitive.
//
// ── The rest of the family, recorded rather than silently left ─────────────────────────────────
//
// Eight drag-to-resize handles exist. This rail governs the ones that CLAIM to be splitters; the others
// are pointer-only and do not lie about it, which is a smaller defect but still one:
//
//   pages/code/CodeCockpitPage  ×2   full pattern (via the hook)   ← canonical (the terminal's is in
//                                                                   `pages/code/cockpit/BottomTerminal` now)
//   ui/NavRail                       full pattern                  ← inline, its own state
//   ui/SidePanel                     full pattern (via the hook)
//   ui/PaneHost                      full pattern (via the hook)   ← the shared pane host
//   pages/chat/ChatFilePanel         full pattern (via the hook)
//   pages/terminal/TerminalDrawer    full pattern (via the hook)   ← this change
//   ui/Composer                      pointer-only  ← the last one, deferred on a TASTE CALL
//
// 🪤 ONLY `ui/Composer` REMAINS POINTER-ONLY, and it is deferred for a reason that is not the hook's to
// settle: its handle sits directly above the primary chat input, so making it a focusable splitter puts
// a tab stop in front of the app's most-used control. That is an owner taste call — weakened further
// because the textarea already auto-grows with content, so keyboard resize is a convenience there, not
// an access necessity. (Its key `composer-resth2` also lacks the `-w` suffix, but the hook's
// `storageKey` override — added for the terminal drawer — already solves that half.) Failing it today
// would invite the cheap fix of DELETING a role to go green. What the rail guarantees is that nobody can
// ship the NavRail defect again: claiming the role obliges the contract.
//
// TerminalDrawer was the adopter that justified the hook's two generalisations — a `max` thunk (its
// ceiling is `innerHeight × MAX_FRAC`) and a `storageKey` override (its `terminal-drawer-h` key predates
// the `-w` convention). Both are real, used-now capabilities, not speculative API.

const SRC = join(process.cwd(), 'src')
const walk = (d: string): string[] => filesUnder(d, (n) => /\.tsx$/.test(n) && !/\.(test|doc)\.tsx$/.test(n))
const strip = (s: string) => s.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '')
const files = () => walk(SRC).map((abs) => ({ rel: abs.slice(SRC.length + 1), src: strip(readSource(abs)) }))

/** The `role="separator"` elements in *src* that claim to be a splitter: one a pointer or key moves,
 *  or that names an orientation to be moved along. A static separator, a menu's hairline between two
 *  groups of rows (`HeaderMenu`'s breaks), claims nothing: it is not focusable and holds no value. */
function splitterClaims(src: string): string[] {
  // Each element that names the role, read from its opening `<` to the end of its tag. A JSX
  // attribute may hold an arrow (`=>`), so the tag's end is the first `/>` or `>` that is not one.
  return [...src.matchAll(/role="separator"/g)].map((m) => {
    const start = src.lastIndexOf('<', m.index)
    const rest = src.slice(m.index)
    const end = rest.search(/\/>|(?<!=)>/)
    return src.slice(start, m.index + (end < 0 ? rest.length : end + 1))
  }).filter((el) => /tabIndex|onKey|onPointer|onMouse|aria-orientation/.test(el))
}

describe('a declared splitter implements the splitter contract', () => {
  const claimants = () => files().filter((f) => splitterClaims(f.src).length > 0)

  it('finds the claimants — not vacuous', () => {
    expect(claimants().map((f) => f.rel).sort()).toEqual([
      'pages/chat/ChatFilePanel.tsx',
      // The cockpit terminal's top-edge handle and its side panels' handle, which moved out of
      // `CodeCockpitPage` into their own modules.
      'pages/code/cockpit/BottomTerminal.tsx',
      'pages/code/cockpit/CollapsiblePanel.tsx',
      'pages/terminal/TerminalDrawer.tsx',
      // A list page's panel, on its left edge.
      'ui/ListBesideDetail.tsx',
      'ui/NavRail.tsx',
      // The shared pane host's handle, on the edge that faces the work.
      'ui/PaneHost.tsx',
      'ui/SidePanel.tsx',
    ])
  })

  it('each one is focusable, keyboard-operable and reports its value', () => {
    // THE RATCHET. Every piece is separately load-bearing: without tabIndex it cannot be reached,
    // without a key handler the role is a lie, and without valuenow a screen-reader user is moving a
    // control that never says where it got to.
    const bad: string[] = []
    for (const { rel, src } of claimants()) {
      const missing = [
        /tabIndex=\{0\}/.test(src) ? '' : 'not focusable',
        /onKeyDown/.test(src) ? '' : 'no key handler',
        /aria-valuenow/.test(src) ? '' : 'no aria-valuenow',
        /aria-valuemin/.test(src) && /aria-valuemax/.test(src) ? '' : 'no min/max',
      ].filter(Boolean)
      if (missing.length) bad.push(`${rel}: ${missing.join(', ')}`)
    }
    expect(bad, `a declared separator must be operable:\n  ${bad.join('\n  ')}`).toEqual([])
  })

  it("the name tells you it takes arrow keys — a splitter you can't guess at is unusable", () => {
    for (const { rel, src } of claimants()) {
      expect(src, `${rel} must name the interaction`).toMatch(/aria-label=\{?[`"']Resize [^`"']*arrow keys/)
    }
  })

  it('a focused splitter is visible', () => {
    // It is a 1–2px seam; without a focus style, keyboard focus lands somewhere invisible.
    for (const { rel, src } of claimants()) {
      expect(src, `${rel} needs a focus-visible seam`).toMatch(/focus-visible:bg-primary/)
    }
  })

  it('the matcher fires on the exact shape NavRail shipped', () => {
    // Sabotage, both directions: role + pointer handler only.
    const navRailBefore = '<div role="separator" aria-orientation="vertical" onMouseDown={() => {}} />'
    expect(splitterClaims(navRailBefore)).toHaveLength(1)
    // A pointer handler alone, or a key handler alone, is a claim too.
    expect(splitterClaims('<div onPointerDown={start} role="separator" className="seam" />')).toHaveLength(1)
    expect(splitterClaims('<div role="separator" onKeyDown={key} />')).toHaveLength(1)
    // A menu's static break between two groups of rows is no splitter.
    expect(splitterClaims('<div role="separator" data-menu-break className="mx-m my-0.5 h-px" />')).toEqual([])
    expect(/tabIndex=\{0\}/.test(navRailBefore)).toBe(false)
    expect(/aria-valuenow/.test(navRailBefore)).toBe(false)
  })
})
