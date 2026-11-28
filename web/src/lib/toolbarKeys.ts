import { useState, type KeyboardEvent } from 'react'

/** A pick-one group of pressed-state buttons (`<dimension>: <value>` plus `aria-pressed`, the idiom
 *  `pages/settings/exclusiveChoiceNamed.test.tsx` holds the family to) as ONE Tab stop: the APG
 *  toolbar pattern. Tab reaches the group once; Left/Right (and Home/End) move focus between its
 *  buttons, skipping a disabled one, and never change the value; Enter or Space presses the
 *  focused button, as on any button.
 *
 *  Each option used to be its own Tab stop, so a settings page with a group per row took a keyboard
 *  user a press per option to get past: the UI matrix's Tab walk ran out at its 60-press cap on
 *  `#/settings/notifications` (four delivery pills a rule) and `#/settings/design`.
 *
 *  Bind `toolbarKeys` to the `role="toolbar"` element; it resolves the buttons from the DOM, in
 *  order, so it needs no list of its own. Movement is MANUAL: focus moves, the value does not, as
 *  the APG's toolbar keeps it (a radio group's arrows select; these are buttons). */
export function toolbarKeys(e: KeyboardEvent<HTMLElement>): void {
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(e.key)) return
  const items = [...e.currentTarget.querySelectorAll<HTMLElement>('button')]
    .filter((b) => !b.hasAttribute('disabled') && b.getAttribute('aria-disabled') !== 'true')
  const at = items.indexOf(document.activeElement as HTMLElement)
  if (!items.length || at < 0) return
  e.preventDefault()
  const next = e.key === 'Home' ? 0
    : e.key === 'End' ? items.length - 1
    : e.key === 'ArrowRight' ? (at + 1) % items.length
    : (at - 1 + items.length) % items.length
  items[next].focus()
}

/** The group's one Tab stop: the option focus last rested on, else the pressed one, else the
 *  first that can be pressed. So Tab lands on what is set, and comes back to where the user left. */
export function useToolbarStop<K>(keys: readonly K[], pressed: K | undefined, isDisabled: (k: K) => boolean = () => false) {
  const [rested, setRested] = useState<K | null>(null)
  const live = keys.filter((k) => !isDisabled(k))
  const stop = rested !== null && live.includes(rested) ? rested
    : pressed !== undefined && live.includes(pressed) ? pressed
    : live[0]
  return {
    tabIndexFor: (k: K): 0 | -1 => (k === stop ? 0 : -1),
    onFocusOf: (k: K) => () => setRested(k),
  }
}
