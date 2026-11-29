import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import type { AvailableModel } from '../../lib/api'
import { TRAINS_LABEL, privateChatRefusal, trainingSentence } from '../../lib/modelTraining'
import type { ComposerData } from '../../ui/composer/types'
import { modelChips } from './ModelsPanel'
import { TrainingChip } from './TrainingChip'

// A model whose vendor may train on what the owner sends carries a "May train on what you send"
// chip in Settings › Models and the composer's picker, and every model's detail says what is known:
// it runs on this computer, its app says its vendor does or does not train, or its app does not
// say. The fact comes from the gateway's one reader (`trains_on_inputs` on each model row). A
// private chat's picker offers such a model disabled, keeping its tab stop, with the sentence the
// gateway refuses its turn with.

vi.mock('../../lib/api', async (orig) => {
  const real = await orig<typeof import('../../lib/api')>()
  return {
    ...real,
    api: new Proxy(real.api, {
      get: (target, key) => (key === 'dashboardConfig'
        ? () => Promise.resolve({ send_on_enter: true })
        : (target as Record<string | symbol, unknown>)[key]),
    }),
  }
})

const { AgentModelPill } = await import('../../ui/composer/controls')

const row = (over: Partial<AvailableModel>): AvailableModel => ({
  id: 'acme-large', name: 'acme-large', capabilities: ['chat'], provider: 'acme-cloud', ...over,
} as AvailableModel)

describe('what is known of a model', () => {
  it('says each of the four answers in its own words', () => {
    expect(trainingSentence(row({ trains_on_inputs: false, trains_on_inputs_source: 'this_machine' }), 'desk'))
      .toBe('Runs on this computer: nothing you send leaves it.')
    expect(trainingSentence(row({ trains_on_inputs: true, trains_on_inputs_source: 'app' }), 'acme-cloud'))
      .toBe('acme-cloud says its vendor may train on prompts and answers sent to this model.')
    expect(trainingSentence(row({ trains_on_inputs: false, trains_on_inputs_source: 'app' }), 'acme-cloud'))
      .toBe('acme-cloud says its vendor does not train on what you send.')
    expect(trainingSentence(row({ trains_on_inputs: null, trains_on_inputs_source: '' }), 'acme-cloud'))
      .toBe('acme-cloud does not say whether its vendor trains on what you send.')
    // A row from a gateway that sends no fact at all reads as not declared, never as "no".
    expect(trainingSentence(row({}), 'acme-cloud')).toBe('acme-cloud does not say whether its vendor trains on what you send.')
  })

  it('draws the chip only on a model that may be trained on, with what is known as its name', () => {
    const trains = row({ trains_on_inputs: true, trains_on_inputs_source: 'app' })
    const { rerender } = render(<TrainingChip model={trains} app="acme-cloud" />)
    const chip = screen.getByRole('img', { name: /^May train on what you send — / })
    expect(chip.textContent).toBe(TRAINS_LABEL)
    expect(chip.getAttribute('title')).toBe('acme-cloud says its vendor may train on prompts and answers sent to this model.')
    for (const other of [
      row({ trains_on_inputs: false, trains_on_inputs_source: 'app' }),
      row({ trains_on_inputs: false, trains_on_inputs_source: 'this_machine' }),
      row({ trains_on_inputs: null }),
      row({}),
    ]) {
      rerender(<TrainingChip model={other} app="acme-cloud" />)
      expect(screen.queryByRole('img', { name: /^May train/ })).toBeNull()
    }
  })

  it('counts the chip among a Settings › Models row\'s chips', () => {
    expect(modelChips(row({ trains_on_inputs: true }))).toEqual(['trains'])
    expect(modelChips(row({ trains_on_inputs: false }))).toEqual([])
    expect(modelChips(row({ trains_on_inputs: null }))).toEqual([])
  })
})

const DATA = {
  agents: [{ name: 'PersonalClaw' }],
  providers: [],
  models: [
    { name: 'acme-cloud:acme-large', model_name: 'acme-large', provider: 'acme-cloud', description: '', trains_on_inputs: true, trains_on_inputs_source: 'app' },
    { name: 'quiet:quiet-1', model_name: 'quiet-1', provider: 'quiet', description: '', trains_on_inputs: null, trains_on_inputs_source: '' },
  ],
  discovered: {},
} as unknown as ComposerData

function picker(privateMode?: string) {
  const onSelect = vi.fn()
  render(<AgentModelPill data={DATA} agent="PersonalClaw" model="Auto" effort={'' as never} onSelect={onSelect}
    parts={{ agent: false, model: true, effort: false }} privateMode={privateMode} />)
  fireEvent.click(screen.getByRole('button', { name: /^Model: / }))
  const trains = screen.getByRole('menuitemradio', { name: /acme-large/ })
  const quiet = screen.getByRole('menuitemradio', { name: /quiet-1/ })
  return { onSelect, trains, quiet }
}

describe("the composer's model picker", () => {
  it('says a model may be trained on, and lets an ordinary chat pick it', () => {
    const { onSelect, trains, quiet } = picker()
    expect(trains.textContent).toContain(TRAINS_LABEL)
    expect(quiet.textContent).not.toContain(TRAINS_LABEL)
    expect(trains.getAttribute('aria-disabled')).toBeNull()
    fireEvent.click(trains)
    expect(onSelect).toHaveBeenCalledWith(expect.objectContaining({ model: 'acme-cloud:acme-large' }))
  })

  it.each(['Incognito', 'Temporary'])('offers it disabled in a %s chat, keeping its tab stop, saying why', (mode) => {
    const { onSelect, trains, quiet } = picker(mode)
    expect(trains.getAttribute('aria-disabled')).toBe('true')
    expect(trains.hasAttribute('disabled')).toBe(false)
    expect(trains.getAttribute('tabindex')).not.toBeNull()
    expect(trains.getAttribute('title')).toBe(privateChatRefusal(mode, 'acme-large'))
    expect(trains.getAttribute('title')).toBe(
      `This chat is ${mode}, and acme-large is offered on terms that let its vendor train on what you send. Pick another model for this chat.`)
    fireEvent.click(trains)
    expect(onSelect).not.toHaveBeenCalled()
    // Any other model stays a pick.
    expect(quiet.getAttribute('aria-disabled')).toBeNull()
    fireEvent.click(quiet)
    expect(onSelect).toHaveBeenCalledWith(expect.objectContaining({ model: 'quiet:quiet-1' }))
  })
})
