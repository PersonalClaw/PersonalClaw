// @vitest-environment jsdom
// @tier deep — past the quick budget, like its siblings theCornerSaysWhenYoloIsOn and yoloTileAsksFirst
// YOLO is one state, and wherever it shows it says how long it lasts. The corner's chip opens on
// "On until you turn it off." while Settings' YOLO mode is on, and on the time a chat's day ends
// otherwise. Settings' YOLO mode row says a chat's day while one runs, and nothing extra when it is
// the switch itself that is on.
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const status = vi.fn()

vi.mock('../lib/api', async (importOriginal) => {
  const mod = await importOriginal<typeof import('../lib/api')>()
  return { ...mod, api: { ...mod.api, status: (...a: unknown[]) => status(...a) } }
})
vi.mock('../lib/useChatSocket', () => ({ useChatSocket: () => {} }))

const { YoloChip, YOLO_NAME, yoloLasts } = await import('./YoloChip')

const settle = () => act(async () => { await Promise.resolve(); await Promise.resolve() })

beforeEach(() => { status.mockReset() })
afterEach(() => { cleanup(); vi.restoreAllMocks() })

describe('how long YOLO lasts', () => {
  it('says until you turn it off for the lasting state, and the time for a day', () => {
    const now = new Date(2026, 10, 29, 9, 0).getTime()
    expect(yoloLasts(true, null, now)).toBe('On until you turn it off.')
    expect(yoloLasts(false, 2 * 3600, now)).toMatch(/^On until 11:00\s?AM\.$/)
    expect(yoloLasts(false, 24 * 3600, now)).toMatch(/^On until Mon 9:00\s?AM\.$/)
    expect(yoloLasts(false, null, now)).toBe('')
  })

  it('🔑 the chip opens on "until you turn it off" while it is on from Settings', async () => {
    status.mockResolvedValue({ yolo: true, yolo_expires_in: null, yolo_lasting: true })
    render(<YoloChip />)
    await settle()
    fireEvent.click(screen.getByRole('button', { name: YOLO_NAME }))
    expect(await screen.findByText('On until you turn it off.')).toBeTruthy()
  })

  it('the chip opens on the time a chat\'s day ends', async () => {
    status.mockResolvedValue({ yolo: true, yolo_expires_in: 3600, yolo_lasting: false })
    render(<YoloChip />)
    await settle()
    fireEvent.click(screen.getByRole('button', { name: YOLO_NAME }))
    expect(await screen.findByText(/^On until /)).toBeTruthy()
    expect(screen.queryByText('On until you turn it off.')).toBeNull()
  })
})
