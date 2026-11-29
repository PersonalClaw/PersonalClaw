import { test, expect, type Page } from '@playwright/test'
import { gotoRoute, seedTheme } from './helpers'
import { THEMES, type Theme } from './routes'
import {
  BASELINED_STEPS,
  COMPACT_WIDTHS,
  STEP_NAMES,
  STEPS,
  TAB_CAP,
  WIDTHS,
  accessibilityTree,
  coverageFindings,
  findingKey,
  knownFindings,
  reachStep,
  reducedMotionFindings,
  runMatrix,
  settleMotion,
  stepVerdict,
  tabWalk,
  keyboardFindings,
  type SurfaceContext,
} from './surfaceChecks'

// ── The UI quality check can fail, on every axis, in one run ─────────────────────────────────────
//
// `surfaces.spec.ts` runs `runMatrix` over every surface and reports each step's findings under the
// step's own name, softly, so one surface reports every check that failed on it. Every step returns
// `[]` on a healthy surface, which reads exactly like a step that has gone blind. So this plants one
// defect of each kind on ONE surface, runs the SAME `runMatrix` once with a step that collects
// instead of asserting, and requires each defect under the step that owns it.
//
// The planted nodes live outside `#root`, so the app's re-renders on resize and zoom leave them in
// place. They are the FIRST children of <body>, so the keyboard walk reaches them before its cap,
// and each carries a `probe-` id or name the findings are matched by.

const PLANT = `(() => {
  const style = document.createElement('style')
  style.id = 'probe-style'
  style.textContent = [
    '@keyframes probe-spin { to { transform: rotate(360deg) } }',
    // A faint focus ring: drawn only on focus, so it announces focus, at about 1.1:1 on white.
    '#probe-faint:focus-visible { outline: 2px solid #eeeeee; outline-offset: 2px }',
  ].join('\\n')
  document.head.appendChild(style)
  const host = document.createElement('div')
  host.id = 'probe-host'
  host.style.cssText = 'position:absolute;left:0;top:0;z-index:2147483647;width:300px;background:#ffffff;color:#000000'
  host.innerHTML = [
    // 1. axe: a button with no accessible name (button-name, critical)
    '<button id="probe-nameless" style="width:48px;height:48px"></button>',
    // 2. a mouse-only control: a pointer cursor with no tag, role or tab stop
    '<div style="cursor:pointer;width:120px;height:48px">probe-mouse-only</div>',
    // Two controls that look alike: the same tag, classes and name. They are two stops, so the
    // walk goes on past them to the next defect.
    '<button class="probe-twin" style="width:120px;height:48px">probe-twin</button>',
    '<button class="probe-twin" style="width:120px;height:48px">probe-twin</button>',
    // 3. a focus stop that changes nothing when focused
    '<button style="outline:none;width:160px;height:48px">probe-unannounced</button>',
    // 11. a tab stop no Tab press lands on: it hands its focus on as it takes it
    '<button id="probe-skipped" style="width:160px;height:48px">probe-skipped</button>',
    '<button style="width:160px;height:48px">probe-after-skipped</button>',
    // 4. a looping animation that escapes the reduced-motion rule
    '<div id="probe-spinner" style="width:48px;height:48px;animation:probe-spin 2s linear infinite;animation-duration:2s !important">probe-spinner</div>',
    // 5. 400 px wide: past the edge at 320 and 390
    '<div id="probe-wide-400" style="width:400px;height:8px"></div>',
    // 6. 360 px wide: past the edge at 320 only
    '<div id="probe-wide-360" style="width:360px;height:8px"></div>',
    // 12. a right-aligned row too wide for its column: its first control runs wholly off the left
    // edge, where nothing scrolls (the second is cut but still partly in sight)
    '<div style="width:100px;display:flex;justify-content:flex-end">',
    '<button style="flex:none;width:140px;height:48px">probe-reach-past</button>',
    '<button style="flex:none;width:120px;height:48px">probe-reach-cut</button>',
    '</div>',
    // 12b. a closed drawer: parked past the start edge on purpose, and inert, so out of reach by design
    '<div inert style="position:fixed;left:-400px;top:0;width:300px"><button style="width:140px;height:48px">probe-reach-drawer</button></div>',
    // 7. a 40 px compact target
    '<button style="width:40px;height:40px">probe-target-40</button>',
    // 8. text that fits at 100% and clips at 200%
    '<div id="probe-clip-at-zoom" style="height:20px;overflow:hidden;font-size:1rem;line-height:1.2rem">probe-clip-at-zoom</div>',
    // 9. a focus order that runs backwards: DOM order a, b; drawn b, a
    '<div style="display:flex;flex-direction:row-reverse;width:300px">',
    '<button style="width:120px;height:48px">probe-order-a</button>',
    '<button style="width:120px;height:48px">probe-order-b</button>',
    '</div>',
    // 10. an accessibility-tree change: a heading the baseline does not have
    '<h2>probe-aria-heading</h2>',
    // and a focus ring with too little contrast to see
    '<button id="probe-faint" style="width:160px;height:48px">probe-faint-ring</button>',
  ].join('')
  document.body.prepend(host)
  const skipped = document.getElementById('probe-skipped')
  skipped.addEventListener('focus', () => skipped.nextElementSibling.focus())
})()`

async function loadClean(page: Page, theme: Theme): Promise<void> {
  // 🪤 A real load each time. Going to the #/dashboard the page is already on is a same-document
  // navigation, so what a row planted stayed: a row's second load walked its first plant again. The
  // stale-declaration half of the script-trap row read the trap still held and said nothing, and
  // the frame row's walk was scoped to the modal its first half left open.
  if (page.url() !== 'about:blank') await page.goto('about:blank')
  await seedTheme(page, theme)
  await gotoRoute(page, 'dashboard')
}

// Every check runs in both themes in the matrix, so each one is shown to fail in both.
for (const theme of THEMES) test.describe(`the UI quality check reports every planted defect, each under its own step (${theme})`, { tag: '@ui-quality' }, () => {
  // One test runs the whole matrix, as each surface test does.
  test.describe.configure({ timeout: 180_000 })

  test(`one run reports every planted defect on one surface (${theme})`, async ({ page }) => {
    await loadClean(page, theme)
    // The tree as it stands before the plant is this run's baseline, so the heading is the change.
    const before = await accessibilityTree(page)
    await page.evaluate(PLANT)

    const found = new Map<string, string[]>()
    const held = new Map<string, boolean>()
    await runMatrix(
      page,
      { where: `#/dashboard (${theme}, planted)`, theme, kind: 'route', route: 'dashboard' },
      // Every width's target baseline is empty and no step has known findings, so every planted
      // defect is a finding.
      {
        tree: before,
        targets: Object.fromEntries(COMPACT_WIDTHS.map((w) => [String(w), []])),
        known: Object.fromEntries(BASELINED_STEPS.map((s) => [s, []])),
        adopt: false,
      },
      async (name, findings, baselined) => {
        found.set(name, await findings())
        held.set(name, baselined)
      },
    )

    // Every step ran, and none was skipped on the way.
    expect([...found.keys()]).toEqual([...STEP_NAMES])

    // A refresh rewrites what a step held to a baseline found, and still fails on the three held to
    // zero: their planted defects fail it as they fail a compare (`stepVerdict`).
    const zero = [STEPS.detectors, STEPS.motion, STEPS.keyboard, STEPS.coverage]
    expect([...held].filter(([, b]) => !b).map(([name]) => name)).toEqual(zero)
    for (const name of zero) expect(stepVerdict(found.get(name) ?? [], false, true), `${name} on a refresh`).toBe('failed')
    expect(stepVerdict(found.get(STEPS.tree) ?? [], true, true), 'the tree on a refresh').toBe('rewritten')
    expect(stepVerdict(found.get(STEPS.tree) ?? [], true, false), 'the tree on a compare').toBe('failed')

    const under = (step: string, probe: string) =>
      expect((found.get(step) ?? []).join('\n'), `${step} did not report ${probe}`).toContain(probe)

    under(STEPS.axe, 'button-name')
    under(STEPS.detectors, 'probe-mouse-only')
    under(STEPS.keyboard, 'probe-unannounced')
    under(STEPS.coverage, 'probe-skipped')
    under(STEPS.motion, 'probe-spin')
    under('overflow at 390px', 'probe-wide-400')
    under('overflow at 320px', 'probe-wide-360')
    expect((found.get('overflow at 390px') ?? []).join('\n'), 'a 360 px element fits at 390').not.toContain('probe-wide-360')
    for (const w of WIDTHS) {
      under(reachStep(w), 'probe-reach-past')
      expect((found.get(reachStep(w)) ?? []).join('\n'), `a control still partly in sight at ${w}px is in reach`).not.toContain('probe-reach-cut')
      expect((found.get(reachStep(w)) ?? []).join('\n'), `a closed (inert) drawer's control is not reported at ${w}px`).not.toContain('probe-reach-drawer')
    }
    // Target keys fold digits, so a baseline survives a count changing: the probe is `probe-target-#`.
    for (const w of COMPACT_WIDTHS) under(`44 px targets at ${w}px`, 'probe-target-#')
    under(STEPS.zoom, 'probe-clip-at-zoom')
    under(STEPS.order, 'probe-order-b')
    under(STEPS.tree, 'probe-aria-heading')
    under(STEPS.contrast, 'probe-faint-ring')
  })

  // The Tab walk goes round the focus ring once and says what it covered. It once ended at the
  // first stop that looked like an earlier one, so on an opened chat an answer's Copy, drawn as the
  // user turn's Copy above it, ended the walk, and the composer, the helper and the inspector were
  // never read. Each row plants at the top of the page, before the dashboard's own stops.
  const plantTop = (page: Page, html: string) =>
    page.evaluate((markup) => {
      const host = document.createElement('div')
      host.id = 'probe-walk'
      host.style.cssText = 'position:absolute;left:0;top:0;z-index:2147483647;width:300px;background:#ffffff;color:#000000'
      host.innerHTML = markup
      document.body.prepend(host)
    }, html)
  const ctxOf = (theme: Theme, what: string): SurfaceContext => ({ where: `#/dashboard (${theme}, ${what})`, theme, kind: 'route', route: 'dashboard' })
  const names = (walk: { stops: { name: string }[] }) => walk.stops.map((x) => x.name)

  test(`two controls that look alike are two stops, and the walk goes on past them (${theme})`, async ({ page }) => {
    await loadClean(page, theme)
    await plantTop(page, '<button class="probe-twin">probe-twin</button><button class="probe-twin">probe-twin</button><button>probe-after-twins</button>')
    const walk = await tabWalk(page)
    expect(names(walk).filter((n) => n === 'probe-twin'), 'both twins are stops').toHaveLength(2)
    expect(names(walk), 'the walk reaches what comes after the twins').toContain('probe-after-twins')
  })

  test(`a script that takes the first Tab press still leaves the page read from the top (${theme})`, async ({ page }) => {
    await loadClean(page, theme)
    // As an open slash menu takes Tab to choose its command: the first press sends focus to the
    // page's last control. The walk goes round past the end and reads the top it skipped.
    await plantTop(page, '<button>probe-before-handler</button>')
    await page.evaluate(() => {
      const target = document.createElement('button')
      target.textContent = 'probe-handler-target'
      document.body.append(target)
      const take = (e: KeyboardEvent) => {
        if (e.key !== 'Tab') return
        e.preventDefault()
        e.stopPropagation()
        document.removeEventListener('keydown', take, true)
        target.focus()
      }
      document.addEventListener('keydown', take, true)
    })
    const walk = await tabWalk(page)
    expect(names(walk), 'the top the first press skipped is read').toContain('probe-before-handler')
    expect(walk.unreached.filter((u) => u.includes('probe-')), 'nothing planted is a gap').toEqual([])
    expect(walk.held, 'a wrap past the end of the page is no trap').toBeNull()
  })

  test(`a focus treatment that transitions in is read once it lands, without a fixed wait (${theme})`, async ({ page }) => {
    await loadClean(page, theme)
    // The walk waits out what focus sets moving on a stop, not a fixed delay: a ring that fades in
    // over 200 ms is still read as announced, and its contrast at rest, not mid-fade.
    await plantTop(page, '<style>#probe-slow-ring{outline:3px solid transparent;transition:outline-color 200ms linear}' +
      '#probe-slow-ring:focus-visible{outline-color:#000000}</style><button id="probe-slow-ring" style="background:#ffffff;color:#000000">probe-slow-ring</button>')
    const walk = await tabWalk(page)
    const stop = walk.stops.find((x) => x.name === 'probe-slow-ring')
    expect(stop, 'the walk reads the planted stop').toBeTruthy()
    expect(stop!.announced, 'its fading-in ring announces focus').toBe(true)
    expect(stop!.ring === null || stop!.ring >= 3, `its ring is read at rest (${stop!.ring})`).toBe(true)
  })

  test(`a focus treatment a script applies just after focus moves is still waited for (${theme})`, async ({ page }) => {
    await loadClean(page, theme)
    // A component's own focus handler that sets a class once its update commits, a microtask after
    // the focus event, starts its transition only then. A wait that looks for what is moving at
    // once sees nothing, reads the stop at rest before the class has gone, and calls it a stop
    // whose focus changes nothing visible.
    await plantTop(page, '<style>#probe-late-ring{outline:3px solid #e5e5e5;transition:outline-color 150ms linear}' +
      '#probe-late-ring.probe-on{outline-color:#000000}</style><button id="probe-late-ring" style="background:#ffffff;color:#000000">probe-late-ring</button>')
    await page.evaluate(() => {
      const b = document.getElementById('probe-late-ring')!
      b.addEventListener('focus', () => queueMicrotask(() => b.classList.add('probe-on')))
      b.addEventListener('blur', () => queueMicrotask(() => b.classList.remove('probe-on')))
    })
    const walk = await tabWalk(page)
    const stop = walk.stops.find((x) => x.name === 'probe-late-ring')
    expect(stop, 'the walk reads the planted stop').toBeTruthy()
    expect(stop!.announced, 'its ring, set a microtask after focus, announces focus').toBe(true)
    expect(stop!.ring !== null && stop!.ring >= 3, `its ring is read once it has landed (${stop!.ring})`).toBe(true)
  })

  test(`a Tab press that leaves focus where it is, is a keyboard trap (${theme})`, async ({ page }) => {
    await loadClean(page, theme)
    await plantTop(page, '<button id="probe-trap">probe-trap</button>')
    await page.evaluate(() => document.getElementById('probe-trap')!.addEventListener('keydown', (e) => { if (e.key === 'Tab') e.preventDefault() }))
    const walk = await tabWalk(page)
    expect(keyboardFindings(walk, ctxOf(theme, 'trap')).join('\n')).toContain('keyboard trap (WCAG 2.1.2)')
    expect(keyboardFindings(walk, ctxOf(theme, 'trap')).join('\n')).toContain('probe-trap')
  })

  // A field with its own menu open (the composer's slash and @ menus): Tab picks the highlighted item
  // and keeps focus in the field, for what comes after it. One such press, closing the menu, is the
  // field's completion; the walk goes on. Each way it could hide a real trap stays one.
  const COMBO = '<input id="probe-combo" aria-label="probe-combo" aria-controls="probe-pop" aria-activedescendant="probe-opt">' +
    '<div role="listbox" id="probe-pop" aria-label="probe-pop"><div role="option" id="probe-opt">probe-opt</div></div>' +
    '<button>probe-after</button>'
  const comboKeys = (page: Page, how: 'picks' | 'stays open' | 'eats the next Tab' | 'no menu') =>
    page.evaluate((how) => {
      const f = document.getElementById('probe-combo')!
      if (how === 'no menu') {
        f.removeAttribute('aria-controls'); f.removeAttribute('aria-activedescendant'); document.getElementById('probe-pop')!.remove()
      }
      f.addEventListener('keydown', (e) => {
        if (e.key !== 'Tab' || e.shiftKey) return
        const pop = document.getElementById('probe-pop')
        if (!pop && how === 'picks') return
        e.preventDefault()
        // As the composer's own effect does after the pick commits: the menu and the editor's
        // attributes go a moment later, not in the key's own handler.
        if (pop && how !== 'stays open') setTimeout(() => { pop.remove(); f.removeAttribute('aria-controls'); f.removeAttribute('aria-activedescendant') }, 0)
      })
    }, how)

  test(`a field whose one Tab picks from its open menu and stays is no trap, and the walk goes on (${theme})`, async ({ page }) => {
    await loadClean(page, theme)
    await plantTop(page, COMBO)
    await comboKeys(page, 'picks')
    const walk = await tabWalk(page)
    expect(walk.trapped, 'one completion press is no trap').toBeNull()
    expect(names(walk), 'the walk reads the stop after it').toContain('probe-after')
  })

  for (const how of ['stays open', 'eats the next Tab', 'no menu'] as const) {
    test(`a field whose Tab ${how === 'no menu' ? 'is eaten with no menu open' : how === 'stays open' ? 'picks and leaves its menu open' : 'picks, then eats the next Tab too'} is a keyboard trap (${theme})`, async ({ page }) => {
      await loadClean(page, theme)
      await plantTop(page, COMBO)
      await comboKeys(page, how)
      const walk = await tabWalk(page)
      expect(keyboardFindings(walk, ctxOf(theme, how)).join('\n')).toContain('keyboard trap (WCAG 2.1.2)')
      expect(walk.trapped).toContain('probe-combo')
    })
  }

  test(`a walk that stops at its limit says so, and a surface's own limit clears itself (${theme})`, async ({ page }) => {
    await loadClean(page, theme)
    await plantTop(page, Array.from({ length: TAB_CAP + 10 }, (_, i) => `<button>probe-many-${i}</button>`).join(''))
    const walk = await tabWalk(page)
    expect(walk.capped, 'the walk stopped at its cap').toBe(true)
    const found = coverageFindings(walk, ctxOf(theme, 'many')).join('\n')
    expect(found).toContain(`stopped at its limit of ${TAB_CAP} presses`)
    expect(found, 'what it never reached is named').toContain('probe-many-')
    // A limit a surface no longer needs is a finding until its entry drops it.
    const short = { ...walk, stops: walk.stops.slice(0, 5), presses: 5, capped: false, unreached: [] }
    expect(coverageFindings(short, { ...ctxOf(theme, 'short'), walkLimit: { stops: 120, why: 'probe' } }).join('\n')).toContain('delete the limit')
  })

  test(`a script's focus trap with no dialog role holds the walk, and what lies outside it is no gap (${theme})`, async ({ page }) => {
    await loadClean(page, theme)
    // As the command palette keeps one: Tab on its last control goes back to its first, and the
    // page after it is out of reach while it is open.
    await plantTop(page, '<div id="probe-trap-box"><button>probe-in-trap-1</button><button>probe-in-trap-2</button></div><button>probe-outside-trap</button>')
    await page.evaluate(() => {
      const box = document.getElementById('probe-trap-box')!
      box.addEventListener('keydown', (e) => {
        const b = box.querySelectorAll('button')
        if (e.key === 'Tab' && document.activeElement === b[b.length - 1]) { e.preventDefault(); (b[0] as HTMLElement).focus() }
      })
    })
    const ctx = ctxOf(theme, 'script trap')
    const walk = await tabWalk(page, undefined, ['#probe-trap-box'])
    expect(names(walk)).toEqual(['probe-in-trap-1', 'probe-in-trap-2'])
    expect(coverageFindings(walk, ctx), 'the page outside the trap is not a gap').toEqual([])
    // Not a gap, and not quiet either: undeclared, the trap is a keyboard-only finding.
    expect(keyboardFindings(walk, ctx, []).join('\n')).toContain('focus is held inside <div#probe-trap-box>')
    // Declared for the surface, with its reason, it is not.
    const declared = [{ route: 'dashboard', within: '#probe-trap-box', why: 'probe' }]
    expect(keyboardFindings(walk, ctx, declared).filter((f) => /held inside|KNOWN_FOCUS_TRAPS/.test(f))).toEqual([])
    // A declaration on a surface that holds no focus there is stale until it goes.
    await loadClean(page, theme)
    const free = await tabWalk(page, undefined, ['#probe-trap-box'])
    expect(keyboardFindings(free, ctx, declared).join('\n')).toContain('KNOWN_FOCUS_TRAPS names #probe-trap-box here, but the walk is not held there')
  })

  test(`a declared focus trap that holds one control is a held ring, an undeclared one a keyboard trap (${theme})`, async ({ page }) => {
    // As the command palette's search field is, once its options leave the Tab order.
    const plant = async () => {
      await loadClean(page, theme)
      await plantTop(page, '<div id="probe-one-trap"><input aria-label="probe-one-field"></div><button>probe-outside-one</button>')
      await page.evaluate(() => {
        const box = document.getElementById('probe-one-trap')!
        box.addEventListener('keydown', (e) => { if (e.key === 'Tab') { e.preventDefault(); box.querySelector('input')!.focus() } })
      })
    }
    const ctx = ctxOf(theme, 'one-control trap')
    const declared = [{ route: 'dashboard', within: '#probe-one-trap', why: 'probe' }]
    await plant()
    const held = await tabWalk(page, undefined, ['#probe-one-trap'])
    expect(held.trapped, 'declared, it is no keyboard trap').toBeNull()
    expect(keyboardFindings(held, ctx, declared).filter((f) => /trap|held inside|KNOWN_FOCUS_TRAPS/.test(f))).toEqual([])
    await plant()
    const bare = await tabWalk(page, undefined, [])
    expect(keyboardFindings(bare, ctx, []).join('\n')).toContain('keyboard trap (WCAG 2.1.2)')
  })

  test(`a control that appears or goes while the walk runs is no coverage finding (${theme})`, async ({ page }) => {
    await loadClean(page, theme)
    // Focus on the first button adds a control the walk has already passed, as "Jump to latest
    // message" appears once a scroll leaves the end, and hides one it has not reached yet.
    await plantTop(page, '<button id="probe-trigger">probe-trigger</button><button id="probe-vanishes">probe-vanishes</button><button>probe-stays</button>')
    await page.evaluate(() => {
      const t = document.getElementById('probe-trigger')!
      t.addEventListener('focus', () => {
        const appeared = document.createElement('button')
        appeared.textContent = 'probe-appeared'
        document.getElementById('probe-walk')!.prepend(appeared)
        document.getElementById('probe-vanishes')!.style.display = 'none'
      }, { once: true })
    })
    const walk = await tabWalk(page)
    expect(names(walk), 'the walk goes on to what stays').toContain('probe-stays')
    expect(walk.unreached.filter((u) => u.includes('probe-')), 'neither the control that appeared nor the one that went is a gap').toEqual([])
  })

  test(`an open modal's walk covers the modal, a frame is walked through, a radio group is one stop (${theme})`, async ({ page }) => {
    await loadClean(page, theme)
    // A modal with its own focus trap: the page behind it is out of reach by design, not a gap.
    await plantTop(page, '<div role="dialog" aria-modal="true" aria-label="probe-dialog" id="probe-dialog">' +
      '<button>probe-in-dialog-1</button><button>probe-in-dialog-2</button></div>')
    await page.evaluate(() => {
      const d = document.getElementById('probe-dialog')!
      d.addEventListener('keydown', (e) => {
        const b = d.querySelectorAll('button')
        if (e.key === 'Tab' && document.activeElement === b[b.length - 1]) { e.preventDefault(); (b[0] as HTMLElement).focus() }
      })
    })
    const modal = await tabWalk(page)
    expect(names(modal)).toEqual(['probe-in-dialog-1', 'probe-in-dialog-2'])
    expect(coverageFindings(modal, ctxOf(theme, 'modal')), 'the page behind an open modal is not a gap').toEqual([])

    await loadClean(page, theme)
    await plantTop(page, '<iframe title="probe-frame" srcdoc="<button>in-frame-1</button><button>in-frame-2</button>" style="width:200px;height:60px"></iframe>' +
      '<button>probe-after-frame</button>' +
      '<input type="radio" name="probe-radio" aria-label="probe-radio-a"><input type="radio" name="probe-radio" aria-label="probe-radio-b">' +
      '<button>probe-after-radios</button>')
    await expect.poll(() => page.evaluate(() => (document.querySelector('#probe-walk iframe') as HTMLIFrameElement).contentDocument?.querySelectorAll('button').length ?? 0),
      'the frame holds two stops of its own').toBe(2)
    const walk = await tabWalk(page)
    expect(names(walk), 'the walk comes out of the frame').toContain('probe-after-frame')
    expect(names(walk), 'and out of the radio group').toContain('probe-after-radios')
    expect(walk.unreached.filter((u) => u.startsWith('<iframe') || u.includes('probe-')), 'the frame, the radio group and what follows were all reached').toEqual([])
  })

  test(`a small target scrolled out of view is still counted at every compact width (${theme})`, async ({ page }) => {
    // The keyboard walk scrolls whatever holds the stop it is on, and how far it gets is timing, so
    // a control it scrolled past sat above the viewport at the widths and dropped out of the 44 px
    // count on one run and not the next. Planted: a 40 px button at the top of a scroller, scrolled
    // past before the matrix runs. It takes no tab stop, so the walk never scrolls it back.
    await loadClean(page, theme)
    await page.evaluate(() => {
      const box = document.createElement('div')
      box.id = 'probe-scroller'
      box.style.cssText = 'position:absolute;left:0;top:0;z-index:2147483647;width:200px;height:120px;overflow:auto;background:#ffffff'
      box.innerHTML = '<button tabindex="-1" style="width:40px;height:40px">probe-scrolled-40</button><div style="height:800px"></div>'
      document.body.prepend(box)
      box.scrollTop = 600
    })
    const found = new Map<string, string[]>()
    await runMatrix(
      page,
      { where: `#/dashboard (${theme}, scrolled)`, theme, kind: 'route', route: 'dashboard' },
      { tree: null, targets: Object.fromEntries(COMPACT_WIDTHS.map((w) => [String(w), []])), known: {}, adopt: true },
      async (name, findings) => {
        found.set(name, await findings())
      },
    )
    for (const w of COMPACT_WIDTHS) {
      expect((found.get(`44 px targets at ${w}px`) ?? []).join('\n'), `the scrolled-past button at ${w} px`).toContain('probe-scrolled-#')
    }
  })

  // An opener's visit is of its opened window, so the widths are the window's. The tidy-up after the
  // keyboard walk pressed Escape, which closed the window itself, and the widths then read it part
  // way out or the page behind it, by timing: Chat preferences' window, leaving on a spring, was
  // under 44 px at 768 on one run and gone on the next. Planted: a window that Escape closes and
  // that leaves 300 ms later, as an animated exit does, holding a 40 px button the walk never
  // reaches. On a route's row the Escape still closes it.
  const plantWindow = (page: Page) =>
    page.evaluate(() => {
      const win = document.createElement('div')
      win.id = 'probe-window'
      win.setAttribute('role', 'dialog')
      win.setAttribute('aria-label', 'probe window')
      win.style.cssText = 'position:fixed;right:0;bottom:0;z-index:2147483647;width:120px;background:#ffffff'
      win.innerHTML = '<button tabindex="-1" style="width:40px;height:40px">probe-window-40</button>'
      window.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') setTimeout(() => win.remove(), 300)
      })
      document.body.append(win)
    })
  const targetsAt = async (page: Page, ctx: Parameters<typeof runMatrix>[1]) => {
    const found = new Map<string, string[]>()
    await runMatrix(
      page,
      ctx,
      { tree: null, targets: Object.fromEntries(COMPACT_WIDTHS.map((w) => [String(w), []])), known: {}, adopt: true },
      async (name, findings) => {
        found.set(name, await findings())
      },
    )
    return (w: number) => (found.get(`44 px targets at ${w}px`) ?? []).join('\n')
  }

  test(`an opener's window is measured open at every compact width, never as it closes (${theme})`, async ({ page }) => {
    await loadClean(page, theme)
    await plantWindow(page)
    const at = await targetsAt(page, { where: `probe window [opened] (${theme})`, theme, kind: 'opener', route: 'dashboard', opener: 'probe window' })
    for (const w of COMPACT_WIDTHS) expect(at(w), `the opened window at ${w} px`).toContain('probe-window-#')
  })

  test(`on a route's row the walk's Escape still closes what is open before the widths (${theme})`, async ({ page }) => {
    await loadClean(page, theme)
    await plantWindow(page)
    const at = await targetsAt(page, { where: `#/dashboard (${theme}, a window open)`, theme, kind: 'route', route: 'dashboard' })
    for (const w of COMPACT_WIDTHS) expect(at(w), `the closed window at ${w} px`).not.toContain('probe-window-#')
  })

  // A width is read once its controls hold still. The widths waited a fixed 150 ms after each
  // resize, so a panel that springs to the new width (the chat's session inspector docks at 320 px
  // on a spring) was read part way there on a slow runner and settled on a fast one. Planted: after
  // each resize a 40 px control slides for 1.2 s, then rests at 48 px, as a spring does. Read mid
  // slide it is under 44 px; at rest it is not. A control that never rests fails the row.
  const plantSlider = (page: Page, forever: boolean) =>
    page.evaluate((loop) => {
      const box = document.createElement('div')
      box.style.cssText = 'position:fixed;left:0;bottom:0;z-index:2147483647;width:300px;height:48px;background:#ffffff'
      const b = document.createElement('button')
      b.tabIndex = -1
      b.textContent = loop ? 'probe-restless' : 'probe-sliding'
      b.style.cssText = 'position:absolute;top:0;left:0;width:48px;height:48px'
      box.append(b)
      let start = 0
      const frame = (now: number) => {
        const t = now - start
        if (loop || t < 1200) {
          b.style.width = '40px'
          b.style.left = `${Math.round((t / 6) % 200)}px`
          requestAnimationFrame(frame)
        } else {
          b.style.width = '48px'
          b.style.left = '200px'
        }
      }
      window.addEventListener('resize', () => {
        start = performance.now()
        requestAnimationFrame(frame)
      })
      document.body.append(box)
    }, forever)

  test(`a width is read once its controls hold still, never while a panel still springs to it (${theme})`, async ({ page }) => {
    await loadClean(page, theme)
    await plantSlider(page, false)
    const at = await targetsAt(page, { where: `#/dashboard (${theme}, sliding)`, theme, kind: 'route', route: 'dashboard' })
    for (const w of COMPACT_WIDTHS) expect(at(w), `the control at rest at ${w} px`).not.toContain('probe-sliding')
  })

  test(`a row whose controls never hold still fails, naming the row and what moved (${theme})`, async ({ page }) => {
    await loadClean(page, theme)
    await plantSlider(page, true)
    const where = `#/dashboard (${theme}, restless)`
    const failed = await targetsAt(page, { where, theme, kind: 'route', route: 'dashboard' }).then(
      () => null,
      (err: unknown) => (err instanceof Error ? err.message : String(err)),
    )
    expect(failed, 'a row whose controls never hold still fails').not.toBeNull()
    expect(failed).toContain(`${where} at 1440px: the controls did not hold still`)
    expect(failed).toContain('probe-restless')
  })

  // An opened window, and the page after the keyboard walk, are read once they hold still, not a
  // fixed beat later (#5851). A beat covered a fade that moves no box only by luck: Settings'
  // opened windows fade in, and a fade read half done is a lower contrast than the one a user
  // reads. Planted: a window that fades in over 500 ms, once as a CSS transition of its colour and
  // opacity and once as a script's animation, and a 40 px control that grows to 48 px 300 ms after
  // the walk's Escape. Each is read finished; a fade that outlasts the limit fails, naming what
  // still ran.
  const plantFade = (page: Page, how: 'css' | 'script', ms: number) =>
    page.evaluate(
      ([kind, length]) => {
        const win = document.createElement('div')
        win.id = 'probe-fade'
        win.setAttribute('aria-label', 'probe fade')
        win.style.cssText = 'position:fixed;left:0;top:0;z-index:2147483647;width:120px;height:40px;opacity:0;color:#777777'
        document.body.append(win)
        if (kind === 'css') {
          win.style.transition = `opacity ${length}ms linear, color ${length}ms linear`
          void win.offsetWidth
          win.style.opacity = '1'
          win.style.color = '#000000'
        } else {
          win.animate([{ opacity: 0 }, { opacity: 1 }], { duration: length, fill: 'forwards' })
        }
      },
      [how, ms] as const,
    )
  const fadeNow = (page: Page) =>
    page.evaluate(() => {
      const s = getComputedStyle(document.getElementById('probe-fade') as HTMLElement)
      return `${s.opacity} ${s.color}`
    })

  for (const how of ['css', 'script'] as const) {
    test(`an opened window's ${how} fade is read finished, never half done (${theme})`, async ({ page }) => {
      await loadClean(page, theme)
      await plantFade(page, how, 500)
      const started = Date.now()
      await settleMotion(page, `probe fade [opened] (${theme})`)
      expect(Date.now() - started, 'the fade was waited out').toBeGreaterThanOrEqual(400)
      expect(await fadeNow(page)).toBe(how === 'css' ? '1 rgb(0, 0, 0)' : '1 rgb(119, 119, 119)')
    })
  }

  test(`a fade that outlasts the limit fails the row, naming what still ran (${theme})`, async ({ page }) => {
    await loadClean(page, theme)
    await plantFade(page, 'script', 20_000)
    const where = `probe fade [opened] (${theme}, endless)`
    const failed = await settleMotion(page, where).then(
      () => null,
      (err: unknown) => (err instanceof Error ? err.message : String(err)),
    )
    expect(failed, 'a fade that never ends in time fails').not.toBeNull()
    expect(failed).toContain(`${where}: the page did not hold still`)
    expect(failed).toContain('div "probe fade"')
  })

  test(`a control that grows 300 ms after the walk's Escape is read at rest at every compact width (${theme})`, async ({ page }) => {
    await loadClean(page, theme)
    await page.evaluate(() => {
      const b = document.createElement('button')
      b.tabIndex = -1
      b.textContent = 'probe-late'
      b.style.cssText = 'position:fixed;left:0;bottom:0;z-index:2147483647;width:40px;height:40px'
      document.body.append(b)
      window.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') setTimeout(() => { b.style.width = '48px'; b.style.height = '48px' }, 300)
      })
    })
    const at = await targetsAt(page, { where: `#/dashboard (${theme}, a late move)`, theme, kind: 'route', route: 'dashboard' })
    for (const w of COMPACT_WIDTHS) expect(at(w), `the control at rest at ${w} px`).not.toContain('probe-late')
  })

  test(`a baselined finding passes, a new one fails, and a fixed one fails until its entry goes (${theme})`, async () => {
    const raw = ['focus indicator at 1.11:1 against its backdrop: <button> "New chat"']
    const base = raw.map(findingKey)
    expect(knownFindings(raw, base)).toEqual([])
    expect(knownFindings(['focus indicator at 1.13:1 against its backdrop: <button> "New chat"'], base), 'a ratio that moves is the same finding').toEqual([])
    expect(knownFindings([...raw, 'focus indicator at 1.0:1 against its backdrop: <button> "Send"'], base)).toHaveLength(1)
    expect(knownFindings([], base).join('\n')).toContain('no longer found, delete it from the baseline')
    expect(knownFindings(raw, undefined).join('\n')).toContain('no baseline is committed')
    expect(knownFindings(raw, undefined, true)).toEqual([])
  })

  test(`the reduced-motion step fails when the preference is not emulated (${theme})`, async ({ page }) => {
    await loadClean(page, theme)
    const off = await reducedMotionFindings(page, { theme, emulate: false })
    expect(off.join('\n')).toContain('prefers-reduced-motion is NOT emulated')
    const on = await reducedMotionFindings(page, { theme, emulate: true })
    expect(on.join('\n')).not.toContain('prefers-reduced-motion is NOT emulated')
  })
})
