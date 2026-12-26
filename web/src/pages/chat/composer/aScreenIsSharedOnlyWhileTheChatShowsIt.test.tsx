// @tier quick
// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, renderHook } from '@testing-library/react'
import { useState } from 'react'
import { userTurn, type ChatTurn } from '../chatTypes'
import type { ChatStream } from '../useChatStream'

// ── A screen is shared only while the chat shows it ─────────────────────────────────────────────
//
// The browser shares from the moment its dialog is answered. Whatever takes the chat's own sign away
// after that ends the share: its track, not only what the page says of it. Driven through the
// composer with the real sharing hook and the real stop; the browser's dialog, its track and the
// gateway are made up.
//
// closest: aSharedScreenGoesToWhoTheLineNames.test.tsx; not extended because it holds who the
// picture goes to, on a track that never ends, and this how long a screen is shared.

const CHAT = 'chat-7-screen'

const h = vi.hoisted(() => ({
  acquireDisplayStream: vi.fn(),
  frameSource: vi.fn(),
  drawFrame: vi.fn(),
  screenShareState: vi.fn(),
  screenShareSignal: vi.fn(),
}))

vi.mock('../../../lib/api', async (importOriginal) => {
  const real = await importOriginal<typeof import('../../../lib/api')>()
  const api = new Proxy({ ...h } as Record<string, unknown>, {
    get(t, p: string) { return p in t ? t[p] : (t[p] = () => Promise.resolve({})) },
  })
  return { ...real, api }
})
vi.mock('../../../app/appSdk', () => ({ notify: vi.fn() }))
vi.mock('../../../lib/useComposerData', () => ({ useComposerData: () => ({ discovered: {}, agents: [], providers: [], models: [], ready: true }) }))
vi.mock('../../../app/usePlatform', () => ({ usePlatform: () => 'linux' }))
vi.mock('../../../ui/composer/displayCapture', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../../ui/composer/displayCapture')>(),
  acquireDisplayStream: h.acquireDisplayStream,
  frameSource: h.frameSource,
  drawFrame: h.drawFrame,
}))

/** The track of a shared screen. The browser shares until it has ended. */
class Track extends EventTarget {
  readyState: 'live' | 'ended' = 'live'
  stop() { this.readyState = 'ended' }
  /** The browser's own "Stop sharing". */
  stopInTheBrowser() { this.stop(); this.dispatchEvent(new Event('ended')) }
}
const streamOf = (track: Track) => ({ getVideoTracks: () => [track], getTracks: () => [track] })

/** An answer that comes when it is given. */
function later() {
  let give!: (value: unknown) => void
  const answer = new Promise<unknown>((done) => { give = done })
  return { answer, give }
}

let useChatComposer: typeof import('./useChatComposer')['useChatComposer']
let track: Track

beforeEach(async () => {
  ({ useChatComposer } = await import('./useChatComposer'))
  track = new Track()
  for (const f of Object.values(h)) f.mockReset()
  h.acquireDisplayStream.mockResolvedValue(streamOf(track))
  h.frameSource.mockResolvedValue({ srcObject: null })
  h.screenShareState.mockResolvedValue({ enabled: true, delivery: 'native', reason: '', staged: false, withheld: false, to: null, stand_ins: [], agent: '' })
  h.screenShareSignal.mockResolvedValue({ ok: true, sharing: true })
})
afterEach(() => cleanup())

/** The composer of a chat, and the press that starts its share. */
function openChat() {
  const sessionRef = { current: CHAT }
  const chat = renderHook(({ missing }) => {
    const [turns, setTurns] = useState<ChatTurn[]>([userTurn('Earlier')])
    const stream = {
      sessionRef, turns, setTurns, patchLastAssistant: vi.fn(), dropTextRun: vi.fn(),
      streamingRef: { current: false }, markStreaming: vi.fn(), sayTurnEnded: vi.fn(), turnSeqRef: { current: 0 },
      stoppedTurnRef: { current: false }, takesSteersRef: { current: false }, missing, setMissing: vi.fn(), setSteered: vi.fn(),
      followups: [], setFollowups: vi.fn(), followupsNeed: '', setFollowupsNeed: vi.fn(), checkWorkOffer: null, setCheckWorkOffer: vi.fn(),
      sessionBindingRef: { current: null }, bindingToldRef: { current: false }, bindingNonce: 0,
    } as unknown as ChatStream
    return useChatComposer({
      sessionId: CHAT, navigate: vi.fn(), seed: '', seedFromWidget: false, widgetActionNonce: '', initialProjectId: '', initialAgent: '',
      pendingRouting: null, setRoutingSuggestion: vi.fn(), setLiveRun: vi.fn(), started: true, stream, followNewTurn: vi.fn(), oweSpokenReply: vi.fn(),
    })
  }, { initialProps: { missing: false } })
  return {
    ...chat,
    pressShare: () => act(async () => { chat.result.current.screenShare.toggle() }),
    sharing: () => chat.result.current.screenShare.sharing,
  }
}

describe('a screen is shared only while the chat shows it', () => {
  it('🔑 ends when its chat no longer exists', async () => {
    const chat = openChat()
    await chat.pressShare()
    expect([chat.sharing(), track.readyState]).toEqual([true, 'live'])
    chat.rerender({ missing: true })
    expect(track.readyState, 'the browser shares nothing any more').toBe('ended')
    expect(chat.sharing()).toBe(false)
    expect(h.screenShareSignal).toHaveBeenLastCalledWith(CHAT, 'stop')
  })

  it('ends when its chat was gone before it had begun', async () => {
    const dialog = later()
    h.acquireDisplayStream.mockReturnValueOnce(dialog.answer)
    const chat = openChat()
    await chat.pressShare()
    chat.rerender({ missing: true })
    await act(async () => { dialog.give(streamOf(track)) })
    expect(track.readyState).toBe('ended')
    expect(chat.sharing()).toBe(false)
  })

  it.each([
    ['an answer in the browser\'s dialog', h.acquireDisplayStream, () => streamOf(track)],
    ['PersonalClaw\'s answer', h.screenShareSignal, () => ({ ok: true, sharing: true })],
    ['its first picture', h.frameSource, () => ({ srcObject: null })],
  ])('🔑 ends when the chat is left while it waits for %s', async (wait, step, result) => {
    const held = later()
    step.mockReturnValueOnce(held.answer)
    const chat = openChat()
    await chat.pressShare()
    expect(step, `it waits for ${wait}`).toHaveBeenCalledTimes(1)
    chat.unmount()
    await act(async () => { held.give(result()) })
    expect(track.readyState).toBe('ended')
    expect(h.screenShareSignal).toHaveBeenLastCalledWith(CHAT, 'stop')
  })

  it('ends when no picture can be taken of it', async () => {
    h.frameSource.mockRejectedValueOnce(new Error('no picture'))
    const chat = openChat()
    await chat.pressShare()
    expect(track.readyState).toBe('ended')
    expect(chat.sharing()).toBe(false)
  })

  it('is one share when two dialogs were answered', async () => {
    const second = new Track()
    const dialogs = [later(), later()]
    for (const d of dialogs) h.acquireDisplayStream.mockReturnValueOnce(d.answer)
    const chat = openChat()
    await chat.pressShare()
    await chat.pressShare()
    await act(async () => { dialogs[0].give(streamOf(track)) })
    await act(async () => { dialogs[1].give(streamOf(second)) })
    expect([track.readyState, second.readyState]).toEqual(['live', 'ended'])
    expect(chat.sharing()).toBe(true)
  })

  it.each([
    ['PersonalClaw\'s answer', h.screenShareSignal],
    ['its first picture', h.frameSource],
  ])('🔑 is shown and can be stopped while it waits for %s', async (wait, step) => {
    step.mockReturnValueOnce(later().answer)
    const chat = openChat()
    await chat.pressShare()
    expect([chat.sharing(), track.readyState], `it waits for ${wait}`).toEqual([true, 'live'])
    await chat.pressShare()
    expect([chat.sharing(), track.readyState]).toEqual([false, 'ended'])
  })

  it('is no longer shown when the browser ends it while it is starting', async () => {
    h.frameSource.mockReturnValueOnce(later().answer)
    const chat = openChat()
    await chat.pressShare()
    act(() => track.stopInTheBrowser())
    expect(chat.sharing()).toBe(false)
  })

  it('takes its picture from the screen that is shared, when an earlier start comes back late', async () => {
    const earlier = later()
    const now = { srcObject: null }
    h.frameSource.mockReturnValueOnce(earlier.answer).mockResolvedValueOnce(now)
    const chat = openChat()
    await chat.pressShare()
    await chat.pressShare()
    h.acquireDisplayStream.mockResolvedValue(streamOf(new Track()))
    await chat.pressShare()
    await act(async () => { earlier.give({ srcObject: null }) })
    await act(async () => { await chat.result.current.screenShare.captureAndStage(CHAT) })
    expect(h.drawFrame).toHaveBeenCalledTimes(1)
    expect(h.drawFrame.mock.calls[0][0]).toBe(now)
  })
})
