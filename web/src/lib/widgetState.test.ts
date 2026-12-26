// @tier quick
/** The page reads and saves what a widget on Home keeps, for the widget's sealed frame, which can
 *  call nothing. It does so with the request helper of all its calls, so as the person signed in
 *  to it, at a route no app is given (`OWNER_ONLY_API_PATHS`; tests/test_app_api_permission_scope.py).
 *
 *  Driven through a stubbed `fetch`: the page's own tests stand in for these two calls, so a wrong
 *  address or method would pass them all. That the frame's message leads here is in
 *  pages/dashboard/PinnedTiles.test.tsx.
 *
 *  closest: memoryEntityDelete.test.ts, of another call. */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { api } from './api'
import { failedStatus, readableErrText } from './errText'

const answer = (body: unknown, status = 200) => {
  const spy = vi.fn(async () => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }))
  vi.stubGlobal('fetch', spy)
  return () => spy.mock.calls[0] as unknown as [string, RequestInit | undefined]
}
afterEach(() => { vi.unstubAllGlobals() })

describe('what a widget on Home keeps', () => {
  it('is read for the tile it is in', async () => {
    const sent = answer({ kept: { city: 'Oslo' } })
    expect(await api.tileKept('overview', 'artifact:a b&c')).toEqual({ city: 'Oslo' })
    const [url, init] = sent()
    expect(url).toBe('/api/dashboard/widget-state/overview?ref=artifact%3Aa%20b%26c')
    expect(init?.method ?? 'GET').toBe('GET')
  })

  it('is saved with what changed, the page it is from and its number', async () => {
    const sent = answer({ kept: { city: 'Bergen' } })
    const body = { ref: 'artifact:clock', changes: { city: 'Bergen', unit: null }, page: 'p', number: 2 }
    expect(await api.keepInTile('overview', body)).toEqual({ city: 'Bergen' })
    const [url, init] = sent()
    expect([url, init?.method]).toEqual(['/api/dashboard/widget-state/overview', 'PUT'])
    expect(JSON.parse(String(init?.body))).toEqual(body)
  })

  it('comes back with its tile in one request that holds no value', async () => {
    const sent = answer({ ok: true })
    await api.restoreTile('overview', 'artifact:clock')
    const [url, init] = sent()
    expect([url, init?.method]).toEqual(['/api/dashboard/widget-state/overview/restore', 'POST'])
    expect(JSON.parse(String(init?.body))).toEqual({ ref: 'artifact:clock' })
  })

  it('is refused with the words, the status and the code the tile reads', async () => {
    // The code tells a refusal from a failure that can pass; the words are the line's.
    answer({ error: { code: 'tile_keeps_too_much', message: 'A widget keeps at most 64 values and 32 KB.' } }, 409)
    const e = await api.keepInTile('overview', { ref: 'artifact:clock', changes: {}, page: 'p', number: 1 }).then(() => null, (x: unknown) => x)
    expect([failedStatus(e), readableErrText(e)]).toEqual([409, 'A widget keeps at most 64 values and 32 KB.'])
    expect((e as { code?: string }).code).toBe('tile_keeps_too_much')
  })
})
