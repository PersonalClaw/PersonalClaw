import { useCallback, useRef, useState } from 'react'
import { api } from '../../../lib/api'

/** Bring in helpers, as the chat's gear shows it: whether its agent may start helpers on its own. */
export interface HelpersSwitch {
  /** What the chat holds: on unless she turned it off. */
  on: boolean
  /** The server's sentence for the latest pick it refused, until the next pick. */
  refused: string
  onToggle: (on: boolean) => void
}

/** The open chat's Bring in helpers switch (`bring_in_helpers` on the gateway).
 *
 *  It shows only what the gateway holds: a pick is shown at once, and one the gateway refuses goes
 *  back to what it holds and says why. A pick before the chat exists is held and written once it is
 *  created (`persistOnCreate`), as Chat preferences' picks are. A detail that says nothing (an older
 *  gateway) is on. */
export function useHelpersSwitch(currentSession: () => string | null) {
  const [on, setOn] = useState(true)
  const [refused, setRefused] = useState('')
  /** What the gateway last said the chat holds: what a refused pick goes back to. */
  const confirmed = useRef(true)
  /** A pick made before the chat exists, written once it is created. */
  const held = useRef<boolean | null>(null)
  const latest = useRef(0)

  const write = useCallback(async (session: string, next: boolean, pick: number) => {
    try {
      const r = await api.setSessionHelpers(session, next)
      if (pick !== latest.current) return
      confirmed.current = r.helpers
      setOn(r.helpers)
    } catch (e) {
      if (pick !== latest.current) return
      setOn(confirmed.current)
      setRefused(String((e as Error)?.message || e))
    }
  }, [])

  const onToggle = useCallback((next: boolean) => {
    const pick = ++latest.current
    setRefused('')
    setOn(next)
    const session = currentSession()
    if (!session) { held.current = next; return }
    void write(session, next, pick)
  }, [currentSession, write])

  /** Adopt what a session detail carries, on every open. */
  const restore = useCallback((d: { helpers?: boolean }) => {
    const next = d.helpers !== false
    confirmed.current = next
    held.current = null
    setOn(next)
  }, [])

  /** Write a pick made before the chat existed onto the chat just created. Nothing is written for
   *  on, which every chat already is. */
  const persistOnCreate = useCallback(async (session: string) => {
    const next = held.current
    held.current = null
    if (next === null || next) return
    await write(session, next, latest.current)
  }, [write])

  const helpers: HelpersSwitch = { on, refused, onToggle }
  return { helpers, restore, persistOnCreate }
}
