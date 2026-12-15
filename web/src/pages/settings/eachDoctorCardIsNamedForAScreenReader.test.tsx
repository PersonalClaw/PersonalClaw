// @tier quick
import { describe, it, expect, vi } from 'vitest'
import { act, render, screen, within } from '@testing-library/react'

// ── Each Doctor card is a named section a screen reader can find, and says which card it asks ──
//
// On Settings › Health, the probe cards' titles were plain text, so a screen-reader user walking
// the headings met "Subsystem probes" and nothing under it; a card's checks were loose rows, so a
// row with no evidence read on into the next card's title; and all eighteen cards' buttons were
// named "Investigate in chat", with nothing to tell them apart. Each card is now a section
// headed by its name (an h3 under the panel's h2), its checks a list, and its button
// "Investigate <card> in chat". Each check is the only child of its item, so the line between two
// checks is the item's to draw: a row's own `last:` would match every row there, and a card's
// separators would all go.

const probe = (id: string, title: string, evidence: Record<string, unknown> = {}) => ({
  id, capability: id.split('.')[0], tier: 3, ok: true, title, detail: `${title} is fine`, evidence,
})
const report = {
  ok: true,
  core_ok: true,
  worst: '',
  restart_suggested: false,
  capabilities: {
    speech: { ok: true, tier: 3, probes: [probe('speech.model', 'Speech model')] },
    'serving-fs': {
      ok: true, tier: 3,
      probes: [probe('serving.spa', 'SPA symlink', { linked: true }), probe('serving.lock', 'Lock leftovers')],
    },
  },
  skipped_capabilities: [],
  generated_at: 0,
}

async function mountPanel() {
  vi.resetModules()
  vi.doMock('../../app/appSdk', () => ({ notify: () => {} }))
  vi.doMock('../../lib/api', async (orig) => {
    const real = await orig<typeof import('../../lib/api')>()
    return {
      ...real,
      api: {
        ...real.api,
        doctor: () => Promise.resolve(report),
        doctorRemediation: () => Promise.resolve({ score: 90, target_score: 90, deficits: [], plan: [], recent_runs: [] }),
        doctorFixes: () => Promise.resolve({ fixes: [] }),
        doctorSimulateSurfacing: () => Promise.resolve({ candidates: [] }),
        doctorSimulateAutomation: () => Promise.resolve({ steps: [] }),
        triggers: () => Promise.resolve({ triggers: [] }),
      },
    }
  })
  const mod = await import('./DoctorPanel')
  await act(async () => {
    render(<mod.DoctorPanel />)
    await new Promise((res) => setTimeout(res, 0))
  })
  return mod
}

/** Whether an element draws the line under itself. */
const linedBelow = (el: Element | null) => !!el && /(^|\s)border-b(\s|$)/.test(el.className)

describe('a Doctor card', () => {
  it('is a section headed by its name, one level under the panel’s probes', async () => {
    await mountPanel()
    const probes = screen.getByRole('heading', { level: 2, name: 'Subsystem probes' })
    expect(probes).toBeInTheDocument()
    for (const name of ['Speech', 'Serving fs']) {
      const heading = screen.getByRole('heading', { level: 3, name })
      const card = screen.getByRole('region', { name })
      expect(card, `${name}'s card is named by its heading`).toContainElement(heading)
    }
  })

  it('lists its checks, so a row with no evidence ends before the next card starts', async () => {
    await mountPanel()
    const speech = screen.getByRole('region', { name: 'Speech' })
    const rows = within(within(speech).getByRole('list')).getAllByRole('listitem')
    expect(rows.map((r) => r.textContent)).toEqual(['Speech modelSpeech model is fine'])
    const serving = screen.getByRole('region', { name: 'Serving fs' })
    expect(within(within(serving).getByRole('list')).getAllByRole('listitem')).toHaveLength(2)
    expect(within(speech).queryByText('Lock leftovers'), 'a card holds only its own checks').toBeNull()
  })

  it('names its Investigate button for the card it asks about, one name per card', async () => {
    await mountPanel()
    const speech = screen.getByRole('region', { name: 'Speech' })
    const serving = screen.getByRole('region', { name: 'Serving fs' })
    expect(within(speech).getByRole('button', { name: 'Investigate Speech in chat' })).toBeInTheDocument()
    expect(within(serving).getByRole('button', { name: 'Investigate Serving fs in chat' })).toBeInTheDocument()
    const names = screen.getAllByRole('button', { name: /^Investigate .* in chat$/ }).map((b) => b.getAttribute('aria-label'))
    expect(new Set(names).size, 'two cards share a button name').toBe(names.length)
    expect(screen.queryAllByRole('button', { name: 'Investigate in chat' })).toHaveLength(0)
  })

  it('draws the line between its checks on every item but the last, and its rows draw none of their own', async () => {
    const { ProbeRow } = await mountPanel()
    const serving = screen.getByRole('region', { name: 'Serving fs' })
    const items = within(within(serving).getByRole('list')).getAllByRole('listitem')
    expect(items.map(linedBelow), 'a line under the first check, none under the last').toEqual([true, false])
    expect(items[0].className).toContain('pb-1.5')
    for (const item of items) expect(linedBelow(item.firstElementChild), 'a row inside an item draws no line').toBe(false)
    const speech = screen.getByRole('region', { name: 'Speech' })
    expect(within(within(speech).getByRole('list')).getAllByRole('listitem').map(linedBelow), 'a lone check has none').toEqual([false])
    // Among sibling rows (Memory › Health's), a row still draws its own line, and the last none.
    const { container } = render(<div>{[probe('a.one', 'One'), probe('a.two', 'Two')].map((p) => <ProbeRow key={p.id} probe={p} onFixed={() => {}} />)}</div>)
    const rows = [...container.firstElementChild!.children]
    expect(rows.map((r) => r.className.includes('border-b') && r.className.includes('last:border-0'))).toEqual([true, true])
  })
})
