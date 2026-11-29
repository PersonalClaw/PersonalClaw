import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { api, transcribeDeadlineMs, transcriptionFailure } from './api'

// ── The composer's transcription never waits for good ────────────────────────────────────────
//
// 🔴 Before: `api.transcribeAudio` sent the clip with no deadline and no way to abort it, so a
// gateway that never answered left the composer waiting for good. Now its wait scales with the
// clip as the gateway's does (`transcribe.transcription_deadline`, plus the gateway's readiness
// wait and a margin), ends as `stt_timeout` with a sentence, and the composer's Cancel aborts it.

let fetchMock: ReturnType<typeof vi.fn>

beforeEach(() => {
  fetchMock = vi.fn()
  vi.stubGlobal('fetch', fetchMock)
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

/** A fetch that never answers, and rejects as a fetch does once its signal aborts. */
function neverAnswers() {
  fetchMock.mockImplementation((_url: string, init: RequestInit) => new Promise((_r, reject) => {
    init.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))
  }))
}

const clip = new Blob(['x'.repeat(40_000)], { type: 'audio/webm' })

describe('the composer’s deadline', () => {
  it('mirrors the gateway’s: the readiness wait, the clip’s deadline and a margin', () => {
    expect(transcribeDeadlineMs(10, 0)).toBe((45 + 75 + 15) * 1000)
    // No length: estimated from the bytes at 32 kbps (40 kB is 10 s).
    expect(transcribeDeadlineMs(undefined, 40_000)).toBe((45 + 75 + 15) * 1000)
    expect(transcribeDeadlineMs(3600, 0)).toBe((45 + 600 + 15) * 1000)
  })

  it('ends a wait the gateway never answers, with a sentence', async () => {
    vi.useFakeTimers()
    neverAnswers()
    const answer = api.transcribeAudio(clip, { seconds: 10 })
    await vi.advanceTimersByTimeAsync(transcribeDeadlineMs(10, clip.size) + 1)
    const r = await answer
    expect(r).toEqual({ error: 'PersonalClaw didn’t answer within 2 minutes. Try again.', code: 'stt_timeout' })
    expect(transcriptionFailure(r)).toBe('PersonalClaw didn’t answer within 2 minutes. Try again.')
  })

  it('sends the clip’s length to the gateway', async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify({ text: 'hi' }), { status: 200 }))
    await api.transcribeAudio(clip, { seconds: 12.34, duplex: true })
    expect(String(fetchMock.mock.calls[0][0])).toContain('seconds=12.3')
  })
})

describe('the owner’s Cancel', () => {
  it('aborts the request and rejects with the abort', async () => {
    neverAnswers()
    const cancel = new AbortController()
    const answer = api.transcribeAudio(clip, { signal: cancel.signal })
    cancel.abort()
    await expect(answer).rejects.toMatchObject({ name: 'AbortError' })
    expect((fetchMock.mock.calls[0][1] as RequestInit).signal!.aborted).toBe(true)
  })
})

describe('the gateway’s deadline', () => {
  it('is read from its envelope and said as the gateway wrote it', async () => {
    const said = 'Speech-to-text didn’t finish within 48 seconds, so it stopped waiting. Try again, or pick another speech model in Settings → Models & Providers → Models.'
    fetchMock.mockResolvedValue(new Response(JSON.stringify({ error: { code: 'stt_timeout', message: said } }), { status: 504 }))
    const r = await api.transcribeAudio(clip, { seconds: 1 })
    expect(r).toEqual({ error: said, code: 'stt_timeout' })
    expect(transcriptionFailure(r)).toBe(said)
  })

  it('a model stuck on earlier clips is said as the gateway wrote it', async () => {
    const said = 'Speech-to-text is still busy with 2 recordings that haven’t finished.'
    fetchMock.mockResolvedValue(new Response(JSON.stringify({ error: { code: 'stt_busy', message: said } }), { status: 503 }))
    expect(transcriptionFailure(await api.transcribeAudio(clip))).toBe(said)
  })

  it('leaves the flat answers as they were', async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify({ error: 'No model.', code: 'stt_unavailable' }), { status: 503 }))
    expect(await api.transcribeAudio(clip)).toEqual({ error: 'No model.', code: 'stt_unavailable' })
  })
})
