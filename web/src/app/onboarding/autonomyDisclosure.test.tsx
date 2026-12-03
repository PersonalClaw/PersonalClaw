// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, waitFor, fireEvent } from '@testing-library/react'

// ── What the product does ON ITS OWN is told at first run, not discovered ─────────────
//
// Two things it can do unasked: install an update and restart (opt-in, and only a source
// checkout can), and read the seeded community Store source (on by default). A local-first
// product that quietly reaches out or restarts itself is exactly the surprise that erodes the
// trust the product is built on. The done screen discloses both, in the screen's own idiom:
// the claim comes WITH its real control.
//
// The half worth testing, as with the other three pointers, is that the handover is the
// REAL mechanism and not a lookalike:
//
//  • the switch must reflect the CONFIG's `updates.auto` mode (staged ⇒ on), not a hardcoded default;
//  • flipping it must reach the same write Settings → Updates performs (`setAutoUpdate`);
//  • a refused write must TELL (the app toast) and not silently fight the control —
//    UpdatesPanel's documented remedy for this exact switch;
//  • the Store-source sentence must track `apps.registry_source_enabled` — a
//    pre-provisioned opt-out must not be told it got a source it never did;
//  • an unreadable config must withhold the switch (a control claiming a guessed state
//    is worse than none) and offer the Settings path instead.

const saveOnboardingState = vi.fn()
const onboarding = vi.fn()
const personalclawConfig = vi.fn()
const setAutoUpdate = vi.fn()
const setName = vi.fn()

vi.mock('../../lib/api', () => ({
  api: {
    discover: () => Promise.resolve({ enabled: false, areas: [] }), // Discover off: no tip under the empty state
    saveOnboardingState: (...a: unknown[]) => saveOnboardingState(...a),
    onboarding: () => onboarding(),
    personalclawConfig: () => personalclawConfig(),
    // The recap's model-providers line: none set up, so it says nothing.
    modelProviders: () => Promise.resolve([]),
    setAutoUpdate: (...a: unknown[]) => setAutoUpdate(...a),
    themes: () => new Promise(() => {}),
    theme: () => new Promise(() => {}),
  },
}))
vi.mock('../identity', async (orig) => {
  // PARTIAL mock, so the real `suggestHandle` runs: it is the rule the handle field shows,
  // and a stub would let these tests pass while the operator saw something else. The full
  // mock this replaced also had to be edited every time the module gained an export.
  const real = await orig<typeof import('../identity')>()
  return {
    ...real,
    // `username` is the STORED handle the flow seeds its handle field from;
    // '' is a fresh install, which is what these tests are.
    useIdentity: () => ({ name: '', setName, username: '' }),
  }
})
vi.mock('../../ui/DotGlow', () => ({ DotGlow: () => null }))
vi.mock('./ImportStep', () => ({
  ImportStep: ({ onSkip }: { onSkip: () => void }) => (
    <button type="button" onClick={onSkip}>stub-skip-import</button>
  ),
}))
vi.mock('./EssentialsStep', () => ({
  EssentialsStep: ({ onSkip }: { onSkip: () => void }) => (
    <button type="button" onClick={onSkip}>stub-skip</button>
  ),
}))
vi.mock('./TryOneStep', () => ({
  TryOneStep: ({ onSkip }: { onSkip: () => void }) => (
    <button type="button" onClick={onSkip}>stub-skip-try</button>
  ),
}))

import { OnboardingHarness } from '../../test/onboardingHarness'
import { AppearanceProvider } from '../appearance'
import { clearOnboardingExit, peekOnboardingExit } from './exitTo'

const ORIGINAL_MATCH_MEDIA = window.matchMedia

beforeEach(() => {
  // The flow persists the typed name in `sessionStorage` so a refresh mid-flow keeps it, which
  // makes it shared state BETWEEN TESTS: without this, a later test that skips setup without typing
  // a name inherits the previous test's draft and reads as a rename instead of the default.
  sessionStorage.clear()
  vi.clearAllMocks()
  Object.defineProperty(window, 'matchMedia', {
    configurable: true, writable: true,
    value: (query: string) => ({
      matches: false, media: query, onchange: null,
      addListener: () => {}, removeListener: () => {},
      addEventListener: () => {}, removeEventListener: () => {}, dispatchEvent: () => false,
    }),
  })
  localStorage.clear()
  clearOnboardingExit()
  saveOnboardingState.mockResolvedValue({ ok: true, state: {} })
  // A source checkout: the one kind that installs an update on its own, so the switch is real.
  onboarding.mockResolvedValue({
    needs_model: true, has_model_provider: false, has_chat_binding: false,
    install_kind: 'git', unattended_apply: true,
  })
  personalclawConfig.mockResolvedValue({ updates: { auto: 'staged' }, apps: { registry_source_enabled: true } })
  setAutoUpdate.mockResolvedValue({ ok: true })
})

afterEach(() => {
  Object.defineProperty(window, 'matchMedia', { configurable: true, writable: true, value: ORIGINAL_MATCH_MEDIA })
})

/** Drive the real flow to its last step: name → skip import → skip essentials → skip try-one. */
async function reachDoneScreen() {
  render(<AppearanceProvider><OnboardingHarness /></AppearanceProvider>)
  await waitFor(() => expect(onboarding).toHaveBeenCalled())
  fireEvent.change(screen.getByPlaceholderText('Your name'), { target: { value: 'Ada Lovelace' } })
  fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
  fireEvent.click(await screen.findByRole('button', { name: 'stub-skip-import' }))
  fireEvent.click(await screen.findByRole('button', { name: 'stub-skip' }))
  fireEvent.click(await screen.findByRole('button', { name: 'stub-skip-try' }))
  await screen.findByRole('button', { name: /Start using/ })
}

describe('the done screen tells what the product does on its own', () => {
  it('hands over the real auto-update switch, reflecting the config', async () => {
    await reachDoneScreen()
    const sw = await screen.findByRole('switch', { name: 'Update automatically' })
    expect(sw).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(sw)
    // The same write Settings → Updates performs — a lookalike would go nowhere.
    expect(setAutoUpdate).toHaveBeenCalledWith(false)
    expect(sw).toHaveAttribute('aria-checked', 'false')
  })

  it('a refused write tells through the app toast and does not fight the switch', async () => {
    setAutoUpdate.mockRejectedValue(new Error('nope'))
    const toasts: string[] = []
    const onToast = (e: Event) => toasts.push((e as CustomEvent<{ message: string }>).detail.message)
    window.addEventListener('ne:toast', onToast)
    try {
      await reachDoneScreen()
      fireEvent.click(await screen.findByRole('switch', { name: 'Update automatically' }))
      await waitFor(() => expect(toasts.some((m) => m.includes("Couldn't disable automatic updates"))).toBe(true))
      // Told, not fought: the optimistic flip stands (UpdatesPanel's documented remedy).
      expect(screen.getByRole('switch', { name: 'Update automatically' })).toHaveAttribute('aria-checked', 'false')
    } finally {
      window.removeEventListener('ne:toast', onToast)
    }
  })

  it('names the seeded Store source and routes to where removal persists', async () => {
    await reachDoneScreen()
    await screen.findByText(/one community source/)
    fireEvent.click(screen.getByRole('button', { name: 'Review Store sources' }))
    // Handed to the route guard, like every exit from the flow (see exitTo.ts).
    expect(peekOnboardingExit()).toBe('apps')
  })

  it('stays quiet about a source a pre-provisioned opt-out never got', async () => {
    personalclawConfig.mockResolvedValue({ updates: { auto: 'staged' }, apps: { registry_source_enabled: false } })
    await reachDoneScreen()
    await screen.findByRole('switch', { name: 'Update automatically' })
    expect(screen.queryByText(/one community source/)).toBeNull()
  })

  it('an unreadable config withholds the switch and offers the Settings path', async () => {
    personalclawConfig.mockRejectedValue(new Error('boom'))
    await reachDoneScreen()
    const link = await screen.findByRole('button', { name: 'Manage updates in Settings' })
    expect(screen.queryByRole('switch', { name: 'Update automatically' })).toBeNull()
    fireEvent.click(link)
    expect(peekOnboardingExit()).toBe('settings/updates')
  })
})

// ── The pointer is about THIS install ─────────────────────────────────────────────────────
//
// Measured on the container image: the done screen said "It keeps itself current on its own —
// When a new version ships, it installs and restarts unattended" over an "Update automatically"
// switch. Nothing inside a container can replace the image it runs from, and the gateway's
// unattended apply returns at once without a source checkout — so on a container, and on a pip,
// uv or desktop install too, the switch did nothing. The first-run read says which kind this is
// and whether it can install an update on its own (`self_update.applies_updates_unattended`).

describe('the update pointer says what this install does', () => {
  it.each([
    ['container', /updated from the host/],
    ['pip', /pressing Update installs it/],
    ['desktop', /Update downloads it, and Restart to Finish the Update installs it/],
  ])('a %s install is told how an update reaches it, and is offered no switch', async (kind, how) => {
    onboarding.mockResolvedValue({
      needs_model: true, has_model_provider: false, has_chat_binding: false,
      install_kind: kind, unattended_apply: false,
    })
    await reachDoneScreen()
    expect(await screen.findByText(how)).toBeTruthy()
    expect(screen.queryByRole('switch', { name: 'Update automatically' })).toBeNull()
    expect(screen.queryByText(/keeps itself current/)).toBeNull()
    expect(screen.queryByText(/installs and restarts/)).toBeNull()
    // Settings → Updates is still one click away, handed to the route guard like every exit.
    fireEvent.click(screen.getByRole('button', { name: 'Manage updates in Settings' }))
    expect(peekOnboardingExit()).toBe('settings/updates')
  })

  it('a source checkout whose switch is off is not told it already keeps itself current', async () => {
    personalclawConfig.mockResolvedValue({ updates: { auto: 'off' }, apps: { registry_source_enabled: true } })
    await reachDoneScreen()
    const sw = await screen.findByRole('switch', { name: 'Update automatically' })
    expect(sw).toHaveAttribute('aria-checked', 'false')
    expect(screen.queryByText('It keeps itself current on its own')).toBeNull()
    expect(screen.getByText(/Turn this on and a new version installs/)).toBeTruthy()
    fireEvent.click(sw)
    expect(await screen.findByText('It keeps itself current on its own')).toBeTruthy()
  })

  it('an install whose kind could not be read claims neither way, and offers no switch', async () => {
    // What an unread first-run state leaves: no kind, so no claim about updates at all.
    onboarding.mockResolvedValue({ needs_model: true, has_model_provider: false, has_chat_binding: false })
    await reachDoneScreen()
    await screen.findByRole('button', { name: 'Manage updates in Settings' })
    expect(screen.queryByRole('switch', { name: 'Update automatically' })).toBeNull()
    expect(screen.queryByText(/keeps itself current/)).toBeNull()
  })

  it("says a new install's daily spend cap, and where it is changed or removed", async () => {
    // A new install starts with a cap for unattended work (`durability.install_origin`).
    personalclawConfig.mockResolvedValue({
      updates: { auto: 'off' }, apps: { registry_source_enabled: true },
      guardrails: { budgets: { max_dollars_per_day: 20 } },
    })
    await reachDoneScreen()
    expect(await screen.findByText('Unattended work stops at $20.00 a day')).toBeTruthy()
    expect(screen.getByText('Five things to know')).toBeTruthy()
    expect(screen.getByText(/set 0 to remove it, in Settings → Security → Guardrails/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Change the cap in Settings' }))
    expect(peekOnboardingExit()).toBe('settings/security')
  })

  it('says nothing of a cap a home does not have', async () => {
    personalclawConfig.mockResolvedValue({
      updates: { auto: 'off' }, apps: { registry_source_enabled: true },
      guardrails: { budgets: { max_dollars_per_day: 0 } },
    })
    await reachDoneScreen()
    await screen.findByRole('switch', { name: 'Update automatically' })
    expect(screen.queryByText(/Unattended work stops at/)).toBeNull()
    expect(screen.getByText('Four things to know')).toBeTruthy()
  })
})
