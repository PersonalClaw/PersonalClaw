// A list page's side panel under reduced motion: it opens and closes at once, with no slide. Its
// own file, with the media query answering yes at module scope before anything renders, because
// framer-motion keeps its first reading of the query (`ui/motion/Entrance.reducedMotion.test.tsx`).
import { act, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

Object.defineProperty(window, 'matchMedia', {
  configurable: true,
  writable: true,
  value: (query: string) => ({
    matches: query.includes('prefers-reduced-motion'),
    media: query,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
    onchange: null,
  }) as unknown as MediaQueryList,
})

const { ListBesideDetail } = await import('./ListBesideDetail')

beforeEach(() => {
  localStorage.clear()
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  const box = HTMLElement.prototype.getBoundingClientRect
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    if (!this.hasAttribute('data-capability-layout')) return box.call(this)
    return { width: 1200, height: 800, top: 0, left: 0, right: 1200, bottom: 800, x: 0, y: 0, toJSON: () => ({}) } as DOMRect
  })
})

afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); localStorage.clear() })

const item = { id: 'a', title: 'Item a', onClose: () => {}, body: <p>about a</p> }
const page = (open: boolean) => (
  <ListBesideDetail header={<h1>Agents</h1>} noun="agents" panelKey="agents" detail={open ? item : null}>
    <button type="button">a row</button>
  </ListBesideDetail>
)
const panel = () => document.querySelector<HTMLElement>('[data-list-panel]')
const tick = () => act(async () => { await new Promise((done) => setTimeout(done, 40)) })

describe('under reduced motion the panel does not slide', () => {
  it('opens at its full width at once', async () => {
    const view = render(page(false))
    view.rerender(page(true))
    await tick()
    expect(Number.parseFloat(panel()!.style.width)).toBe(480)
    expect(panel()!.querySelector<HTMLElement>('[data-list-panel-body]')!.style.transform, 'no slide').toMatch(/^(none|translateX\(0px\))?$/)
    expect(screen.getByRole('region', { name: 'Item a' })).toBeInTheDocument()
  })

  it('closes at once', async () => {
    const view = render(page(false))
    view.rerender(page(true))
    await tick()
    view.rerender(page(false))
    await tick()
    expect(panel()).toBeNull()
  })
})
