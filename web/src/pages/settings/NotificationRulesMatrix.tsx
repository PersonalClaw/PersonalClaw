import { useMemo, useState } from 'react'
import { ChevronDown, RotateCcw } from 'lucide-react'
import { api, type NotificationListEdit, type NotificationRulePatch, type NotificationRuleRow, type NotificationRulesDoc, type NotificationMode, type NotificationTarget, type NotificationSound } from '../../lib/api'
import { Field, Row, SegPills, Section } from './settingsUI'
import { ChipInput, Checkbox, TextInput, FieldError, Select } from '../../ui/forms'
import { Toggle } from '../../ui/Toggle'
import { Button } from '../../ui/Button'
import { CUES, type CueName } from '../../design/soundCues'
import { BUSY_REASON } from '../../ui/unavailable'

/** Each group of kinds by the product's own name for it (its `source` is the wire's word). */
const SOURCE_LABELS: Record<string, string> = {
  agent: 'Agents', approval: 'Approvals', apps: 'Apps', channel: 'Channels', cron: 'Schedules',
  guardrails: 'Safety', heartbeat: 'Health checks', hook: 'Triggers', inbox: 'Inbox',
  knowledge: 'Knowledge', learning: 'Learning', loop: 'Goal loops', mcp: 'Tool servers',
  planning: 'Plans', skills: 'Skills', system: 'System', tasks: 'Tasks', user: 'You',
}

/** A group's heading: its name, or a source this map doesn't know yet, capitalised. */
export function sourceLabel(source: string): string {
  return SOURCE_LABELS[source] ?? (source.charAt(0).toUpperCase() + source.slice(1))
}

const MODES: { key: NotificationMode; label: string }[] = [
  { key: 'never', label: 'Never' },
  { key: 'badge', label: 'Badge' },
  { key: 'immediate', label: 'Notify' },
  { key: 'digest', label: 'Digest' },
]

/** A mode's user-facing name. The wire value is not one: `immediate` is called "Notify" on every
 *  pill in this matrix, so a tooltip that said "default (immediate)" named a mode the user cannot
 *  see anywhere on the surface. */
export function modeLabel(mode: NotificationMode): string {
  return MODES.find((m) => m.key === mode)?.label ?? mode
}

// Per-kind sound options, sourced from the closed voice set in `design/soundCues.ts` (the `CUES`
// keys). The voice is played by an OPEN device when a push for this kind arrives — a
// service worker cannot play audio — and only ever if the user has turned sound cues on. "None"
// (the default) is a silent/vibrate push.
const SOUND_LABELS: Record<CueName, string> = {
  turn_complete: 'Turn complete',
  approval_needed: 'Approval',
  error: 'Error',
  coin_blip: 'Coin blip',
  terminal_bell: 'Terminal bell',
}
const SOUND_OPTIONS: { value: string; label: string }[] = [
  { value: '', label: 'None (silent)' },
  ...(Object.keys(CUES) as CueName[]).map((v) => ({ value: v, label: SOUND_LABELS[v] })),
]

// `push` is accepted and persisted but needs a registered device to land anywhere. Showing it as
// an unqualified choice would promise delivery that won't happen, so it's labelled rather than
// hidden — the setting survives, the expectation is honest.
//
// `native` came OFF that list: it now raises a real OS notification whenever the
// desktop app is running, and falls back to this dashboard's own bell when it isn't. Leaving
// it dimmed would have been the opposite lie to the one the dimming was there to prevent.
//
// `channel_dm` went on that list with issue #343, when nothing was behind it, and came off it
// once `DashboardState.notify` sent it: the note goes to your DM on the first connected chat
// channel that knows you. On the approval row it asks on the channel "Send approvals to" names, with
// Approve/Deny where the channel has them — which is that same first channel only while nothing is
// chosen there — so the row says so (`targetLabel`). A chat that started on a channel is asked in
// that chat with or without it (`approval_state._asking_channels`), and the label says that too, so
// the box cannot read as the switch for it.
const TARGET_LABELS: Record<NotificationTarget, string> = {
  dashboard: 'Dashboard',
  channel_dm: 'Channel DM (the first connected chat channel that knows you)',
  push: 'Push (mobile app required)',
  native: 'Desktop notification (when the desktop app is running)',
}
const INERT_TARGETS: NotificationTarget[] = ['push']

/** A target's label on one row: the approval row's Channel DM asks where "Send approvals to" says. */
function targetLabel(t: NotificationTarget, row: NotificationRuleRow): string {
  if (t === 'channel_dm' && row.source === 'approval' && row.kind === 'requested') {
    return 'Channel DM (asks on the channel under Send approvals to, above; a chat that started on a channel is asked there either way)'
  }
  return TARGET_LABELS[t]
}

/** Per-(source, kind) delivery rules.
 *
 *  The global controls above this decide WHETHER a notification is delivered at all
 *  (mute / severity / quiet hours). This decides HOW each kind is delivered once it gets
 *  through — the axis the global gate never had. Rows are grouped by source, because
 *  "quieten everything from heartbeat" is the most common thing a person wants and it
 *  should not require finding four separate rows.
 */
export function NotificationRulesMatrix({ doc, onSaved }: { doc: NotificationRulesDoc; onSaved: () => void }) {
  const [busy, setBusy] = useState<string | null>(null)
  const [err, setErr] = useState('')
  const [expanded, setExpanded] = useState<string | null>(null)

  const bySource = useMemo(() => {
    const groups = new Map<string, NotificationRuleRow[]>()
    for (const r of doc.rules) {
      const list = groups.get(r.source) ?? []
      list.push(r)
      groups.set(r.source, list)
    }
    return [...groups.entries()]
  }, [doc.rules])

  // `patch === null` clears the stored rule so the row inherits the registry default again (#285).
  // Typed as the gateway's patch, so a whole list cannot be sent: a rule's lists change one entry
  // per save (`NotificationListEdit`).
  async function save(key: string, patch: NotificationRulePatch | null) {
    setBusy(key); setErr('')
    try { await api.saveNotificationRules({ rules: { [key]: patch } }); onSaved() }
    catch (e) { setErr(e instanceof Error ? e.message : 'Save failed') }
    finally { setBusy(null) }
  }

  return (
    <Section title="Per-kind delivery"
      hint="Badge lists it quietly. Notify shows it. Digest saves it for the daily summary. Approvals, questions and errors notify by default.">
      {err && <FieldError className="mb-m">{err}</FieldError>}
      <div className="flex flex-col gap-l">
        {bySource.map(([source, rows]) => (
          <div key={source}>
            <div data-type="caption" className="mb-s text-on-surface-low">{sourceLabel(source)}</div>
            <div className="flex flex-col gap-s">
              {rows.map((r) => {
                const isOpen = expanded === r.key
                const hasConditions = r.conditions.keywords.length > 0 || r.conditions.name_mention
                return (
                  <div key={r.key} className="rounded-md bg-surface-container px-m py-2">
                    <div className="flex flex-wrap items-center gap-s">
                      <span data-type="body-m" className="flex-1 min-w-0 truncate text-on-surface">{r.label}</span>
                      {/* Only shown when the row carries an explicit stored rule — a "default" tag
                        * on every untouched row would be noise on the common case.
                        *
                        * 🔴 THE CONDITION USED TO ALSO REQUIRE `r.mode !== r.default_mode`, AND
                        * THAT WAS SELF-MASKING (issue #285). Reset was implemented as a save of
                        * the default VALUE, so pressing it made mode === default_mode, which
                        * turned this very condition false and hid the chip — while the row stayed
                        * `configured` and permanently pinned to whatever the default was at that
                        * moment. There was then no UI path back to inheriting. `r.configured` is
                        * what the field means and what the chip should follow: a row explicitly
                        * set TO its default is still pinned, and still worth offering to clear. */}
                      {r.configured && (
                        <Button size="xs" variant="ghost" onClick={() => save(r.key, null)}
                          loading={busy === r.key}
                          title={`Clear this override and inherit the default (${modeLabel(r.default_mode)})`}>
                          <RotateCcw size={11} /> reset
                        </Button>
                      )}
                      <SegPills ariaLabel={`Delivery mode for ${r.label}`} value={r.mode} onChange={(v) => save(r.key, { mode: v })} options={MODES} />
                      {/* 🔴 `ariaLabel`/`ariaExpanded`, NOT `aria-label`/`aria-expanded`. `ui/Button`
                          declares camelCase props and spreads no rest, so the hyphenated forms were
                          accepted by the compiler and dropped on the floor — TypeScript does not
                          excess-property-check a JSX attribute whose name contains a dash, because it
                          cannot be an identifier. Measured on `#/settings/notifications` before this:
                          27 chevron triggers with NO `aria-expanded` at all, and all 27 sharing the
                          single accessible name "detail". The intent was written correctly the first
                          time and never reached the DOM. */}
                      <Button size="xs" variant="ghost" onClick={() => setExpanded(isOpen ? null : r.key)}
                        ariaExpanded={isOpen}
                        ariaLabel={`${isOpen ? 'Hide' : 'Show'} delivery detail for ${r.label}${hasConditions ? ', conditions set' : ''}`}>
                        Options
                        {hasConditions && <span aria-hidden data-conditions-dot className="size-1.5 rounded-full bg-primary" />}
                        <ChevronDown size={12} style={{ transform: isOpen ? 'rotate(180deg)' : undefined, transition: 'transform var(--duration-short)' }} />
                      </Button>
                    </div>
                    {isOpen && (
                      <div className="mt-m flex flex-col gap-m border-t border-outline-variant/40 pt-m">
                        <Field label="Where to deliver"
                          hint="Applies to Notify. Dashboard is always available; the others need their app.">
                          <div className="flex flex-col gap-1.5">
                            {doc.targets.map((t) => (
                              <label key={t} data-type="body-s" className="inline-flex items-center gap-2 text-on-surface-var">
                                <Checkbox checked={r.targets.includes(t)}
                                  ariaLabel={`Deliver ${r.label} to ${targetLabel(t, r)}`}
                                  // 🔴 ONE TARGET IN OR OUT, never this row's copy of the list.
                                  // Sending the whole list put this tab's copy back over what was
                                  // stored — so a tab opened before the phone turned push on
                                  // switched push off again with the next tick. The gateway applies
                                  // the edit to the rule as it is stored, and unticking the last
                                  // target leaves Dashboard there, as a rule with none reads back.
                                  onChange={(on) => save(r.key, { targets: on ? { add: t } : { remove: t } })} />
                                <span className={INERT_TARGETS.includes(t) ? 'text-on-surface-low' : undefined}>{targetLabel(t, r)}</span>
                              </label>
                            ))}
                          </div>
                        </Field>
                        <Field label="Sound"
                          hint="Played on an open device when a push for this kind arrives — silent unless you turn on sound cues (Settings → Appearance → Design → Personality).">
                          <Select value={r.sound ?? ''}
                            onChange={(v) => save(r.key, { sound: (v || null) as NotificationSound | null })}
                            options={SOUND_OPTIONS}
                            ariaLabel={`Sound for ${r.label}`} />
                        </Field>
                        <Field label="Escalate on keywords"
                          hint="A match upgrades a quieter mode to Notify — it does not add delivery targets you didn't choose.">
                          {/* The keyword added or removed — never the chips' copy of the list, and
                              never `name_mention` riding along from this row's copy either. */}
                          <ChipInput values={r.conditions.keywords}
                            onChange={(v) => {
                              const edit = keywordEdit(r.conditions.keywords, v)
                              if (edit) save(r.key, { conditions: { keywords: edit } })
                            }}
                            placeholder="add a keyword, Enter" ariaLabel="Add an escalation keyword" />
                        </Field>
                        {/* Same WCAG 2.5.3 fix as the other four, and the one the RUNTIME census could
                            not see: these rows live inside a collapsed per-kind section, so they are
                            absent from the initial DOM a page scan reads. The source sweep in
                            `design/toggleLabelInName.test.ts` is what caught it. */}
                        <Row label="Escalate on name mention" hint="Upgrade when the text mentions you by name.">
                          <Toggle on={r.conditions.name_mention}
                            onChange={(v: boolean) => save(r.key, { conditions: { name_mention: v } })}
                            label="Escalate on name mention" />
                        </Row>
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          </div>
        ))}
      </div>
    </Section>
  )
}

/** The one keyword a chip edit added or removed (`ChipInput` changes one per event), as the edit
 *  the gateway applies to the stored list — or `null` when nothing changed. */
function keywordEdit(before: string[], after: string[]): NotificationListEdit<string> | null {
  const added = after.find((k) => !before.includes(k))
  if (added !== undefined) return { add: added }
  const removed = before.find((k) => !after.includes(k))
  return removed !== undefined ? { remove: removed } : null
}

/** The digest schedule — a 5-field cron, validated server-side.
 *
 *  Kept beside the matrix because a `digest` mode with no schedule is a dead end: the
 *  notification goes into the queue and nothing drains it. */
export function DigestSchedule({ schedule, onSaved }: { schedule: string; onSaved: () => void }) {
  const [value, setValue] = useState(schedule)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const dirty = value.trim() !== schedule

  async function save() {
    setBusy(true); setErr('')
    try { await api.saveNotificationRules({ digest: { schedule: value.trim() } }); onSaved() }
    catch (e) { setErr(e instanceof Error ? e.message : 'Save failed') }
    finally { setBusy(false) }
  }

  return (
    <Section title="Daily digest">
      <Field label="Schedule" hint="Cron, in this computer's time. Default: 08:00 daily.">
        <div className="flex flex-wrap items-center gap-s">
          <div className="w-44">
            <TextInput value={value} onChange={setValue} size="sm" mono ariaLabel="Digest schedule" />
          </div>
          {dirty && <Button size="sm" onClick={save} disabled={busy} disabledReason={BUSY_REASON}>Save</Button>}
          {dirty && <Button size="sm" variant="ghost" onClick={() => { setValue(schedule); setErr('') }} disabled={busy} disabledReason={BUSY_REASON}>Cancel</Button>}
        </div>
      </Field>
      {err && <FieldError>{err}</FieldError>}
    </Section>
  )
}
