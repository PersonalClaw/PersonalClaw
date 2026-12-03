// A list page's side panel: it slides out from the right and back, the list beside it takes the
// rest of the room, its left edge is a splitter (drag, arrow keys, Home/End, a double click back to
// the default), and each page keeps its own width on this device. The motion-allowed half: the
// reduced-motion half is `aListsPanelSlidesResizesAndKeepsItsWidth.reducedMotion.test.tsx`.
import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ReactNode } from 'react'
import { ListBesideDetail, type CapabilityDetail } from './ListBesideDetail'

let room = 1200

beforeEach(() => {
  localStorage.clear()
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  const box = HTMLElement.prototype.getBoundingClientRect
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    if (!this.hasAttribute('data-capability-layout')) return box.call(this)
    return { width: room, height: 800, top: 0, left: 0, right: room, bottom: 800, x: 0, y: 0, toJSON: () => ({}) } as DOMRect
  })
})

afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); localStorage.clear(); room = 1200 })

const item = (id: string, over: Partial<CapabilityDetail> = {}): CapabilityDetail =>
  ({ id, title: `Item ${id}`, onClose: () => {}, body: <p>{`about ${id}`}</p>, ...over })

function Page({ detail, panelKey = 'agents', expandable, children }: { detail: CapabilityDetail | null; panelKey?: string; expandable?: boolean; children?: ReactNode }) {
  return (
    <ListBesideDetail header={<h1>Agents</h1>} noun="agents" panelKey={panelKey} detail={detail} expandable={expandable}>
      {children ?? <button type="button">a row</button>}
    </ListBesideDetail>
  )
}

const list = () => document.querySelector<HTMLElement>('[data-capability-list]')!
const panel = () => document.querySelector<HTMLElement>('[data-list-panel]')
const splitter = () => screen.getByRole('separator', { name: /resize/i })
/** The panel's width, which it takes at once. */
const drawn = () => Number.parseFloat(panel()!.style.width)
/** How far right of its place the panel's body sits while it slides, in px (0 at rest). */
const offset = () => {
  const t = panel()!.querySelector<HTMLElement>('[data-list-panel-body]')!.style.transform
  const m = /translateX\((-?[\d.]+)px\)/.exec(t)
  return m ? Number(m[1]) : 0
}
/** framer draws a new width on its next frame. */
const frame = () => act(async () => { await new Promise((done) => setTimeout(done, 40)) })
const settle = (ms = 900) => act(async () => { await new Promise((done) => setTimeout(done, ms)) })

describe('the list beside an open panel', () => {
  it('takes the rest of the room, and the panel opens at 480 px', async () => {
    render(<Page detail={item('a')} />)
    await settle()
    expect(list().style.width).toBe('')
    expect(list().className.split(/\s+/)).toContain('flex-1')
    expect(drawn()).toBe(480)
  })
})

describe('the row the list and the panel share', () => {
  // The row clips the panel's slide, which runs past its right edge. A clip on both axes also cut
  // the focus ring of the list's last row (the Tools grid, surfaceChecks.ts's CLIPPED_RING on
  // #6542's attempt 1); clipped sideways only, the row leaves the ring its room below.
  it('🔴 clips sideways only, so the last row\'s focus ring keeps its room below', async () => {
    render(<Page detail={item('a')} />)
    const row = document.querySelector<HTMLElement>('[data-list-row]')!
    expect(row, 'the row is marked').not.toBeNull()
    const classes = row.className.split(/\s+/)
    expect(classes).toContain('overflow-x-clip')
    // Plain or behind a variant (`md:`, `@xl:`), which clips at that width; and no inline style either.
    expect(classes.filter((c) => /(^|:)overflow-(hidden|clip|y-(hidden|clip))$/.test(c)), 'nothing clips it vertically').toEqual([])
    const [x = '', y = x] = row.style.overflow.split(/\s+/).filter(Boolean)
    expect([row.style.overflowY, y].filter((v) => v === 'hidden' || v === 'clip'), 'no inline style clips it vertically').toEqual([])
  })
})

describe("a body that fills the pane (bodyFills: Files' editor)", () => {
  /** The ancestors between the body's own element and the pane's region, innermost first. */
  const between = (el: HTMLElement) => {
    const out: HTMLElement[] = []
    for (let at = el.parentElement; at && at.getAttribute('role') !== 'region'; at = at.parentElement) out.push(at)
    return out
  }
  const body = <p data-body="">the editor</p>

  it('🔴 is the pane\'s own flex child, outside the padded scroller', () => {
    render(<ListBesideDetail header={<h1>Files</h1>} noun="files" panelKey="files" bodyFills detail={item('f', { body })}><button type="button">a row</button></ListBesideDetail>)
    const wrap = between(document.querySelector<HTMLElement>('[data-body]')!)
    expect(wrap, 'one box between it and the pane').toHaveLength(1)
    expect(wrap[0].className.split(/\s+/)).toEqual(expect.arrayContaining(['flex', 'min-h-0', 'flex-1', 'flex-col']))
    expect(wrap[0].className, 'no padding and no scroller of the pane\'s').not.toMatch(/\b(px-l|py-l|overflow-y-auto)\b/)
  })

  it('without it, the body sits padded in the pane\'s scroller (the control)', () => {
    render(<ListBesideDetail header={<h1>Agents</h1>} noun="agents" panelKey="agents" detail={item('a', { body })}><button type="button">a row</button></ListBesideDetail>)
    const classes = between(document.querySelector<HTMLElement>('[data-body]')!).map((el) => el.className).join(' ')
    expect(classes).toMatch(/\bpx-l\b/)
    expect(classes).toMatch(/\boverflow-y-auto\b/)
  })
})

describe('the panel slides', () => {
  it('in from the right edge when a row opens it, with the list laid out once at its new width', async () => {
    const view = render(<Page detail={null} />)
    view.rerender(<Page detail={item('a')} />)
    expect(drawn(), 'the list takes its new width at once, not per frame').toBe(480)
    expect(offset(), 'the panel starts off the right edge').toBeGreaterThan(0)
    expect(screen.getByText('about a')).toBeInTheDocument()
    await settle()
    expect(offset()).toBe(0)
  })

  it('out again when it closes, and leaves once it is gone', async () => {
    const view = render(<Page detail={null} />)
    view.rerender(<Page detail={item('a')} />)
    await settle()
    view.rerender(<Page detail={null} />)
    await settle(60)
    expect(panel(), 'still sliding out').not.toBeNull()
    expect(offset()).toBeGreaterThan(0)
    expect(screen.queryByRole('region', { name: 'Item a' }), 'out of reach while it goes').toBeNull()
    await settle(1500)
    expect(panel()).toBeNull()
  })

  it('does not slide again when another row is picked: only the body changes', async () => {
    const view = render(<Page detail={null} />)
    view.rerender(<Page detail={item('a')} />)
    await settle()
    const before = panel()
    view.rerender(<Page detail={item('b')} />)
    await frame()
    expect(panel()).toBe(before)
    expect(offset()).toBe(0)
    expect(drawn()).toBe(480)
    expect(screen.getByText('about b')).toBeInTheDocument()
  })

  it('a panel the address opens with the page is drawn open, with no slide', () => {
    render(<Page detail={item('a')} />)
    expect(drawn()).toBe(480)
    expect(offset()).toBe(0)
  })
})

describe('its left edge is a splitter', () => {
  it('reports its width, its floor and the most the room allows, in px', async () => {
    render(<Page detail={item('a')} />)
    await settle()
    const edge = splitter()
    expect(edge).toHaveAttribute('aria-orientation', 'vertical')
    expect(edge).toHaveAttribute('tabindex', '0')
    expect(edge).toHaveAttribute('aria-valuenow', '480')
    expect(edge).toHaveAttribute('aria-valuemin', '320')
    // The list keeps 24rem (384 px) of a 1200 px room.
    expect(edge).toHaveAttribute('aria-valuemax', '816')
  })

  it('arrow keys step it 16 px (48 with Shift), Home and End go to the floor and the most the room allows', async () => {
    render(<Page detail={item('a')} />)
    await settle()
    const edge = splitter()
    fireEvent.keyDown(edge, { key: 'ArrowLeft' })
    await frame()
    expect(drawn()).toBe(496)
    fireEvent.keyDown(edge, { key: 'ArrowRight', shiftKey: true })
    await frame()
    expect(drawn()).toBe(448)
    fireEvent.keyDown(edge, { key: 'Home' })
    await frame()
    expect(drawn()).toBe(320)
    fireEvent.keyDown(edge, { key: 'End' })
    await frame()
    expect(drawn()).toBe(816)
    expect(edge).toHaveAttribute('aria-valuenow', '816')
  })

  it('a drag toward the list widens it', async () => {
    render(<Page detail={item('a')} />)
    await settle()
    const edge = splitter()
    fireEvent.pointerDown(edge, { clientX: 720, pointerId: 1 })
    fireEvent.pointerMove(edge, { clientX: 620, pointerId: 1 })
    fireEvent.pointerUp(edge, { clientX: 620, pointerId: 1 })
    await frame()
    expect(drawn()).toBe(580)
  })

  it('a double click puts it back to the default', async () => {
    render(<Page detail={item('a')} />)
    await settle()
    const edge = splitter()
    fireEvent.keyDown(edge, { key: 'End' })
    await frame()
    expect(drawn()).toBe(816)
    fireEvent.doubleClick(edge)
    await frame()
    expect(drawn()).toBe(480)
    expect(localStorage.getItem('list-panel-agents-w')).toBe('480')
  })
})

describe('each page keeps its own width', () => {
  it('a width chosen on one page comes back there, and another page keeps its own', async () => {
    const first = render(<Page detail={item('a')} panelKey="agents" />)
    await settle()
    fireEvent.keyDown(splitter(), { key: 'ArrowLeft', shiftKey: true })
    first.unmount()
    expect(localStorage.getItem('list-panel-agents-w')).toBe('528')

    const again = render(<Page detail={item('a')} panelKey="agents" />)
    expect(drawn()).toBe(528)
    again.unmount()

    render(<Page detail={item('a')} panelKey="tools" />)
    expect(drawn()).toBe(480)
  })

  it('a room too small for the chosen width draws it narrower, and keeps the choice for a wider one', async () => {
    localStorage.setItem('list-panel-agents-w', '900')
    room = 1000
    const view = render(<Page detail={item('a')} />)
    await frame()
    expect(drawn(), 'the list keeps 384 px').toBe(616)
    expect(splitter()).toHaveAttribute('aria-valuenow', '616')
    view.unmount()
    expect(localStorage.getItem('list-panel-agents-w')).toBe('900')
    room = 1600
    render(<Page detail={item('a')} />)
    await frame()
    expect(drawn()).toBe(900)
  })
})

describe('a page that opts into Expand', () => {
  it('gives the panel the whole room and hides the list, and Escape goes back to the split before it closes', async () => {
    const onClose = vi.fn()
    render(<Page detail={item('a', { onClose })} expandable />)
    await settle()
    fireEvent.click(screen.getByRole('button', { name: 'Expand' }))
    await frame()
    expect(list().hidden).toBe(true)
    expect(drawn()).toBe(1200)
    expect(screen.queryByRole('separator')).toBeNull()
    fireEvent.keyDown(window, { key: 'Escape' })
    await frame()
    expect(onClose).not.toHaveBeenCalled()
    expect(list().hidden).toBe(false)
    expect(drawn()).toBe(480)
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('a page that does not opt in has no Expand', async () => {
    render(<Page detail={item('a')} />)
    await settle()
    expect(screen.queryByRole('button', { name: 'Expand' })).toBeNull()
  })
})

describe('the room crossing 840 px', () => {
  it('keeps the detail mounted, so a reply half typed in it stays', async () => {
    let resize: (() => void) | undefined
    vi.stubGlobal('ResizeObserver', class { constructor(cb: () => void) { resize = cb } observe() {} unobserve() {} disconnect() {} })
    render(<Page detail={item('a', { body: <input aria-label="Reply" /> })} />)
    const field = screen.getByRole('textbox', { name: 'Reply' }) as HTMLInputElement
    fireEvent.change(field, { target: { value: 'half a reply' } })
    room = 700
    await act(async () => { resize?.() })
    expect(screen.getByRole('button', { name: 'Back to agents' })).toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: 'Reply' })).toBe(field)
    expect(field.value).toBe('half a reply')
    room = 1200
    await act(async () => { resize?.() })
    expect(screen.getByRole('button', { name: 'Close' })).toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: 'Reply' })).toBe(field)
  })
})

describe('with less room than 840 px', () => {
  it('the panel takes the list\'s place, with Back and no splitter', () => {
    room = 700
    render(<Page detail={item('a')} />)
    expect(list().hidden).toBe(true)
    expect(screen.getByRole('button', { name: 'Back to agents' })).toBeInTheDocument()
    expect(screen.queryByRole('separator')).toBeNull()
  })
})
