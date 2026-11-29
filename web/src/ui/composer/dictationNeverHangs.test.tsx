import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'

import { TranscriptionRefused } from './useMicRecorder'

// ── Dictation never leaves the composer waiting ──────────────────────────────────────────────
//
// 🔴 Before: a clip went to the gateway with no way to stop waiting, so a slow or stuck speech
// model left the mic spinning for good, and a clip that failed was gone. Now, while a clip is
// transcribed the composer shows it and offers Cancel; a clip that was cancelled, refused or ran
// out of time is kept, with Retry (the same clip, the same length) and Discard.
//
// Driven through the real Composer and its real recorder: jsdom has neither `getUserMedia` nor
// `MediaRecorder`, so both are faked at the boundary, as `micMuteDrain.test.tsx` does.

vi.mock('../../lib/api', async (orig) => {
  const real = await orig<typeof import('../../lib/api')>()
  return {
    ...real,
    api: new Proxy(real.api, {
      get: (target, key) => (key === 'dashboardConfig'
        ? () => Promise.resolve({ send_on_enter: true })
        : (target as Record<string | symbol, unknown>)[key]),
    }),
  }
})

const { Composer } = await import('../Composer')

class FakeRecorder {
  state = 'inactive'
  ondataavailable: ((e: { data: Blob }) => void) | null = null
  onstop: (() => void) | null = null
  constructor(public stream: unknown) {}
  start() { this.state = 'recording' }
  stop() {
    this.state = 'inactive'
    this.ondataavailable?.({ data: new Blob(['the clip'], { type: 'audio/webm' }) })
    this.onstop?.()
  }
}

beforeEach(() => {
  const track = { kind: 'audio', readyState: 'live', enabled: true, muted: false, stop: vi.fn(), addEventListener: vi.fn() }
  Object.defineProperty(navigator, 'mediaDevices', {
    configurable: true,
    value: { getUserMedia: vi.fn(async () => ({ getTracks: () => [track], getAudioTracks: () => [track] })) },
  })
  ;(globalThis as unknown as { MediaRecorder: unknown }).MediaRecorder = FakeRecorder
})

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

const CONTROLS = { agent: false, model: false, approval: false, reasoning: false, attach: false, mic: true, optimize: false }
type Transcribe = (blob: Blob, opts?: { duplex?: boolean; seconds?: number; signal?: AbortSignal }) => Promise<string>

function mount(onTranscribe: Transcribe, onMicError = vi.fn()) {
  const onChange = vi.fn()
  render(<Composer value="" onChange={onChange} onSend={() => {}} onStop={() => {}} controls={CONTROLS}
    onTranscribe={onTranscribe} onMicError={onMicError} />)
  return { onMicError }
}

/** Press the mic, then press it again: one dictated clip goes to `onTranscribe`. */
async function dictate() {
  fireEvent.click(screen.getByRole('button', { name: 'Voice input' }))
  await screen.findByRole('button', { name: 'Stop recording' })
  fireEvent.click(screen.getByRole('button', { name: 'Stop recording' }))
}

/** A transcription that waits until it is aborted, and rejects as a cancelled fetch does. */
function waitsUntilAborted(): { call: Transcribe; signals: AbortSignal[] } {
  const signals: AbortSignal[] = []
  const call: Transcribe = (_blob, opts) => new Promise((_resolve, reject) => {
    signals.push(opts!.signal!)
    opts!.signal!.addEventListener('abort', () => reject(new DOMException('cancelled', 'AbortError')))
  })
  return { call, signals }
}

const clip = () => document.querySelector('[data-clip]')

describe('a clip being transcribed', () => {
  it('says so and can be cancelled; the clip is kept, and nothing is said as a failure', async () => {
    const { call, signals } = waitsUntilAborted()
    const { onMicError } = mount(call)
    await dictate()

    await waitFor(() => expect(clip()?.getAttribute('data-clip')).toBe('transcribing'))
    expect(clip()!.textContent).toContain('Transcribing')
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))

    expect(signals[0].aborted).toBe(true)
    await waitFor(() => expect(clip()?.getAttribute('data-clip')).toBe('held'))
    expect(clip()!.textContent).toContain('Recording kept')
    expect(screen.getByRole('button', { name: 'Voice input' }).getAttribute('aria-busy')).not.toBe('true')
    expect(onMicError).not.toHaveBeenCalled()
  })

  it('sends its length, so the wait scales with the clip', async () => {
    const seen: Array<number | undefined> = []
    mount(async (_b, opts) => { seen.push(opts?.seconds); return 'hello' })
    await dictate()
    await waitFor(() => expect(seen).toHaveLength(1))
    expect(typeof seen[0]).toBe('number')
    expect(seen[0]).toBeGreaterThanOrEqual(0)
  })
})

describe('a kept clip', () => {
  it('is sent again, the same clip and length, by Retry, and goes once it becomes text', async () => {
    const blobs: Blob[] = []
    const lengths: Array<number | undefined> = []
    let first = true
    const call: Transcribe = async (blob, opts) => {
      blobs.push(blob)
      lengths.push(opts?.seconds)
      if (first) { first = false; throw new TranscriptionRefused('Speech-to-text didn’t finish within 48 seconds.') }
      return 'book the ferry'
    }
    const { onMicError } = mount(call)
    await dictate()
    await waitFor(() => expect(clip()?.getAttribute('data-clip')).toBe('held'))
    expect(onMicError, 'the host said why already').not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(blobs).toHaveLength(2))
    expect(blobs[1]).toBe(blobs[0])
    expect(lengths[1]).toBe(lengths[0])
    await waitFor(() => expect(clip()).toBeNull())
  })

  it('is kept after a failure the host did not say, which is said', async () => {
    const { onMicError } = mount(async () => { throw new Error('network down') })
    await dictate()
    await waitFor(() => expect(clip()?.getAttribute('data-clip')).toBe('held'))
    expect(onMicError).toHaveBeenCalledWith("Couldn't transcribe the audio: network down")
  })

  it('goes with Discard', async () => {
    mount(async () => { throw new TranscriptionRefused('no') })
    await dictate()
    await waitFor(() => expect(clip()?.getAttribute('data-clip')).toBe('held'))
    fireEvent.click(screen.getByRole('button', { name: 'Discard' }))
    expect(clip()).toBeNull()
  })

  it('is replaced by a new recording', async () => {
    const { call, signals } = waitsUntilAborted()
    mount(call)
    await dictate()
    await waitFor(() => expect(signals).toHaveLength(1))
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(clip()?.getAttribute('data-clip')).toBe('held'))
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Voice input' })) })
    await screen.findByRole('button', { name: 'Stop recording' })
    expect(clip(), 'the new recording replaced the kept clip').toBeNull()
  })
})

describe('a kept clip lives in the page’s memory only', () => {
  it('is never written to browser storage or a cache by the recorder or its chip', () => {
    // The clip is the owner's voice: it is held in the recorder's state until it is sent again or
    // discarded, and nothing the browser keeps after the page goes ever holds it.
    for (const file of ['useMicRecorder.ts', 'ClipChip.tsx']) {
      const src = readFileSync(join(__dirname, file), 'utf8')
      expect(src, file).not.toMatch(/localStorage|sessionStorage|indexedDB|caches\.|createObjectURL|FileSystem/)
    }
  })
})

