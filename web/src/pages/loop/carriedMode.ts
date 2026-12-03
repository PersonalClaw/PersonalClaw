// The Mode of a loop being edited, carried from its page to the composer this tab opens next.
// It lives in this tab's own storage, under a name only this tab made, so a link anyone can write
// names no Mode: the composer opens Attended unless this tab carried one (`LoopSection`). It holds
// no server data: what it keeps is the owner's pick, not a copy of a loop.

const CARRY_PREFIX = 'pc.loop-edit-mode:'

/** Keep *attended*, the Mode of a loop being edited, for the composer this tab opens next, under
 *  a name of its own; the name goes in the composer's address. */
export function carryMode(attended: boolean): string {
  const name = typeof crypto !== 'undefined' && 'randomUUID' in crypto
    ? crypto.randomUUID()
    : `${Date.now().toString(36)}${Math.random().toString(36).slice(2)}`
  try { sessionStorage.setItem(CARRY_PREFIX + name, attended ? 'attended' : 'unattended') } catch { /* no storage: it opens Attended */ }
  return name
}

/** The Mode this tab kept under *name* for the composer (`carryMode`), or `null` when it kept
 *  none: a name from anywhere else, or a tab without storage. */
export function carriedMode(name: string | undefined): boolean | null {
  if (!name) return null
  try {
    const kept = sessionStorage.getItem(CARRY_PREFIX + name)
    return kept === 'attended' ? true : kept === 'unattended' ? false : null
  } catch { return null }
}
