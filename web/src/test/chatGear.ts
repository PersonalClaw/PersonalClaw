import { fireEvent, screen, within } from '@testing-library/react'
import { describedBy } from './describedBy'

// ── The chat's gear, for tests ────────────────────────────────────────────────────────────────────
//
// The task mode and the Execution Boundary sit in the chat's gear at the composer's right edge
// (`pages/chat/composer/ChatPreferences.ChatPreferencesMenu`, the owner's pick A, 2026-11-27). Its
// description says what the chat is on at all times ("Mode: Plan · Permission: YOLO · Memory:
// Persistent"); its menus change it.

/** The chat's gear. */
export const gear = () => screen.getByRole('button', { name: 'Chat preferences' })

/** What the gear says the chat is on, read from its description. */
export function onGear(): { mode: string; permission: string; memory: string } {
  const said = describedBy(gear())
  const part = (term: string) => new RegExp(`${term}: (.+?)(?: · |\\.)`).exec(said)?.[1] ?? ''
  return { mode: part('Mode'), permission: part('Permission'), memory: part('Memory') }
}

/** The gear's `name` menu, the gear opened first if it is shut. */
export async function gearMenu(name: 'Task mode' | 'Execution boundary'): Promise<HTMLElement> {
  if (gear().getAttribute('aria-expanded') !== 'true') fireEvent.click(gear())
  return screen.findByRole('menu', { name })
}

/** Chooses `row` in the gear's `menu`, which closes the gear. */
export async function chooseInGear(menu: 'Task mode' | 'Execution boundary', row: string | RegExp): Promise<void> {
  fireEvent.click(within(await gearMenu(menu)).getByRole('menuitemradio', { name: row }))
}
