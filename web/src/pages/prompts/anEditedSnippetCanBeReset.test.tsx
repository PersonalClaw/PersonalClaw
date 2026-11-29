import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { api, type PromptSnippet } from '../../lib/api'

// ── A bundled snippet the owner edited says so, and Reset puts the shipped words back ────────────
//
// The task modes' words became snippets in the Prompts library, beside the safety rules, and every
// snippet PersonalClaw ships can be edited. Nothing said which of them no longer read as shipped, and
// there was no way back to the shipped words short of retyping them. The gateway now says, for each
// snippet, whether it ships it (`bundled`) and whether the copy here differs (`edited`); the detail
// shows "Edited" with a Reset, which asks first, then writes the shipped words back. A snippet of the
// owner's own, and a bundled one as shipped, show neither.

const confirm = vi.fn(async () => true)
vi.mock('../../ui/dialog', async (orig) => {
  const real = await orig<typeof import('../../ui/dialog')>()
  return { ...real, confirmDestructive: (...a: unknown[]) => confirm(...(a as [])) }
})

const { SnippetDetail, EDITED_RESET_BODY, EDITED_TITLE } = await import('./SnippetDetail')

const edited: PromptSnippet = {
  name: 'task-mode-ask', source: 'user', bundled: true, edited: true,
  content: '## Task mode: Ask\nShort answers only.', revision: 'r1',
}
const asShipped: PromptSnippet = { ...edited, edited: false, content: '## Task mode: Ask\nYou are in ASK mode…', revision: 'r2' }
const owners: PromptSnippet = { name: 'house-rules', source: 'user', bundled: false, edited: false, content: 'Metric.', revision: 'r3' }

const settle = () => act(() => new Promise((r) => setTimeout(r, 30)))

beforeEach(() => { sessionStorage.clear(); confirm.mockClear(); confirm.mockResolvedValue(true) })
afterEach(() => vi.restoreAllMocks())

function open(snippet: PromptSnippet, onSaved = vi.fn()) {
  render(<SnippetDetail snippet={snippet} editing={false} onEditingChange={() => {}} onSaved={onSaved} onDeleted={() => {}} />)
  return onSaved
}

describe('an edited bundled snippet', () => {
  it('is marked Edited, with what that means in its name and title', () => {
    open(edited)
    const mark = screen.getByTitle(EDITED_TITLE)
    expect(mark.textContent).toBe(`Edited: ${EDITED_TITLE}`)
    expect(screen.getByRole('button', { name: /Reset/ })).toBeInTheDocument()
  })

  it('Reset asks first, then writes the shipped words back and reads the snippet again', async () => {
    const reset = vi.spyOn(api, 'resetSnippet').mockResolvedValue({ ok: true, snippet: asShipped, revision: 'r2' })
    vi.spyOn(api, 'snippet').mockResolvedValue(asShipped)
    const onSaved = open(edited)
    fireEvent.click(screen.getByRole('button', { name: /Reset/ }))
    await waitFor(() => expect(reset).toHaveBeenCalledWith('task-mode-ask'))
    expect(confirm).toHaveBeenCalledWith('Reset task-mode-ask?', EDITED_RESET_BODY, { confirmLabel: 'Reset' })
    expect(onSaved).toHaveBeenCalledWith('task-mode-ask')
  })

  it('a Reset the owner declines changes nothing', async () => {
    confirm.mockResolvedValue(false)
    const reset = vi.spyOn(api, 'resetSnippet').mockResolvedValue({ ok: true, snippet: asShipped, revision: 'r2' })
    open(edited)
    fireEvent.click(screen.getByRole('button', { name: /Reset/ }))
    await settle()
    expect(reset).not.toHaveBeenCalled()
  })
})

describe('a snippet as shipped, and one of the owner’s own', () => {
  it.each([['as shipped', asShipped], ["the owner's own", owners]])('%s has no mark and no Reset', (_label, snippet) => {
    open(snippet as PromptSnippet)
    expect(screen.queryByTitle(EDITED_TITLE)).toBeNull()
    expect(screen.queryByRole('button', { name: /Reset/ })).toBeNull()
    expect(screen.getByRole('button', { name: /^Edit$/ })).toBeInTheDocument()
  })
})
