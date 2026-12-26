/** What a widget pinned on Home keeps: read from the gateway before it is drawn, and saved as it
 *  changes. The widget's frame says what changed (`ui/widget/keptValues.ts`); the gateway joins it
 *  into the tile's record, name by name.
 *
 *  A save carries only the names the gateway is not known to have, and one is under way at a time.
 *  So a save that was lost is carried by the next one, and none that is late can undo a newer: the
 *  gateway passes over a number this page has already gone past.
 *
 *  The frame shows every change at once, saved or not. So the tile says when the last ones are not
 *  saved, and goes on saying it until a save goes through. */
import { useEffect, useRef, useState } from 'react'
import { api, type DashboardTile } from '../../lib/api'
import { reportActionFailure } from '../../app/reportingWrite'
import { readableErrText } from '../../lib/errText'
import { newMessageId } from '../../lib/messageIds'
import { pairFetch } from '../../lib/pair'
import { fitsInTile, joinKept, KEPT_MOST, type KeptChanges } from '../../ui/widget/keptValues'

type Values = Record<string, string>
type Save = Parameters<typeof api.keepInTile>[1]
const VIEW = 'overview'

/** After a save, the next waits this long: a word typed is a few saves, not one a letter. */
export const GAP_MS = 500
/** A request with no answer after this long has failed: a gateway that is gone can leave it open. */
export const ANSWER_MS = 10_000
/** A failed save is tried again after this long. One the gateway refused is not: only another
 *  change can make it fit. */
export const RETRY_MS = 10_000
/** Each save made while nobody touches the page doubles the wait, up to this: a widget can store in
 *  a loop, and each save writes the gateway's whole file of views. */
export const SLOW_GAP_MS = 10_000

/** A click or a key in the last seconds, in the page or in a frame of it. Yes where the browser
 *  can't say. */
const touched = () => (navigator as { userActivation?: { isActive: boolean } }).userActivation?.isActive ?? true
/** The gateway's own name for why it said no, or '' for a failure without one. */
export const codeOf = (e: unknown) => (e as { code?: string } | null)?.code ?? ''
/** The gateway's answers that the same save would get again. Every other failure can pass: a
 *  restart, a sign-in that ran out, a store that is busy. */
const REFUSALS = ['tile_keeps_too_much', 'tile_is_a_proposal', 'tile_not_found', 'tile_changes_invalid']
const refused = (e: unknown) => REFUSALS.includes(codeOf(e))

const NOT_SAVED = "The last changes here aren't saved"
const TOO_MUCH = `${NOT_SAVED}: A widget keeps at most ${KEPT_MOST.names} values and ${KEPT_MOST.bytes / 1024} KB.`

/** The tile's line while its last changes are not saved. */
function notSaved(e: unknown): string {
  if (!refused(e)) return `${NOT_SAVED}. Trying again.`
  const why = readableErrText(e)
  return why ? `${NOT_SAVED}: ${why}` : `${NOT_SAVED}.`
}

/** *answer*, or its failure once *ms* have passed without one. */
function within<T>(ms: number, answer: Promise<T>): Promise<T> {
  let timer = 0
  const late = new Promise<never>((_done, fail) => { timer = window.setTimeout(() => fail(new Error('')), ms) })
  return Promise.race([answer, late]).finally(() => window.clearTimeout(timer))
}

/** The save of a page that may be going: the browser finishes it without the page, which `api`'s
 *  own requests end with. */
async function saveOnLeaving(view: string, body: Save): Promise<void> {
  const answer = await pairFetch(`/api/dashboard/widget-state/${view}`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json', 'X-Session-Key': 'dashboard:ui' },
    body: JSON.stringify(body), keepalive: true,
  })
  if (!answer.ok) throw new Error('')
}

export interface TileKeeper {
  /** Read what the tile keeps. A change made meanwhile, or not saved yet, is joined in. */
  load: () => Promise<void>
  /** What the widget keeps at this moment. */
  now: () => Values
  change: (changes: KeptChanges) => void
  /** The page may be going: save what waits at once, in a way that outlives it. */
  leave: () => void
  /** Give what waits its turn, and wait for the answer. */
  settle: () => Promise<void>
  /** Whether the gateway is known to have every change. */
  saved: () => boolean
  /** The tile is off the page: save what waits, once, and then nothing more. */
  close: () => void
  /** The tile is off Home: save nothing more and say nothing more. */
  drop: () => void
}

/** *tell* takes the tile's line, or null for none. *missing* hears that the gateway has no such
 *  tile: another client took it off. */
export function tileKeeper(ref: string, title: string, tell: (line: string | null) => void, missing: () => void): TileKeeper {
  // Its own for each time the tile is drawn: the gateway counts the saves of each.
  const page = newMessageId()
  const failed = reportActionFailure(`save what you changed in “${title}”`)
  let kept: Values = {}
  let waiting: KeptChanges = {}
  // What the read under way may not hold: its answer can be older than a save it crossed.
  let sinceRead: KeptChanges = {}
  // Names whose text is too much for the tile. They are not sent, so the others still are.
  const over = new Set<string>()
  let failure: string | null = null
  let number = 0
  let under = 0
  let last: Promise<void> = Promise.resolve()
  let timer: number | undefined
  let gap = GAP_MS
  // The gateway refused all that waits: only another change can make it fit.
  let stuck = false
  let open = true
  let dropped = false
  // What was sent on leaving: hiding the page and ending it are two events for one leave.
  let leftWith: KeptChanges | null = null

  let told: string | null = null

  const say = () => {
    const line = over.size ? TOO_MUCH : failure
    if (open && line !== told) { told = line; tell(line) }
  }
  const later = (ms: number) => {
    window.clearTimeout(timer)
    timer = window.setTimeout(() => { timer = undefined; if (!stuck) save(api.keepInTile) }, ms)
  }

  function save(send: (view: string, body: Save) => Promise<unknown>): void {
    const sent = { ...waiting }
    if (!Object.keys(sent).length) return
    window.clearTimeout(timer)
    timer = undefined
    under += 1
    number += 1
    const mine = number
    if (!touched()) gap = Math.min(gap * 2, SLOW_GAP_MS)
    let again = gap
    last = within(ANSWER_MS, send(VIEW, { ref, changes: sent, page, number })).then(() => {
      // A name that changed again since it was sent still waits.
      waiting = Object.fromEntries(Object.entries(waiting).filter(([n, v]) => !(n in sent) || sent[n] !== v))
      failure = null
      say()
    }).catch((e: unknown) => {
      leftWith = null
      if (refused(e)) stuck = Object.entries(waiting).every(([n, v]) => sent[n] === v)
      else again = RETRY_MS
      // A newer save carries what this one did, so that one's answer is the one to tell.
      if (dropped || mine !== number) return
      failure = notSaved(e)
      // With the tile gone from the page its line is too: the notice says it.
      if (open) say(); else failed(e)
      if (codeOf(e) === 'tile_not_found') missing()
    }).finally(() => {
      under -= 1
      if (open) later(again)
    })
  }
  const leave = () => {
    if (stuck || leftWith === waiting) return
    leftWith = waiting
    save(saveOnLeaving)
  }

  return {
    load: async () => {
      sinceRead = { ...waiting }
      try {
        kept = joinKept(await within(ANSWER_MS, api.tileKept(VIEW, ref)), sinceRead)
      } catch (e) {
        if (codeOf(e) === 'tile_not_found') missing()
        throw e
      }
      // The frame is drawn again from this, without the text that was too much.
      over.clear()
      say()
    },
    now: () => kept,
    change: (changes) => {
      const taken: KeptChanges = {}
      // The names that go first: the frame drops old ones to make room for a new one.
      const inOrder = Object.entries(changes).sort(([, a], [, b]) => Number(a !== null) - Number(b !== null))
      for (const [name, value] of inOrder) {
        const joined = joinKept(kept, { [name]: value })
        over.delete(name)
        if (value === null || fitsInTile(joined)) { kept = joined; taken[name] = value }
        else if (over.size < KEPT_MOST.names) over.add(name)
      }
      say()
      if (!Object.keys(taken).length) return
      waiting = { ...waiting, ...taken }
      sinceRead = { ...sinceRead, ...taken }
      stuck = false
      // The person is back: their change doesn't sit out the wait of a widget left to itself.
      if (touched() && gap > GAP_MS) { gap = GAP_MS; if (timer !== undefined) later(gap) }
      if (open && !under && timer === undefined) save(api.keepInTile)
    },
    leave,
    settle: async () => {
      if (!stuck) save(api.keepInTile)
      await last
    },
    saved: () => !over.size && !Object.keys(waiting).length,
    close: () => { open = false; window.clearTimeout(timer); leave() },
    drop: () => { open = false; dropped = true; waiting = {}; window.clearTimeout(timer) },
  }
}

/** What the tile's widget keeps, for its frame (null while it is read, `failed` when it could not
 *  be), and the line for changes that are not saved. *asked* goes up when the person asks the tile
 *  for a fresh read. *keeper* is where the tile finds the one in use, for its removal. *missing*
 *  hears that the tile is on Home no more. */
export function useTileKept(tile: DashboardTile, title: string, asked: number, keeper: { current: TileKeeper | null }, missing: () => void) {
  const [kept, setKept] = useState<{ now: TileKeeper['now']; onKeep: TileKeeper['change'] } | 'failed' | null>(null)
  const [unsaved, setUnsaved] = useState<string | null>(null)
  const latest = useRef({ title, missing })
  latest.current = { title, missing }
  useEffect(() => {
    const mine = tileKeeper(tile.ref, latest.current.title, setUnsaved, () => latest.current.missing())
    keeper.current = mine
    const onHidden = () => { if (document.visibilityState === 'hidden') mine.leave() }
    document.addEventListener('visibilitychange', onHidden)
    window.addEventListener('pagehide', mine.leave)
    return () => {
      document.removeEventListener('visibilitychange', onHidden)
      window.removeEventListener('pagehide', mine.leave)
      mine.close()
      if (keeper.current === mine) keeper.current = null
    }
  }, [tile.ref, keeper])
  useEffect(() => {
    const mine = keeper.current
    let current = true
    mine?.load().then(
      // A new object each time: the frame is drawn again from what was read.
      () => { if (current) setKept({ now: mine.now, onKeep: mine.change }) },
      // What is on the page already is the newest there is here: keep it.
      () => { if (current) setKept((had) => had ?? 'failed') },
    )
    return () => { current = false }
  }, [tile.ref, asked, keeper])
  return { kept, unsaved }
}
