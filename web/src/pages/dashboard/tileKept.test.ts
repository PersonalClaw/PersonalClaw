// @tier quick
/** Saving what a pinned widget keeps: no change is lost on the way to the gateway, and none that is
 *  not saved looks saved. The keeper is driven alone, with a gateway that answers as each case
 *  needs; the tile that uses it is in PinnedTiles.test.tsx.
 *
 *  closest: PinnedTiles.test.tsx; not extended with these because each is about the order and the
 *  time of saves, which a rendered tile would only blur. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const said = vi.hoisted(() => [] as string[])
const gateway = vi.hoisted(() => ({ tileKept: vi.fn(), keepInTile: vi.fn() }))
/** The page's own fetch: how a save is sent that has to outlive the page. */
const pairFetch = vi.hoisted(() => vi.fn())
vi.mock('../../app/appSdk', () => ({ notify: (message: string) => { said.push(message) } }))
vi.mock('../../lib/api', () => ({ api: gateway }))
vi.mock('../../lib/pair', () => ({ pairFetch }))
const { ANSWER_MS, GAP_MS, RETRY_MS, SLOW_GAP_MS, tileKeeper } = await import('./tileKept')

const REF = 'artifact:clock'
const TOO_MUCH = 'A widget keeps at most 64 values and 32 KB.'
const NOT_SAVED = `The last changes here aren't saved: ${TOO_MUCH}`
const AGAIN = "The last changes here aren't saved. Trying again."
/** The tile's line each time it changed: null for none. */
const lines: (string | null)[] = []
const missing = vi.fn()
const keeper = () => tileKeeper(REF, 'Clock', (line) => { lines.push(line) }, missing)
/** The saves the gateway got: what changed, and the number it came with. */
const saves = () => gateway.keepInTile.mock.calls.map(([, body]) => [body.changes, body.number])
/** The same for those sent on leaving. */
const partings = () => pairFetch.mock.calls.map(([, init]) => JSON.parse(init.body)).map((body) => [body.changes, body.number])
const pass = (ms: number) => vi.advanceTimersByTimeAsync(ms)
const noAnswer = () => Promise.reject(new TypeError('Failed to fetch'))
const refusal = (status: number, code: string, message = TOO_MUCH) => Object.assign(new Error(message), { status, code })
const tooMuch = () => refusal(409, 'tile_keeps_too_much')

beforeEach(() => {
  vi.useFakeTimers()
  said.length = 0
  lines.length = 0
  missing.mockReset()
  for (const call of Object.values(gateway)) call.mockReset().mockResolvedValue({})
  pairFetch.mockReset().mockResolvedValue({ ok: true })
})
/** Whether the person clicked or typed in the last seconds, as the browser says it. */
const touching = (isActive: boolean) => Object.defineProperty(navigator, 'userActivation', { value: { isActive }, configurable: true })
afterEach(() => {
  vi.useRealTimers()
  delete (navigator as { userActivation?: unknown }).userActivation
})

describe('saving what changed', () => {
  it('sends the first change at once, and those of the next half second together', async () => {
    const k = keeper()
    k.change({ city: 'O' })
    expect(gateway.keepInTile).toHaveBeenCalledWith('overview', { ref: REF, changes: { city: 'O' }, page: expect.any(String), number: 1 })
    await pass(0)
    k.change({ city: 'Os' })
    k.change({ city: 'Oslo', unit: null })
    expect(saves()).toHaveLength(1)
    await pass(GAP_MS)
    expect(saves().slice(1)).toEqual([[{ city: 'Oslo', unit: null }, 2]])
    await pass(ANSWER_MS + RETRY_MS)
    expect(saves(), 'nothing changed since').toHaveLength(2)
    expect(lines).toEqual([])
    expect(k.now()).toEqual({ city: 'Oslo' })
  })

  it('counts from 1 under a new id each time the tile is drawn', () => {
    keeper().change({ a: '1' })
    keeper().change({ a: '2' })
    const [first, second] = gateway.keepInTile.mock.calls.map(([, body]) => body)
    expect([first.number, second.number]).toEqual([1, 1])
    expect(first.page).not.toBe(second.page)
  })

  it('saves a change made while a save is under way, after it', async () => {
    let answer = () => {}
    gateway.keepInTile.mockReturnValueOnce(new Promise<void>((done) => { answer = done }))
    const k = keeper()
    k.change({ city: 'Oslo', unit: 'c' })
    k.change({ city: 'Bergen' })
    await pass(ANSWER_MS - 1)
    expect(saves(), 'one at a time').toHaveLength(1)
    answer()
    await pass(GAP_MS)
    expect(saves().slice(1)).toEqual([[{ city: 'Bergen' }, 2]])
  })

  it.each([
    ['saved', () => Promise.resolve({})],
    ['refused', () => Promise.reject(tooMuch())],
  ])('slows down for a widget that stores in a loop with nobody there, when each save is %s', async (_how, answer) => {
    // Each save writes the gateway's whole file of views, for as long as Home is open.
    const at: number[] = []
    gateway.keepInTile.mockImplementation(() => { at.push(Date.now()); return answer() })
    touching(false)
    const k = keeper()
    for (let i = 0; i < 300; i++) { k.change({ n: String(i) }); await pass(200) } // a minute
    const gaps = at.slice(1).map((t, i) => t - at[i])
    expect(gaps).toEqual([1000, 2000, 4000, 8000, SLOW_GAP_MS, SLOW_GAP_MS, SLOW_GAP_MS, SLOW_GAP_MS])
    // The person's own change is saved as soon as any.
    touching(true)
    k.change({ mine: 'on' })
    await pass(GAP_MS)
    expect(saves().at(-1)).toEqual([expect.objectContaining({ mine: 'on' }), 10])
  })
})

describe('leaving the page', () => {
  it('saves what waits in a request the browser finishes without the page, once for one leave', async () => {
    const k = keeper()
    k.change({ a: '1' })
    await pass(0)
    k.change({ a: '2' })
    k.leave() // hidden
    k.leave() // and then gone
    expect(pairFetch).toHaveBeenCalledTimes(1)
    const [url, init] = pairFetch.mock.calls[0]
    expect([url, init.method, init.keepalive]).toEqual(['/api/dashboard/widget-state/overview', 'PUT', true])
    expect(JSON.parse(init.body)).toEqual({ ref: REF, changes: { a: '2' }, page: gateway.keepInTile.mock.calls[0][1].page, number: 2 })
    await pass(ANSWER_MS + RETRY_MS)
    k.leave()
    expect([saves().length, partings().length], 'it was saved').toEqual([1, 1])
  })

  it.each([
    ['gets no answer', noAnswer],
    ['is turned down', () => Promise.resolve({ ok: false })],
  ])('is no loss for a page that stays, when that save %s', async (_how, answer) => {
    pairFetch.mockImplementationOnce(answer)
    const k = keeper()
    k.change({ a: '1' })
    await pass(0)
    k.change({ a: '2' })
    k.leave()
    await pass(0)
    expect(lines).toEqual([AGAIN])
    await pass(RETRY_MS)
    expect(saves().slice(1)).toEqual([[{ a: '2' }, 3]])
    expect(lines).toEqual([AGAIN, null])
  })

  it('saves what waits when the tile leaves the page, and nothing after that', async () => {
    const k = keeper()
    k.change({ a: '1' })
    await pass(0)
    k.change({ a: '2' })
    k.close()
    expect(partings()).toEqual([[{ a: '2' }, 2]])
    k.change({ a: '3' })
    await pass(ANSWER_MS + RETRY_MS)
    expect([saves().length, partings().length]).toEqual([1, 1])
    expect(said).toEqual([])
  })
})

describe('a change that is not saved does not look saved', () => {
  it('says so while the gateway is gone, tries again with what changed since, and stops once a save goes through', async () => {
    gateway.keepInTile.mockImplementationOnce(noAnswer).mockImplementationOnce(noAnswer)
    const k = keeper()
    k.change({ milk: 'on' })
    await pass(0)
    expect(lines).toEqual([AGAIN])
    k.change({ eggs: 'on' })
    await pass(RETRY_MS)
    expect(lines, 'it stands until a save goes through').toEqual([AGAIN])
    await pass(RETRY_MS)
    expect(lines).toEqual([AGAIN, null])
    expect(saves()).toEqual([[{ milk: 'on' }, 1], [{ milk: 'on', eggs: 'on' }, 2], [{ milk: 'on', eggs: 'on' }, 3]])
    expect(said, 'the line is enough while the tile is there').toEqual([])
  })

  it('counts a save that is never answered as failed', async () => {
    gateway.keepInTile.mockReturnValueOnce(new Promise(() => {}))
    keeper().change({ milk: 'on' })
    await pass(ANSWER_MS - 1)
    expect(lines).toEqual([])
    await pass(1)
    expect(lines).toEqual([AGAIN])
    await pass(RETRY_MS)
    expect(saves()).toEqual([[{ milk: 'on' }, 1], [{ milk: 'on' }, 2]])
    expect(lines).toEqual([AGAIN, null])
  })

  it('holds back only the text that is too much, by its bytes, and says so until it fits', async () => {
    const k = keeper()
    k.change({ note: 'é'.repeat(16 * 1024) }) // half as many letters as bytes
    await pass(GAP_MS)
    expect(saves()).toEqual([])
    expect(lines).toEqual([NOT_SAVED])
    k.change({ milk: 'on' })
    await pass(GAP_MS)
    expect(saves(), 'a tick beside it is saved').toEqual([[{ milk: 'on' }, 1]])
    expect(lines, 'and does not hide that the text is not').toEqual([NOT_SAVED])
    k.change({ note: 'short' })
    await pass(GAP_MS)
    expect(saves().slice(1)).toEqual([[{ note: 'short' }, 2]])
    expect(lines).toEqual([NOT_SAVED, null])
    expect(k.now()).toEqual({ milk: 'on', note: 'short' })
  })

  it('counts the names too, and takes away before it adds', async () => {
    gateway.tileKept.mockResolvedValueOnce(Object.fromEntries(Array.from({ length: 64 }, (_, i) => [`n${i}`, 'x'])))
    const k = keeper()
    await k.load()
    k.change({ more: '1' })
    expect([saves(), lines]).toEqual([[], [NOT_SAVED]])
    k.change({ more: '1', n0: null })
    expect(saves()).toEqual([[{ more: '1', n0: null }, 1]])
    expect(lines).toEqual([NOT_SAVED, null])
  })

  it.each([
    ['tile_keeps_too_much', 409], ['tile_is_a_proposal', 409], ['tile_not_found', 404], ['tile_changes_invalid', 400],
  ])('says why when the gateway answers %s, and does not repeat that save until something changes', async (code, status) => {
    gateway.keepInTile.mockRejectedValueOnce(refusal(status, code, 'the reason'))
    const k = keeper()
    k.change({ a: '1' })
    await pass(3 * RETRY_MS)
    k.leave()
    expect([saves().length, partings().length]).toEqual([1, 0])
    expect(lines).toEqual(["The last changes here aren't saved: the reason"])
    expect(missing).toHaveBeenCalledTimes(code === 'tile_not_found' ? 1 : 0)
    k.change({ a: '2' })
    await pass(GAP_MS)
    expect(saves().at(-1)).toEqual([{ a: '2' }, 2])
    expect(lines.at(-1)).toBeNull()
  })

  it.each([
    ['fails on it', 500, 'internal_error'],
    ['cannot read its file just now', 409, 'store_unreadable'],
    ['wants a new sign-in', 401, ''],
    ['has too much to do', 429, ''],
  ])('tries again when the gateway %s', async (_how, status, code) => {
    gateway.keepInTile.mockRejectedValueOnce(refusal(status, code, 'not now'))
    keeper().change({ a: '1' })
    await pass(RETRY_MS)
    expect(saves()).toHaveLength(2)
    expect(lines).toEqual([AGAIN, null])
  })

  it('says it once, in a notice, when the tile has left the page before the answer came', async () => {
    gateway.keepInTile.mockImplementationOnce(noAnswer)
    pairFetch.mockImplementationOnce(noAnswer)
    const k = keeper()
    k.change({ a: '1' })
    k.close()
    await pass(ANSWER_MS + RETRY_MS)
    expect(said).toEqual(['Couldn\'t save what you changed in “Clock”.'])
    expect(lines).toEqual([])
  })

  it('says nothing more on leaving about a change the line already told of', async () => {
    gateway.keepInTile.mockRejectedValueOnce(tooMuch())
    const k = keeper()
    k.change({ a: '1' })
    await pass(0)
    k.close()
    await pass(ANSWER_MS + RETRY_MS)
    expect([lines, said, partings()]).toEqual([[NOT_SAVED], [], []])
  })

  it('says nothing and saves nothing once the tile is off Home', async () => {
    let fail = (_e: unknown) => {}
    gateway.keepInTile.mockReturnValueOnce(new Promise((_done, no) => { fail = no }))
    const k = keeper()
    k.change({ a: '1' })
    k.drop()
    fail(refusal(404, 'tile_not_found'))
    k.close()
    await pass(ANSWER_MS + RETRY_MS)
    expect([saves().length, partings().length]).toEqual([1, 0])
    expect([lines, said]).toEqual([[], []])
    expect(missing).not.toHaveBeenCalled()
  })
})

describe('reading what is kept', () => {
  it('joins in a change made while the read was under way, saved meanwhile or not', async () => {
    let answer = (_kept: Record<string, string>) => {}
    gateway.tileKept.mockReturnValueOnce(new Promise((done) => { answer = done }))
    const k = keeper()
    const read = k.load()
    k.change({ city: 'Oslo', old: null })
    await pass(GAP_MS)
    answer({ city: 'Bergen', old: 'x', unit: 'c' }) // as it was before that save
    await read
    expect(k.now()).toEqual({ city: 'Oslo', unit: 'c' })
  })

  it('has failed when no answer comes', async () => {
    gateway.tileKept.mockReturnValueOnce(new Promise(() => {}))
    const read = expect(keeper().load()).rejects.toThrow()
    await pass(ANSWER_MS)
    await read
  })

  it('says the tile is missing when another client took it off', async () => {
    gateway.tileKept.mockRejectedValueOnce(refusal(404, 'tile_not_found')).mockImplementationOnce(noAnswer)
    const k = keeper()
    await expect(k.load()).rejects.toThrow()
    expect(missing).toHaveBeenCalledTimes(1)
    await expect(k.load()).rejects.toThrow()
    expect(missing, 'a gateway that is gone says nothing about it').toHaveBeenCalledTimes(1)
  })
})

describe('giving what waits its turn before a removal', () => {
  it('waits for the answer, and tells whether all is saved', async () => {
    const k = keeper()
    k.change({ a: '1' })
    await pass(0)
    k.change({ a: '2' })
    expect(k.saved()).toBe(false)
    await k.settle()
    expect(k.saved()).toBe(true)
    expect(saves()).toEqual([[{ a: '1' }, 1], [{ a: '2' }, 2]])
    gateway.keepInTile.mockImplementationOnce(noAnswer)
    k.change({ a: '3' })
    await k.settle()
    expect(k.saved()).toBe(false)
  })

  it('counts a text that was too much as not saved', async () => {
    const k = keeper()
    k.change({ note: 'x'.repeat(32 * 1024) })
    await k.settle()
    expect(k.saved()).toBe(false)
  })
})
