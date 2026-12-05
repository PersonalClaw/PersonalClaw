// @tier quick
/** On #/files, a tree row's focus ring is whole: the rows run the list's width, and the list and side
 *  panel's row clips sideways for the panel's slide (`ui/ListBesideDetail`), so each row needs room on
 *  both sides for its 2 px ring and 2 px offset. The baseline refresh for the list-plus-panel pages
 *  found every row's ring cut 4 px left and right, and its Actions button's 2 px right, in both themes
 *  (e2e/surfaceChecks.ts's CLIPPED_RING). jsdom lays nothing out, so this reads the padding classes
 *  between a row's button and the clipping row. */
import { describe, expect, it, vi } from 'vitest'
import { render, within } from '@testing-library/react'

const ROOT = '/data/workspace'

class FakeEventSource {
  onmessage: ((e: MessageEvent) => void) | null = null
  onerror: ((e: Event) => void) | null = null
  close(): void {}
}
vi.stubGlobal('EventSource', FakeEventSource)

vi.mock('../../lib/api', async (orig) => {
  const real = await orig<typeof import('../../lib/api')>()
  return {
    ...real,
    api: {
      ...real.api,
      fileRoots: async () => ({ roots: [{ label: 'Workspace', path: ROOT, name: 'Workspace', is_dir: true }], entries: [], path: '' }),
      fileList: async (path: string) => ({
        roots: [], path,
        entries: path === ROOT ? ['NOTES.md', 'PLAN.md'].map((name) => ({ name, path: `${ROOT}/${name}`, is_dir: false, size: 1, mtime: 1 })) : [],
      }),
      fileComplete: async () => ({ suggestions: [] }),
      fileGitStatus: async () => ({ repoRoot: '', branch: '', statuses: {} }),
      artifacts: async () => [],
      fileRead: async () => ({ content: '# notes', truncated: false, binary: false }),
    },
  }
})

const { FilesSection } = await import('./FilesSection')

/** The px a padding class adds on one side (Tailwind's scale: 1 is 4 px), 0 when it is not one. */
function sidePad(cls: string, side: 'l' | 'r'): number {
  const m = new RegExp(`^(?:p|px|p${side})-(\\d+(?:\\.\\d+)?)$`).exec(cls)
  return m ? Number(m[1]) * 4 : 0
}

/** The px a negative margin class pulls one side out by (`-mx-1` is 4 px), 0 when it is not one. */
function negativeMargin(cls: string, side: 'l' | 'r'): number {
  const logical = side === 'l' ? 's' : 'e'
  const m = new RegExp(`^-(?:mx|m${side}|m${logical})-(\\d+(?:\\.\\d+)?)$`).exec(cls)
  return m ? Number(m[1]) * 4 : 0
}

/** A class without its variants (`md:`, `max-lg:`, `group-hover/row:`, `[&>*]:`): `md:hover:px-0` is `px-0`. An
 *  arbitrary property (`[contain:paint]`) is a class, not a variant, so it is kept whole. */
function bare(cls: string): string {
  return cls.replace(/^(?:(?:[\w/@.-]+|\[[^\]]*\]):)+/, '')
}

/** Whether an element clips what is drawn outside its padding box, at any width or state: a non-visible
 *  overflow on either axis (one axis clipping makes the other `auto` too), `truncate` or a line clamp, paint
 *  containment, or an arbitrary overflow or contain property. A clip behind a variant still clips there. */
function clips(el: HTMLElement): boolean {
  const classes = (el.getAttribute('class') ?? '').split(/\s+/).map(bare)
  if (classes.some((c) => /^(?:overflow(?:-[xy])?-(?:hidden|clip|auto|scroll)|truncate|line-clamp-\d+|contain-(?:paint|strict|content))$/.test(c)
    || /^\[(?:overflow(?:-[xy])?|contain):/.test(c))) return true
  return [el.style.overflow, el.style.overflowX, el.style.overflowY].some((v) => v !== '' && v !== 'visible')
    || /paint|strict|content/.test(el.style.contain)
}

describe('a Files row keeps its whole focus ring beside the panel', () => {
  it('🔴 something between a row and the clipping row gives it 4 px on either side', async () => {
    render(<FilesSection sub="" navigate={() => {}} navEpoch={0} query={{}} setQuery={() => {}} />)
    const list = document.querySelector<HTMLElement>('[data-capability-list]')!
    const name = await within(list).findByText('NOTES.md')
    const button = name.closest('button')!
    expect(button.closest('[data-list-row]'), 'the tree sits in the list and side panel\'s row').not.toBeNull()
    let left = 0
    let right = 0
    const conditional: string[] = []
    // Walking up from the button to the clipping row. Padding counts only below the first element that
    // clips: the ring draws inside that element's padding box, so its own padding counts and none above
    // it does. A negative inline margin on the way eats the room it pulls over.
    let clipped = false
    for (let el: HTMLElement | null = button.parentElement; el; el = el.parentElement) {
      for (const c of (el.getAttribute('class') ?? '').split(/\s+/)) {
        if (!clipped) { left += sidePad(c, 'l'); right += sidePad(c, 'r') }
        left -= negativeMargin(c, 'l'); right -= negativeMargin(c, 'r')
        // A padding or margin behind a variant (`md:px-0`, `hover:-mx-1`, `md:-ms-1`) holds at some widths or
        // states only.
        if (bare(c) !== c && /^-?(?:p|px|pl|pr|ps|pe|m|mx|ml|mr|ms|me)-/.test(bare(c))) conditional.push(c)
      }
      if (!clipped) {
        // An inline padding counts as written, and an inline negative margin as it pulls.
        left += parseFloat(el.style.paddingLeft) || 0
        right += parseFloat(el.style.paddingRight) || 0
      }
      left += Math.min(0, parseFloat(el.style.marginLeft) || 0)
      right += Math.min(0, parseFloat(el.style.marginRight) || 0)
      if (clips(el)) clipped = true
      if (el.hasAttribute('data-list-row')) break
    }
    expect(conditional, 'the room holds at every width: no padding behind a variant').toEqual([])
    // The ring is 2 px and drawn 2 px out from the button: 4 px of room on each side.
    expect(left, 'room on the left for the ring').toBeGreaterThanOrEqual(4)
    expect(right, 'room on the right for the ring').toBeGreaterThanOrEqual(4)
  })
})

describe('at touch widths a Files row and its Actions are 44 px', () => {
  // Files is the page now, so on a tablet or a phone its rows and their Actions are what a finger
  // presses: the refresh found the rows' buttons and their 24 px Actions under 44 px at 320 to 768.
  // The house rule for that is `max-lg:min-h-11` on a row and 44 px on a control (`ui/Toggle`'s
  // TOUCH_TARGET), so the classes are what is read here.
  it('🔴 each row\'s button is at least 44 px tall under 1024 px, and its Actions 44 px square', async () => {
    render(<FilesSection sub="" navigate={() => {}} navEpoch={0} query={{}} setQuery={() => {}} />)
    const list = document.querySelector<HTMLElement>('[data-capability-list]')!
    const row = (await within(list).findByText('NOTES.md')).closest('button')!
    expect(row.className.split(/\s+/)).toContain('max-lg:min-h-11')
    const actions = within(list).getByRole('button', { name: 'Actions for NOTES.md' })
    expect(actions.className.split(/\s+/)).toContain('max-lg:size-11')
  })

  it('🔴 under 1024 px its Actions is shown, and the row keeps 44 px clear of it', async () => {
    // A finger has no hover and a tap gives no focus-visible, so an Actions shown only on those was a
    // 44 px button nobody could see, over the git badge and the end of a long name. iOS fires no
    // contextmenu on a long press, so it is the only touch path to the row's menu.
    render(<FilesSection sub="" navigate={() => {}} navEpoch={0} query={{}} setQuery={() => {}} />)
    const list = document.querySelector<HTMLElement>('[data-capability-list]')!
    const row = (await within(list).findByText('NOTES.md')).closest('button')!
    const actions = within(list).getByRole('button', { name: 'Actions for NOTES.md' })
    expect(actions.className.split(/\s+/), 'Actions is visible under 1024 px').toContain('max-lg:opacity-100')
    const clear = row.className.split(/\s+/)
      .map((c) => /^max-lg:(?:px|pr|pe)-(\d+(?:\.\d+)?)$/.exec(c)).filter(Boolean).map((m) => Number(m![1]) * 4)
    expect(Math.max(0, ...clear), 'the row\'s right padding under 1024 px clears a 44 px Actions').toBeGreaterThanOrEqual(44)
  })
})

describe("at touch widths the Files header's controls are 44 px too", () => {
  // The baseline refresh for the list-plus-panel pages measured the explorer's header under 44 px at 320
  // to 768, where Files is the page: the content search, the path bar, and New file, New folder and
  // Refresh. The root switch is the header's segmented control, which the release's header work owns.
  it('🔴 the search, the path bar and the three actions are 44 px under 1024 px', async () => {
    render(<FilesSection sub="" navigate={() => {}} navEpoch={0} query={{}} setQuery={() => {}} />)
    const list = document.querySelector<HTMLElement>('[data-capability-list]')!
    await within(list).findByText('NOTES.md')
    const cls = (el: Element | null) => (el?.getAttribute('class') ?? '').split(/\s+/)
    for (const name of ['New file', 'New folder', 'Refresh']) {
      expect(cls(within(list).getByRole('button', { name })), `${name} is 44 px square`).toContain('max-lg:size-11')
    }
    const path = within(list).getByRole('textbox', { name: 'Go to path' })
    expect(cls(path.parentElement), 'the path bar is 44 px tall').toContain('max-lg:h-11')
    expect(cls(path), 'and its input fills it').toContain('self-stretch')
    const search = within(list).getByRole('searchbox', { name: 'Search file contents' }).closest('[data-files-search]')
    // Its clear button, with a query typed, is the search field's own (`ui/headerSearchAndFilterAreTappable.test.tsx`).
    expect(cls(search), 'the content search\'s input is 44 px tall').toContain('max-lg:[&_input]:min-h-11')
  })
})

