import type { RunGate } from '../../lib/api'

// ── What the duty gate said about one fire (#3860) ───────────────────────────────────────────────
//
// A fire an app's duty gate held says whose gate held it and the working hours it judged against,
// beside the reason the run's box already shows; a fire that went ahead because the gate failed
// (an error, a timeout, a gate nobody registered) says so, with why, so a run outside working
// hours is not read as the gate allowing it.

const STATES: Record<string, string> = {
  on_duty: 'on duty', off_duty: 'off duty', busy: 'busy', focus: 'in focus time', out_of_office: 'out of office',
}

export function DutyGateNote({ gate }: { gate?: RunGate }) {
  if (!gate || gate.gate !== 'duty') return null
  const whose = gate.app ? `${gate.app}’s duty gate` : `the duty gate ${gate.provider ? `“${gate.provider}”` : ''}`.trim()
  if (gate.failed_open) {
    return (
      <div data-testid="duty-gate-note" className="rounded-md bg-surface px-m py-1.5 text-on-surface-var">
        Fired: the duty gate failed open ({gate.reason || 'no reason given'}).
      </div>
    )
  }
  const state = gate.state ? STATES[gate.state] ?? gate.state : ''
  return (
    <div data-testid="duty-gate-note" className="flex flex-col gap-0.5 rounded-md bg-surface px-m py-1.5 text-on-surface-var">
      <span>Held by {whose}{state ? `: you were ${state}` : ''}.</span>
      {gate.hours && <span>Working hours: {gate.hours}</span>}
    </div>
  )
}
