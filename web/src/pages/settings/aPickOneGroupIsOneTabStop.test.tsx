// @tier quick
/** A pick-one group of pressed-state buttons is ONE Tab stop, the APG toolbar pattern. Each option
 *  was its own Tab stop, so on `#/settings/notifications` (four delivery pills a rule) and
 *  `#/settings/design` a keyboard user pressed Tab once per option to get past a row, and the UI
 *  matrix's walk ran out at its 60-press cap. Now Tab lands on the pressed option, the arrows move
 *  between the options without changing the value, and Enter or Space presses one. The names and
 *  pressed state are the family's (`exclusiveChoiceNamed.test.tsx`), unchanged. */
import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { SegPills } from './settingsUI'
import { SelectControl } from '../../ui/TokenControls'
import { TOKENS, type SelectToken } from '../../design/tokenRegistry'

const setSelect = vi.fn()
vi.mock('../../app/appearance', () => ({
  useAppearance: () => ({ selectValue: () => 'square', setSelect, resetToken: () => {} }),
}))

const OPTIONS = [
  { key: 'all', label: 'All' },
  { key: 'mine', label: 'Mine' },
  { key: 'old', label: 'Old', disabled: true },
  { key: 'none', label: 'None' },
]
const pills = (onChange = vi.fn()) => {
  render(<SegPills ariaLabel="Delivery mode" value="mine" onChange={onChange} options={OPTIONS} />)
  return onChange
}
const option = (label: string) => screen.getByRole('button', { name: `Delivery mode: ${label}` })
const stops = () => screen.getAllByRole('button').filter((b) => b.tabIndex === 0)

describe('a pick-one group of pills', () => {
  it('is one Tab stop, a toolbar named by its dimension, and the stop starts on the pressed option', () => {
    pills()
    expect(screen.getByRole('toolbar', { name: 'Delivery mode' })).toBeTruthy()
    expect(stops()).toEqual([option('Mine')])
  })

  it('moves focus with Left, Right, Home and End, skipping a disabled option, and never changes the value', async () => {
    const onChange = pills()
    const user = userEvent.setup()
    option('Mine').focus()
    await user.keyboard('{ArrowRight}')
    expect(document.activeElement, 'Right skips the disabled option').toBe(option('None'))
    await user.keyboard('{ArrowRight}')
    expect(document.activeElement, 'and wraps').toBe(option('All'))
    await user.keyboard('{ArrowLeft}')
    expect(document.activeElement).toBe(option('None'))
    await user.keyboard('{Home}')
    expect(document.activeElement).toBe(option('All'))
    await user.keyboard('{End}')
    expect(document.activeElement).toBe(option('None'))
    expect(onChange, 'moving focus picks nothing').not.toHaveBeenCalled()
    // The stop follows focus, so Tab comes back to where the user left.
    expect(stops()).toEqual([option('None')])
  })

  it('presses the focused option with Enter or Space', async () => {
    const onChange = pills()
    const user = userEvent.setup()
    option('Mine').focus()
    await user.keyboard('{End}{Enter}')
    expect(onChange).toHaveBeenLastCalledWith('none')
    await user.keyboard('{Home} ')
    expect(onChange).toHaveBeenLastCalledWith('all')
  })

  it("is one Tab stop on the design panel's option rows too", async () => {
    const shape = TOKENS.find((t): t is SelectToken => t.kind === 'select' && t.varName === '--dot-shape')!
    render(<SelectControl token={shape} />)
    expect(screen.getByRole('toolbar', { name: shape.label })).toBeTruthy()
    const square = screen.getByRole('button', { name: `${shape.label}: square` })
    expect(screen.getAllByRole('button', { name: new RegExp(`^${shape.label}: `) }).filter((b) => b.tabIndex === 0)).toEqual([square])
    const user = userEvent.setup()
    square.focus()
    await user.keyboard('{ArrowRight}')
    expect(document.activeElement).not.toBe(square)
    expect(setSelect, 'moving focus picks nothing').not.toHaveBeenCalled()
  })
})
