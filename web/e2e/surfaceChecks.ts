import { type Page } from '@playwright/test'
import AxeBuilder from '@axe-core/playwright'
import type { Theme } from './routes'
import { MOUSE_ONLY, CLIPPED_RING } from './nonAxeA11yScripts'
import { PALETTE_SEARCH_LABEL } from '../src/app/paletteSearchLabel'
import { realpathSync } from 'node:fs'
import { homedir } from 'node:os'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { harnessHome, userHomeFor } from './runPlaces'

/** The checkout and the home folder of the machine running the matrix: a page that prints a path
 *  under either would otherwise commit it into a baseline (published text, and read back by no
 *  other machine). Read from the run, never written out. */
const HOST_REPO = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..')
const HOST_HOME = homedir()
const escaped = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
/** A path at a folder boundary: followed by a separator, a delimiter or the end. */
const atFolder = (p: string) => new RegExp(`${escaped(p)}(?=[/\\s,"':)]|$)`, 'g')
/** The run's own two places, read from the run: the home it was handed or made (`PW_E2E_HOME`,
 *  which `choosePlaces` hands every worker, read through `harnessHome`) as `<e2e home>`, and the
 *  gateway's HOME beside it (`userHomeFor`) as `~`, each as given and as its real path. Read at
 *  each call, so a home named without the harness's prefix, or kept inside the checkout, folds as
 *  a made one does. A run with no home (a unit test) has none to fold. */
function runFolds(): [RegExp, string][] {
  let home = ''
  try { home = harnessHome(process.env) } catch { return [] }
  // The longer form first: a macOS temp folder's real path (`/private/var/folders/…`) holds the
  // path as given (`/var/folders/…`), which folded first left `/private<e2e home>` behind.
  const forms = (p: string) => {
    const given = resolve(p)
    let real = given
    try { real = realpathSync(given) } catch { /* not made yet: the path as given stands */ }
    return [...new Set([given, real])].sort((a, b) => b.length - a.length)
  }
  return [
    ...forms(userHomeFor(home)).map((p): [RegExp, string] => [atFolder(p), '~']),
    ...forms(home).map((p): [RegExp, string] => [atFolder(p), '<e2e home>']),
  ]
}
const HOST_FOLDS: [RegExp, string][] = [
  // The gateway's HOME (`user-home-for-<home>/` beside the run's home, `runPlaces.ts`): the folder
  // a page means by `~`, so it reads as `~`. First, because it may sit under either folder below.
  // `runFolds` reads both from the run; these patterns also catch a home the harness made, in
  // whatever spelling of its path a page prints.
  [/\/\S*?user-home-for-personalclaw-e2e-[^/\s]*/g, '~'],
  // The run's own home, before the checkout: a run may keep its temp folder inside the checkout.
  [/\/\S*?personalclaw-e2e-[^/\s]*/g, '<e2e home>'],
  // The checkout before the home folder: it usually sits inside it.
  [atFolder(HOST_REPO), '<repo>'],
  [atFolder(HOST_HOME), '~'],
]

// ── The UI quality matrix: every check, on one loaded surface ────────────────────────────────────
//
// `surfaces.spec.ts` loads each surface once per theme and hands the page to `runMatrix`, which runs
// the approved matrix as named steps. Each check RETURNS its findings and asserts nothing, so the
// spec can report them softly (one surface reports every check that failed on it) and
// `surfaceMatrix.control.spec.ts` can run the same steps over planted defects and read what each
// step found.
//
// The order is the point, because a visit is shared. A step that changes the page puts it back:
//   1. axe, then the two non-axe detectors, then the accessibility tree, on the page as it loaded;
//   2. reduced motion: emulate the preference, measure, emulate none again;
//   3. 200% text zoom: the root font size doubled, measured and restored in one synchronous pass;
//   4. the keyboard walk, with focus order and the rendered contrast of each focus indicator read
//      off the same walk; then a blur, and on a route's row Escape, so nothing it opened stays open
//      (an opener's row keeps its window: the visit is of that window);
//   5. the widths LAST, and WIDEST FIRST: 1440, then 1024 down to 320. Overflow at each, 44 px
//      targets at the compact ones, each read once the page itself reports the width (`resize`),
//      with every scroller back at its start and while the controls hold still (`readAtRest`).
//
// 🪤 WHY THE WIDTHS ONLY EVER STEP DOWN. A width reached by resizing must measure what a load at
// that width measures, and the responsive header does not promise that in both directions: it
// steps down to a narrower tier at once, but back up only with slack to spare (`HeaderActions`'
// hysteresis), so the strip that collapsed at 320 is still collapsed at 412. Measured on main over
// 70 surfaces, loaded at 390 and stepped to 320, 412 and 768 against a fresh load at each: 19 of
// 210 differed, in their small targets and their accessibility tree. Stepping only down keeps
// every compact width a state a phone actually loads into, and no step needs a reload.

/** The approved matrix's widths, and the ones where the 44 px touch-target rule applies. At 1024
 *  and 1440 the redesign wants dense rows for a mouse and keyboard, so 44 px does not apply. */
export const WIDTHS = [1440, 1024, 768, 412, 390, 320] as const
export const COMPACT_WIDTHS = [320, 390, 412, 768] as const
/** The viewport every surface loads at (playwright.config.ts) and returns to after the widths. */
export const REST_VIEWPORT = { width: 1280, height: 900 }
/** Phone height for the compact widths: the 390×844 the phone leg always used. */
const PHONE_HEIGHT = 844
export const MIN_TARGET_PX = 44
/** WCAG 1.4.11: a focus indicator and a text field's boundary against what is behind them. */
export const MIN_NON_TEXT_CONTRAST = 3
/** How many Tab presses a walk takes at most. The walk REPORTS when it stops here. */
export const TAB_CAP = 60

const AXE_TAGS = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']
/** The buddy's surfaces also run WCAG 2.2 AA (#3902), whose rule axe checks is `target-size`: Gate D
 *  holds the buddy to it now, and the 44 px compact check below goes further. The rest of the app
 *  joins it under the shared UI quality check (#3811). */
const BUDDY_AXE_TAGS = [...AXE_TAGS, 'wcag22aa']
export const isBuddyRoute = (route: string) => /^(buddy(\/|\?|$)|settings\/buddy$)/.test(route)
const BLOCKING = new Set(['serious', 'critical'])

export const STEPS = {
  axe: 'axe (WCAG 2 AA)',
  detectors: 'non-axe detectors',
  tree: 'accessibility tree',
  motion: 'reduced motion',
  zoom: '200% text zoom',
  keyboard: 'keyboard-only',
  order: 'focus order',
  contrast: 'rendered contrast',
} as const

export const overflowStep = (w: number): string => `overflow at ${w}px`
export const targetStep = (w: number): string => `44 px targets at ${w}px`
const isCompact = (w: number) => (COMPACT_WIDTHS as readonly number[]).includes(w)

/** The steps that measured defects on main when this check landed, so each holds a per-surface
 *  baseline of what it found then (the issue rules out changing a rule or threshold, and making
 *  them pass is product work, tracked apart). Shrink-only and self-clearing, like the 44 px
 *  targets: a finding the baseline does not name is a red, and so is a baselined one the page no
 *  longer has, until its entry is deleted. The detectors, reduced motion and keyboard-only were
 *  clean on every surface and stay at zero with no baseline at all. */
export const BASELINED_STEPS: readonly string[] = [
  STEPS.axe,
  STEPS.zoom,
  STEPS.order,
  STEPS.contrast,
  ...WIDTHS.map(overflowStep),
]

/** What a baseline keys a finding by: the finding with its measured numbers folded, so a ratio
 *  or a pixel size that moves a little is the same finding. */
export const findingKey = (f: string): string =>
  f
    .replace(/\bGood (morning|afternoon|evening)\b/g, 'Good <time of day>')
    // React's `useId` ids (`_r_c_`, `:r1:`) depend on render order, not on the surface.
    .replace(/_r_[a-z0-9]+_|:r[a-z0-9]+:/g, '<react id>')
    .replace(/\d+(\.\d+)?/g, '#')

/** Findings against a baseline of keys. `raw` is what the step measured. */
export function knownFindings(raw: string[], baseline: string[] | undefined, adopt = false): string[] {
  if (baseline === undefined) {
    if (adopt) return []
    return ['no baseline is committed for this step: run `npx playwright test e2e/surfaces.spec.ts --update-snapshots` and review the file it writes']
  }
  const base = new Set(baseline)
  const now = new Set(raw.map(findingKey))
  return [
    ...raw.filter((f) => !base.has(findingKey(f))),
    ...[...base].filter((k) => !now.has(k)).map((k) => `baselined but no longer found, delete it from the baseline: ${k}`),
  ]
}

/** Every step, in the order `runMatrix` runs them. `assert-no-route-skips.mjs` holds every scan in
 *  the report to this list, so a step that stops running is a red, not a quieter report. */
export const STEP_NAMES: readonly string[] = [
  STEPS.axe,
  STEPS.detectors,
  STEPS.tree,
  STEPS.motion,
  STEPS.zoom,
  STEPS.keyboard,
  STEPS.order,
  STEPS.contrast,
  ...WIDTHS.flatMap((w) => (isCompact(w) ? [overflowStep(w), targetStep(w)] : [overflowStep(w)])),
]

/** Says on a row, without failing it, that its page never came to rest: what kept moving, and where.
 *  Without it nobody learns of such a control. */
export type Note = (text: string) => void

export interface SurfaceContext {
  /** How findings name the surface: `#/route (theme)` or `label [opened] (theme)`. */
  where: string
  theme: Theme
  kind: 'route' | 'opener'
  route: string
  /** The opener's label, which the keyboard allowances are keyed by. */
  opener?: string
  /** Where the row's notes go. */
  note?: Note
}

export interface Baselines {
  /** The normalized accessibility tree this surface is held to, or null when none is committed. */
  tree: string | null
  /** Per compact width, the controls already measured under 44 px there. Shrink-only. */
  targets: Record<string, string[]>
  /** Per baselined step (`BASELINED_STEPS`), the findings main already had when the check landed,
   *  by `findingKey`. Shrink-only and self-clearing, as `targets` is. */
  known: Record<string, string[]>
  /** A missing baseline is being written from this run (`--update-snapshots`, or a first local
   *  run), so its absence is not a finding. In CI it is false, and a missing baseline is a red. */
  adopt: boolean
}

/** What the run measured, for the spec to write as the baseline when asked to. */
export interface Measured {
  tree: string
  targets: Record<string, string[]>
  known: Record<string, string[]>
}

/** Runs one step. `findings` is the step's measurement; the caller decides what a finding does.
 *  `baselined` says what the step is held to: a committed baseline (the tree, the 44 px targets
 *  and `BASELINED_STEPS`), or zero findings (the detectors, reduced motion and keyboard-only). */
export type Step = (name: string, findings: () => Promise<string[]>, baselined: boolean) => Promise<void>

/** What one step's findings do. A finding fails the step, except on a refresh (`--update-snapshots`)
 *  of a step held to a baseline: the refresh writes that baseline from what it measured, so the
 *  finding is the change it wrote, read by a reviewer in the artifact's diff, not a failure. A step
 *  held to zero fails on a refresh too, since no baseline can absorb its finding. */
export function stepVerdict(found: string[], baselined: boolean, rewriting: boolean): 'clean' | 'rewritten' | 'failed' {
  if (found.length === 0) return 'clean'
  return baselined && rewriting ? 'rewritten' : 'failed'
}

// ── In-page helpers, installed once per visit ─────────────────────────────────────────────────────

/** Installs `window.__pcq`: how a finding names an element, colour parsing through a canvas (the
 *  computed colours here are `oklch()` as often as `rgb()`), the background an element is drawn
 *  on, and WCAG contrast. Passed to `page.evaluate` as a function, so it must be self-contained. */
function install(): void {
  const w = window as unknown as { __pcq?: unknown }
  if (w.__pcq) return
  const canvas = document.createElement('canvas')
  canvas.width = canvas.height = 1
  const ctx = canvas.getContext('2d', { willReadFrequently: true }) as CanvasRenderingContext2D
  const rgba = (c: string): number[] => {
    ctx.clearRect(0, 0, 1, 1)
    ctx.fillStyle = '#000'
    ctx.fillStyle = c
    ctx.fillRect(0, 0, 1, 1)
    const d = ctx.getImageData(0, 0, 1, 1).data
    return [d[0], d[1], d[2], d[3] / 255]
  }
  const over = (top: number[], under: number[]) =>
    [0, 1, 2].map((i) => top[i] * top[3] + under[i] * (1 - top[3])).concat(1)
  const page = rgba(getComputedStyle(document.documentElement).backgroundColor)
  const canvasColour = page[3] > 0 ? page : [255, 255, 255, 1]
  /** The opaque colour `el` is painted on: its own background and its ancestors', composited. */
  const backdrop = (el: Element | null): number[] => {
    const layers: number[][] = []
    for (let e = el; e; e = e.parentElement) {
      const c = rgba(getComputedStyle(e).backgroundColor)
      if (c[3] > 0) layers.push(c)
      if (c[3] >= 0.99) break
    }
    let out = layers.length && layers[layers.length - 1][3] >= 0.99 ? layers.pop()! : canvasColour
    for (let i = layers.length - 1; i >= 0; i--) out = over(layers[i], out)
    return out
  }
  const lum = (c: number[]) => {
    const ch = c.slice(0, 3).map((v) => {
      const s = v / 255
      return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4
    })
    return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2]
  }
  const contrast = (a: number[], b: number[]) => {
    const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p)
    return (x + 0.05) / (y + 0.05)
  }
  const name = (el: Element) =>
    (el.getAttribute('aria-label') || el.getAttribute('title') || el.textContent || '').replace(/\s+/g, ' ').trim()
  const desc = (el: Element) => {
    const e = el as HTMLElement
    const id = e.id ? `#${e.id}` : ''
    const cls = typeof e.className === 'string' ? e.className.split(/\s+/).filter(Boolean).slice(0, 3).join('.') : ''
    const n = name(el).slice(0, 40)
    return `<${el.tagName.toLowerCase()}${id}${cls ? ' .' + cls : ''}>${n ? ` "${n}"` : ''}`
  }
  /** A name for an element that survives a restyle and a data refresh: tag, role and name with
   *  digits folded, and no classes. What a committed baseline keys a control by. */
  const key = (el: Element) => {
    const role = el.getAttribute('role')
    // A relative time is folded first, before the cut: the Doctor's snapshot row reads "last
    // snapshot under a minute ago" and then "… 4 minutes ago", and keyed whole it was two controls.
    let n = name(el).replace(/(just now|under a minute ago|\d+\s?(second|min|minute|hour|day|month)s? ago|\d+\s?[smhd] ago)/g, '<when>').slice(0, 60).replace(/\d+/g, '#')
    // A week-grid hour cell names the automations that fire in it after its date and hour
    // (`Mon, Nov 2 9:00 — 3 fires: …`), and that list moves with the clock. The cell IS its date
    // and hour, so that is what it is keyed by.
    const cell = name(el).match(/^(\w{3}, \w{3} \d+ \d+:\d+) — /)
    if (cell) n = cell[1]
    return `${el.tagName.toLowerCase()}${role ? `[role=${role}]` : ''}${n ? ` "${n}"` : ''}`
  }
  const shown = (el: Element) => {
    const r = el.getBoundingClientRect()
    return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility === 'visible'
  }
  const regions = new WeakMap<Element, string>()
  let regionCount = 0
  const REGION = 'nav,main,header,footer,aside,dialog,form,[role=dialog],[role=region],[role=navigation],' +
    '[role=main],[role=toolbar],[role=tablist],[role=menu],[role=listbox],[role=grid]'
  /** The landmark or composite widget a focus stop sits in, as an id unique to this visit. */
  const region = (el: Element) => {
    const r = el.parentElement?.closest(REGION) ?? document.body
    if (!regions.has(r)) regions.set(r, `${r.tagName.toLowerCase()}#${++regionCount}`)
    return regions.get(r)!
  }
  w.__pcq = { rgba, over, backdrop, contrast, name, desc, key, shown, region }
}

/** The in-page helper object `install` defines, as the evaluated functions see it. */
export interface Pcq {
  rgba(c: string): number[]
  over(top: number[], under: number[]): number[]
  backdrop(el: Element | null): number[]
  contrast(a: number[], b: number[]): number
  name(el: Element): string
  desc(el: Element): string
  key(el: Element): string
  shown(el: Element): boolean
  region(el: Element): string
}

// ── 1. axe, the non-axe detectors, the accessibility tree ────────────────────────────────────────

/** axe's serious and critical violations: the blocking bar, unchanged from the a11y sweep. */
export async function axeFindings(page: Page, route = ''): Promise<string[]> {
  // The cast is the type of the one argument: `@axe-core/playwright` declares its `Page` from a
  // second copy of playwright-core in this tree, structurally the same as the runner's.
  type AxePage = ConstructorParameters<typeof AxeBuilder>[0]['page']
  const results = await new AxeBuilder({ page: page as unknown as AxePage }).withTags(isBuddyRoute(route) ? BUDDY_AXE_TAGS : AXE_TAGS).analyze()
  return results.violations
    .filter((v) => BLOCKING.has(v.impact ?? ''))
    .map((v) => `[${v.impact}] ${v.id}: ${v.help} — ${v.nodes.length} node(s): ` +
      v.nodes.slice(0, 3).map((n) => n.target.join(' ')).join(', '))
}

/** A mouse-only control and a clipped focus ring: the two defects axe has no rule for. */
export async function detectorFindings(page: Page): Promise<string[]> {
  const mouseOnly = await page.evaluate<string[]>(`(${MOUSE_ONLY})()`)
  const clipped = await page.evaluate<string[]>(`(${CLIPPED_RING})()`)
  return [...mouseOnly.map((m) => `mouse-only (WCAG 2.1.1): ${m}`), ...clipped.map((c) => `clipped focus ring (WCAG 2.4.7): ${c}`)]
}

/** Text that changes on its own between runs, folded so a baseline holds only what a change made. */
export function normalizeTree(raw: string): string {
  const folds = [...runFolds(), ...HOST_FOLDS]
  return raw
    .split('\n')
    .map((line) =>
      folds.reduce((l, [pattern, to]) => l.replace(pattern, to), line)
        .replace(/\bGood (morning|afternoon|evening)\b/g, 'Good <time of day>')
        // One baseline serves both themes, and the theme controls name the theme they are in
        // (`Theme: light — switch to system`, Settings › design's `Mode: Light [pressed]` and its
        // `strong: light`). With every theme word folded, the two themes give the same lines.
        .replace(/\b(light|dark|system)\b/gi, '<theme>')
        // The host the gateway runs on: one baseline is read on macOS and on Linux runners alike,
        // and the dashboard and Settings › system name the platform.
        .replace(/\b(darwin|linux|win32)\b/gi, '<platform>')
        // Every number, but not the `2` of the `<e2e home>` a host fold above already wrote.
        .replace(/(?<!<e)\d+/g, '#')
        // A clock time's half of the day flips with the hour the run starts (Settings › devices'
        // session expiry). Only one that follows a time is folded; `\s` takes the narrow no-break
        // space Chromium's `toLocaleString` puts before it.
        .replace(/(#:#)\s?(AM|PM)\b/g, '$1 <am/pm>')
        // A date's month moves on with the calendar: Settings › devices' session expiry is thirty
        // days out, so it read `session expires Nov #, …` and then `Dec #, …` once the run's day
        // passed Nov 1. Only a month a day's number follows is folded, never the word in running
        // text (`May I archive …`).
        .replace(/\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)(?= #)/g, '<month>')
        // A day strip labels its last days by weekday (Learning's capture strip: `Tue — not
        // started`), so the labels move on by one each day. Only a weekday the strip writes before
        // a day's count, never one that names a column or a date (`Mon #`, `Tue, <month> #`).
        .replace(/\b(Mon|Tue|Wed|Thu|Fri|Sat|Sun)(?= — )/g, '<day>')
        // The machine's CPU reads `—` until the gateway's first CPU sample lands: the Settings hub's
        // System tile (`CPU —`) and Settings › system's health strip (`— cpu`).
        .replace(/\bCPU (—|#%)/g, 'CPU <cpu>')
        .replace(/(?<=^|\s)(—|#%) cpu\b/g, '<cpu> cpu')
        // The gateway's uptime there is `#m #s` for its first hour and `#h #m` after it.
        .replace(/(?<=^|\s)#[hm] #[ms] uptime\b/g, '<uptime> uptime')
        // State the gateway's timing decides, not the surface: whether a popover is open when the
        // tree is read, and whether the bell has an unread count yet.
        .replace(/ \[expanded\]/g, '')
        .replace(/("Notifications), # unread"(: "#")?/g, '$1"')
        // Text the clock and the gateway's own work decide: a relative time, what the update
        // check has answered so far, and which scheduled jobs the week view lists for a day.
        // No leading `\b`: a `#` after a space has no word boundary before it, so `#m ago` slipped
        // through and was then read as a countdown.
        // Settings › durability spells minutes `# min ago` (`relativeTime`), after a "just now", and
        // the Doctor's snapshot row says "under a minute ago" before its first minute.
        .replace(/(just now|under a minute ago|#\s?[smhd] ago|#\s?(second|min|minute|hour|day|month)s? ago)\b/g, '<when>')
        // The run's own home, which the harness makes fresh per run in the OS temp folder (#4864),
        // so its path differs on every run and every machine.
        .replace(/\/\S*?personalclaw-e#e[^/\s]*/g, '<e2e home>')
        .replace(/\b(Up to date|Update available( — #\.#\.#)?)/g, '<update status>')
        .replace(/# fires?: .*?(?= (Sun|Mon|Tue|Wed|Thu|Fri|Sat), |"|$)/g, '<fires>')
        // An automation's last run on the Triggers page: the heartbeat runs every few seconds,
        // so whether it has run yet ("never") or not ("noop <when> · schedule") is timing.
        .replace(/runs on its own (never|\S+ <when> · \S+)$/g, 'runs on its own <last run>')
        // The countdown to an automation's next run: its unit moves with the clock (`in #m`, then
        // `in #h`), so a baseline names only that there is one.
        .replace(/ in <?#[smhd]\b(?! ago)/g, ' in <countdown>')
        .trimEnd(),
    )
    .join('\n')
}

/** The page's accessibility tree (Playwright's ARIA snapshot), normalized. */
export async function accessibilityTree(page: Page): Promise<string> {
  return normalizeTree(await page.locator('body').ariaSnapshot())
}

/** Every line the tree gained or lost against its baseline, as a multiset. */
export function treeFindings(actual: string, baseline: string | null, adopt = false): string[] {
  if (baseline === null) {
    if (adopt) return []
    return ['no accessibility-tree baseline is committed for this surface: run `npx playwright test e2e/surfaces.spec.ts --update-snapshots` and review the file it writes']
  }
  const count = (s: string) => {
    const m = new Map<string, number>()
    for (const l of s.split('\n').filter((x) => x.trim())) m.set(l, (m.get(l) ?? 0) + 1)
    return m
  }
  const [a, b] = [count(actual), count(baseline.trimEnd())]
  const out: string[] = []
  for (const [l, n] of a) for (let i = b.get(l) ?? 0; i < n; i++) out.push(`+ ${l.trim()}`)
  for (const [l, n] of b) for (let i = a.get(l) ?? 0; i < n; i++) out.push(`- ${l.trim()}`)
  return out.length > 30 ? [...out.slice(0, 30), `… and ${out.length - 30} more changed lines`] : out
}

// ── 2. reduced motion ────────────────────────────────────────────────────────────────────────────

/** Elements still declaring motion over 50 ms with the preference set, or a note that the
 *  preference was never in force. 🪤 `seedTheme`'s `emulateMedia({ colorScheme })` clears a
 *  `reducedMotion` emulation, so the step sets both itself, and proves it took before measuring:
 *  the leg this replaces once passed while measuring a user with no preference at all. `emulate:
 *  false` exists for the control spec, which holds that proof to a page without the preference. */
export async function reducedMotionFindings(page: Page, opts: { theme: Theme; emulate: boolean }): Promise<string[]> {
  await page.emulateMedia({ colorScheme: opts.theme, reducedMotion: opts.emulate ? 'reduce' : 'no-preference' })
  try {
    // Entrance motion may have STARTED; what must not happen is it still running or declared.
    await page.waitForTimeout(300)
    const m = await page.evaluate(() => {
      const long: string[] = []
      for (const el of document.querySelectorAll('*')) {
        const cs = getComputedStyle(el)
        const td = Math.max(...cs.transitionDuration.split(',').map((s) => parseFloat(s) || 0))
        const ad = Math.max(...cs.animationDuration.split(',').map((s) => parseFloat(s) || 0))
        const animated = ad > 0.05 && cs.animationName !== 'none'
        if (td > 0.05 || animated) {
          const e = el as HTMLElement
          const id = e.id ? `#${e.id}` : ''
          const cls = typeof e.className === 'string' ? e.className.split(/\s+/).filter(Boolean).slice(0, 3).join('.') : ''
          long.push(`<${el.tagName.toLowerCase()}${id}${cls ? ' .' + cls : ''}> transition=${td}s animation=${animated ? `${cs.animationName} ${ad}s` : 'none'}`)
        }
      }
      return { mq: matchMedia('(prefers-reduced-motion: reduce)').matches, long }
    })
    if (!m.mq) {
      return ['prefers-reduced-motion is NOT emulated on this page, so this step measured a user with no preference']
    }
    return m.long.slice(0, 12).concat(m.long.length > 12 ? [`… and ${m.long.length - 12} more`] : [])
  } finally {
    await page.emulateMedia({ colorScheme: opts.theme, reducedMotion: 'no-preference' })
  }
}

// ── 3. widths: overflow, and 44 px targets where the touch-target rule applies ─────────────────────

/** Whether the document pans sideways, and every visible element past the right edge that no
 *  horizontal scroller makes reachable. Calibrated by the phone leg this replaces: an element
 *  inside an `overflow-x: auto` row is a design, and a `visibility: hidden` measuring copy cannot
 *  overflow for the user. */
export async function overflowFindings(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const vw = window.innerWidth
    const out: string[] = []
    const doc = document.documentElement
    if (doc.scrollWidth > doc.clientWidth + 1) out.push(`the page scrolls sideways: scrollWidth ${doc.scrollWidth} > clientWidth ${doc.clientWidth}`)
    const inScroller = (el: Element) => {
      for (let p = el.parentElement; p && p !== doc; p = p.parentElement) {
        const ox = getComputedStyle(p).overflowX
        if (ox === 'auto' || ox === 'scroll') return true
      }
      return false
    }
    const off: string[] = []
    for (const el of document.querySelectorAll('*')) {
      const r = el.getBoundingClientRect()
      if (!r.width || !r.height || getComputedStyle(el).visibility !== 'visible') continue
      if (r.right > vw + 1 && !inScroller(el)) {
        const e = el as HTMLElement
        const id = e.id ? `#${e.id}` : ''
        const cls = typeof e.className === 'string' ? e.className.split(/\s+/).filter(Boolean).slice(0, 3).join('.') : ''
        off.push(`<${el.tagName.toLowerCase()}${id}${cls ? ' .' + cls : ''}> right=${Math.round(r.right)}px`)
      }
    }
    return out.concat(off.slice(0, 10), off.length > 10 ? [`… and ${off.length - 10} more past the edge`] : [])
  })
}

/** The controls a width's checks read: what takes a click or a tab stop. */
const CONTROLS = 'a[href],button:not([disabled]),input:not([disabled]):not([type=hidden]),select:not([disabled]),' +
  'textarea:not([disabled]),summary,[role=button],[role=link],[role=tab],[role=menuitem],[role=switch],' +
  '[role=checkbox],[role=radio],[role=option],[tabindex]:not([tabindex="-1"])'

/** Every visible control whose hit area is under 44 px in either dimension, keyed for a baseline.
 *  The hit area is the control's box, or its nearest `label` / `[role=row]` / list-row wrapper when
 *  that wrapper is what takes the click, so a 16 px checkbox in a 48 px row is not a finding. */
export async function smallTargets(page: Page): Promise<string[]> {
  await page.evaluate(install)
  return page.evaluate(([min, SEL]) => {
    const q = (window as unknown as { __pcq: Pcq }).__pcq
    const out = new Set<string>()
    for (const el of document.querySelectorAll(SEL)) {
      if (!q.shown(el)) continue
      const hit = el.closest('label') ?? el
      const r = hit.getBoundingClientRect()
      // Off-screen or clipped to nothing: not something the user can be asked to hit here.
      if (r.right <= 0 || r.bottom <= 0 || r.left >= window.innerWidth) continue
      if (r.width < min - 0.5 || r.height < min - 0.5) out.add(q.key(el))
    }
    return [...out].sort()
  }, [MIN_TARGET_PX, CONTROLS] as const)
}

/** Findings for one compact width: a small target the baseline does not name, and a baseline entry
 *  the page no longer has (the baseline is self-clearing, like the keyboard allowances). */
export function targetFindings(actual: string[], baseline: string[] | undefined, adopt = false): string[] {
  if (baseline === undefined) {
    if (adopt) return []
    return ['no 44 px target baseline is committed for this width: run `npx playwright test e2e/surfaces.spec.ts --update-snapshots` and review the file it writes']
  }
  const base = new Set(baseline)
  const now = new Set(actual)
  return [
    ...actual.filter((k) => !base.has(k)).map((k) => `under ${MIN_TARGET_PX} px: ${k}`),
    ...[...base].filter((k) => !now.has(k)).map((k) => `baselined as under ${MIN_TARGET_PX} px but now ${MIN_TARGET_PX} px or more: delete it from the baseline: ${k}`),
  ]
}

// ── 4. 200% text zoom ──────────────────────────────────────────────────────────────────────────────

/** Text that is cut off once the root font size doubles (WCAG 1.4.4): only text clipped by the zoom
 *  is reported, not text already clipped at 100% (an ellipsis truncation is a design).
 *
 *  It is read once the page has settled at the doubled size, as a reader at 200% sees it. A header's
 *  action cluster (`ui/HeaderActions`) picks its tier from probes a `ResizeObserver` reads, so it
 *  re-tiers a frame after the font changes. Read in the same synchronous pass as the doubling, the
 *  cluster was still laid out for 100%, and its row widened `#root` on every surface it heads: a
 *  `<div#root>` clip no reader ever sees. So the step waits a frame and a task after doubling, and
 *  again after restoring, before the keyboard walk reads the page. */
export async function zoomFindings(page: Page): Promise<string[]> {
  return page.evaluate(async () => {
    // A frame for the observers, a task for the renders they schedule, a frame for those to lay out.
    const settle = () => new Promise<void>((done) => requestAnimationFrame(() => setTimeout(() => requestAnimationFrame(() => done()), 0)))
    // Clipped, per axis: content past an edge that does not scroll is content the reader loses.
    // An axis that scrolls (`auto`, `scroll`) keeps it reachable, and a box that truncates with an
    // ellipsis says it is truncating; neither is a finding. Both were, in the first measurement:
    // the nav rail scrolls vertically and was reported on every surface for being tall.
    const hidden = (v: string) => v === 'hidden' || v === 'clip'
    const measure = () => {
      const cut = new Map<Element, string>()
      for (const el of document.querySelectorAll('body *')) {
        const cs = getComputedStyle(el)
        const clipX = hidden(cs.overflowX) && cs.textOverflow !== 'ellipsis'
        const clipY = hidden(cs.overflowY)
        if (!clipX && !clipY) continue
        const e = el as HTMLElement
        if (!e.textContent?.trim() || cs.visibility !== 'visible' || !e.clientHeight) continue
        if ((clipY && e.scrollHeight > e.clientHeight + 1) || (clipX && e.scrollWidth > e.clientWidth + 1)) {
          cut.set(el, `${e.scrollWidth}x${e.scrollHeight} in ${e.clientWidth}x${e.clientHeight}`)
        }
      }
      return cut
    }
    const root = document.documentElement
    const before = measure()
    const prior = root.style.fontSize
    root.style.fontSize = `${(parseFloat(getComputedStyle(root).fontSize) || 16) * 2}px`
    await settle()
    const after = measure()
    root.style.fontSize = prior
    await settle()
    const out: string[] = []
    for (const [el, size] of after) {
      if (before.has(el)) continue
      const e = el as HTMLElement
      const id = e.id ? `#${e.id}` : ''
      const text = (e.textContent ?? '').replace(/\s+/g, ' ').trim().slice(0, 40)
      out.push(`<${el.tagName.toLowerCase()}${id}> "${text}" clips at 200%: ${size}`)
    }
    return out.slice(0, 15).concat(out.length > 15 ? [`… and ${out.length - 15} more`] : [])
  })
}

// ── 5. the keyboard walk: keyboard-only, focus order, rendered contrast ───────────────────────────

/** Focus stops allowed to have no visible indicator. SELF-CLEARING: each entry must still match a
 *  real unannounced stop, so the fix turns the check red until the entry is deleted. An entry names
 *  the stop by its whole accessible name, imported from the module the control reads it from. */
export const KNOWN_UNANNOUNCED: { route?: string; opener?: string; name: string; why: string }[] = [
  {
    opener: 'command palette',
    name: PALETTE_SEARCH_LABEL,
    why: "ui/SearchField's inline variant, deliberately unringed — see SearchField.tsx around the OVERLAY_FOCUS constant.",
  },
]

export interface Stop {
  desc: string
  name: string
  /** Something visible changed on the element, an ancestor or a descendant when it took focus. */
  announced: boolean
  /** A contenteditable whose caret is its indicator, which no computed style can see. */
  credited: boolean
  /** The stop's box in the page's content: its viewport box plus the scroll of the window and its
   *  scrolling ancestors when it took focus, so a scroll between two stops moves neither. */
  rect: { left: number; top: number; right: number; bottom: number }
  /** How many line boxes the stop is drawn in: more than one for a link that wraps in running text. */
  lines: number
  region: string
  /** The contrast of the element's own outline or box-shadow ring against what it is drawn on,
   *  when it draws one. An indicator drawn any other way (a background, a border, an ancestor's
   *  `focus-within:`) has no single colour pair to measure, and is left to the keyboard step. */
  ring: number | null
  /** A text field's border against what is behind it, when the border is its only boundary. */
  boundary: number | null
  tag: string
}

/** Tab through the focus ring once, from the top of the page, reading every stop. Stops at the
 *  first repeat (the ring wrapped) or at TAB_CAP, and says which. */
export async function tabWalk(page: Page): Promise<{ stops: Stop[]; capped: boolean }> {
  await page.evaluate(install)
  // Start the walk at the top of the page. 🪤 A blur is not enough: Chromium keeps the sequential
  // focus starting point where the blurred element was, and the clipped-ring detector has just
  // focused every control in turn, leaving it on the LAST one. From there the first Tab leaves the
  // page and the walk reads nothing (measured: 155 of 189 surfaces). A `tabindex=-1` sentinel at
  // the start of <body>, focused and then left, puts the starting point before every stop.
  await page.evaluate(() => {
    const s = document.createElement('span')
    s.id = 'pcq-walk-start'
    s.tabIndex = -1
    document.body.prepend(s)
    s.focus({ preventScroll: true })
  })
  const stops: Stop[] = []
  const seen = new Set<string>()
  let presses = 0
  for (; presses < TAB_CAP; presses++) {
    await page.keyboard.press('Tab')
    const s = await page.evaluate(async () => {
      const el = document.activeElement
      if (!el || el === document.body) return null
      const q = (window as unknown as { __pcq: Pcq }).__pcq
      const e = el as HTMLElement
      // The EFFECTIVE indicator: an outline with style none or zero width paints nothing, though
      // tokens.css's `:focus-visible` still sets its width under Tailwind's `outline-none`.
      const effective = (cs: CSSStyleDeclaration) => {
        const ow = parseFloat(cs.outlineWidth) || 0
        const o = cs.outlineStyle !== 'none' && ow > 0 ? `o:${ow}:${cs.outlineStyle}:${cs.outlineColor}` : ''
        const sh = cs.boxShadow && cs.boxShadow !== 'none' ? `s:${cs.boxShadow}` : ''
        return [o, sh, `bd:${cs.borderColor}`, `bg:${cs.backgroundColor}`, `fg:${cs.color}`, `op:${cs.opacity}`].join('~')
      }
      // The element, its three nearest ancestors (`focus-within:`, `has-[…:focus-visible]`) and up
      // to 25 descendants (`group-focus-visible:` on the child that paints the seam).
      const sig = () => {
        const parts: string[] = []
        let cur: Element | null = el
        for (let i = 0; i < 4 && cur; i++, cur = cur.parentElement) parts.push(effective(getComputedStyle(cur)))
        for (const k of Array.from(el.querySelectorAll('*')).slice(0, 25)) parts.push(effective(getComputedStyle(k)))
        return parts.join('||')
      }
      // Where the stop sits in the page's content, not in the viewport: the box plus how far the
      // window and every scrolling ancestor had scrolled when it took focus. Focus scrolls a list to
      // its next card, so two cards in viewport terms could share a row they do not share, and the
      // next card read as "backwards". Measured on #/workflows: Plan a project, below and left of
      // Pursue a goal, landed in its row once focusing it scrolled the list.
      const r = e.getBoundingClientRect()
      let sx = window.scrollX
      let sy = window.scrollY
      for (let a = e.parentElement; a; a = a.parentElement) { sx += a.scrollLeft; sy += a.scrollTop }
      const base = {
        desc: q.desc(el), name: q.name(el), region: q.region(el), tag: el.tagName.toLowerCase(),
        rect: { left: r.left + sx, top: r.top + sy, right: r.right + sx, bottom: r.bottom + sy },
        lines: e.getClientRects().length,
      }
      // Read while focused: the ring, and a text field's border.
      const cs = getComputedStyle(e)
      const behind = q.backdrop(e.parentElement)
      let ring: number | null = null
      // A box-shadow ring is one layer of several (Tailwind writes inset shadow, inset ring, ring
      // offset, ring and shadow, most of them transparent or 0 px). The ring is the visible layer
      // with the widest spread; a 0 px ring-offset layer in the page colour is not the indicator.
      const ringLayer = (): string | null => {
        if (!cs.boxShadow || cs.boxShadow === 'none') return null
        const layers = cs.boxShadow.split(/,(?![^(]*\))/)
        let best: { colour: string; spread: number } | null = null
        for (const layer of layers) {
          const colour = layer.match(/(?:rgba?|oklch|oklab|lab|lch|hsla?|color)\([^)]*\)|#[0-9a-f]{3,8}/i)?.[0]
          if (!colour || q.rgba(colour)[3] === 0) continue
          const lengths = layer.replace(colour, '').match(/-?[\d.]+px/g)?.map(parseFloat) ?? []
          const spread = Math.max(lengths[3] ?? 0, lengths[2] ?? 0)
          if (spread > 0 && (!best || spread > best.spread)) best = { colour, spread }
        }
        return best?.colour ?? null
      }
      const readRing = (): number | null => {
        const indicator = cs.outlineStyle !== 'none' && (parseFloat(cs.outlineWidth) || 0) > 0 ? cs.outlineColor : ringLayer()
        if (!indicator) return null
        const c = q.rgba(indicator)
        return c[3] > 0 ? q.contrast(q.over(c, behind), behind) : null
      }
      ring = readRing()
      // A ring paints through a transition, and one read the instant focus lands is the colour it
      // is fading in from (measured: 1.00:1 and 1.11:1 on a run, the settled ring on the next).
      // Only a ring still under the bar once settled is a finding.
      if (ring !== null && ring < 3) {
        await new Promise((res) => setTimeout(res, 300))
        ring = readRing()
      }
      let boundary: number | null = null
      const textEntry = el.matches('input:not([type=checkbox]):not([type=radio]):not([type=range]),textarea,select')
      if (textEntry && (parseFloat(cs.borderTopWidth) || 0) >= 1) {
        const own = q.over(q.rgba(cs.backgroundColor), behind)
        // A field whose own fill already stands out has that fill as its boundary.
        if (q.contrast(own, behind) < 3) boundary = q.contrast(q.over(q.rgba(cs.borderTopColor), behind), behind)
      }
      if (e.isContentEditable && cs.caretColor !== 'transparent') return { ...base, announced: true, credited: true, ring, boundary }
      const settle = () => new Promise((res) => setTimeout(res, 260))
      const focused = sig()
      e.blur()
      const resting = sig()
      e.focus()
      if (focused !== resting) return { ...base, announced: true, credited: false, ring, boundary }
      // A settled re-check before flagging: focus treatments paint through `transition-colors`,
      // and an in-flight transition reads as the value it is leaving.
      await settle()
      const focusedSettled = sig()
      e.blur()
      await settle()
      const restingSettled = sig()
      e.focus()
      return { ...base, announced: focusedSettled !== restingSettled, credited: false, ring, boundary }
    })
    if (!s) break
    if (seen.has(s.desc)) break
    seen.add(s.desc)
    stops.push(s)
  }
  await page.evaluate(() => document.getElementById('pcq-walk-start')?.remove())
  return { stops, capped: presses >= TAB_CAP }
}

export function keyboardFindings(walk: { stops: Stop[]; capped: boolean }, ctx: SurfaceContext): string[] {
  if (walk.stops.length === 0) {
    return [`the Tab walk reached NO focusable element on ${ctx.where}: the walk broke, it did not find a clean surface`]
  }
  const allowed = KNOWN_UNANNOUNCED.filter((k) => (ctx.kind === 'opener' ? k.opener === ctx.opener : k.route === ctx.route))
  const silent = walk.stops.filter((s) => !s.announced)
  return [
    ...silent.filter((s) => !allowed.some((k) => k.name === s.name))
      .map((s) => `focus changes nothing visible (WCAG 2.4.7): ${s.desc}`),
    ...allowed.filter((k) => !silent.some((s) => s.name === k.name))
      .map((k) => `KNOWN_UNANNOUNCED names "${k.name}" here, but that stop now announces its focus: delete the entry (${k.why})`),
  ]
}

/** A stop that runs backwards (WCAG 2.4.3): within one landmark or composite widget, the next stop
 *  sits on the same visual row as the one before it but to its left. Rows that wrap, columns and a
 *  move into another region are a reading order, not a jump. */
export function focusOrderFindings(walk: { stops: Stop[] }): string[] {
  const out: string[] = []
  for (let i = 1; i < walk.stops.length; i++) {
    const [a, b] = [walk.stops[i - 1], walk.stops[i]]
    if (a.region !== b.region) continue
    // A link that wraps in a paragraph has one box spanning both lines, so the next link, on the
    // second line and to the left of where the first began, reads as "same row, backwards" when it
    // is simply the next word. Measured on #/settings/updates' release notes, both themes.
    if (a.lines > 1 || b.lines > 1) continue
    const overlap = Math.min(a.rect.bottom, b.rect.bottom) - Math.max(a.rect.top, b.rect.top)
    const sameRow = overlap > 0.5 * Math.min(a.rect.bottom - a.rect.top, b.rect.bottom - b.rect.top)
    if (sameRow && b.rect.right <= a.rect.left + 1) out.push(`focus moves backwards from ${a.desc} to ${b.desc}`)
  }
  return out
}

/** Focus indicators and text-field boundaries under 3:1 against what they are drawn on (WCAG
 *  1.4.11). Text contrast stays axe's `color-contrast` rule. */
export function contrastFindings(walk: { stops: Stop[] }): string[] {
  const out: string[] = []
  for (const s of walk.stops) {
    if (s.announced && s.ring !== null && s.ring < MIN_NON_TEXT_CONTRAST) {
      out.push(`focus indicator at ${s.ring.toFixed(2)}:1 against its backdrop: ${s.desc}`)
    }
    if (s.boundary !== null && s.boundary < MIN_NON_TEXT_CONTRAST) {
      out.push(`text field boundary at ${s.boundary.toFixed(2)}:1 against its backdrop: ${s.desc}`)
    }
  }
  return out
}

// ── The runner ────────────────────────────────────────────────────────────────────────────────────

/** Hide the toast stack for the rest of the visit. A toast arrives on a timer the surface does not
 *  own (the durability drill's notice lands on whichever page is open) and leaves after 5 s, so
 *  whether it is in the tree, among the small targets or mid-slide past the edge at 390 px depends
 *  on when the step ran. `visibility: hidden` takes it out of the tree and out of every geometric
 *  check. Found by its always-mounted polite live region (`ui/Toaster.tsx`), whose parent is the
 *  stack; on a page without one this does nothing. */
export async function hideToasts(page: Page): Promise<void> {
  await page.evaluate(() => {
    const live = document.querySelector('[role="status"][aria-live="polite"][aria-relevant="additions"]')
    const stack = live?.parentElement
    if (stack && stack.classList.contains('fixed')) stack.style.visibility = 'hidden'
  })
}

async function resize(page: Page, width: number, height: number, where: string): Promise<void> {
  await page.setViewportSize({ width, height })
  await pageReports(page, width, height, where)
  // Back to the start in the same task as the relayout, then the two frames layout and `matchMedia`
  // listeners (`useIsMobile`) render in, which are also the frames a windowed list draws the rows
  // the scroll brought back in: a scroll to the start survives the relayout. What they render, and
  // any panel that springs to the new width, is waited out by `settleControls`, not by a fixed beat.
  // The resize and the scroll each took two frames of their own, 81 s of a main run's matrix (#5851).
  await scrollToStart(page)
}

/** How long apart two reads of the controls are at least, and how many drawn frames in a row the
 *  controls of a page at rest hold still for between them. */
export const SETTLE_POLL_MS = 100
export const SETTLE_FRAMES = 6
/** How long the page may take to come to rest (`fullRest`), and then how long two looks at the
 *  controls may take to agree (`looksAgree`). Only the second fails a row. */
const REST_LIMIT_MS = 3_000
export const SETTLE_LIMIT_MS = 3_000
/** How long the page may take to report the size it was given. */
const SIZE_LIMIT_MS = 5_000
/** How long the page may take to have nothing left to run. One that animates without end may never
 *  say so, and is then judged by its frames alone. */
const IDLE_LIMIT_MS = 1_000

/** Wait until the page itself reports the size it was given. `setViewportSize` answers for the
 *  browser, and the page hears of the size on its own time (on one CI run, 216 ms after it was asked
 *  for): until then the controls hold still in the old width's layout, and nothing waits. Once the
 *  page reports the size, its `resize` and `matchMedia` listeners are called before its next
 *  frame, and `resize` waits two. A page that does not take the size within SIZE_LIMIT_MS fails,
 *  naming the size asked for and the one it reports. */
async function pageReports(page: Page, width: number, height: number, where: string): Promise<void> {
  const took = await page
    .waitForFunction(([w, h]) => window.innerWidth === w && window.innerHeight === h, [width, height] as const, { timeout: SIZE_LIMIT_MS })
    .then(() => true, () => false)
  if (took) return
  const now = await page.evaluate(() => `${window.innerWidth}x${window.innerHeight}`)
  if (now === `${width}x${height}`) return
  throw new Error(`${where}: the page did not take its new size within ${SIZE_LIMIT_MS} ms: asked for ${width}x${height}, it reports ${now}`)
}

/** Whether two looks at the controls agree on every control and its box. */
const sameLayout = (a: string[], b: string[]): boolean => a.length === b.length && a.every((c, i) => c === b[i])

/** Every shown control with its box, rounded to the pixel: what a width's checks read. */
async function controlLayout(page: Page): Promise<string[]> {
  await page.evaluate(install)
  return page.evaluate((SEL) => {
    const q = (window as unknown as { __pcq: Pcq }).__pcq
    const out: string[] = []
    for (const el of document.querySelectorAll(SEL)) {
      if (!q.shown(el)) continue
      const r = el.getBoundingClientRect()
      out.push(`${q.key(el)} ${Math.round(r.left)},${Math.round(r.top)} ${Math.round(r.width)}x${Math.round(r.height)}`)
    }
    return out
  }, CONTROLS)
}

/** What keeps the page from being at rest, or '' when nothing does: it had nothing left to run, and
 *  then no shown control moved for SETTLE_FRAMES drawn frames in a row, nor by the time it had nothing
 *  left to run again.
 *
 *  Two looks that agree show neither. A page that has not answered a new width yet stands still: its
 *  render waits its turn, in slices on a slow runner, so an idle callback is asked for first, which
 *  comes only once no such work is left. And a spring is a script's, frame by frame, so
 *  `getAnimations` does not list it, and near a turning point it stays within a pixel from one look
 *  to the next, so every frame is read, and to a tenth of a pixel. */
async function unrest(page: Page): Promise<string> {
  return page.evaluate(async ([SEL, frames, idleLimit]) => {
    const q = (window as unknown as { __pcq: Pcq }).__pcq
    const frame = () => new Promise<void>((done) => requestAnimationFrame(() => done()))
    const nothingLeftToRun = () => new Promise<void>((done) => requestIdleCallback(() => done(), { timeout: idleLimit }))
    const look = () =>
      [...document.querySelectorAll(SEL)].filter((el) => q.shown(el)).map((el) => {
        const r = el.getBoundingClientRect()
        return { el, box: [r.left, r.top, r.width, r.height] }
      })
    // Against the first frame, not the one before, so a slow drift adds up.
    let first: ReturnType<typeof look> = []
    const moved = () => {
      const now = look()
      if (now.length !== first.length) return 'a control came or went'
      const mover = now.find(({ box }, i) => box.some((v, side) => Math.abs(v - first[i].box[side]) > 0.1))
      return mover ? q.key(mover.el) : ''
    }
    await frame()
    await frame()
    await nothingLeftToRun()
    first = look()
    for (let n = 0; n < frames; n++) {
      await frame()
      const mover = moved()
      if (mover) return mover
    }
    await nothingLeftToRun()
    return moved()
  }, [CONTROLS, SETTLE_FRAMES, IDLE_LIMIT_MS] as const)
}

/** Wait until the page is at rest (`unrest`) between two looks, at least SETTLE_POLL_MS apart, that
 *  agree on every control and its box. Returns the layout the controls held, or null and what was
 *  last seen moving when the page did not get there by `until`. It fails no row. */
async function fullRest(page: Page, until: number): Promise<{ layout: string[] | null; mover: string }> {
  let before = await controlLayout(page)
  for (;;) {
    const [mover] = await Promise.all([unrest(page), page.waitForTimeout(SETTLE_POLL_MS)])
    const now = await controlLayout(page)
    if (!mover && sameLayout(now, before)) return { layout: now, mover: '' }
    if (Date.now() >= until) {
      const was = new Set(before)
      return { layout: null, mover: mover || now.find((c) => !was.has(c)) || 'a control came or went' }
    }
    before = now
  }
}

/** Wait until two looks at the controls, two frames and SETTLE_POLL_MS apart, agree on every control
 *  and its box, to the pixel. A page whose controls never do within SETTLE_LIMIT_MS fails, naming
 *  where and what moved. */
async function looksAgree(page: Page, where: string, mover: string): Promise<void> {
  const until = Date.now() + SETTLE_LIMIT_MS
  let before = await controlLayout(page)
  for (;;) {
    await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))))
    await page.waitForTimeout(SETTLE_POLL_MS)
    const now = await controlLayout(page)
    if (sameLayout(now, before)) return
    if (Date.now() >= until) {
      const was = new Set(before)
      const is = new Set(now)
      const gone = before.filter((c) => !is.has(c)).slice(0, 10)
      const came = now.filter((c) => !was.has(c)).slice(0, 10)
      throw new Error(
        `${where}: the controls did not hold still within ${SETTLE_LIMIT_MS} ms; last seen moving: ${mover || '(none)'}; two reads in a row differ:\n` +
          `  only in the first: ${gone.join('; ') || '(none)'}\n  only in the second: ${came.join('; ') || '(none)'}`,
      )
    }
    before = now
  }
}

/** Wait until the controls hold still: the page at rest (`fullRest`), and when it does not get there
 *  within REST_LIMIT_MS, two looks that agree (`looksAgree`). A width read while a panel still
 *  springs to it, or before the render a `matchMedia` listener scheduled, measured a layout no user
 *  rests on, and which one depended on the runner's speed: the chat's session inspector, docked at
 *  320 px, squeezes the thread to nothing, and its "Worked for" fold counted on one run and not the
 *  next; the chat's composer springs as a scaled box at 768 px, and its 44 px buttons measure 34 to
 *  39 px on the way (#6676). The two looks have a limit of their own, since a round of the first wait
 *  can take 2 s on a busy page, and they round to the pixel, so a control that moves by less than
 *  that without end fails no row: the row notes it. Returns the layout the page at rest held, or null
 *  when only two looks agreed. */
export async function settleControls(page: Page, where: string, note?: Note): Promise<string[] | null> {
  const { layout, mover } = await fullRest(page, Date.now() + REST_LIMIT_MS)
  if (layout) return layout
  await looksAgree(page, where, mover)
  note?.(`${where}: the page did not come to rest within ${REST_LIMIT_MS} ms, so two looks that agree decided; last seen moving: ${mover}`)
  return null
}

/** What `read` finds on a page whose controls stand where they held still, before the read and
 *  after it. Holding still says nothing about the next moment, and a move that starts right after is
 *  read part way. A read the page moved during says nothing about the page at rest, whatever it
 *  found, so it does not count and the page is waited out again. A page that never comes to rest, or
 *  moves during every read within REST_LIMIT_MS, is judged by its last read, and the row notes it. */
async function readAtRest<T>(page: Page, where: string, read: () => Promise<T>, note?: Note): Promise<T> {
  let rest = await settleControls(page, where, note)
  const until = Date.now() + REST_LIMIT_MS
  for (;;) {
    const found = await read()
    if (rest === null) return found
    const after = await controlLayout(page)
    if (sameLayout(rest, after)) return found
    const was = new Set(rest)
    const moved = after.find((c) => !was.has(c)) ?? 'a control came or went'
    if (Date.now() >= until) {
      note?.(`${where}: the controls moved during every read within ${REST_LIMIT_MS} ms, so the last one counts; last seen moving: ${moved}`)
      return found
    }
    // The controls have held still once, so only the wait that fails no row is asked again.
    const again = await fullRest(page, until)
    if (!again.layout) note?.(`${where}: the page moved during a read and did not come to rest again, so the next read counts; last seen moving: ${again.mover}`)
    rest = again.layout
  }
}

/** The page's finite animations and transitions still running, each named by its target and what it
 *  animates. An endless one (a pulse, a spinner) is a resting state, not a change. */
async function runningAnimations(page: Page): Promise<string[]> {
  return page.evaluate(() =>
    document
      .getAnimations()
      .filter((a) => a.playState === 'running' && a.effect?.getComputedTiming().iterations !== Infinity)
      .map((a) => {
        const target = (a.effect as KeyframeEffect | null)?.target ?? null
        const label = target?.getAttribute('aria-label') ?? target?.id ?? ''
        const what =
          (a as Partial<CSSAnimation>).animationName ?? (a as Partial<CSSTransition>).transitionProperty ?? 'an animation'
        return `${target ? target.tagName.toLowerCase() : 'nothing'}${label ? ` "${label}"` : ''}: ${what}`
      }),
  )
}

/** Wait until what the page shows holds still: every finite animation and transition has finished,
 *  then the controls hold still (`settleControls`), and none started meanwhile. A fixed beat waited
 *  a guess, and a later read met whatever was still changing when it ran out: a box still moving, or
 *  a fade that moves no box (an opacity, a colour, a focus ring easing in), which axe's contrast
 *  read half done. An endless animation is a resting state and is not waited for. A page that does
 *  not hold still within SETTLE_LIMIT_MS fails, naming what still moved. Only what the browser runs
 *  as an Animation (`getAnimations`) is seen: a fade a script steps frame by frame, such as
 *  framer-motion's colour tweens and `onUpdate` animations on the main thread, is not waited for. */
export async function settleMotion(page: Page, where: string, note?: Note): Promise<void> {
  let until = Date.now() + SETTLE_LIMIT_MS
  // Rest is asked for first. When that has used the time up, two looks that agree get a limit of
  // their own, as in `settleControls`, so asking for more never fails a row they would pass.
  let askRest = true
  for (;;) {
    const finished = await page.evaluate(
      (ms) =>
        Promise.race([
          Promise.all(
            document
              .getAnimations()
              .filter((a) => a.playState === 'running' && a.effect?.getComputedTiming().iterations !== Infinity)
              .map((a) => a.finished.catch(() => undefined)),
          ).then(() => true),
          new Promise<boolean>((done) => setTimeout(() => done(false), ms)),
        ]),
      Math.max(0, until - Date.now()),
    )
    if (finished) {
      if (askRest) await settleControls(page, where, note)
      else await looksAgree(page, where, '')
      if ((await runningAnimations(page)).length === 0) return
    }
    if (Date.now() >= until) {
      if (askRest) {
        askRest = false
        until = Date.now() + SETTLE_LIMIT_MS
        continue
      }
      const still = (await runningAnimations(page)).slice(0, 10)
      throw new Error(`${where}: the page did not hold still within ${SETTLE_LIMIT_MS} ms; still running: ${still.join('; ') || '(none)'}`)
    }
  }
}

/** Every scroller, and the window, back at its start. The keyboard walk scrolls whatever holds the
 *  stop it is on, and how far it got is timing, so a control it scrolled past sat above the viewport
 *  at the widths and dropped out of the 44 px count on one run and not the next (Workflows'
 *  definitions read its first row's Run button at 320 px on some runs only). Each width measures
 *  the page from its start instead. Two frames after, for a windowed list to draw the rows the
 *  scroll brought back. */
async function scrollToStart(page: Page): Promise<void> {
  await page.evaluate(() => {
    for (const el of document.querySelectorAll('*')) {
      if (el.scrollTop || el.scrollLeft) {
        el.scrollTop = 0
        el.scrollLeft = 0
      }
    }
    window.scrollTo(0, 0)
    return new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))
  })
}

/** Run every step of the matrix on the loaded page, in `STEP_NAMES` order, and return what the
 *  baselines would be. */
export async function runMatrix(page: Page, ctx: SurfaceContext, baselines: Baselines, step: Step): Promise<Measured> {
  const measured: Measured = { tree: '', targets: {}, known: {} }
  // A baselined step reports only what its baseline does not already name (and a baselined finding
  // that is gone); the raw findings are what the spec writes when it is asked to rebaseline.
  const baselined = (name: string, measure: () => Promise<string[]>) =>
    step(name, async () => {
      const raw = await measure()
      measured.known[name] = [...new Set(raw.map(findingKey))].sort()
      return knownFindings(raw, baselines.known[name], baselines.adopt)
    }, true)
  await hideToasts(page)
  // A panel that is still loading its data is a state the gateway's timing decides, not the
  // surface: wait for the visible "Loading…" placeholders to go (up to 5 s) before any step reads
  // the page. One that never goes is measured as it stands, so a stuck panel still shows.
  await page
    .waitForFunction(() => !document.body.innerText.includes('Loading…'), null, { timeout: 5_000 })
    .catch(() => {})
  await baselined(STEPS.axe, () => axeFindings(page, ctx.route))
  await step(STEPS.detectors, () => detectorFindings(page), false)
  await step(STEPS.tree, async () => {
    measured.tree = await accessibilityTree(page)
    return treeFindings(measured.tree, baselines.tree, baselines.adopt)
  }, true)
  await step(STEPS.motion, () => reducedMotionFindings(page, { theme: ctx.theme, emulate: true }), false)
  await baselined(STEPS.zoom, () => zoomFindings(page))
  let walk: { stops: Stop[]; capped: boolean } = { stops: [], capped: false }
  await step(STEPS.keyboard, async () => {
    walk = await tabWalk(page)
    return keyboardFindings(walk, ctx)
  }, false)
  await baselined(STEPS.order, async () => focusOrderFindings(walk))
  await baselined(STEPS.contrast, async () => contrastFindings(walk))
  // Close whatever the walk opened (a mode pill opens on focus, and closes 120 ms after a blur)
  // before anything is measured again. An opener's row takes no Escape: its visit is of the window
  // it opened, and Escape closed that window too, so the widths read it part way out or the page
  // behind it, by timing (Chat preferences' window, leaving on a spring, measured under 44 px at
  // 768 on one run and was gone on the next). The page behind is its route's own row.
  if (ctx.kind !== 'opener') await page.keyboard.press('Escape')
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur?.())
  // What the Escape and the blur set going (a pill that closes 120 ms after its blur, a window that
  // leaves on a spring) is waited out, not a fixed 200 ms (39 s of a main run's matrix, #5851); and
  // each width's own `readAtRest` still reads only while its controls hold still.
  await settleMotion(page, `${ctx.where} after the keyboard walk`, ctx.note)
  for (const w of WIDTHS) {
    const at = `${ctx.where} at ${w}px`
    await resize(page, w, isCompact(w) ? PHONE_HEIGHT : REST_VIEWPORT.height, at)
    const { overflow, small } = await readAtRest(page, at, async () => ({
      overflow: await overflowFindings(page),
      small: isCompact(w) ? await smallTargets(page) : [],
    }), ctx.note)
    await baselined(overflowStep(w), async () => overflow)
    if (isCompact(w)) {
      await step(targetStep(w), async () => {
        measured.targets[String(w)] = small
        return targetFindings(small, baselines.targets[String(w)], baselines.adopt)
      }, true)
    }
  }
  return measured
}
