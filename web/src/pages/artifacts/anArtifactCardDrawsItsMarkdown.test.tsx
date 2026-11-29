/** A library card shows a markdown body the way its full view does, rendered: a heading is a
 *  heading and a list is a list, never its `##` and `**`. That holds for a markdown artifact and for
 *  a document saved with a markdown body, which its full view sniffs and renders as markdown. The
 *  face is a picture inside one click target: nothing in it is a control, and it is hidden from the
 *  accessible tree, since the tile's name is the artifact's. */
import { describe, it, expect, vi } from 'vitest'
import { render, waitFor } from '@testing-library/react'
import type { Artifact } from '../../lib/api'
import { ArtifactCard } from './ArtifactCard'
import { registerBuiltinContentTypes } from '../../ui/content/registerBuiltins'
import { HOSTILE_BODY, MD_BLOCK, inert, rendersBlock } from '../../test/markdownSinks'

registerBuiltinContentTypes()

const LINKED = '# Trip notes\n\nRead [the itinerary](https://example.com/trip) and ![the map](https://images.example.com/map.png).\n\n- [x] book the train'

const BODIES: Record<string, string> = {
  'a-plan': MD_BLOCK,
  'a-doc-in-markdown': MD_BLOCK,
  'a-doc-in-html': '<h1>Quarterly report</h1><p>Revenue grew.</p>',
  'a-linked-note': LINKED,
  'a-hostile-note': HOSTILE_BODY,
}

vi.mock('../../lib/api', async (importActual) => {
  const actual = await importActual<typeof import('../../lib/api')>()
  return {
    ...actual,
    api: { ...actual.api, artifact: async (slug: string) => ({ slug, content: BODIES[slug] }) as unknown as Artifact },
  }
})

const art = (slug: string, kind: string): Artifact => ({
  slug, name: slug, kind, source: 'chat', version: 1,
  created_at: '2026-08-16T00:00:00Z', updated_at: '2026-08-16T00:00:00Z',
} as unknown as Artifact)

/** The card's face once its body is in: the element the preview draws inside. */
async function face(slug: string, kind: string) {
  const view = render(<ArtifactCard art={art(slug, kind)} onOpen={() => {}} />)
  const el = await waitFor(() => {
    const f = view.container.querySelector('[inert]')
    if (!f) throw new Error('the card drew no markdown face')
    return f
  })
  return { view, el }
}

describe("a library card's markdown face", () => {
  it.each([
    ['a markdown artifact', 'a-plan', 'markdown'],
    ['a document saved with a markdown body', 'a-doc-in-markdown', 'document'],
  ])('%s renders its blocks, not their marks', async (_what, slug, kind) => {
    const { view, el } = await face(slug, kind)
    expect(rendersBlock(el)).toEqual([])
    expect(el.textContent).not.toContain('## Plan')
    // Rendered in the page, so it takes no sandboxed frame.
    expect(view.container.querySelector('iframe')).toBeNull()
  })

  it('is hidden from the accessible tree, and the tile keeps its own name', async () => {
    const { view, el } = await face('a-plan', 'markdown')
    expect(el.getAttribute('aria-hidden')).toBe('true')
    expect(view.getByRole('button', { name: 'a-plan' })).toBeTruthy()
  })

  it('holds no control of its own: a link is its words, an image its alt text, a fence has no Copy', async () => {
    const { view, el } = await face('a-linked-note', 'markdown')
    expect(el.querySelector('h1')?.textContent).toBe('Trip notes')
    expect(el.textContent).toContain('the itinerary')
    expect(el.textContent).toContain('the map')
    expect(inert(el)).toEqual([])
    // The tile is the card's one button.
    expect(view.container.querySelectorAll('button')).toHaveLength(1)
    const plan = await face('a-plan', 'markdown')
    expect(plan.el.querySelector('pre')?.textContent).toBe('make test')
    expect(inert(plan.el)).toEqual([])
  })

  it('leaves nothing live from a hostile body', async () => {
    const { el } = await face('a-hostile-note', 'markdown')
    expect(inert(el)).toEqual([])
  })

  it('leaves a document written in HTML to its sandboxed frame', async () => {
    const view = render(<ArtifactCard art={art('a-doc-in-html', 'document')} onOpen={() => {}} />)
    const frame = await waitFor(() => {
      const f = view.container.querySelector('iframe')
      if (!f) throw new Error('the card drew no preview frame')
      return f
    })
    expect(frame.getAttribute('sandbox')).toBe('allow-scripts')
    expect(view.container.querySelector('[inert]')).toBeNull()
  })
})
