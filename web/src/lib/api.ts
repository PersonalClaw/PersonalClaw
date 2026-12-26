// PersonalClaw API client (web). Matches the real backend contract:
// root-relative /api paths, X-Session-Key header on every call, same-origin
// (cookie pc_token_<port> rides along via the dev proxy). See the composer
// API contract in docs.

import { forgetEverythingKept } from './browserStore'
import { apiVersionHeaders } from './apiVersion'
// Type only: the upload client itself is loaded on first use, by the three upload calls below.
import type { UploadProgress } from './chunkedUpload'
import { errEnvelope, errText } from './errText'
import { withFreshSignIn } from './freshSignIn'
import { withSecurityConsent } from './securityConsent'
import type { WorkPhase } from './workPhase'
import { isSignedOutRefusal, reportSignedOut, signedOutState } from './signedOut'
import { clearPair, pairFetch, pairSentWith } from './pair'
import { basedOn, type Revisioned } from './staleWrite'
import { activePersonaTheme } from '../design/personalities'
import { newMessageId } from './messageIds'

// Every request helper below spreads `SK`, so folding the API-version declaration
// into it is the SPA's ONE declaration site: the number lives only in
// `apiVersion.ts`, no call site carries it, and a gateway outside this bundle's
// supported window answers `400 api_version_unsupported` instead of failing later
// at a field that quietly changed shape.
const SK = { 'X-Session-Key': 'dashboard:ui', ...apiVersionHeaders }

/** An Error that carries the HTTP status AND the backend's typed error code, so callers can
 *  distinguish a genuine 404 (resource gone) from a transient network/5xx blip, and — within
 *  one status — which of several deliberate 404s this is. `.message` is unchanged (the
 *  backend's error text), so existing `catch(e => e.message)` callers are unaffected; only
 *  callers that branch read `.status`/`.code`.
 *
 *  🔑 `.code` is the field the panels needed and did not have. `http_errors.py` mints a
 *  DISTINCT code per meaning — `/api/evals/studies/{id}` answers 404 as `evals_disabled` (the
 *  switch is off) or `study_absent` (no such study) — and the status alone cannot tell
 *  them apart. Before this, a panel's only handle was the human sentence, which never
 *  contains the code, so every code branch was dead. `''` when the body carried no code. */
export class ApiError extends Error {
  status: number
  code: string
  /** The envelope's structured `error.detail`, or `undefined`. Same reason `.code` is here: a
   *  route that answers with more than a sentence had nowhere to put it, so the extra was
   *  discarded one line before every caller. `unknown` on purpose — a caller that knows its own
   *  route narrows it, and no other caller has to care. */
  detail?: unknown
  constructor(message: string, status: number, code = '', detail?: unknown) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.detail = detail
  }
}

/** The `ApiError` a failed response should become. A body is a one-shot stream, so the
 *  sentence and the code have to come out of the SAME read — hence one builder every thrower
 *  below calls, rather than `errText` here and a second parse somewhere else. Exported for the
 *  app SDK's client (`app/appSdk.tsx`), so an app page's failures are read by the same builder. */
export async function apiError(r: Response): Promise<ApiError> {
  const { message, code, detail } = await errEnvelope(r)
  if (isSignedOutRefusal(r)) {
    // This browser's session ended. Recorded ONCE for the whole tab (`lib/signedOut.ts`), so the
    // shell shows one signed-out screen with the gateway's sentence instead of every panel
    // failing on its own with a bare refusal.
    const reason = (detail as { reason?: unknown } | undefined)?.reason
    reportSignedOut({ message, code, reason: typeof reason === 'string' ? reason : '' })
    // An ending ends the sign-in's pair with it: cleared only while storage still holds the one
    // this request carried, and never for a request that was about a sign-in link (`lib/pair.ts`).
    const sent = pairSentWith(r)
    if (sent && !/[?&]token=/.test(r.url || '')) clearPair(sent)
  }
  return new ApiError(message, r.status, code, detail)
}

/** Once this tab is signed out, a request can only be refused — so none is sent. Every poll on
 *  every mounted panel would otherwise keep writing a denied row to the gateway's security log. */
function refuseIfSignedOut(): Promise<never> | null {
  const ended = signedOutState()
  return ended ? Promise.reject(new ApiError(ended.message, 403, ended.code)) : null
}

/** True when a rejection is this gateway's typed failure carrying exactly `code`.
 *
 *  Match on the code, NEVER on `.message`: the message is human copy that gets reworded, the
 *  code is the registry key `http_errors.py` declares. The four learning panels each hand-rolled
 *  `error.message.includes(code)`, which is false for every real response, so they shared one
 *  bug in four places — this is the one predicate they now share instead. */
export function hasApiCode(e: unknown, code: string): boolean {
  return e instanceof ApiError && e.code === code
}

/** True when sending the same request again could succeed — the one question a Retry must answer.
 *
 *  A 4xx is the gateway REFUSING this request (`room_member_limit`, `room_archived`, a validation
 *  error): the same request earns the same refusal, so a Retry for it can never succeed. A 5xx or a
 *  429 can clear on its own, and a rejection that is not an `ApiError` never got an answer at all
 *  (the network dropped it). */
export function isTransientFailure(e: unknown): boolean {
  if (!(e instanceof ApiError)) return true
  return e.status >= 500 || e.status === 429
}

/** Every write below says it will ask the owner when the gateway asks for their yes
 *  (`dashboard/consent_ask.py`). The question then comes back as a 200 marked
 *  `X-PersonalClaw-Consent-Asked` rather than a 400 the browser logs as a failed request, and `j`
 *  hands it on as the same `ApiError` (`confirmation_required`, the question in `.detail`) that
 *  `withSecurityConsent` answers. Nothing was written: the question is not a success. */
const ASKS_FOR_CONSENT = { 'X-PersonalClaw-Consent': 'ask' }

/** A trigger write's body, sent again with the owner's yes (`withSecurityConsent`): `confirm: true`,
 *  and what the question they answered showed of the workflow its action runs (`shown`), which the
 *  gateway holds that yes to (`triggers/grants.py`). The body as it is when they have not answered. */
const consented = (body: Record<string, unknown>, c: boolean, shown?: Record<string, unknown>) =>
  c ? { ...body, confirm: true, ...(shown ? { shown } : {}) } : body

async function j<T>(r: Response): Promise<T> {
  if (!r.ok || r.headers?.get?.('X-PersonalClaw-Consent-Asked') === '1') throw await apiError(r)
  return r.json() as Promise<T>
}

/** A read a page may abandon: aborting `signal` cancels the request, connection and all. A page that
 *  re-reads on its own schedule (after every turn, on a socket frame) aborts the read before it
 *  (`lib/useLatestRead`), so no read it no longer waits for keeps one of the browser's six
 *  connections to the gateway. */
export interface ReadOptions { signal?: AbortSignal }

/** `?look_in=…` for each place a Look in press names, or `''`: a request that names none reads
 *  only the places the owner turned on in Settings › Security. */
const lookInQuery = (places: string[]) => {
  const q = new URLSearchParams()
  for (const place of places) q.append('look_in', place)
  const text = q.toString()
  return text ? `?${text}` : ''
}

const get = <T>(p: string, opts: ReadOptions = {}) =>
  refuseIfSignedOut() ?? pairFetch(p, { headers: { ...SK }, ...(opts.signal ? { signal: opts.signal } : {}) }).then(j<T>)
// Every write may be answered "sign in again" — minting a credential, or making sign-in less strict,
// from a device that signed in more than ten minutes ago — and `withFreshSignIn` asks the owner and
// sends it once more (`lib/freshSignIn.ts`). `extra` carries a write's precondition —
// `basedOn(revision)` for a whole-document write (`lib/staleWrite.ts`) — and nothing else rides it.
const write = <T>(method: string, p: string, body?: unknown, extra?: Record<string, string>) =>
  refuseIfSignedOut() ?? withFreshSignIn(() => pairFetch(p, { method, headers: { 'Content-Type': 'application/json', ...SK, ...ASKS_FOR_CONSENT, ...extra }, body: body == null ? undefined : JSON.stringify(body) }).then(j<T>))
const post = <T>(p: string, body?: unknown, extra?: Record<string, string>) => write<T>('POST', p, body, extra)
const put = <T>(p: string, body?: unknown, extra?: Record<string, string>) => write<T>('PUT', p, body, extra)
const patch = <T>(p: string, body?: unknown, extra?: Record<string, string>) => write<T>('PATCH', p, body, extra)
// Resolves with the answer when the route sends one (a removal that says what it did, as an app's
// uninstall names the skills it kept), and with nothing otherwise.
const del = <T = void>(p: string) => refuseIfSignedOut() ?? withFreshSignIn(() => pairFetch(p, { method: 'DELETE', headers: { ...SK } }).then(async (r) => {
  if (!r.ok) throw await apiError(r)
  try { return (await r.json()) as T } catch { return undefined as T }
}))

/** The query of a skill's route: a file `path`, and the `agent` whose own copy it addresses. */
const skillQuery = (fields: { path?: string; agent?: string }): string => {
  const q = new URLSearchParams()
  if (fields.path) q.set('path', fields.path)
  if (fields.agent) q.set('agent', fields.agent)
  const text = q.toString()
  return text ? `?${text}` : ''
}

/** A memory route asked about one folder's memory (`?partition=<id>`, an id
 *  `memoryPartitions` lists), or about the memory every chat shares when `partition` is "". */
const inMemory = (path: string, partition = '') =>
  partition ? `${path}${path.includes('?') ? '&' : '?'}partition=${encodeURIComponent(partition)}` : path

/** App install/update: POST that returns the parsed body on ANY HTTP status.
 *  The scanner verdict + needs_consent are carried in the 400/409 body, so a
 *  thrown error would discard exactly what the install modal needs to show. Only
 *  a true network/parse failure rejects (as an ok:false result). */
async function _installReq(p: string, body: unknown): Promise<AppInstallResult> {
  try {
    const r = await pairFetch(p, { method: 'POST', headers: { 'Content-Type': 'application/json', ...SK }, body: JSON.stringify(body) })
    const data = await r.json().catch(() => null)
    // A request refused at the door (a `source` that is missing or not a string) answers the one
    // wire envelope, `{error: {code, message}}`: its sentence is the result's error, like every
    // other refusal the Store shows — never the object itself.
    const refused = data && typeof data === 'object' ? (data as { error?: unknown }).error : undefined
    if (refused && typeof refused === 'object') {
      const { message, code } = refused as { message?: unknown; code?: unknown }
      return { ok: false, name: '', error: String(message || code || `HTTP ${r.status}`), needs_consent: false, scan: null }
    }
    if (data && typeof data === 'object') return data as AppInstallResult
    return { ok: false, name: '', error: `HTTP ${r.status}`, needs_consent: false, scan: null }
  } catch (e) {
    return { ok: false, name: '', error: String((e as Error)?.message || e), needs_consent: false, scan: null }
  }
}

/** The knowledge store serializes `tags` as a JSON string; normalize to an array
 *  so the UI can map over it. Defensive against already-array or absent values. */
// ── types ──
/** A saved custom theme = a named color identity, persisted server-side under
 *  config_dir()/themes and shareable across browsers/surfaces. `dark`/`light`
 *  map CSS color-token varNames (design/tokenRegistry ColorTokens) → hex. */
export interface ThemeSummary { slug: string; name: string; emoji: string; created_at: string }
export interface ThemeRecord extends ThemeSummary {
  dark: Record<string, string>
  light: Record<string, string>
}
// A type, not an interface: "Update theme" re-applies a refused save field by field
// (`rebaseRecord` in lib/staleWrite.ts), which takes a plain record.
export type ThemeWrite = {
  name: string; emoji?: string
  dark: Record<string, string>
  light: Record<string, string>
}
// Live channel runtime: connection state + health (distinct from the Providers
// enable/config surface — this is whether the transport is actually connected now).
export interface ProviderHealth {
  name: string
  breaker_state: 'closed' | 'open' | 'half_open'
  consecutive_failures: number
  calls: number
  passed: number
  failed: number
  pass_rate: number | null
  p50_ms: number
  p90_ms: number
  p99_ms: number
  failure_modes: Record<string, number>
  degraded: boolean
}

// The SAME model-call audit regrouped by the SUBSYSTEM that asked.
// The per-provider rows above cannot answer "is my expensive background pass alive?": four
// unattended subsystems share one provider and one `background` use case, so a learning pass
// that dies every time is invisible inside a healthy provider's aggregate. `name` is one of
// the closed caller vocabulary (`guardrails/audit.CALLERS`) or `(unattributed)`.
export interface CallerHealth {
  name: string
  calls: number
  passed: number
  failed: number
  pass_rate: number | null
  p50_ms: number
  p90_ms: number
  p99_ms: number
  failure_modes: Record<string, number>
  dollars_est: number
}

/** An action provider's registry name: what a trigger or hook DISPATCHES, and the key the
 *  autonomy ladder declares a rung under. Its own type because a tool can have the very same
 *  name — `bash` is the chat's shell tool and also an action provider — and a tool's name must
 *  not be usable where a provider is meant (`lib/rungs.providerRungIndex`). */
export type ActionProviderName = string & { readonly __actionProvider: true }

// The earned-autonomy ladder. One row per DECLARED action
// type: the rung it resolves at, where that rung came from (`authority`), the recomputed
// track record, and whether the next rung has been earned. Nothing here is editable in
// place — a rung changes through `autonomyGrant` (a click) or `autonomyDemote`.
export interface AutonomyType {
  key: string
  floor: string
  ceiling: string
  leaves_machine: boolean
  providers: ActionProviderName[]
  /** The rung an automated run of it takes (nobody watching): the route the dispatch seams give a
   *  trigger fire or a hook's action, so the rung the security log records its runs at. */
  resolved_rung: string
  granted_rung: string
  /** Granted higher than it currently resolves, because the incident kill switch is on. */
  held_by_incident: boolean
  /** WHY this type runs at this rung, in one server-composed sentence. */
  authority: string
  granted_at: string
  evidence_window: string
  demotions: Array<{ at: string; cause: string; cooldown_until: string }>
  eligible: boolean
  next_rung: string
  /** The derived track record, or what is missing from it. Always populated. */
  record: string
  clean_approvals: number
  rejections: number
  observed_days: number
  cooldown_until: string
}
/** One executed `auto_with_undo` action. `reversed_at` empty = the undo is still offered. */
export interface AutonomyReversal {
  id: string
  action_type: string
  rung: string
  label: string
  created_at: string
  reversed_at: string
}
export interface AutonomyLadder {
  rungs: string[]
  /** Server-owned wording per rung, so a chip and a proposal cannot disagree. */
  rung_meta: Array<{ key: string; label: string; hint: string }>
  incident_active: boolean
  types: AutonomyType[]
  reversals: AutonomyReversal[]
}

// External Access — the shared inbound seam.
export interface ExternalAccessSurface {
  surface: string
  enabled: boolean
  allow_remote: boolean
  /** Whether a usable (≥32-byte, non-reserved) token is configured. Never the token. */
  token_configured: boolean
  /** WHY the token is unusable, when it is — the refusal's own reason string. */
  token_problem: string
  /** Whether the configured token still works: `expired` / `revoked` / `replaced` refuse THAT
   *  token while the surface stays on for registered clients, and `unavailable` means the record
   *  of token lifetimes can't be read, so every surface token is refused. Absent with no token. */
  token_state?: 'live' | 'expired' | 'revoked' | 'replaced' | 'unavailable'
  /** When the configured token stops working (epoch seconds; 0 when unknown). */
  token_expires_at?: number
  /** True for the control bridge and the capture proxy, which ignore `allow_remote` by
   *  construction: neither ever takes a caller on another machine. */
  loopback_only: boolean
  /** The control bridge only: whether its listener is up. It starts with the gateway, so one
   *  turned on while the gateway runs listens from the next start. Absent for every other surface,
   *  which serves from the next request. */
  listening?: boolean
}
export interface ExternalAccessClient {
  client_id: string
  label: string
  surfaces: string[]
  /** Pinned agent — a request naming a different one is refused, never substituted. */
  agent: string
  tools: string[]
  scope: Record<string, unknown>
  rate_overrides: Record<string, unknown>
  /** Whether its requests to the OpenAI-compatible API continue one conversation per `user` value
   *  (or `X-PersonalClaw-Session` header), or are each answered as if it were the first. */
  persistent_sessions: boolean
  disabled: boolean
  created_at: string
  last_seen_at: string
  /** When its token stops working (epoch seconds): at most 90 days after it was issued. */
  expires_at: number
  /** Derived from `inbound_audit.jsonl`, not a stored counter. */
  requests_seen: number
  refusals_seen: number
  // 🔴 No `token_hash`. The server does not send it; see handlers/external_access.py.
}
export interface ExternalAccess {
  /** The master kill switch. Off means all five surfaces are unmounted. */
  enabled: boolean
  /** An active incident refuses every inbound request with 503, whatever the switches say. */
  incident_active: boolean
  public_url: string
  caps: {
    rate_rps?: number
    rate_burst?: number
    rate_concurrent?: number
    auto_disable_after_breaches?: number
    capture_retention_days?: number
    /** Hosts the capture proxy may forward to. EMPTY DENIES EVERYTHING — it is an
     *  exclusive allow-list, so this is the one cap whose default breaks its surface. */
    capture_upstream_allowlist?: string[]
  }
  surfaces: ExternalAccessSurface[]
  clients: ExternalAccessClient[]
}

// Doctor — the tiered read-only health report.
export interface DoctorProbe {
  id: string
  capability: string
  tier: number
  title: string
  ok: boolean
  detail: string
  evidence: Record<string, unknown>
  fix_id?: string
  /** A failure's other half when no Fix repairs it: one sentence saying so and what to do. */
  remedy?: string
}
export interface DoctorCapability {
  ok: boolean
  tier: number
  probes: DoctorProbe[]
}
export interface DoctorReport {
  ok: boolean
  core_ok: boolean
  worst: string
  restart_suggested: boolean
  capabilities: Record<string, DoctorCapability>
  skipped_capabilities: string[]
  generated_at: number
}

// No-model degraded mode.
export interface DegradedSurface {
  surface: string
  /** What the user calls the surface (the contract's `label`): the only name to show for it. */
  label: string
  available: boolean
  floor: string
  backlog: number
  use_cases: string[]
  /** False when the surface is down because no model is chosen for a use case it needs (an
   *  instance saved without a Default Model, nothing bound) — waiting on a choice, not degraded. */
  model_chosen: boolean
  /** What an unavailable surface waits on, as one sentence — the one its notice says: that no
   *  model is chosen, or why the chosen one cannot serve. `null` on an available surface. */
  problem?: string | null
  /** A capability most setups never turn on (Transcription needs a speech-to-text app). With no
   *  model chosen for it, it is off by choice, not waiting on one. */
  optional?: boolean
}
/** One scheduled backup job's last run + whether it's due. */
export interface DurabilityJob {
  last_run: number   // epoch seconds; 0 = never run
  due_in_secs: number
  due: boolean
}
/** Why a job's last run failed, in the server's words (the same sentence the Doctor and the
 *  failure note say), what to do about it, and how long it has lasted. */
export interface DurabilityRunProblem {
  /** The export and the snapshot: `unwritable` · `disk_full` · `left_out` (the export) · `error`.
   *  Sync: `passphrase` · `salt` · `pull` · `push` · `refused` · `error`. */
  code: string
  message: string
  remedy: string
  /** Epoch seconds of the first failed run in this streak. */
  since: number
  /** Failed runs in a row. */
  failures: number
}
/** What the last RUN of a job did, for the jobs the Backups page shows a run of (the export, the
 *  snapshot and sync). `last_run` is then the last run that HAPPENED, a failed one included and a
 *  skip not, and `ok` its outcome: `null` until a run has happened. `due` still follows the
 *  schedule: a failed export or snapshot stays due, and is tried again at the next check. */
export interface DurabilityRunOutcome {
  ok: boolean | null
  /** Epoch seconds of the last run that worked; 0 = none has. It stays beside a failure. */
  last_success: number
  problem: DurabilityRunProblem | null
}
export interface DurabilityExportJob extends DurabilityJob, DurabilityRunOutcome {}
/** The snapshot job also keeps the report of its last run that worked: the archive it made, each
 *  snapshot it removed and why, and the verified one it kept (`''` before one has). `newest` is
 *  the newest snapshot in `folder`, what a restore can bring back whatever the last run did;
 *  `null` when the folder holds none. */
export interface DurabilitySnapshotJob extends DurabilityJob, DurabilityRunOutcome {
  detail: string
  folder: string
  newest: { name: string; taken_at: number } | null
}
/** The sync leg of the schedule. `transport` is the CONFIGURED transport's provider
 *  name — empty means none is chosen, which is why "no conflicts" on this instance means
 *  "sync never ran" rather than "sync is healthy". `encrypted` is the RESOLVED verdict for
 *  that transport, not the `encrypt` tri-state, so the panel can answer "are my bytes
 *  readable in that store?" instead of echoing "auto".
 *
 *  Its run (`DurabilityRunOutcome`) is the other jobs' shape; `due` follows the schedule, skips
 *  included. The passphrase travels as a credential NAME and a presence flag, never a value. */
export interface DurabilitySyncStatus extends DurabilityJob, DurabilityRunOutcome {
  enabled: boolean
  transport: string
  encrypt: 'auto' | 'on' | 'off' | string
  encrypted: boolean
  /** Why the latest scheduled attempt did no work; '' when it ran. */
  skipped: string
  passphrase_credential: string
  passphrase_stored: boolean
  /** Whether the chosen transport removes this machine's copies a newer one replaced; `null`
   *  while it isn't installed and enabled, so nothing is known of it. */
  removes_old_copies: boolean | null
  /** How long the copy before the newest stays after the newest lands, in seconds. */
  keeps_previous_secs: number
  /** Why the last run that went through could not remove the copies a newer one replaced;
   *  '' when it could, or had none to remove. */
  removal_failed: string
}
export interface DurabilityStatus {
  enabled: boolean
  export: DurabilityExportJob
  snapshot: DurabilitySnapshotJob
  drill: DurabilityJob
  sync: DurabilitySyncStatus
}
/** One both-sides-edited divergence awaiting a decision. Both versions travel so the
 *  reviewer can see what they are choosing between; `proposal` is the drafted merge, and
 *  `null` with a `proposal_error` is a draft that was attempted and failed — not a merge
 *  that is still coming. */
export interface DurabilityConflict {
  id: string
  entry_id: string
  entity_id: string
  domain: string
  surface: string
  ancestor_sha: string
  local_sha: string
  remote_sha: string
  local_row: Record<string, unknown>
  remote_row: Record<string, unknown>
  detected_at: string
  status: string
  proposal: Record<string, unknown> | null
  rationale: string
  proposed_at: string
  proposal_error: string
  resolution: string
  resolved_at: string
  /** What taking the other machine's version (or the drafted merge) makes of it here, for a store
   *  that brings another machine's rows in by a rule — an automation arrives switched off. `''` when
   *  the version is written as it is. */
  arrival: string
  /** Which side is a delete the other side's edit was never seen by: `'here'` (this machine
   *  deleted it), `'there'` (the other machine did), `''` for two edits. A delete has nothing to
   *  merge, so no merge is drafted for one. */
  deleted: '' | 'here' | 'there'
}
/** One tracked state tree in the time-travel history. */
export interface DurabilityHistoryRoot {
  id: string
  label: string
  worktree: string
  exists: boolean
  commits: number
  memory: boolean
}
export interface DurabilityHistoryStatus {
  enabled: boolean
  git: boolean
  dir: string
  roots: DurabilityHistoryRoot[]
}
/** `unattended` is the "what changed while I slept" flag — the commit's writes came
 *  from a scheduled or background surface, not from someone at the dashboard. */
export interface DurabilityHistoryEntry {
  sha: string
  short: string
  at: number
  subject: string
  surface: string
  unattended: boolean
}
export interface DurabilityHistoryTimeline {
  root: string
  label: string
  commits: number
  entries: DurabilityHistoryEntry[]
  forward_refs: { ref: string; sha: string; at: number }[]
}
/** `rendered: false` means the diff exceeded the server's render budget: it is listed
 *  with its size, never silently shown as empty. */
export interface DurabilityHistoryDiffFile {
  path: string
  status: string
  bytes: number
  rendered: boolean
  diff: string
}
export interface DurabilityHistoryPreview {
  operation: 'rollback' | 'revert'
  root: string
  target: string
  head: string
  files: DurabilityHistoryDiffFile[]
  commits_rolled_away: number
  reversible: boolean
  /** The NORMALIZED subset this preview was taken over, repo-relative; `[]` means the whole
   *  root. Echoed back by the server rather than reflected from the request, because it is
   *  the set a confirming call must match — see `durabilityHistoryApply`. Optional only so a
   *  server that predates the subset still types: absent and `[]` both mean whole-root. */
  paths?: string[]
}
/** Phase one of the two-phase contract: the preview, plus the `expected_head` a
 *  confirming call must echo. There is no way to apply without first holding this. */
export interface DurabilityHistoryPreviewResponse {
  confirmed: boolean
  expected_head: string
  preview: DurabilityHistoryPreview
}
export interface DurabilityHistoryResult {
  ok: boolean
  operation: string
  root: string
  head: string
  prior_head?: string
  prior_ref?: string
  reverted?: string
  reload_required: boolean
  /** What was actually operated on, `[]` for the whole root — so a result can be read back as
   *  "these files moved", not just "something moved". */
  paths?: string[]
}
export interface DurabilityConflicts {
  conflicts: DurabilityConflict[]
  truncated: boolean
  counts: {
    total: number
    needs_review: number
    /** Unresolved count per review surface — what the per-surface routing actually did. A
     *  panel showing only its own surface still has to report what waits elsewhere. */
    by_surface: Record<string, number>
    selected: number
  }
  surfaces: { memory: string; knowledge: string; durability: string }
  sync: { enabled: boolean; transport: string; configured: boolean }
}
/** Which version of a conflicted row to write. `accept_proposal` refuses when no merge was
 *  drafted rather than falling back to another version. */
export type DurabilityConflictChoice = 'keep_local' | 'take_remote' | 'accept_proposal'
/** Per-domain counts recorded INSIDE an archive's manifest. `null` means the
 *  archive recorded none (it predates MANIFEST v3) — which is NOT the same as an empty
 *  archive, so it must render as "not recorded" rather than as zeros. */
export type DurabilityDomainCounts = Record<string, { files: number; bytes: number; rows: number }>
/** The last restore drill's verdict. `ok: null` = ran, but the outcome was not recorded
 *  (a stamp that predates outcome recording). Never render an unknown outcome as a pass. */
export interface DurabilityDrill {
  ran: boolean
  ok: boolean | null
  at: number
  detail: string
  archive: string
  databases_checked?: number
}
export interface DurabilityArchive {
  id: string
  name: string
  taken_at: string
  size: number
  /** False = the CURRENT retention tiers would prune this one on the next pass. */
  retained: boolean
  /** True = the tiers would remove it, and it stays because it is the newest snapshot a restore
   *  drill verified while every newer one is unverified — until a newer one passes a drill. */
  held: boolean
  domains: DurabilityDomainCounts | null
  /** Present on the archive the last drill exercised, and on the newest one a drill passed on. */
  validate: DurabilityDrill | null
}
/** The last drill, and whether the file it checked is still on disk: `null` when the record
 *  names no file. A pass on a file that is gone verifies none of the snapshots listed. */
export interface DurabilityLastDrill extends DurabilityDrill {
  on_disk: boolean | null
}
export interface DurabilityArchives {
  directory: string
  archives: DurabilityArchive[]
  would_prune: string[]
  tiers: { daily: number; weekly: number; monthly: number }
  last_drill: DurabilityLastDrill
}
export interface DurabilityJobResult {
  job: string
  ok: boolean
  /** The REASON this job did no work, or `''` if it ran. Non-empty is not a failure —
   *  usually a concurrent run held the single-flight lock, or there was nothing to do
   *  (e.g. no snapshot to drill yet). It is a string, not a flag, so the reason can be
   *  shown instead of a bare "skipped". */
  skipped: string
  detail: string
  duration_secs: number
  extra?: Record<string, unknown>
}
/** One measure over the last minute and the last ten, in milliseconds (`GET /api/resilience/loop`). */
export interface WaitFigures {
  /** Seconds since this measure's last sample, or `null` before its first. */
  last_sample_s_ago: number | null
  now_ms: number; p50_ms: number; p95_ms: number; max_1m_ms: number; max_10m_ms: number
}
/** How long the gateway kept work waiting: its event loop's lag and its default worker pool's wait. */
export interface LoopGauge {
  /** The gauge is measuring now. When it is not, its figures are an emptied window's zeros. */
  sampling: boolean
  sampled_every_ms: number
  running_for_s: number
  loop_lag: WaitFigures
  pool_wait: WaitFigures
  pool: { workers: number; started: number; queued_now: number; queued_max_1m: number; queued_max_10m: number }
  cpu_count: number
}
export interface DegradedReport {
  surfaces: DegradedSurface[]
  degraded: string[]
  /** The last MEASURED connection of the instance chat is bound to — read from the gateway's
   *  cache, never probed by this report — or `null` when nothing has been measured. `available`
   *  on a surface only says a model RESOLVES, which makes no network call, so a bound provider
   *  that is down still reads available there; this is the field that knows. */
  chat_provider?: ChatProviderConnection | null
}

// Confirm-gated fixes + surfacing simulator.
export interface DoctorFix {
  id: string
  title: string
  impact: string
  preview: string
}
export interface SurfacingCandidate {
  key: string
  kw_score: number
  sem_score: number
  threshold_kw: number
  threshold_sem: number
  negated: boolean
  included: boolean
  reason: string
}

// The automation would-execute description — five facts,
// each read from a shipped resolver server-side. `epoch`/`at` are empty when the trigger
// has no next fire at all (a `manual` or expired row), which is a THIRD state distinct from
// armed and computed: `source` is what tells them apart, so read it rather than truthiness on
// `at`.
export interface AutomationNextFire {
  cadence: string
  at: string
  epoch: number | null
  source: 'armed' | 'computed' | 'none'
  armed: boolean
}
export interface AutomationActionConfig {
  provider: string
  config: Record<string, unknown>
  vars: Record<string, unknown>
  // Secret KEYS the config references. The values are never resolved by a preview, so this is
  // the honest answer to "which credential does this use?".
  secret_refs: string[]
  rendered: string
  render_error: string
}
export interface AutomationCapabilityGrants {
  declared: Record<string, string[]>
  requested: Record<string, string[]>
  // What still needs an explicit opt-in after the read-only default has been applied.
  needs_fence: Record<string, string[]>
  refused: { key: string; value: string; reason: string }[]
  granted: boolean
}
export interface AutomationObserveMode {
  provider: string
  provider_known: boolean
  supported: boolean
  // `observe` = a real observe-mode run is possible (the spawn-based LLM providers);
  // `preview` = this provider has no observe mode, so we describe instead.
  mode: 'observe' | 'preview'
  executed: boolean
  ok: boolean
  detail: string
  gate_plan: { enforced?: string[]; bypassed?: string[]; dry_run?: boolean; executes?: boolean }
}
export interface AutomationWouldExecute {
  trigger: {
    id: string; name: string; kind: string; enabled: boolean; state: string; ok: boolean
    issues: { path: string; message: string; severity: string; closest: string }[]
  }
  next_fire: AutomationNextFire
  action_config: AutomationActionConfig
  session_key: { key: string; declared: string; mode: 'pinned' | 'conversation' | 'fresh' }
  capability_grants: AutomationCapabilityGrants
  observe_mode: AutomationObserveMode
  dry_run: boolean
}

// Health-scored remediation engine.
export interface RemediationJobRow {
  id: string
  status: string
  cost: number
  detail?: string
  error?: string
}
export interface RemediationRun {
  ts: number
  score_before: number
  score_after: number
  jobs: RemediationJobRow[]
  stopped_reason: string
}
export interface RemediationSnapshot {
  score: number
  target_score: number
  /** `blocked_by` is the actionable half of `reachable`: one sentence naming the missing
   *  prerequisite, produced by `Deficit.blocked_by` and non-empty exactly when `reachable`
   *  is false. Without it a surface can say no more than "not fixable yet", which reads as
   *  "the system will get to it" for a deficit nothing will ever get to. `title` is the label
   *  when the key is not one — a failed Doctor check (`check:<probe id>`) carries its probe's. */
  deficits: { key: string; title: string; count: number; penalty: number; reachable: boolean; blocked_by: string }[]
  plan: RemediationJobRow[]
  recent_runs: RemediationRun[]
}

/** `state` is the channel's own answer — `ready`, `offline` (nothing to connect with) or `error` —
 *  or `starting`, the gateway's while it starts the channel's receiver (then one of the three). */
export interface ChannelHealth { state: string; detail?: string }
/** Who core reaches the owner as on a channel, and which key that id came from: `channel` (its
 *  own) or `shared` (the one key every channel wrote before each had its own — it may hold another
 *  platform's id). An empty `id` means nothing core sends the owner reaches anyone there. `name` is
 *  the name the channel's trust list knows them by (the owner's own entry; `''` when it holds none). */
export interface ChannelOwnerRef { id: string; source: 'channel' | 'shared' | ''; name: string }
export interface ChannelRuntime {
  name: string; display_name: string; connected: boolean
  /** `owner_pairing`: the owner can pair this channel from its Configure page. */
  capabilities?: Record<string, unknown> & { owner_pairing?: boolean }
  health: ChannelHealth
  /** The app the channel came from (`telegram-channel`); `''` for the in-app Web UI. */
  app?: string
  /** Absent on the Web UI, which has no owner to reach. */
  owner?: ChannelOwnerRef
}
/** An owner pairing: live (`active`, until `expires_at`, with `attempts_left` wrong codes before
 *  it is cancelled) or how the last one ended. Never carries the code. */
export interface ChannelOwnerPairing {
  active: boolean
  expires_at: string
  attempts_left: number
  ended: '' | 'paired' | 'expired' | 'cancelled' | 'too_many_attempts'
  ended_at: string
}
export interface ChannelOwnerStatus {
  channel: string
  display_name: string
  owner_id: string
  /** The name the channel knows its owner by; `''` when it knows none. */
  owner_name: string
  source: ChannelOwnerRef['source']
  pairing_supported: boolean
  /** How the owner sends the code on this channel when it is not a DM to the bot (a mail to the
   *  mailbox, say), in the channel's words; absent or "" for the page's own sentence. */
  pairing_hint?: string
  pairing: ChannelOwnerPairing
}
/** One approved sender on a channel. `provider` is an opaque runtime key the transport
 *  picked ("telegram", "slack", "email") — NOT the app name, which carries a `-channel` suffix.
 *
 *  `added_at` is an ISO-8601 STRING, not epoch seconds like `DeviceRec.minted_at` — the trust
 *  store writes `datetime.isoformat()`. An empty string means the store had no timestamp and
 *  must render as a distinct word, never as the epoch or as today.
 *
 *  `via` is provenance: `owner` (the owner clicked Allow on the unknown-sender notification) or
 *  `pairing` (the sender redeemed an 8-digit code). It is rendered, not assumed — an
 *  unrecognized value renders as itself. */
export interface ChannelTrustSender {
  sender_id: string
  name: string
  added_at: string
  via: string
  /** The owner core keeps for this channel: Revoke on this row unpairs them. */
  owner?: boolean
}
export interface ChannelTrustChannel { channel_id: string; name: string; added_at: string }
/** An untracked group that messaged the agent (newest first). Its messages were refused; the
 *  page offers Track for it. */
export interface ChannelTrustSeenChannel { channel_id: string; name: string; last_seen: string }
/** Someone who messaged the agent and isn't paired (newest first): every message of theirs the
 *  gate refused, counted since `since`, the last at `last_seen`. Never what they wrote. */
export interface ChannelTrustSeenSender { sender_id: string; name: string; since: string; last_seen: string; count: number }
/** A provider's whole trust posture. NEVER carries the pairing code or its hash — only whether
 *  one is outstanding (`pairing_active`) and when it dies. `display_name` is the channel's own
 *  name for itself; `registered` is whether that channel is set up now. */
export interface ChannelTrustProvider {
  provider: string
  display_name: string
  registered: boolean
  policies: { dm: string; group: string }
  allowed_senders: ChannelTrustSender[]
  seen_senders: ChannelTrustSeenSender[]
  tracked_channels: ChannelTrustChannel[]
  seen_channels: ChannelTrustSeenChannel[]
  pairing_active: boolean
  pairing_expires_at: string
  /** What the channel declares it can do, which its section is worded by. `groups`: it carries
   *  group conversations. `speaks_as_owner`: it sends as you, from your own account, so a
   *  stranger is sent nothing and their message waits in your Inbox. `pairing_hint`: how someone
   *  sends it a code, in the channel's words, when it is not a DM to a bot (`''` for the page's). */
  groups: boolean
  speaks_as_owner: boolean
  pairing_hint: string
}
export interface ChannelTrust {
  providers: ChannelTrustProvider[]
  dm_policies: string[]
  group_policies: string[]
  default_dm_policy: string
  default_group_policy: string
  pairing_code_ttl_secs: number
}
/** A sender's pairing code, shown ONCE: the answer to minting it is the only place it exists. */
export interface ChannelSenderPairing { code: string; expires_at: string; ttl_secs: number }
// A background subagent (from /api/spawn) — spawned by a cron/loop/Slack/agent.
// `title` is what the run is called — a trigger's run by its trigger's name or instruction; "" for
// a run nobody named, which reads by its task.
export interface SpawnedAgent { id: string; task: string; title?: string; done: boolean; parent?: string; agent?: string; started?: number; result?: string; error?: string
  /** When a finished one ended, epoch seconds: its start plus how long it ran. */
  ended?: number }
/** One subagent as `GET /api/spawn/{id}` reads it: running (its turns, latest call and elapsed
 *  seconds) or ended (its report, its error, and whether it was stopped rather than failed). */
export interface SpawnedAgentStatus { id: string; task: string; title?: string; agent?: string; done: boolean; started?: number; result?: string; error?: string; stopped?: boolean; turns?: number; last_tool?: string; elapsed?: number }
// A knowledge item scored for chat-context injection (from search-for-context),
// carrying its token cost so the picker can budget. It also carries the per-item citation
// locator (source_type/section/line_range/deep_link) so a card can deep-link + cite
// where in the source the match sits; all optional (null for a structureless type).
export interface KnowledgeContextCard {
  id: string; title: string; provider?: string; match_type?: string; tokens: number; summary?: string
  /** The matched PASSAGE. `search_for_context` has always sent it (it is the text the
   *  composer injects) but it was missing from this interface, so the one thing a
   *  retrieval card exists to show was untypeable. The knowledge try-one reads it. */
  content?: string
  source_type?: string | null; section?: string | null; line_range?: [number, number] | null; deep_link?: string | null
}
export interface KnowledgeContextResult { query: string; results: KnowledgeContextCard[]; total_tokens: number; max_tokens: number }

export interface LexiconTerm { id: string; canonical: string; aliases: string[]; entity_type: string; weight: number; source: 'graph' | 'manual' | 'learned' | string; enabled: boolean }
export interface LexiconCorrection { id: string; heard: string; meant: string; count: number; auto_apply: boolean; last_seen: string }
// An MCP server available to an agent (from /api/mcp/active).
export interface McpActiveServer { name: string; enabled: boolean }
// A lifecycle hook in effect (redacted view from /api/agent-hooks).
export interface AgentHook { command: string; matcher?: string; source?: string }
/** A hook the agent CLI would run that it leaves out until the owner allows it
 *  (`agent.user_hooks_waiting`): a new script, or one whose file changed since the owner's yes.
 *  `seal` names the file as the page read it, so Allow is refused (409) if it changed since. */
export interface WaitingAgentHook { event: string; command: string; matcher: string; seal: string }
export interface AgentProvider {
  name: string; provider_id: string; type: string; ready: boolean; state: string; detail: string
  /** The runtime's name as every surface says it — its app's name for it in the Store ("Kiro
   *  CLI"), the one the chat's sentences use (`runtime_tests.runtime_label`). */
  label?: string
  /** When the user's last Test of this runtime ran (ISO-8601), or `null` when nobody has. */
  tested_at: string | null
}
export interface DiscoveredAgent {
  id: string; name: string; runtime: string; description: string; provider_agent: string; reasoning_effort: string; models: string[]
  // Backend-declared reasoning-effort options ({value,label}), verbatim. Empty =
  // runtime has no effort axis → composer hides the reasoning control.
  supported_efforts?: { value: string; label: string }[]
}
export interface ModelItem {
  name: string; model_name: string; description: string; provider: string
  /** The reasoning-effort levels the model takes, as its provider's record declares them. Absent
   *  when it declares none, and then the composer offers it no effort choice. */
  efforts?: string[]
  /** Whether the model's vendor may train on what is sent to it (`AvailableModel`'s field): a
   *  private chat's picker offers a `true` model disabled. */
  trains_on_inputs?: TrainsOnInputs
  trains_on_inputs_source?: TrainingSource
}
/** Whether a model's vendor may train on what is sent to it: `true`, `false`, or `null` when
 *  nothing declares it, which is never read as "does not train". */
export type TrainsOnInputs = boolean | null
/** Who says so: the model runs on this computer, the app that ships it says, or nobody (`''`). */
export type TrainingSource = 'this_machine' | 'app' | ''

// App Platform
// An app's declared permission scope, exactly as `Permissions.to_dict()` emits it
// (apps/manifest.py) — every key that dict can carry must be declared here, or the
// consent UI cannot disclose it (that was the defect: `appMessaging` reached
// the browser and was dropped on the floor). All of these are enforced server-side
// EXCEPT `network`, which is declaration-only — the gateway has no per-app egress
// chokepoint (provider code is imported in-process). The consent UI must therefore
// render `network` as advisory and outside the enforced list; see `PermissionList` in
// pages/apps and docs/security/limitations.md §2.
/** What an app's agent work may use (`permissions.agent`, `apps/agent_tiers`): `text`
 *  hands the model the task the app sends and nothing else, with no tools; `read` is an agent
 *  with read-only tools; `tools` an agent with your tools, each call that needs approval asking
 *  you. No tier approves the app's calls. */
export type AgentTier = 'text' | 'read' | 'tools'

export interface AppPermissionsWire {
  api?: string[]; events?: string[]; mcpTools?: string[]
  // #3501: `memory` is a boolean grant, not a tier. It was `"" | "app-scoped" | "shared"`
  // and `app-scoped` granted nothing on any path (the gateway checked for `"shared"`), so
  // the consent bullet interpolated a tier name the user was told they had approved and
  // that the gateway never honoured. One grant, absent when not held.
  storage?: boolean; network?: boolean; memory?: boolean; cron?: boolean
  // The tier an app's agent work runs at, absent when it runs none. Enforced where the work
  // runs: a task asking for a wider one is refused, and the run is held to it.
  agent?: AgentTier
  // Apps this app may send a brokered message to (exact name, or a
  // trailing-`*` prefix pattern). Enforced — `POST /api/apps/message` is the only
  // app-to-app path and refuses an undeclared target 403 + SEL. Absent = may message
  // no app at all (deny by default), which the consent UI states rather than implies.
  appMessaging?: string[]
  // Consented cross-app read-only file sharing (the mirror of `appMessaging`).
  // `storageShared` = this app opts IN to exposing its own data dir to a reader;
  // `storageRead` = the apps whose data THIS app reads (exact name or trailing-`*`
  // prefix). Enforced where storage is granted — the backend is mounted each granted
  // sharer's data dir READ-ONLY as `PERSONALCLAW_APP_SHARED_DIR_<SHARER>`, and a read is
  // granted only when both halves are declared (double-declaration, deny by default).
  // Writes stay broker-only (`appMessaging`). Absent = shares/reads nothing.
  storageShared?: boolean
  storageRead?: string[]
  // Native desktop capabilities this app may reach THROUGH the gateway (apps
  // never touch Electron IPC). Enforced — `/api/desktop/*` refuses an undeclared
  // capability 403 + SEL `desktop.capability_denied`. Exact names only, no wildcard.
  // Absent = no native reach at all, which the consent UI states rather than implies.
  desktop?: string[]
  // Proposal kinds this app may raise into your inbox. Enforced —
  // `POST /api/inbox/proposals` 403s a kind that is not declared here, and an app can
  // never propose a callback into ANOTHER app. Absent = it may raise no proposal at all,
  // which the consent UI states rather than implies.
  proposals?: AppProposalKindWire[]
  // The two grants that are NOT enforced yet, and must not be shown as if they
  // were. `backgroundTasks` = the app may run a long-lived supervised worker;
  // `eventSubscriptions` = typed platform events it subscribes to (the platform's event
  // registry owns the names — exact matches, no wildcard). Neither runtime exists today,
  // so nothing hosts a worker and no platform event is delivered to any app, declared or
  // not. They are disclosed because the declaration is a STANDING grant: it goes live
  // with no second prompt once that support ships. `PermissionList` puts them under
  // "declared, not yet in effect", never among the enforced bullets.
  backgroundTasks?: boolean
  eventSubscriptions?: string[]
  // The app may add reply styles (its `_entity: style` files). Enforced: without it none of them
  // load (`apps/prompt_seed`); with it, each is held to the floor your own styles are and shows in
  // the picker named with the app.
  replyStyles?: boolean
  // The owner's settings this app reads and writes through `/api/config` — exact dotted field
  // paths (`voice.echo_filter_enabled`). Enforced: `GET /api/config/personalclaw` returns only
  // these to the app, and a write to any other setting is refused 403 + SEL. A security setting
  // can never be listed (the manifest fails to install). Absent = it reads and writes none.
  config?: string[]
}
/** One declared proposal kind. `kind_suffix` is namespaced under the app at
 *  registration (`app:<name>` / `proposal:<suffix>`); `label` is what the user sees. */
export interface AppProposalKindWire { kind_suffix: string; label?: string }
// One native capability's state as the desktop shell reported it. `granted`
// mirrors macOS's own vocabulary so nothing is translated on the way through.
// `requestable` is false when THIS PROCESS cannot raise the OS prompt (macOS exposes
// no API to ask for Screen Recording, and none to read notification authorization) —
// the UI must then point at System Settings instead of offering a dead button.
export interface DesktopCapabilityWire {
  available: boolean
  granted: 'granted' | 'denied' | 'restricted' | 'not-determined' | 'unavailable'
  requestable: boolean
  reason: string
}
export interface DesktopStateWire {
  connected: boolean
  shell: { version: string; platform: string } | null
  // Empty whenever `connected` is false. Absence is the honest answer: a browser tab
  // must not read as "these exist, just not granted yet".
  capabilities: Record<string, DesktopCapabilityWire>
  registered_at: string
  last_seen: string
}
/** Live state of the companion LAN advertiser.
 *  `advertising` is the RUNNING advertiser, not the config flag — the two legitimately
 *  differ (a loopback-only gateway is a designed no-op). `reason` is a closed set;
 *  `detail` is the backend's own sentence for it. `txt` is the record verbatim, so the
 *  panel can show exactly what the network is told. */
export interface CompanionDiscovery {
  advertising: boolean
  reason: 'advertising' | 'disabled' | 'loopback_only' | 'no_lan_address' | 'gateway_not_running'
  detail: string
  service_type: string
  instance_name: string
  port: number
  addresses: string[]
  txt: Record<string, string>
}
/** One paired device with a live session. Derived from `sessions.json`,
 *  so a row disappears the moment its session is revoked or expires, and it NEVER carries the
 *  nonce — the registry is read aloud, the nonce is the credential.
 *
 *  `last_seen` is 0 for a device that has never made an authorized request. That is a distinct
 *  state from `minted_at` and must render as "never": the backend deliberately does not
 *  backfill it from the pairing time, because a device that paired and never came back would
 *  otherwise read as freshly active. See `DeviceInfo` in `dashboard/session_store.py`. */
/** One row of Settings → Devices: a device, browser or token signed in to this gateway.
 *  `minted_at` is when it signed in; `last_seen` 0 means it has never made an authorized
 *  request since; `ip` is where it was last seen from ('' until then). `issuer` is the door it
 *  came through (`pair`, `enroll`, `login`, `token`, `startup`, `ready`, `unknown`), `pool` the
 *  limit it counts against, and `current` marks the device asking. */
export interface DeviceRec {
  id: string
  name: string
  kind: 'browser' | 'mobile' | 'desktop' | 'cli' | 'unknown'
  minted_at: number
  last_seen: number
  ip: string
  issuer: string
  pool: 'device' | 'browser' | 'token'
  expires_at: number
  current: boolean
  /** A link's row only: the browser that opened it, by its sign-in's name, and when (0 never). */
  opened_by: string
  opened_at: number
}
/** One row of Settings → Devices → Integrations: a token an external agent reaches an inbound
 *  surface with. `kind: 'surface'` is a surface's own token (`personalclaw inbound token create`);
 *  `'client'` is a registered client's. Times are epoch seconds, and `last_seen` 0 means never used.
 *  `found` marks a surface token first recorded when it was first SEEN (made before lifetimes
 *  existed, or set outside the CLI), so its `issued_at` is that moment. `renew` is the command that
 *  makes a new surface token (`''` for a client). Never a token or a hash. */
export interface IntegrationRec {
  id: string
  kind: 'surface' | 'client'
  name: string
  surfaces: string[]
  /** `surfaces` in the words the owner knows them by (`MCP`, `capture proxy`). */
  surface_names: string[]
  issued_at: number
  expires_at: number
  last_seen: number
  found: boolean
  state: 'live' | 'expired' | 'revoked' | 'replaced' | 'disabled'
  renew: string
}
/** `pair/start`'s reply. `code` arrives pre-grouped (`XXXX-XXXX`) for reading out loud, and
 *  `pairing_url` already contains it, so the URL is actionable on its own — which is what makes
 *  it the QR payload as well as the copyable link. `expires_in` is SECONDS. */
export interface DevicePairStart {
  code: string
  pairing_url: string
  expires_at: number
  expires_in: number
  /** Present only when `pairing_url` is empty because no phone could reach this gateway (it
   *  listens only on this computer, or has no network address): the sentence that says what to
   *  turn on, shown where the link would be. */
  pairing_unreachable?: string
}
export interface AppUiPage { route: string; label: string; icon: string }
/** An app's DECLARED quality bar, rendered as the Store/Library card badge row.
 *  Every axis is OPTIONAL and that is load-bearing: `undefined` means the app claimed
 *  nothing on that axis, which is a different fact from `false` ("claims it does not
 *  meet the bar") and must never render as either a pass or a miss. The backend parses
 *  the manifest block through `QualityDeclaration`, so an undeclared axis arrives absent
 *  rather than defaulted — see `qualityBadges` for the three renderings. */
export interface AppQualityWire {
  tested?: boolean
  designSystem?: 'v2' | 'legacy' | 'n/a'
  a11y?: boolean
}
/** How the last run of a process an app runs (its backend, a background worker) ended on its own,
 *  and the last lines it printed, which the gateway masks before they leave it. `ended` is the
 *  gateway's words for it ("exited with code 1", "was ended by signal 9"); `cause` is the line of
 *  what it printed that says why, `''` when none does. Absent while the process runs, and after a
 *  stop PersonalClaw made. */
export interface AppProcessExit {
  pid: number; exitCode: number; ended: string; endedAt: string; cause: string; lines: string[]
}
/** One background worker of an app, as its supervisor holds it: `paused` (a spend ceiling or
 *  incident mode; `reason` says which) and `failed` (given up on after crashing; `reason` says
 *  why) are states, `running` is whether its process is. */
export interface AppWorkerStatus {
  name: string; state: 'running' | 'paused' | 'failed'; running: boolean; reason: string
  exit: AppProcessExit | null
}
export interface AppSummary {
  name: string; displayName: string; version: string; description: string
  enabled: boolean; origin: string; source?: string; icon: string
  /** The Store's `sourceKind` reading of `origin`, resolved by the backend so no surface
   *  translates between the two provenance vocabularies. `''` when the origin has no
   *  reading — render nothing rather than guessing (see `lib/provenance`). */
  sourceKind?: string
  heroUrl?: string  // resolved data: URI for the optional hero/banner image; absent/"" if none
  hasBackend: boolean; hasUI: boolean
  uiPages: AppUiPage[]
  // The app's genui components module (manifest `ui.components`, relative to its ui/
  // dir) + its declared `uiCapabilities`. The shell loads the module for an ENABLED app
  // that declared `generative-component`, so its components exist for any genui widget —
  // not only inside that app's own page.
  uiComponents?: string
  uiCapabilities?: string[]
  /** A digest of the UI bundles the installed app serves. Every bundle URL carries it
   *  (`?v=`), so a page that already imported an app's module imports the NEW one after an
   *  update instead of getting the old module back. `""` for an app with no UI. */
  uiRevision?: string
  isProvider: boolean; providerType: string; hasConfig: boolean
  /** The provider's DECLARED capabilities — the same field a catalog entry carries, because
   *  `providerType` alone cannot tell a chat model from a speech one (faster-whisper is `model` +
   *  `stt`). `[]` for an app that provides nothing. */
  providerCapabilities?: string[]
  /** A multi-instance provider: it has NO app-level settings — its settings live on each of its
   *  instances, which are added, edited, tested and removed in Settings → Providers. */
  configuredPerInstance?: boolean
  /** An automation action: it has NO app-level settings — its fields are set on each automation
   *  that runs it, in the automation's action on the Automations page. */
  configuredPerAutomation?: boolean
  /** A provider of it runs its engine in a child process with a Python environment of its own,
   *  which Configure offers to install (Install engine). */
  sidecar?: boolean
  /** Everything the installed copy gets and runs, as its install consent showed it — what it
   *  needs that PersonalClaw does not install, its grants, its scheduled jobs and what it runs on
   *  this machine (`apps/disclosure.describe` of its manifest). `null` when that manifest cannot
   *  be read, and for core's own always-on tools, which have none. */
  disclosure?: AppDisclosure | null
  /** The raw grants, which the app host enforces at the page (`appSdk`). The panel discloses them
   *  through `disclosure`. */
  permissions: AppPermissionsWire
  tags: string[]
  installedAt?: string; updatedAt?: string
  backendRunning: boolean; backendPort: number | null
  /** While the backend is not running because its last run ended on its own: how, and the last
   *  lines it printed. Absent for a core app, which has no backend. */
  backendExit?: AppProcessExit | null
  /** While the running backend refuses the requests the gateway signs for it: one sentence that
   *  says so; `""` (or absent) otherwise. */
  backendRefused?: string
  /** Its background workers (an app that holds `backgroundTasks`); absent for a core app. */
  workers?: AppWorkerStatus[]
  /** Why the gateway does not run this app here, as one sentence, `""` (or absent) while it can:
   *  it needs a newer core, or it runs a Python child the desktop app cannot start (its own server,
   *  a worker, an engine, parse scripts, packages the app does not carry). Its enable is refused
   *  with the same sentence, so its panel says it and offers no switch that can only be refused. */
  refused?: string
  /** Why the gateway must restart before only the installed version of this app runs (what an
   *  update or reinstall could not take out of the process); `""` when nothing is left over. */
  restartReason?: string
  // App category is the SINGLE `native` flag: true = a native app (always-on,
  // locked, can't be uninstalled — filesystem/tool providers + seeded natives);
  // false = a first-party or third-party app the user installs/uninstalls. Whether
  // a native app has a settings surface is `hasConfig` (not a separate flag).
  native?: boolean
  // This app's source offers a newer version than the installed copy. Computed
  // on the /api/apps read path (no polling); `latestVersion` is that newer version.
  updateAvailable?: boolean
  latestVersion?: string
  /** Where the gateway found that newer version — the Update dialog starts from it. */
  latestSource?: string
  /** Where an Update starts when no newer version was found: the source the app was installed
   *  from. `""` when there is nowhere to update from (a folder that is gone, a shipped app). */
  updateSource?: string
  // The app's declared quality bar. `{}`/absent = declared nothing → no badges.
  quality?: AppQualityWire
  /** Each account's connection health, apart from its settings (#3842); #3845 shows it. */
  accounts?: AppAccountHealth[]
  /** Each capability's last good report, its note, and the account fields it waits for. */
  capabilities?: AppCapabilityReport[]
}
/** `unknown` until a capability has reported since the gateway started. */
export type AppHealth = 'unknown' | 'connected' | 'signing_in' | 'refused' | 'unreachable'
export interface AppConnectionHealth {
  id: string
  label: string
  health: AppHealth
  /** Why, for a failure or a sign-in; `""` otherwise. */
  reason: string
  /** The last good contact (ISO time), `null` when none since the start. */
  lastOk: string | null
}
export interface AppAccountHealth extends AppConnectionHealth {
  /** Each connection's, when the account has more than one; its own health is the worst. */
  connections?: AppConnectionHealth[]
}
export interface AppCapabilityReport {
  id: string
  label: string
  lastOk: string | null
  note: string
  /** The account fields it requires that its account leaves empty: it is not built until set. */
  needsSetup: string[]
}
export interface AppDetail {
  name: string
  installed: Record<string, unknown>
  manifest: Record<string, unknown> | null
  config: Record<string, unknown>
  configSchema: Record<string, unknown>
  backendRunning: boolean; backendPort: number | null
  backendExit: AppProcessExit | null
  backendRefused?: string
  workers: AppWorkerStatus[]
  /** The same digest `AppSummary.uiRevision` carries: the app page versions its bundle URL. */
  uiRevision?: string
  restartReason?: string
}
// A manifest cron's install-consent summary — name + cadence + WHAT it runs
// (an agent + its prompt; a manifest cron has no action/command). Cadence is either
// `every` seconds or a `cron_expr`.
export interface AppCronSummary {
  name: string; every?: number; cron_expr?: string; agent?: string; message?: string
  /** `cron_expr` in words, composed server-side by the SAME formatter the Schedule page
   *  reads (`schedule.format_schedule` → cron-descriptor), so a consent screen never shows
   *  `23 * * * *` as its disclosure of what will run unattended. Empty for the
   *  `every`-seconds form (the surface words that itself) and for an expression that could
   *  not be described — the raw `cron_expr` is the honest fallback there. */
  cadence?: string
  /** Whether installing actually switches this job ON — the same predicate the trigger store
   *  registers by (`app_crons.schedules`). `false` for a job declared without the `cron`
   *  permission, or by an app that names no agent tier: it is inert, and "it runs" would be a
   *  false sentence. */
  scheduled?: boolean
  /** The agent tier the job's agent runs at: the app's (`permissions.agent`), read when the job
   *  fires (`app_crons.start_job`). `''` when the app names none, and its jobs start no agent. */
  tier?: AgentTier | ''
}
/** One MCP server an app adds to the assistant's tools, and what it starts or connects to. */
export interface AppMcpServer { name: string; launches: string }
/** One provider module an app registers: what it provides, the `module:factory` entry point the
 *  gateway loads, and whether it runs `in-process` (imported into the gateway) or as a `sidecar`. */
export interface AppProviderModule { type: string; implementation: string; execution: string }
/** One connector-pack parser: the source it parses for and the script the gateway runs. */
export interface AppSourceParser { name: string; script: string }
/** What installing an app GRANTS it and RUNS for it — `apps/disclosure.describe`, the one
 *  projection the Store card, the install review and the install gate all read. Every key is
 *  also an `AppCatalogEntry` field of the same name, so a card and the dialog cannot
 *  describe one manifest two ways. */
export interface AppDisclosure {
  permissions: AppPermissionsWire
  crons: AppCronSummary[]
  pythonDependencies: AppPythonDependency[]
  /** The requirement specifiers, verbatim, that Install engine puts in the app's own Python
   *  environment, where its sidecar child runs them. Nothing installs them before that. */
  sidecarDependencies: string[]
  /** What it needs on this machine that PersonalClaw does not install. */
  requires: AppPrerequisite[]
  /** Each program on this machine it starts, outside PersonalClaw, and what of yours it runs with. */
  launches: AppLaunchedProgram[]
  /** The npm packages installed for it into the PersonalClaw folder when it is installed or switched
   *  on — and fetched with npx until they are. Core installs no other for it; a package its own code
   *  runs with npx is that launch's `npmPackage`. */
  npmPackages: string[]
  /** Each place outside its own folder it writes. */
  writes: AppExternalWrite[]
  hasUI: boolean
  uiComponents: string
  /** Its own server process, started on install and kept running while it is enabled. */
  hasBackend: boolean
  /** The sandbox tier that server launches inside; `''` when it runs on the host. */
  backendSandbox: string
  providers: AppProviderModule[]
  /** The shell command each lifecycle hook runs in the app's folder, verbatim; `''` for none. */
  onInstall: string
  onUpdate: string
  onEnable: string
  onDisable: string
  onUninstall: string
  /** The `module:function` run by `personalclaw setup` / `personalclaw doctor`; `''` for none. */
  cliSetup: string
  cliDoctor: string
  sources: AppSourceParser[]
  mcpServers: AppMcpServer[]
  /** The skills it installs for your agents to follow, by the name each installs under. */
  skills: string[]
  /** Which of the above runs as you, and that the permissions do not bound it — composed
   *  server-side from this same projection (`apps/disclosure._runs_as_you`) and shown verbatim.
   *  `''` when the app brings no such code. */
  runsAsYou: string
}
/** One declared `pythonDependencies` entry, classified server-side by
 *  `app_manager.describe_python_dependencies`.
 *
 *  `spec` is the manifest's requirement string VERBATIM (`anthropic>=0.20`) — a user
 *  deciding about that pin has to see that pin, not a generic "this app installs
 *  packages".
 *
 *  `coreOwned` is whether core itself declares the package, read from the same pin set
 *  `_reject_core_dependency_conflicts` gates on. It is the difference between "new code
 *  enters your interpreter" (`false`) and "a version you already have is acceptable"
 *  (`true`, because the guard refuses the install rather than moving a core dependency).
 *  Claimed `true` only when proven: if core's pin set cannot be read server-side every
 *  spec arrives `false`, which is the louder of the two disclosures and the same
 *  fail-closed direction the guard takes. */
export interface AppPythonDependency { spec: string; coreOwned: boolean }
/** Something an app needs on this machine that PersonalClaw does not install (a local server the
 *  app sends its work to), what the app uses it for, and what the owner does to have it — the
 *  manifest's `requires`. */
export interface AppPrerequisite { name: string; why: string; how: string }
/** What a program an app starts runs with — the manifest's closed vocabulary
 *  (`manifest.LAUNCH_INHERITS`): three of yours, and the settings of the folder it works in. */
export type AppLaunchInherit = 'sign-in' | 'settings' | 'auto-approve-rules' | 'folder-settings'
/** One program on this machine an app starts (an agent's own CLI, a tool), what the app uses it for,
 *  and what of yours it runs with — the manifest's `launches`. `program` is `'*'` for the programs
 *  you name for it (a runbook action you wrote: `manifest.PROGRAM_YOU_NAME`). `inheritsWhile` is the
 *  app setting that decides what it runs with, with the label and starting value its Configure page
 *  shows (`default` is `null` when the schema gives none); `null` when it always does. */
export interface AppLaunchedProgram {
  program: string
  why: string
  inherits: AppLaunchInherit[]
  inheritsWhile: { setting: string; label: string; value: boolean; default: boolean | null } | null
  /** The npm package an `npx` entry downloads and runs each time it starts; `''` for any other. */
  npmPackage: string
  /** The hosts the program reaches, as the manifest names them; the app's code may start it toward
   *  these and the owner's allowed hosts only (`apps/launch_egress.py`). */
  hosts: string[]
}
/** A place outside the app's own folder it writes: relative to the PersonalClaw folder, or `~/…`
 *  under your home folder — the manifest's `writes`. */
export interface AppExternalWrite { path: string; why: string }
export interface AppCatalogEntry {
  name: string; displayName: string; description: string; version: string
  icon: string; heroUrl?: string; author: string
  source: string; sourceKind: 'bundled' | 'native' | 'first-party' | 'local' | 'git'
  isProvider: boolean; providerType: string; tags: string[]
  /** The provider's DECLARED capabilities (`chat`, `stt`, `tts`, `search`, `messaging`, …).
   *  `providerType` alone cannot tell a chat model from a speech model — faster-whisper
   *  (stt) and piper-tts (tts) are both `providerType: 'model'` — so a surface grouping
   *  apps by what they DO must read this, not the author-controlled `tags`. Absent for a
   *  non-provider app or a registry pointer whose manifest isn't fetched yet. */
  providerCapabilities?: string[]
  // When this entry came from a source's registry index, the install pointer
  // (repo[#subdirectory]) to hand install — routes through the scanner unchanged. "" for
  // a dir-scanned/bundled entry (its `source` is the pointer).
  pointer?: string
  // Install consent: what the app will be GRANTED (permissions) + the recurring
  // jobs it will RUN (crons), surfaced pre-install so the Store card can show them
  // before the user commits. Empty dict/[] for an app that declares neither, or for a
  // registry-index pointer (its manifest isn't fetched until install).
  permissions?: AppPermissionsWire
  /** Whether a manifest was actually read for this entry — a registry pointer has
   *  none yet, so empty permissions there mean "not known", not "declared none". */
  consentKnown?: boolean
  crons?: AppCronSummary[]
  /** The Python packages installing this app pip-installs into the venv the GATEWAY runs
   *  out of — the consent fact the permission block cannot state, because no gateway
   *  permission bounds a module once it is importable in-process. `[]` for an app that
   *  declares none and for a registry pointer; `consentKnown` says which. Read only
   *  through `consentPythonDeps`, which owns that distinction. */
  pythonDependencies?: AppPythonDependency[]
  /** What Install engine will put in the app's own Python environment — see `AppDisclosure`. */
  sidecarDependencies?: string[]
  /** What it needs that PersonalClaw does not install — see `AppDisclosure`. */
  requires?: AppPrerequisite[]
  /** What it starts, installs with npm and writes outside its folder — see `AppDisclosure`. */
  launches?: AppLaunchedProgram[]
  npmPackages?: string[]
  writes?: AppExternalWrite[]
  /** #492 — does this app ship browser code? Same two field names and meanings as
   *  `AppSummary` above, so ONE reading serves the pre-install card and the installed
   *  one (`consentHostUi`). A UI bundle runs in the dashboard PAGE, which the
   *  permission block cannot express, so consent has to state it separately. */
  hasUI?: boolean
  uiComponents?: string
  /** What the install RUNS beyond its grants — see `AppDisclosure`. Absent/empty for a
   *  registry pointer, whose manifest is read when the install is reviewed. */
  hasBackend?: boolean
  backendSandbox?: string
  providers?: AppProviderModule[]
  onInstall?: string
  onUpdate?: string
  onEnable?: string
  onDisable?: string
  onUninstall?: string
  cliSetup?: string
  cliDoctor?: string
  sources?: AppSourceParser[]
  mcpServers?: AppMcpServer[]
  skills?: string[]
  runsAsYou?: string
  // The declared quality bar, so a Store card can badge it BEFORE install.
  // `{}`/absent = declared nothing (also the case for a registry pointer whose
  // manifest hasn't been fetched) → no badges, which is honest either way.
  quality?: AppQualityWire
  /** What the REGISTRY INDEX claims about this listing, as opposed to what the app's
   *  manifest claims about itself. Present only on a card built from an index
   *  (`apps/catalog.py: _pointer_to_entry`); absent on every bundled/local/scanned card, which
   *  is what keeps the provenance line off them without any consumer-side test for card kind.
   *
   *  🔴 NONE of these is PersonalClaw's assessment, and `lastScanVerdict` in particular is NOT
   *  the install gate — the scanner still runs on the real bytes at install. Render them only
   *  through `lib/provenance.registryListing`, which owns the wording that says so. */
  maintainer?: string
  lastValidated?: string
  lastScanVerdict?: string
  /** Why this app cannot be installed here, as one sentence (`apps/catalog.py`), or absent/empty
   *  when it can: a registry listing that names a folder on this machine, this computer, a private
   *  network or the cloud metadata service, or an app the desktop app cannot run (its own Python
   *  server, a worker, an engine, parse scripts, packages it does not carry). It is still listed so
   *  the Store can say so; its card offers no Install. Render the sentence verbatim. */
  refused?: string
  /** The registry whose listing named where this app downloads from. The install dialog sends
   *  it back (`InstallTarget.listedBy`), so the gateway holds the fetch to the listing rules even
   *  before it has read that index itself. Empty when the app downloads from the owner's source. */
  listedBy?: string
}
/** The `/api/apps/catalog` payload. Spelled ONCE — the shape used to be written out inline at
 *  three call sites, which is how a new field (`networkSources`) reaches one consumer and not
 *  the next. The four app lists carry at most one entry per name between them: the backend
 *  resolves collisions before serialising (`apps/catalog.py: resolve_catalog_entries`), so no
 *  consumer can resolve one differently from another (#2528). Flatten them with
 *  `lib/appCatalog.catalogApps`, never by concatenating here. */
export interface AppCatalog {
  bundled: AppCatalogEntry[]
  gitSources: string[]
  defaultGitSources?: string[]
  builtinGitSources?: string[]
  localSources?: string[]
  firstPartySources?: string[]
  localApps?: AppCatalogEntry[]
  remoteApps?: AppCatalogEntry[]
  gitApps?: AppCatalogEntry[]
  /** The remote HOSTS a Store read contacts, so the surface that triggers the egress can
   *  disclose it. Empty ⇒ opening the Store reaches nothing off this machine. */
  networkSources?: string[]
  /** Sources that contributed nothing to THIS build — unreachable, or cut off by the scan
   *  budget (#408). The backend used to discard this, so one typo'd source read as "the
   *  Store is broken" rather than "remove that one". `reason` is `unreachable` | `budget`. */
  unavailableSources?: { source: string; reason: string }[]
}
/** One scanner finding. `reachability` answers whether a DANGEROUS-band match can EXECUTE
 *  (`unreachable`/`commentary` are proofs it cannot — inert text; `not_run` is a string its
 *  file cannot run, in a file nothing the app runs loads); `runtime` answers whether anything
 *  the app runs LOADS the file (`unloaded` is a proof it never does — the app's own tests and
 *  fixtures; `untraceable` means that could not be established). The server decides the
 *  severity from both — a match in a file the app loads stays dangerous — so they are its
 *  reasons, shown beside it, and never a second decision made here. */
export interface AppScanFinding {
  surface: string; severity: string; rule: string; path: string; evidence: string
  reachability?: 'not_analysed' | 'reachable' | 'unreachable' | 'commentary' | 'unparseable' | 'not_run'
  reachability_reason?: string
  runtime?: 'not_analysed' | 'loaded' | 'unloaded' | 'untraceable'
  runtime_reason?: string
}
/** `state` is `signed` | `unsigned` | `invalid`; `signer` is the
 *  in-tree key's identity (only meaningful when signed); `reason` is the refusal text an
 *  `invalid` state must show. An `invalid` state means the install was REFUSED — it is
 *  never consentable, unlike a warning verdict. `unsigned` is normal for community apps. */
export interface AppSignature { state: string; signer: string; reason: string }
/** One set of install instructions the scanner read as the code they stand for (#3852): a
 *  skill's instructions (`instructions`, which the assistant carries out), its other docs
 *  (`skill_docs`), or prose a person follows (`prose`: a README, or a prerequisite's `how`, whose
 *  path reads `app.json requires <name>: how`), and how many findings it gave. */
export interface AppScannedInstruction { surface: string; path: string; findings: number }
export interface AppScanReport {
  verdict: string; findings: AppScanFinding[]; tier?: string
  signature?: AppSignature | null
  scanned?: AppScannedInstruction[]
}
export interface AppInstallResult {
  ok: boolean; name: string; error: string
  /** Nothing was committed: the owner must review `disclosure` + `scan` and consent to
   *  exactly the bundle whose digest is `consent`. */
  needs_consent: boolean
  scan: AppScanReport | null
  /** What the owner consents OVER, read by the server from the staged bytes — never from the
   *  catalog, which has nothing for a registry pointer or a pasted URL. `previous` is the
   *  installed version's disclosure, on an update review. `consent` is the staged bundle's
   *  digest: echo it back and the install commits only if the bytes are still those. */
  displayName?: string
  version?: string
  disclosure?: AppDisclosure | null
  previous?: AppDisclosure | null
  consent?: string
  // Platform gate: set when the app installs on the user's LOCAL machine
  // (installMode=client) or doesn't support this server's OS — the server can't
  // install it, so it hands back a copy-paste one-liner to run in a terminal.
  needs_client_install?: boolean
  client_install?: { shell?: string; postInstall?: string } | null
  // The new version is already running, except for what could not be taken out of the
  // gateway's process: `restart_reason` says what that is (a Python package the gateway had
  // loaded was replaced, a thread the previous version started is still running…), and
  // `restart_required` is whether there is any. Only a restart finishes it.
  restart_required?: boolean
  restart_reason?: string
  // "Fix with AI": on a failed install with captured subprocess output,
  // `fix_prompt` is a ready-to-send chat seed that embeds `log_excerpt` wrapped in
  // the backend's untrusted-content fence. The FE hands it straight to launchChat;
  // it is empty on success or when there was no log to show.
  log_excerpt?: string
  fix_prompt?: string
  /** On success: why a provider the app registered serves nothing, one sentence each — a tool it
   *  offers has a name another provider holds. The app is installed and on; that provider is not. */
  providerErrors?: string[]
  /** An update's seeded skills it kept because their owner changed them, one sentence each. */
  kept?: string[]
}
export interface SkillInstallResult {
  ok?: boolean; path?: string; error?: string
  httpStatus: number            // 201 ok · 409 overridable warning · 403 dangerous
  verdict?: string              // clean | low | warning | dangerous
  tier?: string
  overridable?: boolean         // true → re-install with force=true is allowed
  scan?: AppScanReport | null   // findings, reused shape from the app scanner
}
export interface AppDepClassification {
  key: string; kind: string; id: string; disposition: string; remaining: string[]
}
/** What an app's `data/` holds, for the removal-confirm dialogs (issue #2541).
 *
 *  `present` and `entries` are SEPARATE facts and the copy must not collapse them:
 *  `present:false` means the app keeps no data at all, while `present:true,
 *  entries:0` means it has a data dir that happens to be empty. A dialog that
 *  renders both as "nothing to keep" promises the wrong thing in one of the cases.
 *  `path` is where a keep-data uninstall parks it — the recovery information the
 *  screen owes the user.
 *
 *  `unconsumed` (issue #2585) is earlier copies of this app's `data/` still on disk that
 *  nothing consumed — a park a failed restore left behind, or a stage a failed park left
 *  behind. Non-empty means the keep-data uninstall WILL refuse, so the dialog has to say
 *  so and name them: `DELETE ?remove=1` reports every refusal as `404 app not installed`,
 *  which is both false and the opposite of actionable. Optional on the wire because an
 *  older gateway does not send the key — read `undefined` as "not reported", never as
 *  "none", or the dialog goes back to promising a removal that will be refused.
 *
 *  `secrets` counts the credentials the app keeps in the credential store (its settings'
 *  tokens, its instances' keys) — both removal rungs delete them, the keep-data one
 *  included, so "your data is kept" must not read as "your tokens are kept". A count of
 *  names; no value crosses the wire. Optional for the same older-gateway reason. */
export interface AppDataFacts { present: boolean; entries: number; path: string; unconsumed?: string[]; secrets?: number }
export interface AgentDef { name: string }
/** Agent routing's suggestion payload. The server builds it ONCE
 *  per send and ships the same object on two transports — the `routing_suggestion` WS
 *  broadcast and the send response — so the wire type is declared here, with the
 *  transport, rather than in the chip that renders it. `session` is the server's own
 *  identity for the chat the suggestion is about; the frontend resolves it against the
 *  open session in exactly one place (pages/chat/sessionDelivery.ts). */
export interface RoutingSuggestion {
  session: string
  agent: string
  specialty: string
  score: number
  method: string
}
/** What a message sent into a chat became (`POST /api/chat`, `dashboard/chat_intake.py`): the
 *  message's id, when the chat took it in, what became of it, and the message whose turn it runs
 *  in (its own, or the running turn's for a steer). `duplicate` is true when the chat already took
 *  this id with the same words: nothing ran again. */
/** One turn read by its message's id (`GET /api/chat/sessions/{session}/turns/{message_id}`, shared
 *  contracts §3.9): `queued`, `running` with its `run_state`, or `settled` with how it ended and its
 *  shown answer, each result in it cut at 8,000 characters. */
export interface ChatTurnDocument {
  session: string
  message_id: string
  state: 'queued' | 'running' | 'settled'
  outcome: 'complete' | 'stopped' | 'error' | 'interrupted' | null
  reply: Record<string, unknown> | null
  attempts: number
  usage: Record<string, unknown> | null
  error: { code: string; message: string; retryable?: boolean } | null
  run_state: RunState | null
}
export interface ChatReceipt {
  session: string
  message_id: string
  accepted_at: string
  disposition: 'started' | 'steered' | 'queued' | 'replaced'
  turn_message_id: string
  duplicate: boolean
  routing_suggestion?: RoutingSuggestion
}
/** A chat's run state: what its turn is doing and how its last one ended — the last `work_phase`
 *  payload the gateway sent it (`dashboard/chat_phase.py`), served as `run_state` on the chat list
 *  and a chat's detail, and carried by every `work_phase` frame after it. `turn` is the running turn
 *  (named by the id of the message that started it), `null` when nothing runs; `last_step_at` is when
 *  its runtime last did anything; `seq` is the stream stamp a page compares with its snapshot's,
 *  applying only a newer frame. Times are UTC instants; `since` and `last_step_at` are `null` when
 *  nothing has happened yet. */
export interface RunState {
  work: string
  session: string
  kind: 'chat'
  phase: WorkPhase
  line: string
  since: string | null
  turn: { message_id: string; started_at: string } | null
  last_step_at: string | null
  stopping: boolean
  steerable: boolean
  last_outcome: 'complete' | 'stopped' | 'error' | 'interrupted' | null
  queued_messages: number
  seq: number
  /** Set only in `retrying`: this attempt of how many, when it is made (`null` once it is, or for a
   *  fail-over) and why the last one failed, in the provider's sentence. */
  retry?: { attempt: number; of: number; next_at: string | null; reason: string } | null
  /** Set only in `waiting_model`: the local model it waits for, and how many calls are ahead. */
  queue?: { model: string; behind: number } | null
  /** While a turn runs, the waiting list's ids (`GET /api/waiting`) of the asks it raised itself
   *  and of those its helpers raised, oldest first. */
  waiting: string[]
  helpers_waiting: string[]
  /** Set only in `approval` and `input`: the typed wait on the newest ask. */
  wait: RunWait | null
  /** Set only in `tool`: what the call does, or `null` when it does not say. The word alone, never
   *  a path or a command. */
  act: RunAct | null
}
/** What a tool call does to the work (`work_phase.Act`). */
export type RunAct = 'read' | 'edit' | 'run'
/** What a chat's turn waits on (`work_wait.Wait`): why, what ends it (`ref` names the ask by its
 *  waiting list id), when it ends unanswered (`null` for never), and the registry that says so. */
export interface RunWait {
  reason: 'owner_answer' | 'input' | 'permission' | 'children' | 'dependency'
  resume_condition: { kind: 'answered' | 'children_done' | 'at_time' | 'signal'; ref: string }
  deadline_at: string | null
  evidence_source: 'approval_registry' | 'question_registry' | 'sign_in_ask' | 'subagent_registry' | 'dependency_waits' | 'jobs'
}
/** The kinds of live work (`workref.WORK_KINDS`). */
export type WorkKind = 'chat' | 'loop' | 'workflow' | 'subagent' | 'trigger' | 'webhook' | 'maintenance'

/** One piece of live work in `GET /api/running` (`running_now`): the work's last `work_phase`
 *  frame, with the row's own fields beside it. A chat's row is its `run_state`, so it carries that
 *  payload's fields too. */
/** The buddy's effective policy (`GET /api/buddy/policy`, #3901): every buddy question from one
 *  place. Each surface is what to draw, so all are off while Buddy status (`show`) is. The
 *  notification posture is the one the buddy's alerts follow, with when it next changes. */
export interface BuddyPolicy {
  show: boolean
  surfaces: { window: boolean; tray: boolean; dock: boolean; notifications: boolean }
  away_after_secs: number
  notifications: { muted: boolean; quiet_now: boolean; may_interrupt: boolean; changes_at: string | null }
}

/** The frame the owner's sockets hear when the buddy's policy may have changed (#3901). */
export const BUDDY_POLICY_CHANGED = 'buddy_policy_changed'

export interface RunningRow {
  /** `<kind>:<id>` (`workref.work_ref`). */
  work: string
  kind: WorkKind
  /** The chat the work is for, or "" for work no chat started. */
  session: string
  phase: WorkPhase
  /** What it is doing, in the gateway's words for its phase. */
  line: string
  /** When its phase or its line last changed: its last update. */
  since: string | null
  /** A chat's title, a loop's goal, a run's name, a helper's task. */
  name: string
  /** The agent doing it, "" when none or several. */
  agent: string
  started_at: string | null
  /** The in-app route that opens the work, or "" when nothing does. */
  route: string
  /** Queued for a slot, waiting on a busy model, or retrying: live, and not working. */
  blocked: boolean
  /** The ids of the approvals and the agents' questions waiting on you for it. */
  waiting: string[]
  /** The project the work is in, decided once on the gateway (`work_project`), "" for none. */
  project_id: string
  /** Its loop's kind when the work is a loop or a run started as one, else "". */
  loop_kind: LoopKind | ''
}

/** `GET /api/running`: everything live, oldest first, and the last endings, newest first. */
export interface RunningList {
  running: RunningRow[]
  /** The last 20 endings, each kept 10 minutes: a finished row's phase is how it ended. */
  finished: RunningRow[]
}

/** `GET /api/running/count`, read from the same list without its rows. */
export interface RunningCount { live: number; blocked: number; waiting: number; finished: number }

/** The sources of what waits on you (`waiting.py`): an approval (a tool call, a helper's start and a
 *  tool server's question among them), an agent's question, a loop's question (a Code loop's merge
 *  and conflict, and a loop that stalled or is blocked, among them), a workflow run's gate, an
 *  automation's parked action, a browser grant, a plan review and a control-bridge confirmation; and
 *  the four asks only the Inbox raised (`waiting.INBOX_KINDS`): a folder waiting for your trust, an
 *  action held for your OK, a run waiting after you declined one of its steps, and an escalated run. */
export type WaitingKind =
  | 'approval' | 'question' | 'loop_question' | 'gate' | 'park' | 'browse_grant' | 'plan_review'
  | 'bridge_confirmation' | 'folder_trust' | 'held_action' | 'declined_wait' | 'escalated_run'

/** What answering an item lets happen, most consequential first: the list's first order. */
export type WaitingConsequence = 'destructive' | 'changes' | 'asks'

/** One thing waiting on you in `GET /api/waiting`. */
export interface WaitingItem {
  /** `<kind>:<the source's own id>`, unique across the list. */
  id: string
  kind: WaitingKind
  /** The work it belongs to (`chat:`, `loop:`, `workflow:`, `subagent:`, `trigger:`), "" for none. */
  work: string
  /** The chat it is shown in, "" for work no chat started. */
  session: string
  /** The source's own words, exactly as its own card shows them: an approval's registry row
   *  fields, a question's cards, a loop's question and why, a gate's ask and handoff, a park's card,
   *  a grant's task, a plan's step, a confirmation's action and body. */
  brief: Record<string, unknown>
  consequence: WaitingConsequence
  /** The source's own risk word when it has one (an approval's), else "". */
  risk: string
  asked_at: string | null
  age_secs: number | null
  /** Until when it can be answered, `null` for an ask that waits until it is answered. A reader
   *  holding an item past it disables its action itself (`isStale`). */
  expires_at: string | null
  current: boolean
  interrupt: Interrupt
  /** Your exact action: the source's own route and what it takes, and `headers` when the route
   *  reads one (a plan step's `If-Match`, the step as the list read it). An app or an agent
   *  reading the list is handed the choices and no route or body: nobody else answers one. */
  answer: { method: string; path: string; takes: unknown[]; body: Record<string, unknown>; headers?: Record<string, string> }
  /** The dashboard address that shows it with its card. */
  route: string
  /** The project its work is in, decided once on the gateway (`work_project`), "" for none. */
  project_id: string
  /** Its loop's kind when the work is a loop or a run started as one, else "". */
  loop_kind: LoopKind | ''
}

/** `GET /api/waiting`: everything waiting on you, by consequence and then age, and the sources that
 *  could not be read (never shown as nothing waiting). */
export interface WaitingList {
  waiting: WaitingItem[]
  unreadable: WaitingKind[]
}

export interface ChatSession {
  key: string; title: string; agent: string; model: string; reasoning_effort: string
  acp_provider: string; acp_provider_agent: string; mode: string; workspace_dir: string
  messages: number; run_state: RunState
  memory_mode?: string; last_message?: string
  /** 🔴 ONCE DECLARED `number`, AND THE ENDPOINT HAS NEVER SENT ONE. Read from the wire:
   *  `POST /api/chat/sessions` returns `last_ts: ""`, and the sibling list (`ChatSessionSummary`,
   *  below) has always typed the same field `string` — two shapes of ONE entity disagreeing about one
   *  field. Nothing consumed it off this interface, so nothing broke; what it did do was make a real
   *  defect look plausible. An earlier review deferred a "renders BLANK because it is fed a NUMBER" finding on
   *  `#/chat` as its own fix, and the number in that claim came from HERE, not from any payload.
   *
   *  🪤 The lesson `lib/epoch` already carries, in its own words: a type is "a declaration, not a
   *  check — nothing validates a fetch against it". `started_at?: number` printing "in NaNd" on
   *  `#/dashboard` was the same shape. Fetch the endpoint before believing the interface. */
  last_ts?: string
}
export interface ChatSessionSummary {
  /** `messages` is the REAL count the conversation serves, or `null` when the server could
   *  not read the file (render nothing — see `sessionRowMeta`). */
  key: string; title: string; agent?: string; model?: string; messages: number | null
  /** What its turn is doing (`RunState`): the last phase frame for a live chat, idle for one kept
   *  only on disk. */
  run_state: RunState
  created?: string; last_activity_ts?: string; last_ts?: string; pinned?: boolean
  folder_id?: string; tags?: string[]; color_index?: number | null
  /** The project the chat belongs to, live or kept only on disk; `""` for none. */
  project_id?: string
  last_message?: string; prompt_preview?: string
  /** The chat's first message of the owner's, plain: what names it before it has a title. */
  first_message?: string
  // Session origin: 'manual' (user-initiated) vs a worker started by a goal loop /
  // code project. Worker sessions carry the originating entity's id +
  // friendly label so the history list can tag + link them and default-hide them.
  origin?: 'manual' | 'loop' | 'code' | 'channel'
  source_id?: string; source_label?: string
  // Session lifecycle. 'archived' leaves the active list but
  // stays fully searchable and restorable — archiving is never deletion.
  lifecycle?: 'active' | 'archived'
  last_activity_at?: number
  never_archive?: boolean
  /** Which app started the conversation — absent on one of yours. `created_by_app` is the
   *  app's id; `created_by_app_name` is the name install consent showed you, which a history
   *  row prints as "Started by …". */
  created_by_app?: string; created_by_app_name?: string
  /** What the row says needs your attention, derived by the gateway on every read
   *  (`chat_seen_routes.attention`). Absent from an older gateway. */
  attention?: ChatAttention
}
/** A chat's attention, from the gateway's record of how far you have seen it (`chat_seen`) and
 *  what waits on you in it: `unread`, its last turn ended after you last saw it (a turn you
 *  stopped never makes it unread); `needs_you`, something waiting on you is shown in it, its own or
 *  a helper's it started (seeing it never clears this); `your_turn`, nothing runs or waits there
 *  and its last turn ended in a reply. */
export interface ChatAttention { unread: boolean; needs_you: boolean; your_turn: boolean }
/** The two fields that say which app started a conversation, as the list and the detail send
 *  them. */
export type AppStarted = Pick<ChatSessionSummary, 'created_by_app' | 'created_by_app_name'>
/** Where a chat's next turn may act that its own read does not say (`GET /api/chat/boundary`).
 *  `sandbox`: whether the commands it starts run in a sandbox (`confined`), and what that hides.
 *  `reach`: its run's egress tier (`off`, `listed`, `registry`, `all`) and what that reaches. Each
 *  carries a short `label` and the sentence that `said` it, both the gateway's. */
export interface ChatBoundary {
  sandbox: { confined: boolean; label: string; said: string }
  reach: { tier: string; label: string; said: string }
  /** A new chat's only: the permission modes the operator ceiling refuses for a chat made now, and
   *  the sentence the mode route refuses them with. */
  permission?: { refused: string[]; said: string }
}
/** What switching an open chat's model costs its next reply, which re-reads the chat
 *  (`GET /api/chat/switch-price`). `tokens` is the chat's context as its ring measured it, `null`
 *  unknown. `current` is the model its latest turn ran on, `next` the one picked, each with the
 *  input price of those tokens in dollars, `null` when nothing prices it (unknown, never free).
 *  `ask` is the gateway's call: the context is at least `threshold` and `next` is not known to cost
 *  no more. */
export interface SwitchPrice {
  ask: boolean
  tokens: number | null
  threshold: number
  current: { provider: string; model: string; dollars: number | null }
  next: { provider: string; model: string; dollars: number | null }
}
// ── Agent Rooms ─────────────────────────────────────────────────────────────────────────
// A room is a persistent shared transcript plus a member list, where the human and N bound
// agents deliberate. It is NOT a chat session: rooms live under `/api/rooms`, each member
// holds its own provider session behind the scenes, and those member sessions are
// deliberately absent from `chatSessions()` — a room is one room, not N chats.

/** A member's listen policy — the closed set `rooms.store.LISTEN_POLICIES`. */
export type RoomListenPolicy = 'all' | 'mention' | 'silent'

/** One member: an agent-binding KEY, a role blurb, a listen policy, and its declared
 *  safety narrowing. `profile_narrowing` is the DECLARATION; the resolved answer is
 *  `RoomMemberPosture`. */
export interface RoomMemberRecord {
  name: string
  role_blurb: string
  listen_policy: RoomListenPolicy
  profile_narrowing: Record<string, unknown>
}

/** A room record.
 *
 *  `round_budget` is this room's OWN override and `0` means "inherit the configured
 *  `rooms.round_budget`" — which is why `effective_round_budget` travels beside it: a client
 *  reading 0 must not have to know the convention, or go read the config, to learn the real
 *  ceiling. `max_round_budget` is the writer's accepted ceiling, published so a stepper's
 *  bounds come from the save path instead of restating them. `max_members` is the same rule for
 *  the roster — the configured `rooms.max_members` the add route enforces — so a full room
 *  refuses the extra agent in the picker instead of offering it and answering `room_member_limit`.
 *
 *  The ROUND is on the record too, because the view must follow it by what the room says rather
 *  than guess it from the transcript — a guess froze the view once every member had spoken once:
 *
 *  · `pending_queue` — who the room owes a turn whose turn has not begun, in FIFO order: draining
 *    while a round runs, PARKED while the room is paused.
 *  · `speaking` — the member whose turn is open, or `''`. Set while no round is running, it is a
 *    turn a stopped gateway cut off.
 *  · `owed` — the open turn, then the queue, on the current roster: the one list of "who is
 *    still to answer", computed once by the backend (`Room.owed`) rather than per client.
 *  · `round_running` — whether the gateway is running this room's round RIGHT NOW, read off the
 *    live task. The view polls exactly while it holds, and a room that owes turns while it does
 *    not was interrupted. */
export interface RoomRecord {
  id: string
  title: string
  created_at: string
  archived: boolean
  paused: boolean
  rounds_used: number
  round_budget: number
  pending_queue: string[]
  speaking: string
  owed: string[]
  round_running: boolean
  members: RoomMemberRecord[]
  effective_round_budget: number
  max_round_budget: number
  max_members: number
  transcript_path: string
}

/** One member's RESOLVED safety posture — the tier, allowlist and budget it actually runs
 *  under once the restrictive default and the operator ceiling are folded in.
 *
 *  🔑 `refused` is a REAL state, not an error in the read. A declaration that widens the
 *  room's posture is refused at turn time, and the operator's ceiling can tighten AFTER the
 *  member was added — so this row reports the refusal instead of a resolution, and the four
 *  resolved fields are absent. Render it as refused; do not fall back to a default, which
 *  would show a member as read-only when it is actually unable to speak at all. */
export interface RoomMemberPosture {
  name: string
  declared: Record<string, unknown>
  refused?: string
  detail?: string
  approval?: string
  tool_grants?: string
  tool_allowlist?: string[]
  budget?: { max_tokens: number; max_dollars: number }
}

/** Which agent binding a member IS.
 *
 *  🔑 `configured: false` means the binding was DELETED from `config.json` after the member
 *  was added, and in that case `model`/`provider` are EMPTY rather than the default agent's.
 *  Empty here means unknown and must render as unknown — the backend deliberately does not
 *  resolve through the ordinary binding path, which falls back to `default_agent` and would
 *  report another agent's model as this member's. */
export interface RoomMemberBinding {
  name: string
  configured: boolean
  model: string
  provider: string
  description?: string
  /** Set when `model` cannot run — the member answers on the chat model, and its turns say so. */
  model_unavailable?: { why: string; fix: string } | null
}

/** One transcript line. `speaker` is the member name, `''` for the human. A line whose
 *  `role` is `system` was written by the ROOM (today: a tool refusal) and carries the
 *  member's name as its speaker for attribution — so it must not render as that member
 *  having said it. */
export interface RoomMessage {
  role: string
  content: string
  ts?: string
  speaker?: string
}

export interface RoomDetail {
  room: RoomRecord
  member_posture: RoomMemberPosture[]
  member_bindings: RoomMemberBinding[]
  messages: RoomMessage[]
}

/** The answer to a human message: the transcript including that message, plus the room as it
 *  stands once the message's turns are queued. `room.owed` is the FIFO queue in the order the
 *  members will answer, and `owed: []` is meaningful — nobody was listening — which is what lets
 *  the UI tell that from "the answers have not landed yet". */
export interface RoomMessagePosted {
  messages: RoomMessage[]
  room: RoomRecord
}

/** One recorded disagreement between two stored claims.
 *
 *  Every conflict is a deterministic finding — two claims that provably cannot both hold — so
 *  there is no tier to distinguish on a row. `prefer` is the source-precedence ladder's advice —
 *  "" when it cannot decide, which is the honest answer for two same-tier sources. */
export type KnowledgeConflict = {
  item_id: string
  item_title: string
  left_claim: string
  right_claim: string
  left_item: string
  right_item: string
  kind: 'value' | 'polarity' | 'number'
  prefer: 'left' | 'right' | ''
  detail: string
  confidence: number
  /** The pair's id, the same whichever item holds the entry: a hash of the two item ids. */
  id?: string
  /** The owner's call on the pair: the id of the item to go by, `both`, or "" for none. */
  choice?: string
}

/** One typed edge between knowledge ITEMS (`item_relations`), distinct from the
 *  entity-level `KnowledgeRelation` above. `provenance` separates a deterministic
 *  extraction (confidence 1.0) from a model's inference. */
export type KnowledgeItemRelation = {
  item_id: string
  title: string
  relation: 'supersedes' | 'contradicts' | 'derived_from' | 'depends_on' | 'part_of'
  confidence: number
  provenance: 'extracted' | 'inferred'
}

/** A knowledge shelf. `manual` holds an explicit membership list; `smart` stores a
 *  query re-run on read, so it stays current with no backfill. `item_count` is null
 *  for a smart shelf — counting it would mean a search per shelf on every rail render. */
/** One tag in the taxonomy: id, parent, and a LIVE usage count (computed from the
 *  join, scoped to the active non-archived library — so it agrees with the flat
 *  `knowledgeTags()` autocomplete list and with the corpus overview). */
export interface KnowledgeTag {
  id: number
  name: string
  parent_id: number | null
  parent_name: string | null
  usage_count: number
  /** The part of `usage_count` the Library's tag filter lists: the files an indexed source
   *  brought in are left out, so a link to the tag says what it opens. */
  listed_count?: number
  /** The reports whose scope reads it, by naming it or one of its ancestors. */
  reports?: { id: string; name: string }[]
}
/** Curation ops the bulk endpoint accepts. `delete` is deliberately not one of them:
 *  every op here is reversible, and an irreversible action beside them would be one
 *  mis-click from data loss (the same exclusion the chat bulk endpoint makes). */
export type KnowledgeBulkOp =
  | 'collect' | 'uncollect' | 'read_state' | 'favorite' | 'archive' | 'restore' | 'pin'
export interface KnowledgeBulkResult {
  ok: boolean
  op: KnowledgeBulkOp
  changed: string[]
  /** Already in that state — distinct from a failure, so the UI can say
   *  "8 were already read". */
  unchanged: string[]
  missing: string[]
}
export interface KnowledgeCollection {
  id: string; name: string; kind: 'manual' | 'smart'; query?: string; icon?: string
  position?: number; item_count?: number | null; created_at?: string; updated_at?: string
}
// The library landing surface's four shelves in one read.
// `count` here is DERIVED from the same query that produces a shelf's items — unlike
// `KnowledgeCollection.item_count`, which counts archived members the opened shelf hides.
// `count_capped` says the smart-resolve cap was hit, so the UI can render "200+" instead of
// passing a cap off as a total.
// One reading highlight on a knowledge item. Anchored by TEXT,
// not by offset: the reader renders markdown, so a character index into the item's source
// does not survive the transform. `occurrence` says WHICH instance of `quote` this is, so
// two highlights of a repeated sentence stay distinct. See pages/knowledge/readingAnchors.ts.
export interface KnowledgeAnnotation {
  id: string; item_id: string; quote: string; occurrence: number; note: string; created_at: string
}
// A near-duplicate candidate for one item. Deliberately NOT a
// `KnowledgeItem`: the backend returns a lean row and never the embedding, and `reason` is the
// scorer's own account of WHY these two look alike — the only thing that makes a destructive
// merge reviewable rather than a leap of faith. See knowledge/store.py::find_duplicates.
export interface KnowledgeDuplicate {
  id: string; title: string; item_type: string; created_at: string; word_count: number; reason: string
}
/** One item's duplicates lookup. `not_compared` counts the items titled like it that another
 *  embedding model embedded, which no score can compare with it; `not_compared_note` is the
 *  server's sentence about them (`""` at 0), so an empty list is not read as "no copy exists". */
export interface KnowledgeDuplicateScan {
  duplicates: KnowledgeDuplicate[]; not_compared: number; not_compared_note: string
}
// What a merge moved to the survivor. The route reports it per relation so the UI can tell the
// user what it actually did ("3 collections, 2 mentions") instead of a bare "Merged".
export interface KnowledgeMergeResult {
  ok: boolean; kept: string; merged: string
  moved: {
    collections: number; tags: number; mentions: number; annotations: number
    relations: number; citations: number
  }
}
// ── Structural editing verbs ──
// One section boundary a split may cut on. `offset` is a character offset into the item's body,
// so the caller slices at it without re-deriving headings — and it is the SAME boundary the
// chunker sections on, which is why a split's halves re-chunk along the seam the reader chose.
export interface KnowledgeSection {
  offset: number; line: number; title: string; level: number; chars: number
}
// One inbound reference a verb would break. `relinkable` is the whole reason these are reported
// separately from a refusal: a break the store can repair is an OFFER, one it cannot is a warning
// the reader weighs. A UI that rendered both the same way would present a decision with no choice
// in it. `refs` are the ids of the items doing the referring.
export interface KnowledgeRestructureBreak {
  kind: 'citation' | 'citation_chunk' | 'wikilink' | 'annotation' | 'kind_contract' | string
  message: string; relinkable: boolean; refs: string[]
}
export interface KnowledgeRestructurePlan {
  verb: string; item_id: string; summary: string; token: string
  affected: string[]; breaks: KnowledgeRestructureBreak[]
  relink_offered: boolean
  detail: Record<string, unknown>
}
export interface KnowledgeRestructurePreview {
  confirmed: false; token: string; plan: KnowledgeRestructurePlan
}
export interface KnowledgeRestructureResult {
  ok: boolean; confirmed: true; kept: string; created: string[]
  undo_token: string; summary: string
  // True when this response REPLAYS an earlier application of the same token rather than
  // restructuring again — the server's answer to a doubled submit.
  idempotent: boolean
  annotations_moved?: number; citations_widened?: number
  moved?: KnowledgeMergeResult['moved']
  wikilinks_relinked?: { items: number; links: number }
  logical_key?: string; title?: string; kind?: string
}
export interface KnowledgeUndoEntry {
  token: string; verb: string; item_id: string; summary: string; created_at: string
}
export interface ChatFolder { id: string; name: string; order?: number; collapsed?: boolean; parent_id?: string }
export interface ChatTag { id: string; name: string; color?: string; order?: number; status?: boolean }
// A PROPOSED organization for an untagged chat. `tags` are NAMES, not ids — a
// proposed tag may not exist yet and is created (via the shared tag helper) only on accept.
// Holding one of these changes nothing about the session; only organizeAccept applies it.
export interface OrganizeProposal {
  session: string; folder_id: string; folder_name: string; tags: string[]
  source: 'title' | 'workspace' | 'channel' | 'llm' | string; reason: string; dedup_key?: string
}
// Magic re-tag batch job (POST/GET /api/sessions/retag-all). status 'idle' only
// appears on the GET before any job has run.
export interface RetagJob { id?: string; status: 'idle' | 'running' | 'done' | 'error' | 'cancelled'; done?: number; total?: number; updated?: number; skipped?: number; errors?: number; current?: string; error?: string }
export interface TagColumn { id: string; name?: string; tag_ids?: string[]; mode?: 'any' | 'all' | 'none'; order?: number; include_untagged?: boolean }
export interface ChatHistoryMsg {
  role: string; content: string; ts?: string; cls?: string
  // tool/permission messages carry meta {tool_call_id, input, purpose, output?, done?};
  // an assistant message that used episodic recall carries memory_citations; the message
  // that STARTED a turn which loaded skills (the user's, or a loop's nudge, an automation's or a
  // subagent report's row) carries skills_used — absent, never
  // `[]`, when the turn loaded none, and never listing a REFUSED skill (named to the agent
  // but never loaded). `finish_reason: 'length'` marks a reply cut at the model's output cap —
  // absent when the reply finished on its own. A user message that ran a saved prompt carries
  // `ran_prompt`: the prompt's name and the text the agent was sent in its place. A row the
  // gateway took in from outside (such as a scheduled run's result) carries `from_outside`.
  meta?: { tool_call_id?: string; input?: string; purpose?: string; output?: string; done?: boolean; tool?: string; memory_citations?: { n: number; id: string | null; preview?: string; kind?: 'lesson' }[]; skills_used?: { name: string; state: string; loaded_tokens: number }[]; finish_reason?: string; model_substitution?: string; ran_prompt?: { name?: unknown; text?: unknown }; from_outside?: unknown; steered?: boolean }
}

/** One question an agent put to its owner (`owner_questions`), as its card shows it: every string
 *  masked, options in the order asked. `free_text` says they may answer in their own words too. */
export interface AgentQuestion {
  question: string
  header: string
  multiSelect: boolean
  free_text: boolean
  options: { label: string; description: string }[]
}
/** Their answer to one question: the options they chose, by each one's place in the list, and their words. */
export interface QuestionAnswer { selected: number[]; other: string }
/** The `question_card` frame, and each of a session's `pending_questions`. `answerable: false` is a
 *  question shown with no way to send an answer back (`note` says so); nothing waits on it. */
export interface QuestionCardFrame {
  id: string
  session: string
  tool_call_id: string
  questions: AgentQuestion[]
  asked_by: string
  ts: number
  answerable: boolean
  note?: string
}

// ── workspace / build entity types ──
export interface NotificationItem {
  kind: string; title: string; body: string; ts: string
  /** What the kind is called, in its registration's words — set when the kind is registered.
   *  The one name for a kind the display map has no row for: an app's proposal kind. */
  kind_label?: string
  /** The Inbox row's kind when the note was raised for one (`proposal` for an app's proposal). */
  item_kind?: string
  job_id?: string; loop_id?: string; loop_kind?: string; acked: boolean
  /** A deep link into the thing this note is ABOUT — `#/triggers?open=<id>` for a trigger fire,
   *  `#/workflows/runs/<id>` for a run. Caller-supplied meta, so it is followed only as an in-app
   *  route (`notificationLink`), never as a URL. */
  statusUrl?: string
  /** Set on the passive notice an `auto_with_undo` action leaves.
   *  `reversal_id` is the RECORD id the undo endpoint takes; `reversal` is the provider's own
   *  opaque handle, carried for the audit trail only and never sent back by the UI. */
  reversal_id?: string; reversal?: string; action_type?: string; rung?: string
  /** Set on the note the trust gate raises for someone new (`channel_trust.note_unknown_sender`):
   *  `event: 'channel.unknown_sender'`, who wrote (`sender_id`, `sender_name`) on which chat channel
   *  (`provider`), and the `actions` it offers. `trust_answer` is the owner's answer once given,
   *  platform-owned, so a note never arrives answered. */
  event?: string; provider?: string; sender_id?: string; sender_name?: string; actions?: string[]
  trust_answer?: 'allowed' | 'denied'
  /** Set on the note a pending approval's Inbox row raises (the row's `refs`, which every
   *  attention item's notification carries): the approval's REGISTRY id, what `resolveApproval`
   *  takes. `inbox_item` is that row's id. */
  approval?: string; inbox_item?: string
}
// Schedule job — the schedule-kind projection of a Trigger (from /api/triggers).
// Three orthogonal axes: schedule KIND (every/cron/at), the action (provider +
// config), and delivery/context (channel, silent, timezone, skip_dates, strict).
export type ScheduleKind = 'every' | 'cron' | 'at'
// 'other' is a STATE, not a choice: the automation's action is a provider this form cannot
// edit (notify, digest, remediation, …). It exists so the form stops presenting such a trigger
// as an agent prompt — and so `_scheduleBodyToWire` knows not to invent an action for it.
export type ScheduleExecMode = 'agent' | 'script' | 'command' | 'other'
export interface ScheduleJob extends ListPlace {
  id: string; name: string; message: string; enabled: boolean
  // attribution — see the same pair on `Trigger`. A schedule row is served by the same
  // store, so it carries the same verdict, and the same `served_by`.
  author?: string; read_only?: boolean; served_by?: string
  // Brought over from an older version and not switched on by the owner yet — see `Trigger`.
  needs_review?: boolean
  // What it is not allowed to use — see `Trigger`.
  needs_grant?: string[]
  // The report this automation is the schedule of, else null: its time and switch are the
  // report's, its name comes from the report, and deleting it leaves the report unscheduled.
  report_id?: string | null
  // Why its agent may do less than its step asks, now — see `Trigger`.
  held_back?: HeldBack | null
  // Which version of its workflow it runs — see `Trigger`.
  workflow_version?: AutomationWorkflowVersion | null
  // Switched off by a restore until it is resumed — see `Trigger`.
  restore_hold?: RestoreHold
  schedule: string                          // human-rendered cadence string
  cron_expr?: string | null                 // when kind=cron
  every_secs?: number | null                // when kind=every
  at_ts?: number | null                     // when kind=at: the one time it runs, epoch seconds
  created_ts?: number | null
  // 🔴 NOT a run outcome. `schedule_view.py` aliases the trigger's `health_status` onto this name
  // for wire compatibility, so its vocabulary is `TriggerHealth` (`ok | degraded | parked |
  // failing`) plus the legacy `error` — and it DEFAULTS to `ok` on a trigger that has never fired.
  // Reading it as a run status is the two-vocabularies-one-dot defect (issue 496): `triggerMeta`
  // lands it in `Trigger.health` and `triggerStatusMeta` owns when it may speak.
  last_status?: string | null
  last_run_status?: string | null          // newest run record status: success|failure|timeout|launched (persistent)
  last_run_source?: RunSource | null        // what started its newest run (`triggers.run_source`)
  // The LIFECYCLE state (`active | paused | autopaused | parked | quarantined | retired`). The clock
  // projection was the last of the three to omit it, so an autopaused and a quarantined schedule
  // both arrived as `state: null` and rendered the identical "failing" dot (issue 496).
  state?: string | null
  run_count?: number
  agent?: string | null; model?: string | null
  // The folder an agent schedule's agent works in (its action's `cwd`), '' / null for the
  // workspace. Read back so the edit form sends it again: the form rebuilds the agent action from
  // its own fields, and a field it did not carry was dropped by every save.
  cwd?: string | null
  // Where results go on a chat channel: `<name>` (your DMs there) or `<name>:<target>` (a chat on
  // it), the delivery route without its `channel:` prefix. `channel_problem` is the server's
  // sentence when that channel can't take them (not set up here, or an id it refuses), else ''.
  channel?: string | null; channel_problem?: string; approval_mode?: string | null
  silent?: boolean; strict_schedule?: boolean; timezone?: string | null
  skip_dates?: string[]
  // Failure routing. `failure_delivery` is `Trigger.failure_delivery` verbatim — '' means
  // "inherit `delivery`", which is `route_for`'s fall-back branch, so the empty string is a real
  // value and not an absent one. `failure_dedupe` is the flattened `failure_policy.dedupe_hash`: the
  // form owns one key of that dict and must not send (and so clobber) `autopause_after` beside it.
  failure_delivery?: string | null; failure_dedupe?: boolean
  // What a missed time does (`Trigger.catch_up`): false (the default) waits on the Triggers page's
  // review; true runs it once by itself, late. See `MISSED_RUN_CHOICES`.
  catch_up?: boolean
  script?: string | null; command?: string | null  // zero-token exec modes
  action?: { provider?: string; config?: Record<string, unknown> }  // canonical {provider, config}
  last_run_ts?: number | null; next_run_ts?: number | null
  has_result?: boolean; last_result?: string | null; last_error?: string | null
  is_running?: boolean; running_since?: number | null; has_session?: boolean
  // Parse errors from the store's lenient load: a schedule the store kept despite a
  // malformed field still lists, carrying its errors so the row can flag "needs attention"
  // rather than hiding an automation the user cannot otherwise debug — the same `broken`
  // contract the store-trigger wire row (`WireTrigger`) already carries.
  broken?: string[]
  // The same row's WARNING-severity issues — `broken`'s sibling, and absent from this wire until
  // issue 531. `validate_spec` warns for any interval under the 900s LLM-invoking floor and its own
  // comment promised the row would be "visibly flagged"; the projection carried `errors` only, so
  // the warning existed in memory and on no surface. Advisory, not a fault: the trigger runs as
  // authored (the backend deliberately warns rather than refusing), which is why it is a separate
  // list and not folded into `broken`.
  warnings?: string[]
  // The revision the edit form's save names (`lib/staleWrite.ts`): a digest of the automation as
  // the form edits it, run state left out — so a save made after the agent or another tab changed
  // it is refused rather than written over that change.
  revision?: string
}
/** What started a run of an automation, as its history row says (`triggers.run_source`): you
 *  (Run now, `personalclaw cron trigger` typed at a terminal, your answer, the restart review's Run
 *  now); what fires it on its own; or who else asked for it by name. */
export type RunSource =
  | 'you'
  | 'schedule' | 'event' | 'webhook' | 'view' | 'chain' | 'file' | 'page' | 'idle'
  | 'agent' | 'app' | 'automation' | 'program'
// One run record from /history (no trace) or /history/{run_id} (with trace).
export interface ScheduleRun {
  // 🔴 `id` is a FireRecord's OWN key and `did_ids`/`suppressed_ids` are lists of it. A
  // projected row carries NO `run_id`/`job_id` — measured, `run_id` comes back `''` — so a
  // consumer matching the split on `run_id` silently matches nothing.
  id?: string
  run_id?: string; job_id?: string; job_name?: string
  trigger?: string                          // the run's typed exit (ok | failed | …) or its outcome
  // What started the run (`triggers.run_source`): you, the automation's own clock or what it
  // watches, or an agent, an app, another automation or a program asking for it. Only a run of
  // yours passes over the hourly cap and the failure streak. "" on a row written before rows said.
  source?: RunSource | ''
  // ISO-8601 on `/api/triggers/history`, epoch seconds on the schedule endpoints — the
  // union is the honest declaration, and every reader goes through `epochSeconds`.
  started_at?: number | string; finished_at?: number | string; duration_ms?: number
  status?: string                           // "success" | "error"
  summary?: string; error?: string; trace?: string
  // 🔴 The TYPED fire outcome. `/api/triggers/history` returns FireRecord rows, whose
  // vocabulary is `ran | skipped_gate | blocked_injection | deferred | …` on `outcome` — NOT
  // `status`, which a FireRecord does not carry at all. Absent from this type, every projected
  // row arrived with `status: undefined` and the Schedule widget's local mapper fell through to
  // its default branch, rendering a quiet-hours SUPPRESSION as "ran".
  outcome?: string
  reason?: string                           // the mandatory one-line why, for any non-clean row
  weight?: string                           // "ledger" | "full" — a ledger row has no openable run
  incomplete?: boolean                      // this row SUMMARISES N fires ("at least N")
  // 🔴 THE ROW'S IDENTITY AND ITS LABEL, on the unified shape (issue 466). This type describes TWO
  // endpoints, and only the per-trigger one sends `job_name`/`job_id`; the cross-trigger
  // `/api/triggers/history` sends `trigger_id` and (since 466) `trigger_name`. Neither was declared
  // here, so the Schedule widget's `r.job_name || r.job_id || 'Schedule'` could not resolve on a
  // projected row and fell all the way to the literal — measured: five different automations, five
  // rows reading "Schedule", and four of them failures nobody could tell apart.
  //
  // Every field on this interface is optional, which is exactly why an 8-of-8 shape mismatch
  // compiled silently for a month. The type cannot fix that alone (the two endpoints genuinely
  // disagree), so the enforcement lives in `tests/test_dashboard_widget_payload_reads.py`, which
  // derives BOTH sides — what the handler really sends and what the widget really reads.
  trigger_id?: string
  trigger_name?: string
  // The work a launched run started, which ends later: `workflow:<run id>` for a workflow run,
  // `subagent:<id>` for an agent (`schedule_history.ScheduleRun.work_id`).
  work_id?: string
  // What the duty gate said about this fire (#3860): on a fire it held, the gate, the app that
  // supplied it, the working hours it judged against and its reason; on a fire it let through
  // because it failed, the same with `failed_open` (`schedule_history.ScheduleRun.gate`).
  gate?: RunGate
}
export interface RunGate {
  gate?: string; provider?: string; app?: string; hours?: string; state?: string; reason?: string
  failed_open?: boolean
}
// Task entity. The wired-today fields match the backend Task dataclass
// (open/in_progress/done/cancelled/blocked, flat `project` string, `labels`).
// The richer fields (exit_criteria, action_plan, typed dependencies, phased
// notes, agent_instructions_template, task_list hierarchy) anticipate the
// TasksMultiServer construct — the UI renders them but the backend may not
// persist them yet (surfaced with a "soon" tag in the form).
export type TaskStatus = 'open' | 'in_progress' | 'blocked' | 'done' | 'cancelled' | 'skipped'
export type TaskPriority = 'critical' | 'high' | 'medium' | 'low' | 'trivial'
export type DependencyType = 'BLOCKS' | 'REQUIRED_FOR'
export interface TaskDependency { task_id?: string; depends_on_task_id?: string; dependency_type?: DependencyType }
export interface ExitCriterion { description: string; status?: 'incomplete' | 'complete'; comment?: string; met?: boolean }
export interface ActionPlanItem { content?: string; description?: string; sequence?: number; completed?: boolean }
export interface TaskNote { content: string; timestamp?: string; created_at?: string; phase?: 'research' | 'execution' | 'general' }
export interface ProjectItem {
  id: string; name: string; is_builtin?: boolean; status?: 'active' | 'archived'; workspace_dir?: string; context_dir?: string; name_locked?: boolean; agent_instructions_template?: string; brief?: string; task_list_count?: number; created_at?: string; updated_at?: string
  /** The revision of each field a write replaces as a whole document — the agent-instructions
   *  text — taken from this same read (`lib/staleWrite.ts`). */
  revisions?: { agent_instructions_template?: string }
  /** The bound folder's real path and the trust decision recorded for it, judged on the gateway
   *  by the guardrail's own rule, so `~/code/garden`, a symlink to it and its real path read one
   *  decision; `null` with no folder. Served by one project's read (`GET` and `PUT
   *  /api/projects/{id}`); absent on the list, on the create and import answers, and on a read an
   *  app makes with its own token. */
  folder?: ProjectFolder | null
  /** The loop this project was made for, when a loop made its own project with none chosen:
   *  its kind and name, both `""` once the loop is deleted; `null` for any other project, and
   *  once the owner renames it, writes its brief, or starts a chat or another loop in it. */
  made_for?: ProjectMadeFor | null
  /** Whether the bound folder is there, by the folder picker's rule; `""` with no folder. On the
   *  list read only, and not on an app's. */
  folder_state?: FolderState
}
/** The loop a project was made for: its kind and name as the loop's reads show them, `""` for both
 *  once the loop is deleted, and a `null` kind when the gateway could not read the loops. */
export interface ProjectMadeFor { work: string; kind: string | null; name: string }
export type FolderState = 'ok' | 'missing' | 'unreadable' | ''
/** `trusted`: automations may change files and run commands in it; `preview`: they read, change
 *  only the files a run's Allow names, and run no commands; `unknown`: nothing is decided yet (or
 *  the decision could not be read), so they are held as in `preview` until the owner decides. */
export interface ProjectFolder { resolved: string; trust: 'trusted' | 'preview' | 'unknown' }
export interface ProjectLinkedItem { id: string; name: string; status: string; error_message?: string | null }
/** How far a run-written knowledge item travels. CLOSED — the two
 *  values the backend can send; a view that renders these must handle both explicitly. */
export type SharingPolicy = 'private' | 'shared'
/** A knowledge item surfaced in a project's view. `source_project` is "" for the project's
 *  own items and the OWNING project's name for a `shared` item from another container.
 *  `contributor` is "" for anything the local owner wrote and a teammate's handle for a
 *  foreign contribution that came back from a shared store — the backend resolves
 *  "is this mine?", so the client never compares handles itself. */
export interface ProjectKnowledgeItem {
  id: string
  title: string
  kind: string
  summary: string
  updated_at: string
  project_id: string
  run_id: string
  sharing_policy: SharingPolicy
  source_project: string
  contributor: string
}
// Work board. `WorkRow` mirrors `containers.BoardRow.to_dict()`;
// `WorkSection` is one heterogeneous source's own status (per-section isolation — a failed
// source degrades ONE section, never the board); `board` is the state-grouped view with
// needs-input pinned first.
export type WorkState = 'needs_input' | 'working' | 'queued' | 'suspended' | 'review' | 'done'
/** How a `done` row ended (`containers.BoardOutcome`); `''` on a row that has not ended. */
export type WorkOutcome = 'completed' | 'cancelled' | 'skipped' | 'failed' | 'stopped' | 'ended_early' | 'declined'
export interface WorkClaim { holder: string; expires_at: number; taken_at: number; renewals: number }
export interface WorkRow {
  run_id: string; title: string; state: WorkState; origin: string; project_id: string
  claim: WorkClaim | null; collapsed: boolean; attention: boolean; resumable: boolean
  outcome: WorkOutcome | ''
  /** WHAT the row is. `run_id` holds each source's own id, so this is what says where the row
   *  opens and which resume applies — `origin` says who started the work, and a loop row is
   *  `manual` exactly like a run a user started. */
  source: 'run' | 'loop' | 'task'
  /** A loop row's kind (a `code` loop opens in Code); empty for runs and tasks. */
  kind: string
  /** When the work last changed (`%Y-%m-%dT%H:%M:%SZ`): the newest of a run's completed, started
   *  and created stamps, or a run started as a loop's newest cycle; a loop's newest cycle, else the
   *  newest of when it completed, started or was created; a task's own `updated_at`. `''` when
   *  the source keeps none. */
  updated_at: string
}
export interface WorkGroup { state: WorkState; count: number; attention: number; rows: WorkRow[] }
export interface WorkSection { name: string; items: WorkRow[]; status: 'ok' | 'loading' | 'error'; error: string; loadedAt: number }
export interface WorkBoard {
  board: WorkGroup[]; sections: WorkSection[]
  completeness: 'complete' | 'inferred' | 'partial' | 'error'
  attention: number; loadedAt: number
}
/** `GET/PUT /api/projects/settings`: the default project (`""` for none) and the pinned
 *  projects, in the owner's order. Either key alone is a whole `PUT`. */
export interface ProjectSettings { default_project_id: string; pinned_project_ids: string[] }
/** `GET/PUT /api/project-defaults/{id}` (#4256): how new chats in a project start, every key
 *  optional. A new chat keeps a copy of them from its start, so a save changes new chats only. */
export interface ProjectDefaults {
  agent?: string; model?: string; effort?: '' | 'low' | 'medium' | 'high' | 'max'
  permission_mode?: 'normal' | 'trust_reads'; extra_folders?: string[]
  starters?: { title: string; prompt: string }[]
}
export interface ProjectDefaultsRead { defaults: ProjectDefaults; revision: string; effective_global: Record<string, unknown> }
/** The server-side cap on a project or task-list NAME, mirroring `hierarchy.MAX_NAME_LEN`.
 *  Kept in step by `projectNameCap.test.ts`, which reads the Python constant — a name field
 *  bounded here but not there (or vice versa) is exactly the drift that let 3000 characters
 *  persist (#514). */
export const MAX_NAME_LEN = 200
export interface TaskListItem {
  id: string; name: string; project_id: string; agent_instructions_template?: string
  created_at?: string; updated_at?: string
  /** Tasks in this list. ABSENT when the count could not be computed — the hub renders the badge
   *  only for a number, so a missing reading hides it rather than claiming zero. */
  task_count?: number
  /** The loop whose phase list this is, `''` for any other list, the goal loops' shared
   *  Sub-goals list included. Served by `GET /api/task-lists`; the single-list reads and a list
   *  just created carry none. A loop's steps belong to the loop, so a project can show them inside
   *  it rather than as its own tasks. */
  loop_id?: string
}
export interface BlockReason { is_blocked?: boolean; blocking_task_ids?: string[]; blocking_task_titles?: string[]; message?: string }
export interface TaskItem {
  id: string; title: string; status: string; description?: string
  provider?: string; project?: string; assignee?: string; priority?: string
  // WHO created it — distinct from assignee, who does it.
  author?: string
  labels?: string[]; depends_on?: string[]; due?: string; url?: string
  // Whether the due date is announced the day before; on unless the task opted out.
  due_reminder?: boolean
  created_at?: string; updated_at?: string
  // rich / forward-looking (may be absent from the backend today)
  task_list?: string
  dependencies?: TaskDependency[]
  exit_criteria?: ExitCriterion[]
  action_plan?: ActionPlanItem[]
  notes?: TaskNote[]
  research_notes?: TaskNote[]
  execution_notes?: TaskNote[]
  agent_instructions_template?: string
  block_reason?: BlockReason
  blocked_reason_kind?: string
  task_list_id?: string
  order?: number
  comment_count?: number
  // The revision the task page's Save names (`lib/staleWrite.ts`), on every task read and write
  // answer — the graph's rows carry none, and nothing saves from them.
  revision?: string
  // present only on a PUT response: the full set of tasks whose status cascaded
  // (the edited task + auto-block/unblock'd dependents) so the client patches all.
  reconciled?: TaskItem[]
  // The workflow run a task came from (`Task.workflow_binding`), null for a task a person made.
  // `managed`: the run files it for one of its own steps and keeps its status — nobody's to do.
  workflow_binding?: { run_id: string; node_id: string; managed?: boolean } | null
}
/** A task write that replaces no list — what `api.updateTask` sends. The lists (labels, criteria,
 *  plan, notes, dependencies) are replaced whole by a write, so they go through `api.saveTask`,
 *  which names the revision they were read at. */
export type TaskScalarEdit = Partial<Pick<TaskItem, 'title' | 'description' | 'status' | 'priority' | 'assignee' | 'due' | 'task_list_id'>>
// Server DAG snapshot (GET /api/tasks/graph) — adjacency + analysis.
export interface TaskGraphEdge { from: string; to: string; type: DependencyType }
export interface DependencyAnalysis {
  completion_pct: number; leaf_task_ids: string[]; root_task_ids: string[]
  critical_path: string[]; cycles: string[][]
  bottleneck_tasks?: { id: string; dependents: number }[]
}
export interface TaskGraphData { tasks: TaskItem[]; edges: TaskGraphEdge[]; analysis: DependencyAnalysis }
export interface TaskComment { id: string; task_id: string; author: string; body: string; created_at: string }

// A decompose proposal — one task the loop intake suggests (index-based deps).
export interface ApiProposedTask { title: string; description?: string; priority?: string; depends_on?: number[] }

// The old SOP types (WorkflowStep/Scope/Graph/Item/Match) lived here; the workflow
// run/def types below replaced them.
//
// The stub stays: it is the shape the loop plan-review pickers type against, and the
// persisted `workflow_ids` field still flows through them. Kept separate from
// `WorkflowDef` rather than merged, because the picker wants a flat label list while a
// def is a node TREE — collapsing them would force the picker to understand the spec.
export interface WorkflowDefStub {
  id: string; name: string; description?: string; enabled?: boolean
  scope?: string; tags?: string[]; steps?: Array<{ id?: string; title: string; instruction?: string }>
}

// ── Workflows ──
// A node in a spec tree. Kind-specific settings live in `config` (the backend's
// tolerant-reader contract), so this type stays valid as node kinds gain fields.
export interface WorkflowNode {
  kind: string; id?: string
  /** The author's name for the step — what a run's rows, ending and failure lines call it. */
  label?: string
  children?: WorkflowNode[]
  body?: WorkflowNode
  cases?: Record<string, WorkflowNode>
  default?: WorkflowNode
  config?: Record<string, unknown>
  needs?: string[]
}
export interface WorkflowDefSummary {
  name: string; description: string; source: string; version: number; tags: string[]; provider: string
}
/** A template WITH its surfacing state — the row `GET /api/workflows/surfacing` returns.
 *  Separate from WorkflowDefSummary because the thin list is on the picker's hot path and
 *  deliberately does not pay for a per-def run-history lookup; this is what the templates
 *  list renders. */
export interface WorkflowSurfacingRow {
  name: string; provider: string
  surface_mode: 'off' | 'passive' | 'suggest'
  summary: string; when_to_use: string
  cadence_days: number
  escalation: 'manual' | 'auto'
  packs: string[]
  guided: boolean
  freshness: 'never_run' | 'fresh' | 'due_soon' | 'overdue' | 'stale'
  overdue: boolean
  last_completed_at: number
  hands_off_to: Array<{ target_def: string; condition: string; context_fields: string[]; requires_user_request: boolean }>
}
/** One reachability-doctor finding: a def no channel can produce. Typed CODE, not prose — the
 *  backend learned that lesson when a message containing the word "secret" was matched as if it
 *  were one. */
export interface WorkflowSurfacingFinding { name: string; code: string; detail: string }
// One declared input. Named (rather than inlined on WorkflowDef) because the run dialog builds
// its fields from these, and a picker that could not reference the type would re-describe it.
export interface WorkflowInputParam {
  type?: string; required?: boolean; default?: unknown; help?: string
  /** Which loop column a loop-kind launch puts in this input (`InputParam.loop_field`): `task` marks
   *  where the template takes the job it is given. Absent on every other input. */
  loop_field?: string
}
export interface WorkflowDef {
  name: string; description?: string; version?: number; source?: string; provenance?: string
  root: WorkflowNode
  inputs?: Record<string, WorkflowInputParam>
  tags?: string[]
  metadata?: {
    risk?: string
    requirements?: Record<string, string[]>
    // How the template is driven — surfaced in the picker so a user choosing a
    // template can see a concrete example rather than inferring one from the node tree.
    steering_examples?: Array<{ event?: string; description?: string }>
    /** Declared template-to-template transitions (`DefMetadata.hands_off_to`). The def
     *  payload has always carried these — `DefMetadata.from_dict` parses them on the bundled-def
     *  load path — but this type declared only 3 of the backend's 20 metadata keys, so the field
     *  was invisible to TypeScript and no surface could read it. `handoffs_from_def` drops entries
     *  with no `target_def`, so the FE applies the same filter rather than rendering an edge that
     *  points nowhere. */
    hands_off_to?: WorkflowHandoff[]
    /** Whether this template is published as an A2A skill. Optional and
     *  DEFAULTS TO FALSE on both sides — an absent key means unpublished, which is what every
     *  template authored before A2A existed looks like. The detail page's toggle reads this and
     *  writes it through `publishWorkflowToA2A`, never through `saveWorkflowDef`: a one-bool
     *  change must not re-validate the whole definition, and a template that was savable when it
     *  was authored must not become unpublishable because the validator has grown since. */
    a2a_published?: boolean
  }
}
/** One declared transition out of a template. `condition` is prose (when to take the edge);
 *  `context_fields` name what carries over; `requires_user_request` marks an edge the system must
 *  never take on its own. */
export interface WorkflowHandoff {
  target_def: string
  condition?: string
  context_fields?: string[]
  requires_user_request?: boolean
}
/** Who saved a workflow version, as the door it came through says (`workflows/versions.py`
 *  `SAVERS`); `''` for a version recorded before the history said. */
export type WorkflowSaver =
  | 'owner' | 'publish' | 'agent' | 'refiner' | 'import' | 'app' | 'shipped' | 'brought_in' | ''
/** One recorded template version. Immutable once written; a run records the number it
 *  executed, and a restore is an edit saved as the newest version. */
export interface WorkflowVersionRow {
  version: number
  saved_by: WorkflowSaver | string
  created_at: string
  note: string
  run_ids: string[]
  ops_count: number
}
/** One typed op in a version-to-version diff (the engine's own vocabulary). */
export interface WorkflowVersionOp {
  op: string // insert | delete | update_node | move | set_input
  node_id?: string
  kind?: string
  fields?: string[]
}
/** A template's maturity: L0 draft → L3 mature, from static signals + ledger activity. */
export interface WorkflowMaturity {
  level: number
  label: string // draft | shaping | proven | mature
  signals: Record<string, boolean>
  clean_runs: number
  evaluator_rejected: boolean
}
/** One row of the Run Ledger tab: a past run of this template with its totals. */
export interface WorkflowLedgerRow {
  run_id: string
  status: string
  spec_version: number
  created_at?: string
  // `priced: false` means `cost_usd` is a FLOOR — some completed step booked no cost, so the figure
  // must render "not recorded"/"at least this much", never `$0.00`. Same word and same meaning as
  // `LoopSpend.priced` and `UsageAgg.priced` (#2566). Declared here even though this tab renders no
  // money today, so the column somebody adds later inherits the disclosure instead of the trap.
  totals: {
    tokens?: number
    cost_usd?: number
    priced?: boolean
    steps_completed?: number
    steps_failed?: number
  }
}
export type WorkflowRunStatus =
  'draft' | 'running' | 'paused' | 'needs_input' | 'complete' | 'failed' | 'cancelled' | 'escalated' | 'declined'
// A node INSTANCE. `instance_path` is the engine's addressing key (a foreach body
// produces many instances of one node id), so it — not node_id — is the list key.
export interface WorkflowNodeState {
  instance_path: string; node_id: string; state: string; attempt?: number
  /** The author's name for the step — what the run's ending and every failure line call it.
   *  Absent on a step without one, which has nothing better than its `node_id`. */
  label?: string
  degraded_reason?: string
  // `retryable` is the engine's own verdict (`models.RETRYABLE_CLASSES`): whether a fresh attempt
  // could succeed with nothing changed — what decides whether a failed run offers Retry.
  // `retry_at` (epoch seconds) is when that attempt can run: present only while the provider's
  // circuit breaker is open, when an earlier Retry would be refused without a call.
  failure?: { class?: string; cause_plain?: string; remediation?: string; terminal_reason?: string; retryable?: boolean; retry_at?: number } | null
  // Per-item foreach context: what a "[3/12] auth.py" row needs. Present only on an
  // iterated node — a fan-out of twelve otherwise renders as twelve rows distinguishable only
  // by an index suffix, which is useless for telling which item is stuck.
  item_index?: number; item_total?: number; item_label?: string
  // This node's terminal output was served from the resume/rewind cache rather than
  // freshly produced — "did my edit actually re-run anything?" answered at a glance. A TERMINAL
  // qualifier like `degraded_reason`: absent means freshly produced, so it is never carried
  // forward across events (a re-run after a rewind emits `node_done` WITHOUT it, and carrying
  // the old value would keep claiming a cache hit the run just superseded).
  cached?: boolean
  // "ran on X instead of Y: why" for each call a fallback in the user's model chain served
  // because the model this step asked for could not. The row's `done` is true, and so is the
  // model it names — this says it is not the model that was asked for. Absent when there is none.
  model_substituted?: string[]
  /** What you declined while this step worked ("You declined write_file (notes/plan.md)."),
   *  absent when you declined nothing (`declines.caption`). */
  declined?: string
}
export interface WorkflowRunSummary {
  id: string; workflow_name: string; status: WorkflowRunStatus; spec_version: number
  created_at: string; started_at?: string | null; completed_at?: string | null
  elapsed_seconds?: number; total_tokens?: number; error_message?: string
  attention?: Record<string, unknown> | null
  project_id?: string; mode?: string
  /** The name the run was started under (a loop's name), `''` when it has none. */
  title?: string
  /** The run that spawned this one as a sub-workflow, `''` for a run nothing spawned. */
  parent_run_id?: string
  /** Why a `running` run is doing nothing while incident mode holds it, as its detail says
   *  (`WorkflowRunDetailData.held`); empty otherwise. */
  held?: string
  /** Whose chat's own run it is (`chat_runs.whose`), `null` for a run of yours. */
  chat?: WorkflowRunChat | null
}
/** The chat a chat's own run belongs to: a batch of its subagents, or any run a Temporary or
 *  Incognito chat started. Only that chat's agent and you read it. `mode` is the mode its chat
 *  keeps (`temporary`, `incognito`, `unreadable` when nothing could say, `''` for an ordinary
 *  chat). */
export interface WorkflowRunChat { session: string; mode: string; batch: boolean }
/** A batch `subagent_run` started, before and after its one ask: waiting for its answer
 *  (`asking`), allowed and `starting`, `started` (its `run_id` is its record from then on), or
 *  `not_started`, with the `error` that says why. */
export interface WorkflowBatchState {
  batch: string
  status: 'asking' | 'starting' | 'started' | 'not_started'
  run_id?: string
  /** How many tasks it starts, while it waits. */
  tasks?: number
  error?: string
}

export interface WorkflowRunDetailData {
  run_id: string; workflow: string; status: WorkflowRunStatus; spec_version: number
  error?: string; attention?: Record<string, unknown> | null
  /** EVERY escalation the run raised, oldest first (read from its ledger). `attention` is the one
   *  current-decision slot, which each escalation overwrote. */
  escalations?: Array<Record<string, unknown>>
  tokens?: number; elapsed_secs?: number
  /** The caps the run is held to (`0` = none): its definition's `defaults.budget`, inside what
   *  the run or automation that started it had left, or what its owner raised them to. */
  budget?: { max_tokens: number; max_cost: number }
  /** What its steps and the runs they started booked against those caps. `unpriced_steps` counts
   *  the steps no price covered: the dollar figure leaves each out, so it is a floor. */
  spend?: { tokens: number; dollars: number; unpriced_steps: number }
  /** Paused at a cap: Resume raises what it reached, or, where its dollar cap could not count a
   *  step that had no price, goes on without counting that step. */
  at_budget?: boolean
  /** Paused because its earlier steps did not record the tokens they used, so its token budget
   *  cannot be checked: its Resume goes on with no token budget, the one resume that does not pause
   *  it again. `error` says so in words. */
  tokens_unrecorded?: boolean
  // The containing project (empty when unscoped) — the run view scopes its per-project
  // judge-guidance control on this, since that guidance writes through the project and is
  // what reaches this run's worker and judge sessions.
  project_id?: string
  // The sparse per-run SupervisorPolicy overlay: ONLY the knobs the user
  // overrode, from the five overridable keys (attended, autopilot, max_cycles, idle_secs,
  // success_criteria). `{}` means every knob follows the kind/template default. The
  // prelaunch policy editor renders and PUTs this; frozen once the run launches.
  policy_overrides?: Record<string, unknown>
  /** The overlay's revision from this same read — what the editor's whole-overlay PUT names. */
  revisions?: { policy_overrides?: string }
  /** The loop kind a run was started AS through `POST /api/loops`, `''` for a run started
   *  from a template. With `title`, what heads a loop's run page: the name the user gave the loop,
   *  not its template's (`general-project`). */
  loop_kind?: string
  title?: string
  /** A pause is applied on the controller's next step, so between the click and that step the
   *  status still reads `running`. True in that window, so the page says "Pausing…". */
  pause_requested?: boolean
  /** Why a `running` run is doing nothing while incident mode holds it: it starts no step and
   *  makes no model call, and carries on by itself once the switch is off. Empty otherwise. */
  held?: string
  /** What you declined in the run, one sentence per step, oldest first (`declines.listed`):
   *  "Cycle 2 ended at “work”: you declined write_file (notes/plan.md)." Listed under "Declined
   *  by you", after the run has ended too; while its loop waits, `error` says the cycle it
   *  waits on instead. */
  declined?: string[]
  /** The run is paused because its loop waits for you after one of those Denies: `error` is the
   *  sentence, said as your wait rather than a fault, and Resume runs its next cycle. */
  declined_wait?: boolean
  nodes: WorkflowNodeState[]
}
// One pending human-input gate. `ask` is the typed payload ONE renderer covers
// (approval|choice|text|form), so the inbox card and the run view share a component.
export interface WorkflowContinuation {
  resume_token: string; node_id: string; instance_path: string
  /** `rerun`: the ask of a step that PARKED on the user (browse at a sign-in page) — approving
   *  runs the step again rather than recording the answer as its output (`human_input.Ask`). */
  ask: { kind?: string; prompt?: string; choices?: string[]; fields?: Array<{ name: string; type?: string; label?: string; required?: boolean; choices?: string[] }>; rerun?: boolean }
  /** `attempted`: what the asking step already tried, one line each (a sign-in park's "opened
   *  example.com — it has never been signed in on this machine"). Empty for a gate. */
  handoff: { scope?: string; status?: string; outstanding?: string[]; checks_run?: string[]; next_steps?: string[]; risks?: string[]; attempted?: string[] }
  expires_at: number; expired: boolean
}
export interface WorkflowCascadePreview {
  rerun: string[]; stale: string[]; skipped: string[]; committed_effects: string[]; needs_confirmation: boolean
}
// One review finding as the triage panel receives it: the
// canonical Finding record, plus `auto_fixable`, plus the ANCHOR VERDICT computed
// against the run's diff on this request. `anchor_state: 'unanchored'` with an `anchor_reason` is a
// finding that must be shown as unverifiable rather than as truth — `resolved_path`/`resolved_line`
// are the diff's own spelling of where it landed, and are what the accepted brief cites.
export interface ReviewFinding {
  key: string; severity: string; location: string; problem: string; why: string
  recommended_fix: string; status: string; auto_fixable: boolean; line_text: string
  origin_run_id: string; origin_node_id: string; origin_session_key: string
  // Why a verify panel refuted it, with `status: 'Refuted'`; '' otherwise.
  refute_reason: string
  anchor_state: 'anchored' | 'unanchored'; anchor_reason: string
  resolved_path: string; resolved_line: number; diff_line_text: string
}
export interface WorkflowReviewPayload {
  run_id: string; workspace: string; diff: string; diff_truncated: boolean
  findings: ReviewFinding[]
  counts: { total: number; anchored: number; unanchored: number }
  terminal: boolean
}
// `delivered: false` with `reason: 'nothing_accepted'` is the CORRECT outcome of a full rejection —
// not an error. `handoff_parked` means the run was already terminal, so the brief was saved for a
// follow-up run rather than a fresh one being started unasked.
export interface WorkflowTriageResult {
  run_id: string; dry_run: boolean; brief?: string
  accepted: ReviewFinding[]
  rejected: Array<ReviewFinding & { rejection_reason: string }>
  refused: Array<ReviewFinding & { refused_reason: string }>
  untriaged: ReviewFinding[]
  receipt: { delivered: boolean; reason: string; target: string; brief: string; count: number }
  calibrated?: number
  auto_apply_candidates?: string[]
}
// The reconstructability set for one node — what the inspector drawer renders, live
// while the node is still at work: `state` is then its live state (`pending` before the run
// reached it) and `output` is null, since nothing has been produced yet. `resolved_prompt` is the
// fully-resolved post-binding prompt inline, or a `{ ref }` when it was too large to inline;
// `output` is the node's value, or an `{ artifact_ref }` when the value was offloaded. Every text
// field arrives redacted — the backend strips credentials before this leaves the process.
export interface NodeInspect {
  run_id: string; node_id: string; instance_path: string; state: string
  resolved_prompt: string | { ref: string }
  // Whether the outbound secret/PII scan SUBSTITUTED something on the way to the provider (#3166).
  // `resolved_prompt` is the text the model actually received; without this flag a reader cannot
  // tell a substituted prompt from one whose author typed `[REDACTED_EMAIL]` themselves.
  // `resolved_prompt_scan` carries finding CLASSES only (credential/email/phone/exfil_url/
  // injection) — never a matched value. Optional because a run journaled before #3166 has neither.
  resolved_prompt_redacted?: boolean
  resolved_prompt_scan?: string[]
  resolved_inputs: Record<string, unknown>
  output: unknown | { artifact_ref: string }
  attempts: Array<Record<string, unknown>>
  ledger_events: Array<Record<string, unknown>>
  cached: boolean
}
// The code-run workspace review — the cockpit's diff panel and the two
// reintegration verbs. `changed` EXCLUDES the engine's own machinery (setup markers, files the
// preserve pass copied in), because a review panel listing them is one the user learns to skim
// with the file that mattered in the same list.
//
// Both verbs are OFFERS, never actions: `safe` says whether picking one would conflict, and the
// gateway deliberately has no endpoint that performs them — reviewing before it lands is why the
// run was isolated. `preserved_workspace_path` is non-empty only when the workspace is alive AND
// dirty; a path to a clean directory is a false lead.
export interface WorkflowDiffEntry { path: string; status: string; staged: boolean }
export interface WorkflowReintegrationVerb {
  verb: 'apply_locally' | 'checkout_branch'; label: string; detail: string; safe: boolean
}
export interface WorkflowWorkspaceReview {
  run_id: string
  workspace: {
    run_id: string; path: string; branch: string; alive: boolean; dirty: boolean
    changed: WorkflowDiffEntry[]
    preserved_workspace_path: string
  }
  reintegration: {
    run_id: string; branch: string; changed_files: number; conflicts: string[]
    verbs: WorkflowReintegrationVerb[]
    note: string
  }
  declared: {
    mode?: string; isolated?: boolean; name?: string; degraded_reason?: string
    setup?: { ran: string[]; skipped: string[]; failed: string[]; blocked_run: boolean }
    issues?: Array<{ code: string; message: string; fatal: boolean }>
  }
  /** The localhost web preview. Scanned per request, never stored:
   *  a persisted port outlives the process that held it, and an "Open Preview" pointing at a
   *  dead port is worse than no affordance. `reason` is always populated when `ports` is empty,
   *  because "nothing is running" and "nothing could look" are different answers to render. */
  preview?: {
    ports: Array<{ port: number; url: string; pid: number; command: string; address: string }>
    root: string
    scanned: boolean
    reason: string
  }
}
// One artifact this run published (the run's outbox). `kind` is what the cockpit resolves
// through the contentTypes registry — the route declares the TYPE and never the renderer, so a newly
// registered kind previews here without touching the outbox.
export interface WorkflowOutboxEntry {
  slug: string
  artifact: string
  kind: string
  action: string
  change_note: string
  node_id: string
  updated_at: string
  // False when a referenced local file could not be copied into the version dir — surfaced, because
  // an artifact that only LOOKS self-contained breaks silently when the workspace goes away.
  self_contained: boolean
}
// The nine-question introspection projection for one run. Every field is
// a projection over the run's own journal — there is no metrics store behind this, so a number here
// is always traceable to a ledger event.
export interface WorkflowRunStats {
  run_id: string
  tokens: number
  // `false` ⇒ `tokens` is a FLOOR: some completed step carried no token count, so the int is a sum
  // over an incomplete sample. Route it through `unrecorded.ts::runTokensStat`, never
  // `.toLocaleString()` — a genuine measured `0` reports `tokens_recorded: true`, and collapsing
  // the two put a floor on the cockpit where `run_totals` reported `null` (#3218).
  tokens_recorded: boolean
  cached_tokens: number
  cost_usd: number
  // `false` ⇒ `cost_usd` is a FLOOR: some completed step booked no cost at all, so the float is a
  // running sum over an incomplete sample. Render it as unknown / "at least this much", never
  // `$0.00` — a measured zero (a free local model) reports `priced: true` (#2566).
  priced: boolean
  steps_completed: number
  steps_failed: number
  steps_cached: number
  // Model calls a cancel cut off mid-generation. Each spent tokens nobody reported, so a non-zero
  // count also clears `tokens_recorded` and `priced` — and the cost sentence says why.
  calls_cut_off: number
  // The run's OWN duration (the number the run header renders), not a span over its ledger.
  duration_secs: number
  // Latency to FIRST output, kept separate from total duration: one is what a watching user feels,
  // the other is what a scheduler budgets, and a single "duration" would conflate them. `null`
  // when no step produced output, which is not "0 ms". Whole-second resolution (journal stamps).
  first_byte_ms: number | null
  models: string[]
  // "ran on X instead of Y: why", distinct, for every call a fallback in the user's model chain
  // served because the model a step asked for could not. `models` names who answered; this says
  // who did not. Empty on a run whose steps got what they asked for.
  substitutions: string[]
  unverified_steps: number
  verification_debt: number
  cache_hit_rate: number
}
export interface WorkflowGateStats {
  node_id: string
  passes: number
  rejects: number
  // Asks answered with a revise: a step sent back to be changed, then asked again. Neither
  // a pass nor a reject, so it is outside `total` and `pass_rate` and read as its own count.
  revised: number
  retries_consumed: number
  total: number
  pass_rate: number
  // Non-empty ONLY when there is a real sample behind it: "0 rejections in 0 runs" and "0 in 40"
  // are different claims and only the second is evidence. The badge renders this string verbatim.
  fake_check_warning: string
}
// One `branch` selector's case distribution across a template's routed runs. `cases` lists
// EVERY declared case — a never-taken one is a real 0, not an absent key, so the dead case is
// nameable rather than invisible. The two warning strings are non-empty ONLY over a real sample
// (routed_runs >= the said-no bar): a case unseen over three routings is unsampled, not dead.
export interface WorkflowBranchStats {
  path: string
  cases: Record<string, number>
  routed_runs: number
  never_taken: string[]
  degenerate_warning: string
}
// One judge gate's verdict distribution. Complements the said-no table (approve/reject) by
// showing the FULL verdict vocabulary — a judge can pass every gate while returning one verdict
// every time, and only this shows the second. `degenerate_warning` is sample-gated like the rest.
export interface WorkflowJudgeStats {
  node_id: string
  verdicts: Record<string, number>
  total: number
  degenerate_warning: string
}
export interface WorkflowEdgeStats {
  branches: Record<string, WorkflowBranchStats>
  judges: Record<string, WorkflowJudgeStats>
}
export interface WorkflowTemplateCard {
  template: string
  runs: number
  cost_p50: number
  cost_p95: number
  // `false` ⇒ at least one run in the sample was unpriced, so BOTH percentiles are floors. One
  // unpriced constituent taints the aggregate, exactly as it does in a `UsageAgg` rollup (#2566).
  priced: boolean
  duration_p50: number
  duration_p95: number
  failure_rate: number
  warnings: string[]
}
export interface WorkflowProofSection {
  summary: string
  verified_steps: number
  total_steps: number
  coverage: number
  evidence_files: string[]
  warnings: string[]
  // False would mean a Proof section with neither evidence nor a caveat — the worst possible
  // surface, because it looks like proof. The backend guarantees one or the other.
  honest: boolean
}
export interface WorkflowTimelineRow {
  kind: string
  ts: string
  node_id: string
  instance_path: string
  attempt?: number | null
  state: string
  duration_secs?: number | null
  tokens?: number | null
  cost_usd?: number | null
  model: string
  approved?: boolean | null
  detail: string
}
export interface WorkflowNextIfSilent {
  action: 'nothing' | 'waits' | 'proceeds'
  detail: string
  queued: string[]
}
export interface WorkflowIntrospection {
  run_id: string
  workflow: string
  stats: WorkflowRunStats
  gates: Record<string, WorkflowGateStats>
  // Per-`branch` case and per-judge verdict distributions across the template, beside the
  // said-no table because a routing decision and a gate decision are the same kind of edge.
  edges: WorkflowEdgeStats
  template_card: WorkflowTemplateCard
  proof: WorkflowProofSection
  timeline: WorkflowTimelineRow[]
  // What the run TOUCHED — published artifacts and files handed in. Answers "what changed" for
  // THINGS where the timeline answers it for STEPS, which is why they arrive together.
  touched: WorkflowTouchedItem[]
  answers: {
    running: { status: string; workflow: string; nodes: unknown[] }
    changed: WorkflowTimelineRow[]
    blocked: unknown[]
    approval: Array<{ resume_token: string; node_id: string; ask: unknown }>
    failed: unknown[]
    cost: WorkflowRunStats
    risky: { degraded: unknown[]; gates: WorkflowGateStats[]; edges: WorkflowEdgeStats; verification_debt: number }
    next: WorkflowNextIfSilent
    proof: WorkflowProofSection
  }
  // Empty is the healthy answer. A non-empty entry NAMES a checklist question the payload cannot
  // answer — a backend gap the FE cannot close by rendering harder, so it is shown, not hidden.
  checklist_gaps: string[]
}
// The run-side FINDINGS rail — one row per `step_completed`, in emit order. Every
// measured field is `number | null` rather than `number`: `null` means the ledger row did not carry
// the key at all, which is NOT the same fact as a zero. A loop-shaped step carries no cost or token
// keys (loop money lives in `usage/turns.jsonl`), so rendering `null` as 0 would report a run as
// free that was not. Panels render these as an em dash.
export interface WorkflowFindingRow {
  ts: string
  node_id: string | null
  instance_path: string | null
  epoch: number | null
  state: string | null
  model: string | null
  provider: string | null
  tokens: number | null
  cost_usd: number | null
  duration_secs: number | null
  retries: number | null
  degraded_reason: string | null
  output_ref: string | null
  // Carried only by a loop-shaped row, which keys its work unit by cycle where a run keys it by
  // node + epoch. Not translated — the two are different facts.
  cycle: number | null
}
// The run-side VERDICT/ROI rail — one row per `judge_verdict`. `overall` is the judge's aggregated
// score, the only ROI axis a run-side verdict row carries; `marginal_value` / `quality_score` are
// the axes the LOOP rail plots and are `null` here by construction (the engine ledgers the verdict
// word and its evidence and keeps the rich `JudgeVerdict` in the node output).
export interface WorkflowVerdictRow {
  ts: string
  node_id: string | null
  instance_path: string | null
  epoch: number | null
  template: string | null
  verdict: string | null
  status: string | null
  overall: number | null
  sample_count: number | null
  shortfalls: string[] | null
  marginal_value: number | null
  quality_score: number | null
}
// Per rail kind: whether anything on the run side WRITES it, and how many events this run holds.
// `events: null` names a kind with no producer — `breaker_trip` is written only by the loop
// watchdog — because "the breaker never tripped" and "nothing here can trip a breaker" are
// different claims and only the first deserves a zero.
export interface WorkflowRailCoverage {
  kind: string
  producer: 'engine' | 'none'
  events: number | null
}
export interface WorkflowLedgerRails {
  run_id: string
  workflow: string
  findings: WorkflowFindingRow[]
  verdicts: WorkflowVerdictRow[]
  totals: {
    steps_completed: number
    verdicts: number
    // `null` until some step carried the key — see `WorkflowFindingRow`.
    cost_usd: number | null
    tokens: number | null
    // 🔑 ABSENCE HAS TWO SHAPES AND ONLY ONE OF THEM IS `null`. `null` means nothing was EVER
    // measured; a number with its `*_recorded` flag `false` means at least one step carried the key
    // and at least one did not, so the number is a FLOOR and must render as `≥N`. Without these two
    // flags `LedgerRailsPanel` presented a partial sum as a total on the same run page where
    // `IntrospectPanel` correctly disclosed it — two aggregates over one journal, visibly
    // disagreeing (#3400). Mirrors `RunStats.tokens_recorded`/`.priced` exactly.
    tokens_recorded: boolean
    cost_recorded: boolean
    duration_secs: number | null
    verdicts_by_word: Record<string, number>
    // `null` (not `[]`) when no verdict carried a score: an empty series says the judge scored
    // nothing, which is a different fact from no judge having run.
    overall_series: number[] | null
    // The ROI axes this payload cannot carry, named so a reader learns WHICH one is missing.
    absent_scores: string[]
  }
  coverage: WorkflowRailCoverage[]
}
// Why a document slot is empty. Five DIFFERENT facts that all look like "no
// document" if you render a blank panel, and only `not_written` is a worker that has not got there
// yet — so the FE prints one sentence per member rather than one for all five.
export type WorkflowDeliverableAbsence =
  // No loop kind resolves to this run's template, so nothing declares its document name. UNKNOWN,
  // not none.
  | 'template_unknown'
  // The kind declares none: a verifiable goal, a code project and a general project produce a
  // passing check or a diff, and that IS the output.
  | 'kind_has_no_document'
  // The name is known and a readable root exists; the file is not there yet.
  | 'not_written'
  // The run has no directory to read at all (never launched, or retention swept it).
  | 'no_root'
  // It is there and the read failed. Reported, never blanked — a permission problem rendered as
  // "not written yet" is one a user waits out forever.
  | 'unreadable'
// One document slot. `content` is `null` — never `''` — when absent: an empty string is a document
// someone wrote nothing into, which is a real observation, and collapsing the two is exactly the
// absent-is-not-zero mistake in text form.
export interface WorkflowDeliverableDoc {
  name: string | null
  present: boolean
  content: string | null
  // The real size on disk, even when `content` was truncated at the serve ceiling.
  bytes: number | null
  modified_at: number | null
  truncated: boolean
  // How many blob-shaped runs (>512 non-space characters) were replaced before redaction. The
  // redactor is quadratic in unbroken-token length — one 512 KB base64 blob measured 111s — so a
  // blob is clipped rather than served, and the clip is COUNTED rather than silent.
  clipped_blobs: number
  // `kept`: the run's own documents folder. With `kept_from`/`kept_by`, the run's copy of what one of
  // its steps wrote in a folder the run does not own (a project-less run's steps work in the shared
  // workspace), naming that folder and that step; without them, the document the run's steps keep
  // in that folder themselves, at the one path the run handed them.
  found_in: 'workspace' | 'run_dir' | 'kept' | null
  absent_reason: WorkflowDeliverableAbsence | null
  kept_from: string | null
  kept_by: string | null
}
export interface WorkflowRunDeliverable {
  run_id: string
  workflow: string
  // The kind's declared document — REPORT.md / MONITOR_LOG.md / DESIGN.md / RESEARCH.md.
  report: WorkflowDeliverableDoc
  // The worker's cumulative working log (FINDINGS.md), the same slot `GET /api/loops/{id}/report`
  // serves as `log`.
  log: WorkflowDeliverableDoc
  // How the filename was decided. `declared_by` names the loop kind and variant whose strategy
  // produced it, so a reader can tell a DERIVED name from a hard-coded one — or the template, when
  // the template states its own document (`"document"` in its spec; `""` says it keeps none) — or
  // the run itself (`run: true`), when it was started to produce a named document.
  derivation: {
    name: string | null
    reason: WorkflowDeliverableAbsence | null
    declared_by:
      | { kind: string; variant: string; name: string }
      | { template: string; name: string }
      | { run: true; name: string }
      | null
  }
  // Where the backend looked, in order — workspace first, then the run dir, then the copies the run
  // kept (only once it kept any). A run whose steps keep the document in its own documents folder
  // is read there first, and that folder is listed before anything is in it.
  roots: Array<{ kind: 'workspace' | 'run_dir' | 'kept'; path: string; exists: boolean }>
  // Whether this run's OWN spec — or, for a document the run was started to produce, its own task —
  // ever names the document. `false` reframes an absence from "not yet" to "never asked for":
  // measured, no bundled template names its kind's document today. `null` when there was no name
  // to check for.
  instructed: boolean | null
  // The run this one was started to continue (its `continue_from` input), and whether it started
  // from a copy of that run's document. `null` for a run that continues nothing.
  continued_from: { run_id: string; name: string; carried: boolean } | null
}
// One dashboard pin. A REFERENCE, never a copy: no name and no content,
// because a denormalized title goes stale on the next rename and a card that is confidently wrong
// is worse than one that is absent.
export interface PinnedArtifact {
  slug: string
  pinned_at: string
  // The run that produced it, when a run did — so a pin can deep-link back to its cockpit.
  run_id: string
}
// One thing a run touched: an artifact it published, or a file handed into it. Both sources are
// run-scoped on the backend, which is what makes the attribution trustworthy.
export interface WorkflowTouchedItem {
  kind: 'artifact' | 'file'
  ref: string
  label: string
  action: string
  detail: string
  node_id: string
  ts: string
}
export interface WorkflowDroppedFile {
  filename: string
  size: number
  sha256: string
  mime?: string
  lifecycle?: string
  accepted_at?: string
  approved?: boolean
}
export interface WorkflowDropStatus {
  enabled: boolean
  // Why the drop is off, when it is off. Rendered as-is: "this workflow does not declare a file
  // drop" is a configuration fact, and a generic "unavailable" would read as a bug.
  reason: string
  auto_accept_mimes: string[]
  max_files: number
  files: WorkflowDroppedFile[]
  accepted?: WorkflowDroppedFile[]
}
/** What `GET /api/workflows/audit` found, and on `POST /api/workflows/audit/heal` what it healed. */
export interface WorkflowAuditReport {
  healthy: boolean
  dry_run: boolean
  runs_scanned: number
  counts: Record<string, number>
  findings: Array<{ kind: string; run_id: string; detail: string; heal: string; healed: boolean }>
}

export interface WorkflowManifest {
  spec_semver: string
  node_kinds: Array<{ kind: string; container: boolean; lane: string }>
  gate_kinds: string[]; join_modes: string[]; loop_modes: string[]; item_error_policies: string[]
  pipes: string[]; mutation_ops: string[]; instance_states: string[]; run_statuses: string[]
}
// Prompt template (parametrized). Variables are TYPED — type ∈
// text|textarea|number|boolean|select — and the content carries {{name}}
// placeholders + {{> snippet}} includes the render endpoint resolves.
export type PromptVarType = 'text' | 'textarea' | 'number' | 'boolean' | 'select'
export type PromptKind = 'system' | 'user'
export type PromptSource = 'user' | 'bundled' | 'marketplace'
export interface PromptVariable { name: string; type: PromptVarType; description?: string; required?: boolean; default?: unknown; options?: string[] }
// Runnable "campaign template": the loop-launch config a runnable prompt
// carries. Non-empty launch_spec = the prompt is a template you fill + launch into a
// Project/Loop run (its rendered content becomes the task). Mirrors LoopComposer's
// create knobs; all optional (kind defaults to 'goal').
export interface LaunchSpec {
  kind?: LoopKind; agent?: string; model?: string; provider?: string; provider_agent?: string
  reasoning_effort?: string; execution?: 'solo' | 'multi_agent'; roster?: RosterMember[]
  strategy_id?: string; intake_rigor?: string; attended?: boolean; autopilot?: boolean
  max_cycles?: number; max_cost_usd?: number; deadline_secs?: number
  skill_ids?: string[]; workflow_ids?: string[]; project_id?: string
  success_criteria?: string; kind_config?: Record<string, unknown>
}
export interface PromptItem {
  name: string; kind?: PromptKind; title?: string; description?: string; content?: string
  variables?: PromptVariable[]; tags?: string[]; source?: string; updated_at?: number
  // Runnable template: present + non-empty → fill-and-launch surfaces.
  launch_spec?: LaunchSpec
  // detail-only: the full variable set the fill-in UI renders (own ∪ snippets'),
  // and the snippet names this prompt includes.
  merged_variables?: PromptVariable[]; includes?: string[]
  // detail-only: the revision of the fields the editor sends back, from this same read — what a
  // save names (`lib/staleWrite.ts`).
  revision?: string
}
// A reusable fragment included by prompts/snippets via {{> name}}.
export interface PromptSnippet {
  name: string; title?: string; description?: string; content?: string
  variables?: PromptVariable[]; tags?: string[]; source?: string; updated_at?: number
  /** PersonalClaw ships a snippet of this name; `edited`: the copy here no longer reads as
   *  shipped, which the Prompts library marks and offers to Reset (`resetSnippet`). */
  bundled?: boolean; edited?: boolean
  // detail-only: the prompts + other snippets that include this one ({{> name}}).
  used_by?: { prompts: string[]; snippets: string[] }
  // detail-only: the revision a save names, as on `PromptItem`.
  revision?: string
}
// `label`/`hint`/`category` come from the use-case vocabulary itself
// (`providers/prompt_use_cases.py`), not from a table in the dashboard: the
// vocabulary is open — an app may contribute its own bindable use case — so any
// copy kept here would describe only the contexts that existed when it was written.
export interface PromptBinding {
  use_case: string; ref: string; effective_ref: string
  label: string; hint: string; category: string
}
/** One Settings-UI grouping, in the catalog's declared display order. */
export interface PromptCategoryGroup { key: string; label: string; hint: string }
export interface PromptBindings {
  use_cases: string[]; default_ref: string; bindings: PromptBinding[]
  categories: PromptCategoryGroup[]; available: PromptItem[]
}
// Live authoring: render arbitrary (unsaved) template content through the real engine.
export interface PromptPreview { ok: boolean; rendered?: string; error?: string; detected_variables: PromptVariable[]; includes: string[] }
// The template-language reference the editor renders as a click-to-insert cheatsheet.
export interface PromptSyntaxFn { name: string; category: string; signature: string; description: string; insert: string }
export interface PromptSyntaxConstruct { category: string; label: string; snippet: string; description: string }
export interface PromptSyntax { functions: PromptSyntaxFn[]; constructs: PromptSyntaxConstruct[] }
// `provenance` is HOW the skill came to exist and is orthogonal to `source`, which is the
// tier it lives in (#576): `dashboard` (created with New skill), `taught`, `auto`, or `''` when
// nothing recorded one — a hand-placed or bundled copy. Optional.
/** `feedback_producer` is present only on a SYNTHESIZED (`provenance: 'auto'`) skill — the
 *  ('skill_synthesis', key) identity the inspector's thumbs attribute to. Absent on taught and
 *  hand-authored skills: a verdict there would retire the extractor over a skill the user chose
 *  themselves. Read it, never derive it — the server decides which skills carry one. */
/** A skill's files against its install record. `edited`: changed since it was installed, which is
 *  the owner's edit and never called tampering; `tampered`: the record itself is damaged, so nothing
 *  can say what was installed; `unverified`: it has no record. */
export type SkillIntegrityState = 'intact' | 'edited' | 'tampered' | 'unverified'
/** One row of `GET /api/skills`: the copy of the skill agents get. `bundled_update` is, for a skill
 *  that comes with PersonalClaw whose copy the owner changed, the newer version kept from their copy
 *  (its `digest` is what taking it consents to), and `null` on every other row. */
export interface SkillItem { key: string; name: string; description: string; always: boolean; path?: string; source: string; provenance?: 'dashboard' | 'auto' | 'taught' | ''; type: string; loaded_by_agents: string[]; integrity?: SkillIntegrityState; agent?: string; feedback_producer?: FeedbackProducer; bundled_update?: { digest: string } | null }
/** One accepted refinement of a skill. `text` is its block exactly as the skill loads it, added after
 *  the skill's own text; `id` names it across a revert of another, whose `version` (its place in the
 *  list, 1-based) moves. */
export interface SkillRefinement { id: string; version: number; description: string; created_at: string; trigger: string; text: string }
/** `GET /api/skills/{name}`: `value` is the skill's OWN text, what its SKILL.md holds and what the editor
 *  saves, with that text's revision; `refinements` are applied on top of it, in this order, each time
 *  it loads; `loaded` is the skill as a session is given it. */
export interface SkillDocument extends Revisioned<string> { refinements: SkillRefinement[]; loaded: string }
export interface EphemeralDraft { slug: string; title: string; body: string; created_at: string }
/** `trigger` is the STUMBLE that produced a refine proposal (`correction` | `failure_retry` |
 *  `rejection`), or absent/'' for one a model proposed. It is the review surface's answer to
 *  "why am I being asked this?" — a refine row without it can only say what it changes. */
/** A proposal's card as the gateway writes it (`skills.proposals.card_of`, `learning.cards.card_for`):
 *  what it asks, its one line, the thing it is about, what its Accept does and its kind's label. */
export interface ProposalCard {
  headline: string
  detail: string
  name: string
  label: string
  accept: { verb: string; sentence: string; effect?: 'installs' | 'applies' | 'records' | 'none'; confirm?: boolean }
  kind?: string
  variant?: string
}
/** A learning proposal's review (`learning.review.review_for`): its card's lines, why it was
 *  proposed, the thing itself by type, where it came from, and what Accept and Reject do, worked out
 *  at the read. */
export interface LearningProposalReview {
  id: string; kind: string; variant: string; status: string; created_at: string; updated_at: string
  headline: string; detail: string; name: string; label: string; why: string
  content: { type: string } & Record<string, unknown>
  accept: { effect: 'installs' | 'applies' | 'records' | 'none'; verb: string; sentence: string; confirm: boolean }
  reject: { verb: string; sentence: string }
  session_key: string; source_gone: boolean; runs: string[]
}
export interface SkillProposal { id: string; slug: string; description: string; triggers: string; kind: string; refine_target?: string; trigger?: string; session_key: string; created_at: string; status: string; procedure_preview: string
  /** Its card, worked out on this read, and where its Accept lands: `accept_target` the skill it refines, `""` when accepting adds a new one. */
  card?: ProposalCard; accept_target?: string; target_resolves?: boolean }
/** The most recent skill-ladder pass. `null` on the feed means the ladder has never
 *  run — which is the only thing that distinguishes an idle ladder from a broken one
 *  when `proposals` is empty. Both looked identical before this existed. */
export interface SkillLadderReview { verdict: string; elapsed_ms: number; session_key: string; detail: string; at: string }
export interface SkillProposalFeed { proposals: SkillProposal[]; lastReview: SkillLadderReview | null }
/** `diff`/`version` are present only for a `kind: 'refine'` proposal, and are DERIVED per
 *  request from the skill's current body — never stored. An empty `diff` is meaningful, not a
 *  load failure: the refine target no longer exists, or the refinement changes nothing.
 *  `version` is the refinement version accepting this proposal would create. */
export interface SkillProposalDetail extends SkillProposal { procedure_md: string; source_excerpt: string; diff?: string; version?: number }
/** One group of the learning summary block. `count` is the EXACT group size;
 *  `names` is a bounded sample of it, so a renderer must never show `names.length` as
 *  the count — that would silently under-report the moment a group got busy. */
export interface LearningSummaryGroup { count: number; names: string[] }
/** The learning summary block: what was learned in the last `window_days` days.
 *  `total` is the sum of the four group counts and is what decides whether the block
 *  is worth rendering at all. */
export interface LearningSummary {
  window_days: number
  total: number
  new_skills: LearningSummaryGroup
  refined_skills: LearningSummaryGroup
  pending_proposals: LearningSummaryGroup
  facts: LearningSummaryGroup
}
export interface SkillIntegrity { name: string; integrity: SkillIntegrityState; ok: boolean; unlocked: boolean; mutated: string[]; missing: string[]; added: string[]; summary: string }
export interface SkillFile { path: string; size: number }
export interface SkillMarketplace { name: string; type: string }
/** `installed` is the server's answer to "is this already in my skills dir" — an ANNOTATION on a
 *  row the search still returns. The fan-out used to withhold installed rows instead, which emptied
 *  the store for every query a stock install can make (#301). */
export interface SkillSearchResult { id: string; name: string; description: string; source: string; url?: string; installs?: number; installed?: boolean }
/** A skill catalogue a search could not reach, with the gateway's words for why. */
export interface SkillSourceUnreachable { source: string; reason: string }
export interface SkillMarketplaceDetail { id: string; name: string; audit_status?: string; files: Array<{ path: string; binary?: boolean }>; frontmatter?: Record<string, unknown>; body?: string; marketplace?: string }
/** `tier` is the PROVENANCE of the provider behind this tool — the same
 *  `supply_chain.TrustTier` string the install dialog discloses ("Unsigned — community
 *  tier"). `builtin` for a native provider no installed app contributed, the app's own
 *  recorded tier for one an app did, and `''` for an external MCP server (which never went
 *  through the supply-chain gate and so has no tier to claim). Rendered through
 *  `lib/trustTier` — the ONE map both the Tools badge and the install dialog read, after
 *  #2627 found them describing the same bundle differently. */
export interface ToolItem {
  name: string; description: string; provider: string; parameters?: Record<string, unknown>; requires_approval?: boolean; risk_level?: 'safe' | 'caution' | 'destructive'; disabled?: boolean; locked?: boolean; providerDisabled?: boolean; group?: string; tier?: string
  /** An external MCP server's tool, as the SERVER names it (`hello`, where `name` is
   *  `mcp/<server>/hello`): what its switch sends to `toggleMcpTool`. Only on those rows. */
  serverTool?: string
}
export interface ToolLoadFailure { provider: string; error: string }
// The generated self-description document served at GET /api/manifest — the same
// shape an agent driving this instance reads (personalclaw/manifest.py).
export interface ManifestToolExample { summary: string; args: Record<string, unknown> }
export interface ManifestTool { name: string; provider: string; description: string; parameters?: Record<string, unknown>; requires_approval: boolean; risk_level: string; response_type: string; error_codes: string[]; examples: ManifestToolExample[] }
export interface ManifestRoute { method: string; path: string; summary: string; agent_callable: boolean }
export interface ManifestProvider { app: string; type: string; provider_type: string; capabilities: string[]; enabled: boolean; error?: string | null }
export interface Manifest { apiVersion: number; tools: ManifestTool[]; routes: ManifestRoute[]; app_surfaces: unknown[]; providers: { types: string[]; registered: ManifestProvider[] } }
// Discover: a curated, hand-authored tour of the system's user-facing areas.
// `try_it` is a deep link into an existing page — a tip points, never enables. Tips
// leave the feed by being dismissed or by auto-hiding once the area is engaged.
export interface DiscoverTryIt { route: string; query: Record<string, string>; label: string }
export interface DiscoverTip { id: string; area: string; title: string; lesson: string; try_it: DiscoverTryIt }
export interface DiscoverArea { area: string; tips: DiscoverTip[] }
/** `dismissed_count` is what lets the hub's empty state tell "you used every area" from
 *  "you hid the tips" — `visible_count: 0` means both, and the copy used to claim the
 *  first unconditionally (#452). */
export interface DiscoverResponse {
  enabled: boolean; areas: DiscoverArea[]; visible_count: number; total: number
  /** How many tips the user explicitly hid (#3200) — what the empty state counts. */
  dismissed_count: number
  /** How many of those clearing the dismissals would actually make VISIBLE again, which is
   *  NOT dismissed_count: a tip whose area the user has since used stays auto-hidden either
   *  way. The restore control gates on THIS, or it offers a write with no visible effect. */
  restorable_count: number
}
/** One always-on convention in effect right now. `preview` is credential-redacted;
 *  `body` is only present on the single-doc editor read, where it is verbatim. */
export interface AlwaysOnItem {
  id: string; kind: 'always_skill' | 'project_instruction'; name: string
  scope: 'global' | 'project'; source: string; path: string; chars: number
  editable: boolean; read_only_reason: string; project_id: string; preview: string
  body?: string
}
/** The editor round-trip's item: the verbatim `body`, and the `revision` of exactly that body — what
 *  a save replacing it names (`lib/staleWrite.ts`). */
export interface AlwaysOnDocument extends AlwaysOnItem { body: string; revision: string }
export interface AlwaysOnResponse {
  items: AlwaysOnItem[]; project_id: string
  counts: { total: number; always_skills: number; project_instructions: number }
  /** How a user opts a skill INTO the always-on tier — so an empty tier can explain itself. */
  always_skill_mechanism: string
  /** What a new chat in the project is told on its first turn; `null` with no `project_id`. */
  project_block: ProjectBlock | null
}
/** The block a new chat in a project is given, word for word (the producer's own text, masked
 *  as the chat's first turn masks it), and how many of the owner's parts it carries, counted by
 *  the code that writes it: the brief and the overview (0 or 1), the decisions it carries (the
 *  newest 8), and the open questions and out-of-scope items it carries (the first 8 of each). An
 *  unknown project's block is empty. */
export interface ProjectBlock {
  text: string
  parts: { brief: number; overview: number; decisions: number; open_questions: number; out_of_scope: number }
}
/** How PersonalClaw reaches an MCP server: it starts a command (`stdio`), or connects to a URL over
 *  Streamable HTTP (`http`) or the older HTTP+SSE transport (`sse`). */
export type McpTransport = 'stdio' | 'http' | 'sse'
/** A configured MCP server as `GET /api/mcp` lists it: its state and how it is reached, never its
 *  definition — arguments and a URL can carry a token, and this list is kept in session storage.
 *  The edit form reads one server's definition from `GET /api/mcp/servers/{name}`.
 *  `status` is `ok` only when an agent can call the server's tools; a server PersonalClaw
 *  connected to that no agent can reach reads `unserved`, with the reason in `error`. A server the
 *  owner has not allowed as it is defined now reads `waiting`: nothing started it, and it starts
 *  only once they allow it (`allowMcpServer`). */
export interface McpServer {
  name: string; transport?: McpTransport; status: string; tools: Array<string | McpListedTool>
  error?: string; source?: string; enabled?: boolean
  /** The owner's trust in the server's read-only labels, sealed to each tool they saw. Absent for
   *  PersonalClaw's own server, whose tools say what they do themselves. */
  readOnlyTrust?: McpReadOnlyTrust
  /** When its last start failed: the tail of what it wrote to its error output, which the card shows
   *  behind Details. `error` is the one-line reason (`mcp_status`). */
  detail?: string
  /** On a server that connected: that its tool list was not read to its end, and how much was
   *  (`mcp_client.McpServerConn._refresh_tools`). The card says it above the tools. */
  note?: string
  /** A server at a URL's OAuth sign-in, when it has one or asked for one (`status: 'signin'`). */
  auth?: McpSignInState
  /** Whether the owner allowed what the server runs, as it is defined now (`mcp_grants`). */
  allowed?: boolean
  /** On a server that waits: the revision of what its Allow is a yes to. The gateway refuses an
   *  Allow for a definition that changed after the page read it. */
  allowRevision?: string
}
/** One tool as the server's last start listed it, and the labels its server gave it (`readOnlyHint`
 *  and the rest: the server's word, believed only as `McpReadOnlyTrust` says). */
export interface McpListedTool {
  name: string; description?: string; inputSchema?: Record<string, unknown>; annotations?: Record<string, unknown>
}
/** Which part of a tool's definition changed since the owner trusted the server's labels. */
export type McpToolPart = 'description' | 'inputSchema' | 'annotations'
/** `GET /api/mcp`'s `readOnlyTrust` (`mcp_read_only_trust`): whether the owner trusts the server's
 *  read-only labels, and what its tools are now against what they trusted. `listed` is every tool the
 *  server lists now with the digest of its definition — what Trust and Review send back — and `null`
 *  while no listing of the server as it is defined now is known (nothing can be trusted yet, and
 *  nothing is said about what changed). While they trust it: when they trusted or last reviewed it,
 *  and the tools added, changed (with which parts) and removed since. A new or changed tool asks
 *  until they review it. */
export interface McpReadOnlyTrust {
  trusted: boolean
  listed: Record<string, string> | null
  at?: string
  added?: string[]
  changed?: Array<{ name: string; parts: McpToolPart[] }>
  removed?: string[]
}
/** A server's OAuth sign-in as `GET /api/mcp` says it (`mcp_oauth.sign_in_state`, presence only — no
 *  token reaches the page): `signed_in`; `signed_out` — it was signed in, and the sign-in ended or its
 *  address changed; `required` — the server asked for a sign-in nobody has done. */
export interface McpSignInState { method: 'oauth'; state: 'signed_in' | 'signed_out' | 'required' }
/** `POST /api/mcp/servers/{name}/sign-in`: the page the browser opens to sign in, and the address the
 *  authorization server sends it back to. */
export interface McpSignInStart { authorizationUrl: string; redirectUri: string }
/** The `detail` of `mcp_sign_in_needs_client_id`: the authorization server does not let PersonalClaw
 *  register itself, so the owner registers an app at `issuer` with `redirectUri`, and types its ID. */
export interface McpSignInClientNeeded { redirectUri: string; issuer: string }
/** One variable (or header) of a server: its NAME and whether it has a value — never the value,
 *  which is that server's token. The import reads it server-side; the edit form keeps it by name. */
export interface McpValuePresence { name: string; hasValue: boolean }
/** One `env` variable as the edit form reads it (`GET /api/mcp/servers/{name}`). A plain one
 *  carries its value; a stored one only says whether a value is saved, so a secret never makes
 *  the round trip to the browser. */
export type McpEnvEntry =
  | { name: string; plain: true; value: string }
  | { name: string; plain: false; hasValue: boolean }
/** `GET /api/mcp/servers/{name}`: what the edit form needs, or why it cannot edit this server. A
 *  server at a URL has its headers as names only: every header value is in the credential store. */
export type McpServerDefinition =
  | { name: string; editable: true; transport: 'stdio'; command: string; args: string[]; env: McpEnvEntry[] }
  | { name: string; editable: true; transport: 'http' | 'sse'; url: string; headers: McpValuePresence[] }
  | { name: string; editable: false; reason: string }
/** `PUT /api/mcp/servers/{name}`: a server started with a command, or one at a URL. `keepEnv` and
 *  `keepHeaders` name the values the edit form showed masked and the user left as they were. */
export type McpServerSave =
  | { transport?: 'stdio'; command: string; args?: string[]; env?: Record<string, string>; plainEnv?: string[]; keepEnv?: string[] }
  | { transport: 'http' | 'sse'; url: string; headers?: Record<string, string>; keepHeaders?: string[] }
/** The in-process MCP connection-pool observability snapshot (GET /api/mcp/pool-stats). */
export interface McpPoolStats {
  live_connections?: number; shared_conns?: number; session_conns?: number
  configured_servers?: number; spawns?: number; reaps?: number; served?: number
  evicted?: number; reused?: number
}
/** An MCP server configured in an external backend (e.g. Claude Code) that
 *  isn't yet in PersonalClaw — offered as an import suggestion on the Tools page.
 *  What the row shows and no credential: `command` is the program's name, and every credential in
 *  `args` and `url` (a flag's value, a header, a URL's userinfo, query values and token-shaped path
 *  segments) arrives as the mask. The import reads the whole definition server-side. */
/** An MCP server another tool has configured and PersonalClaw has not. `id` names it in its scope —
 *  what an import sends back, never a path. `scope` is Claude Code's (`user`, `local`, `project`),
 *  `origin` says where in words, and `note` is what to know first (a project server nobody
 *  approved, a `${VAR}` nothing sets); `''` when there is nothing to say. */
export interface ImportableMcpServer {
  id: string; name: string; backend: string; scope: 'user' | 'local' | 'project'; origin: string; note: string
  /** The setup it came from (`setup:<tool>`): what its import names, to be read again. */
  place: string
  transport: McpTransport; command: string; args: string[]; url: string
  env?: McpValuePresence[]; headers?: McpValuePresence[]
}
/** Another agent tool whose setup PersonalClaw can import from, as one answer saw it. Its setup is
 *  a place outside PersonalClaw's home: `looked` says this answer read it, which only a Look in
 *  press for it (`look_in`) or the owner turning it on in Settings › Security (`allowed`) does. */
export interface ImportableTool { place: string; name: string; looked: boolean; allowed: boolean }
/** A file another tool keeps that is THERE and could not be read: `path` as a person reads it
 *  (`~/.claude.json`), `why` in words. What it holds is missing from the answer beside it, which is
 *  therefore incomplete, never "nothing to import". */
export interface UnreadableToolFile { path: string; why: string }
/** `GET /api/mcp/importable`: the servers to offer, each of the other tools' MCP settings files
 *  that could not be read, with the tool it belongs to, and every tool it could look in. */
export interface ImportableMcpList {
  servers: ImportableMcpServer[]
  unreadable: (UnreadableToolFile & { backend: string })[]
  /** Absent from a copy cached before it existed, which is read as none. */
  tools?: ImportableTool[]
}
/** `not_run: 'refused_by_tool'` marks a call the tool refused before anything ran; `dry_run`
 *  marks the answer to a check (`api.checkTool`). */
export interface ToolInvokeResult { ok: boolean; output?: string; error?: string; not_run?: string; dry_run?: boolean }
// `blocking` / `enforcement`: whether this hook's EVENT can short-circuit the loop, and
// whether THIS hook actually does. Both are the server's verdict, not re-derived here: the backend
// computes `enforcement` from the same `AgentProfile.triggers` binding the firing path reads, so a
// row the page calls "enforcing" is a row a tool rejection would really come from. Deriving it in
// the FE from `used_by.length` would restate the bug — `used_by: []` was already on the wire and a
// user still could not tell an armed blocking hook from an inert one.
export type HookEnforcement = 'enforcing' | 'not_enforcing' | 'advisory'
/** The Automations list's three groups, in the order it shows them (`triggers/listing.py`). */
export type AutomationGroup = 'needs_you' | 'next_to_run' | 'not_on_a_clock'
/** Where a row's results go, as the list names it: the thread it reports to (its title while the
 *  gateway holds the thread), else the chat channel, the Inbox, or nowhere. `{}` for a row that
 *  says nothing about it (a lifecycle trigger, whose action runs inline). An app reads a thread's
 *  key and title only for a conversation it started; any other is `{ kind: 'thread' }` alone. */
export type ReportsTo =
  | { kind: 'thread'; session?: string; title?: string }
  | { kind: 'channel'; channel: string }
  | { kind: 'inbox' }
  | { kind: 'none' }
  | Record<string, never>
/** Where `GET /api/triggers` places a row in the Automations list's named order: its group, its
 *  place in the whole list (`rank`), and where its results go. The order is the route's to state;
 *  the page shows it as served. Absent on a row from an older gateway. */
export interface ListPlace {
  group?: AutomationGroup
  rank?: number
  reports_to?: ReportsTo
}
export interface HookItem extends ListPlace {
  id: string; name: string; event: string; matcher: string; provider: string; provider_config: Record<string, unknown>
  timeout: number; enabled: boolean; last_run: number; last_status: string; run_count: number; used_by: string[]
  blocking?: boolean; enforcement?: HookEnforcement
  // How long its last run took — see `Trigger.last_duration_ms`.
  last_duration_ms?: number
  // The revision the edit form's save names — see `Trigger.revision`.
  revision?: string
  // What it is not allowed to use — see `Trigger`. A lifecycle trigger's fires are refused until
  // the owner allows it, like a store trigger's.
  needs_grant?: string[]
  // Why its agent may do less than its step asks, now — see `Trigger`.
  held_back?: HeldBack | null
  // Which version of its workflow it runs — see `Trigger`.
  workflow_version?: AutomationWorkflowVersion | null
}
// The wired data-event patterns (event_triggers.EVENT_PATTERNS). Each belongs to exactly one
// source (event_triggers.PATTERN_SOURCE), which the backend derives — the wire never supplies it.
// Kept in lockstep with the Python tuple; the meta table in triggerMeta.ts maps each to its one
// matcher field. A pattern the backend does not know is rejected server-side with a typed error.
export type EventPattern =
  | 'MemoryUpdate' | 'MemoryKeyPattern' | 'ContentMatch'
  | 'InboxMessage' | 'InboxSender' | 'InboxAddress'
  | 'AppEvent'
// Unified Trigger wire shape from /api/triggers (both kinds). The schedule
// helpers project it onto ScheduleJob; the lifecycle helpers onto HookItem.
export interface TriggerAction { provider: string; config: Record<string, unknown> }
/** Why the agent a trigger starts may do less than its step asks, as things stand
 *  (`triggers/grants.py` `held_back`): its working folder is in Preview until the owner trusts it,
 *  or its agent runs on an agent CLI no files to change can be held to. `folder` is the working
 *  folder to trust for it, `''` when no folder holds it back. */
export interface HeldBack { why: string; folder: string }
/** Which version of its workflow a "Run workflow" automation runs (`triggers/grants.py`
 *  `workflow_version`): the one its owner allowed, or a newer one they saved in the workflow's
 *  editor — never a newer one anything else saved, which waits for their Use vN. `runs` is the
 *  version a fire runs now (0 when it would run none, and `problem` says why) and `saved_by` who
 *  saved it; `allowed` the version their yes was given for (0 when it records none); `follows` is
 *  PersonalClaw's own automation, which runs the template it ships as it is; `newer` the workflow's
 *  version now when that is not what runs (0 otherwise), with `since`, who saved each version
 *  after the one it runs. `steps` says the same of each workflow its steps start, held to the
 *  versions allowed with it. `use` is what its Use vN sends back (`allowWorkflowVersion`), null
 *  when it runs every workflow it runs as it is now. Every `saved_by` is a `WorkflowSaver`. */
export interface AutomationWorkflowVersion {
  workflow: string
  runs: number
  saved_by: string
  allowed: number
  follows: boolean
  newer: number
  since: Array<{ version: number; saved_by: string }>
  problem: string
  /** The version allowed is the workflow as it is, but a PersonalClaw default it runs with changed
   *  since, so its Allow is asked for again: `use` allows that same version ("Allow again"). */
  revised?: boolean
  steps: AutomationWorkflowStep[]
  use: { version: number; steps: Record<string, number> } | null
}
/** A workflow an automation's workflow starts as a step (`via` is the workflow whose step starts
 *  it), and which version of it that step runs, in `AutomationWorkflowVersion`'s terms. */
export interface AutomationWorkflowStep {
  workflow: string
  via: string
  runs: number
  saved_by: string
  newer: number
  since: Array<{ version: number; saved_by: string }>
  problem: string
  revised?: boolean
}
/** One automation that runs a workflow, as the workflow's page lists it
 *  (`GET /api/workflows/{name}/automations`): `id` opens it on the Triggers page; `via` is the
 *  workflow whose step runs this one, `''` when the automation's own action runs it. */
export interface WorkflowAutomation {
  id: string
  name: string
  enabled: boolean
  needs_grant: string[]
  workflow_version: AutomationWorkflowVersion | null
  via: string
  status_url: string
}
/** A callback the agent registered with `hook_register` (`webhook_callbacks.py`): an outside
 *  program's post to `url` (`/api/hooks/agent`) with `session_key` starts an agent turn, with the
 *  agent's tools, from `context_summary`; `reach` is the server's sentence for where `url` answers.
 *  `enabled` IS the owner's yes to that context — switching it on is Allow, which the gateway asks
 *  about first, naming the context it read by `seal`. */
export interface CallbackRow extends ListPlace {
  kind: 'callback'; id: string; raw_id: string; name: string; enabled: boolean
  created_by: string; needs_grant: string[]; context_summary: string; session_key: string
  url: string; reach: string; registered_at: number; seal: string
}
/** A task in HEARTBEAT.md (`heartbeat.queued`). `allowed` is the owner's yes to it, as written: a
 *  task without one does not run. `deliver` is where its result goes when it is done. */
export interface HeartbeatTask { text: string; deliver: string; allowed: boolean }

/** Where the snapshot came from, for an automation a replace restore holds (`Trigger.restore_hold`):
 *  another PersonalClaw home, which may still run it; this home's own snapshot, so nothing else
 *  does; or a snapshot that does not say. `''` when no restore holds it. */
export type RestoreHold = '' | 'another_home' | 'this_home' | 'unknown'

/** One file the Triggers page lists from that could not be read (`GET /api/triggers`' `unreadable`,
 *  `triggers.store.unreadable_said`): which (`file`, from `~`), what that stops and where its copy is
 *  kept (`said`), and what to do (`remedy`). Nothing is written to such a file until it can be read. */
export interface TriggerSourceUnreadable {
  file: string
  said: string
  remedy: string
}

/** One check a web watch made of its page (`triggers/web_poll.py::last_check`). `outcome` is the
 *  backend's `WatchCheck`, `said` the server's sentence for it, and `checks` how many checks in a row
 *  came to it since `since` (UTC instants). `can_fire` is the server's verdict: false while the watch,
 *  as things stand, cannot fire. `items` is what the page held, or for `fired` the new ones. */
export interface TriggerCheck {
  outcome: string; said: string; items: number; at: string; since: string; checks: number; can_fire: boolean
}
/** A sender token made for a webhook automation (`inbound/webhook.py::senders_of`): never the token
 *  or its hash. `created_at`/`last_seen_at` are ISO instants (`''` for never), `expires_at` epoch
 *  seconds, as a client row in Settings → External Access carries them. */
export interface WebhookSender {
  client_id: string; label: string; created_at: string; expires_at: number; last_seen_at: string; disabled: boolean
}
/** A webhook automation's door (`inbound/webhook.py::door`): the address a program on this machine
 *  posts to, the server's sentence for where it answers (`reach`), the most body it takes, and the
 *  sender tokens made for it. */
export interface WebhookDoor {
  url: string; reach: string; body_limit_bytes: number; senders: WebhookSender[]
}
/** What a program sends to fire an automation with a sender token, in the answer that made it. */
export interface WebhookInstructions { url: string; header: string; curl: string }
export interface Trigger extends ListPlace {
  // `GET /api/triggers` serves THREE namespaces (handlers/triggers.py `api_triggers`). A data-event
  // trigger is a row in the one trigger store, so it arrives as `store` with `store_kind: 'event'`
  // and its pattern + matcher in `spec` — the separate `event` namespace went with the second store.
  kind: 'schedule' | 'lifecycle' | 'store'; id: string; raw_id: string; name: string; enabled: boolean
  action: TriggerAction
  // store fields (kind=store) — the unified TriggerStore kinds with no legacy backend
  // (file/web_watch/idle/run_completed/view/webhook/event/manual). A store row also carries
  // `last_run_ts` (declared with the schedule fields below), `last_run_status`, its newest run
  // record's status — a run of yours is recorded there without touching `run_count` — and
  // `last_run_source`, what started that run.
  store_kind?: string; created_by?: string; spec?: Record<string, unknown>; last_run_status?: string | null
  last_run_source?: RunSource | null
  // `state` is the LIFECYCLE (`active | paused | autopaused | parked | quarantined | retired`);
  // `health` is the rollup (`ok | degraded | parked | failing`). Two vocabularies, both needed:
  // an autopaused trigger is `health: failing`, and "failing" does not say it has STOPPED.
  // `last_error` (declared with the schedule fields below — one shared interface) carries the
  // failure the lifecycle acted on; the store panel had no reader for it.
  health?: string; state?: string; broken?: string[]; warnings?: string[]
  // attribution. `author` is who WROTE the row; `read_only` is
  // the server's verdict that this machine's owner did not, so the harness will never arm or fire
  // it. Both are computed server-side from the same `ownership.is_owner_authored` predicate the arm
  // path uses — the page must not re-derive it from `author`, or the UI and the scheduler end up
  // with two opinions about who owns a trigger.
  author?: string; read_only?: boolean
  // The app that serves the row (its display name), or "" for a row of this home's own file. The
  // app keeps what the automation is, so it is changed there: an edit here is refused
  // (`automation_kept_elsewhere`), while Run now, the switch and Delete work here.
  served_by?: string
  // The row was brought over from an older version's automation file and is switched off until
  // the owner switches it on, which asks them to allow what it runs (`triggers/legacy_import.py`).
  // The server's verdict: `created_by` alone cannot say it, because an imported row that needs no
  // permission (one that only notifies) arrives switched on and is not waiting for anything.
  needs_review?: boolean
  // The actions it runs that it is not allowed to, by display name (`["Bash Command"]`); `[]` when
  // it may run. Run now and every fire are refused until the owner allows it — Allow on its panel,
  // or switching it on, both of which ask first (`triggers/grants.py`).
  needs_grant?: string[]
  // Why its agent may do less than its step asks, now, and the folder to trust for it (`HeldBack`);
  // null when nothing holds it back.
  held_back?: HeldBack | null
  // Which version of its workflow a "Run workflow" automation runs, and whether a newer one waits
  // for the owner's Use vN (`AutomationWorkflowVersion`); null when its action runs no workflow.
  workflow_version?: AutomationWorkflowVersion | null
  // A replace restore switched it off until it is resumed here, because it ran on its own where
  // the snapshot was taken (`triggers/restore_hold.py`): where that was, as the restore could tell.
  // `''` (or absent) when no restore holds it, and always on a row that is switched on.
  restore_hold?: RestoreHold
  // A web watch's last check of its page; null for any other kind, or a watch not checked yet. While
  // its `can_fire` is false, `warnings` carries its `said` (`dashboard/handlers/triggers.py`).
  last_check?: TriggerCheck | null
  // A file automation's folders that are not on this machine, which a sentence among its `warnings`
  // names (`triggers/file_watch.py` `folders_not_here`); empty for any other kind.
  folders_not_here?: string[]
  // A webhook automation's address and its sender tokens; null for any other kind.
  webhook?: WebhookDoor | null
  // schedule fields (kind=schedule)
  message?: string; schedule?: string; cron_expr?: string | null; every_secs?: number | null
  agent?: string | null; model?: string | null; channel?: string | null; approval_mode?: string | null
  silent?: boolean; strict_schedule?: boolean; timezone?: string | null; skip_dates?: string[]
  script?: string | null; command?: string | null
  last_run_ts?: number | null; next_run_ts?: number | null; last_status?: string | null
  has_result?: boolean; last_result?: string | null; last_error?: string | null
  is_running?: boolean; running_since?: number | null; has_session?: boolean; created_ts?: number | null
  // lifecycle fields (kind=lifecycle)
  event?: string; matcher?: string; timeout?: number; last_run?: number; run_count?: number; used_by?: string[]
  blocking?: boolean; enforcement?: HookEnforcement
  // How long the hook's last run took, in whole ms: 0 when that run was not timed, absent from a
  // gateway before hooks kept it.
  last_duration_ms?: number
  // schedule + lifecycle rows: the revision a whole-form save of the row names in `If-Match`
  // (`lib/staleWrite.ts`) — a digest of what the edit form replaces, run state left out.
  revision?: string
}
/** An action setting as an edit sends it (`triggers/action_edit.py`): a value replaces the saved
 *  one, and `null` says the form cleared the field it shows, so the gateway removes the setting.
 *  A setting the form does not show is `undefined` here and so never sent, and the saved one stays:
 *  the gateway puts what an edit sends over the action it stores, never the action in its place. */
function _actionSetting(v: unknown): unknown {
  if (v === undefined) return undefined
  return v === null || v === '' || (Array.isArray(v) && v.length === 0) ? null : v
}

/** Project the shared ScheduleForm's flat draft body onto the unified Trigger
 *  wire shape: a single canonical `action` + the schedule mechanism fields. The
 *  schedule executor dispatches every provider from this action, so the form's
 *  agent / script / command "exec modes" become invoke-agent / run-script / bash
 *  actions. (TriggerCreatePage already sends `action` directly; this serves the
 *  shared ScheduleForm edit path via ScheduleDetail.) */
function _scheduleBodyToWire(body: Record<string, unknown>): Record<string, unknown> {
  // Everything destructured here is ACTION config, and the only way it reaches the server is
  // inside the `action` this function builds. `rest` — the schedule mechanism — is the top level.
  // A caller that puts one of these keys on a body that already carries its own `action` is
  // discarding it, silently, in the browser: that is how the trigger-create page's
  // "Auto-approve tools" switch became decorative (issue 268). `approval_mode` in particular is
  // `invoke-agent`-only (`schedule.py`'s property returns '' for every other provider), so it can
  // only ride the invoke-agent branch below. `tests/test_trigger_wire_field_census.py` holds the
  // two field sets against each other so a future field cannot go missing the same way.
  const { message, agent, model, approval_mode, cwd, writes, capability, max_turns, script, command, action, ...rest } = body
  if (action) return { ...rest, action }  // already action-shaped (create page)
  // Each branch sends the settings its fields show and no others: the gateway keeps every setting
  // an edit leaves out (a script's or a command's timeout, which this form does not show, used to be
  // sent as 0 and replaced the saved one).
  let act: TriggerAction
  if (script) act = { provider: 'run-script', config: { script } }
  else if (command) act = { provider: 'bash', config: { command } }
  // 🔴 No `message` key means the form was in 'other' mode: the automation's action is a
  // provider this form cannot edit, so there is nothing here that describes an action and we
  // must send none. The server only replaces an action it is actually sent, so omitting it
  // PRESERVES the stored one.
  //
  // The `else` used to be unconditional, and that is what destroyed data (issue 689): a `notify`
  // trigger has no `script` and no `command`, so renaming it built a blank `invoke-agent` from
  // empty legacy fields and replaced the notification — 200, no warning, `task_template` (the
  // provider's required field) empty. Note the test is the PRESENCE of the key, not its
  // truthiness: an agent trigger legitimately has an empty prompt, and `'' ?? ''` must still
  // produce an agent action rather than silently skipping the update.
  else if (!('message' in body)) return rest
  // The prompt is the action's one required setting, so it is sent as typed; every other field the
  // form shows is sent as its value, or as cleared.
  else {
    act = {
      provider: 'invoke-agent',
      config: {
        task_template: message ?? '',
        agent: _actionSetting(agent), model: _actionSetting(model),
        approval_mode: _actionSetting(approval_mode), cwd: _actionSetting(cwd),
        writes: _actionSetting(writes), capability: _actionSetting(capability), max_turns: _actionSetting(max_turns),
      },
    }
  }
  return { ...rest, action: act }
}

/** Project a lifecycle Trigger onto the legacy HookItem shape the shared
 *  Lifecycle* components consume (flatten action → provider/provider_config,
 *  bare id). */
function _triggerToHook(t: Trigger): HookItem {
  return {
    id: t.raw_id, name: t.name, event: t.event ?? '', matcher: t.matcher ?? '',
    provider: t.action.provider, provider_config: t.action.config ?? {},
    timeout: t.timeout ?? 30, enabled: t.enabled, last_run: t.last_run ?? 0,
    last_status: t.last_status ?? '', run_count: t.run_count ?? 0, used_by: t.used_by ?? [],
    // Carried through, never defaulted to a reassuring value: an older backend that omits these
    // leaves them undefined so the detail view renders NO enforcement claim, rather than a
    // confident "enforcing" chip over a hook nothing binds.
    blocking: t.blocking, enforcement: t.enforcement,
    last_duration_ms: t.last_duration_ms,
    revision: t.revision,
    needs_grant: t.needs_grant,
    held_back: t.held_back,
    workflow_version: t.workflow_version,
    group: t.group, rank: t.rank, reports_to: t.reports_to,
  }
}
// An action provider (renamed from "hook provider" in the Triggers vision) —
// the catalog of things a trigger can run. settingsSchema drives the config form.
/** One decision a restart or a sleep left on the Triggers page (`GET /api/triggers/review`). `latest` is the slot
 *  a Run now stands in for (the newest missed slot, or when the interrupted run started); `count`
 *  is how many slots the card covers, and `count_is_floor` marks it "at least". */
/** One run in a schedule's preview (`POST /api/triggers/preview`, `triggers/preview.py`): `at` the
 *  UTC instant, `wall` the time in the automation's zone as the calendar tool writes one, `runs`
 *  false for a slot that is skipped, and the note that says why or what about it. */
export interface PreviewItem {
  at: string
  wall: string
  runs: boolean
  note_kind: '' | 'clock_forward' | 'clock_back' | 'skip_date' | 'quiet_hours' | 'spread'
  note: string
}
/** A schedule's next runs, from the clock's own steps: `ok`, `never` (it runs no more, `problem`
 *  says why) or `refused` (the save would refuse it, in its words). `zone` is the zone its times
 *  are in, and `cadence` the schedule in words. */
export interface SchedulePreview {
  outcome: 'ok' | 'never' | 'refused'
  problem: string
  zone: string
  cadence: string
  items: PreviewItem[]
  next_cursor: null
}
/** The schedule part of a create or edit body, which a preview reads as the save reads it, with
 *  the automation being edited (`trigger_id`) and how many runs (1 to 10). */
export interface SchedulePreviewBody {
  every?: number; cron?: string; at?: number; timezone?: string; skip_dates?: string[]
  strict_schedule?: boolean; trigger_id?: string; count?: number
}

export interface TriggerReviewCard {
  trigger_id: string
  kind: 'missed' | 'interrupted'
  count: number
  latest: number
  oldest: number
  reason: string
  count_is_floor: boolean
  /** Why its slots did not run: PersonalClaw was `stopped` (a restart found them), `paused` (it was
   *  running and the computer slept, or the process was stopped), or both; or `unseen`, the
   *  automation reached PersonalClaw only after its time (an app's, added or readable too late); or
   *  `held`, a one-shot its own rules held at its time because something it needs was busy, or you
   *  were active, when it yields to you. A `held` card's `reason` says which. */
  cause: 'stopped' | 'paused' | 'stopped_or_paused' | 'unseen' | 'held'
  name: string
  /** The id the list opens the automation's panel with (`?open=`). */
  open_id: string
}

export interface ActionProvider {
  name: string; display_name: string; supports_blocking: boolean
  settingsSchema: { type?: string; properties?: Record<string, unknown>; required?: string[] }
  /** A step of a system-owned automation (the Self-QA loop's), not an action a person picks.
   *  Still listed so a row that names one renders its label; the create form's picker omits it. */
  internal?: boolean
  /** Whether firing this action can call a model — the backend's `ZERO_TOKEN_PROVIDERS`, read here
   *  so the cadence-floor hint and the list's "check schedule" warning answer alike. */
  invokes_model?: boolean
}
// Server-sourced trigger $variable catalog (GET /api/triggers/variables). The UIs
// read this instead of mirroring the per-event var lists — backend is the source
// of truth (hooks.LIFECYCLE_EVENT_CATALOG + schedule.SCHEDULE_VARS).
// `dormant`: the event is declared and configurable but NO code fires it — 7 of the 15 are.
// Server-sourced for the same reason the vars are: a hard-coded list here would tell a user their
// working hook is dead the moment the backend wires one.
export interface LifecycleEventInfo { event: string; label: string; desc: string; vars: string[]; blocking: boolean; dormant?: boolean; dormant_reason?: string; agent_scoped?: boolean }
// One app-contributed trigger source and the events it declares. Read from the LIVE
// `trigger_sources` registry, so a disabled app's source is absent rather than offered — authoring a
// trigger against an event that cannot fire is the failure this list exists to prevent.
// `source_event` is the namespaced name (`app:<app>:<event>`) the backend matches `event_glob`
// against; the UI never re-derives that prefix, or it would drift from `trigger_sources.namespace`.
export interface AppSourceEvent { event: string; source_event: string }
export interface AppSourceInfo { app: string; label: string; events: AppSourceEvent[] }
// `event` is the `$variables` a data-event trigger's action can use (`event_triggers.EVENT_VARS`).
export interface TriggerVariables { schedule: string[]; lifecycle: LifecycleEventInfo[]; app_sources: AppSourceInfo[]; event: string[]; run_completed?: string[] }
// One manual store/schedule-trigger fire (POST /api/triggers/{schedule|store}:{id}/run).
// `ok` is whether the action ACTUALLY RAN — not whether the request was understood. A trigger whose
// action cannot be resolved answers 200 with `ok: false` and the reason in `result`, because a
// guardrail/config outcome is not a malformed request (#395: this used to answer `ok: true` with the
// failure as prose, so a silent no-op was indistinguishable from a completed run). `refused` carries
// the kill-switch reason when incident mode suspended the fire.
/** What incident mode held back, by counter (`guardrails/incident.py` `SUPPRESSED_COUNTERS`): a
 *  count, and the first 50 work references (`<kind>:<id>`), each named once. */
export type IncidentCounter =
  'runs_skipped' | 'events_dropped' | 'hooks_dropped' | 'loop_cycles_skipped' | 'spawns_refused'
export type IncidentHeld = Partial<Record<IncidentCounter, { count: number; refs: string[] }>>
/** The incident switch (`GET /api/incident`): who started it and what it has held back so far,
 *  all empty while it is off. A gateway from before the history answers the first three alone. */
export interface IncidentState {
  active: boolean
  reason: string
  started_at: string
  /** `owner`, `cli` or `app` (then `app` names it). */
  activated_by?: string
  app?: string
  suppressed?: IncidentHeld
}
/** One incident in the history, as Resume wrote it. */
export interface IncidentLine {
  id: string
  started_at: string
  ended_at: string
  reason: string
  activated_by: string
  app: string
  /** `owner` or `cli`. */
  resumed_by: string
  suppressed: IncidentHeld
  /** Its newest note, '' when it has none (the history list only). */
  note?: string
}
/** Resume's answer: the incident's line (null when none was active) and whether it was written;
 *  `why` says why not when it was not. Resume happens either way. */
export interface IncidentResumed {
  active: boolean
  incident: IncidentLine | null
  recorded: boolean
  why?: string
}
export interface IncidentNote { id: string; incident: string; note: string; at: string }

export interface TriggerRunResult {
  ok: boolean; name?: string; result?: unknown; refused?: string; running?: boolean
  /** The status the run recorded, as its history row reads it (`waiting`, `launched`, `success`, …),
   *  or '' when nothing ran. A Run button says what that row says. */
  status?: string
  /** A DRY run's whole outcome, because nothing else records one: the action a real run would
   *  dispatch (`{}` when the row names none — a resume target, a workflow ref). */
  would_run?: Partial<TriggerAction>
  text?: string
}
/** The gate plan a dry run reports (`triggers.tools.manual_gate_plan`). */
export interface ManualGatePlan { enforced?: string[]; bypassed?: string[]; dry_run?: boolean; executes?: boolean }
// The Proposal Inbox row (GET /api/learning/proposals). `renderable` is the backend's own honesty
// flag: a row missing provenance cannot be shown weighably, and `bulk_acceptable` already accounts
// for it — the FE must not re-derive either, or the two will disagree about what is safe to accept.
export interface LearningRow {
  id: string; kind: string; title: string; provenance: string
  /** The project a project-context proposal changes, "" for every other kind. */
  project_id?: string
  source_cadence: string; source_excerpt: string
  // `evidence_strength` is WHICH KIND of evidence the refs are — anecdotal / correlated / causal /
  // ablation. The count alone cannot tell a measured on/off ablation (the ablation
  // harness files retirements with `ablation`) from a co-occurrence, and "" is UNGRADED, never a grade.
  evidence_refs: string[]; evidence_strength: string; reinforcements: number; confidence: number
  manifest_valid: boolean; manifest_issues: string[]
  risk_tier: string; status: string
  renderable: boolean; bulk_acceptable: boolean
  // The Loop-2 gate's before/after columns. ALWAYS
  // present: a proposal with no gate run arrives as `state: 'ungated'` with a reason, so the
  // absence is a sentence the reader can act on rather than an empty cell. `before`/`after`/
  // `delta` are `null` when unmeasured and must render as "not measured", never as 0 — the same
  // rule every eval panel follows. `pin` identifies WHAT produced the pair and is `{}` when
  // ungated; it is never synthesized.
  gate: LearningGate
  // The local A/B replay harness's verdict. ALWAYS present, for the
  // same reason `gate` is. Where the gate measures the candidate against the SHIPPED scenario
  // library, this measures it against real turns mined from the user's OWN captured sessions —
  // two corpora, two verdicts, deliberately not merged into one number a reader cannot attribute.
  // `candidate_mean`/`baseline_mean` are `null` when nothing scored and must render as
  // "not measured", never as 0: a candidate that genuinely scored zero and a candidate nobody
  // scored lead a reviewer to opposite decisions. It is EVIDENCE and never a veto — a `regressed`
  // verdict leaves the row exactly as acceptable as it was.
  replay: LearningReplay
}
export interface LearningReplay {
  state: 'replayed' | 'unreplayed'
  reason: string
  verdict: 'improved' | 'neutral' | 'regressed' | 'unmeasured'
  candidate_mean: number | null; baseline_mean: number | null
  cases: number; scored: number; rejected: number; tool_free: number
  // True only when the learning replay budget was exhausted mid-pass. A deferral is a promise to
  // come back and reads differently from "there was nothing to measure".
  deferred: boolean
  // `capture:<session>#<record_hash>` per case — the pointer back to the turn each score came
  // from, so a claim about the user's own work is checkable against it.
  provenance: string[]
  ran_at: string
}
export interface LearningGate {
  state: 'gated' | 'ungated'
  reason: string
  before: number | null; after: number | null; delta: number | null
  regressed: boolean
  scenarios: number
  halted: boolean
  // `unpriced_attempts` of the gate's model calls had no price: `dollars_est` holds nothing for
  // them, so it is a floor whenever one is counted.
  dollars_est: number; unpriced_attempts: number; spend_observed: boolean
  pin: { model_fp?: string; scenario_sha256?: string }
  ran_at: string
}
export interface LearningInbox {
  rows: LearningRow[]; total: number
  by_kind: Record<string, number>; by_tier: Record<string, number>
  flagged: number; unrenderable: string[]; bulk_acceptable: number
  /** SKILL proposals awaiting review — a count and a pointer, never rows. A different store
   *  (`skills/.proposals`) with its own review UI; the Learning empty state names it so it
   *  stops claiming "Nothing to review" while they sit one page away (#321). */
  skill_proposals_pending?: number
}
// One day of the capture panel. An EMPTY bucket is the signal: `health()` cannot see a day where
// capture never ran, which is the failure the staging tier exists to expose.
export interface StagingDay {
  day: string; passes: number; by_outcome: Record<string, number>
  produced: number; errors: number; staged: number
  cost_usd: number; proposal_ids: string[]
}
export interface StagingWeek {
  days: number; buckets: StagingDay[]
  silent_days: string[]; error_days: string[]
  produced_total: number; cost_usd: number
  /** Local calendar day of the first pass ever, or "" before any pass has run. Optional so a
   *  stale cached payload without the field defaults to warnings rather than hiding a real gap. */
  first_pass_day?: string
}

// The flywheel observability panel (GET /api/learning/health).
//
// EVERY score and rate here is `number | null`, and null means UNMEASURED, not zero. The
// backend refuses to score silence: a component with no data is excluded from the
// composite and says so, because reporting an un-instrumented subsystem as 0% is
// indistinguishable from reporting a broken one and the user's only apparent fix would
// be to generate traffic.
/** The five-way attribution verdict plus its honest not-yet state. Closed — the FE maps every
 *  member explicitly rather than falling back, because a default branch would render a
 *  verdict nobody defined as whatever the fallback said. */
export type AttributionVerdict =
  | 'EFFECTIVE' | 'PARTIALLY_EFFECTIVE' | 'INEFFECTIVE' | 'MIXED' | 'HARMFUL' | 'PENDING'

export interface HealthComponent {
  name: 'precision' | 'capture' | 'utilization' | 'judge'
  score: number | null
  weight: number
  detail: string
}
export interface MaeBucket {
  bucket: string
  /** Verdicts that landed in this confidence band. */
  n: number
  /** …of which a human actually labelled. `mae` is null until at least one did. */
  labelled: number
  mae: number | null
}
/** One (rubric-class x tier x samples) row of the judge tier-recommendation table.
 *  Every judgement arrives DECIDED by the backend —
 *  `adequate` and `inadequate_reasons` included — because a frontend that re-derived
 *  "is this tier good enough" would eventually disagree with the harness, and the copy
 *  shipping the permissive answer would be the UI.
 *
 *  `null` means UNMEASURED, never zero: an unmeasured separation or flip rate is why a
 *  row is inadequate, and rendering it as 0 would read as a perfect score. */
export interface JudgeBenchRow {
  rubric_class: string
  tier: string
  samples: number
  agreement: number | null
  scored_cells: number
  verifier_absent: number
  protocol_errors: number
  separation: number | null
  flip_rate: number | null
  swapped_fixtures: number
  false_passes: number
  false_rejects: number
  forbidden_missed: number
  cost_usd: number | null
  wall_secs: number
  calls: number
  adequate: boolean
  inadequate_reasons: string[]
  notes: string[]
}
export interface JudgeBenchRecommendation {
  rubric_class: string
  /** 'recommended' | 'no_adequate_tier' | 'cost_unknown' — the two refusals matter more
   *  than the recommendation, so they are first-class rather than an empty tier. */
  verdict: string
  tier: string
  samples: number
  /** The model use case to rebind on Settings -> Models. */
  use_case: string
  /** The exact `Provider:model` ref the Models panel binds, or '' when nothing is bound. */
  model_ref: string
  cost_usd: number | null
  notes: string[]
}
/** One scope's (workflow template's) human-attention summary. Everything
 *  arrives COMPUTED — events/run, decayed debt, the trend verdict — because the backend
 *  derives them per query from run ledgers; a UI that re-derived the trend from the raw
 *  numbers would eventually disagree with the one the promotion proposal cited. */
export interface AttentionScope {
  scope: string
  runs: number
  attention_events: number
  events_per_run: number
  dwell_p50_secs: number
  debt: number
  /** '' means "not enough runs to call it" — render as unmeasured, never as flat. */
  trend: '' | 'rising' | 'falling' | 'flat'
}

/** What a read a page loads to render answers while its feature's switch is off: the decided
 *  `200 {"enabled": false}` (`docs/reference/api-overview.md`, "A switched-off feature"). The
 *  evals reports, the feedback producers and a thumbs pair's verdict, the Doctor's report, fixes
 *  and remediation, the Learning page's five reads and the rooms list all answer it. They used to
 *  answer 404 or 403, so a page logged one failed request per read for a feature that was merely
 *  off. A panel renders it as its off state, with the way to turn the feature on; it is not an
 *  error. No view these routes publish carries a top-level `enabled`, so the flag alone tells the
 *  two apart. */
export interface SwitchedOffView { enabled: false }

export function isSwitchedOff(v: unknown): v is SwitchedOffView {
  return typeof v === 'object' && v !== null && !Array.isArray(v)
    && (v as { enabled?: unknown }).enabled === false
}

/** What an eval report read answers while evals are on and the command that produces its report
 *  has not run: the decided `200 {"ran": false}` (`handlers/evals.py:_not_run`). Judge-bench,
 *  ablation, learning-benchmark and retrieval answer it. They used to 404 with a code per route, so
 *  the Models page (which reads judge-bench for its recommended chip) and the Learning page logged
 *  failed requests until a CLI run happened, which for most installs is never. */
/** A report read's "no run yet". The skill-impact benchmark's also names `home` when the gateway's
 *  home is not the default one: its runner writes the report under the home it runs in, so the
 *  command the panel shows must name this one. */
export interface NotRunView { ran: false; home?: string }

export function isNotRun(v: unknown): v is NotRunView {
  return typeof v === 'object' && v !== null && !Array.isArray(v)
    && (v as { ran?: unknown }).ran === false
}

export interface JudgeBenchView {
  bench_id: string
  columns: string[]
  rows: JudgeBenchRow[]
  floors: { agreement?: number; separation?: number; flip_rate?: number }
  recommendations: JudgeBenchRecommendation[]
  pin: Record<string, unknown> | null
  runs: string[]
}

/** One subject's Loop-3 field metrics. Every rate is `null` when its denominator
 *  is zero — "nobody thumbed this" is not "0% approval", and the backend refuses to
 *  conflate them, so the UI must too. */
export interface FieldMetricsField {
  ups: number
  downs: number
  thumb_rate: number | null
  edited_runs: number
  clean_approved_runs: number
  edit_before_approve_rate: number | null
  approvals: number
  rejections: number
  undos: number
  approval_rate: number | null
  signals: number
  /** '' means "not enough field signals to call it" — unmeasured, never flat. */
  trend: '' | 'rising' | 'falling' | 'flat'
}
/** One Learning-tab lab-vs-field row: lab score (Loop 1, pinned) |
 *  gate status (Loop 2) | field trend (Loop 3). The divergence verdict arrives DECIDED —
 *  it is what the gateway sweep files demotions on, and a UI that re-derived it from the
 *  visible numbers would eventually disagree with what was demoted. */
export interface FieldMetricsRow {
  subject_kind: 'template' | 'action_type'
  subject: string
  lab: {
    score: number | null
    previous: number | null
    /** null when either arm went unmeasured — not a rise and not a fall. */
    rose: boolean | null
    verdict: string
    study_id: string
    model_fp: string
    ts: number | null
  } | null
  gate: LearningGate | null
  field: FieldMetricsField
  lab_field_divergence: boolean
  divergence_reason: string
}
/** One ARM's aggregate inside an ablation report (`evals.matrix.aggregate()`).
 *
 *  `mean_score` is `null` when the arm produced no SCORED cell — every cell came back
 *  `verifier_absent`. That is not a zero: the three-state contract says an absent
 *  verifier is never a failure, and an arm with no measurement is exactly why a report
 *  comes back `inconclusive` rather than `remove`. */
export interface AblationArmAggregate {
  /** outcome -> count. `verifier_absent` is counted here and never averaged into the mean. */
  counts: Record<string, number>
  total: number
  scored_count: number
  mean_score: number | null
}
/** One component's keep/remove/lighten report.
 *
 *  Everything arrives DECIDED — the verdict, the deltas, and the `epsilon` they were compared
 *  against. A frontend that re-derived "is this a real delta" would eventually disagree with
 *  the runner, and the copy shipping the permissive answer would be the UI. */
export interface AblationReportView {
  component_id: string
  kind: string
  target: string
  subject: string
  /** `keep` | `remove` | `lighten` | `inconclusive`. `inconclusive` is NOT one of
   *  `verdict_vocabulary`'s three recommendations — it means an arm was never measured, so
   *  there is no delta to read, and it must never be collapsed into `remove`. */
  verdict: string
  /** arm (`on` | `off` | `cheap`) -> aggregate. `cheap` is ABSENT unless the component
   *  declares a cheap form; an undeclared cheap arm would score identically to `on` and be
   *  reported as a fabricated `lighten`, so the runner omits it rather than defaulting it. */
  arms: Record<string, AblationArmAggregate>
  /** `on − off`. `null` when either arm is unmeasured. */
  delta: number | null
  /** `on − cheap`. `null` when no cheap arm ran. */
  cheap_delta: number | null
  epsilon: number
  matrix_id: string
  trials: number
  created_at: string
  /** The live files the byte-identity guard watched, with their unchanged digests — the
   *  report's own proof that the run never mutated the real config. */
  live_state: Record<string, string>
}
/** One registered ablatable component, from `evals/ablation_registry.json`. */
export interface AblationRegistryRow {
  component_id: string
  kind: string
  target: string
  subject: string
  off_value: unknown
  cheap_value: unknown
  live_refs: string[]
  description: string
}
/** One past cadence run. `proposal` is the filed retirement proposal id, or
 *  `not_filed:<reason>` when a `remove` verdict did not file one, or '' for a verdict that
 *  never files. The distinction matters: a `remove` with nothing filed is a dropped
 *  recommendation, not a completed one. */
export interface AblationHistoryEntry {
  ts: string
  component_id: string
  verdict: string
  matrix_id: string
  delta: number | null
  proposal: string
}
export interface AblationView {
  report: AblationReportView
  /** The three real recommendations, in the runner's own order. */
  verdict_vocabulary: string[]
  registry: AblationRegistryRow[]
  /** The last 20 cadence runs, oldest first. */
  history: AblationHistoryEntry[]
  last_run_ts: string
  cadence_days: number
  due: boolean
}
/** One arm's aggregates in a skill-impact benchmark task, as `harness/fanout_measure` computed
 *  them. Every field arrives computed; nothing here is re-derived in TS. */
export interface BenchmarkArmAggregate {
  trials: number
  mean_score: number
  spread: number
  tokens: number
  tokens_per_point: number
}
/** One frozen-register task's verdict.
 *
 *  `verdict` is `null` when the runner could not assemble both arms — a state deliberately
 *  OUTSIDE the five verdict strings, because "we did not measure this" and "we measured it and
 *  withheld a direction" are different claims. `delta_points` is `null` in exactly that case,
 *  and it MUST NOT render as 0.000: for a benchmark asking "does an approved skill make the next
 *  run better?", a zero delta is the case for saying skills do not help. */
export interface BenchmarkTaskRow {
  task_id: string
  skill: string
  verdict: string | null
  verdict_class: string | null
  reason: string
  delta_points: number | null
  token_ratio: number | null
  arms: Record<string, BenchmarkArmAggregate>
  absent_cells: number
  tool_calls: Record<string, number>
  /** `false` means no contributing cell observed its own spend rows — so `token_ratio` is not
   *  evidence of a token match, and the panel says so rather than printing a bare ratio. */
  spend_observed: boolean
  /** Carried from `AttemptRecord.estimated`: tokens are heuristic, not provider-reported. Any
   *  published ratio must carry that word (protocol §4). */
  spend_estimated: boolean
  /** `false` means a contributing cell's PROVIDER reported no token usage at all (#2540) — a
   *  DIFFERENT fact from `spend_observed`, which is about whether the cell could read its own
   *  audit file. `spend_observed: true` with `tokens_recorded: false` is the exact state that
   *  published a silent zero: the cell ran, its rows were read, and the numbers were absent.
   *
   *  When this is `false` the runner REFUSES the ratio (`token_ratio: null`) and the verdict is
   *  `tokens_unrecorded`, so `token_ratio: null` now carries two meanings and this flag is what
   *  separates them: unmeasured arms, or a measured pair whose spend was never reported.
   *  ABSENT (older report) is itself unrecorded — see `lib/unrecorded.ts`. */
  tokens_recorded?: boolean
  /** How many contributing cells that was. A count, so "one cell of ten" and "all ten" are not
   *  the same published fact. */
  unrecorded_spend_cells?: number
  notes: string[]
}
/** A task the runner refused to run at all, with the refusal's own sentence. Reported rather
 *  than omitted: a shorter table would make ten tasks look like however many ran. */
export interface BenchmarkSkippedRow {
  task_id: string
  skill: string
  blockers: string[]
}
/** WHAT the cells of a run were allowed to call — the run's provenance, secret-free.
 *
 *  A benchmark run has two kinds and they produce identically-shaped score tables: cells bound to
 *  one real `Provider:model`, and cells that resolve the offline `scripted` replay. Only
 *  this object tells them apart, and `pin` does NOT: `pin.model_fingerprint` is read from the
 *  INVOKING home's `active_models.json`, so it names what the operator's home was bound to
 *  whether or not any of that crossed into a cell. Two runs from one bound home, one
 *  with `--bind-provider` and one without, carry the SAME `pin.model_fp`. */
export interface BenchmarkProviderBinding {
  use_case: string
  provider_name: string
  model: string
  /** The wire dialect (`openai`/`anthropic`), not a vendor. */
  protocol: string
  base_url: string
  /** The NAME of the one forwarded environment variable — never its value. Empty means the cell
   *  got a placeholder credential and could only reach an unauthenticated endpoint. */
  api_key_env: string
  max_tokens: number | null
}
/** The run's pin, as the runner recorded it. `model_fingerprint` spells out the per-use-case refs
 *  beside the `model_fp` digest, because a digest cannot be read — but see
 *  `BenchmarkProviderBinding`: this describes the INVOKING home, not the cells. */
export interface BenchmarkPin {
  prompt_pack_sha256?: string
  config_snapshot_ref?: string
  model_fp?: string
  model_fingerprint?: Record<string, string>
  /** What the CELLS could reach — the second fact, under its own name (#2561). One of a 12-hex
   *  digest, `'no_model'` (recorded: the cells could reach none, so they resolved the offline
   *  replay) or `'unrecorded'`. Never an empty string, and never confusable with `model_fp` above,
   *  which is the invoking HOME's and was identical for a bound run and one where every cell
   *  failed to resolve any provider. */
  cell_model_fp?: string
  /** The per-use-case refs behind `cell_model_fp`. `null` is UNRECORDED; `{}` is recorded and
   *  means the cells could reach no model. */
  cell_model_fingerprint?: Record<string, string> | null
}
export interface BenchmarkReport {
  run_id: string
  /** The schema this report was written under, STATED by the report rather than inferred from
   *  which keys are present (#2562). Read it through `lib/unrecorded.ts` — `reportSchema()` /
   *  `provenanceRecorded()` — never with an `in` check. Optional only because a hand-edited or
   *  truncated artifact can omit it, and that case is UNRECORDED, not v1. */
  report_schema?: number
  created_at: string
  protocol_doc: string
  task_set_version: number
  task_set_fingerprint: Record<string, string>
  trials_per_arm: number
  arms: string[]
  thresholds: {
    inconclusive_band_points: number
    token_match_tolerance: number
    min_trials_per_arm: number
    source: string
  }
  tasks: BenchmarkTaskRow[]
  skipped: BenchmarkSkippedRow[]
  measured_tasks: number
  absent_cells: number
  reproduction?: BenchmarkReproduction
  pin?: BenchmarkPin
  /** THREE states, and collapsing any two of them is the defect this field exists to prevent:
   *  an object = these cells called that named model; `null` = the run recorded that NO provider
   *  was bound, so every cell resolved the offline replay; UNRECORDED = the report predates
   *  provenance recording.
   *
   *  Which of the last two you have is answered by `provenanceRecorded(report)` from
   *  `lib/unrecorded.ts`, reading the schema the report STATES — not by `'provider_binding' in
   *  report`. #2562: that trick rendered the three states correctly and left every future consumer
   *  to rediscover it, which made the workaround a second owner of the same fact. */
  provider_binding?: BenchmarkProviderBinding | null
  /** `false` when any contributing cell's provider reported no token usage (#2540) — a property
   *  of the RUN, so a reader knows before reading any row that no token ratio in this table is
   *  evidence of a spend match. ABSENT is itself unrecorded (an older report). */
  tokens_recorded?: boolean
  /** How many cells across the whole run that was. */
  unrecorded_spend_cells?: number
}
/** The reproduction judgement. The variance is NOT numeric and NOT invented by the
 *  code: `stated_variance` is the protocol's own list of conditions and `stated_variance_source`
 *  cites where it is stated, so a reader can check the tolerance rather than trust it. */
export interface BenchmarkReproduction {
  baseline_run_id: string
  rerun_run_id: string
  reproduces: boolean
  stated_variance: string[]
  stated_variance_source: string
  conditions: Record<string, boolean>
  verdict_changes: { task_id: string; baseline: string | null; rerun: string | null }[]
  notes: string[]
  /** WHICH schema each side was written under (#2562), beside the conditions and deliberately not
   *  AS one: §8 states four equalities plus verdict class, and a fifth condition would be code
   *  inventing variance the protocol did not state. `null` is UNRECORDED. */
  baseline_report_schema?: number | null
  rerun_report_schema?: number | null
}
export interface BenchmarkView {
  report: BenchmarkReport
  /** The whole frozen register, so a task the report does not carry is still named. */
  register: { task_id: string; skill: string; observable: string }[]
  task_set_version: number
  protocol_doc: string
  stated_variance: string[]
}
/** One arm-mask row of the retrieval ablation.
 *
 *  `p_at_k` is `null` when the mask retrieved NOTHING — 0/0, undefined, and deliberately
 *  not 0.0. `no_candidate_queries` is how many queries that was, so the absence is
 *  legible instead of just missing. `r_at_k` is `null` only when the qrels name no
 *  relevant id at all (`undefined_recall_queries`): an empty result list with real labels
 *  is a genuine `0.0` recall and is reported as one. */
export interface RetrievalMaskRow {
  mask: string
  k: number
  p_at_k: number | null
  r_at_k: number | null
  queries: number
  scored_queries: number
  no_candidate_queries: number
  undefined_recall_queries: number
}
/** One arm's leave-one-out marginal contribution and its offline verdict.
 *
 *  `verdict` is 'enable' | 'hold' | 'unmeasured'. `unmeasured` is first-class and covers
 *  three different truths — no delta, too few scored queries, or the arm never ran — so
 *  `reasons[0]` is what a reader acts on. An arm that never ran has `contribution_p: null`,
 *  NOT 0.0: its delta would be a mask differenced against itself, so the server withholds
 *  the number rather than publishing a zero that reads as a measured "this arm is
 *  worthless". Render `null` as "not measured"/"no delta" and never as 0. */
export interface RetrievalArmContribution {
  arm: string
  full_p_at_k: number | null
  without_p_at_k: number | null
  contribution_p: number | null
  full_r_at_k: number | null
  without_r_at_k: number | null
  contribution_r: number | null
  solo_p_at_k: number | null
  scored_queries: number
  verdict: string
  reasons: string[]
}
export interface RetrievalStoreReport {
  /** '' when this store has never been benchmarked — a real state, not a missing key. */
  run: string
  table:
    | {
        store: string
        columns: string[]
        rows: RetrievalMaskRow[]
        corpus_snapshot_ref: string
        benchmark_corpus_snapshot_ref: string
        corpus_drifted: boolean
        arm_executors: Record<string, boolean>
        /** `{qrels source: query count}` — the ground truth's provenance, counted
         *  server-side beside the numbers it produced. Optional because a run written
         *  before the census existed has no such key, and that must read as "unstated"
         *  rather than as zero queries from every source. */
        qrels_sources?: Record<string, number>
        queries?: number
        floors: { min_arm_contribution: number; min_scored_queries: number }
      }
    | null
  contributions: RetrievalArmContribution[] | null
  benchmark: { name: string; store: string; queries: unknown[] } | null
}
/** The per-arm retrieval ablation for BOTH stores.
 *
 *  Keyed by store rather than merged: the bench runs knowledge and memory SEPARATELY and never
 *  shares a corpus, so one table over both would be the shape the boundary forbids. */
export interface RetrievalBenchView {
  stores: Record<string, RetrievalStoreReport>
  arms: string[]
  masks: string[]
  control_mask: string
  arm_verdicts: string[]
  k: number
  floors: { min_arm_contribution: number; min_scored_queries: number }
}
/** The hand-labeling card: head queries and the candidates the shipped retriever
 *  actually returns for each, for a human to mark. */
export interface RetrievalLabelCard {
  store: string
  benchmark: string
  candidates_per_query: number
  labelled: number
  mined: number
  queries: {
    query: string
    source: string
    already_relevant: string[]
    candidates: string[]
  }[]
}
/** One pre-registered template A/B study, as the index lists it.
 *
 *  `verdict` is `null` for a study that is registered but has not run — a real state, not a
 *  missing field, so the UI renders "not run yet" from data instead of from an absent key.
 *  `agreement` and `win_rate` are `null` for the same reason AND for a second one: an
 *  UNMEASURABLE agreement is why a study is `judge_unreliable`, so drawing it as 0% would
 *  report a catastrophically biased judge where the truth is "we could not tell". */
export interface StudyRow {
  study_id: string
  kind: string
  subject: Record<string, unknown>
  hypothesis: string
  k: number
  registered_ts: number
  /** 'win' | 'loss' | 'tie' | 'invalidated' | 'judge_unreliable', or null when unrun. */
  verdict: string | null
  agreement: number | null
  agreement_floor: number
  win_rate: number | null
  low_power: boolean
  /** '' | 'locked_check_regression' | 'win_rate' | a rubric-pin state. */
  fail_reason: string
  locked_regressions: string[]
}
/** One pair, judged at both positions. `slot_a_arm` is the randomized assignment recorded
 *  OUTSIDE the judge's prompt — publishing it is what makes the blinding auditable. */
export interface StudyPair {
  case_id: string
  trial: number
  slot_a_arm: string
  direct_winner: string
  swapped_winner: string
  outcome: string
  judgeable: boolean
  agreed: boolean
  position_flipped: boolean
  cost_usd: number | null
}
export interface StudyCaseRun {
  case_id: string
  outcome: string
  pairs: StudyPair[]
}
export interface StudyVerdict {
  verdict: string
  wins: number
  losses: number
  ties: number
  no_signal: number
  win_rate: number | null
  agreement: number | null
  agreement_floor: number
  judge_below_floor: boolean
  low_power: boolean
  fail_reason: string
  detail: string
  k: number
  decided_cases: number
  locked_regressions: string[]
  ledger_row_written: boolean
}
/** 🔴 Deliberately WITHOUT the rubric text and without the `locked/` checks. The server
 *  omits them (a check the worker can read is a check it satisfies by construction,
 *  and a dashboard is one fetch away from an agent's context), so this type omits them too
 *  — a field declared here would invite a future handler to fill it. */
export interface StudyView {
  study_id: string
  kind: string
  subject: Record<string, unknown>
  hypothesis: string
  k: number
  inputs: string[]
  metric: string
  decision_rule: string
  rubric_sha256: string
  registration_sha256: string
  agreement_floor: number
  budget_usd: number
  registered_ts: number
  locked_check_count: number
  status: 'registered' | 'complete'
  verdict: StudyVerdict | null
  runs: StudyCaseRun[]
  evidence: Record<string, unknown> | null
}
/** The periodic identity report — the accumulated shape of what has been learned.
 *
 *  Every section is an exact `count` plus a bounded `items` sample, and the two are separate
 *  fields on purpose: rendering `items.length` as the count would under-report the moment a
 *  home got busy. `narrative_status` distinguishes "nobody asked for prose" (`skipped`, what a
 *  GET returns) from "prose was asked for and no model answered" (`unavailable`) — the second
 *  is a degraded delivery the panel says out loud. */
export interface IdentityReportSection<T> { count: number; items: T[] }
export interface IdentityReportFacet {
  text: string; cls: string; stability: number; state: string; updated_at: string; pinned: boolean
}
export interface IdentityReportLesson { text: string; category: string; updated_at: string }
export interface IdentityReportSkill {
  name: string; uses: number; last_used: string; used_in_window: boolean
  aging_state: string; created_at: string
}
export interface IdentityReportProposal { label: string; kind: string }
export interface IdentityReport {
  period: { window_days: number; since: string; until: string }
  window_days: number
  generated_at: string
  total: number
  facets: IdentityReportSection<IdentityReportFacet>
  lessons: IdentityReportSection<IdentityReportLesson>
  skills: IdentityReportSection<IdentityReportSkill>
  proposals: IdentityReportSection<IdentityReportProposal>
  memory: Record<string, number>
  narrative: string
  narrative_status: 'skipped' | 'written' | 'unavailable'
  markdown: string
}
/** The READ route's body: the report plus the delivery cadence beside it.
 *
 *  A separate type rather than an optional field on `IdentityReport`, because the two shapes are
 *  genuinely different: the GET answers with a report AND a setting about future deliveries, while
 *  the POST answers with what it just WROTE. An optional `cadence?` would let the panel's control
 *  render off `undefined` on either shape without the compiler noticing which one it had. */
export interface IdentityReportView extends IdentityReport {
  /** `learning.identity_report_cadence`. `''` means the server could not READ the config, which
   *  the panel must state rather than render as a saved value. */
  cadence: '' | 'monthly' | 'weekly' | 'off'
}
export interface IdentityReportDelivery {
  artifact_slug: string
  artifact_version: number
  inbox_item_id: string
  report: IdentityReport
}

export interface LearningHealth {
  days: number
  composite: {
    score: number | null
    components: HealthComponent[]
    measured: number
    of: number
    ideal_band: [number, number]
  }
  utilization: { samples: number; mean: number | null; ideal_band: [number, number] }
  capture: { days: number; passes: number; errors: number; cost_usd: number; all_ok_streak: number }
  surfacing: { surfaced: number; used: number; precision: number | null }
  cost_by_op: { op: string; passes: number; cost_usd: number }[]
  judge: {
    runs_scanned: number
    verdicts: number
    divergences: number
    false_pass_rate: number | null
    nodding_gates: { template: string; node: string; detail: string }[]
    mae: { buckets: MaeBucket[]; labelled: number; unlabelled: number; no_confidence: number }
  }
  attribution: {
    proposers: {
      source: string
      counts: Record<string, number>
      total: number
      decided: number
      harm_rate: number
      effective_rate: number
    }[]
    history: { source: string; verdict: AttributionVerdict }[]
  }
  /** The last ablation-delta sweep, or `{}` when none has run yet. */
  ablation: { at?: string; rows?: { heuristic: string; delta: number; verdict: string; items: number }[] }
}

// One projected fire in the week grid (GET /api/triggers/week). `suppressed_by` is "" for
// a fire that will actually run, "quiet" inside a quiet window, "skipped" on one of the trigger's
// skip_dates. The two suppression kinds stay distinct because they are different promises: a quiet
// window defers a time of day and may catch up, while a skip date removes a whole day and never
// does. The server ANNOTATES rather than filters — a grid that hid suppressed fires would show a
// schedule the user does not have, and explaining an unexpected gap is the view's whole purpose.
export interface WeekOccurrence {
  trigger_id: string
  trigger_name: string
  /** Epoch seconds. Placed into a cell in the VIEWER's timezone; `server_tz` is captioned so a
   *  mismatch with the host is legible instead of silent. */
  at: number
  suppressed_by: '' | 'quiet' | 'skipped' | 'off_duty'
  reason: string
}

export interface WeekProjection {
  start: string
  end: string
  server_tz: string
  occurrences: WeekOccurrence[]
  /** Trigger ids whose projection hit the per-trigger occurrence cap. Named rather than a bare
   *  boolean: "some trigger was capped" is not actionable, and a silently partial week reads as an
   *  accurate forecast. */
  truncated: string[]
}

// Knowledge = a library of TYPED items (note/bookmark/media/docs) with extracted
// content + AI insights. The typed-format enum, media/file fields, structured
// insights, and provider attribution follow the target design;
// the current PClaw backend persists a RAG subset (item_type string, title/
// content/summary/tags + entities/graph), so the richer fields are
// rendered ahead of the backend (SoonTag).
export type KnowledgeType =
  | 'note' | 'fleeting' | 'journal' | 'gist' | 'bookmark'
  | 'image' | 'audio' | 'video' | 'pdf' | 'document' | 'sheet' | 'slides'
  // The mirrored artifact. Not authorable and never listed — it reaches the UI only
  // through a search result, which is why it is absent from `TYPES` (the create picker's
  // catalog) and carried by `ARTIFACT_TYPE` instead.
  | 'artifact'
  // The decision. Absent from `TYPES` for the same reason as `artifact`
  // but a DIFFERENT missing half: logging a decision also mints its one-shot review trigger, so
  // one authored from the create picker would be a decision that never comes back. It still needs
  // a label/icon/tone because a search result CAN be one — without it `resolveType` fell through
  // to `note` and every decision in the library read "Note".
  | 'decision'
// `aliases` are the other surfaces a document used for this entity (handles, initialisms). The
// backend has always serialized them as a real array (`_serialize_entity`); until #1779 nothing
// ever WROTE one, so the field was omitted here and the chip could not explain why an item linked
// to an entity it never names canonically.
export interface KnowledgeEntity { id: string; name: string; entity_type?: string; description?: string; aliases?: string[] }
/** Where a queued or enriching item stands in the ingest queue (`KnowledgeIngestQueue.standing`).
 *  Items are read one at a time, a person's own before background work (watched sources, whole-
 *  library passes), so `lane` says which line it is in and `ahead` how many will be read before
 *  it — not counting the one being read now, which `running_since` describes. `typical_secs` is
 *  the median of recent items' times, `null` until enough have finished: a measurement of the
 *  past, never a promise about this item. */
export type KnowledgeQueueStanding =
  | { state: 'running'; since: number; typical_secs: number | null }
  | {
    state: 'waiting'; lane: 'yours' | 'background'; ahead: number
    running_since: number | null; typical_secs: number | null
  }
export interface KnowledgeRelation { id: string; source_name?: string; target_name?: string; relation_type?: string; weight?: number }
export interface KnowledgeItem {
  id: string; title?: string; content?: string; summary?: string
  item_type?: string; tags?: string[]
  provider?: string; status?: string
  /** A source item's origin identity. For the mirrored artifacts `guid` IS the artifact
   *  slug, which is what lets a search hit link back to the artifact itself. */
  source_id?: string | null; guid?: string | null
  is_pinned?: boolean; is_archived?: boolean
  // library curation. read_state is a three-value cycle, not a
  // boolean — "reading" is the state a reading list exists to represent.
  read_state?: 'unread' | 'reading' | 'read'; favorited?: boolean
  created_at?: string; updated_at?: string
  _score?: number; _match_type?: string
  // The SEMANTIC kind (`semantics.KINDS`), distinct from `item_type`/`type` which routes the
  // ingestion graph. Serialized by every item response but never declared here until a surface
  // had a reason to read it — the restructure panel's change-kind verb. Nullable because
  // most items have never been assigned one.
  kind?: string | null
  // vision fields (may be absent from the PClaw backend today)
  type?: KnowledgeType; gist_language?: string; url?: string; url_title?: string
  mime_type?: string; file_size?: number; thumbnail_path?: string; file_path?: string; word_count?: number
  // `ocr_*`: a scanned PDF's pages are rasterized to be OCR'd, and that is capped — these
  // three say whether the cap BIT, so a partial read is never presented as a whole document.
  // `refused`: why the library refused the file the item was to be made from, as its status line says.
  // Nothing of the file was kept, so there is nothing to retry: the file goes in by being added again.
  file_metadata?: { width?: number; height?: number; format?: string; page_count?: number; sheet_count?: number; slide_count?: number; row_count?: number; line_count?: number; ocr_pages_capped?: boolean; ocr_page_cap?: number; ocr_pages_rasterized?: number; no_speech?: boolean; frames_sampled?: number; frame_times?: number[]; video_seconds?: number; refused?: string } & Record<string, unknown>
  insights?: Record<string, unknown> | null; ai_summary?: string; ai_title?: string
  // node-graph ingestion lifecycle: queued|processing|done|partial|failed
  processing_status?: string; processing_error?: string
  /** Where a queued or processing item stands in the ingest queue; `null` when it is neither,
   *  or when no running queue holds it (then all that is known is that it is queued). */
  queue?: KnowledgeQueueStanding | null
  // set by the list endpoint when content is a truncated preview (full body via GET /items/{id})
  content_truncated?: boolean
  // whether the item has an embedding vector (the raw vector itself is never sent — export-only)
  has_embedding?: boolean
  // populated by GET /items/{id}
  entities?: KnowledgeEntity[]; relations?: KnowledgeRelation[]
  /** GET /items/{id} only: the revision of `content` in that read — what a body save names as its
   *  base (`saveKnowledgeItem`). Of the body alone, so a title, flag or pipeline write elsewhere
   *  never makes a body edit stale. */
  content_revision?: string
  // populated by GET /items/{id}/related. `score` is the RANKING key (a cosine
  // similarity edge above `knowledge.similarity_min_score`), and `chunk_index` /
  // `neighbour_chunk_index` are its provenance — oriented to the item asked about, so a
  // surface can explain WHY two items are related. `shared_entities` survives but is now
  // descriptive rather than the thing that chose the ordering.
  score?: number
  chunk_index?: number
  neighbour_chunk_index?: number
  shared_entities?: number
}

/** One thing in the library, as `GET /api/library` answers it: every note, file, link, decision,
 *  page, app, document, report and intent's findings in one shape (`dashboard/handlers/library.py`
 *  `_row`). The row is not called `LibraryRow`: that name is the list's component. */
export interface LibraryItem {
  /** `<kind>:<id>` (`lib/itemRef.ts`): `knowledge:`, `artifact:`, `report:` or `findings:`. */
  ref: string
  title: string
  /** The library's kind: `note`, `document`, `link`, `media`, `page` or `report`. */
  kind: string
  /** The store's own type (`pdf`, `bookmark`, `widget`, `findings`…). */
  format: string
  /** The store it is kept in: `knowledge` or `artifacts`. */
  store: string
  /** Who made it: `you`, `chats`, `automations`, `sources` or `not_recorded`, and its word. */
  made: string
  made_label: string
  /** What it came from (a chat, loop, run, source or intent) and its title, "" once that is gone. */
  from: { ref: string; title: string } | null
  /** Who added it, when that is someone else. */
  contributor: string
  project: { id: string; name: string } | null
  collections: { id: string; name: string }[]
  tags: string[]
  /** `%Y-%m-%dT%H:%M:%SZ`, "" when the store keeps none. */
  created_at: string
  activity_at: string
  /** A knowledge item's or findings log's read state; null for a thing that has none. */
  read: 'unread' | 'reading' | 'read' | null
  pinned: boolean
  archived: boolean
  /** A report a run is writing now. */
  running: boolean
  /** The conflicts with no call yet, by id. */
  conflicts: string[]
  /** The tags a report reads that were deleted. */
  missing_tags: string[]
  /** Where its reading stands: '' (read, or nothing to read), `being_read` or `unreadable`. */
  state: '' | 'being_read' | 'unreadable'
  excerpt: string
  size: number | null
  version: number | null
  thumb: string | null
  /** A search's passage for this row, and whether it matched by meaning alone; null outside a search. */
  match: { passage: string; meaning_only: boolean } | null
}

/** `GET /api/library`'s answer: the rows the filter keeps (`MAX_ROWS` at most), their true total,
 *  each filter value's count, and each store it could not read. */
export interface LibraryResponse {
  items: LibraryItem[]
  total: number
  /** False when a store failed or the rows were cut. */
  complete: boolean
  failed: string[]
  facets: Record<string, Record<string, number>>
  /** `activity`, `added` or `name`; `rank` for a search. */
  sort: string
  /** A search's caps per store, and whether one was reached. */
  cap?: Record<string, number>
  capped?: boolean
}

/** `POST /api/library/bulk`'s body: its operation, the refs, and the operation's own argument. */
export type LibraryBulkBody =
  | { op: 'pin' | 'favorite'; refs: string[]; value?: boolean }
  | { op: 'archive' | 'restore'; refs: string[] }
  | { op: 'read_state'; refs: string[]; state: 'unread' | 'reading' | 'read' }
  | { op: 'project'; refs: string[]; project_id: string }
  | { op: 'collect' | 'uncollect'; refs: string[]; collection_id: string }
  | { op: 'delete'; refs: string[]; expect: number }
/** One ref's answer: done, or why not (`not_found`, `not_applicable`, `failed`). */
export interface LibraryBulkResult { ref: string; ok: boolean; error?: string }
/** The library's settings: whether the Power user view is on. */
export interface LibrarySettings { power_user_view: boolean }

/** `GET /api/library`'s keys. A multi-valued key takes several values. */
export interface LibraryParams {
  q?: string
  kind?: string[]
  made?: string[]
  /** A project's id, or `none` for the things in no project. */
  project?: string
  store?: string
  collection?: string
  tag?: string[]
  state?: string[]
  sort?: 'activity' | 'added' | 'name'
  entity?: string
  /** A source's id: only what it brought in or carried, its indexed files included. */
  source?: string
  /** A ref: that one row alone, an indexed file included, as the open item's own read. */
  item?: string
}

/** A knowledge-item PATCH that replaces nothing whole: scalar fields, flags, and tags one name at a
 *  time. The body goes through `saveKnowledgeItem`; a whole-list `tags` does not exist, because it
 *  replaced the list with the page's copy of it. */
export type KnowledgeItemEdit = Record<string, unknown> & {
  content?: never; tags?: never; add_tags?: string[]; remove_tags?: string[]
}
/** The ingestion node-graph shape for an item's type — nodes + edges + terminals. */
/** Whether a SYNTHESIZED item (insight/report/overview) has been overtaken by its sources.
 *
 *  `new_source_items` is the count the banner names. A synthesis that silently serves a
 *  stale document is the defect this answers: a reader cannot tell a current article from
 *  one written before half its sources arrived. `scope` is the server's own one-phrase
 *  account of what counted as new material, so the number is defensible rather than
 *  mysterious. */
/** What counts as material for a scheduled research report.
 *
 *  Two scopes, deliberately separate: `source` decides what counts as NEW MATERIAL (and so
 *  whether the report has anything to say), while `context` decides what may be SEARCHED
 *  while writing. Collapsing them is how a report ends up citing background it was never
 *  asked to monitor. `window_secs: 0` means "since this report's own watermark". */
export interface ResearchScope {
  tags: string[]
  window_secs: number
  /** An intent whose findings this scope reads in place of tags (a report written from an
   *  intent's findings); absent or "" for a tag scope. */
  intent?: string
}

/** A scheduled research report definition.
 *
 *  `citation_policy` is the third leg of the triple: `cite-source-only` registers only the
 *  new material as citable, `allow-citing-context` also registers the context scope. That
 *  triple is what makes a contradiction scan or an open-question tracker a configuration
 *  rather than another code path. */
export interface ResearchReport {
  id: string
  name: string
  prompt: string
  schedule: { kind: string; every_secs?: number | null; at_ts?: number | null; cron_expr?: string | null }
  tz: string
  source: ResearchScope
  context: ResearchScope | null
  citation_policy: 'cite-source-only' | 'allow-citing-context'
  iteration_cap: number
  enabled: boolean
  created_ts: number
  last_run_ts: number | null
  /** How the last run went: 'ok' (it wrote a finding), 'nothing_new' (it read its sources and
   *  found no new material), 'error' (it failed), or '' (never run). */
  last_status: string
  last_error: string
  /** The last finished run's own sentence ("Found no new material in your knowledge tagged perf
   *  since its previous run."). A failed run leaves it, since `last_run_ts` still dates that run. */
  last_result: string
  watermark_ts: number
  /** The write-up its runs rewrite: a knowledge item, kept by this id whatever the report is called.
   *  "" until its first run writes one; null for a report saved before reports kept it, until the
   *  gateway's migration fills it. */
  finding_item_id?: string | null
  /** Its schedule as the Triggers page words it ("At 8:00 AM EDT, only on Monday"), the zone it
   *  runs in, and its next run (ISO, UTC). `words` is '' for a report with no schedule, and
   *  `next_run_at` is '' while it is paused, or while a restore holds the automation that runs it
   *  (`restore_hold`, where the snapshot came from; '' when none does). */
  schedule_shown: { words: string; timezone: string; next_run_at: string; restore_hold?: RestoreHold }
  /** What it reads, in the sentence its card shows: which part of your knowledge, over which
   *  window, what it may look at while writing, and that it does not search the web. Worded by
   *  the server from the same scope a run reads. */
  sources_shown: string
  /** A run holds the report's claim now. */
  running?: boolean
  /** The names of its scopes that were deleted and match no tag now. */
  missing_tags?: string[]
}

export type ResearchReportInput = Omit<
  ResearchReport,
  'id' | 'created_ts' | 'last_run_ts' | 'last_status' | 'last_error' | 'last_result' | 'watermark_ts'
  | 'schedule_shown' | 'sources_shown' | 'running' | 'missing_tags'
>

/** What a report's Run now answers once the run is over: whether it ran, what it did (`outcome`:
 *  'wrote', 'nothing_new', 'already_running', or 'failed') and the run's own sentence (`result`).
 *  `refused` is the guardrail's sentence when nothing was allowed to run. */
export interface ResearchReportRun {
  ok: boolean
  report_id: string
  outcome?: string
  result?: string
  refused?: string
}

export interface KnowledgeStaleness {
  item_id: string
  stale: boolean
  /** Distinct source items created or updated since the synthesis. */
  new_source_items: number
  /** Cited sources whose own text moved after the synthesis. */
  changed_sources: number
  checked_at: string
  scope: string
}

/** One thing the owner can do so a skipped step runs: the words, and the in-app route. */
export interface PhaseFix { text: string; href?: string }
/** What became of one ingestion step (`knowledge/pipeline/outcomes.py`). `skipped` = it could
 *  not run for want of something the owner can add (`fix`, `needs`); `not_applicable` = it does
 *  not apply to this item; `failed` = it ran and went wrong (`reason` is the error). `ready` is
 *  added by the item-graph read: a skipped step's need is there now. */
export interface PhaseOutcome {
  status: 'done' | 'failed' | 'skipped' | 'not_applicable'
  reason?: string
  fix?: PhaseFix[]
  needs?: string[]
  ready?: boolean
  /** A failed step that was stopped before it finished (its time ran out): another run may
   *  finish it, so the item offers one. */
  retry?: boolean
}
export interface KnowledgeIngestGraph {
  item_type: string
  nodes: { node_type: string; label?: string; backend?: string; model_backed?: boolean; terminal?: boolean }[]
  edges: { from: string; to: string; when?: string; loop?: boolean; max_iters?: number }[]
  processing_status?: string
  // Ground-truth per-step outcome persisted at ingest end — what the detail UI draws.
  node_phases?: Record<string, PhaseOutcome>
}
/** One node's output in an item's extracted-content pool (drill-down). */
export interface ExtractedContent {
  id: string; item_id: string; node_type: string; backend?: string
  text?: string; metadata?: Record<string, unknown>; created_at?: string
}
/** A natural-language intent — the Tier-3 ingestion layer. The user states a goal in
 *  plain language; the LLM decides per-item relevance and derives typed-field outcomes. */
export interface KnowledgeIntent {
  id: string; goal?: string; enabled?: boolean
  enabled_for?: string[]; propose_skill?: boolean
  outcome_count?: number  // recorded outcomes (list badge)
  /** When it last kept a finding (ISO), "" for never. */
  last_found_at?: string
  /** The revision of the stored RECORD (never `outcome_count`), on every read of one — what an
   *  edit, which replaces the whole record, names as its base (`saveKnowledgeIntent`). */
  revision?: string
}
/** The intent record an edit writes back whole — every field, from the copy it was read at. A
 *  `type`, not an `interface`, so it is a plain record `staleWrite.rebaseRecord` can merge. */
export type KnowledgeIntentRecord = {
  id: string; goal: string; enabled: boolean; enabled_for: string[]; propose_skill: boolean
}
// ── Watched sources ──
/** What the user can DO about a source's last poll. The backend resolves this from the
 *  provider's own guidance constants, so the UI never carries a copy of a remediation
 *  message — and the two kinds are deliberately distinct: a listing-page failure is fixed
 *  by a different URL, a render-tier failure by a budget knob. */
export interface SourceRemediation {
  /** '' when the source needs nothing; otherwise 'listing_page' | 'render_tier'. */
  kind: string
  /** The provider's own remediation text, full-length (the stored poll summary is clipped). */
  guidance: string
  /** The poll's reason, when it says something the guidance does not (a render tier that
   *  raised, or one allowed but not installed). Empty when it would just echo the guidance. */
  detail: string
  /** '' = advice only. 'allow_render' = one knob fixes it. 'edit_url' = point it elsewhere. */
  action: string
}
/** One watched source: its spec, its schedule, and the rollups the poll engine writes. */
export interface WatchedSource {
  id: string; name: string; provider: string; kind: string
  spec: Record<string, unknown>; budget: Record<string, unknown>
  /** The revision of `{spec, budget}` in this read — the two objects a settings save replaces
   *  whole (`saveKnowledgeSourceSettings`). The poll's rollups are not in it. */
  revision: string
  /** 'full' | 'raw' — 'raw' is the structural no-AI promise, and what the chip reads. */
  enrichment: string
  poll_interval_secs: number
  /** The type each of its sightings becomes, for a kind whose sightings carry their text (a
   *  feed's entries, a page's). `''` for a watched folder: its files are kept as the kinds they
   *  are. */
  item_type: string
  enabled: boolean
  /** How often the engine REALLY polls it: `poll_interval_secs` is what was chosen, and the
   *  engine keeps a floor under it (a network source is never polled faster than its floor,
   *  whatever it asks). The row states this one. */
  poll_every_secs: number
  /** A watched folder's first scan, once it has run: `found` files were there, `left_out`
   *  were past the scan's bound (they come in when they change), and `waiting` are taken but
   *  not yet read in (a poll reads a capped number). `null` for every other kind. */
  first_scan?: { found: number; left_out: number; waiting: number } | null
  /** How many links a watched folder's last scan left out because they lead outside the
   *  folder (a folder takes in only what is inside it). `null` for every other kind. */
  links_outside?: number | null
  created_at?: string; updated_at?: string
  last_poll_at?: string | null; next_poll_at?: string | null
  last_new_count?: number
  /** One of the backend's SOURCE_HEALTH vocabulary (shipped in the list response). */
  health_status?: string
  last_error_summary?: string
  /** The tiers the last poll had to climb, or was refused. */
  last_escalations?: string[]
  /** Is a poll-capable provider registered for this row? False = nothing will poll it. */
  enrolled: boolean
  /** Fed by an in-process change listener rather than a poll (the artifact mirror).
   *  True means `enrolled: false`, `poll_interval_secs` and `last_poll_at` describe a
   *  mechanism this row does not use — the row must not be read as a broken poller. */
  event_driven?: boolean
  remediation: SourceRemediation
  /** Whether the Library lists what it brought in, as set: `null` leaves it to its kind. */
  listed?: boolean | null
  /** Whether the Library lists what it brought in: `listed` when set, else by its kind (a
   *  followed feed's and web page's entries are listed; every other kind's are found by search,
   *  not listed). */
  lists_its_files?: boolean
  /** What its own kind says when `listed` is unset. A kind its creator named can differ from
   *  its provider's, so a switch reads this before the provider's `SourceKind`. */
  listed_by_default?: boolean
}
/** One creatable source kind, derived from the registered providers. `previewable` is
 *  MEASURED per provider — only the web kind has a detect-then-tune loop, so the create
 *  flow must not pretend feeds and directories have a dry run. */
export interface SourceKind {
  provider: string; display_name: string; kind: string
  /** Which create form to render: 'web_page' | 'feed' | 'dir' | 'spec'. */
  form: string
  previewable: boolean
  poll_interval_secs: number
  /** What a new source of this kind makes of each sighting. Absent for a watched folder, whose
   *  files are kept as the kinds they are. */
  default_item_type?: string
  detectors?: string[]
  max_requests?: number
  formats?: string[]
  presets?: string[]
  default_include?: string[]
  max_files?: number
  /** A folder's first scan takes its files newest first, up to these bounds; the rest come in when
   *  they change. Stated by the create form as the provider applies them. */
  first_scan_max_files?: number
  first_scan_max_bytes?: number
  guidance?: Record<string, string>
  /** Whether the Library lists what a new source of this kind brings in, unless it says. */
  listed_by_default?: boolean
}
export interface SourcesResponse {
  sources: WatchedSource[]
  kinds: SourceKind[]
  /** The closed health vocabulary, shipped rather than retyped in TypeScript. */
  health_statuses: string[]
  raw_enrichment: string
}
/** One bundled source recipe — a site shape somebody already worked out.
 *  `spec` on a MATCH arrives already resolved from the pasted URL's capture groups, so the
 *  create flow saves what it was shown rather than re-deriving it. */
export interface SourceRecipe {
  id: string; displayName: string; description: string
  /** Which registered provider polls it, and the WatchedSource `kind` that implies. */
  provider: string; kind: string
  itemType: string; enrichment: string
  matchPatterns?: string[]
  urlGuidance?: string
  spec: Record<string, unknown>
  tags?: string[]
  /** Present only on a match: the capture groups the URL supplied. */
  groups?: Record<string, string>
}
export interface SourceRecipesResponse {
  recipes: SourceRecipe[]
  /** Present only when a URL was supplied. Empty means "nobody has covered this site". */
  matches?: SourceRecipe[]
  url?: string
}
/** One extracted item from a dry run. `snippet` is untrusted scraped text, clipped
 *  by the backend and rendered as TEXT only. */
export interface SourcePreviewItem {
  guid: string; title: string; url: string; published_at: string; snippet: string
}
export interface SourcePreviewResult {
  items: SourcePreviewItem[]
  /** Which detector won, so the user tunes something named. */
  detector: string
  escalations: string[]
  requests_used: number
  /** The remediation to show when `items` is empty (a tuning problem, not a failure). */
  guidance: string
  health_status: string
  /** A HARD failure (egress denial, invalid spec) — distinct from an empty extraction. */
  error: string
}
/** One typed field of an intent outcome, rendered type-aware in the UI. */
export interface IntentOutcomeField { name: string; type: string; value: unknown }
/** An intent's match against one item, stored BY VALUE (survives item deletion —
 *  item_id goes null but the takeaway + fields persist). */
/** An intent's background run over the saved items. */
export interface IntentRun { status: 'running' | 'done' | 'stopped' | 'failed'; done: number; total: number; kept: number }
export interface IntentOutcome {
  id: string; intent_id: string; intent_name?: string
  item_id: string | null; item_title?: string
  takeaway?: string; fields?: IntentOutcomeField[]; created_at?: string
}
/** How far the library's model-backed enrichment can go and has gone (`GET /api/knowledge/stats`).
 *  `model_available` is the precondition `POST /api/knowledge/regenerate-intelligence` refuses on
 *  (409 `model_unresolved`). `entities` counts every row the graph builds from (the indexed files
 *  included) by its persisted entity-extraction phase, so "never tried" and "tried and failed" are
 *  two numbers — the graph's empty state used to say the first while the second was true.
 *  `entities_listed` counts the same over the rows the Library lists. */
export interface KnowledgeEnrichment {
  model_available: boolean
  /** `skipped` is BY DESIGN (a source set to no AI, an item with no text) — neither a failure
   *  nor "never tried". */
  entities: EntityTally
  entities_listed?: EntityTally
}
export interface EntityTally { ran: number; failed: number; running: number; skipped: number; not_run: number }
/** `items` is what the Library lists; `indexed_items` the active files an indexed source brought in,
 *  which search reaches but the Library does not list. `embedded_items` and `stale_items` count over
 *  `items`, and `stale_indexed_items` over `indexed_items`. */
export interface KnowledgeStats { items: number; indexed_items?: number; entities: number; relations: number; embeddings: { enabled: boolean; model?: string; embedded_items?: number; stale_items?: number; stale_indexed_items?: number }; enrichment?: KnowledgeEnrichment }
// Inbox is a GENERAL entity: message-source providers (filesystem now;
// slack/email future) feed incoming messages into an AI-triage layer that adds
// classification + confidence + an optional drafted reply. Shape matches the
// backend InboxItem dataclass (inbox.py).
export type InboxClassification = 'needs_reply' | 'fyi' | 'noise'
export type InboxConfidence = 'high' | 'needs_review' | 'escalate' | 'user'
// 'seen' is the read/unread boundary: surfaced to the user but not yet resolved.
export type InboxItemStatus = 'pending' | 'seen' | 'sent' | 'dismissed' | 'handled' | 'filtered' | 'expired'
// What kind of attention an item wants. 'message' is the default so every item written
// before the inbox became a general attention store stays valid.
// 'user_note' is the one kind a PERSON writes; every other member is synthesized by
// the system, so the value itself carries the provenance a consumer needs.
export type InboxItemKind =
  | 'message' | 'mention' | 'email' | 'agent_request'
  | 'proposal' | 'needs_input' | 'digest' | 'system' | 'user_note'
export interface InboxThreadMsg { sender_name?: string; text?: string; ts?: string }
/** A note a drafted reply was given: as they named it, where it was found (`library`: the
 *  knowledge library; `workspace`: the folders chat's file tools read), and whether only its
 *  start fit. */
export interface InboxDraftNote { name: string; found: string; where: 'library' | 'workspace'; truncated: boolean }
/** What one Generate draft stood on (`POST /api/inbox/{id}/draft`). `read`: the files their words
 *  named; `related`: naming none, the library's best matches for their words; `summary`: the row's
 *  `context_summary` saying so, '' when nothing was written. `question`: the model would not draft
 *  without their word, and nothing was written. `skipped`: it judged no reply is needed.
 *  `answered_for_you`: how many parts of the draft its check left to them (`[your answer: …]`)
 *  because they answered for them with what neither their words nor their notes say; `unchecked`: a
 *  draft was written that could not be checked. */
export interface InboxDrafting {
  read: InboxDraftNote[]; related: InboxDraftNote[]; summary: string
  word_limit: number | null; words: number; question: string; skipped: boolean
  answered_for_you: number; unchecked: boolean
}
export interface InboxDraftResult { item: InboxItem; drafting: InboxDrafting }
export interface InboxItem {
  id: string; channel: string; channel_name: string; thread_ts?: string | null
  message: string; sender_id: string; sender_name: string
  thread_context?: InboxThreadMsg[]
  /** The triage verdict, '' while nobody has made one: a message the sorter has not sorted yet,
   *  and every row that is not a message. `confidence` is '' where no maker had one. */
  classification: InboxClassification | ''; draft?: string; confidence: InboxConfidence | ''
  /** Why the sorter could not sort this message, in a sentence; '' when it did or has not tried. */
  classify_error?: string
  status: InboxItemStatus; created_at?: number; context_summary?: string; ts?: string
  // which source produced it (native / filesystem / slack / …) + whether the
  // source supports a reply (drives the Send gate). reply_target is native-only.
  source?: string; can_reply?: boolean; reply_target?: string
  /** When the reply in `draft` was sent, epoch seconds; absent or 0 while none was. */
  replied_at?: number
  // User-favorited (a strong engagement signal + a star in the UI).
  favorited?: boolean
  // Feedback signal: per-judgment producer meta the thumbs attribute to.
  feedback_producers?: Record<'classification' | 'draft' | 'digest', FeedbackProducer | undefined>
  // Attention store: what kind of attention this wants, and the ids of the
  // things it is ABOUT — refs is what makes a needs_input row deep-link to its loop.
  item_kind?: InboxItemKind
  // A ref value is usually an id STRING (`refs.loop`, `refs.session`), but the proposal
  // payload rides here too under `refs.proposal` — hence the widened value type. Read the
  // typed payload through `proposalOf()` rather than indexing this directly.
  refs?: Record<string, any>
  // Attribution, the same two fields the run ledger carries. Optional
  // because every row written before attribution existed has neither; an EMPTY
  // `owner_username` reads as the local owner's (the shipped `belongs_to` bargain), which is
  // why `isForeign()` compares against the owner rather than testing for presence.
  owner_username?: string
  origin_harness?: string
  /** The files the message came with, as the sender named them; `[]` when it came with none. */
  attachments?: InboxAttachment[]
}
/** One file a message came with. `kept` is false for one that could not be kept (too large, one
 *  past the most a message keeps), and `not_kept` then says why; a kept one downloads from
 *  `api.inboxAttachmentUrl`. `size` is in bytes. */
export interface InboxAttachment {
  id: string; name: string; mimetype: string; size: number; kept: boolean; not_kept?: string
}
/** The proposal payload carried in `refs.proposal` on a `proposal` item.
 *  `apply` holds EXACTLY ONE of `action` / `workflow` / `skill_promotion` / `app_callback`;
 *  the backend refuses zero, two, or an unknown key rather than guessing. */
export interface InboxProposal {
  title: string
  preview: string
  preview_kind: 'text' | 'diff'
  provenance: string
  expires_at?: string | null
  editable: boolean
  apply: Record<string, Record<string, unknown>>
}
/** What one apply returned. `ok:false` arrives with HTTP 200: the apply failed, the item is
 *  still PENDING, and `error` is what to show — a status code could not say that. */
export interface InboxProposalApplyResult {
  ok: boolean
  case?: string
  result?: Record<string, unknown>
  error?: string
  item?: InboxItem
}
/** One row of the inbox kind-filter chips: what's present, and how much is unresolved. */
export interface InboxKindCount { kind: InboxItemKind; total: number; open: number; channel: boolean }
/** One row of the shared inbox's OWNER-filter chips.
 *
 *  `username` is `''` for the unattributed rows, reported honestly rather than folded into
 *  the owner's count — folding them in would make this census disagree with the `?owner=`
 *  filter it drives, which excludes them. */
export interface InboxOwnerCount { username: string; total: number; open: number; is_me: boolean }
/** The owner census. `mine` is the owner-scoped count (`belongs_to`, so it DOES include the
 *  unattributed rows) — the same number `InboxStatus.my_open_count` reports. */
export interface InboxOwners { owner: string; mine: number; owners: InboxOwnerCount[] }
/** A source the inbox knows. `watches_channels`: it reads the channels in `inbox.watched_channels`,
 *  which Settings → Inbox lists while such a source is `polled`. */
export interface InboxProvider { name: string; display_name: string; source_name: string; polled?: boolean; watches_channels?: boolean }
/** The sorter's state: `held` says why it is sending nothing now ('' while it may), `waiting` how
 *  many open messages are unsorted. */
export interface InboxSortingHealth { held: string; waiting: number }
export interface InboxHealth { running: boolean; last_poll_at?: number; last_poll_ok?: boolean; last_error?: string; poll_count?: number; stale?: boolean; sorting?: InboxSortingHealth }
/** One source the inbox knows. A poll source is `active` while it is polled (an installed inbox
 *  app's always is; the drop folder only while `inbox.enabled` is on), and `error` is the sentence
 *  its last poll raised ("" while it reads). */
export interface InboxSourceHealth {
  name: string; active: boolean; kind: 'push' | 'poll'; can_reply: boolean
  label?: string; ok?: boolean; error?: string; last_poll_at?: number; last_ok_at?: number
  watches_channels?: boolean
}
export interface InboxStatus {
  enabled: boolean; user_id?: string
  native_source_active?: boolean; sources?: InboxSourceHealth[]
  watched_channels?: Array<{ id: string; name: string }>
  /** How many rows still want the user — PENDING **or** SEEN, `inbox.OPEN_STATUSES`. The ONE count
   *  the inbox shows. It replaced `pending_count`, which excluded SEEN while every filter and kind
   *  chip on the same screen included it (33 against 37, measured), and which a glance decremented
   *  because opening a row marks it SEEN — attention state moving because the user LOOKED. There is
   *  deliberately no second count: "new" is a per-ROW signal (the unread dot keys off
   *  `status === 'pending'`), not a total (issue 493). */
  open_count: number; total_count: number; health: InboxHealth
  poll_interval_seconds?: number
  // The owner-scoped counters, ALONGSIDE the shared totals above. Two numbers
  // because a shared inbox has two questions: how much is in it, and how much of it is mine.
  // Optional so a frontend built against an older gateway still renders the shared totals.
  owner?: string
  my_open_count?: number
  my_total_count?: number
}
export interface InboxSettings {
  // alert_keywords / alert_on_name_mention were removed — alerting is now a
  // `conditions` block on a notification rule (see NotificationRuleRow).
  auto_cleanup_enabled: boolean
  retention_days: number
}
// One row of the security-event log (SEL) — the tamper-evident audit chain.
// `integrity_ok` is the server's per-row HMAC recheck: false = THIS record was altered
// on disk. Computed on the raw line before redaction, so it is a real verdict.
export interface SelEvent {
  event_id: string; timestamp: string; event_type: string; caller_identity?: string
  agent?: string; source?: string; operation?: string; tool_kind?: string; outcome?: string
  resources?: string; error?: string; prev_hash?: string; entry_hash?: string
  downstream_service?: string; request_id?: string; integrity_ok?: boolean
  /** Who decided and why (`reason`, `risk`, `decided_by`), and for a command refused before it ran
   *  the command itself (`command`). A tool call's own command or path is its `resources`. */
  metadata?: Record<string, unknown>
  /** How this row's `outcome` READS, decided server-side by the same table and matcher that
   *  define the filter pills (`sel.audit_outcome_tone`) — one of `danger`/`warning`/`success`/
   *  `neutral`, and `neutral` for a word nobody classified. The dashboard used to map outcome
   *  words to colours itself and had drifted: `not_found` is a member of the `failed` family and
   *  rendered in neutral grey, so a row the Failed pill called a failure did not look like one. */
  outcome_tone?: string
}
// One page of /api/security/audit. `next_cursor` empty = the walk reached the START of the log, so
// what you have is the whole answer; anything else is an opaque resumable anchor
// (`<byte offset>.<event_id>`, verified server-side, refused when stale). `truncated` = this
// request stopped on its per-page scan BUDGET, not on the end of the log, and is always paired
// with a usable `next_cursor` — the difference between "still looking" and "that is everything".
// It used to mean the read hit a WALL at the newest 50,000 entries, with nothing older reachable
// at any page depth (13,653 of 63,653 rows, measured).
export interface AuditPage {
  events: SelEvent[]; count: number; next_cursor: string; scanned: number; truncated: boolean
  // The outcome filters, shipped by the module that owns the log's vocabulary
  // (`sel.AUDIT_OUTCOME_FAMILIES`). `values` are matched ANY-OF server-side, so a family is
  // one query and the pill cannot disagree with the pagination cursor. The dashboard used to
  // keep its own two-word list here and missed most of what the writers emit. `tone` travels
  // with the family for the same reason, and is the same value each row is stamped with.
  outcome_families: { key: string; label: string; tone?: string; values: string[] }[]
}
// Server-side filters for the audit read. Empty strings are omitted by the caller —
// an unknown key is REFUSED by the endpoint, never ignored.
export interface AuditFilters {
  caller?: string; operation?: string; outcome?: string; downstream_service?: string
  since?: string; until?: string
}
// `ok` = every checked record's HMAC verified. `windowed` = only the recent window was
// checked (the default; `full` walks the whole chain).
//
// 🔴 EXACTLY the six keys `api_security_audit_verify` emits — nothing this endpoint cannot
// produce. This type used to also declare `broken_at` and `error`, and the handler has never
// sent either, so the panel's failure line read two fields that could only ever be `undefined`.
// `error` was worse than dead: the only thing that ever filled it was the panel MANUFACTURING
// one in its own catch, and a `SelVerify` that a transport failure can construct is a verdict
// object holding a non-verdict. Measured — a rejected fetch rendered
// "Chain broken — ? of all 0 events altered (verify failed)", i.e. a tamper finding from zero
// examined entries, in the same red as two genuinely altered records. `get()` rejects with
// `ApiError` on any non-2xx and on a dead connection, so "the check did not run" is a
// REJECTION and never a `SelVerify`. Locked by `auditVerifyScope.test.tsx`.
export interface SelVerify {
  ok: boolean; checked: number; valid?: number; tampered?: number; windowed?: boolean
  /** The entry cap the server applied (`null` for an exhaustive check). `windowed` says a cap was
   *  SET; this says how big it was — the only way a consumer can tell "stopped at 5000" from
   *  "5000 is the whole log". */
  window?: number | null
}
// ── Desktop computer-use live view ─────────────────────────────────────────────
// One trail point of the cursor-motion overlay: where an APPROVED acting call was about to
// land. `x`/`y` are screen coordinates and null when the driver reported no frame — the
// overlay draws nothing for those rather than a phantom (0,0) landing. `method` is the
// pointer story: 'ax_press' moved no real pointer, and 'located' clicked a point in the named
// app without moving it. 'global' stays in the type for rows recorded before computer use refused
// the method that moves the real pointer.
export interface ComputerUseTrailPoint {
  seq: number; ts: number; tool: string; app: string
  method: 'ax_press' | 'located' | 'global'
  x: number | null; y: number | null; label: string
}
// One wireframe box of the live-view mirror: geometry and identity, never field contents.
export interface ComputerUseElement {
  index: number; role: string; title: string; enabled: boolean
  frame: { x: number; y: number; width: number; height: number } | null
}
// One accessibility walk the model already read. Only the NEWEST snapshot carries
// `elements` (the window the agent is acting in now); older ones are one-line facts.
export interface ComputerUseSnapshot {
  snapshot_id: string; app: string; age_secs: number; expired: boolean
  element_count: number; elements?: ComputerUseElement[]
}
// One action-feed row — a computer-use SEL attempt, redacted and narrowed server-side.
export interface ComputerUseFeedRow {
  timestamp: string; operation: string; outcome: string; error: string
  source: string; caller_identity: string; app: string
}
// GET /api/computer-use/live-view — everything here is a MIRROR of state that already
// exists in the gateway (the views grant nothing). Renders on any posture:
// `enabled: false` is itself the most useful thing the view can say on a disarmed machine.
// `live`: the agent acted on the desktop or walked one of its windows within the last 30 s
// (`computer_use/render.is_live`); Home shows the view only while it is.
export interface ComputerUseLiveView {
  live: boolean; enabled: boolean; allowed_apps: string[]; ttl_secs: number
  snapshots: ComputerUseSnapshot[]; trail: ComputerUseTrailPoint[]; feed: ComputerUseFeedRow[]
}

// ── The browse mirror ───────────────────────────
// The read model the live BrowseMirror panel polls: the kill-switch state and the sites whose
// saved session has EXPIRED. One GET so the kill button and the persistent auth banner cannot show
// a stale pair (see dashboard/handlers/browse_mirror.py:api_browse_status). Values never carry a
// credential — `expired` is site slugs.
export interface BrowseKillState { active: boolean; reason: string; started_at: string }
export interface BrowseExpiredSite { site: string }
/** One per-task browse grant awaiting a human answer. The `user_browser` target drives the
 *  operator's OWN already-logged-in browser, so it cannot start on the autonomy ladder's say-so: it
 *  needs a fresh grant naming the sites it will touch, and nobody answering is a REJECT.
 *
 *  `requested_at` (epoch seconds) + `timeout` are the fail-closed deadline, handed over as the two
 *  raw facts rather than a pre-computed "seconds left" — which would be stale before it rendered.
 *  Carries the task label and host scope ONLY: never a credential, cookie or token. */
export interface BrowsePendingGrant {
  request_id: string
  /** The task label, also the name of the tab group the run's tabs live under. */
  task: string
  /** The hostnames the task intends to touch — what the human is actually authorizing. */
  scope: string[]
  group: string
  requested_at: number
  timeout: number
}
export interface BrowseStatus {
  /** A browse took a step within the last 30 s (`browse/mirror.is_live`): Home shows its browse
   *  live view only while one did. */
  live?: boolean
  kill: BrowseKillState
  expired: BrowseExpiredSite[]
  grants: BrowsePendingGrant[]
}
// One live browse step, off the `browse_step` WS frame (browse/mirror.py:WS_BROWSE_STEP). This is a
// genuine PAYLOAD, not a refetch signal: the step stream has one producer and no GET slice to read
// it back from, so the panel reads the frame's fields directly. `screenshot` is a filesystem PATH
// under the run workspace — rendered as a `[SCREENSHOT: path]` reference, never fetched as bytes
// (the screenshot-as-path discipline; the `url` is already credential-screened by the loop).
export interface BrowseStepFrame {
  run_id: string; step_n: number; url: string; action: string; screenshot: string; note: string
}

// An archived chat session file (read-only browse). `key`=session key, `stamp`=
// archive timestamp slug, `mtime`=epoch seconds.
export interface SessionArchive { name: string; key: string; stamp: string; size: number; mtime: number }

/** A saved chat starter: the SETUP of a conversation, never its content.
 *  Empty agent/model mean "use the default at start time". */
export interface SessionTemplate {
  id: string; name: string; agent: string; model: string
  reasoning_effort: string; first_prompt: string; created_at: number
}
export type SessionTemplateInput = Omit<SessionTemplate, 'id' | 'created_at'>
/** One document comment AS THE SERVER SPELLS IT (`personalclaw.doc_comments.DocComment`).
 *  `commentStore` maps this to/from its own camelCase `DocComment`; the two are kept
 *  separate so the wire shape is stated once and the deck's consumers never see it. */
export interface WireDocComment {
  id: string
  doc_id: string
  doc_label: string
  doc_path: string
  quote: string
  comment: string
  /** 1-based anchor, when the quote resolved against the rendered source. */
  line: number | null
  column: number | null
  context: string
  /** Epoch SECONDS (the server's `time.time()`), not the browser's milliseconds. */
  ts: number
}
// Portability (import/export archive). Manifest is the zip's MANIFEST.json;
// preview validates without applying, import returns what was merged/replaced.
export interface PortabilityManifest {
  version: number; format: string; created_at: string; hostname: string; user: string
  contents: Record<string, number>
  /** v3 only. `scope` is 'full' | 'partial'; `verified` says whether the archive's
   *  per-member checksums were CHECKED — false for a v1/v2 archive, which carries none. */
  scope?: 'full' | 'partial'
  domains?: string[]
  domain_counts?: DurabilityDomainCounts
  excluded?: string[]
  verified?: boolean
}
/** `applied: false` is the validate-only answer to an import with no `mode`. */
export interface DurabilityImportResult {
  ok: boolean
  applied?: boolean
  error?: { code: string; message: string }
  /** What became of each store the archive held (`items`: merged, copied, or left unchanged and
   *  why), what it held that an import never writes (`refused`), and after a merge each part it
   *  could not bring in (`left_unchanged`: a store, or `store (table)`), as a merge restore's. */
  summary?: { mode: string; items: string[]; refused?: string[]; left_unchanged?: string[] }
  manifest?: PortabilityManifest
  /** After a merge: the sentence saying the gateway picks up everything it brought in once it
   *  restarts. */
  restart?: string
}
export interface DurabilityRestoreResult {
  ok?: boolean
  plan?: boolean
  error?: { code: string; message: string }
  /** After a merge: each part it could not bring in and left as it was (a store, or
   *  `store (table)`). Empty when every part came in. */
  left_unchanged?: string[]
  /** After a merge, as on an import's. */
  restart?: string
  [k: string]: unknown
}
// One project's archive. `refused` names what did not arrive (a partial import is the normal case
// for an archive that travelled) and `secrets_expected` names the credentials the far side must
// re-enter — the archive deliberately carries neither their values nor a way to recover them.
export interface ProjectImportIssue { path: string; code: string; message: string; fatal: boolean }
export interface ProjectImportResult {
  project_name: string; accepted: string[]; refused: ProjectImportIssue[]
  secrets_expected: string[]; ok: boolean; summary?: string; preview?: boolean
  project_id?: string; written?: string[]; error?: string
}
// Update + changelog.
/** `GET /api/update/check`, and `POST` for Check now. Carries EVERY `updates.*` field the Settings >
 *  Updates screen edits, so the six controls render from one snapshot rather than a second config
 *  read: `channel`/`pin`/`auto`/`check_enabled`/`check_interval_hours`, plus `last_version` — the
 *  rollback offer, which has no other source. `release_notes` describe the release the
 *  channel/pin RESOLVES to, not `releases/latest`. */
/** `checked` — the check has an answer (a release it compared against, fetched or cached). `pin_miss` — a
 *  pin is set and no release in the fetched list carries it; the ONE "no release matches the pin" signal
 *  (`latest: ''` alone also means "offline, nothing cached"). `pin_older` — the pin names a release older
 *  than the one running: a rollback not applied yet, whose container commands are in `instructions`.
 *  All three read through `settings/updateVerdict`. `unattended_apply` — whether `auto: 'staged'` can
 *  install an update on this kind at all (`self_update.applies_updates_unattended`: a source checkout
 *  only); `lib/updateRoute` says what every other kind does instead. `checked_now` — present only when
 *  the request ran a check (Check now always does; the status read does when an automatic check is
 *  due): true when GitHub answered it, false when nothing did. */
export interface UpdateCheck { available: boolean; changes: string; checked: boolean; auto: 'off' | 'staged'; version?: string; latest?: string; kind?: InstallKind; unattended_apply?: boolean; current?: string; update_available?: boolean; pin_miss?: boolean; pin_older?: boolean; commits_behind?: number | null; apply_method?: string; instructions?: string[]; channel?: 'stable' | 'beta' | 'nightly'; pin?: string; image_tag?: string; release_notes?: string; check_enabled?: boolean; check_interval_hours?: number; last_version?: string; checked_now?: boolean }
/** How this PersonalClaw was installed (`self_update.detect_install_kind`). */
export type InstallKind = 'git' | 'pip' | 'container' | 'desktop'
/** What `POST /api/update` answers. `instructions`: an install this gateway does not update in place,
 *  the desktop app's own gateway or a container, answered with what does update it: `detail` says it
 *  in one sentence (a new desktop version comes as a new app, from the releases page), and a
 *  container's `instructions` are the commands for the release `image_tag` names. `updating`: the
 *  update started, and its progress arrives as `update_progress` events. `restarting`: nothing to
 *  install, so the gateway restarts (`detail` says why). A start refused outright rejects instead. */
export interface UpdateApplyAnswer {
  ok?: boolean
  error?: string
  status?: 'instructions' | 'updating' | 'restarting'
  kind?: InstallKind
  detail?: string
  instructions?: string[]
  image_tag?: string
  apply_method?: string
}
/** What `POST /api/update/cancel` answers. `stopped`: the update has stopped, and `update_progress`
 *  is what it said it left. `stopping`: it has not stopped yet, and says what it left on the update
 *  progress once it has (`detail` says so). `not_running`: no update was running (`detail`). */
export interface UpdateCancelled {
  ok: boolean
  status: 'stopped' | 'stopping' | 'not_running'
  update_progress?: { step: string; detail?: string } | null
  detail?: string
}

// settings entity payloads
export interface NotificationSettings {
  mute_all: boolean; quiet_hours_enabled: boolean; quiet_hours_start: string; quiet_hours_end: string
  min_severity: string
  /** Read only: the timezone the quiet-hours window is read in, by its IANA name. Never saved. */
  quiet_hours_zone?: string
}
// Per-(source, kind) delivery rules. `mode` is what happens when a
// notification of this kind passes the global gate above; `conditions` ESCALATE a quieter
// mode to immediate on a keyword or name mention.
export type NotificationMode = 'never' | 'badge' | 'immediate' | 'digest'
export type NotificationTarget = 'dashboard' | 'channel_dm' | 'push' | 'native'
/** A cue voice a per-kind rule may name for a mobile push — the closed
 *  set in `web/src/design/soundCues.ts` (`CueName`). A service worker cannot play audio, so it
 *  maps a push's kind to this voice and an open client plays it; `null` means a silent push. */
export type NotificationSound = 'turn_complete' | 'approval_needed' | 'error' | 'coin_blip' | 'terminal_bell'
export interface NotificationRuleRow {
  key: string; source: string; kind: string; label: string; severity: number
  mode: NotificationMode
  /** The registry default, so the UI can show "changed from default". */
  default_mode: NotificationMode
  /** True when the user has an explicit stored rule for this kind — i.e. the row no longer
   *  tracks `default_mode`. Clearing the rule (a `null` PUT) is what makes it false again; it
   *  used to be unreachable from the UI, because "reset" wrote the default value instead of
   *  removing the rule (#285). */
  configured: boolean
  targets: NotificationTarget[]
  conditions: { keywords: string[]; name_mention: boolean }
  /** The cue voice an open device plays for a push of this kind, or null for a silent push. */
  sound: NotificationSound | null
}
export interface NotificationRulesDoc {
  rules: NotificationRuleRow[]
  digest: { schedule: string }
  targets: NotificationTarget[]
}
/** ONE entry into or out of a rule's list, applied by the gateway to the rule as stored when the
 *  write lands — never the page's copy of the list, which another tab (or the phone turning push
 *  on) may have changed since. */
export type NotificationListEdit<T extends string> = { add: T } | { remove: T }
export interface NotificationRulePatch {
  mode?: NotificationMode
  targets?: NotificationListEdit<NotificationTarget>
  conditions?: { keywords?: NotificationListEdit<string>; name_mention?: boolean }
  /** null clears the sound (back to a silent push). */
  sound?: NotificationSound | null
}
export type MemoryVaultMode = 'off' | 'mirror' | 'two_way'
/** GET /api/memory/settings. Not every field is written the same way: the retention +
 *  behaviour + vault fields ride the PUT on this same path, while `graph_topology_in_context`,
 *  `holder_attribution` and `slot_size_cap` ride the `_EDITABLE_CONFIG` PATCH — one writer
 *  each, never two. See `SettingsTab`'s `patch` vs `patchCfg`. */
export interface MemorySettings { history_idle_hours: number; history_max_days: number; migrated?: boolean; l1_manifest?: boolean; active_recall?: boolean; proactive_commitments?: boolean; vault_mode?: MemoryVaultMode; vault_path?: string; graph_enabled?: boolean; push_context?: boolean; push_min_confidence?: number; graph_topology_in_context?: boolean; holder_attribution?: boolean; slot_size_cap?: number; semantic_confidence_threshold?: number }

// ── The triage digest ──

/** The digest card's state, and the whole reason it is a UNION of five and not a list.
 *
 *  A card that drew an empty section for every one of these would tell the user "nothing
 *  happened" when the truth was "you never installed it", "you switched it off", or "the read
 *  failed". `error` in particular is not a fallback — the server sets it deliberately when a
 *  store read raised, because an empty digest is the most reassuring sentence in the app and it
 *  must never be produced by a failure. */
export type TriageDigestState = 'uninstalled' | 'off' | 'never_run' | 'ready' | 'error'

/** One thing the machine did on its own, with the handle that takes it back. Only an action that
 *  LANDED is one: a failed attempt is a `TriagePending` row whose `not_done` says so.
 *  `undoable` is false when the provider had nothing to reverse — recorded, not papered over,
 *  so the card offers Undo only where an undo exists. */
export interface TriageAutoDone {
  ordinal: string; source_id: string; action_type: string; provider: string
  rule: string; reversal: string; undoable: boolean
  permalink: string; title: string; source: string; item_permalink: string; materiality: string
}

/** One proposal still waiting on the user. `tier` drives the badge; `pattern_key` is what an
 *  "always" answer teaches — blank means the run recorded no pattern, and the card must not
 *  offer "always" for it rather than inventing one. `always_runs` says whether a rule taught for
 *  it could ever answer one on its own (the server's answer, under the set its digest may run
 *  unattended: by default filing a task always asks), and the card offers Always and Never only
 *  where it is true. */
export interface TriagePending {
  ordinal: string; action_type: string; tier: string; pattern_key: string; clamped: boolean
  always_runs?: boolean
  /** What the proposal bound when its run recorded it, and what its Yes carries out: a task's
   *  `title` for "File a task", nothing for the other kinds (a reply is drafted when they say yes). */
  action_config: { title?: string }
  reason: string; rule: string; answered: boolean; answer: string
  /** The server's sentence when the digest tried this on its own and it failed, or a safety rule
   *  or its limit held it: "Not done: …", with why and what to do next. Empty for a proposal
   *  nobody tried. The digest's text says the same words. */
  not_done: string
  /** The same, for an answered "yes" whose action did not happen. Empty for one that did, and
   *  for a "no". */
  answer_not_done: string
  permalink: string; title: string; source: string; item_permalink: string; materiality: string
  /** An earlier digest proposed it and you have not answered it yet, so this digest carries it,
   *  under its own number here. `carried_note` is the server's sentence saying so, with how long
   *  it has waited ("Carried over: proposed 2 days ago, and not answered yet."); empty for a
   *  proposal this digest made. `first_proposed_at` (a UTC instant) and `first_run_id` name the
   *  digest that first made it, for every row. */
  carried_over: boolean
  carried_note: string
  first_proposed_at: string
  first_run_id: string
}

/** A proposal you had not answered that this digest did not carry, because it waited the week a
 *  proposal comes back for. `note` is the server's sentence: why it is gone and what is left. */
export interface TriageNoLongerOffered {
  action_type: string; title: string; source: string; item_permalink: string
  first_proposed_at: string; note: string
}

/** A kept item no proposal or action is about: a run that ended (`TriageDigestView.ran`) or
 *  something else waiting (`waiting`). Provenance only, from the run's own manifest. */
export interface TriageItemRow {
  ordinal: string; title: string; source: string; item_permalink: string; materiality: string
}

/** A run that ended in the window. `needs_you`: it failed, was stopped or was handed to you. */
export interface TriageRanRow extends TriageItemRow { needs_you: boolean }

/** One row of the digest run's own ledger ("In the run journal"), permalinked to the run journal. */
export interface TriageLedgerRow {
  kind: string; seq: number; ordinal: string; action_type: string; rule: string
  outcome: string; reason: string; detail: string; verb: string; permalink: string
}

export interface TriageSchedule { id: string; name: string; cron: string; enabled: boolean; created_by: string }

// ── The Decision Journal ──
/** One decision, exactly as `decisions.projection` flattens it. Mirrored field-for-field and
 *  NOT reshaped: the journal view reads these names, and a client-side rename would be a second
 *  place that knows the decision metadata shape. */
export interface DecisionRow {
  id: string; summary: string; status: string; domain: string
  expectation: string; confidence: number | null
  review_horizon: string; reminder_trigger_id: string | null
  /** How many times a `too_early` re-armed the review. Capped at 2 by the backend. */
  deferrals: number
  /** The cap was reached: still unresolved, and no reminder is coming. Not "overdue". */
  stale_pending: boolean
  outcome: string | null; outcome_grade: string | null; outcome_captured_at: string | null
  /** Soft string reference into the memory store; null when the lesson write was refused. */
  lesson_memory_key: string | null
  created_at: string
  /** Derived at read time from the horizon, never stored. */
  overdue?: boolean
}

/** One domain's calibration bucket, straight from `decisions.calibration`.
 *
 *  `count_honest` is the load-bearing field: FALSE means n is below the threshold and no rate
 *  here may be rendered as a rate. `as_expected_rate`/`mean_confidence` are still present in
 *  that case — the view must not draw them, exactly as `evidenceLabel` renders `ungraded`
 *  rather than substituting a grade and `optimize` reports `unscored` rather than `0.0`. */
export interface CalibrationBucket {
  n: number
  better: number; as_expected: number; worse: number
  mean_confidence: number | null
  as_expected_rate: number | null
  count_honest: boolean
}

export interface DecisionJournalView {
  decisions: DecisionRow[]
  /** Per-domain, and EMPTY when nothing resolved has a calibratable grade. An empty object is
   *  "nothing to calibrate from", which the strip must say out loud — never a flat line. */
  calibration: Record<string, CalibrationBucket>
  /** The threshold `count_honest` was computed against, forwarded so the caveat can name it. */
  calibration_min_n: number
  statuses: string[]; domains: string[]; grades: string[]
}

/** What `notify()` does with a digest's notice: it pings (`immediate`), lands in the bell without
 *  a sound or a push (`badge`), waits for the notification digest (`digest`), or reaches nothing —
 *  your rule says `never`, quiet hours kept a ping from ringing (`suppressed`), or mute or the
 *  minimum severity dropped it (`dropped`). */
export type TriageNoticeOutcome = 'immediate' | 'badge' | 'digest' | 'never' | 'suppressed' | 'dropped'

export type TriageDigestNotice =
  | { known: false }
  | {
      known: true
      mute_all: boolean
      min_severity: string
      quiet_hours: { enabled: boolean; start: string; end: string }
      /** The name Settings › Notifications shows for the rule it read. */
      rule: string
      /** For THIS digest (your conditions match its text), inside the quiet-hours window and
       *  outside it; the same when there is no window. */
      inside: TriageNoticeOutcome
      outside: TriageNoticeOutcome
    }

export interface TriageDigestView {
  state: TriageDigestState
  enabled: boolean
  installed: boolean
  error: string
  workflow?: string
  node_id?: string
  schedule?: TriageSchedule | null
  /** True when the config switch and the schedule's own flag disagree. Reported, not silently
   *  repaired on a read: two switches that diverged is something the user should see. */
  schedule_drift?: boolean
  run_id?: string
  status?: string
  finished_at?: string
  permalink?: string
  window_start?: string
  title?: string
  body?: string
  /** 🔴 "handed to the notification gate", NOT "the user saw it". `DashboardState.notify`
   *  returns nothing, so the run cannot know whether quiet hours held the digest back — measured
   *  by driving one inside a quiet window: the run said delivered while the notification list did
   *  not grow. Never render this as "delivered". */
  handed_to_notify?: boolean
  /** What your own settings make of the digest's notice, so an absent notification can be
   *  EXPLAINED rather than read as a broken notification system. `known: false` = the settings
   *  could not be read, which is not the same as "quiet hours are off". */
  notice?: TriageDigestNotice
  collected?: number
  lanes?: Record<string, number>
  dropped?: number
  /** False = the auto-execution stage did not run at all. NOT the same as "it ran and did
   *  nothing", which is `true` with an empty `auto_done` — the card must say different things. */
  auto_stage_ran?: boolean
  auto_done?: TriageAutoDone[]
  /** What waits on you: this digest's own proposals, then what it carried from an earlier one. */
  pending?: TriagePending[]
  /** What it did not carry because it waited too long; named so it does not simply vanish. */
  no_longer_offered?: TriageNoLongerOffered[]
  /** How long a proposal you have not answered comes back for, in the server's words. */
  carry_rule?: string
  /** How many items the digest numbers, a carried proposal's among them. `collected` counts only
   *  what this window collected. */
  numbered?: number
  /** The runs that ended in the window — the body's "What your machine did". With `pending`,
   *  `auto_done` and `waiting`, every item the gate kept, each once. */
  ran?: TriageRanRow[]
  /** What else the gate kept that no proposal is about — the body's "Also waiting". */
  waiting?: TriageItemRow[]
  /** Why nothing (or nothing more) ran on its own, when the stage stopped as a whole: incident
   *  mode, the approval ceiling, or the spend floor. Empty otherwise. The digest's text says it too. */
  auto_stopped?: string
  degraded?: boolean
  /** The run's own ledger rows ("In the run journal"): what landed, failed, was stopped or was
   *  answered. Never rendered as "what your machine did", since failures are in it. */
  journal?: TriageLedgerRow[]
  /** False = rows that should exist were NOT written. Never "there were none". */
  ledger_complete?: boolean
  ledger_rows?: number
}

/** The reply outcome, and note what is NOT here: `expired`. A stale digest is refused with a **409**
 *  carrying `error.code: "triage_digest_expired"`, so it REJECTS through `ApiError` (status 409)
 *  rather than resolving — a resolved `outcome: 'expired'` is a shape the api layer cannot produce,
 *  and a handler written for it would be dead code. */
export interface TriageReplyResult {
  ok: boolean
  outcome: 'acted' | 'help'
  /** Why the grammar refused, when it did. A help line, never an interpretation. */
  help_reason?: string
  help?: string
  results?: Array<{
    ordinal: string; outcome: 'acted' | 'already' | 'unknown'; verb?: string
    executed?: boolean; detail?: string; rule?: string; rule_error?: string
    /** A "yes" whose action did not happen, said as the card says it ("Not done: …"). */
    not_done?: string
    /** False = the answer was not durably recorded, so the next tap would act again. */
    recorded?: boolean
  }>
}

/** One taught approval rule, as `GET /api/memory/approval-rules` returns it.
 *  `send_capable` is the graduation toggle: OFF, an approved `reply_draft` still only ever
 *  drafts (the `inbox-op` provider has no send path at all), so the toggle is a statement of
 *  intent that a send-capable provider would honour — not a switch that starts sending. */
export interface ApprovalRuleRow {
  key: string; pattern: string; verdict: 'approve' | 'deny' | 'suppressed'; scope: string
  hit_count?: number; expires_at?: string | null; send_capable?: boolean
  created_from_digest?: string | null; specificity?: number
  created_at?: string | null; updated_at?: string | null
  suppressed_until?: string | null; suppression_rung?: number
}

/** Per-arm volunteered-vs-used precision for the push reflex.
 *  `used` = the record's recall count rose after it
 *  was volunteered, so precision is measured rather than asserted. */
export interface VolunteerArmStat { n: number; used: number; precision: number }
export interface VolunteerStats {
  arms: Record<string, VolunteerArmStat>
  overall: VolunteerArmStat
  enabled: boolean
  min_confidence: number
}
/** A folder's memory as the vault projects it: a vault of its own inside the vault (`path`). */
export interface MemoryVaultFolder { id: string; folder: string; gone: boolean; path: string; files: number }
export interface MemoryVaultStatus { enabled: boolean; mode: MemoryVaultMode; path: string; files: number; exists: boolean; folders?: MemoryVaultFolder[] }
export interface MemoryVaultSyncResult { records: number; files: number; written: number; pruned: number; path: string; mode: MemoryVaultMode; absorbed: number; rejected: number; conflicts: number; seeded: number
  /** The files dropped in the vault's `raw/` folder the sync took into Knowledge, those it refused (each a
   *  failed Knowledge item saying why), and those it left in `raw/` because they are still being written (the
   *  next sync takes them whole). The vault's own sync only: a folder's memory's vault has no `raw/`. */
  raw_ingested?: number; raw_refused?: number; raw_waiting?: number
  /** Each folder's own memory's vault, by its memory's id (`MemoryPartition.id`): its own sync's numbers. */
  folders?: Record<string, MemoryVaultSyncResult> }
export interface DailyDigest { day: string; text: string; created_at: string }
export interface MemoryStats {
  semantic_active: number; semantic_deleted: number; episodic_active: number; episodic_deleted: number
  /** `embedded_count` — memories the model bound now embedded, so searchable by meaning;
   *  `embedded_stale` — ones another model embedded, and `unembedded` — ones no model embedded,
   *  both read by keyword until the re-index. `read_by_keyword` is their sum and
   *  `read_by_keyword_note` the server's sentence about it (`""` at 0), the recall disclosure's
   *  own words. With no model bound (`embedding_provider: 'none'`), every memory holding a vector,
   *  and none waiting. */
  events_count: number; embedded_count: number; embedded_stale: number; unembedded: number
  read_by_keyword: number; read_by_keyword_note: string
  embedding_provider?: string; has_legacy_memory?: boolean; migrated?: boolean
}
// A semantic memory entry. `value_json` is a JSON-encoded value (often double-
// encoded) — parse defensively for display.
export interface SemanticEntry { key: string; value_json?: string; created_at?: string; updated_at?: string; confidence?: number; source?: string; scope?: string; scope_ref?: string; tier?: string; recall_count?: number; contributor?: string; is_mine?: boolean }
export interface EpisodicEntry { id: string; text: string; tags?: string; conversation_id?: string; importance?: number; created_at?: string }
// One row of the memory audit trail.
export interface MemoryEvent {
  id: number; event_type: string; memory_type: string; memory_key?: string
  old_value?: string; new_value?: string; source?: string; created_at?: string
  undone_at?: string | null
}
export interface MemoryContextPreview {
  semantic_context: string
  episodic_context: string
  ranking: RecallRanking
}
// Memory health lint: auto-fixed counts + per-flag advisories (near-dup / stale / orphan / contradiction).
export interface MemoryLintFlag { check: string; key: string; detail: string }
export interface MemoryLint { auto_fixed: Record<string, number>; flags: MemoryLintFlag[]; flag_count: number }
// Entity graph. The type set is closed server-side.
export type MemoryEntityType = 'person' | 'project' | 'tool' | 'org' | 'topic' | 'place'
export interface MemoryEntity {
  id: string
  name: string
  entity_type: MemoryEntityType
  aliases: string[]
  source: string
  inbound_count: number
  last_linked_at?: string | null
}
export interface MemoryLink {
  id: number
  from_kind: string
  from_ref: string
  to_entity: string | null
  to_ref: string | null
  link_type: string
  provenance: string
  confidence: number
  context: string | null
  created_at: string
}
export interface MemoryGraphSummary {
  entities: number
  links: number
  linked_records: number
  proposals: number
  semantic_orphans: number
  episodic_orphans: number
  phantom_entities: number
}
export interface MemoryEntitiesResponse {
  entities: MemoryEntity[]
  summary: MemoryGraphSummary | Record<string, never>
  enabled: boolean
  ranking: RecallRanking
}
export interface MemoryGraphRebuild {
  ok: boolean
  seeded: { from_facts: number; from_knowledge: number }
  records_processed: number
  links_created: number
  before: MemoryGraphSummary
  after: MemoryGraphSummary
}
// Memory observability: live counts, injection-rejection reasons, and the injected-context preview.
export interface MemoryObservability {
  stats: Record<string, number>
  rejections: Record<string, number>
  context_preview: { semantic_chars: number; episodic_chars: number; lessons_chars: number; total_chars: number; semantic_preview?: string; episodic_preview?: string; lessons_preview?: string }
}
// A learned "lesson" rule (from the after-turn review or manual add).
//
// `standing` is the injection gate: `injected` is in the prompt right now,
// `retained` is stored and still gathering evidence but deliberately kept OUT of it —
// a declared state, not a deletion. `confidence` is DERIVED from the evidence counters
// beside it (never assigned), and `confidence_reason` is the server's sentence for why
// this lesson stands where it does; the frontend must not recompose that reasoning, or
// the studio and the gate would eventually disagree.
export type LessonStanding = 'injected' | 'retained'
export interface Lesson {
  rule: string; ts?: string
  standing?: LessonStanding; confidence?: number; confidence_reason?: string
  observations?: number; contradictions?: number; reversals?: number
  /** The memory the lesson is in: `partition` "" for every chat's, else a folder's, `folder`
   *  written from `~`, and `folder_gone` when that folder is not there any more. */
  partition?: string; folder?: string; folder_gone?: boolean
}
/** One memory they have, as `GET /api/memory/partitions` lists it: the memory every chat outside a
 *  folder of its own shares (`global`), or a folder's own, named by the folder (`folder`, written
 *  from `~`; "" when no record names it). `gone` says the folder is not there any more, so nothing
 *  reads this memory now. `projects` are the projects whose memory it is; `semantic` and
 *  `episodic` count what it holds. */
export interface MemoryPartition {
  id: string; global: boolean; folder: string; path: string; gone: boolean
  projects: { id: string; name: string }[]
  semantic: number; episodic: number
}
/** A markdown memory document, read and saved whole as the file it is kept in: the preferences, the
 *  projects, or one day of the daily history (`history/<YYYY-MM-DD>`). The history has no document
 *  of several days: each day is its own file, so a save of one day changes no other. */
export type MemoryDoc = 'preferences' | 'projects' | `history/${string}`
/** The days of the daily history, as `GET /api/memory/history` lists them: newest first, each with
 *  how many entries its file holds, and today among them whether or not anything is recorded for
 *  it yet. `today` is the gateway's date, which names the day its entries are written to. */
export interface MemoryHistoryDays { today: string; days: { date: string; entries: number }[] }
// The auto-linked memory graph: fact nodes (grouped by key namespace) + relations.
// `ref` is a stable un-hashed handle onto the source memory (`sem:<key>`, `lesson:<rule>`,
// …) — the Memory Studio maps a selected list entry to its node by ref, not by re-hashing.
export interface MemoryGraphNode { id: string; label: string; group?: string; title?: string; ref?: string }
export interface MemoryGraphEdge { from: string; to: string }
export interface MemoryGraphData { nodes: MemoryGraphNode[]; edges: MemoryGraphEdge[] }
// The ENTITY topology — distinct from MemoryGraphData, which is
// the record-level visualization. `community` is the Louvain partition the topology block also
// describes, so colouring by it cannot disagree with what the model is told.
export interface MemoryEntityNode {
  id: string
  name: string
  entity_type: MemoryEntityType
  aliases: string[]
  community: number | null
  inbound_count: number
}
/** An edge exists when at least one record links both entities; `records` is how many do.
 *  `confidence` is that best-supporting record's weaker leg — see `MemoryGraphStore.entity_graph`. */
export interface MemoryEntityEdge {
  from: string
  to: string
  records: number
  link_types: string[]
  provenances: string[]
  confidence: number
}
/** HOW a memory recall actually ranked — served by every recall-ish endpoint, composed
 *  by ONE backend owner (`personalclaw/memory_ranking.py`). `summary` is a whole sentence
 *  to render verbatim; never re-word it client-side, or the panels drift apart again.
 *  `mode` is the closed vocabulary to branch on (`semantic` | `keyword` | `unranked`). */
export interface RecallRanking {
  vector: boolean
  full_text_search: boolean
  entity_graph: boolean
  mode: 'semantic' | 'keyword' | 'unranked'
  degraded: boolean
  label: string
  summary: string
}
export interface MemoryEntityGraph {
  nodes: MemoryEntityNode[]
  edges: MemoryEntityEdge[]
  enabled: boolean
  ranking: RecallRanking
}
/** A record's outbound entity link. `entity_name` is resolved server-side — a row holding
 *  only `ent_9f2c` names nothing, and the name IS the evidence tag the inspect view shows. */
export interface MemoryRecordLink extends MemoryLink { entity_name: string }
/** A recurring unknown name awaiting an accept/reject decision (the notability gate). */
export interface MemoryEntityProposal {
  name: string
  mention_count: number
  first_seen_at: string
  last_seen_at: string
  refs?: string
}
// Memory slots — the bounded registers injected every session. A built-in with
// `materialized: false` has no row yet (slots are created lazily); the editor still lists it so
// the first line can be written. `cap_chars` is fixed in code per slot; `block_limit` (the
// whole block's budget) is the one configurable number.
export interface MemorySlotLine {
  text: string
  added_at: string
  tombstoned: boolean
  tombstoned_by: string
  reinforcements: number
}
export interface MemorySlot {
  name: string
  title: string
  description: string
  cap_chars: number
  scope: string
  builtin: boolean
  materialized: boolean
  live_chars: number
  live_count: number
  lines: MemorySlotLine[]
}
export interface MemorySlotsResponse { slots: MemorySlot[]; block_limit: number }
/** A learned preference facet, WITH its key — the identity report's facet rows drop it, so
 *  this is the only shape that can be addressed by a pin or a forget.
 *
 *  `stability` is the DECAYED value the profile block actually trusts; `stored_stability` is
 *  the score on disk, so a reader can see the decay rather than infer it. `forgotten` rows are
 *  still listed (flagged) because the list is the only place a retirement is visible at all —
 *  forgetting is final, so it is never undone from here. */
export interface MemoryFacet {
  key: string
  cls: string
  text: string
  cue: string
  stability: number
  stored_stability: number
  state: string
  updated_at: string
  pinned: boolean
  forgotten: boolean
}
/** An append's outcome. `ok: false` with a `proposal` is the cap rejection — nothing was
 *  written, and `proposal.drop_candidates` is what would have to go for it to fit. */
export interface MemorySlotAppendResult {
  ok: boolean
  lines?: MemorySlotLine[]
  error?: string
  proposal?: MemorySlotTrimProposal
}
/** What an over-cap append would cost — the 409 body, so the human picks what to drop. */
export interface MemorySlotTrimProposal {
  slot: string
  cap_chars: number
  current_chars: number
  incoming_chars: number
  over_by: number
  drop_candidates: string[]
  message: string
}
export interface SecurityStats {
  denied_commands: number; suspicious_patterns: number; tool_schemas: number; redaction_paths: number
  /** Whether Max memory and Max processes contain an agent child on the GATEWAY's host, with the
   *  sentence that says so when they don't (`sandbox.child_ceilings_note`: on macOS they never do).
   *  Absent from a response cached before the field existed. */
  child_ceilings?: { contained: boolean; note: string }
}
/** The packaged baseline's identity, as served by /api/security/denied-commands.
 *  `verified` is whether the file on disk still matches the fingerprint captured at
 *  import — it is an anti-drift check, NOT a claim that the baseline cannot be changed
 *  by whoever owns the machine. See docs/security/threat-model.md. */
export interface DenylistBaseline {
  version: number
  sha256: string
  /** Patterns actually enforced — unchanged by a diverged file, which is refused. */
  count: number
  verified: boolean
  /** Why `verified` is false; empty when it is true. */
  detail: string
}
export interface DeniedCommands {
  builtin: string[]
  user: string[]
  baseline: DenylistBaseline
  /** User patterns that genuinely widen the set — duplicates of a built-in are deduped
   *  server-side and do NOT count, so this can be lower than `user.length`. */
  user_additions: number
}
export interface EgressPolicyConfig { allow_hosts: string[]; deny_hosts: string[]; allow_private: boolean }
/** One place outside the PersonalClaw home the owner can let it READ (`personalclaw/outside_home.py`):
 *  the skills folder other AI tools share, the machine-wide Hugging Face folder, a subscription
 *  provider's sign-in. Off until allowed; `paths` is where it is on this machine. */
export interface OutsideHomePlace { id: string; label: string; paths: string[]; detail: string; allowed: boolean }
/** `allowed` is the whole saved list, which can name a place no longer offered — so a switch writes
 *  its one place (`setOutsideHomePlace`), never this list. */
export interface OutsideHomeState { places: OutsideHomePlace[]; allowed: string[] }
/** Where this instance's credentials live, and whether the move is reversible.
 *
 *  `backend` is the RESOLVED outcome; `requested` is the intent. `blocked` is the mismatch
 *  named once on the server — a box that asked for a keychain it does not have must not
 *  render as ready to migrate, and deriving that in TypeScript is how the two surfaces
 *  disagree. **No field here ever carries a secret value** — `pending_keys` is names only. */
export interface CredentialStoreState {
  migration: string
  backend: 'keychain' | 'dotenv'
  requested: 'keychain' | 'dotenv'
  blocked: boolean
  /** Why no OS keychain answers here, or '' when one does: this install has no keychain support,
   *  or no secret service answers (a container has none). The keychain switch is unavailable then. */
  keychain_missing: '' | 'not_installed' | 'no_service'
  pending_keys: string[]
  pending: number
  keychain_keys: number
  rollback_available: boolean
  snapshot_name: string
  verified: boolean
  verification: { checked: number; missing: string[]; still_in_dotenv: string[] }
}
export interface CredentialMoveResult extends CredentialStoreState {
  ok: boolean
  reason: string
  moved: string[]
  already: string[]
  failed: string[]
}
/** One thing that references a secret, derived from the specs that exist. */
export interface SecretConsumerWire {
  kind: 'workflow' | 'trigger'
  id: string
  label: string
}
/** One secrets-vault row.
 *
 *  🔴 **THERE IS NO VALUE FIELD, AND THERE MUST NEVER BE ONE.** The backend's
 *  `SecretPresence` has no value field either — presence-only is a type on both sides, not a
 *  redaction step, so adding `value?: string` here would be declaring a field the server
 *  cannot send and inviting a future handler to make it sendable.
 *
 *  `scope` is the three-way trust story, and the panel MUST render the three differently:
 *  `global` and `project` values live in the credential store; a `host` value lives in the
 *  gateway's own environment, so the vault can neither rotate nor remove it. */
export interface SecretPresenceWire {
  name: string
  scope: 'global' | 'project' | 'host'
  project_id: string
  present: true
  inherited_from_host: boolean
  consumers: SecretConsumerWire[]
  /** The secret is shorter than the 8 characters a secret now needs, saved before that floor: the
   *  row is marked with Replace, and nothing deletes it. Told from its length alone. */
  too_short: boolean
}
export interface SecretsVaultState {
  secrets: SecretPresenceWire[]
  counts: { total: number; global: number; project: number; host: number }
  /** The server-composed "what to do next" sentence for an empty vault; '' when non-empty.
   *  Server-composed on purpose — the CLI and the dashboard must say the same thing. */
  empty_hint: string
  /** Where this home keeps its secrets. */
  store: SecretStoreWire
}
/** The active backend, and this home's own namespace in the OS keychain: `keychain_scope` is ''
 *  when no keychain answers, else whose the namespace is; `keychain_namespace` is the service name
 *  its items are filed under, '' while the home has none to use. */
export interface SecretStoreWire {
  backend: 'keychain' | 'dotenv'
  keychain_namespace: string
  keychain_scope: '' | 'default' | 'own' | 'unnamed' | 'unreadable'
}
export interface SecretWriteResult {
  secret: SecretPresenceWire | Record<string, never>
  secrets: SecretPresenceWire[]
}
export interface SecretDeleteResult {
  deleted: string
  project_id: string
  secrets: SecretPresenceWire[]
}
// User-teachable tool-output projection rule (TokenJuice): output matching
// match_regex is projected with `strategy` (a builtin content type).
export type ProjectionStrategy = 'log' | 'diff' | 'json' | 'test' | 'csv' | 'code'
export interface ProjectionRule {
  name: string
  match_regex: string
  strategy: ProjectionStrategy
  /** Rule ops v2 — optional declarative line operations (0/empty = off). */
  head?: number
  tail?: number
  keep?: string
  skip?: string
  count?: string
}
// Feedback signal — the closed judgment-target vocabulary + producer meta.
export type FeedbackTargetKind =
  | 'inbox_classification' | 'inbox_draft' | 'inbox_digest'
  | 'loop_finding' | 'routing_suggestion' | 'proposal_content' | 'app_judgment'
  | 'synthesized_skill'
export interface FeedbackProducer { producer_kind: string; producer_id: string }
export interface FeedbackRecordBody {
  target_kind: FeedbackTargetKind
  target_id: string
  verdict: 'up' | 'down'
  reason?: string
  snapshot?: Record<string, unknown>
  producer_kind?: string
  producer_id?: string
}
export interface FeedbackProducerRow {
  producer_kind: string
  producer_id: string
  ups: number
  downs: number
  n: number
  accuracy?: number
  /** Below the retire threshold AND of a kind whose output is actually withheld
   *  (`feedback.ENFORCED_SUPPRESSION_KINDS` — today only `skill_synthesis`). */
  suppressed?: boolean
  /** Below the retire threshold but of a kind with NO surfacing gate: the producer keeps
   *  surfacing and gets the retire proposal only. Reporting these as `suppressed` told the
   *  user five of six producer kinds had "stopped surfacing" when they had not. */
  proposal_only?: boolean
  collecting?: boolean
}
export interface FeedbackProducersResponse {
  producers: FeedbackProducerRow[]
  min_n: number
  window_days: number
}
// Investigate Anywhere: the origin chip fields the session detail carries.
export interface InvestigateOrigin { kind: string; title: string; back_link: string }

export interface ToolsSavings {
  saved_chars: number
  saved_tokens_estimated: number
  estimated: boolean
  projection_count: number
  top_compressor: string | null
  by_compressor: Record<string, number>
  rows: unknown[]
}

/** Tool GROUPS — the provider-grain partition of the tool
 *  surface. Activation is per-session runtime state (the agent drives it via
 *  reset_tools); what's configurable is `enabled` + the per-surface defaults. */
export interface ToolGroupInfo {
  name: string
  display: string
  alwaysOn: boolean
  toolCount: number
  tools: string[]
  capability: string
  /** False when the group's declared capability doesn't resolve — its tools are
   *  hidden entirely rather than offered in a state where they'd fail. */
  offerable: boolean
  instructions: string
}

export interface ToolGroupsData {
  enabled: boolean
  groups: ToolGroupInfo[]
  /** surface → group names that start ACTIVE. An empty array means "all groups". */
  surfaceDefaults: Record<string, string[]>
}

/** Process-lifetime runtime counters (`/api/system`.stats, `/api/status`.stats) — the Stats
 *  singleton's snapshot, reset on gateway restart. Every field here has a writer on a real
 *  runtime path AND a reader in UsagePanel; the six message/tool-approval counters and `timeouts`
 *  that used to be declared here had neither and were removed from the backend. */
export interface SystemAgentStats {
  sessions_created: number; sessions_cleaned: number
  subagents_spawned: number; subagents_completed: number; subagents_failed: number
  input_tokens: number; output_tokens: number
  cache_creation_tokens: number; cache_read_tokens: number
  total_turns: number; total_duration_ms: number
}
export interface SystemInfo {
  hostname: string; version?: string; os: string; platform: string; python: string; arch: string; pid: number; cpu_count: number; cwd: string
  // The host readings below are OPTIONAL because the gateway leaves out one its probe could not
  // take (a `vm_stat` or `ps` that timed out under load), so a poll can lack them. Format them
  // through `lib/readings`, which prints the placeholder for a missing one.
  mem_total_gb?: number; proc_mem_mb: number; mem_free_gb?: number; mem_used_gb?: number
  load_1m?: number; load_5m?: number; load_15m?: number; cpu_pct?: number; proc_cpu_pct?: number; ip?: string
  disk_total_gb?: number; disk_free_gb?: number
  gpu_present?: boolean; gpu_vendor?: string; gpu_model?: string
  net_rx_kbs?: number; net_tx_kbs?: number
  thread_count?: number; child_processes?: number; mcp_total?: number
  mcp_processes?: { sandbox: number; agent_cli: number; mcp_server: number }
  stats?: SystemAgentStats
  // NOTE: backend also returns ollama_* fields — intentionally NOT typed/surfaced
  // here (vendor leakage).
}
export interface AuthStatus { mode: string; bind_host: string; valid: boolean; minutes_remaining?: number }

// A pending tool approval — ONE registry entry (state._pending_approvals) that every surface
// reads: GET /api/approvals and the `approval` WS event carry the SAME shape, for a chat's
// approval and a background one alike. Home's count and To triage, the phone companion and the
// Inbox row all describe this entry; `POST /api/approvals/{id}/{action}` answers it.
/** Whether something waiting on you may interrupt you now, decided once by the gateway from mute,
 *  quiet hours and its kind's notification rule (`waiting.INTERRUPTS`): `deliver` it may (a toast,
 *  a cue, a ping); `quiet` and `hush` not now; `drop` not at all. It decides what interrupts, never
 *  what is listed or counted. */
export type Interrupt = 'deliver' | 'quiet' | 'hush' | 'drop'

export interface PendingApproval {
  /** The REGISTRY id — unique across every chat, and what `resolveApproval` takes. */
  id: string
  /** How the waiter addresses the call: equal to `id` for a background origin; for a chat, the
   *  chat's own id, which its card posts to `/api/chat/sessions/{session}/approve`. */
  request_id: string
  source: string; tool: string
  tool_input?: unknown; tool_purpose?: string
  session: string; ts: number
  /** Where it is answered, read by the gateway from `session` (`approval_place.place_of`), so no
   *  surface reads the key's shape: the work its session runs (`chat:<key>`, `loop:<id>` for a
   *  loop's workers and its planner, `workflow:<run>` for a run's steps, "" for work no page
   *  answers), the run's step, and the room a member asks in. Read through `approvalDestination`. */
  work?: string; step?: string; room?: string
  /** The chat's name, when it has one ("" until it is titled, and for a background origin). */
  session_title: string
  /** Which agent is asking — a chat names it; "" for a background origin. */
  agent: string
  /** The effective risk the chat card shows; "" when the origin did not resolve one. Decode it
   *  with `approvalRiskOf`. */
  risk: string
  // Whether this call is established as a read (`task_modes.reads_only`), #2821: its tool
  // declares it only reads, or its command screened read-only. The surfaces describe a call
  // from `blast_radius`, whose `readOnly` is the same claim.
  is_read_only?: boolean
  /** What the call can touch, composed by the backend from the same reading as `risk`
   *  (`approval_brief.call_blast_radius`). Decode it with `blastRadiusOf`. */
  blast_radius?: unknown
  grant_agent: string
  /** Why it is asked though a standing grant answers any other call: it reaches a host off the
   *  allowed hosts, or deletes the home folder, the filesystem root or the working folder
   *  (`run_bounds.ask_note`); "" for every other call. */
  reach?: string
  /** What a Deny does when it does more than decline the call — an agent CLI that can refuse it
   *  only by ending its turn (`turn_endings.deny_effect`) — said on the card before it is pressed;
   *  "" or absent when a Deny declines the call and the agent goes on. */
  deny_effect?: string
  /** Who asked for the work the call is made in when it was not you, and why none of your
   *  standing grants answers it (`approval_grants.asked_for_line`): the card shows it and
   *  answers this call alone. "" or absent for your own work. */
  asked_for?: string
  /** Which second confirmation an Approve asks before the call runs (`approval_confirms.CONFIRMS`:
   *  `deletes`, `outside_workspace`, `sends`, `spends`, `undeclared`), worked out once where the
   *  approval was recorded. Decode it with `confirmsOf`: a row without it fails closed. */
  confirms?: unknown
  /** What an ask for a project's secret file asks to do with it, `read` or `write`
   *  (`secret_file_grants`), "" for every other call: only Allow for this session and Deny
   *  answer it, and only here. Decode it with `secretFileOf`. */
  secret_file?: string
  /** The store id of the trigger whose run asked (its action's agent), "" for anything else. */
  trigger?: string
  /** That trigger's name, "" when it has none or is gone. */
  trigger_name?: string
  /** Whether it may interrupt you now, decided once by the gateway when it was asked
   *  (`waiting.interrupt_for`): the toast and the cue follow it. Absent from an older gateway,
   *  which read as `deliver`. */
  interrupt?: Interrupt
  /** Where the call came from, in the words every surface names it by
   *  (`approval_source.approval_source_label`): `chat “Trip planning”`, `loop “Fix the README”`,
   *  `workflow “deep-research” · step “sweep”`, `trigger “Friday digest”`,
   *  `room “Is the demo worth it?” · member “talk-editor”`. A card away from that work says
   *  "From <this>", and a channel's prompt is tagged with it. */
  source_label: string
  /** Who asked, as `kind:name` (`agent:dashboard:…`, `app:…`, `run:…`, `trigger:…`). Only you
   *  answer an approval, and never the party that asked it (`approval_answer`). */
  asked_by?: string
}

// GET /api/push — what a browser needs to subscribe, plus what already has.
// `vapid_public_key` is the PUBLIC half only, and it is empty unless the backend is
// `webpush`: the field exists to be handed to `pushManager.subscribe`, so publishing it
// under an ntfy backend would advertise a capability that cannot be used.
export interface PushStatus {
  backend: 'webpush' | 'ntfy' | 'relay' | 'none'
  vapid_public_key: string
  vapid_ready: boolean
  ntfy_configured: boolean
  /** Is a push-relay URL configured, and which device ids hold a relay token.
   *  The store app registers its vendor push token per device id, exactly as webpush
   *  subscriptions are held per browser profile in `devices`. */
  relay_configured: boolean
  relay_devices: string[]
  /** Does the `approval/requested` rule route to the `push` target? The transport and
   *  the routing are two decisions, and a subscribed device with approvals unrouted is
   *  silent for a reason the user cannot otherwise see. */
  approval_targeted: boolean
  devices: string[]
  subscribed: number
}

// GET /api/status — the live status snapshot (uptime, version, capability counts,
// update-availability, YOLO). Exactly the fields status_snapshot() + api_status
// return; model/tool/app/skill counts are NOT here (the System Health widget
// sources those from their own endpoints).
export interface DashboardStatus {
  uptime: string; uptime_secs?: number; start_time?: number
  /** Every trigger the Triggers page lists — schedules + store-only kinds + lifecycle
   *  hooks + data-event triggers. The SystemHealth rail's "triggers" metric reads this so
   *  it agrees with that page; the narrower schedule-store count rides the `cron` block. */
  sessions?: number; messages?: number; triggers?: number; lessons?: number; subagents?: number
  update_available?: boolean; version?: string; platform?: string
  /** Non-null while a self-update pipeline is in flight (step: pulling/installing/
   *  building/restarting/error/failed) — lets a freshly-loaded page pick up an
   *  update already in progress. */
  update_progress?: { step: string; detail?: string } | null
  yolo?: boolean; yolo_expires_in?: number
  /** On until you turn it off: `agent.yolo` is set (Settings › Agent defaults › YOLO mode). */
  yolo_lasting?: boolean
  os_type?: string; arch?: string; cpu_count?: number; mem_total_gb?: number
  stats?: SystemAgentStats
}

/** Whether a provider app can run on THIS machine, measured by the gateway in a child process
 *  (`providers/availability.py`) and never on the request. `checking` = not measured yet (the
 *  list answers at once rather than waiting); `unknown` = the check itself failed or did not
 *  finish, which is not the app's "no" (`unavailable`). `checkedAt` is epoch seconds. */
export interface ProviderAvailability {
  state: 'checking' | 'available' | 'unavailable' | 'unknown'
  reason: string
  checkedAt: number | null
}
/** A model-provider instance's connection, MEASURED by its connection test
 *  (`providers/connection.py`) — never inferred from whether a key is present. `checking` =
 *  its first background test has not landed; `untestable` = its type has no test.
 *  `rejected_credential` = the endpoint answered and refused the key (HTTP 401/403). */
export interface ModelConnection {
  state: 'checking' | 'connected' | 'failed' | 'untestable'
  detail: string
  rejected_credential: boolean
  checked_at: number | null
}
/** The connection of the instance chat is bound to (`provider`), as last measured. */
export interface ChatProviderConnection extends ModelConnection { provider: string }
export interface SettingsProvider {
  name: string; displayName?: string; description?: string; version?: string; author?: string
  /** The capability this row is (#3841): an app with two providers has two rows, told apart by
   *  `id` (within the app) and `key` (`<app>/<id>`), each with its own `label`. */
  id: string; key?: string; label?: string
  enabled: boolean; error?: string
  /** Absent only from a gateway that predates the availability board — read as available. */
  availability?: ProviderAvailability
  // managed = a lifecycle app provider (installByDefault: install/uninstall is its
  // on/off). false = an always-on native built-in (mandatory, no toggle).
  managed?: boolean
  /** `execution: 'sidecar'` runs its engine in a child process with a Python environment of its
   *  own, which the card offers to install (Install engine). */
  provider?: { type?: string; description?: string; entity?: string; capabilities?: string[]; multiInstance?: boolean; hasConfigSchema?: boolean; execution?: string }
  tags?: string[]
}
// Agent runtime readiness — native + each acp:<cli>. `extension` keys it onto
// the matching SettingsProvider card so we render ONE merged agent section.
export interface AgentRuntime {
  name: string; provider_id: string; type: string; extension: string | null
  ready: boolean; state: string; detail: string; login_command: string[] | null
  /** When the user's last Test of it ran (ISO-8601), or `null` when nobody has tested it. */
  tested_at: string | null
  /** Set when its ACP adapter is not installed (it runs through npx) and enabling its app again
   *  installs it — the card's Retry. `error`/`at` say why the last install failed, or are `null`
   *  when none is on record. Nothing tries until then. `null` when there is nothing to install. */
  adapter_install?: { error: string | null; at: string | null } | null
}
// One BYO-runner catalog row. `health` is MEASURED
// evidence or `null` for "never probed" — and inside it, `version`/`latency_ms` are
// `null` when that particular value was not measured. The UI must render those as
// unknown; substituting a 0 or a dash-that-looks-like-a-reading is a fabrication.
// `error` is the probe's OWN text and is surfaced verbatim, never summarized.
export interface RunnerHealth {
  ok: boolean; probe: string; checked_at: string
  version: string | null; latency_ms: number | null; error: string | null
  resolved_command: string[]
}
export interface RunnerCapabilities {
  source: string; recorded_at: string
  models: string[]; permission_modes: string[]; efforts: string[]
}
export interface RunnerRow {
  id: string; display_name: string; runtime_id: string; source: string
  dialect: string; bin_names: string[]
  /** What a Check runs after the CLI is resolved: `<bin> <version_args>`. */
  version_args: string[]
  /** Whether an installed agent app (or a provider entry of yours) set this runner up here —
   *  only then is a Check offered, and only then does the server run it. */
  set_up: boolean
  /** Whether your definition of it waits for your Allow on this machine: it came from another
   *  machine, or changed since you allowed it. Nothing runs its CLI until then, a Check included.
   *  `allow_revision` is what Allow names (`''` when it does not wait), so a yes is never to a
   *  definition that changed after this row was read. */
  waiting: boolean
  allow_revision: string
  health: RunnerHealth | null
  // Whether `health` is still current per `agent.runner_health_check_secs`. `null` is
  // unknown (never probed, or a timestamp the backend could not parse) — distinct from
  // `false`, which is a positive statement that the reading is fresh.
  health_stale: boolean | null
  capabilities: RunnerCapabilities | null
  adapter: { npm_pkg: string; pinned: boolean; state: string; verified: boolean; detail: string }
  // Who is holding this runner right now, or `null` for free. Already
  // expiry-filtered server-side: a holder that went quiet past
  // `agent.runner_idle_release_secs` arrives as `null`, so the UI never has to decide
  // whether a stale lease still counts.
  lease: RunnerLease | null
}
export interface RunnerLease {
  holder: string; taken_at: number; expires_at: number; renewals: number
  age_secs: number; expires_in_secs: number
}
// JSON-Schema (Draft-07 + x-meta) describing one provider's user-config fields.
export interface ProviderSchemaProp {
  // A field that may also be null names both types (`["string", "null"]`).
  type?: string | string[]; default?: unknown; enum?: string[]; minimum?: number; maximum?: number
  // The string constraints the backend enforces (schema_validate.ENFORCED_KEYWORDS). Carried so
  // the form can state them natively instead of letting a save be the first feedback (#491).
  minLength?: number; maxLength?: number; pattern?: string
  'x-meta'?: { label?: string; help?: string; sensitive?: boolean; placeholder?: string; tags?: string[] }
  // What a list's entries are, and a record entry's own fields — the form edits a list whose
  // schema describes its entries as a list rather than as JSON.
  items?: ProviderSchemaProp; properties?: Record<string, ProviderSchemaProp>; required?: string[]
  // An object's entries by key: what each value is, and what its keys are — the form edits an
  // object whose schema says what it holds as its fields or entries rather than as JSON.
  additionalProperties?: ProviderSchemaProp | boolean; propertyNames?: ProviderSchemaProp
}
export interface ProviderSchema { type?: string; properties?: Record<string, ProviderSchemaProp>; required?: string[] }
// One configured instance of a multiInstance=true provider (generic store —
// extensions/{name}/instances/{id}.json). Each carries its own config dict.
// `_secret_set` names the sensitive fields of THIS instance that already hold a stored
// secret. Its config arrives MASKED (write-only over the API — apps/secret_fields.py), so the
// editor blanks those inputs and says "saved — leave blank to keep" instead of offering a row
// of bullets for editing. Per-instance, not per-response: a list carries N configs, so a
// single top-level list could not say which instance a named field belongs to. `revision` is of
// that masked config — the document the editor saves whole (`updateProviderInstance`).
export interface ProviderInstance { id: string; extension_name: string; display_name: string; config: Record<string, unknown>; enabled: boolean; _secret_set?: string[]; revision: string }
/** One configured model-provider instance (`config.json` `providers[]` — the one store chat
 *  resolves). `options` are its settings with every secret MASKED; `secret_set` names the
 *  secret settings that hold a value (so the editor can say "saved — leave blank to keep"
 *  without being handed it). `stored_secrets` names the option fields (e.g. `api_key`) this
 *  instance keeps in the credential store — by name only; deleting the instance deletes them.
 *  `key_in_store` is true when it authenticates with a Settings → Secrets credential it
 *  REFERENCES, which removing the instance leaves in place. */
export interface ModelProvider {
  name: string; type: string; model?: string; capabilities: string[]
  /** The type it was created as (a branded alias survives here); `type` is the registry's. */
  declared_type?: string
  connection: ModelConnection
  options?: Record<string, unknown>
  secret_set?: string[]
  stored_secrets?: string[]
  key_in_store?: boolean
}
/** An installable model-provider type, from an installed model app's manifest.
 *  ``settingsSchema`` is JSON Schema (+ x-meta) describing the instance config
 *  form (api_key / region / endpoint enum / …). Drives the Add-instance dropdown.
 *
 *  The schema is the SAME `ProviderSchema` every other provider settings form renders, so one
 *  renderer (`ProviderConfigForm`'s `SchemaField`) draws it by declared type — a boolean as a
 *  switch, a number with its bounds — and a form saves typed values. A second, text-only field
 *  type here is how a true/false setting rendered as a text box holding "true". */
export interface ModelProviderType {
  type: string
  label: string
  app: string
  capabilities: string[]
  multiInstance: boolean
  settingsSchema: ProviderSchema
}
/** One provider option as it is SAVED: the settingsSchema's own JSON type, or `null` for an
 *  explicit "clear this stored field" (#3554). */
export type ProviderOptionValue = string | number | boolean | null | unknown[] | Record<string, unknown>
// A registered Search provider (the Search entity) + its disclosed capabilities,
// the unit you bind to a search use-case in Settings → Search.
export interface SearchCapabilitiesInfo {
  returns_content: boolean; returns_answer: boolean; returns_highlights: boolean
  supports_recency: boolean; supports_domains: boolean; supports_fetch: boolean; depths: string[]
  /** It runs with no API key at all (the keyless engine a failed search falls back to). */
  keyless?: boolean
}
/** A search provider's last MEASURED search — its Test, or a real search. `detail` is the failed
 *  search's own words (masked); `checked_at` is epoch seconds. */
export interface SearchCheck { state: 'ok' | 'failed'; detail: string; checked_at: number }
/** One registered search provider. `available` says only that it has what it needs to TRY (a key,
 *  an endpoint); whether that works is `check`, `null` until something has measured it. `app` is
 *  the installed app it came from, whose card in Settings → Providers shows the same state. */
export interface SearchProviderInfo {
  name: string; display_name: string; app: string; capabilities: SearchCapabilitiesInfo
  available: boolean; check: SearchCheck | null
}

// Per-model capability flags (mirrors local_models/provider.py CapabilityMatrix) — a
// binding UI renders these as chips instead of guessing.
export interface CapabilityMatrix {
  word_timestamps?: boolean; segment_timestamps?: boolean; speaker_labels?: boolean
  acoustic_events?: boolean; hotword_biasing?: boolean; hotword_budget?: number
  languages?: string[]; reasoning_budget_control?: boolean
}
// A model discovered from a configured backend (the unit you bind to a use-case).
// The catalog-contract fields (matrix/license/…) are optional — only local
// models loaded from a catalog.json carry them; hosted/remote models omit them.
export interface AvailableModel {
  id: string; name: string; capabilities: string[]; provider: string; provider_type: string
  size?: number; downloaded?: boolean; gated?: boolean; description?: string; size_mb?: number; source?: string
  matrix?: CapabilityMatrix | null; license?: string; non_commercial?: boolean
  runtime?: string; runtime_contract?: string; context_tokens?: number; output_tokens?: number
  io_mime?: Record<string, unknown>; status?: string; integrity?: string; config_only?: boolean
  /** The use cases (as the row's `capabilities` name them) whose Test can't run on this model,
   *  each with the gateway's sentence saying why. Absent: every Test the row offers can run. */
  untestable?: Record<string, string>
  // What a person calls a LOCAL model whose `name` is a file/binding id (`SmolLM2-135M-Instruct`
  // for `SmolLM2-135M-Instruct-Q8_0`). Empty or absent = `name` already reads as a name.
  display_name?: string
  // Gated pre-warn: only present on a GATED row, computed server-side from the HF
  // token cascade. `false` = no valid token is configured, so the UI warns BEFORE Download;
  // absent = the cascade could not answer (a network blip) and the UI simply does not pre-warn.
  token_ready?: boolean
  // ── Will it run HERE? ───────────────────────────────────────────────────────────────────
  // Only rows from a LOCAL provider carry these; a hosted/remote row carries none of them.
  // So an ABSENT `fit` is not the same as `fit: 'unknown'`: absent means "this is not a
  // local model, the question does not apply" (no chip), while 'unknown' means "it is local
  // and we could not decide" (a chip that says so). `fit_reason` is the sentence the backend
  // composed and the ONLY accessible name for the verdict — a colour is not a state.
  // 🪤 `quoted_size_mb` IS NOT THE VERDICT'S BASIS. It is the family's MEDIAN variant, while the
  // verdict is judged against this row's OWN `size_mb` (falling back to the quote only for a row
  // that publishes no size). Judging every row by the median made a 16 GB variant read yellow on
  // an 8 GB machine — exactly the promised-fit-that-OOMs this feature exists to prevent. So a
  // tagged row must state its own size and label the quote as the family's, never print the quote
  // as if it were this row's bytes.
  //
  // `fit_step_down` is the NAME of the largest variant in the family that DOES fit — non-null only
  // on a `red` row, and null on an unmeasured host. It lives in the payload rather than in the
  // download handler on purpose: substituting inside the POST would hand back a job whose name,
  // SSE stream key and byte progress all belong to a model the user never asked for. So the
  // substitution is an OFFER the UI makes, not a swap the server performs.
  fit?: ModelFitVerdict; fit_reason?: string; fit_need_mb?: number; quoted_size_mb?: number
  fit_step_down?: string | null
  /** `false` on a row of a model server's card (an Ollama instance) whose model runs off this
   *  machine: one the server answers from a hosted service, or any model of a server elsewhere.
   *  Its prompts leave this machine, it is priced as a hosted model, and it carries no fit, since
   *  it does not run here. Absent on every other row. */
  runs_here?: false
  /** Whether the model's vendor may train on the prompts and answers sent to it, as the gateway's
   *  one reader of the fact says (`llm/model_facts`), and who says so. */
  trains_on_inputs?: TrainsOnInputs
  trains_on_inputs_source?: TrainingSource
  // NOT a wire field — the client denormalizes the response's top-level `fit` onto each row.
  // See `api.modelsAvailable` for why.
  host_fit?: HostModelFit
}
// One local model's headroom verdict against this host. 'unknown' is a first-class answer,
// not an error: an unmeasurable host must produce it rather than a guessed red.
export type ModelFitVerdict = 'green' | 'yellow' | 'red' | 'unknown'
// The HOST's fit budget — a TOP-LEVEL fact of /api/models/available describing the machine,
// not any one model (mirrors local_models/fit.py).
//
// `budget_mb` is **null** when the host could not be measured — never 0, because 0 would
// compare as "nothing fits" in every arithmetic reader. `measured` is the same guarantee
// stated separately. Both exist so a consumer can refuse to spend "we could not tell" as
// "it does not fit": `hide_unrunnable` (the user's config default for the browse filter)
// MUST NOT hide a single row while the budget is unknown.
export interface HostModelFit {
  budget_mb: number | null
  total_ram_mb: number
  unified_memory: boolean
  gpu_model: string
  measured: boolean
  hide_unrunnable: boolean
}
export interface ProviderModels {
  name: string; displayName?: string; type: string; models: AvailableModel[]
  /** Why this row lists nothing when it could not be listed — "models: []" alone means the
   *  provider lists none. An instance whose last connection test failed is not asked again. */
  error?: string; searchable?: boolean; local?: boolean
  /** A configured instance's measured connection (absent for a bundled provider). */
  connection?: ModelConnection
  // Denormalized from the response top level, like `AvailableModel.host_fit`.
  host_fit?: HostModelFit
}
// The raw /api/models/available envelope. `fit` is absent on a host that predates the
// budget probe, which reads as "unknown" everywhere downstream.
export interface AvailableModelsResponse { providers: ProviderModels[]; fit?: HostModelFit }
/** A recording's transcription, or why there is none. `code` is `stt_unavailable` when speech-to-text
 *  can't run at all, `stt_timeout` when it didn't finish in the time the clip's length gives it, and
 *  `stt_busy` when the model is stuck on earlier clips: `error` is then the gateway's whole
 *  sentence, naming what to do. */
export interface Transcription {
  text?: string; error?: string; code?: string; filtered?: string; input_origin?: string; disclaimer?: string
}
/** What a composer says when a recording did not become text, or null when it did: the gateway's
 *  own sentence when speech-to-text can't run or ran out of time, else the transcription's failure after "Couldn’t
 *  transcribe audio:". Keyed on the code, never the words: ChatPage matched `/not available/i`, and
 *  a provider's reason that happened to say so was replaced with advice to set up a model that
 *  was already bound. */
export function transcriptionFailure(r: Transcription): string | null {
  if (!r.error) return null
  return r.code === 'stt_unavailable' || r.code === 'stt_timeout' || r.code === 'stt_busy' ? r.error : `Couldn’t transcribe audio: ${r.error}`
}
/** How long the gateway gives a clip's transcription (`transcribe.transcription_deadline`): a floor,
 *  so many seconds per second of audio, a cap, and the bitrate a clip of unknown length is
 *  estimated at. Mirrored here, so the composer stops waiting on its own a margin after the gateway
 *  would, and a gateway that never answers still ends the wait. */
const STT_DEADLINE = { floorS: 45, perAudioS: 3, capS: 600, bytesPerS: 4000 }
/** The gateway's own wait for the model to say it is ready, before the clip's deadline starts. */
const STT_READY_S = 45
const STT_MARGIN_S = 15
/** How long the composer waits for a clip of `seconds` (or, unknown, `size` bytes) to come back. */
export function transcribeDeadlineMs(seconds: number | undefined, size: number): number {
  const s = seconds && seconds > 0 ? seconds : size / STT_DEADLINE.bytesPerS
  const deadline = Math.min(STT_DEADLINE.capS, STT_DEADLINE.floorS + STT_DEADLINE.perAudioS * s)
  return (STT_READY_S + deadline + STT_MARGIN_S) * 1000
}
const waitSaid = (ms: number) => (ms < 120_000 ? `${Math.round(ms / 1000)} seconds` : `${Math.round(ms / 60_000)} minutes`)
export interface ProviderTestResult { ok: boolean; status?: string; message: string; connection?: ModelConnection }
// One HF-token cascade source's status. The token VALUE never crosses the wire —
// only `masked` (hf_…abcd). `active` marks the single winning source (first whoami-valid).
export interface HfTokenSource {
  source: 'credential_store' | 'env' | 'hf_cli_file'
  present: boolean; valid: boolean; username: string; masked: string; active: boolean
  /** Why an absent source was not read, when that is a setting and not a missing token: the
   *  `huggingface-cli` file is outside the home until the owner allows it in Settings → Security. */
  note?: string
}
export interface HfTokenStatus { sources: HfTokenSource[]; cleared?: boolean }
/** What one model's Test found (`POST /api/models/test`): one small real call on the model, for
 *  the use case its row is listed under. `detail` is the gateway's sentence — what came back, or
 *  why nothing did — and `reason` a stable code on failure (`timeout`, `empty_reply`, `unavailable`,
 *  a provider's typed reason such as `sidecar_crashed:<why>`, `error:<ExceptionClass>`). */
export interface ModelTestResult {
  use_case: string; model: string; ok: boolean; detail: string; reason: string; duration_ms: number
}
// A local downloadable model (the uniform LocalModel shape from any local provider).
export interface LocalModel { name: string; id: string; size_mb: number; size: number; description: string; downloaded: boolean; capabilities: string[]; gated: boolean; source: string }
/** One step of an engine install. `started_at` is when it last started (epoch seconds, `0` never). */
export interface SidecarInstallStep {
  name: 'venv' | 'deps' | 'weights'
  status: 'pending' | 'running' | 'done' | 'skipped' | 'error' | 'cancelled'
  detail: string
  started_at: number
}
/** `GET /api/models/sidecar/{app}/install/status` — an app's engine: what Install engine puts in its
 *  own Python environment (`requirements`), whether it is there, and the install job, whose `id` is
 *  what `cancelModelDownload` cancels. `remediation` is what to do about `error`. */
export interface SidecarInstallStatus {
  provider: string; installed: boolean; managed: boolean; install_dir: string
  requirements: string[]
  job: {
    id: string
    state: 'idle' | 'queued' | 'running' | 'done' | 'error' | 'cancelled'
    progress: number
    steps: SidecarInstallStep[]
    log_tail: string[]; error: string; reason: string; remediation: string
    weights_progress: number
  }
}
// A background local-model download job — the ONE canonical wire shape
// (matches ModelDownloadJob.to_dict in dashboard/model_downloads.py).
// `progress` is 0.0–1.0 when `total_bytes` is known, else 0.0 (indeterminate);
// `speed_bps`/`eta_s` are coarse poller derivations (0 = not cheaply knowable);
// `reason` is a typed machine label on error/cancel ('cancelled'|'network'|
// 'disk_full'|'gated'|'not_found'), '' otherwise. `warning` is a sentence for the user that
// stays with the job while it runs ("Free space could not be checked, …" when the free-space
// check could not measure the disk), '' otherwise — every surface that draws a download's
// progress shows it.
export interface DownloadJob {
  id: string; provider: string; model: string
  kind: 'weights' | 'sidecar-install'
  state: 'queued' | 'running' | 'done' | 'error' | 'cancelled'
  progress: number; speed_bps: number; eta_s: number
  total_bytes: number; downloaded_bytes: number
  error: string; reason: string; warning: string
}
/** Is the server still working on this job? `queued` and `running` both mean YES.
 *
 *  🔴 The ONE place that answers this (#3520). `POST /api/models/downloads` returns the job
 *  before its worker coroutine has run — `registry.start()` schedules with
 *  `asyncio.ensure_future` and the handler has no `await` before its `202`, so the wire value
 *  is DETERMINISTICALLY `queued`, never `running`. Four call sites used to answer this question
 *  three different ways, and the one that got it wrong was the one that opens the progress
 *  stream: it tested `state !== 'running'`, so a freshly-started download was never subscribed
 *  to and its row sat at `0 MiB of <total>` forever — through completion, with a Cancel button
 *  beside it, until the user happened to reload. Terminal means `done`/`error`/`cancelled`, and
 *  nothing else. */
export function isLiveDownload(job: Pick<DownloadJob, 'state'>): boolean {
  return job.state === 'queued' || job.state === 'running'
}
export interface ReindexJob {
  id: string; model: string; status: 'running' | 'done' | 'error'
  phase: string; done: number; total: number; knowledge: number; memory: number; error: string
  /** Passage vectors it re-embedded, and the ones still on another model when it ended. Absent on
   *  the job a refused start stands in for. */
  chunks?: number; chunks_stale?: number
}
/** `GET /api/models/embedding/reindex`: the jobs this gateway ran, and the one running (there is
 *  at most one). The gateway starts one on its own — at its start, and after an Embedding
 *  binding — so a surface follows `active` rather than only a job it started. */
export interface ReindexJobs { jobs: ReindexJob[]; active: ReindexJob | null }
// One resident model occupying RAM right now (matches loaded_occupants() in
// local_models/residency.py). `rss_mb` is null for an in-process model — the
// gateway's heap cannot be attributed per-model, so the honest value is "unknown", never a
// fabricated split. `is_active` is ATTRIBUTION, not liveness: false means still loaded but
// no longer bound to any use case, which is the reclaimable case.
export interface LoadedModel {
  provider: string; model: string
  kind: 'in-process' | 'sidecar'
  rss_mb: number | null
  is_active: boolean
  generation?: number; pid?: number
}
// A system memory snapshot with the local_models.pressure_warn_pct threshold applied.
// `source: 'unavailable'` means the host's memory could not be read — every number is 0
// and `warn` is false, because a false alarm about memory is worse than no alarm.
export interface MemoryPressure {
  total_mb: number; used_mb: number; available_mb: number; used_pct: number
  warn_pct: number; warn: boolean
  source: 'vm_stat' | 'meminfo' | 'unavailable'
}
export interface ResidentProvider {
  provider: string; display_name: string; ok: boolean
  state: 'ready' | 'loading' | 'unavailable'
  kind: 'in-process' | 'sidecar'
  sidecar: { generation: number; restarts: number; rss_mb: number; alive: boolean } | null
}
export interface ResidencySnapshot {
  loaded: LoadedModel[]; providers: ResidentProvider[]; pressure: MemoryPressure
}
/** `GET /api/attachment-extract` — what extraction got from one uploaded attachment. */
export interface AttachmentExtract {
  name: string
  /** Still being read: the reading (an image or a recording is a model reading it) has not finished,
   *  and `text`, `read` and `unread` say nothing yet. The gateway sends an `attachments` refresh hint
   *  when it does. */
  pending: boolean
  /** What the model is handed for the file: its text, or — when nothing was read — a one-line
   *  size-and-format descriptor. */
  text: string
  /** `text` was read from the file's content, rather than being only that descriptor. */
  read: boolean
  /** Why nothing was read, when that is known: `'no_image_model'` when the file needed an image
   *  model and none is set up; `'refused'` when the text a reader made of it failed the content
   *  safety scan, and `'unchecked'` when the scan could not check it (the agent is not given the
   *  text either way); `''` otherwise. */
  unread: string
}
/** `GET /api/chat/image-input` — how an attached image reaches the model on a chat's next turn. */
export interface ChatImageInput {
  /** The model the next turn is served by takes images as pixels. */
  accepted: boolean
  /** Why not, as a sentence (`"gemma3:1b can't take images."`); `""` when accepted. */
  reason: string
  model: string
}

export interface DashboardConfig {
  restore_sessions: boolean; restore_window_minutes: number; merge_queued_messages: boolean
  // AI auto-tagging at title-generation time (default on; never touches
  // user-tagged or incognito/temporary sessions)
  auto_tag_sessions: boolean
  widget_density: 'more' | 'less'; user_name: string
  // Attribution handle stamped onto records you create.
  // A label, not a credential; '' = writes carry no attribution.
  username: string
  // server-stored message display prefs (consistent across browsers)
  send_on_enter: boolean; show_timestamps: boolean; show_thinking_inline: boolean
  /** Pin a one-line banner with the latest question while a reply taller than the window streams. */
  keep_question_in_view: boolean
  simplified_tool_names: boolean
  // Follow-up chips after each reply (default on) + streaming reveal cadence.
  followup_chips: boolean; offer_check_work: boolean; stream_reveal: 'smooth' | 'immediate'
  // Master opt-in for the composer's screen-share control. OFF by default; the
  // server refuses a frame while it is off, so this is a real gate, not just UI state.
  screen_share_enabled: boolean
  // Master opt-in for editing a generated office document in place. OFF by
  // default; the server refuses `PUT …/model` while it is off, so — like the flag
  // above — this is a real gate rather than a UI preference.
  document_editing: boolean
  // `dashboard_layout` used to sit here — the last survivor of the customizable-bento
  // dashboard, which was retired in the v2 launcher-forward redesign (everyone gets one
  // curated content-first layout). The backend half outlived the retirement by 46 days
  // and is gone too as of #529; if a grid ever comes back it lands WITH its consumer.
}
/** The four essential-app lanes of the first-run flow. `model`/`channel` hold the
 *  chosen app's NAME (or null); `search`/`speech` are "did the user set one up" flags.
 *  Mirrors `_ESSENTIALS_SCHEMA` in `personalclaw/onboarding.py`. */
export interface OnboardingEssentials {
  model: string | null
  search: boolean
  speech: boolean
  channel: string | null
}
/** The resume points of the guided first run, in order — `STEPS` in `onboarding.py`.
 *
 *  Every step has one, and the stored value is the HIGH-WATER MARK: the furthest step the run
 *  has stood on, written on entry and never lowered. `first_success` is the `try` step's stored
 *  spelling; `app/onboarding/steps.ts` owns that mapping. */
export type OnboardingStep = 'name' | 'import' | 'essentials' | 'first_success' | 'ready' | 'done'
/** The one-time download `GET /api/onboarding` offers while the small model is not on
 *  disk. An option, not a readiness claim: onboarding's model step always shows it, and the chat
 *  screen only while nothing answers chat (`needs_model`). */
export interface BundledModelOffer {
  provider: string; model: string; label: string; bytes: number; licence: string; description: string
}
/** `GET /api/onboarding` — the live readiness triple PLUS the persisted first-run
 *  progress from `entity_settings/onboarding.json`. The readiness fields are computed
 *  per request and never stored; the progress fields are what let a reload resume. */
export interface OnboardingState {
  needs_model: boolean; has_model_provider: boolean; has_chat_binding: boolean
  /** The active chat chain — `["provider_name:model_id", …]`, position 0 = default —
   *  read live from `active_models.json`. This is what a surface saying "Chat model"
   *  must name; `essentials.model` below is the **app** the lane installed, and rendering
   *  that one under those words is #3528. `lib/modelRef` owns the reading. */
  chat_model_refs?: string[]
  /** What chat resolves to is the BUNDLED zero-config floor model: the entry that would
   *  answer declares itself a floor, whether it is bound (onboarding binds it when you download
   *  it there) or answering because nothing is. Binding anything else turns it off. Optional
   *  because an older backend omits it; `BundledFloorNotice` treats absent as false. */
  chat_is_bundled_floor?: boolean
  /** A chat model this machine could DOWNLOAD but has not, or `null`. Carries the
   *  BYTES because the offer is shown before the user agrees to it, and a download offer
   *  without a size is the one thing this surface must never be. Derived generically from the
   *  local-model registry (any provider whose app declares `chat` with an undownloaded model),
   *  so no vendor name reaches the client. `model` is the id it downloads and binds under
   *  (`SmolLM2-135M-Instruct-Q8_0`); `label` is what a person calls it (`SmolLM2-135M-Instruct`).
   *  Present whenever that model is not on disk, whatever else is set up — `needs_model` is
   *  what says whether anything answers. */
  chat_download_offer?: BundledModelOffer | null
  /** The last MEASURED connection of the instance chat is bound to, or `null` when nothing has
   *  been measured. Read from the gateway's cache — this route never probes the provider. */
  chat_provider_connection?: ChatProviderConnection | null
  /** How this PersonalClaw was installed, and whether that kind installs an update on its own
   *  (`self_update.applies_updates_unattended`) — what the done screen's update pointer is about.
   *  Here, rather than read from `GET /api/update/check`, because that read can run a due automatic
   *  check, which reaches GitHub, and a first-run sentence must not reach the network. */
  install_kind?: InstallKind
  unattended_apply?: boolean
  step?: OnboardingStep
  essentials?: OnboardingEssentials
  first_success?: { knowledge: boolean; trigger: boolean; loop: boolean }
  /** The name and handle this run continued past step 1 with, until it finishes — what a second
   *  tab joins the run with. Not identity: the flow writes that only when the run finishes. */
  name_draft?: OnboardingNameDraft | null
  /** Whether "How should I explain things?" was asked (claimed just before its window opened, or
   *  answered), so it is asked once. */
  explain_asked?: boolean
  /** Set once a start has left the note that YOLO is on until you turn it off. Read only: the
   *  gateway sets it, and the onboarding PATCH refuses it. */
  yolo_lasting_noted?: boolean
}
/** `name_draft` in `onboarding.json` (`_NAME_DRAFT_SCHEMA` in `personalclaw/onboarding.py`). */
export interface OnboardingNameDraft { name: string; handle: string; handle_touched: boolean }
/** A partial patch for `POST /api/onboarding/state`. The backend merges at BOTH
 *  levels, so a step sends ONLY what it learned — never a read-modify-write of the
 *  whole document, which would clobber a sibling step's progress. An unknown or
 *  mistyped key is a 400, not a silent drop. */
export interface OnboardingStatePatch {
  step?: OnboardingStep
  essentials?: Partial<OnboardingEssentials>
  first_success?: Partial<{ knowledge: boolean; trigger: boolean; loop: boolean }>
  /** Replaced whole, never merged; `null` clears it. */
  name_draft?: OnboardingNameDraft | null
}
/** `GET /api/onboarding/model-check` — the VERIFIED answer to "can I chat yet".
 *
 *  Distinct from `OnboardingState.needs_model`, and the difference is the whole point:
 *  `needs_model` is derived from a documented **no-instantiate** probe that returns
 *  "resolvable" as soon as `active_models.json` holds a ref, without checking the ref
 *  still builds. This route builds it. So a step that reads `needs_model` reads its own
 *  write back as proof; a step that reads this one reads the same answer chat will get.
 *
 *  On failure the three lines are the BRIDGE's own `AgentError` envelope, relayed field
 *  for field — every cause the backend can distinguish arrives here without the frontend
 *  paraphrasing any of them into one generic sentence. */
export type OnboardingModelCheck =
  /** `floor`: what answers is the zero-config floor model (the small one PersonalClaw downloads),
   *  bound or not — so the lane can say so from THIS verdict rather than from the readiness read
   *  it made before anything was downloaded. Absent reads as false.
   *
   *  `provider`: the entry that answers ('' when it cannot be named). The verdict is a BUILD,
   *  which a provider pointed at a dead address passes, so the lane asks this entry's connection
   *  test (`testModelProvider`) whether it answers before it says "ready". */
  | { ok: true; source: 'binding' | 'fallback'; bound: string[]; floor?: boolean; provider?: string }
  | { ok: false; code: string; what: string; why: string; fix: string }
/** A reachable local Ollama endpoint and the chat model it will bind to.
 *  Surfaced ONLY after a live `/api/tags` response, so a card is never shown on a guess.
 *  `provider` names the provider instance already set up at this endpoint, when there is one. */
export interface LocalModelEndpoint { endpoint: string; model: string; provider?: string }
/** `GET /api/onboarding/local-model` — localhost detection. `endpoint`/`model` (and `provider`,
 *  the instance already set up there) are present only when `detected` is true. */
export interface LocalModelDetection { detected: boolean; endpoint?: string; model?: string; provider?: string }
/** `POST /api/onboarding/local-model/bind` — the credential-free setup's outcome. `status` is
 *  `bound` (it is the chat model now), `added` (one more provider; nothing rebound) or
 *  `already_bound` (that instance was there already). `provider` is the instance's name. */
export interface LocalModelBindResult { ok: boolean; status: string; model: string; provider: string }
/** What importing ONE item would do right now, read off the destination before anything is
 *  written — by the same planner the import then consults, so the state shown is the state
 *  acted on. Only `new` is a choice: `existing` and `conflict` write nothing whatever is
 *  picked, and `rejected` is refused by a floor. */
export type OnboardingImportItemState = 'new' | 'existing' | 'conflict' | 'rejected'
/** One thing another local agent tool holds that PersonalClaw could adopt.
 *  `fingerprint` is the item's stable id — minted server-side from source, category and key,
 *  reproduced by every re-scan, and the ONLY thing a pick sends back. `secrets_skipped` and
 *  `redactions` are COUNTS of what was left out of THIS item; the values never leave the
 *  scanner. `detail` says why a non-`new` item will not be written, in words true both
 *  before and after an import. `origin` is where in the tool it was found ("Local scope ·
 *  /Users/you/api", "Project · ~/src/app"), `note` what the import leaves out of it or changes,
 *  and `preselected` false for an item the step starts unticked: one the other tool itself does
 *  not use as it stands — a project's MCP server nobody approved, an AGENTS.md Codex reads an
 *  override of instead — or a skill whose security scan warned (its `scan`). */
export interface OnboardingImportItem {
  fingerprint: string; source: string; category: string; key: string; title: string
  origin: string; note: string; preselected: boolean
  state: OnboardingImportItemState; destination: string; detail: string
  secrets_skipped: number; redactions: number
  /** A skill's supply-chain scan, `null` for anything else. */
  scan: OnboardingImportSkillScan | null
  /** True for a conversation the scan has only LOOKED into — read as far as its first prompt,
   *  which names it — and not yet read in full: its `note` says so instead of counting its
   *  messages, and `redactions` is not a count yet. The reading pass makes it final. */
  provisional?: boolean
}
/** The supply-chain scan a skill's install will make, made when the tool was scanned, so the
 *  step shows it before anything is chosen. A `dangerous` verdict is `rejected` in the plan. A
 *  `warning` skill starts unticked and comes over only with its warnings accepted: the pick then
 *  sends its `consent`. `findings` are the warnings and dangerous matches, evidence redacted. */
export interface OnboardingImportSkillScan {
  verdict: 'clean' | 'low' | 'warning' | 'dangerous'
  findings: Array<{ rule: string; severity: 'warning' | 'dangerous'; path: string; evidence: string }>
  consent: string
}
/** A kind of thing a source holds that is not brought over, with how many and why — so a
 *  tool whose prompt history stays behind reads as having one, not as never having had it. */
export interface OnboardingImportNotImported { what: string; count: number; why: string }
/** What one source's scanner found. `detected` is computed server-side (present on this machine
 *  AND holding something, or holding a file that could not be read), so "did we find it" is
 *  decided once. `looked` false is a tool this answer did not read at all, because neither a Look
 *  in press for its `place` nor the owner's switch in Settings › Security (`allowed`) let it: then
 *  `present` and the rest say nothing about it. */
export interface OnboardingImportSource {
  source: string; display_name: string; root: string; present: boolean; detected: boolean
  place: string; looked: boolean; allowed: boolean
  counts: Record<string, number>
  items: OnboardingImportItem[]
  secrets_skipped: number; redactions: number
  notes: string[]
  not_imported: OnboardingImportNotImported[]
  /** The tool's files that are there and could not be read: what they hold is not in `items`.
   *  Absent from a scan cached before the field existed, which is read as none. */
  unreadable_files?: UnreadableToolFile[]
  /** Of this tool's conversation files, how many the scan has read in full. Short of `of`, a
   *  conversation count can still change and an unreadable one is not named yet. */
  reading?: { read: number; of: number }
}
/** The background reading of the conversations a scan only looked into: files read in full so
 *  far, of every conversation file the scan found. `running` false with `read < of` is a pass
 *  that stopped (an import started): the next scan starts it again. */
export interface OnboardingImportReading { running: boolean; read: number; of: number }
/** `GET /api/onboarding/import` — every registered source (found or not) plus the
 *  closed category vocabulary, in the writers' declaration order. */
export interface OnboardingImportScan {
  sources: OnboardingImportSource[]
  categories: string[]
  reading?: OnboardingImportReading
}
/** What happened to ONE item at its destination. The four-value vocabulary is
 *  closed: `conflict` means something different was already there and was KEPT,
 *  `rejected` means a security floor refused it. Neither is a silent success. */
export interface OnboardingImportOutcome {
  fingerprint: string; source: string; category: string; key: string
  outcome: 'imported' | 'existing' | 'conflict' | 'rejected'
  destination: string; detail: string
}
/** `POST /api/onboarding/import` — the whole choice, as the server's own re-scan saw it:
 *  `results` for every picked item it found, `unselected` for everything it found that was
 *  NOT picked (each with the state it had before the writes, so "left out" and "already here"
 *  stay apart), and `missing` for every picked fingerprint it could not find — reported, never
 *  dropped. `counts` tallies `results` only. The withheld counts follow the pick. */
export interface OnboardingImportReport {
  counts: Record<string, number>
  results: OnboardingImportOutcome[]
  unselected: OnboardingImportItem[]
  missing: string[]
  /** Picked items a stop left unreached: nothing was written for them, so importing again
   *  brings them over. */
  not_reached?: string[]
  secrets_skipped: number; redactions: number
  notes: string[]
}
/** One import, running or finished (`POST /api/onboarding/import` answers it `202`). It writes
 *  the picks one at a time, every kind before conversations; `done` of `total` have landed or
 *  been reported, `counts` tallies their outcomes and `current` names the one it is on.
 *  `stopped` is a stop taking effect between two items (the report's `not_reached` lists the
 *  rest); `failed` is a write that raised, `error` its sentence. `report` is present once
 *  finished — on `GET …/job`, never on the stream's frames. */
export interface OnboardingImportJob {
  id: string
  status: 'running' | 'done' | 'stopped' | 'failed'
  phase: 'scanning' | 'importing' | 'finished'
  stopping: boolean
  total: number; done: number
  counts: Record<string, number>
  current: string
  started_at: number; finished_at: number | null
  error: string
  report?: OnboardingImportReport | null
}
/** A frame of `GET /api/onboarding/import/stream`: the reading pass and the import job, as the
 *  gateway has them now. `job` is null when this gateway has run none — after a restart too. */
export interface OnboardingImportStatus { reading: OnboardingImportReading; job: OnboardingImportJob | null }
export interface ChatModelOption { name: string; model_id: string; provider: string; description?: string }
/** A reply style, as Chat preferences and the agent form list it: bundled, your own (`own:<name>`, a file under the home's
 *  `styles/`) or one an app adds with the `replyStyles` permission (`<app>:<name>`). */
export interface ReplyStyle {
  id: string; title: string; description: string
  source?: 'bundled' | 'own' | 'app'
  /** The app that adds it and the name it goes by (an app's style only). */
  app?: string; by?: string
  /** The file it was read from (your own or an app's style). */
  file?: string
  /** Your own style's text, for its editor (your own style only). */
  text?: string
}
/** A style file that is not loaded, and why, naming the file. */
export interface RefusedReplyStyle { id: string; file: string; reason: string; app?: string }
/** `GET /api/chat/reply-styles`. */
export interface ReplyStyleList {
  styles: ReplyStyle[]; refused?: RefusedReplyStyle[]; precedence: string[]; size_cap?: number
}

/** What the next turn of a chat carries for its voice, read from the backend's resolution:
 *  the style's section, or the identity's persona when no style is chosen, or nothing, then the
 *  explanation the turn resolves to (`explain`, decided by `explain_source`). `instruction` is
 *  the whole text the turn appends, both sections and the safety rules. */
export interface ReplyStylePreview {
  style: string; source: string; persona: string
  explain: string; explain_source: string
  applies: 'style' | 'persona' | 'none'
  instruction: string; first_turn_only: boolean; refused: string
}

/** How a chat's replies explain things, as the backend resolves it
 *  (`explanations.EXPLAIN_PRECEDENCE`): what this chat states (`''` follows your default), the
 *  choice the next turn resolves to, the scope that decided it, and your default. */
export interface ExplainState {
  explain: string; explain_effective: string; explain_source: string; explain_default: string
}

/** A chat's reply-style state as the backend resolves it (`reply_style.REPLY_STYLE_PRECEDENCE`). */
export interface ReplyStyleState {
  reply_style: string; reply_style_agent_default: string
  reply_style_effective: string; reply_style_source: string
  reply_style_preview: ReplyStylePreview
}

export interface SavedAgent {
  name: string; provider: string; provider_agent?: string; acp_mode?: string; model?: string; approval_mode?: string
  description?: string; system_prompt?: string; voice?: string; skills?: string[]; tools?: string[]; triggers?: string[]; source?: string; default_dir?: string; memory_store?: string
  /** HOW the agent writes: a reply style id, or `''` to follow the platform default. Distinct from
   *  `voice` (WHO the agent is) and from the voice-profile speech surface. Travels with the
   *  agent; a conversation can choose its own. */
  reply_style?: string
  // Agent routing — suggest-first specialist routing metadata.
  specialty?: string; route_hints?: string
  reserved?: boolean; editable?: boolean
  /** Set when the pinned `model` cannot run — `why` it cannot, and the `fix` for the model itself
   *  ("add it in Settings → Models"). The pin is kept; the agent answers on the chat model until
   *  it is changed, and each reply says so. `null` when the pin can run or there is none. */
  model_unavailable?: { why: string; fix: string } | null
  /** The revision `GET /api/agents` reported for exactly this record — what the editor's save,
   *  which sends the whole profile it painted, names as its base (`lib/staleWrite.ts`). */
  revision: string
}

/** What writing one exported file would do where it lands (`packs/external_formats.py`): nothing
 *  is there yet, an earlier export of ours is there unchanged, one that differs is replaced, or a
 *  file PersonalClaw did not write is in the way — which refuses the whole export. */
export type AgentExportFileState = 'new' | 'same' | 'replace' | 'theirs'
/** The dry run of `POST /api/agents/export`: what the export would do, with nothing written. */
export interface AgentExportPlan {
  ok: true
  format: string
  /** The folder Claude Code reads its agents from, resolved by the gateway — the one a confirm
   *  must name. */
  dest: string
  files: Array<{ path: string; state: AgentExportFileState; entities: string[] }>
  /** Files the credential check holds back. */
  blocked: Array<{ path: string; categories: string[] }>
  /** Why the write would not go ahead, in the gateway's words, or `null` when it would. */
  refusal: string | null
}
/** The confirmed `POST /api/agents/export`: what it wrote, and the sentence to show for it. */
export interface AgentExportResult {
  ok: true
  dest: string
  written: string[]
  unchanged: string[]
  message: string
}


// ── Goal Loop — the unified autonomous goal engine.
// Lifecycle status is `UnifiedLoopStatus` below — ONE union for one backend enum. A
// goal-shaped and a code-shaped copy used to live here and there; the goal one omitted
// `blocked`, which the backend both emits and accepts a `resume` from, so a comparison
// against it was a type error and every hand-written affordance guard dropped that state.
// Railed against `loop.loop:LoopStatus` by `tests/test_loop_status_vocabulary.py`.
export type GoalType = 'verifiable' | 'open_ended' | 'monitor'
export type Granularity = 'quick' | 'balanced' | 'exhaustive' | 'forever'
export interface LoopFinding {
  cycle: number; summary?: string; key_insight?: string
  sources_checked?: string[]; sources_empty?: string[]
  files_touched?: string[]
  new_findings_count?: number; evidence?: string; metric?: { name?: string; value?: number }; ts?: number
}
// A loop cycle's judge verdict. This is the SAME record the workflows judge
// contract uses (`judge_contract.JudgeVerdict`) — the loop's private third vocabulary was
// deleted — so the shape gained the contract's fields. Every key below that existed before is
// still spelled the same, and older stored verdicts can carry null scores, so the scored fields
// stay optional-by-guard at the read sites rather than being assumed present.
export interface LoopVerdict {
  cycle?: number; done: boolean; done_reason?: string; marginal_value: number; quality_score: number; regressed: boolean
  // Observability (optional — present on high-stakes/scored verdicts): whether an
  // adversarial skeptic cross-checked this verdict, and the calibrated returns-band used.
  adversarial?: boolean; band_used?: number
  // ── From the contract. Optional: a verdict stored before the merge has none. ──
  // The closed decision vocabulary `done` is projected onto: PASS when done, REJECT on a
  // regression, RETRY on an ordinary unfinished cycle.
  verdict?: 'PASS' | 'REJECT' | 'RETRY' | 'REPLAN' | 'ESCALATE' | 'NEEDS_INPUT'
  // `passed` is STRICTER than `done` — done AND contract-valid AND not escalated. The loops UI
  // shows `done`, because the loop judge's prompt is not given the contract's PASS preconditions.
  passed?: boolean; valid?: boolean; invalid_reason?: string; protocol_error?: boolean
  // Ground truth the SUPERVISOR observed itself (ran the command / read the deliverable), not a
  // claim the worker narrated. Empty for a transcript-only cycle.
  evidence_refs?: string[]; proof?: string
  reasoning?: string; scores?: Record<string, number>; overall?: number
  shortfalls?: string[]; escalated?: boolean; escalation_reason?: string
  // A Code loop's stage gate records each evaluation here too (`gate: 'stage'`), with the stage it
  // judged and a verdict per exit criterion; it carries no scores, so the rail never plots it.
  // `observed` is what the gate looked at, one line each (the stage's tasks, the files it changed,
  // the checks it ran and how they ended); `judged` whether its judge gave an answer.
  gate?: 'stage'; stage?: string; criteria?: StageGateCriterion[]; note?: string
  observed?: string[]; judged?: boolean
  // A cycle decided by a check (`loop/supervisor._record_check`): the command the supervisor ran,
  // where, and what came of it; the judge's answer when one was asked. No scores either.
  check?: LoopCheck; judge?: LoopCheckJudge
  // Why this cycle could not be decided, in words (a check that could not run, a judge that gave
  // no answer), with what the loop does next.
  cannot_judge?: string
}
/** One run of a loop's check: `output` is the end of what it printed, masked; `not_run` says why
 *  it did not run (`refused`: the shell denylist's rule; `not_run`: anything else), and
 *  `exit_code` is null then unless the shell itself reported one. */
export interface LoopCheck {
  command: string; dir: string; outcome: 'passed' | 'failed' | 'refused' | 'not_run'
  exit_code: number | null; output: string; not_run: string
}
/** The judge a verifiable goal with several sub-goals asks once its check passes. */
export interface LoopCheckJudge { outcome: 'pass' | 'fail' | 'no_answer'; answer?: string; why?: string }
/** One exit criterion of a stage, as its gate judged it on the loop's records. */
/** One exit criterion as a stage's gate judged it. `outside`: not met for a reason outside the
 *  stage's work (it was so before the loop started), so no more work on the stage will meet it. */
export interface StageGateCriterion { criterion: string; verdict: 'pass' | 'fail' | 'cant_tell'; reason: string; outside?: boolean }
export interface LoopNudge { text: string; sent_at: number; sent_at_cycle: number; applied_cycle: number | null }
export interface RosterMember { role: string; persona: string; role_hint?: string; agent_name?: string }
/** How a loop reports to its owner (`Loop.report`, #3824): a note each cycle, only its outcome, or only
 *  a failure. A loop waiting on its owner raises its Inbox item whatever this says. */
export type LoopReport = 'as_it_goes' | 'when_done' | 'if_stuck'

export interface GoalLoop {
  id: string; name: string; goal: string; sub_goals: string[]; deliverables?: string[]; scope?: string[]
  /** Carried through from `Loop.kind` by `loopToGoalLoop`'s spread: the cockpit shows every kind but design. */
  kind?: string
  /** Carried through from `Loop.run_id` by `loopToGoalLoop`'s spread — see there. */
  run_id?: string
  /** Carried through from `Loop.broken`: a row the store can't open, and why. */
  broken?: string
  /** Carried through from `Loop.work_dir` — where the worker's own files land. */
  work_dir?: string
  goal_type: GoalType; intake_rigor: string
  execution: 'solo' | 'multi_agent'; roster?: RosterMember[]; strategy_id?: string
  agent: string; model: string; provider?: string; provider_agent?: string; reasoning_effort?: string
  attended: boolean; granularity: Granularity
  /** Carried through from `Loop.report`; absent from a gateway that predates it. */
  report?: LoopReport
  max_cycles: number; max_cost_usd?: number; deadline_secs?: number; idle_secs: number
  stop_reason?: string
  /** Carried through from `Loop.held` — why incident mode is holding this running loop. */
  held?: string
  success_criteria: string | null; verify_command?: string
  rubric?: string[]; best_score?: number; last_score?: number | null; ratchet_mode?: string
  marginal_scores?: number[]
  status: UnifiedLoopStatus; total_cycles: number; error_message: string | null
  created_at: number; started_at: number | null; completed_at: number | null; elapsed_seconds?: number
  findings?: LoopFinding[]; verdicts?: LoopVerdict[]; pending_question?: LoopQuestion | null; nudges?: LoopNudge[]
  declined?: LoopDeclinedCycle[]
  feedback_producer?: FeedbackProducer
  linked_task_ids?: string[]
  // The containing Project this loop scopes under (Projects native entity).
  // project_id = explicit user scope; tasks_project_id = the auto-provisioned backing
  // project a project-less loop gets at launch (both carried by the unified Loop).
  project_id?: string
  tasks_project_id?: string
  // The hidden worker session the engine runs this loop's cycles under
  // (`loops/manager.session_key` → `loop-<id>`, or a run-scoped key once the loop runs as a
  // workflow template). Already carried at runtime — `loopToGoalLoop` spreads the whole
  // unified `Loop`, which declares it — but absent from THIS type, so the cockpit could not
  // read it. Declared here so the cockpit can fetch the worker's transcript meta for
  // the "used N skills" chip through the existing session endpoint instead of a new channel.
  session_key?: string
  // Planner-authored capabilities + role-phased plan (goal-loop planner/quorum).
  skill_ids?: string[]; workflow_ids?: string[]; execution_plan?: Record<string, unknown>[]
}
export interface LoopClassification {
  title?: string
  goal_type: GoalType; classified?: boolean; intake_rigor: string; rigor_reason?: string
  execution: 'solo' | 'multi_agent'; roster?: RosterMember[]; strategy_id?: string; strategy_reason?: string
  clarifying_questions?: string[]; verify_command?: string; success_criteria?: string; sub_goals?: string[]
  deliverables?: string[]
  // Planner-suggested capabilities: ids from the installed catalog
  // pre-checked in Plan Review, plus marketplace skills worth installing.
  suggested_skill_ids?: string[]; suggested_workflow_ids?: string[]
  marketplace_suggestions?: SkillSearchResult[]
  // Role-phased plan: each phase carries per-phase capabilities.
  execution_plan?: Record<string, unknown>[]
}
export interface LoopValidation {
  can_start: boolean; errors: string[]; warnings: string[]; estimated_cycles?: number; estimated_duration_min?: number
}
// The thorough-rigor intake plan (question tree + resume pointers).
export interface LoopIntakeStep { id: string; title: string; prompt: string; answer: string; status: string; discuss: { role: string; content: string }[] }
export interface LoopIntakePhase { id: string; title: string; description: string; steps: LoopIntakeStep[]; status: string }
export interface LoopIntakePlan { phases: LoopIntakePhase[]; current_phase_id?: string; current_step_id?: string }

// ── Code — the SDLC planning/execution engine (mini-IDE). Sibling of GoalLoop. ──
// Code's lifecycle status is `UnifiedLoopStatus` too. The shared watchdog can stagnate
// ANY kind (the legacy code engine could not), and every kind can block, so a per-kind
// status union only ever encoded which states its author remembered.
export type EntryStage =
  | 'ideation' | 'requirements' | 'design' | 'decomposition' | 'implementation'
  | 'verification' | 'review' | 'bugfix' | 'cr_comments' | 'refactor' | 'investigation'
export type ProjectKind = 'greenfield' | 'brownfield'
// The canonical SDLC ladder — the only stage ids valid in a stage plan (mirrors
// the backend SDLC_STAGES; lateral entries like bugfix are entry stages, not plan
// stages). Used by Plan Review's per-stage type picker.
export const SDLC_STAGES = [
  'ideation', 'requirements', 'design', 'decomposition',
  'implementation', 'verification', 'review',
] as const

// Human label for an SDLC stage / lateral entry id (ideation, cr_comments, …). The
// lateral entries are snake_case ('cr_comments'), so a raw render leaks the
// underscore into the UI — "cr_comments" instead of "CR comments". Special-case the
// acronym, else just de-underscore. Shared so every surface (create, plan review,
// list rows, cockpit) shows the same clean label.
export function sdlcStageLabel(stage: string): string {
  const s = (stage || '').trim()
  if (!s) return ''
  if (s === 'cr_comments') return 'CR comments'
  return s.replace(/_/g, ' ')
}
// One stage in the ordered plan the worker walks; gated by exit_criteria.
export interface CodeStage {
  stage: string; title: string; objective: string; exit_criteria: string[]
  deliverable: string; task_list_name: string; agent_name?: string
  skill_ids?: string[]; workflow_ids?: string[]
  // Tick-engine quality gate (optional, per-stage). When metric_pass is set, the
  // supervisor's third-party judge must score the stage's work ≥ metric_pass (0-5)
  // before it advances; a score in [metric_hold, metric_pass) HOLDs for another cycle;
  // below the prior stage's bar rolls back. Planner-seeded for verification/review
  // (defaults 3.5 / 2.0) and editable here so the user tunes the quality bar per stage.
  // min_findings/min_dwell_secs are the evidence/bake floors (rarely tuned by hand).
  metric_pass?: number; metric_hold?: number; min_findings?: number; min_dwell_secs?: number
  // The planner's upfront per-stage task checklist, seeded into the stage's
  // TaskList at launch. action_plan / exit_criteria / depends_on are planner-authored
  // (see the backend _normalize_tasks) and must survive the Plan-Review round-trip —
  // modelled here so an edit can't silently drop them. The Plan Review edits title +
  // description; the richer fields pass through untouched.
  tasks?: { title: string; description?: string; action_plan?: string[]; exit_criteria?: string[]; depends_on?: number[] }[]
}
export interface CodeFinding {
  cycle: number; summary?: string; key_insight?: string; stage?: string
  // Present on parallel task-worker findings — ties the cycle to its task so the
  // cockpit can nest agent-execution detail under the right task card.
  task_id?: string
  // A string, or a dict/array of named checks (e.g. {py_compile: "…"}) — the
  // cockpit normalizes any shape for display (see evidenceToText).
  evidence?: unknown; ts?: number
  // Files the worker touched this cycle — absolute paths, or bare relative paths
  // (no-workspace/sequential mode) resolved against the file root. Surfaced as
  // clickable chips in the cockpit so the user can jump from "what changed" to it.
  files_touched?: string[]
}
export type CommandRunnabilityReason = 'binary_not_on_path' | 'project_manifest_missing'
export interface CommandRunnability {
  command: string
  runnable: boolean
  binary: string
  reason?: CommandRunnabilityReason
}
export type CodeCommandRunnability = Partial<
  Record<'verify_command' | 'test_command', CommandRunnability>
>
export interface CodeProject {
  id: string; name: string; task: string; summary?: string
  entry_stage: EntryStage; project_kind: ProjectKind; intake_rigor: string
  stage_plan: CodeStage[]; stage_status?: Record<string, string>
  execution: 'solo' | 'multi_agent'; roster?: RosterMember[]; strategy_id?: string
  agent: string; model: string; provider?: string; provider_agent?: string; reasoning_effort?: string
  skill_ids?: string[]; workflow_ids?: string[]
  workspace_dir?: string; attended: boolean; autopilot?: boolean
  // The project's own file dir (server-local), where doc deliverables land when no
  // workspace is bound; the cockpit roots its file surfaces here as a fallback.
  files_dir?: string
  max_cycles: number; max_cost_usd?: number; deadline_secs?: number; idle_secs: number
  stop_reason?: string
  /** Why incident mode is holding this running project (`Loop.held`); `''` otherwise. */
  held?: string
  success_criteria: string | null; verify_command?: string; test_command?: string
  // Computed for this host + workspace on each detail response; never persisted and
  // never used to rewrite the configured command.
  command_runnability?: CodeCommandRunnability
  status: UnifiedLoopStatus; total_cycles: number; error_message: string | null
  created_at: number; started_at: number | null; completed_at: number | null; elapsed_seconds?: number
  project_id?: string; tasks_project_id?: string; task_list_ids?: Record<string, string>; session_key?: string
  findings?: CodeFinding[]; pending_question?: LoopQuestion | null
  /** What this loop's scheduler merged into the workspace's branch, oldest first. */
  merges?: LoopMerge[]
  // Durable steer history (oldest first); applied_cycle stamps which cycle it took effect.
  nudges?: { text: string; sent_at?: number; sent_at_cycle?: number; applied_cycle?: number | null }[]
  // Task ids the user queued for execution (task-driven model); run once ready.
  queued_task_ids?: string[]
  // The loop's ledger verdicts, the stage gate's evaluations among them (`LoopVerdict.gate`).
  verdicts?: LoopVerdict[]
}
/** One task's work an ended Code loop kept because its workspace does not have it. `commits` and
 *  `changed` are what its branch and worktree hold beyond the workspace; `null` where git could not
 *  say (the work is kept all the same). `path` is `''` when only the branch is left. */
export interface KeptWork {
  task_id: string; title: string; branch: string; path: string
  commits: number | null; changed: number | null
  /** What merging it would bring in, as a waiting merge's review shows it (`worktree.merge_review`):
   *  the commit its branch is at (what a merge names), its commits, and its files and diff. */
  tip: string; log: string[]; stat: string; diff: string
}
/** The work an ended run kept, for review (`GET /api/loops/{id}/kept-work`). */
export interface KeptWorkReview { into: string; kept: KeptWork[]; cut: boolean; resumable: boolean }
/** Finished work an Attended code loop paused on, waiting for its owner to merge it (`loop/kinds/sdlc`). */
export interface LoopMergeWaiting {
  /** The workspace's checked-out branch the work would go into. */
  into: string
  tasks: { task_id: string; title: string; branch: string; tip: string }[]
}
/** One task's waiting work, as `GET /api/loops/{id}/merge` shows it for review. */
export interface LoopMergeReviewTask {
  task_id: string; title: string; branch: string
  /** The commit the branch is at: what an approval names. */
  tip: string
  commits: string[]; stat: string; diff: string
}
export interface LoopMergeReview { into: string; tasks: LoopMergeReviewTask[]; cut: boolean }
/** The finished task's work a Code loop paused on because merging it conflicts (`loop/conflicts.py`).
 *  Its work is kept as it is, on its own branch, until its owner chooses. */
export interface LoopMergeConflict {
  task_id: string; title: string; branch: string
  /** The commit the branch is at: what a choice names. */
  tip: string
  /** The workspace's checked-out branch the work went into, and the files the merge conflicted on. */
  into: string; files: string[]
  /** The task's own worktree folder, where its branch is checked out. */
  path: string
}
/** The conflict as `GET /api/loops/{id}/conflict` reads it: the files it conflicts on as git reads them
 *  now (empty once it would merge cleanly), and the task's work as a merge review shows it. */
export interface LoopConflictReview {
  into: string; files: string[]; cut: boolean
  task: LoopMergeReviewTask & { title: string; path: string }
}
/** One merge a loop made into its workspace's branch (`loop/files.record_merge`). */
export interface LoopMerge {
  task_id: string; title: string; branch: string; into: string
  commits: string[]; head: string
  /** Who merged it: `you` (an Attended loop's owner approved it) or `the loop` (Unattended). */
  by: string
  at: number
}
export interface CodeClassification {
  title?: string; summary?: string; classified?: boolean
  entry_stage: EntryStage; entry_reason?: string; project_kind: ProjectKind
  intake_rigor: string; rigor_reason?: string
  execution: 'solo' | 'multi_agent'; roster?: RosterMember[]; strategy_id?: string
  clarifying_questions?: string[]; verify_command?: string; test_command?: string
  success_criteria?: string; stage_plan: CodeStage[]
  suggested_skill_ids?: string[]; suggested_workflow_ids?: string[]
  marketplace_suggestions?: SkillSearchResult[]
}

// ── Unified Loop — the ONE primitive (kinds: general/goal/code/design) the goal +
// code engines fold into. Defined additively alongside GoalLoop/CodeProject; the
// cockpits/composers migrate onto it in 2d(iii), then the legacy types retire at the
// 2e cutover. Mirrors the backend loop/loop.py entity + loop_routes.py redacted view:
// shared spine fields at top level, everything kind-specific in `kind_config`.
// ── Voice profiles ─────────────────────────────────────────────────────────────
/** `clone` conditions on reference audio and needs a `supports_cloning` provider;
 *  `design` carries parameters/instructions and needs `supports_voice_design`. A
 *  plain piper voice is representable as `design` with empty params, which is what
 *  makes the migration lossless rather than a re-pick. */
export type VoiceProfileKind = 'clone' | 'design'
/** The precedence chain, reported BY THE SERVER for a surface. The UI displays
 *  which level won; it never recomputes the chain, or the two could disagree. */
export type VoiceLevel = 'explicit' | 'binding' | 'default' | 'built-in'
export interface VoiceProfile {
  id: string; name: string; kind: VoiceProfileKind; provider: string; model: string
  /** Relative to the profile dir, never absolute — a record stays bundle-able. */
  ref_audio: string; ref_text: string
  design_params: Record<string, unknown>; instruct: string
  /** 0 means unseeded. While `locked`, the resolver always passes the pinned seed. */
  seed: number; language: string; speed: number
  locked: boolean; locked_at: string
  /** Consent-as-provenance. Absence is NOT an error — it only makes an
   *  agentic binding warn, and never gates plain local synthesis. */
  verified_own_voice: boolean; consent_text: string; consent_audio: string; consent_recorded_at: string
  history: { path: string; seed: number; text_hash: string; created_at: string }[]
  created_at: string; updated_at: string
  /** Which artifacts exist ON DISK, answered from the files rather than the record,
   *  so an abandoned upload can never read as complete. */
  artifacts: { ref_audio?: boolean; consent?: boolean; locked?: boolean }
  history_count: number
}
/** What create/update accept. Deliberately a subset of the record: ids, timestamps,
 *  lock state and consent fields are server-owned and have their own endpoints. */
export interface VoiceProfileDraft {
  name?: string; kind?: VoiceProfileKind; provider?: string; model?: string
  ref_text?: string; instruct?: string; design_params?: Record<string, unknown>
  seed?: number; language?: string; speed?: number
}
/** surface → profile id. `default` is a legal key alongside `channel:`/`agent:`/`client:`. */
export type VoiceBindings = Record<string, string>
/** A registered text-to-speech engine a voice profile can name, and whether it can clone. */
export interface VoiceEngine { name: string; display_name: string; clones: boolean }
/** `GET /api/voice/profiles`. `bound_engine` is the engine Models binds (`''` when none), the one
 *  a profile that names no engine speaks with. */
export interface VoiceProfilesListing {
  profiles: VoiceProfile[]
  bindings: VoiceBindings
  engines: VoiceEngine[]
  bound_engine: string
}
export interface VoiceResolution {
  surface: string
  /** False means nothing resolved and the built-in voice speaks — a real answer,
   *  not a failure, so it must not render as an error. */
  resolved: boolean
  level: VoiceLevel
  profile_id?: string; provider?: string; voice?: string
  speed?: number; seed?: number; locked?: boolean
  /** Presence, not the path. */
  has_ref_audio?: boolean
}

export type LoopKind = 'general' | 'goal' | 'code' | 'design' | 'research'
// The union of every kind's lifecycle states (goal adds `stagnant`; code adds `blocked`).
export type UnifiedLoopStatus =
  | 'intake' | 'planning' | 'review' | 'ready' | 'running' | 'paused'
  | 'stagnant' | 'blocked' | 'needs_input' | 'complete' | 'failed' | 'stopped'
// One phase in the kind-agnostic plan: goal sub-goals, code SDLC stages, design steps.
// `stage` is the phase id EVERY kind's planner emits and `title` is its fallback — together
// they are `loopPhases.PHASE_KEY_FIELDS`, the one vocabulary `phase_status` is keyed by.
// Anything else on a row is kind-specific and passes through untouched.
export interface LoopPhase {
  title?: string; stage?: string; objective?: string; exit_criteria?: string[]
  deliverable?: string; tasks?: Record<string, unknown>[]
  [k: string]: unknown
}
/** What one loop cost, read from the per-turn ledger (`loop.manager.loop_spend`).
 *
 *  `dollars_est` spans the loop's worker session AND every task-worker session under it, so a
 *  fan-out loop is one figure. `planning` is the planner session (`loop-plan-<id>`), which is NOT
 *  under that prefix and is therefore reported separately rather than summed — the two are
 *  different money and a single total would overstate "this run".
 *
 *  `priced` is False when ANY constituent turn had no price row, which makes the figure a FLOOR.
 *  Present on the loop DETAIL only (`GET /api/loops/{id}`) — never on the list, and never on the
 *  SSE snapshot, so a consumer must not store it inside the loop entity it re-derives from a
 *  snapshot or it will vanish on the first lifecycle event. */
/** Whether an Unattended loop's agent CLI approves its own calls instead of asking PersonalClaw
 *  first (`agent_cli_self_approval.view`): off until its owner turns it on, and offered only for
 *  an Unattended loop on an agent CLI whose unasked calls PersonalClaw has measured. */
export interface LoopAgentCliSelfApproval {
  allowed: boolean
  available: boolean
  /** Why it can't be turned on for this loop, in a sentence; '' when it can. */
  unavailable: string
  /** The agent CLI's name, '' for a loop on PersonalClaw's own agent. */
  cli: string
}

export interface LoopSpend {
  dollars_est: number
  turns: number
  tokens: number
  priced: boolean
  planning: { dollars_est: number; turns: number }
}
export interface Loop {
  id: string; kind: LoopKind; name: string; task: string; summary?: string
  /** Present on a row the store can't open (an id it never makes, which a seed or an old write left):
   *  why, in the words the lists show. Such a row is `failed`, opens nowhere, and its Delete removes
   *  that row alone (`store.delete_broken`). */
  broken?: string
  /** Present when the loop is a WORKFLOW RUN (a ported kind — `general` — runs on the
   *  workflows engine and has no loops-table row), absent on a loops-table loop. `GET /api/loops`
   *  lists both, so this is how a surface tells which cockpit opens the loop (`lib/loopKind:
   *  loopRoute`) and which lifecycle it has (`lib/loopStatus:loopActionSources`). Decide by this
   *  field, never by the kind: which kinds are run-backed is the backend's to decide and it grows.
   *  A run-backed row carries no findings, worker session or kind_config — its work is on the run
   *  page. Equal to `id`. */
  run_id?: string
  /** A run-backed loop's document: the file its work produces, named when it was started, which
   *  its run page shows (`workflows/deliverable.run_document`). "" for none; absent on a
   *  loops-table loop, whose kind declares its own. */
  document?: string
  /** Detail-only (see `LoopSpend`). Absent on the list and on the SSE snapshot. */
  spend?: LoopSpend
  intake_rigor?: string
  plan?: LoopPhase[]; phase_status?: Record<string, string>
  /** Whether this kind's engine ever ADVANCES `phase_status` — declared by the kind
   *  strategy (`tracks_phases`) and derived onto both redacted views by the store, so the
   *  FE never re-enumerates the phase-tracking kinds. Every kind may carry a descriptive
   *  `plan`; only code + design maintain per-phase done-state, and asking `kind !== 'goal'`
   *  instead made a completed 20-cycle research run read "0/5 stages" (#448). */
  phase_tracked?: boolean
  execution: 'solo' | 'multi_agent'; roster?: RosterMember[]; strategy_id?: string
  strategy_config?: Record<string, unknown>
  agent: string; model: string; provider?: string; provider_agent?: string; reasoning_effort?: string
  skill_ids?: string[]; workflow_ids?: string[]
  workspace_dir?: string; attended: boolean; report?: LoopReport; autopilot?: boolean
  /** Detail-only: whether its agent CLI approves its own calls. Absent on the list. */
  agent_cli_self_approval?: LoopAgentCliSelfApproval
  // The loop's own server-local file dir — where brief/findings live and doc
  // deliverables (REPORT.md/MONITOR_LOG.md) land when no workspace is bound. The
  // cockpit roots its file tree + terminal here for no-workspace loops.
  files_dir?: string
  /** Where the WORKER's own files land (`loop.effective_dir`) — the bound workspace, the project's
   *  context dir, or the workspace root. Not `files_dir` for a goal/general loop, whose deliverable
   *  never goes to the loop dir; the cockpit names this directory so a result is findable.
   *  Detail + snapshot only. */
  work_dir?: string
  max_cycles: number; max_cost_usd?: number; deadline_secs?: number; idle_secs: number
  stop_reason?: string
  success_criteria: string | null
  status: UnifiedLoopStatus; total_cycles: number; error_message: string | null
  created_at: number; started_at: number | null; completed_at: number | null; elapsed_seconds?: number
  /** When the loop's newest cycle ran, in epoch seconds; `null` before its first. The list and the
   *  detail carry it, whichever home backs the loop. */
  last_cycle_at?: number | null
  project_id?: string
  tasks_project_id?: string; task_list_ids?: Record<string, string>; linked_task_ids?: string[]; session_key?: string
  // Attached by the redacted view (detail) — empty for kinds that don't produce them.
  // A finding is goal-shaped OR code-shaped (union, not intersection — they have
  // conflicting `evidence` types: goal string vs code unknown), keyed by loop.kind.
  findings?: (LoopFinding | CodeFinding)[]; verdicts?: LoopVerdict[]; marginal_scores?: number[]
  nudges?: LoopNudge[]; pending_question?: LoopQuestion | string | null; declined?: LoopDeclinedCycle[]
  /** While incident mode holds a `running` loop, the sentence that says so (`loop.held_reason`);
   *  `''` otherwise. The status stays `running` — `effectiveLoopStatus` reads this to say "Held". */
  held?: string
  // Feedback signal: the producer the finding thumbs attribute to
  // (("loop_judge", kind) — per-kind, each kind carries its own brief/rubric).
  feedback_producer?: FeedbackProducer
  // Everything kind-specific. goal: {goal_type, granularity, sub_goals, deliverables,
  // rubric, ratchet_mode, verify_command, execution_plan}. code: {entry_stage,
  // project_kind, verify_command, test_command, queued_task_ids}. design:
  // {token_overrides, targets, exports}. general: {verify_command}.
  kind_config: Record<string, unknown>
  /** Code-kind detail only: host-local diagnostics, computed and never persisted. */
  command_runnability?: CodeCommandRunnability
  /** The revision a spec write carrying the plan, a capability list or `kind_config` names in
   *  `If-Match` (`saveULoopSpec`, `lib/staleWrite.ts`): a digest of the editable spec as this
   *  REDACTED view shows it. Absent on a run-backed loop, which has no spec to save. */
  revision?: string
}
// The normalized classify result the kind-aware /api/loops/classify returns — the
// composer/Plan-Review consumes it + the create body can fold it back in (the whole
// kind_config round-trips).
export interface UnifiedLoopClassification {
  kind: LoopKind; title?: string; summary?: string; classified?: boolean
  intake_rigor?: string; execution: 'solo' | 'multi_agent'; roster?: RosterMember[]; strategy_id?: string
  // The planner's rationale for its picks, surfaced on Plan Review (e.g. RigorChip
  // tooltip). entry_reason is code-only; rigor/strategy_reason are common.
  rigor_reason?: string; strategy_reason?: string; entry_reason?: string
  clarifying_questions?: string[]; suggested_skill_ids?: string[]; suggested_workflow_ids?: string[]
  marketplace_suggestions?: SkillSearchResult[]; success_criteria?: string
  plan?: LoopPhase[]; kind_config: Record<string, unknown>
}

// Guided decomposition (grill's `tree` shape) — the richer intake behind
// `intake_rigor='thorough'`: 2-4 phases of clarifying questions that build on one
// another, memory-checked so the agent doesn't re-ask what it already knows about
// you. Returned by POST /api/loops/{id}/grill-tree; the FE walks the phases + folds
// the answers into the task at launch (persisted in kind_config.grill_phases).
// A phase step is `{title, prompt}` from the grill `tree` normalizer today; the OPTIONAL typed
// fields mirror `workflows/grill_protocol.Question` (kind | choices | recommended | required) so
// the QuestionSlider stepper renders the richer deep-rigor Round with no shim when a planner emits
// it. Absent fields default to a required freeform text question (the tree shape's behavior).
export interface GrillPhaseStep {
  title: string; prompt: string
  kind?: 'text' | 'choice' | 'slider' | 'boundary'
  choices?: string[]; recommended?: string; required?: boolean
  min?: number; max?: number; step?: number
}
export interface GrillPhase { title: string; description: string; steps: GrillPhaseStep[] }
export interface GrillTreeResult { phases: GrillPhase[]; memory_hits: number }

/** What `POST /api/loops` answers for a kind that has been PORTED onto the workflows
 *  engine: the create STARTED a run, so there is no loop row — nothing to fetch
 *  by id, nothing to `start`, and `#/loops/<id>` would render a not-found cockpit. The
 *  run cockpit (`#/workflows/runs/<run_id>`) is the surface that can show it.
 *
 *  Deliberately NOT shaped like `Loop`. A run-backed create cannot honestly answer a loop
 *  view: a loop view describes a `ready` row with ~30 fields the caller then starts, and a
 *  run has neither the row nor the `ready` state — it is already driving. */
export interface CreatedLoopRun {
  run_id: string
  /** The run's status as the service reported it — `running` on a launched run. */
  status: string
  blocking: boolean
  kind: LoopKind
}
export type LoopCreateResult = Loop | CreatedLoopRun
/** Narrow a create response by its BODY, never by the kind that was requested. Which kinds
 *  are run-backed is the backend's `PORTED_LOOP_KINDS` to decide and it grows one kind at a
 *  time; a call site that branched on `kind === 'general'` would break silently the day the
 *  next kind is ported, which is exactly the coupling the frozenset exists to avoid. */
export function isCreatedLoopRun(created: LoopCreateResult): created is CreatedLoopRun {
  return 'run_id' in created
}

// The stepwise SDLC planning walkthrough — an ordered list of steps the planner
// designs for the target; each produces an artifact the user approves or comments on.
export type PlanStepStatus = 'pending' | 'running' | 'awaiting_review' | 'approved'
export interface PlanStep {
  id: string; kind: string; title: string; objective?: string
  status: PlanStepStatus
  artifact?: Record<string, unknown>
  comments?: { text: string; at: number }[]
  /** Why this step's last pass produced no draft (the planner ran out of time, or wrote a file
   *  that could not be read); '' once a new pass starts or a draft lands. */
  error?: string
  /** The revision an edit of this step's markdown names (`lib/staleWrite.ts`) — a digest of the
   *  draft as read, so an edit of a draft a redraft replaced is refused, not saved over it. */
  revision?: string
  /** The revision an approval of this step names: of the whole step as its review shows it, so a
   *  step changed after it was read is not approved as it now is (`409 stale_write`). */
  review_revision?: string
}
/** What a loop waiting on its owner asks (`loop/files.write_question`): the question, why it is
 *  asked, and — when a spend ceiling refused its next call — `spend_cap` with the Settings page
 *  (`settings`, a route id) the ceiling is changed on. Then `question` is the refusal's sentence
 *  and there is nothing to answer: the owner lifts the cap or waits for it to reset, and resumes. */
export interface LoopQuestion {
  question: string; why?: string; merge?: LoopMergeWaiting; spend_cap?: boolean; settings?: string
  /** A finished task's work that conflicts with the workspace's branch: nothing of it was merged, and
   *  the loop waits for its owner to redo the task, resolve the conflict themselves, or drop the work. */
  conflict?: LoopMergeConflict
  /** The loop waits because its owner ended a cycle with a Deny (`LoopWatchdog.hold_after_decline`). */
  declined?: boolean
  /** The loop waits because its worker ran a cycle without tools (`LoopWatchdog.hold_without_tools`):
   *  `question` names the model and what to choose instead, and there is nothing to answer. */
  no_tools?: boolean
}

/** A cycle its owner ended with a Deny, which wrote no finding (`files.get_declined_cycles`): the
 *  sentence the loop's page shows, and the steps they declined. */
export interface LoopDeclinedCycle { cycle: number; task_id: string; reason: string; declined: string[]; ts?: string }

export interface PlanSession {
  project_id: string; created_at: number; steps: PlanStep[]
  /** Epoch SECONDS of the session's last real progress (a step transition, an artifact,
   *  a comment) — stamped server-side. Stall detection reads this instead of the client's
   *  mount time, so the verdict survives a reload. Absent on a session written before the
   *  field existed; the backend backfills it from `created_at` on read. */
  updated_at?: number
  // Set when a design pass ran but produced no usable steps — the walkthrough shows
  // a failed state + explicit Retry instead of silently re-spawning a fresh pass.
  design_error?: string
  /** Set while the walkthrough is paused rather than failed: `by: 'spend_cap'` when a spend
   *  ceiling refused the planner, with the Settings page (`settings`, a route id) the ceiling is
   *  changed on. The reason is the step's `error` (or `design_error`); no pass runs until Resume. */
  paused?: { by?: string; settings?: string }
}
/** A CHAT's binding to that same walkthrough. `awaiting_step_id` is the server's
 *  own derivation of "the review gate is open" — the client never recomputes it from
 *  step statuses, so the gate the UI shows and the gate the tool guard enforces agree.
 *  `binding` carries the chat-side attachment record (the task mode to restore, and
 *  whether a mid-turn activation parked a run). */
export interface ChatPlanWire {
  session: PlanSession | null
  binding: { resume_task_mode?: string; parked?: boolean; parked_messages?: number; after_turn?: boolean }
  awaiting_step_id: string
  task_mode: TaskMode
}

export type ApprovalMode = 'normal' | 'trust' | 'trust_reads' | 'yolo'
// Task mode — orthogonal to approval: gates WHICH tools run + how the agent frames
// the work (Plan moved here from the approval enum). See /api/chat/task-mode.
export type TaskMode = 'agent' | 'ask' | 'plan' | 'build'
export type ReasoningEffort = '' | 'low' | 'medium' | 'high' | 'max'
export type MemoryMode = 'persistent' | 'incognito' | 'temporary'

/** One part of what fills a chat's context, as the gateway measured it where the request is
 *  assembled (`context_parts.parts_said`): its kind, its tokens, and the action that frees it. A
 *  kind the gateway did not measure is absent. */
export interface ContextPart {
  kind: 'instructions' | 'memory' | 'files' | 'conversation' | 'tool_results'
  tokens: number
  action: 'tools' | 'memory' | 'files' | 'compact'
}

export interface NudgeLoop {
  id: string; session_name: string; message: string; idle_secs: number
  max_cycles: number; cycle_count: number; active: boolean
  last_fire_ts: number; created_ts: number
}

// ── files + artifacts ──
export interface FsEntry {
  name: string; path: string; is_dir: boolean; size?: number; mtime?: number
  /** This directory is a git repo ROOT (validated server-side, gitdir included). The
   *  listing hides `.git`, so this is the only way a client can tell a checked-out project
   *  from an ordinary folder — without it the explorer's git surface is invisible from the
   *  default view, since no root tab is itself a repo (#428). Always false for files. */
  repo?: boolean
}
export interface FsRoot { label: string; path: string; name: string; is_dir: boolean }
export interface FileListResp { roots: FsRoot[]; entries: FsEntry[]; path: string }
export interface GitStatusResp { repoRoot: string; branch: string; statuses: Record<string, string> }
export interface ContentMatch { file: string; line: number; col: number; preview: string }
export interface ContentSearchResp { results: ContentMatch[]; engine: 'rg' | 'python'; truncated: boolean }

// Mirrors the backend's ALLOWED_KINDS (artifacts/models.py). The office/PDF kinds and
// `video` were missing here, so `artifactKindMeta` fell through to its first entry and
// every generated .docx/.xlsx/.pptx/.pdf/.csv/video displayed as a "Widget".
export type ArtifactKind = 'widget' | 'html' | 'react' | 'markdown' | 'svg' | 'json' | 'text' | 'infographic' | 'document' | 'image' | 'csv' | 'docx' | 'xlsx' | 'pptx' | 'pdf' | 'video'
export type ArtifactSource = 'chat' | 'cron' | 'subagent' | 'manual' | 'import'
// ── Dashboard-as-views registry ──
// A view is ordered tile REFS + size hints — NEVER coordinates (the retired grid's
// lesson). A tile ref is `core:<widget>` (a hard-imported first-party widget) or
// `artifact:<slug>` (a pinned artifact tile). `added_by:agent` rows are PROPOSALS
// that render with an accept/dismiss chip.
export type TileSize = 's' | 'm' | 'l' | 'full'
// The layout/data split. `skeleton` is a SEPARATE artifact holding
// the `{{...}}` body; the tile's own `ref` holds the rendered projection. `mode: 'ttl'` is the
// pre-substrate cadence; `view` (a bound trigger) arrives.
export interface TileDataNode { id: string; provider: string; config: Record<string, unknown> }
export interface TileRefresh { mode: 'manual' | 'ttl'; ttl_secs: number; skeleton: string; data: TileDataNode[] }
export interface DashboardTile { ref: string; size: TileSize; order: number; added_by: 'user' | 'agent'; refresh: TileRefresh }
export interface DashboardView { id: string; name: string; icon?: string | null; nav_pinned: boolean; preset: boolean; tiles: DashboardTile[] }
// One `tile_refreshed` ledger row. `tokens`/`cost_usd` are stated, not inferred: a
// header that had to guess "free" from a missing field could not tell a zero-cost refresh
// from an unrecorded one.
export interface TileNodeOutcome { id: string; provider: string; ok: boolean; error: string; duration_ms: number }
export interface TileRefreshRow {
  kind?: string; event_id?: string; ts?: string; ok?: boolean
  tokens?: number; cost_usd?: number; duration_ms?: number
  nodes?: TileNodeOutcome[]; version?: number; rendered_bytes?: number; error?: string
}
export interface TileRefreshResult { refreshed: boolean; reason: string; ok: boolean; nodes: TileNodeOutcome[]; row: TileRefreshRow }
// The L2 user/agent surface overlays. DATA, never code: a
// `body` holding the genui DSL plus optional `define`d composites, both of which are
// references to already-registered component names. Refusals ride along on the SAME 200
// as the accepted overlays — a refused overlay the user cannot see is an invisible failure.
export interface SurfaceOverlayDefine { name: string; description: string; body: string }
export interface SurfaceOverlayDoc { file: string; surface: string; title: string; body: string; define: SurfaceOverlayDefine[] }
export interface SurfaceOverlayError { code: string; what: string; why: string; fix: string; suggestions: string[] }
export interface SurfaceOverlayRefusal { file: string; error: SurfaceOverlayError }
export interface SurfaceOverlayPayload { overlays: SurfaceOverlayDoc[]; refusals: SurfaceOverlayRefusal[]; dir: string }

export type ArtifactEventType = 'created' | 'edited' | 'iterated' | 'referenced' | 'reverted'
export interface ArtifactEvent {
  ts: string; type: ArtifactEventType; by: string; session_id: string
  version: number; from_version: number; metadata: Record<string, unknown>
}
/** Why a file-backed artifact's link missed its file (`artifacts/models.py`'s LINK_WORDS). */
export type LinkMissed = 'outside' | 'missing' | 'unreadable' | 'unwritable'

export interface Artifact {
  slug: string; name: string; kind: ArtifactKind; source: ArtifactSource
  description: string; tags: string[]; version: number
  created_at: string; updated_at: string
  content?: string | null; events: ArtifactEvent[]
  // live_dirty pairs with `content`: both are computed per read by get(), so a
  // LIST row carries neither (the server omits them — a list-shaped live_dirty
  // was a fabricated False, #630). Present only on content-bearing responses.
  source_path: string; live_dirty?: boolean; project_id?: string
  /** Why this read could not follow the file `source_path` names, so `content` is the saved
   *  copy; "" when it followed or there is none. Computed per read, like `live_dirty`. */
  source_unfollowed?: LinkMissed | ''
  /** On a save's answer only: why the save did not write that file. The save is kept as the
   *  artifact's own copy. */
  source_unwritten?: LinkMissed
  // Optional library collection label. "" = uncollected.
  collection?: string
  /** Frozen record: the server refuses every content mutation on it (today only
   *  shared chat transcripts). Read here so the UI stops OFFERING an edit rather than
   *  letting the user type into an editor whose save always 400s. */
  readonly: boolean
  /** Content-bearing responses only: the revision of `content` as this response carries it —
   *  what a body save names as its base (`saveArtifactBody`). Not `version`: a plain save cuts
   *  no version, so the version cannot tell a changed body from an unchanged one. */
  content_revision?: string
}

// ── the document model the editor edits ──
// Mirrors `personalclaw/documents/model.py` field for field. Every field is REQUIRED
// here even though the server defaults them, because this same shape is posted BACK and
// `document_from_dict` is strict — an optional field a UI forgot to echo would be a
// silently dropped run/style, which is the exact fidelity failure the editor exists to
// prevent. `loss` is the report the parse produced: what the model could not hold.
export interface DocumentRun { text: string; bold: boolean; italic: boolean; code: boolean; link: string }
export interface DocumentParagraphStyle {
  align: string; space_before_pt: number; space_after_pt: number; line_spacing: number
  // `first_line_indent_pt` is the one field where a NEGATIVE value is meaningful
  // (a hanging indent), so a control must not clamp it at zero.
  indent_left_pt: number; indent_right_pt: number; first_line_indent_pt: number
  keep_with_next: boolean
}
export interface DocumentCell { runs: DocumentRun[]; text: string; bold: boolean; align: string }
/** Margins are PER EDGE and in points. A single margin could not express the
 *  asymmetric geometry every real template ships, which made every generated document
 *  parse as lossy. `size` is a closed set — see `ui/content/documentPage.ts`. */
export interface DocumentPageSetup {
  size: string; orientation: string
  margin_top_pt: number; margin_bottom_pt: number
  margin_left_pt: number; margin_right_pt: number
  header_text: string; footer_text: string; page_numbers: boolean
}
export interface DocumentBlock {
  kind: 'heading' | 'paragraph' | 'bullets' | 'numbered' | 'table' | 'image' | 'pagebreak' | 'code'
  text: string; level: number; items: string[]; rows: string[][]
  artifact_slug: string; runs: DocumentRun[]; cells: DocumentCell[][]
  style: DocumentParagraphStyle | null
}
export interface DocumentModelJson { title: string; blocks: DocumentBlock[]; page: DocumentPageSetup | null }
/** One thing the parse could not represent — `where` locates it, `detail` names it. */
export interface DocumentLossItem {
  kind: string; detail: string; where: string
  block_index: number; paragraph_ordinal: number
}
/** `lossless` and `summary` are the SERVER's verdict, carried beside the items on
 *  purpose (`LossReport.to_dict`'s own note): a client that re-derived lossless as
 *  `items.length === 0` is right today and wrong the first time a purely informational
 *  item is added. So the editor reads these — it never recomputes them. */
export interface DocumentLossReport {
  lossless: boolean; kinds: string[]; summary: string; items: DocumentLossItem[]
}
export interface DocumentModelResponse {
  slug: string; kind: string; version: number; mime: string
  model: DocumentModelJson; loss: DocumentLossReport
}

// ── the spreadsheet model ────────────────────────────────────────────────────
// Mirrors `personalclaw/documents/model.py`'s sheet half field for field, and every
// field is REQUIRED here for `DocumentModelJson`'s reason: this shape is posted BACK and
// `sheet_from_dict` is strict, so a field the UI forgot to echo is a dropped format.
//
// `value` and `formula` are SEPARATE, and that is the fidelity: a cell holds either a
// literal or an expression, and the file format distinguishes them. A single text field
// would force a guess, and the guess is wrong in both directions — `"=SUM(A1)"` typed as
// a label becomes a formula, and a label like `"=TBD"` becomes `#NAME?` in Excel.
// `value` is the cached result when `formula` is set (usually null: the parse keeps
// formulas rather than cached values, and says so in the loss report).
export interface SheetCellJson {
  value: string | number | boolean | null
  formula: string
  number_format: string
  bold: boolean
  italic: boolean
  font_color: string
  fill: string
  align: string
}
/** One sheet. `column_widths` is dense and index-aligned (0 = the writer's default), and
 *  `merges` are A1-notation refs because that is what the format and a person both use.
 *  There is no `rows` here on purpose — the server derives the plain view from the cells,
 *  so the wire carries one representation of a cell and it cannot go stale. */
export interface SheetJson {
  name: string
  cells: SheetCellJson[][]
  column_widths: number[]
  merges: string[]
  frozen_header: boolean
}
export interface SheetModelJson { sheets: SheetJson[] }
export interface SheetModelResponse {
  slug: string; kind: string; version: number; mime: string
  model: SheetModelJson; loss: DocumentLossReport
}

// ── the deck model ───────────────────────────────────────────────────────────
// Mirrors `personalclaw/documents/model.py`'s deck half field for field, and every field
// is REQUIRED here for `DocumentModelJson`'s reason: this shape is posted BACK and
// `deck_from_dict` is strict, so a field the UI forgot to echo is a dropped slide layout.
//
// `level` is the fidelity this change is about: a bullet's indent DEPTH is a field of the
// content, not a rendering flourish. The writer used to pin it to 0, so every deck came
// out flat no matter what outline went in.
export interface DeckBulletJson { text: string; level: number }
/** Where a slide's shape sits, in inches. All zeros = "wherever the layout puts it", which
 *  the server leaves inherited rather than pinning — so a zeroed box is not a position at
 *  the top-left corner, it is the absence of an override. */
export interface DeckShapeBoxJson { left_in: number; top_in: number; width_in: number; height_in: number }
/** One slide. `layout` is a layout NAME (`DECK_LAYOUTS`), never an index — an index means
 *  a different thing in every template. `""` means "laid out from the content". */
export interface DeckSlideJson {
  title: string
  bullets: DeckBulletJson[]
  notes: string
  artifact_slug: string
  layout: string
  title_box: DeckShapeBoxJson
  body_box: DeckShapeBoxJson
}
/** `title` is the deck's COVER slide — the server reads a leading title slide back into
 *  this field and re-renders it as one, so editing it does not append a second cover.
 *  `width_in`/`height_in` are the slide size (0 = the template's own). */
export interface DeckModelJson { title: string; slides: DeckSlideJson[]; width_in: number; height_in: number }
export interface DeckModelResponse {
  slug: string; kind: string; version: number; mime: string
  model: DeckModelJson; loss: DocumentLossReport
}

/** One deployed artifact. `url` is the in-gateway path the artifact is served at —
 *  `/artifacts/serve/<slug>/<capability>/`, never a public URL: local-only deploy. The
 *  capability in it is what authorizes the page's own files (a sandboxed page's requests
 *  carry no session cookie), so the URL is the page's whole key: each deploy mints a new
 *  one and tear down revokes it. Use it as given; never build one. */
export interface ArtifactDeployment {
  slug: string
  entry: string
  created_at: string
  url: string
}

// One usage-ledger aggregate. `priced` is false when
// the group/window mixes a model with no price row → the cost is a partial, render
// "unpriced"/a partial marker, never a confidently-complete figure.
export interface UsageAgg {
  input_tokens: number; output_tokens: number
  cache_read_tokens: number; cache_creation_tokens: number
  cost_usd: number; turns: number; priced: boolean
  /** How much of each unit other than tokens the calls were billed for (`{image: 3}`): images,
   *  seconds of video, minutes of audio, characters of speech. */
  units?: Partial<Record<Exclude<ModelRateUnit, 'token'>, number>>
}

/** One row of the per-day spend fold (`GET /api/usage`).
 *
 *  Same money as `UsageAgg` above — both read the per-turn ledger — but this is the DURABLE per-day
 *  fold of it, grouped into the fixed `interactive|background|loop|eval|app` purpose vocabulary. It
 *  outlives the ledger JSONL's own trim, which is why it exists beside the rollup rather than
 *  instead of it.
 *
 *  Two disclosures, deliberately separate:
 *  · `estimated_share` — fraction of `dollars_est` that is a rate-table estimate rather than a
 *    provider-reported charge. 1.0 today for everything, so always render a "~".
 *  · `priced` / `unpriced_calls` — a model with no price row contributes 0 dollars, so a row with
 *    `priced: false` is a FLOOR. Never render it as "$0.00 spent". */
export interface UsageFoldRow {
  key: string
  calls: number
  tokens_in: number; tokens_out: number; tokens: number
  dollars_est: number
  estimated_dollars: number
  estimated_share: number
  unpriced_calls: number
  local_calls: number
  priced: boolean
}

/** A period of the gateway's local days, today included: the days the daily cap counts. `day` is
 *  today, `week` the last 7 days, `month` the last 30. Every usage read takes the same one, so
 *  the Usage page's tiles, tables and chart count the same days as the cap beside them. */
export type UsageWindow = 'day' | 'week' | 'month'

/** `GET /api/usage` — grouped rows + the window total + the per-day series behind the chart.
 *
 *  · `uncounted` — guarded model-call spend (`model_calls.jsonl`) that is NOT in any figure above:
 *    the calls no usage row names (a row keeps the `audit_id` of each call it counts, so a loop's
 *    inferences and a room's summaries are counted once, in the rows). Every call writes its row
 *    when it finishes, so these are the calls that did not: one that failed writes none. Render
 *    it as a stated exclusion; a surface that omits it silently is claiming a completeness the
 *    data lacks. `total_unpriced_calls` of them had no price, so `total_dollars_est` is a floor
 *    whenever it is above zero, never the whole of what they cost.
 *  · `app_sources` — which app names produced `app` turns (a census, not an error).
 *  · `unmapped` — rows that could not be attributed to a day at all; counted, never dropped.
 *  · `reachable_purposes` — the subset of the vocabulary a writer can produce today, so a UI can
 *    skip a row nothing can fill. */
export interface UsageFold {
  window: string
  group: string
  dates: string[]
  rows: UsageFoldRow[]
  total: UsageFoldRow
  series: Array<{ date: string; calls: number; dollars_est: number; tokens: number }>
  estimated_share: number
  unmapped: Record<string, number>
  app_sources: Record<string, number>
  uncounted: {
    calls: number
    total_calls: number
    total_dollars_est: number
    total_unpriced_calls: number
    by_use_case: Record<string, number>
  }
  reachable_purposes: string[]
}

/** One block of an agent's work: its model calls in one session, merged across the short gaps its
 *  tools ran in (`GET /api/agents/day`, `agent_day.py`). ISO times. */
export interface AgentDayBlock { start: string; end: string; session: string; source: string }
/** One agent's day: `agent` is `''` for the default agent; `before` is the end of its latest block
 *  earlier today, outside the window, `null` when none. */
export interface AgentDayEntry { agent: string; blocks: AgentDayBlock[]; before: string | null }
/** `GET /api/agents/day`: what each agent did in `[since, until)`, a day at most. `cut` counts the
 *  oldest blocks left out to keep to the read's block cap. */
export interface AgentDayRead { since: string; until: string; agents: AgentDayEntry[]; cut: number }

/** `GET /api/usage/budget` — today's spend as the daily cap counts it, and the cap.
 *
 *  The spend meter charges the model calls PersonalClaw makes on its own (automations, loops,
 *  subagents, background work) over the host's local day; chat turns are not metered. A cap of
 *  0 is unlimited. `cap_unreadable` means the configured cap could not be read, and the caps are
 *  then `null`. `unpriced_calls` counts today's metered calls that had no price: their dollars
 *  are not in `spent_dollars`, so the dollar figure is a floor whenever it is above zero. */
export interface UsageBudget {
  spent_dollars: number
  spent_tokens: number
  unpriced_calls: number
  max_dollars_per_day: number | null
  max_tokens_per_day: number | null
  cap_unreadable: boolean
  /** When the day the caps count ends: the host's next local midnight, as epoch seconds. */
  resets_at: number
}

/** A model's rate: USD per 1,000,000 tokens of each bucket of its calls. A cache rate that is
 *  `null` is not set, and cached tokens are then billed as plain input. */
export interface ModelRateFields {
  in_per_mtok: number
  out_per_mtok: number
  cache_read_per_mtok: number | null
  cache_write_per_mtok: number | null
}

/** What a model is billed in: per 1M tokens, per image, per second of video, per minute of audio
 *  or per 1M characters of speech (`routing.rates.UNITS`). */
export type ModelRateUnit = 'token' | 'image' | 'second' | 'minute' | 'character'

/** One price of an image model priced by size and quality: `size` is the largest image it covers
 *  (`WIDTHxHEIGHT`, `''` for any size) and `quality` the quality it is for (`''` for any). */
export interface ImageTier { size: string; quality: string; per_image: number }

/** A price in a unit other than tokens: one price per unit (`per_unit`), or an image model's
 *  prices by size and quality (`tiers`, with the size and quality a call that names none is made
 *  at). */
export interface UnitRateFields {
  per_unit: number | null
  tiers: ImageTier[]
  default_size: string
  default_quality: string
}

/** A price to set (`PUT /api/models/rates`), in the unit the model is billed in. */
export type ModelRateBody =
  | ({ key: string; unit: 'token' } & ModelRateFields)
  | { key: string; unit: 'image'; per_image: number }
  | { key: string; unit: 'image'; tiers: ImageTier[]; default_size?: string; default_quality?: string }
  | { key: string; unit: 'second'; per_second: number }
  | { key: string; unit: 'minute'; per_minute: number }
  | { key: string; unit: 'character'; per_mchar: number }

/** A price you set in Settings, as `GET /api/models/rates` lists it: its unit, its price in it and
 *  the day you set it (`recorded`, `''` for one set before the day was kept). */
export type ModelRateRow =
  | ({ key: string; unit: 'token'; recorded: string } & ModelRateFields)
  | ({ key: string; unit: Exclude<ModelRateUnit, 'token'>; recorded: string } & UnitRateFields)

/** Where the rate a model's calls are counted at comes from: your price (`overlay`), the known $0
 *  of a model this machine serves itself (`local`), the provider app's own (`app_default`) or
 *  PersonalClaw's shipped table (`builtin`). `''` when nothing prices the model. */
export type ModelRateSource = '' | 'overlay' | 'local' | 'app_default' | 'builtin'

/** A rate and where it comes from: its tier (`source`), whose price it is (`vendor`: the model
 *  maker for the table, the app's provider type for an app), its date (`recorded`: the day the
 *  table recorded its row, or the day you set yours) and the table row it was found as
 *  (`priced_as`), with its fields in its unit. */
export type ModelRateProvenance = {
  source: ModelRateSource
  vendor: string
  recorded: string
  priced_as: string
  /** `''` when nothing prices the model. */
  unit: ModelRateUnit | ''
  in_per_mtok: number | null
  out_per_mtok: number | null
  cache_read_per_mtok: number | null
  cache_write_per_mtok: number | null
} & UnitRateFields

/** `GET /api/models/rates` — Settings → Usage → Model prices.
 *
 *  · `rates` — the prices set here, one per key: a `provider:model` ref, a pattern over refs
 *    (`anthropic:claude-*`) or a model name alone, which prices it whoever serves it, each in the
 *    unit the model is billed in.
 *  · `models` — each model a use is bound to, and each one spent on in the last 30 days, with the
 *    rate its calls are counted at, in its `unit`, and where it comes from (`ModelRateProvenance`).
 *    `priced: false` means nothing prices it: its rate fields are `null`, its calls count toward no
 *    dollar figure (each figure says how many it leaves out), and a daily dollar cap refuses them.
 *    Under a price of yours, `default` is the price resetting yours brings back (`null` when nothing
 *    else prices the model); otherwise it is `null`.
 *  · `unreadable` — why `config.json`, where your prices are kept, could not be read, when it could
 *    not: no price you set is in effect, and setting one here is refused until it is fixed. */
export interface ModelRatesView {
  rates: ModelRateRow[]
  models: Array<{
    ref: string
    priced: boolean
    default: ModelRateProvenance | null
  } & ModelRateProvenance>
  unreadable: string
}

/** A request you are waiting for while the local model it needs is busy
 *  (`GET /api/models/waits`, `guardrails.local_queue` on the gateway).
 *
 *  · `step` — what is waiting, as you read it ("Analyzing the task").
 *  · `session` — the chat whose turn is waiting, by its name; `''` when a page is.
 *  · `model` — the `"provider:model"` ref it waits for; `busy_with` — what that model is doing.
 *  · `next` — the ref it moves on to when the wait runs out, `''` when it has no other model.
 *  · `left_secs` — how long until then, as of the read; `null` when it waits as long as it takes. */
export interface ModelWait {
  id: string
  step: string
  session: string
  model: string
  busy_with: string
  next: string
  waited_secs: number
  left_secs: number | null
}

/** One per-model efficiency row for a (use_case, query_class) bucket.
 *  Observation only — the fold supplies
 *  n/success/feedback/cost, the audit tail supplies p50/p95 latency, and
 *  `on_frontier` = this ref is not dominated by another on (success↑, p50_ms↓,
 *  avg_cost_usd↓). `feedback`/latency are 0 when no signal has landed yet.
 *  `priced: false` means nothing has priced a call this model served: its cost is unknown,
 *  `avg_cost_usd` is then 0 and is no price — render it as unpriced, never as free. */
export interface TelemetryRow {
  ref: string
  n: number
  success: number
  feedback: number
  avg_cost_usd: number
  priced: boolean
  p50_ms: number
  p95_ms: number
  on_frontier: boolean
}

/** One use case's row in the routing policy table.
 *
 *  `mode` is the per-use-case lever (off | heuristic | learned), `pin` short-circuits
 *  ordering entirely ('local' | 'cloud' | a ref | ''), `candidates` are the refs actually
 *  bound to this use case (the router only ever REORDERS these — it never invents one),
 *  and `classes` holds any recorded per-query-class order with the `basis` that decided
 *  it, so the table can always explain itself. */
export interface RoutingPolicyRow {
  use_case: string
  mode: 'off' | 'heuristic' | 'learned'
  pin: string
  candidates: Array<{ ref: string; local: boolean }>
  classes: Record<string, { order: string[]; basis: Record<string, unknown> }>
  /** The revision of every class's order — recorded or not — which a reorder names, because it
   *  replaces the class's whole order (`setRoutingOrder`, `lib/staleWrite.ts`). */
  order_revisions: Record<string, string>
}

/** One pending routing PROPOSAL.
 *
 *  Measurement never rewrites the routing table: when the fold shows one bound model
 *  clearly beating another for a request kind, the change lands here and waits for a
 *  person. `current`/`proposed` are permutations of the same refs (a proposal reorders,
 *  it never adds or drops a binding), and `evidence` is what makes it reviewable without
 *  re-running anything — per-ref scores and sample counts, the floors that applied, the
 *  latency/cost deltas (promoted minus demoted, so negative is better) and audit ids
 *  that correlate back to the actual calls. */
export interface RoutingProposal {
  id: string
  use_case: string
  query_class: string
  current: string[]
  proposed: string[]
  created_at: string
  status: string
  evidence: {
    n?: Record<string, number>
    scores?: Record<string, number>
    min_samples?: number
    hysteresis?: number
    cloud_quality_margin?: number
    p50_delta_ms?: number
    cost_delta_usd?: number
    sample_audit_ids?: string[]
  }
}

/** Build the ?since=&until=&session=&group_by= query for the usage endpoints
 *  (empty/absent params omitted). */
function _usageQuery(opts?: { since?: string; until?: string; window?: UsageWindow; session?: string; group_by?: string }): string {
  const p = new URLSearchParams()
  if (opts?.group_by) p.set('group_by', opts.group_by)
  if (opts?.window) p.set('window', opts.window)
  if (opts?.since) p.set('since', opts.since)
  if (opts?.until) p.set('until', opts.until)
  if (opts?.session) p.set('session', opts.session)
  const q = p.toString()
  return q ? `?${q}` : ''
}

// One installed pack's ledger record. `connector_markers` holds the
// `connector_missing:<name>` codes for skipped connectors; `setup_pending` gates the
// re-runnable "Finish setup" chip.
export interface InstalledPackRec {
  name: string
  version: string
  components: string[]
  connectors: Array<{ name: string; mode: string; server_name: string; marker: string; credentials_saved: string[]; error: string }>
  connector_markers: string[]
  setup_skill: string
  setup_pending: boolean
  installed_at: string
  // The ids of the pack's staged triggers, installed DISABLED. A non-empty list lets
  // the pack row offer "Add triggers to Automations" (`packTriggersDeploy`), which lands them in
  // the live store STILL disabled for the user to review and arm one at a time.
  staged_triggers?: string[]
  // The staged roster's rows: one per persona, each carrying its activation tier
  // (`always` | `phase-N` | `as-needed`). Present so a surface can offer the one-click deploy
  // and say which members it would leave dormant. Optional: a non-roster pack — and a ledger
  // row written before the field existed — both omit it.
  roster?: Array<{ slug: string; name: string; description: string; label: string; icon: string; color: string; activation: string; target: string }>
  // Which paths the pack claims ongoing ownership of, and the per-component
  // `{source, computedHash}` drift lock an update compares against.
  pack_owned?: string[]
  component_locks?: Record<string, { source: string; computedHash: string; path: string }>
}

// The result of adding a pack's staged triggers to Automations. Every `deployed` id lands
// in the live store DISABLED — the user arms each in Automations (`#/triggers`); the deploy never
// arms one. `skipped` names any staged file too broken to run (reported, never raised).
export interface PackTriggersDeployRec {
  ok: boolean
  pack: string
  deployed: string[]
  skipped: string[]
}

// The one-click team-deploy result. Only the `always` tier is
// promoted into live `agents{}`: `deployed` are now selectable agents, `dormant` are the
// `phase-N`/`as-needed` rows installed-but-not-hired, and `missing` names an `always` row
// whose persona is gone from the store (reported, never silently dropped). Idempotent.
export interface PackRosterDeployRec {
  ok: boolean
  pack: string
  deployed: string[]
  dormant: string[]
  missing: string[]
}

// One Domain OS pack shipped in this build — the pack store's catalog row.
export interface BundledPackRec {
  name: string
  version: string
  displayName: string
  description: string
}

// One fingerprint rule's outcome, carrying the arithmetic behind its score. The
// card renders `declared_confidence` alongside `confidence` because the number only means
// something with its derivation next to it: confidence = declared × coverage, where coverage
// is how much of the rule (globs, signals) actually matched.
export interface FingerprintMatchRec {
  label: string
  confidence: number
  declared_confidence: number
  matched_globs: string[]
  matched_signals: string[]
  declared_globs: string[]
  declared_signals: string[]
  evidence: string[]
}

/** A project the pack-suggestion scan could not read, and why (`GET /api/packs/proposals`). */
export interface PackUnscannedRec { project_id: string; project: string; reason: string }

// A propose-only pack card. `inspect` is the dry-run report — what the pack
// WOULD install, computed with no writes. It is null when the scan was asked for without one
// (project-create keeps its latency independent of pack count) or when the plan failed to
// build, in which case `inspect_error` says why.
export interface PackProposalRec {
  project_id: string
  pack: string
  displayName: string
  description: string
  version: string
  confidence: number
  matches: FingerprintMatchRec[]
  files_scanned: number
  inspect: { name: string; version: string; blocked: boolean; needs_consent: boolean; components: Array<{ kind: string; orig_id: string; target_id: string; verdict: string }>; requirements: unknown[]; staged_triggers: string[] } | null
  inspect_error: string
}

// One component's update decision. `action` is `overwrite` (the only one that
// writes), `skip_not_pack_owned`, `skip_drift` (you edited it — kept), or `skip_unverifiable`.
export interface PackUpdateRec {
  pack: string
  from_version: string
  to_version: string
  applied: boolean
  components: Array<{ ref: string; action: string; reason: string; pack_path: string; home_path: string }>
  drift_notes: string[]
  overwritten: string[]
  skipped: string[]
}

// A pack uninstall (`packs/uninstall.py`). Every component ref lands in exactly one of `removed`,
// `kept` (with the reason — you edited it, or its recorded location is not where it installs) and
// `missing`. `in_use` is what was deployed from the pack and must go first; `servers` are the MCP
// servers its connectors configured, which stay.
export interface PackUninstallRec {
  pack: string
  version: string
  applied: boolean
  removed: string[]
  kept: Array<{ ref: string; reason: string }>
  missing: string[]
  in_use: Array<{ kind: 'agent' | 'automation'; id: string; name: string }>
  servers: string[]
}

// /rewind-to-turn. `action` is a closed set — "not_captured" is
// the honest case: the rewind will NOT restore the file and the UI must say so rather than
// implying success. Its `reason` says why: a backup that was skipped (credential-shaped, over
// the per-file cap, outside the chat's folders), or a change with no backup at all, `changed`,
// `created` or `deleted` (a shell command's, an agent CLI's edit made without asking). A
// restore or delete whose `reason` is `changed_before_backup` goes back only as far as the
// backup in its `turn`, because something with no backup changed the file first.
export interface RewindFileWire {
  path: string
  action: 'restore' | 'delete' | 'unchanged' | 'not_captured'
  turn: number
  reason: string
  current_size: number
  restored_size: number
  current_sha256: string
  restored_sha256: string
  diff: string
}
export interface RewindPreviewWire {
  session: string
  turn: number
  turns_affected: number[]
  warnings: string[]
  files: RewindFileWire[]
  notice?: string
}
export interface RewindApplyWire {
  ok: boolean
  turn: number
  restored: string[]
  deleted: string[]
  skipped: string[]
  errors: string[]
  safety_turn: number
  notice: string
  preview: RewindPreviewWire
}

// ── tasks: one window vs the whole set ───────────────────────────────────────────────────────
//
// Two different reads, and confusing them is what made the Tasks page quietly wrong. A WINDOW
// is right for a preview ("the 20 newest open tasks"). Anything that derives a dependency fact
// — the DAG's edges, the prerequisite picker's candidates, "what depends on this" — needs the
// COLLECTION, because each of those resolves a prerequisite id against the rows it happens to
// hold and reads one it cannot find as absent. Asking for no `limit` at all got the server's
// default of 50 and looked exactly like everything (#485).

export type TaskQuery = {
  project?: string
  task_list?: string
  status?: string
  limit?: number
  offset?: number
  mine?: boolean
}

export type TaskPage = {
  tasks: TaskItem[]
  /** Rows matching the filters — the whole set, not this window. */
  total: number
  /** Whether `total` is the whole truth: false when the gateway's own per-provider bound cut
   *  the match short, which a paging client cannot otherwise tell from exhaustion. */
  complete: boolean
  limit: number
  offset: number
  owner?: string
}

export type TaskCollection = {
  tasks: TaskItem[]
  total: number
  /** False when `tasks` is a window after all: either the gateway truncated, or this walk hit
   *  its own page bound. A caller that renders derived structure owes its reader this. */
  complete: boolean
  owner: string
}

/** Rows one request asks for while collecting. A request-size knob, not a cap. */
const TASK_PAGE = 500
/** Pages one collection will walk — 10,000 rows, matching the gateway's own per-provider
 *  bound. Also the termination guarantee against a server whose `total` it will not serve. */
const TASK_MAX_PAGES = 20

/** The `/api/tasks` query string. Shared by both reads, so a new filter cannot reach one and
 *  silently miss the other. */
function _taskQuery(opts: TaskQuery): string {
  const qs = new URLSearchParams()
  if (opts.project) qs.set('project', opts.project)
  if (opts.task_list) qs.set('task_list', opts.task_list)
  if (opts.status) qs.set('status', opts.status)
  // `!= null`, not truthiness: `offset=0` is a real first page, and dropping it would restart
  // the walk on every iteration.
  if (opts.limit != null) qs.set('limit', String(opts.limit))
  if (opts.offset != null) qs.set('offset', String(opts.offset))
  if (opts.mine) qs.set('mine', '1')
  const s = qs.toString()
  return s ? `?${s}` : ''
}

/** EVERY task matching the filters, by paging until the server says there is no more. */
async function _collectTasks(
  opts: Omit<TaskQuery, 'limit' | 'offset'> = {}
): Promise<TaskCollection> {
  const tasks: TaskItem[] = []
  let total = 0
  let owner = ''
  for (let page = 0; ; page++) {
    const res = await get<TaskPage>(
      `/api/tasks${_taskQuery({ ...opts, limit: TASK_PAGE, offset: tasks.length })}`
    )
    total = res.total
    owner = res.owner ?? owner
    tasks.push(...res.tasks)
    // The gateway stopped short of its own match; pass that on rather than presenting a window
    // as everything.
    if (!res.complete) return { tasks, total, complete: false, owner }
    // Exhausted. The empty-page half is not redundant: it terminates against a server whose
    // `total` exceeds what it will actually serve.
    if (res.tasks.length === 0 || tasks.length >= total) {
      return { tasks, total, complete: true, owner }
    }
    if (page + 1 >= TASK_MAX_PAGES) return { tasks, total, complete: false, owner }
  }
}

/** `GET /api/sessions/search`: the matches, and how much of the history they come from.
 *  Everything but `sessions` is absent when no search ran (a query under two characters). */
export interface SessionSearchAnswer {
  sessions: Array<{ key: string; title?: string; messages?: number; snippet?: string }>
  /** Which path answered: the index, a direct read of the transcripts, or both. */
  source?: 'index' | 'scan' | 'index+scan'
  /** How many chats the answer looked in whole, of how many there are. */
  searched?: { chats: number; of: number }
  /** Whether it looked in every chat whole. `false` while the search index is still being built,
   *  when a chat is longer than the index keeps, or — with no index — when only the newest were
   *  read; asking again with `rest` reads the others directly. A partial answer is never shown as
   *  a complete one. */
  complete?: boolean
  /** The search index's own count of the chats it holds as they are (`indexed` of `of`), and of
   *  those it holds only the beginning of (`long`); `null` when there is no index. */
  index?: { indexed: number; of: number; building: boolean; long: number } | null
  /** How many chats matched, of those searched — more than `sessions` lists when there were
   *  more matches than the answer's limit. */
  matched?: number
}

export const api = {
  // agents & providers
  agentsInstalled: () => get<AgentDef[]>('/api/agents/installed'),
  // saved agent definitions (what goal loops validate their worker agent against)
  savedAgents: () => get<{ agents: Array<{ name: string; description?: string; model?: string }> }>('/api/agents').then((d) => d.agents),
  // full native-agent CRUD (the Agents builder): returns the complete profiles + default
  agents: () => get<{ agents: SavedAgent[]; default_agent: string }>('/api/agents'),
  // An agent's `approval_mode` is the approval policy stored per agent, and its tool list what it may
  // call: a looser mode or a wider list is asked for exactly like a looser config field
  // (`securityConsent.ts`).
  createAgent: (body: Record<string, unknown>) =>
    withSecurityConsent((c) => post<{ ok: boolean }>('/api/agents', c ? { ...body, confirm: true } : body)),
  // The editor saves the WHOLE profile it painted, so the save names the revision the list reported
  // for it (`SavedAgent.revision`) — the consent resend too — and a stale copy is refused with
  // `409 stale_write` instead of reverting a change made since (`lib/staleWrite.ts`).
  // `warnings`: entries of the tool list of an agent on an agent CLI that match no PersonalClaw tool
  // a CLI is offered, so they let it call nothing (the save stands).
  updateAgent: (name: string, body: Record<string, unknown>, base: string) =>
    withSecurityConsent((c) => put<{ ok: boolean; revision: string; warnings?: string[] }>(`/api/agents/${encodeURIComponent(name)}`,
      c ? { ...body, confirm: true } : body, basedOn(base))),
  // One field alone — the reserved agents' model picker — is the edit the user made, so the gateway
  // takes it with no base: there is no copy of anything else in it to go stale.
  setAgentModel: (name: string, model: string) =>
    put<{ ok: boolean; revision: string }>(`/api/agents/${encodeURIComponent(name)}`, { model }),
  deleteAgent: (name: string) => del(`/api/agents/${encodeURIComponent(name)}`),
  setDefaultAgent: (name: string) => put<{ ok: boolean; default_agent: string }>('/api/config/default-agent', { agent: name }),
  // Agent routing — suggestion-suppression endpoints. The suggestion
  // itself arrives as a `routing_suggestion` WS push; these manage dismiss/mute state.
  routingDismiss: (agent: string) => post<{ ok: boolean; count: number; muted: boolean }>('/api/agents/routing/dismiss', { agent }),
  routingUnmute: (agent: string) => post<{ ok: boolean }>('/api/agents/routing/unmute', { agent }),
  routingStatus: () => get<{ enabled: boolean; muted: string[]; dismissals: Record<string, { count: number; last_dismissed_at: number }> }>('/api/agents/routing/status'),
  // Cost/token usage. `session` scopes to one chat
  // (the header chip); `window` is a period of the gateway's local days, the days the daily cap
  // counts (the Usage panel's Today/7d/30d); `since`/`until` bound any other span.
  // `priced=false` ⇒ the window mixes a model with no price row, so the total is a
  // partial (render "unpriced" / a partial marker — never a confidently-complete $).
  usageTotals: (opts?: { session?: string; window?: UsageWindow; since?: string; until?: string }, read: ReadOptions = {}) => get<{ session: string; totals: UsageAgg }>(`/api/usage/totals${_usageQuery(opts)}`, read),
  usageRollup: (opts?: { group_by?: 'model' | 'source' | 'agent' | 'provider' | 'day'; window?: UsageWindow; since?: string; until?: string; session?: string }) => get<{ group_by: string; rows: Array<UsageAgg & Record<string, string>> }>(`/api/usage/rollup${_usageQuery(opts)}`),
  // Today's spend as the daily cap counts it, beside that cap: the only numbers the Usage page
  // may set side by side (the ledger totals above include chat turns, which no cap covers).
  usageBudget: () => get<UsageBudget>('/api/usage/budget'),
  /** `GET /api/agents/day`: each agent's blocks of work in `[since, until)`, read off its model calls. */
  agentsDay: (since: string, until: string) =>
    get<AgentDayRead>(
      `/api/agents/day?since=${encodeURIComponent(since)}&until=${encodeURIComponent(until)}`),
  // The prices model calls are counted at (Settings → Usage → Model prices). A price set here is
  // what the dollar caps, the Usage page and cost-aware routing count the model's calls at, from
  // the next call on. Each write changes ONE rate, so it names no revision.
  modelRates: () => get<ModelRatesView>('/api/models/rates'),
  setModelRate: (rate: ModelRateBody) =>
    put<ModelRatesView>('/api/models/rates', rate),
  clearModelRate: (key: string) => del(`/api/models/rates?key=${encodeURIComponent(key)}`),
  // The requests you are waiting for while a local model is busy, and moving one on to its next
  // model now. A `refresh` frame naming `model_waits` says the list changed.
  modelWaits: () => get<{ waits: ModelWait[] }>('/api/models/waits'),
  moveOnModelWait: (id: string) =>
    post<{ ok: boolean }>(`/api/models/waits/${encodeURIComponent(id)}/move-on`, {}),
  // The per-day spend fold: the same per-call ledger grouped by purpose and day, plus a
  // census of the guarded model calls no row counts. Read-only, derived on request; a deleted
  // fold self-heals.
  usageFold: (opts?: { window?: UsageWindow; group?: 'model' | 'provider' | 'purpose' }) => {
    const p = new URLSearchParams()
    if (opts?.window) p.set('window', opts.window)
    if (opts?.group) p.set('group', opts.group)
    const q = p.toString()
    return get<UsageFold>(`/api/usage${q ? `?${q}` : ''}`)
  },
  // Per-model routing efficiency for one (use_case, query_class) bucket.
  // BOTH params are required (a missing either
  // is a 400); `rows` may be empty for a bucket with no telemetry yet. Read-only —
  // this only visualizes; nothing here changes routing. The Routing & Efficiency
  // settings panel renders it.
  modelsTelemetry: (opts: { use_case: string; query_class: string }) =>
    get<{ use_case: string; query_class: string; rows: TelemetryRow[] }>(
      `/api/models/telemetry?use_case=${encodeURIComponent(opts.use_case)}&query_class=${encodeURIComponent(opts.query_class)}`,
    ),
  // The routing POLICY table: one row per routed use case with its mode, pin,
  // bound candidates and recorded per-class orders. Read-only view; the three user
  // levers write through setRoutingPolicy. Both are fail-open server-side — an
  // unreadable table returns an empty list rather than an error, so the tab renders
  // "no opinion yet" instead of blanking.
  routingPolicy: () =>
    get<{ enabled: boolean; use_cases: RoutingPolicyRow[] }>('/api/models/routing-policy'),
  // Set ONE single-valued lever at a time (mode or pin). Fields are applied only when present, so
  // a client never reverts a control it didn't render.
  setRoutingPolicy: (body: {
    use_case: string
    mode?: 'off' | 'heuristic' | 'learned'
    pin?: string
  }) => put<{ ok: boolean; use_case: string; applied: string[] }>('/api/models/routing-policy', body),
  // A class's order is written WHOLE, so it names the revision of the order it was built from
  // (`order_revisions[queryClass]` from the same read); an order another tab or an accepted
  // proposal changed since is refused with `409 stale_write` rather than put back.
  setRoutingOrder: (useCase: string, queryClass: string, order: string[], base: string) =>
    put<{ ok: boolean; use_case: string; applied: string[]; order_revision: string }>('/api/models/routing-policy',
      { use_case: useCase, query_class: queryClass, order }, basedOn(base)),
  // The propose-don't-write review queue. `count` is the Routing tab's badge.
  // Fail-open server-side: an unreadable queue reads as empty rather than erroring.
  routingProposals: () =>
    get<{ count: number; proposals: RoutingProposal[] }>('/api/models/routing-proposals'),
  // Accept APPLIES the proposed order to the table with the proposal as its basis. `applied:false`
  // is a legitimate 200: the cell's order was set by hand, and a user decision is never
  // overwritten — `reason` is the sentence to show. Reject writes no table at all; it records a
  // suppression so the same finding cannot re-nag for routing.reproposal_cooldown_days.
  acceptRoutingProposal: (id: string) =>
    post<{ ok: boolean; applied: boolean; id: string; reason?: string }>(
      `/api/models/routing-proposals/${encodeURIComponent(id)}/accept`,
      {},
    ),
  rejectRoutingProposal: (id: string) => del(`/api/models/routing-proposals/${encodeURIComponent(id)}`),
  // full backend config (read the `agent` subtree for Agent defaults) + the
  // single-field PATCH (allowlisted dotted paths — see _EDITABLE_CONFIG).
  personalclawConfig: () => get<Record<string, any>>('/api/config/personalclaw'),
  // A write that LOOSENS a security setting is answered `400 confirmation_required`; the consent
  // step asks the owner in the gateway's words and resends (`securityConsent.ts`). `confirmed` is
  // for a surface that already asked its own question.
  patchConfig: (path: string, value: unknown, confirmed = false) =>
    withSecurityConsent((c) => patch<Record<string, any>>('/api/config/personalclaw',
      c ? { path, value, confirm: true } : { path, value }), confirmed),
  // A field holding a whole DOCUMENT (a list or an object) is replaced wholesale by a value write,
  // so the write names the revision the value was built from — `revisions[path]` in the same read
  // (`configDocument`). A copy that went stale is refused with `409 stale_write`, never saved over
  // what another tab or the gateway stored since (`lib/staleWrite.ts`).
  patchConfigDocument: (path: string, value: unknown, base: string, confirmed = false) =>
    withSecurityConsent((c) => patch<Record<string, any>>('/api/config/personalclaw',
      c ? { path, value, confirm: true } : { path, value }, basedOn(base)), confirmed),
  // One name into or out of a list of names, applied to what is stored when it lands — so it needs
  // no revision: adding or removing one entry cannot undo a change made elsewhere to another.
  patchConfigItem: (path: string, op: 'add' | 'remove', item: string, confirmed = false) =>
    withSecurityConsent((c) => patch<Record<string, any>>('/api/config/personalclaw',
      c ? { path, [op]: item, confirm: true } : { path, [op]: item }), confirmed),
  // A list-of-names field saved as the EDITS from `prev` to `next` — each name removed, then each
  // added, one write apiece — never as `next` itself, which is the page's copy and may be missing a
  // name another tab added since. Resolves with the list as stored after the last write (`prev` when
  // there was nothing to send).
  saveListEdits: async (path: string, prev: string[], next: string[], confirmed = false): Promise<string[]> => {
    let full: Record<string, any> | null = null
    for (const item of prev.filter((x) => !next.includes(x))) full = await api.patchConfigItem(path, 'remove', item)
    for (const item of next.filter((x) => !prev.includes(x))) full = await api.patchConfigItem(path, 'add', item, confirmed)
    const stored = full && path.split('.').reduce<any>((node, k) => node?.[k], full)
    return Array.isArray(stored) ? stored.filter((x): x is string => typeof x === 'string') : prev
  },
  // The document at `path` with the revision the same read reported for it.
  configDocument: <T>(path: string, fallback: T) =>
    get<Record<string, any>>('/api/config/personalclaw').then((c): Revisioned<T> => ({
      value: (path.split('.').reduce<any>((node, k) => node?.[k], c) ?? fallback) as T,
      revision: String(c?.revisions?.[path] ?? ''),
    })),
  // `agent.yolo` has a writer of its own because turning it ON carries the owner's consent: the
  // PATCH refuses `value: true` without `confirm: true` (400 `confirmation_required`). Call it only
  // through `pages/settings/agentYolo.ts`'s `setAgentYolo`, which asks first — `yoloOneWriter.test.ts`
  // fails any other caller. OFF sends no flag: revoking the bypass never needs consent.
  setAgentYolo: (on: boolean) => patch<Record<string, any>>('/api/config/personalclaw',
    on ? { path: 'agent.yolo', value: true, confirm: true } : { path: 'agent.yolo', value: false }),

  // ── Companion apps ──
  // The LIVE state of the LAN advertiser, which is not the same question as whether
  // companion.discovery_enabled is set: a loopback-only gateway advertises nothing by
  // design. `detail` is the sentence to show — the backend owns the wording so this
  // surface never invents a second one for a state it does not own.
  companionDiscovery: () => get<CompanionDiscovery>('/api/companion/discovery'),
  /** The buddy's effective policy: its knobs and the notification posture its alerts follow. */
  buddyPolicy: () => get<BuddyPolicy>('/api/buddy/policy'),
  // ── The device registry ──
  // Settings → Devices is the ONLY device list in the product — every browser, paired device
  // and token signed in, not only the paired ones — and other surfaces link here rather than
  // growing a second one. `devicePairStart` mints a short-lived code; the device itself
  // redeems it against `pair/complete`, which is deliberately reachable WITHOUT a session (a
  // device with no session is the whole point), so this dashboard never calls it.
  devices: () => get<{ devices: DeviceRec[] }>('/api/devices').then((d) => d.devices),
  devicePairStart: (label?: string) =>
    post<DevicePairStart>('/api/devices/pair/start', label ? { label } : {}),
  // Signs one out, in memory AND on disk, so it cannot come back on reboot; its next request
  // is told it was signed out from here.
  deviceRevoke: (id: string) =>
    post<{ ok: boolean; revoked: number }>(`/api/devices/${encodeURIComponent(id)}/revoke`, {}),
  // Every device and token but this one ("Sign out all other devices"). The route refuses a
  // request without `confirm: true`; call it only from the owner's confirmation, which is what
  // Settings → Devices does.
  devicesRevokeOthers: () =>
    post<{ ok: boolean; revoked: number }>('/api/devices/revoke-others', { confirm: true }),
  // Replaces the key every sign-in is signed with: every browser, paired device and token is
  // signed out, THIS one included. Refused without `confirm: true`, so call it only from the
  // owner's confirmation (Settings → Security does). `notice` is the sentence this browser's
  // ended session is told — the one its next request would carry.
  // Every sign-in's pair is derived from that key, so this browser forgets its own once it is done.
  rotateSigningKey: async () => {
    const out = await post<{ ok: boolean; signed_out: number; notice: { code: string; reason: string; message: string } | null }>(
      '/api/auth/rotate-key', { confirm: true },
    )
    clearPair()
    return out
  },
  // The tokens external agents reach the inbound surfaces with — each surface's own and each
  // registered client's — with when each stops working. `problem` is the sentence to show when
  // the record of their lifetimes can't be read (every surface token is refused until it can).
  deviceIntegrations: () =>
    get<{ integrations: IntegrationRec[]; problem: string }>('/api/devices/integrations'),
  // Revokes one at once; whatever still presents it is refused, and told it was revoked.
  deviceIntegrationRevoke: (id: string) =>
    post<{ ok: boolean; revoked: string }>(`/api/devices/integrations/${encodeURIComponent(id)}/revoke`, {}),

  // ── Packs ──
  // The installed-pack ledger (each pack's components, connector resolutions +
  // `connector_missing:<name>` markers, and whether a re-runnable setup interview is
  // pending) and the "Finish setup" chip backend (returns the setup skill's slash-command;
  // the interview runs in chat under normal tool approval — never server-side).
  packsInstalled: () => get<{ packs: InstalledPackRec[] }>('/api/packs/installed').then((d) => d.packs),
  packFinishSetup: (name: string) => post<{ pack: string; setup_skill: string; command: string; pending: boolean }>(`/api/packs/${encodeURIComponent(name)}/finish-setup`, {}),
  // Add a pack's staged triggers to Automations, DISABLED. The sibling of the roster
  // deploy: it never lands one enabled (a pack cannot arm automation, even through its enable
  // path) — the user reviews and arms each in Automations (`#/triggers`).
  packTriggersDeploy: (name: string) => post<PackTriggersDeployRec>(`/api/packs/${encodeURIComponent(name)}/triggers/deploy`, {}),
  // One-click team deploy. Promotes ONLY the `always` tier into live
  // `agents{}`; the response names the `dormant` tiers so the UI can say what was deliberately
  // left un-hired rather than implying the whole roster went live. Idempotent — re-deploying
  // rewrites the same profiles. 404s when the pack is not installed or ships no roster.
  packRosterDeploy: (name: string) => post<PackRosterDeployRec>(`/api/packs/${encodeURIComponent(name)}/roster/deploy`, {}),
  // ── Pack store + fingerprint discovery ──
  // `packsBundled` is the store catalog; installing one runs the full import (scan,
  // integrity, leaves-first commit with rollback) at BUILTIN trust.
  packsBundled: () => get<{ packs: BundledPackRec[] }>('/api/packs/bundled').then((d) => d.packs),
  packBundledInstall: (name: string) => post<{ ok: boolean; plan: Record<string, unknown> }>(`/api/packs/bundled/${encodeURIComponent(name)}/install`, {}),
  // The propose-only fingerprint cards. This GET performs the ON-DEMAND scan ("Suggest
  // packs") — one of only two callers of the scanner (the other is project-create); there
  // is deliberately no background loop, so nothing polls this on a timer.
  // `unscanned` names each project whose scan failed, and why: an empty `proposals` is only "no
  // match" when nothing is in it.
  // `fingerprinting` false: project fingerprinting is turned off, so nothing was scanned at all.
  packProposals: (projectId?: string) => get<{ proposals: PackProposalRec[]; unscanned: PackUnscannedRec[]; fingerprinting: boolean }>(`/api/packs/proposals${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ''}`),
  // Remember a "no" per (project, pack) — forever. The proposal never reappears for that project.
  packRejectProposal: (projectId: string, pack: string) => post<{ ok: boolean }>('/api/packs/proposals/reject', { project_id: projectId, pack }),
  // The pack_owned update flow. DRY-RUN by default: the interesting output is the SKIP
  // list — which of your edited copies the update would leave alone — so the UI shows that
  // before `confirm` applies anything.
  packUpdate: (name: string, confirm = false) => post<{ ok: boolean; update: PackUpdateRec }>(`/api/packs/${encodeURIComponent(name)}/update`, { confirm }),
  // Dry run by default, like the update: the interesting output is what stays and what must go first.
  packUninstall: (name: string, confirm = false) => post<{ ok: boolean; uninstall: PackUninstallRec }>(`/api/packs/${encodeURIComponent(name)}/uninstall`, { confirm }),

  // ── Owner login ──
  // The credential itself is never READ back — `authSession` reports only whether one is
  // configured, for whom, and whether 2FA is on. Setting a password goes through its own
  // POST rather than patchConfig, because a password is not a config field: the PATCH
  // allowlist deliberately refuses anything password-shaped.
  authSession: () => get<{
    login_enabled: boolean
    credential_configured: boolean
    username: string
    totp_enabled: boolean
    totp_required: boolean
    session_ttl: string
    lockout_threshold: number
    lockout_window: string
    user: string
  }>('/api/auth/session'),
  // Changing a password that is already set needs the current one, and the authenticator code when
  // one is set up; the first password needs neither (`handlers/auth.api_auth_set_password`).
  setLoginPassword: (username: string, password: string, current?: { password: string; code?: string }) =>
    post<{ ok: boolean; username: string }>('/api/auth/password', {
      username, password,
      ...(current ? { current_password: current.password, ...(current.code ? { totp: current.code } : {}) } : {}),
    }),
  // This browser's own sign-out: once it is done, the sign-in's pair is forgotten with it.
  authLogout: async () => {
    // What this browser kept of its chats (drafts, sends waiting for the gateway) goes first, so a
    // sign-out that cannot reach the gateway still leaves none of it behind (#4012).
    await forgetEverythingKept()
    const out = await post<{ ok: boolean; revoked: boolean }>('/api/auth/logout')
    clearPair()
    return out
  },

  // ── External Access: the shared inbound seam ──
  //
  // There is deliberately NO method here that writes `public_url`, `allow_remote` or a
  // surface token: the backend exposes no route for them, and the surface switches go
  // through `patchConfig` like every other `_EDITABLE_CONFIG` field. If you find
  // yourself adding one, that is the security boundary asking to be moved — don't.
  externalAccess: () => get<ExternalAccess>('/api/external-access'),
  externalAccessCreateClient: (body: {
    label: string
    surfaces: string[]
    agent?: string
    tools?: string[]
    scope?: Record<string, unknown>
    rate_overrides?: Record<string, unknown>
  }) =>
    post<{
      ok: boolean
      client_id: string
      label: string
      surfaces: string[]
      /** Present in THIS response only — it is stored as a hash and never returned again. */
      token: string
      token_notice: string
      /** For a webhook sender token: what a program sends to fire its automation with it. */
      webhook?: WebhookInstructions
    }>('/api/external-access/clients', body),
  // `del` resolves to void by design (it throws on !ok), so revocation is confirmed by
  // the absence of a throw plus the re-read — not by a body this helper cannot return.
  externalAccessRevokeClient: (clientId: string) =>
    del(`/api/external-access/clients/${encodeURIComponent(clientId)}`),
  externalAccessSetClientDisabled: (clientId: string, disabled: boolean) =>
    post<{ ok: boolean; client_id: string; disabled: boolean }>(
      `/api/external-access/clients/${encodeURIComponent(clientId)}/disabled`,
      { disabled },
    ),
  /** Whether the client keeps its conversation. A change starts its conversations over. */
  externalAccessSetClientPersistentSessions: (clientId: string, persistentSessions: boolean) =>
    post<{ ok: boolean; client_id: string; persistent_sessions: boolean }>(
      `/api/external-access/clients/${encodeURIComponent(clientId)}/persistent-sessions`,
      { persistent_sessions: persistentSessions },
    ),
  /** Your answer to a control-bridge action waiting in the Inbox (`refs.confirmation`):
   *  `confirm: true` runs it once, `false` drops it. Only you answer it; the agent that asked
   *  cannot. `status: 'ok'` carries the action's result, `'declined'` means nothing ran. */
  answerBridgeConfirmation: (confirmation: string, confirm: boolean) =>
    post<{ status: 'ok' | 'declined'; action?: string; result?: unknown }>(
      `/api/external-access/bridge/confirmations/${encodeURIComponent(confirmation)}`,
      { confirm },
    ),

  // ── Guardrails: incident kill switch + derived provider health ──
  incident: () => get<IncidentState>('/api/incident'),
  /** Start it, for *reason* (1 to 200 characters): an empty one answers 400 and changes nothing. */
  incidentOn: (reason: string) => post<IncidentState>('/api/incident', { reason }),
  incidentResume: () => post<IncidentResumed>('/api/incident/resume', { confirm: true }),
  /** Past incidents, newest first, a page at a time (`next_cursor` the page after, null at the end). */
  incidents: (cursor?: string) =>
    get<{ items: IncidentLine[]; next_cursor: string | null }>(
      `/api/incidents${cursor ? `?cursor=${encodeURIComponent(cursor)}` : ''}`),
  /** The owner's note on a past incident (1 to 4,000 characters); 404 for an id the history lacks. */
  incidentNote: (id: string, note: string) =>
    post<IncidentNote>(`/api/incidents/${encodeURIComponent(id)}/note`, { note }),

  // ── Browse mirror + kill switch ──
  // The mirror's read model (kill state + expired sites) and the one-click stop. `browseKill` needs
  // no confirm — a safety stop is one click by design; `browseKillRelease` (the undo) is confirm-
  // gated like incidentResume so a stray request cannot silently re-enable a stop a human chose.
  browseStatus: () => get<BrowseStatus>('/api/browse/status'),
  browseKill: (reason = '') => post<{ kill: BrowseKillState }>('/api/browse/kill', { reason }),
  browseKillRelease: () => post<{ kill: BrowseKillState }>('/api/browse/kill/release', { confirm: true }),
  // Answer one pending per-task grant. Resolves the fail-closed gate the run is parked on, so
  // an approve lets it proceed and a reject refuses it NOW instead of making the operator wait out
  // the 300s ceiling. 404 means it already resolved or timed out — the honest answer, not a retry.
  browseGrantResolve: (requestId: string, action: 'approve' | 'reject') =>
    post<{ ok: boolean; request_id: string; action: string }>(
      `/api/browse/grants/${encodeURIComponent(requestId)}/${action}`, {}),
  modelsHealth: () =>
    get<{ providers: ProviderHealth[]; callers?: CallerHealth[]; generated_from: number }>(
      '/api/models/health',
    ),

  // ── The earned-autonomy ladder. Read, then three writes — and only `grant`
  //    increases what an automation may do on its own, which is why it is the only one
  //    that can be refused (400 with the reason).
  autonomyLadder: () => get<AutonomyLadder>('/api/autonomy'),
  autonomyGrant: (key: string, rung: string) =>
    post<{ ok: boolean; key: string; rung: string; evidence: string }>('/api/autonomy/grant', { key, rung }),
  autonomyDemote: (key: string) =>
    post<{ ok: boolean; key: string; cooldown_until: string }>('/api/autonomy/demote', { key }),
  /** Reverse one automatic action by RECORD id (never a raw handle) — and demote its type. */
  autonomyUndo: (id: string) =>
    post<{ ok: boolean; code: string; action_type: string; demoted: boolean; detail?: string }>('/api/autonomy/undo', { id }),

  // ── Doctor: tiered read-only health probes ──
  /** `fresh` re-probes past the server's 30s cache — for the Doctor page's own Re-run and the
   *  re-read after a Fix, where a cached report would show the verdict from before the repair. */
  doctor: (fresh = false) => get<DoctorReport | SwitchedOffView>(fresh ? '/api/doctor?fresh=1' : '/api/doctor'),
  doctorCapability: (capability: string) =>
    get<{ capability: string; ok: boolean; probes: DoctorProbe[]; unknown?: boolean }>(
      `/api/doctor/${encodeURIComponent(capability)}`,
    ),
  // ── No-model degraded mode ──
  degraded: () => get<DegradedReport>('/api/resilience/degraded'),
  /** How long the gateway kept work waiting, the last minute and the last ten (Settings › Diagnostics). */
  loopGauge: () => get<LoopGauge>('/api/resilience/loop'),
  // ── Scheduled backups ──
  durabilityStatus: () => get<DurabilityStatus>('/api/durability/status'),
  durabilityRun: (job: 'export' | 'snapshot' | 'drill') =>
    post<DurabilityJobResult>('/api/durability/run', { job }),
  // ── DSAR surface ──
  // These retired `/api/durability/snapshots` and the `/api/portability/*` trio: one
  // export endpoint, one import endpoint, one archive list, one restore.
  durabilityArchive: () => get<DurabilityArchives>('/api/durability/archive'),
  /** An image a shown text names on another site, fetched by the gateway through its network
   *  settings (`POST /api/images/remote`): the page itself loads no image from another host. Only
   *  the owner's press asks; a refusal rejects with the gateway's sentence. *signal* lets the
   *  request go when the image leaves the page. */
  loadRemoteImage: (url: string, signal?: AbortSignal): Promise<Blob> =>
    refuseIfSignedOut() ?? pairFetch('/api/images/remote', {
      method: 'POST',
      headers: { ...SK, 'Content-Type': 'application/json' },
      body: JSON.stringify({ url }),
      signal,
    }).then(async (r) => {
      if (!r.ok) throw await apiError(r)
      return r.blob()
    }),
  /** POST because the domain selection is a body. `domains` omitted = the full export. It needs a
   *  recent sign-in, as minting a credential does: from a device that signed in more than ten
   *  minutes ago the gateway answers `401 fresh_sign_in_required`, and `withFreshSignIn` asks the
   *  owner to sign in again and sends it once more. It does not say it asks
   *  (`X-PersonalClaw-Consent: ask`), so no `200` here is ever a question taken for the zip. */
  durabilityExport: (domains?: string[]) =>
    refuseIfSignedOut() ?? withFreshSignIn(() => pairFetch('/api/durability/export', {
      method: 'POST',
      headers: { ...SK, 'Content-Type': 'application/json' },
      body: JSON.stringify(domains && domains.length ? { domains } : {}),
    }).then(async (r) => {
      if (!r.ok) throw await apiError(r)
      return r.blob()
    })),
  /** `mode` omitted VALIDATES ONLY and applies nothing — the plan-first contract every
   *  home-writing verb in this API uses. There is no replace here: the gateway refuses one while
   *  it runs (`409 gateway_running`, naming `personalclaw restore … --mode replace`). */
  durabilityImport: (file: File, mode?: 'merge') => {
    const fd = new FormData(); fd.append('file', file)
    const qs = mode ? `?mode=${mode}` : ''
    return pairFetch(`/api/durability/import${qs}`, { method: 'POST', headers: { ...SK }, body: fd })
      .then(j<DurabilityImportResult>)
  },
  /** `mode` omitted returns the restore PLAN and changes nothing. A replace is refused while the
   *  gateway runs, as on an import, so the client offers only the merge. */
  durabilityArchiveRestore: (id: string, body: { mode?: 'merge'; components?: string[]; confirm?: boolean } = {}) =>
    post<DurabilityRestoreResult>(`/api/durability/archive/${encodeURIComponent(id)}/restore`, body),
  // ── The conflict review queue ──
  /** `surface` omitted returns every surface's records; the counts always cover all of them
   *  so a filtered read can still say what waits elsewhere. */
  durabilityConflicts: (surface?: string, status?: string) => {
    const qs = new URLSearchParams()
    if (surface) qs.set('surface', surface)
    if (status) qs.set('status', status)
    const q = qs.toString()
    return get<DurabilityConflicts>(`/api/durability/conflicts${q ? `?${q}` : ''}`)
  },
  // ── Time travel ──
  durabilityHistory: () => get<DurabilityHistoryStatus>('/api/durability/history'),
  durabilityHistoryTimeline: (root: string, opts: { limit?: number; unattended?: boolean } = {}) => {
    const q = new URLSearchParams()
    if (opts.limit) q.set('limit', String(opts.limit))
    if (opts.unattended) q.set('unattended', '1')
    const qs = q.toString()
    return get<DurabilityHistoryTimeline>(
      `/api/durability/history/${encodeURIComponent(root)}/timeline${qs ? `?${qs}` : ''}`,
    )
  },
  /** Phase one. Sends no `confirm`, so the server returns the preview and touches nothing.
   *
   *  `paths` narrows the operation to a subset of the root (repo-relative). Omitted or empty
   *  sends NO `paths` key at all rather than `[]`, so the whole-root request stays byte-identical
   *  to what it was before the subset existed — the default path is not rerouted through a new
   *  parameter it does not need. */
  durabilityHistoryPreview: (
    root: string, op: 'rollback' | 'revert', sha: string, paths?: string[],
  ) =>
    post<DurabilityHistoryPreviewResponse>(
      `/api/durability/history/${encodeURIComponent(root)}/${op}`,
      { sha, ...(paths?.length ? { paths } : {}) },
    ),
  /** Phase two. `expected_head` MUST be the value phase one returned — the server refuses a
   *  preview that went stale rather than applying it to a tree the user never saw.
   *
   *  `paths` carries the SAME rule one step further: the server also refuses a confirm whose path
   *  set differs from the one it previewed. So callers must pass the set the PREVIEW returned, not
   *  whatever the UI currently has ticked — otherwise a user who ticks another box after previewing
   *  gets a refusal instead of the narrowed restore they asked for. */
  durabilityHistoryApply: (
    root: string, op: 'rollback' | 'revert', sha: string, expectedHead: string, paths?: string[],
  ) =>
    post<DurabilityHistoryResult>(
      `/api/durability/history/${encodeURIComponent(root)}/${op}`,
      { sha, confirm: true, expected_head: expectedHead, ...(paths?.length ? { paths } : {}) },
    ),
  /** Writes the chosen version into the live store. `confirm: true` is required for every
   *  choice — the server refuses without it, so this never sends it implicitly. */
  resolveDurabilityConflict: (id: string, choice: DurabilityConflictChoice) =>
    post<{ ok: boolean; choice: string; id: string; written: number; removed: number; conflict: DurabilityConflict; note: string }>(
      `/api/durability/conflicts/${encodeURIComponent(id)}/resolve`, { choice, confirm: true },
    ),
  // ── Confirm-gated fixes + surfacing simulator ──
  doctorFixes: () => get<{ fixes: DoctorFix[] } | SwitchedOffView>('/api/doctor/fixes'),
  doctorFixApply: (fixId: string) =>
    post<{ ok: boolean; fix_id: string; result?: string; error?: string }>(
      `/api/doctor/fix/${encodeURIComponent(fixId)}`, { confirm: true },
    ),
  doctorSimulateSurfacing: (text: string) =>
    post<{ query: string; candidates: SurfacingCandidate[] }>(
      '/api/doctor/simulate/surfacing', { text },
    ),
  // The automation half, beside the surfacing simulator above. Read-only: nothing executes,
  // no credential is resolved, no model is called, and the trigger row is never written.
  doctorSimulateAutomation: (triggerId: string) =>
    post<AutomationWouldExecute>('/api/doctor/simulate/automation', { trigger_id: triggerId }),
  doctorCrash: (filename: string) =>
    get<Record<string, unknown>>(`/api/doctor/crash/${encodeURIComponent(filename)}`),
  // ── Remediation engine ──
  doctorRemediation: () => get<RemediationSnapshot | SwitchedOffView>('/api/doctor/remediation'),
  doctorRemediationRun: () =>
    post<{ score_before: number; score_after: number; jobs: RemediationJobRow[]; stopped_reason: string }>(
      '/api/doctor/remediation/run', { confirm: true },
    ),

  // ── Memory Studio: health, observability, deep recall, promotion, lessons ──
  // Every memory they have, and removing a folder's (the global one cannot be). Each memory call
  // below takes the memory it is about as its last argument (`inMemory`): "" for every chat's.
  memoryPartitions: () => get<{ partitions: MemoryPartition[] }>('/api/memory/partitions').then((d) => d.partitions),
  removeMemoryPartition: (id: string) => del(`/api/memory/partitions/${encodeURIComponent(id)}`),
  memoryGraph: (partition = '') => get<MemoryGraphData>(inMemory('/api/memory/graph', partition)),
  memoryLint: (partition = '') => get<MemoryLint>(inMemory('/api/memory/lint', partition)),
  memoryObservability: (partition = '') => get<MemoryObservability>(inMemory('/api/memory/observability', partition)),
  // `ranking` is null ONLY when no recall ran (a temporary session blocks memory reads);
  // otherwise it always describes the recall that produced `result`. `deep` is the request's
  // own depth flag echoed back — it says nothing about how the results were scored.
  memoryRecall: (q: string, partition = '') => get<{ result: string; query: string; deep: boolean; ranking: RecallRanking | null }>(inMemory(`/api/memory/recall?q=${encodeURIComponent(q)}`, partition)),
  memoryPromote: (partition = '') => post<{ ok: boolean; promoted: number }>(inMemory('/api/memory/promote', partition)),
  // Entity graph — the typed links under recall.
  memoryEntities: (partition = '') => get<MemoryEntitiesResponse>(inMemory('/api/memory/entities', partition)),
  memoryEntityCreate: (body: { name: string; entity_type: MemoryEntityType; aliases?: string[] }, partition = '') =>
    post<{ ok: boolean; id: string }>(inMemory('/api/memory/entities', partition), body),
  // The entity set used to be create-only. The store has tombstoned entities since the graph
  // landed, but no route, wrapper or control reached it — so a mistyped entity was permanent,
  // on a panel that actively proposes NEW ones to accept (#524).
  memoryEntityDelete: (id: string, partition = '') => del(inMemory(`/api/memory/entities/${encodeURIComponent(id)}`, partition)),
  memoryEntityBacklinks: (id: string, partition = '') =>
    get<{ links: MemoryLink[] }>(inMemory(`/api/memory/entities/${encodeURIComponent(id)}/backlinks`, partition)),
  memoryEntityProposal: (body: { name: string; action: 'accept' | 'reject'; entity_type?: MemoryEntityType }, partition = '') =>
    post<{ ok: boolean; id?: string }>(inMemory('/api/memory/entities/proposals', partition), body),
  memoryEntityProposals: (partition = '') =>
    get<{ proposals: MemoryEntityProposal[]; enabled: boolean }>(inMemory('/api/memory/entities/proposals', partition)),
  // The entity topology behind the graph canvas, and its one-file export. The export
  // comes back as TEXT and is blobbed by the caller (the AuditPanel pattern) rather than
  // linked: X-Session-Key rides the fetch, and a bare <a href> would not carry it.
  memoryEntityGraph: (partition = '') => get<MemoryEntityGraph>(inMemory('/api/memory/graph/entities', partition)),
  /** One record's outbound entity links — the inspect tab's "why is this in my context?". */
  memoryRecordLinks: (ref: string, partition = '') =>
    get<{ links: MemoryRecordLink[]; ref: string; enabled: boolean }>(
      inMemory(`/api/memory/record-links?ref=${encodeURIComponent(ref)}`, partition)),
  memoryGraphExport: (partition = '') =>
    pairFetch(inMemory('/api/memory/graph/export', partition), { headers: { ...SK } }).then(async (r) => {
      if (!r.ok) throw await apiError(r)
      return r.text()
    }),
  // The Slots editor. `memorySlotAppend` RESOLVES on the 409 rather than throwing:
  // the trim proposal in that body IS the answer ("nothing was written, here is what you'd
  // have to drop"), and a rejection would discard exactly what the editor must show. Same
  // shape as `_installReq` above, for the same reason.
  memorySlots: (partition = '') => get<MemorySlotsResponse>(inMemory('/api/memory/slots', partition)),
  memorySlotAppend: async (name: string, text: string, partition = ''): Promise<MemorySlotAppendResult> => {
    const r = await pairFetch(inMemory(`/api/memory/slots/${encodeURIComponent(name)}/lines`, partition), {
      method: 'POST', headers: { 'Content-Type': 'application/json', ...SK }, body: JSON.stringify({ text }),
    })
    const data = await r.json().catch(() => null)
    if (data && typeof data === 'object') return data as MemorySlotAppendResult
    return { ok: false, error: `HTTP ${r.status}` }
  },
  // POST-with-body, not DELETE-with-body: a DELETE body is dropped by some proxies, and a
  // tombstone is not a delete anyway (the line stays, marked, so it is never re-derived).
  memorySlotRetireLine: (name: string, text: string, partition = '') =>
    post<{ ok: boolean }>(inMemory(`/api/memory/slots/${encodeURIComponent(name)}/lines/retire`, partition), { text }),
  // The facet overrides. `memoryFacets` is the ONLY read that carries a facet's key:
  // the identity report's facet section drops it (that document is propose-don't-write) and
  // also hides forgotten facets, so nothing there can be pinned or reviewed.
  memoryFacets: (partition = '') => get<{ facets: MemoryFacet[] }>(inMemory('/api/memory/facets', partition)).then((d) => d.facets),
  memoryFacetPin: (key: string, pinned: boolean, partition = '') =>
    post<{ ok: boolean; pinned: boolean }>(inMemory(`/api/memory/facets/${encodeURIComponent(key)}/pin`, partition), { pinned }),
  // No body: forgetting is final, so there is nothing to choose. See `MemoryFacet.forgotten`.
  memoryFacetForget: (key: string, partition = '') =>
    post<{ ok: boolean }>(inMemory(`/api/memory/facets/${encodeURIComponent(key)}/forget`, partition)),
  memoryGraphRebuild: (partition = '') => post<MemoryGraphRebuild>(inMemory('/api/memory/graph/rebuild', partition)),
  // Raw markdown memory files (preferences / projects / one day of history) — GET+PUT {content}.
  // The gateway writes these too (the consolidator, the agent's memory tool), so the read carries
  // the revision and the PUT — a whole-file replace — names it (`lib/staleWrite.ts`). The save
  // answers with what is STORED and its revision: the projects write adds its header to a body
  // without one.
  memoryHistoryDays: (partition = '') => get<MemoryHistoryDays>(inMemory('/api/memory/history', partition)),
  memoryDoc: (which: MemoryDoc, partition = '') =>
    get<{ content: string; revision: string }>(inMemory(`/api/memory/${which}`, partition)).then(
      (d): Revisioned<string> => ({ value: d.content, revision: d.revision })),
  saveMemoryDoc: (which: MemoryDoc, content: string, base: string, partition = '') =>
    put<{ ok: boolean; content: string; revision: string }>(inMemory(`/api/memory/${which}`, partition), { content }, basedOn(base)).then(
      (d): Revisioned<string> => ({ value: d.content, revision: d.revision })),
  // Legacy-markdown → vector-store migration + JSON import (maintenance flows).
  memoryMigrate: () => post<Record<string, number>>('/api/memory/migrate'),
  memoryImport: (data: unknown, partition = '') => post<Record<string, number>>(inMemory('/api/memory/import', partition), data),
  lessons: (partition = '') => get<{ lessons: Lesson[] }>(inMemory('/api/lessons', partition)).then((d) => d.lessons),
  // A lesson has no category: the route refuses one sent with it.
  addLesson: (rule: string, partition = '') => post<{ ok: boolean }>(inMemory('/api/lessons', partition), { rule }),
  deleteLesson: (rule: string, partition = '') => pairFetch(inMemory('/api/lessons', partition), { method: 'DELETE', headers: { 'Content-Type': 'application/json', ...SK }, body: JSON.stringify({ rule }) }).then(j<{ ok: boolean }>),

  // ── Full-text conversation search (over persisted JSONL content) ──
  // `snippet` carries the matching passage with `<<`/`>>` around the matched terms, whether the
  // index or a direct read of the transcript found it; a chat that matched by its title alone
  // carries none, since the title shows.
  // Returns the answer VERBATIM — `source` reports which path answered, and `searched` /
  // `complete` how much of the history it covered (see `SessionSearchAnswer`). `rest` reads
  // directly every chat the index cannot answer for whole.
  sessionsSearch: (q: string, opts?: { rest?: boolean; limit?: number }) =>
    get<SessionSearchAnswer>(`/api/sessions/search?q=${encodeURIComponent(q)}${opts?.rest ? '&rest=1' : ''}${opts?.limit ? `&limit=${opts.limit}` : ''}`),

  // ── Background subagents monitor (spawned by crons / loops / Slack) ──
  spawnedAgents: () => get<{ agents: SpawnedAgent[] }>('/api/spawn').then((d) => d.agents),
  spawnedAgentStatus: (id: string) => get<SpawnedAgentStatus>(`/api/spawn/${encodeURIComponent(id)}`),
  cancelSpawnedAgent: (id: string) => del(`/api/spawn/${encodeURIComponent(id)}`),
  clearSpawnedAgents: () => del('/api/spawn'),
  // Kill EVERY child of one parent/run in one click.
  cancelFanout: (parentSession: string) =>
    post<{ ok: boolean; cancelled: number }>('/api/spawn/cancel-fanout', { parent_session: parentSession }),

  // ── Knowledge context search (token-budgeted cards for the composer picker) ──
  knowledgeSearchForContext: (q: string, maxTokens = 4000) =>
    get<KnowledgeContextResult>(`/api/knowledge/search-for-context?q=${encodeURIComponent(q)}&max_tokens=${maxTokens}`),

  // ── Agent advanced config (routing notes, per-agent MCP, lifecycle hooks) ──
  /** Routing notes ("when to use this agent") — populate the orchestrator's generated delegation roster.
   *  Read with the revision of that note: the editor saves the whole note over it (`lib/staleWrite.ts`). */
  agentMetadata: (name: string) =>
    get<{ name: string; content: string; revision: string }>(`/api/agent-metadata/${encodeURIComponent(name)}`)
      .then((d): Revisioned<string> => ({ value: d.content, revision: d.revision })),
  /** Answers with the note as stored afterwards — the orchestrator may re-seed a cleared one — and its
   *  new revision, the base of the next save. */
  saveAgentMetadata: (name: string, content: string, base: string) =>
    put<{ ok: boolean; content: string; revision: string }>(`/api/agent-metadata/${encodeURIComponent(name)}`,
      { content }, basedOn(base)),
  /** The MCP servers an agent gets (name + enabled). Omit agent for the default set. */
  mcpActive: (agent?: string) => get<McpActiveServer[]>(`/api/mcp/active${agent ? `?agent=${encodeURIComponent(agent)}` : ''}`),
  /** Read-only view of the lifecycle hooks in effect (redacted commands). */
  agentHooks: () => get<{ hooks: Record<string, AgentHook[]>; waiting: WaitingAgentHook[] }>('/api/agent-hooks'),
  // The owner's yes to a waiting agent hook: the gateway asks first, then rebuilds the agent's
  // config so it runs from the next turn.
  allowAgentHook: (hook: WaitingAgentHook) =>
    withSecurityConsent((c) => post<{ ok: boolean }>('/api/agent-hooks/allow', { ...hook, ...(c ? { confirm: true } : {}) })),
  /** Fold agents that exist only as FILES under the agents dir (Store activations, app
   *  bundles, a restored snapshot) into config.json, so `agents()` can see them. `synced`
   *  NAMES what was added — it was typed `number` here while the server has always answered
   *  with a list, so nothing could have rendered it (#344). `message` is the server-composed
   *  sentence; report it verbatim rather than re-deriving one from the arrays. */
  // A file that would fold in a looser approval mode is asked about, in the gateway's words,
  // before anything is written (`agents.api_personalclaw_agents_sync`).
  syncAgents: () => withSecurityConsent((c) => post<{
    ok: boolean
    synced: string[]
    skipped: string[]
    unreadable: string[]
    scanned: number
    message: string
  }>('/api/agents/sync', c ? { confirm: true } : undefined)),
  /** Export your agents into Claude Code's agents folder. This half writes nothing: it answers the
   *  plan, including the folder the gateway resolved and the sentence the write would refuse with. */
  previewAgentExport: (agents: string[]) => post<AgentExportPlan>('/api/agents/export', { agents }),
  /** The write, confirmed for `dest`, the folder the plan named. A different folder now, a file
   *  PersonalClaw did not write in the way, or a credential in an agent's text each answer 409 and
   *  write nothing. */
  exportAgents: (agents: string[], dest: string) =>
    post<AgentExportResult>('/api/agents/export', { agents, confirm: true, dest }),

  // ── Channels runtime (live connection health + connect/disconnect/test) ──
  channels: () => get<{ channels: ChannelRuntime[] }>('/api/channels').then((d) => d.channels),
  connectChannel: (name: string) => post<{ ok: boolean; health?: ChannelHealth }>(`/api/channels/${encodeURIComponent(name)}/connect`),
  disconnectChannel: (name: string) => post<{ ok: boolean }>(`/api/channels/${encodeURIComponent(name)}/disconnect`),
  testChannel: (name: string) => post<{ ok: boolean; health?: ChannelHealth; detail?: string }>(`/api/channels/${encodeURIComponent(name)}/test`),
  // A channel's owner, on its Configure page. The pairing code is in the POST's answer only — the
  // owner sends it to the bot in a DM, and the page polls `channelOwner` until the pairing ends.
  channelOwner: (name: string) => get<ChannelOwnerStatus>(`/api/channels/${encodeURIComponent(name)}/owner`),
  startChannelOwnerPairing: (name: string) =>
    post<{ code: string; expires_at: string; ttl_secs: number; pairing: ChannelOwnerPairing }>(`/api/channels/${encodeURIComponent(name)}/owner/pairing`),
  cancelChannelOwnerPairing: (name: string) =>
    del(`/api/channels/${encodeURIComponent(name)}/owner/pairing`),

  // ── Channel sender trust — who is allowed to talk to the agent, per channel ──
  // Granting stays a deliberate act: a sender is let in by the code they send (minted here) or
  // by the owner's Allow on the unknown-sender notification, and a group is tracked from the
  // list of groups that already messaged the agent.
  channelTrust: () => get<ChannelTrust>('/api/channels/trust'),
  revokeChannelSender: (provider: string, senderId: string) =>
    del(`/api/channels/trust/${encodeURIComponent(provider)}/senders/${encodeURIComponent(senderId)}`),
  /** Opening DMs to anyone loosens a security setting: the server asks, and this confirms. */
  setChannelTrustPolicies: (provider: string, policies: { dm?: string; group?: string }) =>
    withSecurityConsent((c) => put<{ ok: boolean; policies: { dm: string; group: string } }>(
      `/api/channels/trust/${encodeURIComponent(provider)}/policies`, c ? { ...policies, confirm: true } : policies)),
  trackChannelGroup: (provider: string, channelId: string, name = '') =>
    post<{ ok: boolean }>(`/api/channels/trust/${encodeURIComponent(provider)}/channels`, { channel_id: channelId, name }),
  untrackChannelGroup: (provider: string, channelId: string) =>
    del(`/api/channels/trust/${encodeURIComponent(provider)}/channels/${encodeURIComponent(channelId)}`),
  startSenderPairing: (provider: string) =>
    post<ChannelSenderPairing>(`/api/channels/trust/${encodeURIComponent(provider)}/pairing`, {}),
  cancelSenderPairing: (provider: string) =>
    del(`/api/channels/trust/${encodeURIComponent(provider)}/pairing`),

  // ── Tasks bulk ops (validate-all-then-apply create/update/delete) ──
  tasksBulk: (op: 'create' | 'update' | 'delete', items: Array<Record<string, unknown>>) =>
    post<{ total: number; succeeded: number; failed: number; results?: unknown[]; errors?: unknown[] }>('/api/tasks/bulk', { op, items }),


  // ── Chat turn-level controls ──
  /** Continue a chat on a channel: it opens as a thread in your DM there, with the owner id that
   *  channel keeps. `provider` is the channel's runtime name (`telegram`). */
  handoffSession: (key: string, provider: string) =>
    post<{ ok: boolean; thread_ts: string; provider: string }>(`/api/chat/sessions/${encodeURIComponent(key)}/handoff`, { provider }),
  /** Silently prime the next turn with background context (no visible message, no turn). */
  briefSession: (key: string, content: string, source = 'user-brief') =>
    post<{ ok: boolean }>(`/api/chat/sessions/${encodeURIComponent(key)}/context`, { content, source, ephemeral: false }),
  /** Set (or, with `''`, clear: back to the workspace) a chat's working directory, where its agent's
   *  tools work from its next turn. `workspace_dir` is that folder, `auto_chain` the Settings →
   *  Models chain its next turn on Auto runs on there (a folder of its own moves it to Code & tools,
   *  while that chain binds a model), and `moved` that a turn was running: it ends, and the chat
   *  says whether their message is answered again in the new folder. */
  setSessionWorkspaceDir: (key: string, workspace_dir: string) =>
    post<{ ok: boolean; workspace_dir?: string; auto_chain?: string; moved?: boolean }>(`/api/chat/sessions/${encodeURIComponent(key)}/workspace-dir`, { workspace_dir }),

  // ── Contextual prompt starters (background-computed from memory + recent activity) ──
  // Answers at once. `refreshing`: a new list is being written in the background, and every page
  // hears a `suggestions` refresh hint when it lands (`force` starts one whatever the list's age).
  // `needs_model`: what the page says while no model is chosen for the chores, '' once one is.
  suggestions: (force = false) => get<{ suggestions: string[]; generated_at: number; stale: boolean; refreshing: boolean; needs_model: string }>(`/api/suggestions${force ? '?force=1' : ''}`),

  // ── Discover: a curated tour of the system, grouped by area. Tips only
  // point (deep link), never enable; dismissals persist server-side per tip. ──
  discover: () => get<DiscoverResponse>('/api/legibility/discover'),
  dismissDiscoverTip: (id: string) => post<{ ok: boolean; dismissed: string[] }>('/api/legibility/discover/dismiss', { id }),
  /** Clear ALL Discover dismissals — DELETE on the dismiss path, no id (#452). Clear-all
   *  because the user is never shown which ids are stored, so per-id would ask them to pick
   *  from an invisible set. `restored` counts stored ids removed, not tips revealed.
   *  Inline fetch rather than the shared `del`, which resolves void — this reads its body.
   *  Same shape as `deleteLesson` below, the other DELETE whose response is data. */
  restoreDiscoverTips: () =>
    pairFetch('/api/legibility/discover/dismiss', { method: 'DELETE', headers: { ...SK } }).then(j<{ ok: boolean; restored: number }>),

  // ── Always-on conventions viewer: what EVERY session receives, with
  // provenance. The server slices these out of the session's own producer strings, so
  // this list cannot drift from the assembled prompt. Bodies here are redacted previews;
  // alwaysOnDoc fetches one verbatim for the editor. ──
  alwaysOn: (projectId = '') =>
    get<AlwaysOnResponse>(`/api/legibility/always-on${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ''}`),
  alwaysOnDoc: (id: string, projectId = '') =>
    get<AlwaysOnDocument>(`/api/legibility/always-on/doc?id=${encodeURIComponent(id)}${projectId ? `&project_id=${encodeURIComponent(projectId)}` : ''}`),
  /** A refused or failed write REJECTS — the server never answers a discarded edit with ok:true.
   *  It replaces the whole body, so it names the revision of the copy it was built from; the answer
   *  carries what is stored now (the gateway trims and caps it) and that body's revision. */
  saveAlwaysOnDoc: (id: string, projectId: string, body: string, base: string) =>
    put<{ ok: boolean; item: AlwaysOnDocument }>('/api/legibility/always-on/doc', { id, project_id: projectId, body }, basedOn(base)),

  // ── Desktop integration (OS-gated; server runs the subprocess) ──
  /** Reveal a path in Finder (action 'reveal') or open with the default app ('open'). */
  revealPath: (path: string, action: 'reveal' | 'open' = 'reveal') =>
    post<{ ok: boolean; copy?: string }>('/api/reveal', { path, action }),
  /** Interactive region screen capture (macOS). Returns the saved PNG path, or '' if cancelled. */
  screenshot: () => post<{ path: string; error?: string }>('/api/screenshot'),

  // ── Diagnostics: live backend log stream + runtime log level ──
  /** SSE URL for the live log tail; `lines` replays that many ring-buffer entries on connect. */
  logsUrl: (lines = 200) => `/api/logs?lines=${encodeURIComponent(String(lines))}`,
  logLevel: () => get<{ level: string }>('/api/logs/level').then((d) => d.level),
  setLogLevel: (level: string) => post<{ ok: boolean; level: string; persisted: boolean }>('/api/logs/level', { level }),

  // ── Custom themes (server-persisted, shareable color identities) ──
  themes: () => get<{ themes: ThemeSummary[] }>('/api/themes').then((d) => d.themes),
  // A theme is one document — "Update theme" rewrites all of it — so the read carries the revision the
  // same response reported for it, and the update names it (`lib/staleWrite.ts`).
  theme: (slug: string) => get<ThemeRecord & { revision: string }>(`/api/themes/${encodeURIComponent(slug)}`),
  createTheme: (body: ThemeWrite) => post<{ ok: boolean; slug: string; theme: ThemeRecord; revision: string }>('/api/themes', body),
  updateTheme: (slug: string, body: ThemeWrite, base: string) =>
    put<{ ok: boolean; theme: ThemeRecord; revision: string }>(`/api/themes/${encodeURIComponent(slug)}`, body, basedOn(base)),
  deleteTheme: (slug: string) => del(`/api/themes/${encodeURIComponent(slug)}`),
  agentProviders: () => get<{ agent_providers: AgentProvider[] }>('/api/agent-providers').then((d) => d.agent_providers),
  // The agents a runtime offered at its last Test — a read that starts nothing (none before a Test).
  agentProviderAgents: (id: string) =>
    get<{ agents: DiscoveredAgent[]; permission_modes: string[]; tested_at: string | null }>(`/api/agent-providers/${encodeURIComponent(id)}/agents`),

  // models
  // The one chat-model list (active selection, or all chat-capable on fallback).
  // Entries carry both model_name (composer pill) and model_id (pickers).
  models: () => get<ModelItem[]>('/api/models/chat'),
  settingsProviders: () => get<{ providers: SettingsProvider[] }>('/api/providers').then((d) => d.providers),
  // per-extension config: schema (for the dynamic form) + current values + save. The schema is one
  // capability's (`SettingsProvider.id`); the values are still the app's, until #3842.
  providerSchema: (name: string, capability: string) => get<{ schema: ProviderSchema }>(`/api/providers/${encodeURIComponent(name)}/capabilities/${encodeURIComponent(capability)}`).then((d) => d.schema),
  // `_secret_set` names the sensitive fields that already hold a stored secret. The GET
  // masks those values (they are write-only), so the form needs this list to tell "saved"
  // from "empty" — without it a masked field is indistinguishable from an unset one.
  // `revision` is of that masked config: the form saves every field it shows, so its PATCH names
  // the revision it was built from, and a config saved elsewhere since (Apps → Configure writes the
  // same file) is refused with `409 stale_write` rather than overwritten.
  providerConfig: (name: string) => get<{ config: Record<string, unknown>; _secret_set?: string[]; revision: string }>(`/api/providers/${encodeURIComponent(name)}/config`),
  saveProviderConfig: (name: string, config: Record<string, unknown>, base: string) =>
    patch<{ config: Record<string, unknown>; _secret_set?: string[]; revision: string }>(`/api/providers/${encodeURIComponent(name)}/config`, config, basedOn(base)),
  // Measure again whether a provider can run here (answers 202 at once: the check runs in the
  // gateway's availability child, and the card reads `checking` until the answer lands).
  // (A provider has no on/off of its own: its switch is its app's `enableApp` / `disableApp`.)
  recheckProviderAvailability: (name: string) =>
    post<{ name: string; availability: ProviderAvailability }>(`/api/providers/${encodeURIComponent(name)}/availability`),
  // agent runtimes (native + acp:<cli>) with readiness — merged onto agent cards. A read that
  // starts nothing: each runtime answers from whether its CLI is installed and from the user's
  // last Test, and one nobody has tested reads `untested`.
  agentRuntimes: () => get<{ agent_providers: AgentRuntime[] }>('/api/agent-providers').then((d) => d.agent_providers),
  // The card's Test: STARTS that one runtime's CLI once (ACP handshake + one empty session),
  // records what it found, and answers with the runtime's new row. The only call that starts it.
  testAgentRuntime: (id: string) =>
    post<{ agent_provider: AgentRuntime }>(`/api/agent-providers/${encodeURIComponent(id)}/test`).then((d) => d.agent_provider),
  // BYO runner catalog rows: the health each runner's last Check measured (no spawns).
  agentRunners: () => get<{ runners: RunnerRow[] }>('/api/agent-runners').then((d) => d.runners),
  // A runner's Check: runs `<bin> <version_args>` for that ONE runner, and only when it is set up
  // here (`set_up`) — the server refuses any other with `runner_not_set_up`, and a definition that
  // waits for your Allow (`waiting`) with `runner_waiting`.
  checkAgentRunner: (id: string) =>
    post<{ runner: RunnerRow }>(`/api/agent-runners/${encodeURIComponent(id)}/check`).then((d) => d.runner),
  // Your yes to a runner definition that waits: the gateway asks with what it runs, then answers
  // with the row. It runs nothing itself.
  allowAgentRunner: (id: string, revision: string) =>
    withSecurityConsent((c) => post<{ runner: RunnerRow }>(
      `/api/agent-runners/${encodeURIComponent(id)}/allow`, c ? { revision, confirm: true } : { revision },
    )).then((d) => d.runner),
  // generic multi-instance CRUD (any multiInstance=true provider — MCP/OpenAI tools, …).
  providerInstances: (name: string) => get<{ instances: ProviderInstance[] }>(`/api/providers/${encodeURIComponent(name)}/instances`).then((d) => d.instances),
  // An MCP Tool Servers instance is an MCP server: creating one, or changing what it runs, is asked
  // about first with what it will run, as the Tools page's Add and Edit are.
  createProviderInstance: (name: string, body: { display_name: string; config: Record<string, unknown> }) =>
    withSecurityConsent((c) => post<{ instance: ProviderInstance }>(
      `/api/providers/${encodeURIComponent(name)}/instances`, c ? { ...body, confirm: true } : body)),
  // The editor saves the instance's WHOLE config, over the revision of the one it read
  // (`ProviderInstance.revision`); a config another tab saved since is refused, not overwritten.
  updateProviderInstance: (name: string, id: string, config: Record<string, unknown>, base: string) =>
    withSecurityConsent((c) => put<{ instance: ProviderInstance }>(
      `/api/providers/${encodeURIComponent(name)}/instances/${encodeURIComponent(id)}`,
      c ? { config, confirm: true } : { config }, basedOn(base))),
  deleteProviderInstance: (name: string, id: string) => del(`/api/providers/${encodeURIComponent(name)}/instances/${encodeURIComponent(id)}`),
  testProviderInstance: (name: string, id: string) => post<ProviderTestResult>(`/api/providers/${encodeURIComponent(name)}/instances/${encodeURIComponent(id)}/test`),
  // model BACKENDS (config-file instances): list + full CRUD + connectivity test.
  modelProviders: () => get<{ providers: ModelProvider[] }>('/api/model-providers').then((d) => d.providers),
  // Installable model-provider types — EXACTLY the model apps currently installed
  // (drives the Add-instance dropdown). No hardcoded type list; a type not backed
  // by an installed app never appears.
  modelProviderTypes: () => get<{ types: ModelProviderType[] }>('/api/model-provider-types').then((d) => d.types),
  // `options` values may be `null` — an explicit "clear this stored field" (#3554),
  // distinct from the key being absent (leave whatever is already stored alone). Every other
  // value travels TYPED, as the settingsSchema declares it — `true`, `4096`, not "true",
  // "4096": a provider factory that checks `isinstance(v, int)` silently dropped the string.
  createModelProvider: (body: { name: string; type: string; model?: string; options?: Record<string, ProviderOptionValue> }) =>
    post<{ ok: boolean; name: string }>('/api/model-providers', body),
  updateModelProvider: (name: string, body: { model?: string; type?: string; options?: Record<string, ProviderOptionValue> }) =>
    put<{ ok: boolean }>(`/api/model-providers/${encodeURIComponent(name)}`, body),
  deleteModelProvider: (name: string) => del(`/api/model-providers/${encodeURIComponent(name)}`),
  testModelProvider: (name: string) => post<ProviderTestResult>(`/api/model-providers/${encodeURIComponent(name)}/test`),
  // discovered models across all backends + the active-per-use-case bindings.
  // discovered models across all backends + this host's fit budget. The budget arrives ONCE at
  // the top level, but the surface that renders it (`LocalModelManager`) is handed only the model
  // rows by its parent card — so rather than restructure every caller's props, the top-level fact
  // is denormalized onto each provider AND each row as `host_fit`. Absent when the gateway sent no
  // `fit` at all, which every reader must treat as "unknown", never as "nothing fits".
  modelsAvailable: () => get<AvailableModelsResponse>('/api/models/available').then((d) => {
    const hostFit = d.fit
    if (!hostFit) return d.providers
    return d.providers.map((p) => ({
      ...p, host_fit: hostFit,
      models: p.models ? p.models.map((m) => ({ ...m, host_fit: hostFit })) : p.models,
    }))
  }),
  modelsActive: () => get<{ use_cases: Record<string, string[]> }>('/api/models/active').then((d) => d.use_cases),
  // The same read for a surface that WRITES a chain: each use case's chain with the revision the
  // gateway reported for exactly that chain, which `setActiveModel` names (`lib/staleWrite.ts`).
  activeChains: () => get<{ use_cases: Record<string, string[]>; revisions: Record<string, string> }>('/api/models/active')
    .then((d): Record<string, Revisioned<string[]>> => Object.fromEntries(Object.entries(d.use_cases).map(
      ([uc, chain]) => [uc, { value: chain, revision: String(d.revisions?.[uc] ?? '') }]))),
  activeChain: (useCase: string) => api.activeChains().then(
    (c): Revisioned<string[]> => c[useCase] ?? { value: [], revision: '' }),
  // ── Search entity (Settings → Search): registered providers + use-case bindings ──
  searchProviders: () => get<{ providers: SearchProviderInfo[] }>('/api/search/providers').then((d) => d.providers),
  /** The Test: one small search through the provider now. Resolves with its row, carrying what the
   *  search found. */
  testSearchProvider: (name: string) => post<{ provider: SearchProviderInfo }>(`/api/search/providers/${encodeURIComponent(name)}/test`, {}).then((d) => d.provider),
  searchActive: () => get<{ use_cases: Record<string, string[]> }>('/api/search/active').then((d) => d.use_cases),
  setActiveSearchProvider: (useCase: string, providers: string[]) => put<{ ok?: boolean }>(`/api/search/active/${encodeURIComponent(useCase)}`, { providers }),
  // Local downloadable models — ONE uniform provider-scoped surface for every local
  // provider (faster-whisper/piper/sentence-transformers/diarization/ollama). The
  // catalog comes from /api/models/available (per-provider `models`); these drive the
  // lifecycle. Downloads run as async jobs (minutes-long); progress streams over the
  // per-job SSE at downloadStreamUrl. POST returns 202 with the job.
  startModelDownload: (provider: string, model: string) =>
    post<DownloadJob>('/api/models/downloads', { provider, model }),
  modelDownloads: () => get<{ downloads: DownloadJob[] }>('/api/models/downloads').then((d) => d.downloads ?? []),
  cancelModelDownload: (id: string) => del(`/api/models/downloads/${encodeURIComponent(id)}`),
  downloadStreamUrl: (id: string) => `/api/models/downloads/${encodeURIComponent(id)}/stream`,
  // Partial-download leftovers across every local provider's cache root — the files a
  // cancelled/crashed fetch leaves behind. Powers the "Reclaim N GB" affordance.
  modelDownloadCleanupCandidates: () =>
    get<{ candidates: { path: string; bytes: number }[]; total_bytes: number }>('/api/models/downloads/cleanup-candidates'),
  modelDownloadCleanup: () =>
    post<{ removed: number; freed_bytes: number }>('/api/models/downloads/cleanup', { confirm: true }),
  deleteLocalModel: (provider: string, model: string) =>
    del(`/api/models/local/${encodeURIComponent(provider)}/${encodeURIComponent(model)}`),
  // HF token cascade. Status is per-source, masked (the value never crosses the
  // wire); set writes SOURCE 1 (the credential store) and clear removes it — both SEL-audited
  // server-side. Set/clear return the refreshed status so the UI repaints from one source.
  hfTokenStatus: () => get<HfTokenStatus>('/api/models/hf-token/status'),
  setHfToken: (token: string) => put<HfTokenStatus>('/api/models/hf-token', { token }),
  // DELETE that returns the refreshed status body (the shared `del` is void-only), so the UI
  // repaints from the response instead of a second round-trip.
  clearHfToken: () =>
    pairFetch('/api/models/hf-token', { method: 'DELETE', headers: { ...SK } }).then(j<HfTokenStatus>),
  /** A model's Test, for one use case: one small real call (user-click only). A Test that ran and
   *  failed resolves with `ok: false` and its sentence; a 409 is a use case or provider with no Test
   *  (`model_untestable`) or a Test of the same provider already running (`model_test_running`). */
  modelTest: (useCase: string, model: string) =>
    post<ModelTestResult>('/api/models/test', { use_case: useCase, model }),
  // What is occupying RAM right now — resident models with attribution, each
  // provider's readiness, and the system pressure snapshot. One fetch backs both the
  // Settings section and the dashboard's "On this machine" band.
  modelsLoaded: () => get<ResidencySnapshot>('/api/models/loaded'),
  // Idempotent: unloading a provider that holds nothing reports freed:false rather than
  // pretending. The reply carries a FRESH pressure snapshot, so the UI can show that the
  // unload actually freed memory instead of asserting it.
  unloadModelProvider: (provider: string) =>
    post<{ ok: boolean; provider: string; kind: string; freed: boolean; pressure: MemoryPressure }>(
      '/api/models/unload', { provider }),
  // The resumable sidecar install for a provider declaring execution: sidecar.
  sidecarInstallStatus: (provider: string) =>
    get<SidecarInstallStatus>(`/api/models/sidecar/${encodeURIComponent(provider)}/install/status`),
  startSidecarInstall: (provider: string) =>
    post<DownloadJob>(`/api/models/sidecar/${encodeURIComponent(provider)}/install`),
  deleteSidecarInstall: (provider: string) =>
    del(`/api/models/sidecar/${encodeURIComponent(provider)}/install`),
  // Search a searchable provider's remote installable catalog (ollama's library).
  searchLocalModels: (provider: string, q: string) =>
    get<{ models: LocalModel[] }>(`/api/models/local/${encodeURIComponent(provider)}/search?q=${encodeURIComponent(q)}`).then((d) => d.models ?? []),
  // dashboard config (server-persisted prefs incl. the operator name)
  dashboardConfig: () => get<DashboardConfig>('/api/dashboard/config'),
  /** Answers the settings AS STORED, so a caller shows what the server kept (it slugifies
   *  `username` and trims `user_name`) without a second read. */
  saveDashboardConfig: (body: Partial<DashboardConfig>) => put<{ ok: boolean } & DashboardConfig>('/api/dashboard/config', body),

  // Screen context. `screenShareState` says whether the control
  // should be offered and — when the bound model can read a frame in no form —
  // carries the server-composed reason the control is disabled.
  screenShareState: (session: string) =>
    get<{ enabled: boolean; delivery: 'native' | 'described' | 'none'; reason: string; staged: boolean }>(`/api/chat/screen-frame?session=${encodeURIComponent(session)}`),
  screenShareSignal: (session: string, action: 'start' | 'stop') =>
    post<{ ok: boolean; sharing: boolean }>('/api/chat/screen-frame', { session, action }),
  /** Stage ONE frame for the next turn (latest-wins; held in memory, never written). */
  stageScreenFrame: (session: string, frame_b64: string) =>
    post<{ ok: boolean; staged: boolean }>('/api/chat/screen-frame', { session, action: 'frame', frame_b64 }),
  /** Pin a frame — the ONLY path that puts one on disk, as an ordinary attachment. */
  pinScreenFrame: (session: string, frame_b64: string) =>
    post<{ ok: boolean; path: string; name: string }>('/api/chat/screen-frame/pin', { session, frame_b64 }),
  /** How an attached image reaches the model on this chat's next turn: as an image
   *  (`accepted`), or as its text, with the server-composed `reason`. What that text is comes
   *  from the image's own extraction (`attachmentExtract`'s `read` and `unread`). Asked with the composer's
   *  agent/model (and the ACP `runtime` the pick runs on, if any) before a session exists; a
   *  session answers for itself. */
  chatImageInput: (session: string, sel: { agent?: string; model?: string; runtime?: string } = {}) => {
    const q = new URLSearchParams()
    if (session) q.set('session', session)
    if (sel.agent) q.set('agent', sel.agent)
    if (sel.model) q.set('model', sel.model)
    if (sel.runtime) q.set('runtime', sel.runtime)
    return get<ChatImageInput>(`/api/chat/image-input?${q.toString()}`)
  },

  // onboarding readiness + the in-flow fix (bind a chat model)
  onboarding: () => get<OnboardingState>('/api/onboarding'),
  /** Claim "How should I explain things?" just before its window opens: records the question as
   *  asked and writes nothing; a second claim is a 409. An answer is the Explanations default
   *  instead (`patchConfig('agent.explain', …)`), whose write records the question as asked. */
  answerExplain: (answer: 'skip') =>
    post<{ ok: boolean; state: OnboardingState }>('/api/onboarding/explain', { answer }),
  /** Record first-run progress — a PARTIAL merge at both levels, so each step sends
   *  only what it learned. Never read-modify-write the whole document. */
  saveOnboardingState: (patch: OnboardingStatePatch) =>
    post<{ ok: boolean; state: OnboardingState }>('/api/onboarding/state', patch),
  /** What other local agent tools on this machine hold. Read-only in both
   *  directions — it writes neither their config nor our home. A tool is read only when
   *  `lookIn` names its place (the step's Look in press) or the owner turned it on in Settings. */
  onboardingImportScan: (lookIn: string[] = []) => get<OnboardingImportScan>(`/api/onboarding/import${lookInQuery(lookIn)}`),
  /** Start importing the picked items: the job, which runs on in the gateway. The server
   *  RE-SCANS and keeps only the fingerprints its own scan found: ids travel, never items, so a
   *  caller can never name a directory to copy in. `accepted` carries, for each picked skill
   *  whose scan has warnings, the `consent` its scan showed: the warnings the user accepted,
   *  which its install checks against what it installs. */
  runOnboardingImport: (body: { fingerprints: string[]; accepted?: Record<string, string>; look_in?: string[] }) =>
    post<OnboardingImportJob>('/api/onboarding/import', body),
  /** The running or last import, with its report once finished — `null` when this gateway has
   *  run none (a first visit, or after a restart). */
  onboardingImportJob: () => get<{ job: OnboardingImportJob | null }>('/api/onboarding/import/job').then((r) => r.job),
  /** Stop the running import after the item it is on. */
  stopOnboardingImport: () => del('/api/onboarding/import/job'),
  /** Bare URL for EventSource — `status` frames (`OnboardingImportStatus`) twice a second. */
  onboardingImportStreamUrl: () => '/api/onboarding/import/stream',
  /** The model step's VERIFICATION — build what chat would build, and report the verdict.
   *  Always 200: a refusal is a body, not a throw, because the three envelope lines are
   *  the product here and an exception would flatten them into one string. */
  onboardingModelCheck: () => get<OnboardingModelCheck>('/api/onboarding/model-check'),
  /** Is a local Ollama reachable on localhost? A loopback round-trip, safe to
   *  call automatically; `detected:false` when nothing bindable answers. */
  detectLocalModel: () => get<LocalModelDetection>('/api/onboarding/local-model'),
  /** The OPT-IN LAN sweep. Calling this IS the explicit user action; nothing
   *  scans the network until it fires. Returns only endpoints that answered live. */
  scanLocalModels: () => post<{ endpoints: LocalModelEndpoint[] }>('/api/onboarding/local-model/scan', {}),
  /** One-click, credential-free setup of a discovered endpoint (mirrors `--seed-local-model`: no
   *  API key, nothing written to `config.json` as a secret). `bindChat` makes its model the chat
   *  model; without it the endpoint is added beside the provider already chosen, rebinding nothing. */
  bindLocalModel: (endpoint: string, bindChat: boolean) =>
    post<LocalModelBindResult>('/api/onboarding/local-model/bind', { endpoint, bind_chat: bindChat }),
  chatModels: () => get<ChatModelOption[]>('/api/models/chat'),
  // Replaces the use case's WHOLE chain, so it names the revision of the chain it was built from
  // (`activeChains`); a chain another tab, onboarding or a provider's removal changed since is
  // refused with `409 stale_write` rather than overwritten.
  setActiveModel: (useCase: string, models: string[], base: string) =>
    put<{ ok?: boolean; revision?: string }>(`/api/models/active/${encodeURIComponent(useCase)}`, { models }, basedOn(base)),
  // Re-embed what the bound embedding model has not embedded, in knowledge and memory. Answers the
  // running job when one is in flight, so a second caller joins it rather than racing it.
  // 409 {code:'model_not_ready'} if the model can't produce vectors.
  startEmbeddingReindex: () => post<ReindexJob>('/api/models/embedding/reindex'),
  embeddingReindexJobs: () => get<ReindexJobs>('/api/models/embedding/reindex'),
  embeddingReindexStreamUrl: (id: string) => `/api/models/embedding/reindex/${encodeURIComponent(id)}/stream`,

  // Slash commands offered in the composer "/" menu (backend excludes TUI-only
  // blocked commands + supplies one-line hints).
  slashCommands: () => get<{ name: string; description: string }[]>('/api/slash-commands'),
  // sessions
  chatSessions: (archived = false) =>
    get<ChatSessionSummary[]>(`/api/chat/sessions${archived ? '?archived=1' : ''}`),
  /** You have seen the chat through `through` (now when omitted): its unread mark clears on every
   *  window. Monotonic: an older instant changes nothing. */
  markChatSeen: (session: string, through?: string) =>
    post<{ ok: boolean; moved: string[] }>(`/api/chat/sessions/${encodeURIComponent(session)}/seen`, through ? { through } : {}),
  /** You have seen every chat through `through` (now when omitted): every unread mark clears. */
  markAllChatsSeen: (through?: string) =>
    post<{ ok: boolean; moved: boolean }>('/api/chat/seen', through ? { through } : {}),
  pinChatSession: (session: string, pinned: boolean) => patch(`/api/chat/sessions/${encodeURIComponent(session)}/pin`, { pinned }),

  // ── Agent Rooms ──
  // While `rooms.enabled` is off (the shipped default) the LIST answers `SwitchedOffView`, the
  // decided answer every switched-off read gives, because the chat page asks for it on every
  // visit. Every other route, one room's read included, refuses with `rooms_disabled` (403): each
  // addresses a room, and there are none while off. A room id is a strict slug, so it needs no
  // escaping; a MEMBER name is an agent-binding key and is encoded.
  rooms: (archived = false) =>
    get<{ rooms: RoomRecord[] } | SwitchedOffView>(`/api/rooms${archived ? '?archived=1' : ''}`),
  room: (id: string) => get<RoomDetail>(`/api/rooms/${encodeURIComponent(id)}`),
  createRoom: (title: string) => post<{ room: RoomRecord }>('/api/rooms', { title }),
  archiveRoom: (id: string) => post<{ room: RoomRecord }>(`/api/rooms/${encodeURIComponent(id)}/archive`),
  addRoomMember: (id: string, body: { name: string; role_blurb?: string; listen_policy?: RoomListenPolicy; profile_narrowing?: Record<string, unknown> }) =>
    post<{ room: RoomRecord }>(`/api/rooms/${encodeURIComponent(id)}/members`, body),
  removeRoomMember: (id: string, name: string) =>
    del(`/api/rooms/${encodeURIComponent(id)}/members/${encodeURIComponent(name)}`),
  // The human speaks. Only the human may POST here — a member's line is written by the turn
  // loop after its provider answers, never by a caller naming a speaker.
  // `confirm` is her yes to the question a room asks when the message would reopen a turn the
  // gateway cut off after it changed something (`repeatedSteps.askToRepeat`).
  postRoomMessage: (id: string, content: string, confirm?: string) =>
    post<RoomMessagePosted>(`/api/rooms/${encodeURIComponent(id)}/messages`, confirm ? { content, confirm } : { content }),
  // Finish a round a stopped gateway cut off, answering the message already on the transcript.
  // Idempotent, and NOT a resume for a budget pause — that one resumes on a human message only.
  // Asks first, as Retry does, when the cut-off turn changed something; `confirm` is her yes.
  continueRoom: (id: string, confirm?: string) =>
    post<{ room: RoomRecord }>(`/api/rooms/${encodeURIComponent(id)}/continue`, confirm ? { confirm } : undefined),
  // This room's OWN budget; 0 goes back to inheriting `rooms.round_budget`.
  setRoomRoundBudget: (id: string, roundBudget: number) =>
    patch<{ room: RoomRecord }>(`/api/rooms/${encodeURIComponent(id)}`, { round_budget: roundBudget }),
  roomExportUrl: (id: string, format: 'md' | 'json') =>
    `/api/rooms/${encodeURIComponent(id)}/export?format=${format}`,
  // ── chat organization: folders, tags, kanban tag-columns (backend already
  //    persists folder_id/tags/color_index per session; legacy web exposes these) ──
  chatFolders: () => get<ChatFolder[]>('/api/chat/folders'),
  createChatFolder: (name: string, parentId?: string) => post<ChatFolder>('/api/chat/folders', { name, parent_id: parentId || '' }),
  updateChatFolder: (id: string, body: Partial<ChatFolder>) => patch<ChatFolder>(`/api/chat/folders/${encodeURIComponent(id)}`, body),
  deleteChatFolder: (id: string) => del(`/api/chat/folders/${encodeURIComponent(id)}`),
  setSessionFolder: (session: string, folderId: string | null) => patch(`/api/chat/sessions/${encodeURIComponent(session)}/folder`, { folder_id: folderId || '' }),
  chatTags: () => get<ChatTag[]>('/api/chat/tags'),
  createChatTag: (name: string, color?: string) => post<ChatTag>('/api/chat/tags', { name, color: color || '' }),
  updateChatTag: (id: string, body: Partial<ChatTag>) => patch<ChatTag>(`/api/chat/tags/${encodeURIComponent(id)}`, body),
  deleteChatTag: (id: string) => del(`/api/chat/tags/${encodeURIComponent(id)}`),
  // Tags in and out, applied to the session's tags as stored when the write lands — never this page's
  // copy of the list, which another tab or the gateway (auto-tag, re-tag, bulk tag) may have changed
  // since. Answers with the tags as stored after.
  editSessionTags: (session: string, edit: { add?: string[]; remove?: string[] }) =>
    put<{ ok: boolean; tags: string[] }>(`/api/chat/sessions/${encodeURIComponent(session)}/tags`, edit),
  // A chat's bookmarked messages (its Session Map), by each message's `ts`, one in or out the same
  // way as the tags. Answers with the bookmarks as stored after.
  editSessionBookmarks: (session: string, edit: { add?: string[]; remove?: string[] }) =>
    put<{ ok: boolean; bookmarks: string[] }>(`/api/chat/sessions/${encodeURIComponent(session)}/bookmarks`, edit),
  // Suggested organization. The GET only READS — a suggestion never applies
  // itself; organizeAccept is the sole path that writes folder/tags from a proposal. It answers at
  // once: `pending` while the model is still sorting the chat, whose answer then arrives as a
  // `chat_organize` frame naming the chat.
  organizeSuggestion: (session: string, opts: ReadOptions & { llm?: boolean } = {}) =>
    get<{ proposal: OrganizeProposal | null; pending: boolean }>(`/api/chat/sessions/${encodeURIComponent(session)}/organize${opts.llm === false ? '?llm=0' : ''}`, { signal: opts.signal }),
  organizeAccept: (session: string, p: OrganizeProposal) =>
    post<{ ok: boolean; folder_id: string; tags: string[] }>(`/api/chat/sessions/${encodeURIComponent(session)}/organize/accept`, { folder_id: p.folder_id, folder_name: p.folder_name, tags: p.tags, source: p.source }),
  organizeDecline: (session: string, p: OrganizeProposal) =>
    post<{ ok: boolean; declined: boolean }>(`/api/chat/sessions/${encodeURIComponent(session)}/organize/decline`, { folder_id: p.folder_id, folder_name: p.folder_name, tags: p.tags, source: p.source }),
  // Magic re-tag: batch AI re-evaluation of every session's tags (board's
  // sparkle button). Progress arrives over /api/ws as retag_progress/retag_done.
  retagAllSessions: () => post<RetagJob>('/api/sessions/retag-all', {}),
  retagStatus: () => get<RetagJob>('/api/sessions/retag-all'),
  cancelRetag: () => post('/api/sessions/retag-all/cancel', {}),
  tagColumns: () => get<TagColumn[]>('/api/chat/tag-columns'),
  createTagColumn: (body: Partial<TagColumn>) => post<TagColumn>('/api/chat/tag-columns', body),
  updateTagColumn: (id: string, body: Partial<TagColumn>) => patch<TagColumn>(`/api/chat/tag-columns/${encodeURIComponent(id)}`, body),
  deleteTagColumn: (id: string) => del(`/api/chat/tag-columns/${encodeURIComponent(id)}`),
  reorderTagColumns: (ids: string[]) => put('/api/chat/tag-columns/order', { ids }),
  dropSessionToColumn: (session: string, columnId: string) => post(`/api/chat/sessions/${encodeURIComponent(session)}/drop`, { column_id: columnId }),
  // The whole history (`all=1`): a read of a chat that asks for no page is served its newest 200
  // messages, and the chat page has no older pages to fetch yet.
  chatSessionDetail: (key: string, read: ReadOptions = {}) => get<{ key: string; title: string; title_needs_model?: string; messages: ChatHistoryMsg[]; run_state: RunState; pending_questions?: QuestionCardFrame[]; agent?: string; model?: string; mode?: string; acp_provider?: string; acp_provider_agent?: string; reasoning_effort?: string; task_mode?: TaskMode; approval?: ApprovalMode; memory_mode?: string; queue?: { id: string; content: string; pastes?: { seq: number; lines: number; content: string }[]; widget_action?: boolean; restored?: boolean }[]; bookmarks?: string[]; side?: { open: boolean; messages: { role: string; content: string }[]; last_run_id?: string; is_complete?: boolean; partial?: string } | null
    /** Branch lineage: the parent's persisted HISTORY key (`dashboard:<key>`) when
     *  this session was branched, plus the parent's title resolved at read time. Served
     *  here — not carried in navigation state — so the breadcrumb survives a reload.
     *  `forked_from_title: ''` with a non-empty `forked_from` = the origin is gone. */
    forked_from?: string; forked_from_title?: string
    /** The project the chat is in, `""` for none: its header's chip, however the chat was opened. */
    project_id?: string
    /** Reply style. `reply_style` is what THIS conversation states (`''` = follows its agent);
     *  the rest is resolved by the backend, which owns the order: the composer displays
     *  `reply_style_source`, it never derives it. */
  } & Partial<ReplyStyleState> & Partial<ExplainState> & {
    /** Bring in helpers: whether this chat's agent may start helpers on its own (on unless she
     *  turned it off in the chat's gear). An older gateway says nothing: on. */
    helpers?: boolean
    /** The newest `chat_chunk.seq` these messages hold (read in the same step as them). A
     *  chat resuming the in-flight `streaming` partial drops chunks stamped at or below it. */
    stream_seq?: number
    /** What the context ring was last told — the `context_usage` frame's reading and window
     *  (`null` window = none declared or served) — or null before any turn said anything. */
    context_usage?: { pct: number | null; window?: number | null; parts?: ContextPart[] | null } | null
    /** The Settings → Models chain a turn here runs on when no model is picked for it, as the
     *  Models page names it: "Code & tools" for a chat working in a folder of its own while that
     *  chain binds a model, else "Chat". The model pill's Auto says it. */
    auto_chain?: string
    /** The folder the chat works in (its working directory), which its Working directory prompt
     *  opens on. */
    workspace_dir?: string
    /** True when the chat is linked to a channel thread other people read: a channel, a group,
     *  a DM with someone else, or one whose readers can't be told. What you write here stays
     *  here (`chat_runner._the_thread_told`), and the composer says so. */
    shared_thread?: boolean
    /** Present only on a conversation an APP started (`AppStarted`). A turn in it runs under
     *  that app's permissions, whoever sends the message: your approval switches never reach it,
     *  and the app approves none of its calls, so each one that needs approval asks you. */
  } & AppStarted>(`/api/chat/sessions/${encodeURIComponent(key)}?all=1`, read),
  /** Delete a chat for good. `stopRuns` stops the workflow runs it started itself with it
   *  (`?runs=stop`); without it they keep running. */
  deleteChatSession: (key: string, { stopRuns = false }: { stopRuns?: boolean } = {}) =>
    del(`/api/chat/sessions/${encodeURIComponent(key)}${stopRuns ? '?runs=stop' : ''}`),
  /** How many workflow runs a chat started itself are still going: what its Delete asks about. */
  chatRunsGoing: (key: string) => get<{ runs: number }>(`/api/chat/sessions/${encodeURIComponent(key)}/runs-going`),
  /** Set the per-conversation reply style. `''` resets it, so the conversation follows its agent
   *  (then the platform default) again. The response is the RE-RESOLVED state, not an echo: the
   *  backend owns the resolution order, so the composer shows what actually took effect. */
  setSessionReplyStyle: (session: string, style: string) =>
    patch<{ ok: boolean } & ReplyStyleState>(
      `/api/chat/sessions/${encodeURIComponent(session)}/reply-style`, { reply_style: style }),
  /** Set this chat's own explanations choice: an `explanations.json` id, or `''` to follow your
   *  default (`agent.explain`) again. The answer is the RE-RESOLVED state, with the reply-style
   *  state too, whose preview holds the whole text the next turn appends. */
  setSessionExplain: (session: string, explain: string) =>
    patch<{ ok: boolean } & ExplainState & ReplyStyleState>(
      `/api/chat/sessions/${encodeURIComponent(session)}/explain`, { explain }),
  /** Turn Bring in helpers on or off for this chat: whether its agent may start helpers on its own.
   *  The answer is what the chat now holds. */
  setSessionHelpers: (session: string, helpers: boolean) =>
    patch<{ ok: boolean; helpers: boolean }>(`/api/chat/sessions/${encodeURIComponent(session)}/helpers`, { helpers }),
  /** The reply styles a conversation or an agent can choose, in the order Chat preferences and the agent form list them. */
  replyStyles: () => get<ReplyStyleList>('/api/chat/reply-styles'),
  /** Create or replace one of your own styles (`styles/<name>.md`). The server applies the checks a
   *  style file meets at load; a refusal is a 400 whose message says why. */
  saveOwnReplyStyle: (name: string, body: { title: string; description: string; text: string }) =>
    put<{ ok: boolean; style: ReplyStyle }>(`/api/chat/reply-styles/own/${encodeURIComponent(name)}`, body),
  /** Remove one of your own styles. A chat or agent that chose it falls back to the next level down. */
  deleteOwnReplyStyle: (name: string) => del(`/api/chat/reply-styles/own/${encodeURIComponent(name)}`),
  // ── session lifecycle + bulk ──
  setSessionLifecycle: (session: string, body: { lifecycle?: 'active' | 'archived'; never_archive?: boolean }) =>
    patch<{ ok: boolean; lifecycle: string; never_archive: boolean }>(`/api/chat/sessions/${encodeURIComponent(session)}/lifecycle`, body),
  bulkSessions: (op: 'archive' | 'restore' | 'tag' | 'untag' | 'folder' | 'never_archive', keys: string[], args: { tag_id?: string; folder_id?: string; value?: boolean } = {}) =>
    post<{ ok: boolean; op: string; changed: string[]; unchanged: string[]; missing: string[] }>('/api/chat/sessions/bulk', { op, keys, ...args }),
  autoArchiveSessions: (opts: { dry_run?: boolean; active_session?: string } = {}) =>
    post<{ ok: boolean; enabled: boolean; days: number; keys: string[]; count: number }>('/api/chat/sessions/auto-archive', opts),
  // ── session templates + export ──
  sessionTemplates: () =>
    get<{ templates: SessionTemplate[] }>('/api/chat/sessions/templates').then((d) => d.templates),
  createSessionTemplate: (body: SessionTemplateInput) =>
    post<{ ok: boolean; template: SessionTemplate }>('/api/chat/sessions/templates', body),
  updateSessionTemplate: (id: string, body: SessionTemplateInput) =>
    put<{ ok: boolean; template: SessionTemplate }>(`/api/chat/sessions/templates/${encodeURIComponent(id)}`, body),
  deleteSessionTemplate: (id: string) =>
    del(`/api/chat/sessions/templates/${encodeURIComponent(id)}`),
  /** Export URL — a plain link, so the browser downloads via Content-Disposition
   *  rather than this client buffering the transcript in memory. */
  sessionExportUrl: (key: string, format: 'md' | 'json') =>
    `/api/chat/sessions/${encodeURIComponent(key)}/export?format=${format}`,
  /** Share a chat as a redacted, READ-ONLY artifact in this instance's own library.
   *  POST because it creates durable state, and nothing publishes it anywhere:
   *  there is no public link and no token — an artifact the owner can open, and nobody
   *  else can reach without this gateway's session auth. */
  shareSession: (key: string) =>
    post<{ ok: boolean; slug: string; name: string; kind: ArtifactKind; readonly: boolean; redacted: boolean }>(
      `/api/chat/sessions/${encodeURIComponent(key)}/share`, {}),
  createChatSession: (opts: { name?: string; agent?: string; model?: string; memory_mode?: MemoryMode; mode?: string; project_id?: string } = {}) =>
    post<ChatSession>('/api/chat/sessions', opts),
  setSessionAgent: (session: string, agent: string) => post(`/api/chat/sessions/${session}/agent`, { agent }),
  setSessionAcpAgent: (session: string, body: { provider: string; provider_agent?: string; model?: string; reasoning_effort?: ReasoningEffort }) =>
    post(`/api/chat/sessions/${session}/acp-agent`, body),
  setSessionModel: (session: string, model: string) => post(`/api/chat/sessions/${session}/model`, { model }),
  setReasoningEffort: (session: string, reasoning_effort: ReasoningEffort) =>
    post(`/api/chat/sessions/${session}/reasoning-effort`, { reasoning_effort }),
  /** `pick` numbers a chat's pick, increasing for the chat: the gateway refuses one numbered no
   *  higher than the last it took on that control (`409 stale_pick`), so a pick given up on cannot
   *  land after a newer one. Without it the request is taken as it always was. */
  setApprovalMode: (mode: ApprovalMode, session = '', pick?: number) => post('/api/chat/mode', pick === undefined ? { mode, session } : { mode, session, pick }),
  setTaskMode: (mode: TaskMode, session = '', pick?: number) => post('/api/chat/task-mode', pick === undefined ? { mode, session } : { mode, session, pick }),
  /** The sandbox and the reach of a chat's next turn, as its Execution Boundary control shows them:
   *  an open chat's (`session`), or a new chat's on the agent CLI `runtime` names (none: the built-in
   *  agent). The gateway writes each reading's words; the control shows them as they come. */
  chatBoundary: ({ session = '', runtime = '', loop, kind = '' }: { session?: string; runtime?: string; loop?: 'attended' | 'unattended'; kind?: string } = {}) => {
    const q = new URLSearchParams()
    if (session) q.set('session', session)
    if (runtime) q.set('runtime', runtime)
    if (loop) q.set('loop', loop)
    if (loop && kind) q.set('kind', kind)
    const qs = q.toString()
    return get<ChatBoundary>(`/api/chat/boundary${qs ? `?${qs}` : ''}`)
  },
  /** What switching the open chat `session` to `model` on the provider entry `provider` costs its
   *  next reply, read before the switch (`SwitchPrice`). */
  chatSwitchPrice: (session: string, provider: string, model: string) =>
    get<SwitchPrice>(`/api/chat/switch-price?${new URLSearchParams({ session, provider, model })}`),

  // Chat plan mode — a chat bound to the SAME stepwise planning walkthrough the
  // loop/code planners use (`PlanSession`/`PlanStep` above, not a second shape). Manual
  // only: `chatPlanActivate` is the sole way a chat acquires one, so a quick task never
  // grows a review gate. While a step awaits review the session sits in the `plan` task
  // mode and the backend's tool gate — not a prompt — is what refuses to execute.
  chatPlanSession: (session: string, opts: ReadOptions = {}) =>
    get<ChatPlanWire>(`/api/chat/sessions/${encodeURIComponent(session)}/plan-session`, opts),
  /** Open (or, mid-conversation, extend) the walkthrough. A turn in flight runs to its end and
   *  the chat plans from the next one (`after_turn: true`, the mode changes when it ends), unless
   *  `stop` asks to stop it now: `parked: true`, stopped as a Stop stops it, with the same card,
   *  and the transcript is otherwise left intact. `task_mode` is the chat's mode now. */
  chatPlanActivate: (session: string, opts: { stop?: boolean } = {}) =>
    post<{ ok: boolean; session: PlanSession; parked: boolean; after_turn: boolean; task_mode: TaskMode }>(
      `/api/chat/sessions/${encodeURIComponent(session)}/plan/activate`, opts.stop ? { stop: true } : undefined,
    ),
  // The markdown replaces the step's whole body, so the edit names the draft it was made on
  // (`PlanStep.revision`): an edit of a draft a redraft has since replaced is refused with
  // `409 stale_write` instead of putting the old draft back.
  chatPlanEdit: (session: string, stepId: string, markdown: string, base: string) =>
    post<{ ok: boolean; session: PlanSession }>(
      `/api/chat/sessions/${encodeURIComponent(session)}/plan/edit`, { step_id: stepId, markdown }, basedOn(base)),
  chatPlanComment: (session: string, stepId: string, text: string) =>
    post<{ ok: boolean; session: PlanSession }>(
      `/api/chat/sessions/${encodeURIComponent(session)}/plan/comment`, { step_id: stepId, text }),
  /** Approve a step. When it completes the walkthrough the reply carries the restored
   *  task mode, and `resumed` says whether a parked run was continued server-side. */
  /** Approve a plan step. `run: 'fresh'` runs the approved plan in a new chat whose only message
   *  is the plan (`fresh_session` names it); only an approval that completes the plan may. It
   *  names the step as it was shown (`base`, its `review_revision`): a step changed since is
   *  refused `409 stale_write`, and a fresh run over a step not approved as it is now, `409
   *  plan_step_reviewed_again`. */
  chatPlanApprove: (session: string, stepId: string, run: 'here' | 'fresh', base: string) =>
    post<{ ok: boolean; session: PlanSession; complete: boolean; resumed: boolean; task_mode: TaskMode; fresh_session?: string | null }>(
      `/api/chat/sessions/${encodeURIComponent(session)}/plan/approve`, run === 'fresh' ? { step_id: stepId, run } : { step_id: stepId }, basedOn(base)),
  chatPlanCancel: (session: string) =>
    post<{ ok: boolean; task_mode: TaskMode }>(
      `/api/chat/sessions/${encodeURIComponent(session)}/plan/cancel`),

  // composer tools: prompt optimizer + speech-to-text transcription.
  optimizePrompt: (prompt: string, context = '') =>
    post<{ optimized?: string; changed?: boolean; added?: string[] }>('/api/optimizer/optimize', { prompt, context }),
  /** Transcribe a recording. `duplex` marks a hands-free capture: the backend then
   *  checks the transcript against what it last spoke and answers
   *  `{ text: '', filtered: 'echo' }` when the microphone heard the assistant.
   *  `input_origin`/`disclaimer` ride back so the turn can be
   *  honest about having been dictated.
   *
   *  `seconds` is the clip's length: the gateway's deadline scales with it, and so does the wait
   *  here (`transcribeDeadlineMs`), which ends as `stt_timeout` when the gateway never answers.
   *  Aborting `signal` (the composer's Cancel) rejects with the abort, for the caller to handle. */
  transcribeAudio: async (
    blob: Blob,
    opts?: { duplex?: boolean; session?: string; seconds?: number; signal?: AbortSignal },
  ): Promise<Transcription> => {
    const fd = new FormData()
    fd.append('audio', blob, 'recording.webm')
    const qs = new URLSearchParams()
    if (opts?.duplex) qs.set('duplex', 'true')
    if (opts?.session) qs.set('session', opts.session)
    if (opts?.seconds && opts.seconds > 0) qs.set('seconds', opts.seconds.toFixed(1))
    const url = qs.toString() ? `/api/stt/transcribe?${qs}` : '/api/stt/transcribe'
    const ms = transcribeDeadlineMs(opts?.seconds, blob.size)
    const waited = new AbortController()
    const timer = setTimeout(() => waited.abort(), ms)
    const cancel = () => waited.abort()
    opts?.signal?.addEventListener('abort', cancel, { once: true })
    const timedOut = (): Transcription => ({ error: `PersonalClaw didn’t answer within ${waitSaid(ms)}. Try again.`, code: 'stt_timeout' })
    try {
      const r = await pairFetch(url, { method: 'POST', headers: { ...SK }, body: fd, signal: waited.signal })
      const data = await r.json().catch(() => ({}))
      if (opts?.signal?.aborted) throw new DOMException('Transcription cancelled', 'AbortError')
      if (waited.signal.aborted) return timedOut()
      // `code` rides along so a composer keys on it, never on the words (`transcriptionFailure`).
      // A deadline answers in the gateway's one envelope (`{"error": {"code", "message"}}`).
      if (!r.ok) {
        const e = data?.error
        const said = typeof e === 'string' ? e : e?.message
        return { error: said || `HTTP ${r.status}`, code: (e && typeof e === 'object' ? e.code : undefined) ?? data?.code }
      }
      return data
    } catch (e) {
      if (!opts?.signal?.aborted && waited.signal.aborted) return timedOut()
      throw e
    } finally {
      clearTimeout(timer)
      opts?.signal?.removeEventListener('abort', cancel)
    }
  },

  // send / control
  // color_theme rides along automatically (issue 650): the backend's persona
  // injection was a live reader of a key NO client ever wrote — the picker sold
  // "a terse operator voice" while activate() only touched localStorage and CSS.
  // Centralized here so every send path (chat, steer, comment-target) carries it;
  // the server gates on first-turn-of-session and its own closed theme set.
  //
  // `routing_suggestion` is the SAME payload the server also broadcasts over WS. It rides
  // the response because the broadcast is among a send's first frames, and a chat created
  // BY this send remounts ChatSession (closing its socket) before the frame arrives — so
  // the WS copy is unreachable exactly on a new chat's first message (issue 569). A
  // response is causally after its request, so this copy cannot be raced.
  //
  // Every send names its message (`ids.messageId`, minted when the caller names none), and a steer
  // the turn it is for (`ids.expectedMessageId`): the gateway runs a message once per id, and a
  // steer whose turn is no longer the running one is refused with nothing kept (`no_running_turn`,
  // `turn_not_current`, `turn_not_steerable`).
  sendChat: (message: string, session: string, meta?: object, queue_mode?: string, input_origin?: string, ids?: { messageId?: string; expectedMessageId?: string }) => {
    const color_theme = activePersonaTheme()
    const client_message_id = ids?.messageId ?? newMessageId()
    return post<ChatReceipt>('/api/chat?ws=1', { message, session, meta, client_message_id, ...(ids?.expectedMessageId ? { expected_message_id: ids.expectedMessageId } : {}), ...(queue_mode ? { queue_mode } : {}), ...(input_origin ? { input_origin } : {}), ...(color_theme ? { color_theme } : {}) })
  },
  // Cancel a still-pending queued message (mid-stream FIFO) by its queue id.
  cancelQueued: (session: string, queueId: string) => del(`/api/chat/sessions/${encodeURIComponent(session)}/queue/${encodeURIComponent(queueId)}`),
  // `stopped`: whether THIS press stopped a turn. False when nothing was running, a stop was
  // already under way, or the runtime had no turn in flight — the turn's own `chat_done` says how
  // it ended then.
  // Stop names the turn it means (`messageId`: `run_state.turn.message_id`); the gateway answers
  // 409 `turn_not_current` and changes nothing when that turn is no longer the one running.
  // `withdrawn` is the queued messages a soft stop removed unsent.
  stopChat: (session: string, force = false, messageId?: string) =>
    post<{ ok: boolean; stopped: boolean; withdrawn?: string[] }>(`/api/chat/sessions/${session}/stop${force ? '?force=true' : ''}`, messageId ? { message_id: messageId } : {}),
  /** How one turn went, by the id of the message that started it (or of a steer or merged message
   *  that ran in it): queued, running (with its run state) or settled (with its outcome and reply). */
  turn: (session: string, messageId: string) =>
    get<ChatTurnDocument>(`/api/chat/sessions/${encodeURIComponent(session)}/turns/${encodeURIComponent(messageId)}`),
  approve: (session: string, action: string, request_id?: string) =>
    post(`/api/chat/sessions/${session}/approve`, { action, request_id }),
  /** Their answer to an agent's question (one per question), or their Skip. Refused with
   *  `question_answered` / `question_ended` (409) once it no longer waits, saying which. */
  answerChatQuestion: (session: string, question: string, body: { answers: QuestionAnswer[] } | { skip: true }) =>
    post<{ ok: boolean; outcome: string }>(`/api/chat/sessions/${encodeURIComponent(session)}/questions/${encodeURIComponent(question)}/answer`, body),

  // side chat (stage 6) — an isolated throwaway chat against a snapshot of the
  // session; streams deltas over the `chat.side_result` WS event.
  sideOpen: (session: string) => post<{ ok: boolean }>(`/api/chat/sessions/${session}/side/open`, {}),
  sideTurn: (session: string, question: string) => post<{ ok: boolean; run_id: string }>(`/api/chat/sessions/${session}/side/turn`, { question }),
  sideClose: (session: string) => post<{ ok: boolean }>(`/api/chat/sessions/${session}/side/close`, {}),
  // /undo N — roll back the last N conversation turns. Returns
  // how many turns were removed + an honest notice that side effects were NOT reverted.
  undoChat: (session: string, n = 1) =>
    post<{ ok: boolean; turns_undone: number; notice: string }>(`/api/chat/sessions/${session}/undo`, { n }),
  // /rewind-to-turn N — the FILESYSTEM counterpart of /undo:
  // restores the files the turns after N backed up before editing, names the ones they changed
  // with no backup, and never touches the transcript. GET is a read-only preview (what would
  // change, with diffs); POST needs confirm:true.
  rewindPreview: (session: string, turn: number) =>
    get<RewindPreviewWire>(`/api/chat/sessions/${session}/rewind?turn=${turn}`),
  rewindToTurn: (session: string, turn: number) =>
    post<RewindApplyWire>(`/api/chat/sessions/${session}/rewind`, { turn, confirm: true }),

  // auto-nudge: a reactive same-session loop — when a turn completes and no user
  // input arrives within idle_secs, the service injects `message` into the SAME
  // session (survives reload/restart). Disabled (503) unless PERSONALCLAW_AUTONUDGE
  // is set; the UI degrades to a "not enabled" state then.
  autonudgeGet: (session: string) =>
    get<{ enabled: boolean; loop: NudgeLoop | null }>(`/api/autonudge/session/${encodeURIComponent(session)}`),
  autonudgeStart: (body: { session_name: string; message: string; idle_secs?: number; max_cycles?: number }) =>
    post<{ ok: boolean; loop: NudgeLoop }>('/api/autonudge', body),
  autonudgeUpdate: (loopId: string, body: { message?: string; idle_secs?: number; max_cycles?: number; active?: boolean }) =>
    patch<{ ok: boolean; loop: NudgeLoop }>(`/api/autonudge/${encodeURIComponent(loopId)}`, body),
  autonudgeDelete: (loopId: string) => del(`/api/autonudge/${encodeURIComponent(loopId)}`),

  // session title: set explicitly, or have the model generate one from the convo.
  renameSession: (session: string, title: string) =>
    patch<{ ok: boolean; title: string }>(`/api/chat/sessions/${encodeURIComponent(session)}/title`, { title }),
  // `needs_model`: nothing was asked (no model is chosen for the chores); the sentence says so.
  generateTitle: (session: string) =>
    post<{ ok: boolean; title?: string; needs_model?: string }>(`/api/chat/sessions/${encodeURIComponent(session)}/generate-title`),

  // message actions (stage 4) — all stream the new reply over the dashboard WS.
  // Retry or Regenerate over steps that may have changed something is answered with the gateway's
  // question (`retry_repeats_steps`, `pages/chat/repeatedSteps.tsx`); `confirm` is their yes to it.
  regenerate: (session: string, confirm?: string) =>
    post<{ ok: boolean }>(`/api/chat/sessions/${session}/regenerate`, confirm ? { confirm } : undefined),
  // Switch which regenerated answer variant is active on the latest assistant turn.
  // The backend swaps the message content + broadcasts chat_variant_switch (echoed to
  // every tab); returns the now-active index. 409 if the session is mid-turn.
  switchVariant: (session: string, index: number) =>
    post<{ ok: boolean; index: number }>(`/api/chat/sessions/${session}/switch-variant`, { index }),
  editResend: (session: string, content: string, ts?: string, index?: number, messageId?: string, rewind?: boolean, ask?: { again?: boolean; confirm?: string; widget?: boolean }, pastes?: { seq: number; lines: number; content: string }[]) =>
    post<{ ok: boolean; rewound: number } & Partial<ChatReceipt>>(`/api/chat/sessions/${session}/edit-resend`,
      // Prefer the original turn's ts to LOCATE the message; always send the index
      // as a fallback (un-hydrated optimistic turns have no ts). The message sent in its place
      // is a new one, named by its own id (`client_message_id`): a resend sent twice runs once.
      // rewind=true → fork-and-swap (edit ANY past turn): retain the discarded tail
      // on the edited message + reset the provider so context rebuilds truncated.
      // again=true → their message sent as it is (Rewind to here, a resend they did not change): its
      // turn runs again, and the gateway asks first when that turn finished steps that may have
      // changed something (`retry_repeats_steps`); `confirm` is their yes to that question.
      // pastes = the blocks they pasted into it, which `content` holds in their markers' place
      // (`asSent`): their row keeps them, so their bubble shows each as its chip.
      // widget_action = the message shown came from a widget: the gateway grants none of its
      // links, whichever row it locates (a mark from the page can only take grants away).
      { content, ...(ts ? { ts } : {}), ...(index !== undefined ? { index } : {}), client_message_id: messageId ?? newMessageId(), ...(rewind ? { rewind: true } : {}), ...(ask?.again ? { again: true } : {}), ...(ask?.confirm ? { confirm: ask.confirm } : {}), ...(ask?.widget ? { widget_action: true } : {}), ...(pastes?.length ? { pastes } : {}) }),
  // Send now: interrupt the running turn but KEEP the queue (unlike /stop). Optional queueId
  // promotes that queued message to the front so it runs next (queue_promoted WS echo). In a chat
  // where no turn runs, a queueId that waits there (one that waited through a restart) starts at
  // once (`started: true`).
  interruptChat: (session: string, queueId?: string) =>
    post<{ ok: boolean; started?: boolean; info?: string }>(`/api/chat/sessions/${session}/interrupt`, queueId ? { queue_id: queueId } : {}),
  forkSession: (session: string, at_message_index?: number) =>
    post<{ ok: boolean; key: string; title: string; messages: number; prompt?: string }>(`/api/chat/sessions/${session}/fork`, at_message_index != null ? { at_message_index } : {}),
  // Restore a rewind tail as a NEW fork — reconstructs pre-edit
  // history + the retained tail into a fresh session (restore = fork, never swap).
  forkRewound: (session: string, index: number, snapshot_index?: number) =>
    post<{ ok: boolean; key: string; title: string; messages: number }>(`/api/chat/sessions/${session}/fork-rewound`, { index, ...(snapshot_index != null ? { snapshot_index } : {}) }),
  /** Read `text` aloud. `request` is this page's own name for the reading: the audio streams to every page
   *  with the chat open, and only the page whose name its frames carry plays it. */
  voiceSynthesize: (text: string, session: string, request: string) => post<{ ok: boolean; chunks: number }>('/api/voice/synthesize', { text, session, request }),

  // ── Voice profiles + bindings ──────────────────────────────────────────────
  /** Every profile plus the binding map, in one read. */
  voiceProfiles: () => get<VoiceProfilesListing>('/api/voice/profiles'),
  voiceProfileCreate: (body: VoiceProfileDraft) => post<VoiceProfile>('/api/voice/profiles', body),
  /** Patch the mutable fields. The server decides which are mutable; a rejected
   *  field comes back as a typed reason, so never pre-filter here. */
  voiceProfileUpdate: (id: string, body: Partial<VoiceProfileDraft>) =>
    put<VoiceProfile>(`/api/voice/profiles/${encodeURIComponent(id)}`, body),
  /** Record, artifacts, and any bindings — one call, no orphan bindings left behind. */
  voiceProfileDelete: (id: string) => del(`/api/voice/profiles/${encodeURIComponent(id)}`),
  /** Consent is PROVENANCE, not a gate on local synthesis: recording it
   *  unlocks warning-free agentic bindings, and its absence is never an error. */
  voiceProfileConsentRecord: (id: string, consent_text: string) =>
    post<VoiceProfile>(`/api/voice/profiles/${encodeURIComponent(id)}/consent`, { consent_text }),
  voiceProfileConsentVerify: (id: string) =>
    post<VoiceProfile>(`/api/voice/profiles/${encodeURIComponent(id)}/consent/verify`, {}),
  voiceProfileConsentRevoke: (id: string) => del(`/api/voice/profiles/${encodeURIComponent(id)}/consent`),
  /** Pin a generation's seed + audio so "the voice I got on Tuesday" is reproducible. */
  voiceProfileLock: (id: string, history_index: number) =>
    post<VoiceProfile>(`/api/voice/profiles/${encodeURIComponent(id)}/lock`, { history_index }),
  voiceProfileUnlock: (id: string) => post<VoiceProfile>(`/api/voice/profiles/${encodeURIComponent(id)}/unlock`, {}),
  /** Bind one surface (or `default`). `warning` is advisory — the server warns on a
   *  consent-less clone bound to an agentic surface and never refuses the bind. */
  voiceBindingSet: (surface: string, profile_id: string) =>
    put<{ bindings: VoiceBindings; warning: string }>('/api/voice/bindings', { surface, profile_id }),
  voiceBindingClear: (surface: string) => del(`/api/voice/bindings?surface=${encodeURIComponent(surface)}`),
  /** One-click migration: the active flat TTS selection becomes a design-kind
   *  profile bound `default`. Only ever on an explicit click — nothing calls this
   *  on a startup path. 409 `no_active_voice` when no TTS model is bound. */
  voiceMigrate: (name = '') => post<VoiceProfile>('/api/voice/migrate', name ? { name } : {}),
  /** Which level wins for a surface, and why — the resolver made legible so the
   *  bindings table never re-implements the precedence chain client-side. */
  voiceResolve: (surface: string) =>
    get<VoiceResolution>(`/api/voice/resolve?surface=${encodeURIComponent(surface)}`),

  // ── Unified Loop client (/api/loops, kind-aware) — the ONE surface for every kind
  // (goal/code/general/design). EVERY FE surface (Goal + Code) is migrated onto these
  // (uLoop*); the legacy loop*/code* methods + the /api/code routes are deleted. The `u`
  // prefix is now purely historical (no legacy loop* names left to collide with).
  // Methods mirror loop_routes.py 1:1.
  uLoops: (params?: { projectId?: string; kind?: LoopKind }) => {
    const q = new URLSearchParams()
    if (params?.projectId) q.set('project_id', params.projectId)
    if (params?.kind) q.set('kind', params.kind)
    const qs = q.toString()
    return get<{ loops: Loop[] }>(`/api/loops${qs ? `?${qs}` : ''}`).then((d) => d.loops)
  },
  uLoop: (id: string) => get<Loop>(`/api/loops/${encodeURIComponent(id)}`),
  uLoopReport: (id: string) => get<{ report: string; log: string }>(`/api/loops/${encodeURIComponent(id)}/report`),
  uLoopStreamUrl: (id: string) => `/api/loops/${encodeURIComponent(id)}/stream`,
  classifyULoop: (kind: LoopKind, task: string) =>
    post<UnifiedLoopClassification>('/api/loops/classify', { kind, task }),
  // Guided decomposition: memory-checked question-tree for a created loop's goal.
  grillTree: (id: string) => post<GrillTreeResult>(`/api/loops/${encodeURIComponent(id)}/grill-tree`, {}),
  validateULoop: (body: Record<string, unknown>) => post<LoopValidation>('/api/loops/validate', body),
  createULoop: (body: Record<string, unknown>) => post<Loop>('/api/loops', body),
  // A rename, a workspace re-bind or what the loop runs on: the values it names, so no revision. A
  // write carrying the plan, a capability list or `kind_config` replaces those from the caller's
  // copy — `saveULoopSpec`.
  updateULoop: (id: string, body: { name?: string; workspace_dir?: string; provider?: string; provider_agent?: string; report?: LoopReport }) => put<Loop>(`/api/loops/${encodeURIComponent(id)}`, body),
  // A spec write built from the loop this page read — Plan Review's launch, the design cockpit's
  // token overrides — so it names that read's revision (`Loop.revision`). The planner's finalize or
  // another tab may have written the spec since; that copy is refused with `409 stale_write`.
  saveULoopSpec: (id: string, body: Record<string, unknown>, base: string) =>
    put<Loop>(`/api/loops/${encodeURIComponent(id)}`, body, basedOn(base)),
  uLoopAction: (id: string, action: 'start' | 'pause' | 'resume' | 'stop') =>
    pairFetch(`/api/loops/${encodeURIComponent(id)}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json', ...SK }, body: JSON.stringify({ action }) }).then(j<Loop>),
  /** Its owner commits a code session's uncommitted changes with *message* (`POST /api/loops/{id}/commit`):
   *  the loop's own workspace, once the loop has ended; nothing is pushed. */
  loopCommit: (id: string, message: string) => post<{ ok: boolean; sha: string }>(`/api/loops/${encodeURIComponent(id)}/commit`, { message }),
  uLoopNudge: (id: string, text: string, taskId?: string) => post(`/api/loops/${encodeURIComponent(id)}/nudge`, taskId ? { text, task_id: taskId } : { text }),
  deleteULoop: (id: string) => pairFetch(`/api/loops/${encodeURIComponent(id)}`, { method: 'DELETE', headers: { ...SK } }).then(async (r) => { if (!r.ok) throw await apiError(r) }),
  uLoopQueue: (id: string, taskIds: string[], action: 'queue' | 'unqueue' = 'queue') =>
    post<{ ok: boolean; queued_task_ids: string[] }>(`/api/loops/${encodeURIComponent(id)}/queue`, { task_ids: taskIds, action }),
  uLoopAutopilot: (id: string, on: boolean) =>
    post<{ ok: boolean; autopilot: boolean }>(`/api/loops/${encodeURIComponent(id)}/autopilot`, { on }),
  /** Let an Unattended loop's agent CLI approve its own calls, or take that back. Turning it on is
   *  asked of the owner in the gateway's own words first (`withSecurityConsent`); off never asks. */
  setLoopAgentCliSelfApproval: (id: string, allowed: boolean) =>
    withSecurityConsent((c) => put<{ ok: boolean; agent_cli_self_approval: LoopAgentCliSelfApproval }>(
      `/api/loops/${encodeURIComponent(id)}/agent-cli-self-approval`, c ? { allowed, confirm: true } : { allowed })),
  /** The finished work an Attended code loop waits for you to merge, for review. */
  uLoopMergeReview: (id: string) => get<LoopMergeReview>(`/api/loops/${encodeURIComponent(id)}/merge`),
  /** Approve merging the reviewed work, each task at the commit the review showed; the loop resumes. */
  uLoopMerge: (id: string, tips: Record<string, string>) =>
    post<{ ok: boolean; loop: Loop }>(`/api/loops/${encodeURIComponent(id)}/merge`, { tips, confirm: true }),
  /** The finished task's work a Code loop paused on because it conflicts with the workspace. */
  uLoopConflictReview: (id: string) => get<LoopConflictReview>(`/api/loops/${encodeURIComponent(id)}/conflict`),
  /** Redo the task on top of the workspace, or drop its work, at the commit the page showed; the loop resumes. */
  uLoopConflict: (id: string, choice: 'redo' | 'drop', taskId: string, tip: string) =>
    post<{ ok: boolean; loop: Loop }>(`/api/loops/${encodeURIComponent(id)}/conflict`, { choice, task_id: taskId, tip, confirm: true }),
  // The task work an ended run kept because it was not merged (`loop/kept_work.py`): its owner
  // merges it into the workspace or discards it, one task at a time.
  uLoopKeptWork: (id: string) => get<KeptWorkReview>(`/api/loops/${encodeURIComponent(id)}/kept-work`),
  /** Merge one task's kept work at the commit its review showed (`tip`). */
  uLoopKeptMerge: (id: string, taskId: string, tip: string) =>
    post<{ ok: boolean } & KeptWorkReview>(`/api/loops/${encodeURIComponent(id)}/kept-work/${encodeURIComponent(taskId)}/merge`, { tip, confirm: true }),
  uLoopKeptDiscard: (id: string, taskId: string) =>
    del(`/api/loops/${encodeURIComponent(id)}/kept-work/${encodeURIComponent(taskId)}`),
  uLoopPlanSession: (id: string) => get<{ session: PlanSession | null }>(`/api/loops/${encodeURIComponent(id)}/plan-session`).then((d) => d.session),
  uLoopPlanStart: (id: string) => post<{ ok: boolean; planning: boolean }>(`/api/loops/${encodeURIComponent(id)}/plan/start`, {}),
  uLoopPlanRetry: (id: string) => post<{ ok: boolean; planning: boolean }>(`/api/loops/${encodeURIComponent(id)}/plan/retry`, {}),
  // Names the step as it was shown (`PlanStep.review_revision`), like `chatPlanApprove`.
  uLoopPlanApprove: (id: string, stepId: string, base: string) => post<{ ok: boolean; planning: boolean }>(`/api/loops/${encodeURIComponent(id)}/plan/approve`, { step_id: stepId }, basedOn(base)),
  uLoopPlanComment: (id: string, stepId: string, text: string) => post<{ ok: boolean; planning: boolean }>(`/api/loops/${encodeURIComponent(id)}/plan/comment`, { step_id: stepId, text }),
  // Names the draft it was made on (`PlanStep.revision`), like `chatPlanEdit`.
  uLoopPlanEdit: (id: string, stepId: string, markdown: string, base: string) => post<{ ok: boolean; session: PlanSession }>(`/api/loops/${encodeURIComponent(id)}/plan/edit`, { step_id: stepId, markdown }, basedOn(base)),

  // Design kind — the comprehensive default token set + its schema (global), and a
  // design loop's RESOLVED token tree + CSS-variable block for the live canvas.
  designDefaultTokens: (scheme: 'light' | 'dark' = 'light') =>
    get<{ tokens: Record<string, unknown>; schema: Record<string, unknown>; resolved: Record<string, unknown>; css: string; overrides: Record<string, unknown>; scheme: string }>(`/api/design/tokens/default?scheme=${scheme}`),
  uLoopDesignTokens: (id: string, scheme: 'light' | 'dark' = 'light') =>
    get<{ resolved: Record<string, unknown>; css: string; overrides: Record<string, unknown>; scheme: string }>(`/api/loops/${encodeURIComponent(id)}/design/tokens?scheme=${scheme}`),

  // notifications — items keyed by `ts` (the backend ack/unack/delete take ts,
  // NOT job_id; the old job_id ack was a no-op for most items), NEWEST FIRST: the server states
  // the order, and every list shows the log as it comes, never turned around.
  notifications: () => get<{ notifications: NotificationItem[]; unread: number }>('/api/notifications'),
  ackNotification: (ts: string) => post('/api/notifications/ack', { ts }),

  // Live status snapshot (uptime/version/counts/update/YOLO) — powers the
  // dashboard Hero + System Health widgets.
  status: () => get<DashboardStatus>('/api/status'),
  // Pending tool approvals (dashboard Action Center). resolveApproval mirrors the
  // in-chat approve/reject, keyed by the approval id.
  approvals: () => get<PendingApproval[]>('/api/approvals'),
  /** Everything running now and the just-finished tail (`running_now`): one list every reader of
   *  live work reads, read again when a `running_changed` frame says it moved. */
  running: () => get<RunningList>('/api/running'),
  runningCount: () => get<RunningCount>('/api/running/count'),
  /** Everything waiting on you (`waiting.py`): one list every surface reads, read again when a
   *  `waiting_changed` frame says it moved. Each item is answered at its own source's route. */
  waiting: () => get<WaitingList>('/api/waiting'),
  /** Whether the microphone is live, as the desktop shell said it, and which capture sources hold
   *  it (`handlers/listening.py`): read again when a `listening` frame says it changed. */
  listening: () => get<{ on: boolean; sources: string[]; since: string | null }>('/api/listening'),
  resolveApproval: (id: string, action: 'approve' | 'reject') =>
    post<{ ok: boolean }>(`/api/approvals/${encodeURIComponent(id)}/${action}`, {}),
  // Content-free push. `pushStatus` carries the VAPID PUBLIC key
  // and nothing secret — it is the key the browser needs as `applicationServerKey`, and
  // `push_status()` is the only shape the route serves precisely so the private half
  // cannot be added to a response by accident.
  pushStatus: () => get<PushStatus>('/api/push'),
  pushSubscribe: (device_id: string, subscription: unknown) =>
    post<{ ok: boolean; device_id: string }>('/api/push/subscribe', { device_id, subscription }),
  pushUnsubscribe: (device_id: string) =>
    post<{ ok: boolean }>('/api/push/unsubscribe', { device_id }),
  // The relay backend's device half — the store app's vendor push token, held per
  // device id. The token is a routing capability against the vendor push service, so it
  // travels in the body once and is never echoed back by any read route.
  pushRelayRegister: (device_id: string, platform: string, token: string) =>
    post<{ ok: boolean; device_id: string }>('/api/push/relay-register', {
      device_id,
      platform,
      token,
    }),
  pushRelayUnregister: (device_id: string) =>
    post<{ ok: boolean }>('/api/push/relay-unregister', { device_id }),
  // Inbox rows awaiting a decision — PENDING **or** SEEN (richer than client-filtering /api/inbox).
  // Was `inboxPending` on `/api/inbox/pending`, which returned PENDING only: because opening a row
  // in the inbox marks it SEEN, merely glancing at an item deleted it from Mission Control's lanes,
  // the Action Center and the hero pill — three surfaces whose own rules all call `seen` open
  // (`STATUS_OPEN.seen === true`). 33 rows out of this endpoint, then 32 after one open,
  // nothing resolved (issue 493).
  inboxOpen: () => get<InboxItem[]>('/api/inbox/open'),
  // Cross-trigger run index (dashboard Schedule widget) — newest runs across all
  // schedules, distinct from the per-schedule history the trigger detail uses.
  // Returns the archive split alongside the rows: `did_ids` are fires that DID something,
  // `suppressed_ids` the ones a gate held. Typed here because the backend already computed them
  // and this wrapper declared only `{runs, total}`, so every consumer silently dropped them
  // — a surface that cannot tell the two apart buries the one fire that mattered under
  // 1439 skips, which is the exact failure the split exists to prevent.
  triggersHistory: (limit = 20, offset = 0) =>
    get<{
      runs: ScheduleRun[]; total: number; schedule_total?: number; kinds?: string[]
      summaries?: number; did_ids?: string[]; suppressed_ids?: string[]; suppressed?: number
    }>(`/api/triggers/history?limit=${limit}&offset=${offset}`),
  unackNotification: (ts: string) => post('/api/notifications/unack', { ts }),
  /** Allow or deny someone new, from the notification that says they wrote. Letting them in asks
   *  your consent first: the server asks, and this confirms. */
  answerUnknownSender: (ts: string, action: 'allow' | 'deny') =>
    withSecurityConsent((c) => post<{ ok: boolean; answer: 'allowed' | 'denied' }>(
      '/api/notifications/trust', c ? { ts, action, confirm: true } : { ts, action })),
  ackAllNotifications: () => post('/api/notifications/ack-all'),
  // DELETE with a body, so it can't use del(); the failure still funnels through apiError like
  // every other thrower — the literal 'delete failed' it threw before surfaced VERBATIM in the
  // page's failure toast ("Couldn't delete …: delete failed"), hiding the server's actual reason.
  deleteNotification: (ts: string) => pairFetch('/api/notifications', { method: 'DELETE', headers: { 'Content-Type': 'application/json', ...SK }, body: JSON.stringify({ ts }) }).then(async (r) => { if (!r.ok) throw await apiError(r) }),
  clearNotifications: () => post('/api/notifications/clear'),

  // Triggers — the unified surface (schedule + lifecycle). The schedule helpers
  // below speak the schedule wire shape the shared Schedule* components already
  // use; the api layer namespaces the id (schedule:<id>) and routes to /api/triggers.
  triggers: (type?: 'schedule' | 'lifecycle' | 'store') =>
    get<{ triggers: Trigger[]; server_tz: string; owner?: string; unreadable?: TriggerSourceUnreadable[] }>(
      `/api/triggers${type ? `?type=${type}` : ''}`,
    ),
  // The week-grid projection. `start`/`until` are offset-qualified local datetimes; the
  // backend computes every occurrence from the recurrence each trigger already carries — read-only,
  // no store changes.
  triggersWeek: (start?: string, days = 7, until?: string) => {
    const qs = new URLSearchParams()
    if (start) qs.set('start', start)
    qs.set('days', String(days))
    // The exact end of the drawn week (issue 608): 7 LOCAL days are not 168h across a DST
    // transition, so the grid names its true bound instead of letting the server derive one.
    if (until) qs.set('until', until)
    return get<WeekProjection>(`/api/triggers/week?${qs.toString()}`)
  },
  // Create a data-event trigger: a `kind: "event"` row in the one trigger store, which then
  // lists, runs, toggles and deletes through the `store:` helpers like every other store trigger.
  // The backend DERIVES `source` from `pattern` (PATTERN_SOURCE) — never taken from the wire — so
  // the body carries only the pattern, its one matcher field, the action and the optional budget.
  // A 201 may carry a `warning` (a catastrophic content_re warns rather than refuses).
  createEvent: (body: {
    name?: string; pattern: EventPattern
    sender_glob?: string; address_glob?: string; key_glob?: string; content_re?: string
    // AppEvent's matcher: a glob on the NAMESPACED event name (`app:<app>:<event>`).
    // Empty matches every app event — the catch-all, which is why AppEvent needs no second pattern.
    event_glob?: string
    max_fires?: number; debounce_secs?: number; action: { provider: string; config: Record<string, unknown> }
  }) => withSecurityConsent((c, shown) => post<{ ok: boolean; trigger: Trigger; warning?: string }>('/api/triggers',
    consented({ trigger_type: 'event', ...body }, c, shown))),
  // Create a trigger that runs after a run ends: on any run of a workflow (`source_def`) or on one
  // run going now (`source_run`). The gateway refuses a run that has ended or does not exist.
  createRunCompleted: (body: {
    name: string; source_def?: string; source_run?: string
    action: { provider: string; config: Record<string, unknown> }
  }) => withSecurityConsent((c, shown) => post<{ ok: boolean; trigger: Trigger }>('/api/triggers',
    consented({ trigger_type: 'run_completed', ...body }, c, shown))),
  // schedule trigger helpers (id is the bare schedule raw id — the shared
  // Schedule* components mutate by bare id, which the helpers re-namespace).
  // `unreadable` rides along: every `/api/triggers` read names the files the page lists from that
  // cannot be read, and this is the read the page makes first.
  schedules: () => get<{ triggers: Trigger[]; server_tz: string; unreadable?: TriggerSourceUnreadable[] }>('/api/triggers?type=schedule')
    .then((d) => ({
      jobs: d.triggers.map((t) => ({ ...t, id: t.raw_id })) as unknown as ScheduleJob[],
      server_tz: d.server_tz,
      unreadable: d.unreadable ?? [],
    })),
  /** The Automations list (#3816): every automation in one read, in the order the route states
   *  (`ListPlace`), each projected as its kind's panel reads it. */
  automations: () => get<{ triggers: Array<Trigger | CallbackRow>; server_tz: string; unreadable?: TriggerSourceUnreadable[] }>('/api/triggers')
    .then((d) => {
      const out = { jobs: [] as ScheduleJob[], hooks: [] as HookItem[], stores: [] as Trigger[], callbacks: [] as CallbackRow[] }
      for (const t of d.triggers) {
        if (t.kind === 'callback') out.callbacks.push(t)
        else if (t.kind === 'schedule') out.jobs.push({ ...t, id: t.raw_id } as unknown as ScheduleJob)
        else if (t.kind === 'lifecycle') out.hooks.push(_triggerToHook(t))
        else out.stores.push(t)
      }
      return { ...out, server_tz: d.server_tz, unreadable: d.unreadable ?? [] }
    }),
  // "Auto-approve tools" is an automation's approval posture: turning it on is asked for in the
  // gateway's words, like a looser config field (`securityConsent.ts`).
  createSchedule: (body: Record<string, unknown>) =>
    withSecurityConsent((c, shown) => post<{ ok: boolean; trigger: Trigger }>('/api/triggers',
      consented({ trigger_type: 'schedule', ..._scheduleBodyToWire(body) }, c, shown))),
  // The edit form saves the WHOLE automation (its skip dates as one list, and every action setting
  // it shows) from the copy it read, so the save names that copy's revision — on the consented resend
  // too, which is the same write. A copy that went stale is refused with `409 stale_write`
  // (`lib/staleWrite.ts`).
  updateSchedule: (id: string, body: Record<string, unknown>, base: string) =>
    withSecurityConsent((c, shown) => put<{ ok: boolean; trigger: Trigger }>(
      `/api/triggers/schedule:${encodeURIComponent(id)}`,
      consented(_scheduleBodyToWire(body), c, shown), basedOn(base))),
  deleteSchedule: (id: string) => del(`/api/triggers/schedule:${encodeURIComponent(id)}`),
  /** A schedule's next runs before it is saved (`POST /api/triggers/preview`). A read, though a
   *  POST: it writes nothing, so it asks no consent, and the form aborts the one before it
   *  (`signal`) as the owner types. */
  previewSchedule: (body: SchedulePreviewBody, opts: ReadOptions = {}) =>
    refuseIfSignedOut() ?? pairFetch('/api/triggers/preview', {
      method: 'POST', headers: { 'Content-Type': 'application/json', ...SK }, body: JSON.stringify(body),
      ...(opts.signal ? { signal: opts.signal } : {}),
    }).then(j<SchedulePreview>),
  runSchedule: (id: string, dryRun = false) =>
    post<TriggerRunResult>(`/api/triggers/schedule:${encodeURIComponent(id)}/run`, dryRun ? { dry_run: true } : undefined),
  // Switching a trigger ON can grant what its action runs — a trigger brought over from an older
  // version has been allowed nothing — so the gateway may ask first (`confirmation_required`), and
  // the owner is asked in its words before the switch is resent with consent.
  enableSchedule: (id: string, enabled: boolean) =>
    withSecurityConsent((c, shown) => post(`/api/triggers/schedule:${encodeURIComponent(id)}/toggle`,
      consented({ enabled }, c, shown))),
  scheduleToChat: (id: string) => post<{ ok: boolean; session: string }>(`/api/triggers/schedule:${encodeURIComponent(id)}/to-chat`),
  // Per-trigger run history. `triggerId` is the FULL facade id (`schedule:abc`, `store:file:notes`)
  // — these wrappers hardcoded a `schedule:` prefix, so a store trigger's history was unrequestable
  // even after the backend began serving it. `supported: false` is a real answer here:
  // a lifecycle trigger keeps no run store, and the caller renders the reason rather than an empty
  // list, because "no runs" and "this kind records none" are different claims.
  triggerHistory: (triggerId: string, limit = 10, offset = 0) =>
    get<{ runs: ScheduleRun[]; total: number; supported?: boolean; reason?: string }>(
      `/api/triggers/${encodeURIComponent(triggerId)}/history?limit=${limit}&offset=${offset}`),
  triggerRunDetail: (triggerId: string, runId: string) =>
    get<{ run: ScheduleRun }>(
      `/api/triggers/${encodeURIComponent(triggerId)}/history/${encodeURIComponent(runId)}`).then((d) => d.run),
  scheduleHistory: (id: string, limit = 10, offset = 0) => get<{ runs: ScheduleRun[]; total: number }>(`/api/triggers/schedule:${encodeURIComponent(id)}/history?limit=${limit}&offset=${offset}`),
  scheduleRunDetail: (id: string, runId: string) => get<{ run: ScheduleRun }>(`/api/triggers/schedule:${encodeURIComponent(id)}/history/${encodeURIComponent(runId)}`).then((d) => d.run),
  /** Answer the question a trigger's action stopped on (`triggers.parks`): Approve runs
   *  the action again now, with the answer; Deny closes the question until it next runs. `triggerId`
   *  is the store id the park's Inbox row carries (`refs.trigger`), addressed as `store:` so an id
   *  that itself reads `schedule:…` cannot be split as a facade prefix. `waiting` is true when the
   *  run Approve started stopped for you again — a new question, with its own row. */
  answerTriggerPark: (triggerId: string, body: { resume_token: string; answer: boolean }) =>
    post<{ ok: boolean; approved: boolean; name?: string; result?: string; refused?: string; waiting?: boolean }>(
      `/api/triggers/store:${encodeURIComponent(triggerId)}/answer`, body),
  triggerVariables: () => get<TriggerVariables>('/api/triggers/variables'),

  // tasks
  // `mine` narrows to the owner's work (assigned to them, or authored by them and
  // unassigned) — resolved server-side from the configured username. `owner` comes
  // back on every response so rows can be labelled mine vs someone else's.
  // ONE WINDOW. `total` says how many matched, `complete` whether that total is the whole
  // truth — so a caller that only wants a preview can still tell what it is not showing.
  tasks: (opts: TaskQuery = {}) => get<TaskPage>(`/api/tasks${_taskQuery(opts)}`),
  // THE WHOLE SET, paged. What every dependency-derived surface needs: an edge, a block
  // reason and a dependents list are all computed by looking an id up in the rows at hand.
  allTasks: _collectTasks,
  task: (id: string, provider?: string) => get<TaskItem>(`/api/tasks/${encodeURIComponent(id)}${provider ? `?provider=${encodeURIComponent(provider)}` : ''}`),
  taskGraph: (provider?: string) => get<TaskGraphData>(`/api/tasks/graph${provider ? `?provider=${encodeURIComponent(provider)}` : ''}`),
  createTask: (body: Record<string, unknown>) => post<TaskItem>('/api/tasks', body),
  // Scalars only — a status from the board, a rename. One value written over another is the edit
  // itself, so it names no revision; a write that carries a LIST is a whole-form save (`saveTask`).
  updateTask: (id: string, body: TaskScalarEdit) => put<TaskItem>(`/api/tasks/${encodeURIComponent(id)}`, body),
  // The task page's Save: every field, the lists whole, built from the copy the page read — so it
  // names that copy's revision (`TaskItem.revision`), and a copy the agent or another tab changed
  // since is refused with `409 stale_write` instead of putting the old lists back.
  saveTask: (id: string, body: Record<string, unknown>, base: string) =>
    put<TaskItem>(`/api/tasks/${encodeURIComponent(id)}`, body, basedOn(base)),
  // ONE checklist item ticked or unticked, applied to the list as stored when it lands — named by
  // its text and where the page saw it, so another writer's insert above it cannot redirect the
  // tick. Needs no revision: it cannot undo a change made elsewhere.
  tickTaskItem: (id: string, list: 'exit_criteria' | 'action_plan', index: number, text: string, done: boolean) =>
    put<TaskItem>(`/api/tasks/${encodeURIComponent(id)}`, { tick: { list, index, text, done } }),
  deleteTask: (id: string, provider?: string) => del(`/api/tasks/${encodeURIComponent(id)}${provider ? `?provider=${encodeURIComponent(provider)}` : ''}`),
  taskComments: (id: string, provider?: string) => get<{ comments: TaskComment[] }>(`/api/tasks/${encodeURIComponent(id)}/comments${provider ? `?provider=${encodeURIComponent(provider)}` : ''}`).then((d) => d.comments),
  addTaskComment: (id: string, body: string, provider?: string) => post<TaskComment>(`/api/tasks/${encodeURIComponent(id)}/comments`, { body, provider }),
  deleteTaskComment: (id: string, commentId: string, provider?: string) => del(`/api/tasks/${encodeURIComponent(id)}/comments/${encodeURIComponent(commentId)}${provider ? `?provider=${encodeURIComponent(provider)}` : ''}`),
  readyTasks: (opts: { project?: string; task_list_id?: string } = {}) => {
    const qs = new URLSearchParams()
    if (opts.project) qs.set('project', opts.project)
    if (opts.task_list_id) qs.set('task_list_id', opts.task_list_id)
    const s = qs.toString()
    return get<{ tasks: TaskItem[] }>(`/api/tasks/ready${s ? `?${s}` : ''}`).then((d) => d.tasks)
  },
  searchTasks: (body: Record<string, unknown>) => post<{ tasks: TaskItem[]; total: number }>('/api/tasks/search', body),

  // projects + task lists (Project → TaskList → Task hierarchy)
  projects: () => get<{ projects: ProjectItem[] }>('/api/projects').then((d) => d.projects),
  project: (id: string) => get<ProjectItem>(`/api/projects/${encodeURIComponent(id)}`),
  projectLinked: (id: string) => get<{ loops: ProjectLinkedItem[]; code: ProjectLinkedItem[]; artifacts: { slug: string; name: string; kind: string }[]; chats: { key: string; title: string; run_state: RunState }[]; knowledge: ProjectKnowledgeItem[] }>(`/api/projects/${encodeURIComponent(id)}/linked`),
  // The state-grouped Work board: runs + legacy loops + tasks in one board, per-section
  // isolated (a failed source degrades one section, the board still renders).
  projectWork: (id: string) => get<WorkBoard>(`/api/projects/${encodeURIComponent(id)}/work`),
  claimWork: (id: string, target_id: string, holder: string) =>
    post<{ granted: boolean; claim: WorkClaim | null; reason: string }>(`/api/projects/${encodeURIComponent(id)}/work/claim`, { target_id, holder }),
  releaseWork: (id: string, target_id: string, holder: string) =>
    post<{ released: boolean; claim: WorkClaim | null; reason: string }>(`/api/projects/${encodeURIComponent(id)}/work/release`, { target_id, holder }),
  createProject: (body: { name: string; brief?: string; agent_instructions_template?: string; workspace_dir?: string; name_locked?: boolean }) => post<ProjectItem>('/api/projects', body),
  updateProject: (id: string, body: Record<string, unknown>) => put<ProjectItem>(`/api/projects/${encodeURIComponent(id)}`, body),
  // The agent-instructions text is ONE document a save replaces whole, and accepting a learning
  // proposal appends to it — so it is written over the revision of the copy it was built from
  // (`revisions.agent_instructions_template` on the same read), never through `updateProject`.
  setProjectInstructions: (id: string, template: string, base: string) =>
    put<ProjectItem>(`/api/projects/${encodeURIComponent(id)}`, { agent_instructions_template: template }, basedOn(base)),
  deleteProject: (id: string, force = false) => del(`/api/projects/${encodeURIComponent(id)}${force ? '?force=true' : ''}`),
  // The user's default project — where the dashboard's create forms (a new task, a new loop)
  // start. An account preference in `entity_settings/projects.json`, so it follows the user to
  // every browser; `""` when none, or when the stored one is deleted or archived.
  projectSettings: () => get<ProjectSettings>('/api/projects/settings'),
  updateProjectSettings: (body: Partial<ProjectSettings>) => put<ProjectSettings>('/api/projects/settings', body),
  // A project's defaults are replaced whole, so the save names the revision its read reported, the
  // consent resend too (a save that loosens asks first, `securityConsent.ts`).
  projectDefaults: (id: string) => get<ProjectDefaultsRead>(`/api/project-defaults/${encodeURIComponent(id)}`),
  updateProjectDefaults: (id: string, defaults: ProjectDefaults, base: string) =>
    withSecurityConsent((c) => put<{ defaults: ProjectDefaults; revision: string }>(`/api/project-defaults/${encodeURIComponent(id)}`,
      c ? { defaults, confirm: true } : { defaults }, basedOn(base))),
  // Render the marker-fenced PClaw context block into the project's
  // bound workspace_dir adapter files (CLAUDE.md / AGENTS.md / .cursorrules), replace-
  // in-place. Gated server-side on legibility.context_adapters + a bound workspace_dir.
  regenerateContextAdapters: (id: string) =>
    post<{ ok: boolean; written: string[]; errors: { file: string; error: string }[]; workspace_dir: string }>(
      `/api/projects/${encodeURIComponent(id)}/context-adapters/regenerate`, {}),
  taskLists: (projectId?: string) => get<{ task_lists: TaskListItem[] }>(`/api/task-lists${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ''}`).then((d) => d.task_lists),
  createTaskList: (body: Record<string, unknown>) => post<TaskListItem>('/api/task-lists', body),
  updateTaskList: (id: string, body: Record<string, unknown>) => put<TaskListItem>(`/api/task-lists/${encodeURIComponent(id)}`, body),
  deleteTaskList: (id: string) => del(`/api/task-lists/${encodeURIComponent(id)}`),
  resetTaskList: (id: string) => post<{ ok: boolean; reset_task_ids: string[]; partially_reset_task_ids: string[] }>(`/api/task-lists/${encodeURIComponent(id)}/reset`, { confirm: true }),

  // workflows

  // prompts
  prompts: (kind?: PromptKind) => get<PromptItem[]>(`/api/prompts${kind ? `?kind=${kind}` : ''}`),
  prompt: (name: string) => get<PromptItem>(`/api/prompts/${encodeURIComponent(name)}`),
  createPrompt: (body: Record<string, unknown>) => post<{ ok: boolean; name: string; prompt: PromptItem }>('/api/prompts', body),
  // Every field is rebuilt from the copy the editor read, so the save names that read's `revision`.
  savePrompt: (name: string, body: Record<string, unknown>, base: string) =>
    put<{ ok: boolean; prompt: PromptItem; revision: string }>(`/api/prompts/${encodeURIComponent(name)}`, body, basedOn(base)),
  deletePrompt: (name: string) => del(`/api/prompts/${encodeURIComponent(name)}`),
  renderPrompt: (name: string, variables: Record<string, unknown>) => post<{ name: string; rendered: string }>(`/api/prompts/${encodeURIComponent(name)}/render`, { variables }),
  // Runnable "campaign template": render with values + create+start a loop.
  launchCampaignTemplate: (name: string, variables: Record<string, unknown>, projectId?: string) =>
    post<{ ok: boolean; loop_id: string; kind: LoopKind; started: boolean }>(
      `/api/prompts/${encodeURIComponent(name)}/launch`, projectId ? { variables, project_id: projectId } : { variables }),
  // Live preview of UNSAVED content through the real render engine (no drift).
  previewPrompt: (body: { content: string; variables?: PromptVariable[]; values?: Record<string, unknown> }) => post<PromptPreview>('/api/prompts/preview', body),
  // The template-language reference (functions + constructs) — fetched once for the cheatsheet/autocomplete.
  promptSyntax: () => get<PromptSyntax>('/api/prompts/syntax'),
  // prompt snippets (reusable {{> name}} fragments)
  snippets: () => get<PromptSnippet[]>('/api/prompt-snippets'),
  snippet: (name: string) => get<PromptSnippet>(`/api/prompt-snippets/${encodeURIComponent(name)}`),
  createSnippet: (body: Record<string, unknown>) => post<{ ok: boolean; name: string; snippet: PromptSnippet }>('/api/prompt-snippets', body),
  saveSnippet: (name: string, body: Record<string, unknown>, base: string) =>
    put<{ ok: boolean; snippet: PromptSnippet; revision: string }>(`/api/prompt-snippets/${encodeURIComponent(name)}`, body, basedOn(base)),
  // carries the backend message (e.g. the 409 "included by N items" usage guard) so
  // the UI can explain why a delete was refused — not the generic del() "delete failed".
  deleteSnippet: (name: string) => pairFetch(`/api/prompt-snippets/${encodeURIComponent(name)}`, { method: 'DELETE', headers: { ...SK } }).then(async (r) => { if (!r.ok) throw await apiError(r) }),
  // Put a bundled snippet's shipped words back over the owner's edit (owner only).
  resetSnippet: (name: string) => post<{ ok: boolean; snippet: PromptSnippet; revision: string }>(`/api/prompt-snippets/${encodeURIComponent(name)}/reset`, { confirm: true }),
  renderSnippet: (name: string, variables: Record<string, unknown>) => post<{ name: string; rendered: string }>(`/api/prompt-snippets/${encodeURIComponent(name)}/render`, { variables }),
  // prompt use-case bindings (which prompt serves each runtime context and internal task)
  promptBindings: () => get<PromptBindings>('/api/prompts/bindings'),
  setPromptBinding: (use_case: string, ref: string) => put<PromptBindings>('/api/prompts/bindings', { use_case, ref }),

  // skills
  skills: () => get<SkillItem[]>('/api/skills'),
  // A skill's routes address the copy its row describes: with `agent`, that agent's own copy (an
  // `agent-local` row), and otherwise the copy agents get.
  skillFiles: (name: string, path?: string, agent?: string) => get<{ name: string; files?: SkillFile[]; path?: string; content?: string }>(`/api/skills/${encodeURIComponent(name)}/files${skillQuery({ path, agent })}`),
  // The skill's own text — what its SKILL.md holds, and what the editor saves — with the revision the
  // same read reported for it, plus the refinements applied on top and the body a session loads.
  skillDocument: (name: string, agent?: string) =>
    get<{ content: string; revision: string; refinements: SkillRefinement[]; loaded: string }>(`/api/skills/${encodeURIComponent(name)}${skillQuery({ agent })}`).then(
      (d): SkillDocument => ({ value: d.content, revision: d.revision, refinements: d.refinements, loaded: d.loaded })),
  // The read-only view: the skill as a session is given it, its accepted refinements included.
  skillContent: (name: string) => api.skillDocument(name).then((d) => d.loaded),
  createSkill: (name: string, content: string) => post<{ ok: boolean }>('/api/skills', { name, content }),
  // Replaces the skill's own text, which the gateway also rewrites (the curator, a consolidation, app
  // and pack updates) — so it names the revision of the copy it was built from. A refinement is never
  // written into it: one copied into `content` word for word is left out, as it is applied on top.
  updateSkill: (name: string, content: string, base: string, agent?: string) =>
    put<{ ok: boolean; revision: string }>(`/api/skills/${encodeURIComponent(name)}${skillQuery({ agent })}`, { content }, basedOn(base)),
  // Revert ONE accepted refinement (its `id` from the skill's read): the skill loads without it from
  // then on. Answers the refinements still applied.
  revertSkillRefinement: (name: string, refinement: string) =>
    post<{ ok: boolean; reverted: number; refinements: SkillRefinement[] }>('/api/skills/overlay/revert', { name, refinement }),
  deleteSkill: (name: string, agent?: string) => del(`/api/skills/${encodeURIComponent(name)}${skillQuery({ agent })}`),
  verifySkill: (name: string, agent?: string) => post<SkillIntegrity>(`/api/skills/${encodeURIComponent(name)}/verify${skillQuery({ agent })}`),
  // The newer version of a skill that comes with PersonalClaw, offered over the owner's changed copy
  // (`SkillItem.bundled_update`): take it in place of theirs, or keep theirs. `digest` names the version
  // they were offered, and nothing is changed when another version ships by then (409).
  useBundledSkill: (name: string, digest: string) => post<{ ok: boolean; name: string }>('/api/skills/bundled/update', { name, digest }),
  keepSkillCopy: (name: string, digest: string) => post<{ ok: boolean; name: string }>('/api/skills/bundled/keep', { name, digest }),
  // Skill proposals inbox — propose-only review.
  // ── Learning flywheel: the Proposal Inbox + the staging week panel ──
  // `accept`/`reject` carry NO actor: the backend derives it from the request, because a caller that
  // could name itself `user` would make the human-installs gate decorative.
  learningProposals: (opts?: { kind?: string; tier?: string; flagged?: boolean }) => {
    const q = new URLSearchParams()
    if (opts?.kind) q.set('kind', opts.kind)
    if (opts?.tier) q.set('tier', opts.tier)
    if (opts?.flagged) q.set('flagged', '1')
    const qs = q.toString()
    return get<LearningInbox | SwitchedOffView>(`/api/learning/proposals${qs ? `?${qs}` : ''}`)
  },
  learningProposal: (id: string) =>
    get<Record<string, unknown>>(`/api/learning/proposals/${encodeURIComponent(id)}`),
  /** What a proposal's panel reads, and what its card's press reads first: its Accept worked out
   *  now (`GET /api/learning/proposals/{id}/review`). `capture` opens one capture whole. */
  learningProposalReview: (id: string, capture?: string) =>
    get<LearningProposalReview>(
      `/api/learning/proposals/${encodeURIComponent(id)}/review${capture ? `?capture=${encodeURIComponent(capture)}` : ''}`,
    ),
  acceptLearningProposal: (id: string) =>
    post<{ ok: boolean }>(`/api/learning/proposals/${encodeURIComponent(id)}/accept`, {}),
  // `del` is non-generic (it resolves void and throws ApiError on !ok) — measured against its own
  // signature rather than assumed symmetric with `get`/`post`.
  rejectLearningProposal: (id: string) =>
    del(`/api/learning/proposals/${encodeURIComponent(id)}`),
  learningStagingWeek: (days = 7) =>
    get<StagingWeek | SwitchedOffView>(`/api/learning/staging/week?days=${days}`),
  learningHealth: (days = 7) =>
    get<LearningHealth | SwitchedOffView>(`/api/learning/health?days=${days}`),
  /** The identity report, DETERMINISTIC. No model call — a panel mounting must not
   *  spend one, so the narrative is only composed by the POST below.
   *
   *  `days` is OMITTED by default so the server derives the window from the configured cadence.
   *  It used to default to 30 here, which made a weekly install's panel say "last 30 days" about
   *  a document its own cron writes over 7 — the FE quietly overriding a setting it also renders. */
  identityReport: (days?: number) =>
    get<IdentityReportView | SwitchedOffView>(`/api/learning/identity-report${days === undefined ? '' : `?days=${days}`}`),
  /** Compose, narrate, persist the versioned artifact and raise ONE inbox item. Separate from
   *  the GET because it spends a model call and writes two durable things; the scheduled job
   *  calls the same backend function, so there is one owner, not two. `days` is omitted by
   *  default for the same reason as the GET — the hand-run's period is the cadence's period. */
  deliverIdentityReport: (days?: number) =>
    post<IdentityReportDelivery>(
      `/api/learning/identity-report${days === undefined ? '' : `?days=${days}`}`,
      {},
    ),
  /** The judge tier-recommendation table. Read-only: the RUN is
   *  `personalclaw judge-bench`, because the full matrix is 540 judge calls and a click
   *  must not start one. "Evals off" is a 200 `SwitchedOffView`; "no benchmark yet" is a 200
   *  `NotRunView`. */
  judgeBench: () => get<JudgeBenchView | SwitchedOffView | NotRunView>('/api/evals/judge-bench'),
  /** The newest keep/remove/lighten ablation report. Read-only for the bench's
   *  reason: a POST would hold a request open for a multi-cell matrix and spend real money on
   *  a click. The RUN is `personalclaw ablation` or the monthly cadence. THREE distinct
   *  non-reports — a 200 `SwitchedOffView`, a 200 `NotRunView`, and a 500 `ablation_unreadable`
   *  — because they send a user to three different places (the switch, the registry, a bug), and
   *  one state for all of them would make the panel's empty state a guess. */
  ablation: () => get<AblationView | SwitchedOffView | NotRunView>('/api/evals/ablation'),
  /** The skill-impact benchmark: does an approved skill make the next run better?
   *
   *  Read-only, and for the sharpest reason on this route family: the benchmark pairs k=5 trials per arm
   *  over ten tasks — 100 real model calls — so a click that started one would spend serious
   *  money. The RUN is `python scripts/learning_benchmark.py --run`, which has `--preflight` and
   *  `--dry-run` modes that call nothing.
   *
   *  The verdict is computed by the runner (its thresholds live in `harness/fanout_measure.py`,
   *  outside the wheel) and written into the report. Neither the gateway nor this page can
   *  synthesise one — which is exactly why an unmeasured task arrives as `verdict: null` and
   *  renders as "not measured" instead of as a zero. "Evals off" is a 200 `SwitchedOffView`;
   *  "no benchmark yet" is a 200 `NotRunView`. */
  learningBenchmark: () => get<BenchmarkView | SwitchedOffView | NotRunView>('/api/evals/learning-benchmark'),
  /** Pre-registered template A/B studies. Read-only for the same reason as the
   *  bench: a k=5 paired study is ten template runs plus six judge calls per pair. The human
   *  REGISTERS and the substrate RUNS, so there is deliberately
   *  no POST here — a click that could do both would defeat the pre-registration. */
  /** Per-arm P@k/R@k for BOTH retrieval stores. Read-only for a different
   *  reason than the bench's: retrieval costs no model calls, but the harness must never
   *  write to knowledge.db or memory.db at all, and the cheapest way to keep that promise
   *  on a web surface is to have no run trigger on it. The RUN is `personalclaw
   *  retrieval-eval`. "Evals off" is a 200 `SwitchedOffView`; "no run yet" is a 200
   *  `NotRunView`. */
  retrievalBench: () => get<RetrievalBenchView | SwitchedOffView | NotRunView>('/api/evals/retrieval'),
  /** The hand-label card for one store. `store` is REQUIRED — the two stores never share
   *  a corpus, so a card built for the wrong one would collect labels against ids the other
   *  has never heard of, and the backend refuses a missing one rather than defaulting. */
  retrievalLabelCard: (store: string) =>
    get<RetrievalLabelCard>(`/api/evals/retrieval/card?store=${encodeURIComponent(store)}`),
  /** Save a completed card. An EMPTY array for a query is a real judgement ("none of these
   *  answer it") and MUST be sent — omitting it lets the mined weak label the human just
   *  overruled quietly survive. */
  saveRetrievalLabels: (store: string, labels: Record<string, string[]>) =>
    post<{ ok: boolean; store: string; queries: number; hand_labelled: number }>(
      '/api/evals/retrieval/labels', { store, labels }),
  evalStudies: () => get<{ studies: StudyRow[] } | SwitchedOffView>('/api/evals/studies'),
  evalStudy: (studyId: string) =>
    get<StudyView>(`/api/evals/studies/${encodeURIComponent(studyId)}`),
  /** The lab-vs-field table — one row per subject, divergence verdicts decided
   *  server-side. Read-only: the demotion the flag feeds is the gateway sweep's. */
  evalFieldMetrics: () => get<{ subjects: FieldMetricsRow[] } | SwitchedOffView>('/api/evals/field-metrics'),
  /** The proposals queue AND the ladder's last pass, from one read. Returns the whole
   *  feed rather than unwrapping to the array: `lastReview` is what makes an empty
   *  `proposals` falsifiable, and a second accessor over the same route would be two
   *  reads of one collection — the drift this file's own callers already warn about. */
  skillProposals: () => get<SkillProposalFeed>('/api/skills/proposals'),
  skillProposalDetail: (id: string) => get<SkillProposalDetail>(`/api/skills/proposals/${encodeURIComponent(id)}`),
  /** `version` is the refinement version this accept WROTE (0 for a `kind: 'new'` accept,
   *  which creates a skill rather than versioning one). Returned because a refinement of a
   *  skill that already had refinements is otherwise indistinguishable from its first. */
  acceptSkillProposal: (id: string, edits?: { description?: string; procedure_md?: string }) =>
    post<{ ok: boolean; name: string; version: number }>(`/api/skills/proposals/${encodeURIComponent(id)}/accept`, edits ?? {}),
  rejectSkillProposal: (id: string) => del(`/api/skills/proposals/${encodeURIComponent(id)}`),
  /** The learning summary block. 404s when `learning.enabled` is off — the
   *  caller must let the block be ABSENT in that case rather than render zeros, which
   *  would claim nothing was learned when the truthful answer is "not being tracked". */
  learningSummary: (days?: number) => get<LearningSummary | SwitchedOffView>(`/api/learning/summary${days ? `?days=${days}` : ''}`),
  // Ephemeral session-skill drafts.
  ephemeralSkills: (session: string, opts: ReadOptions = {}) =>
    get<{ drafts: EphemeralDraft[] }>(`/api/skills/ephemeral/${encodeURIComponent(session)}`, opts).then((d) => d.drafts),
  promoteEphemeralSkill: (session: string, payload: { slug: string; scope: 'agent' | 'global'; agent?: string; title?: string; body?: string }) =>
    post<{ ok: boolean; name: string; scope: string }>(`/api/skills/ephemeral/${encodeURIComponent(session)}/promote`, payload),
  discardEphemeralSkill: (session: string, slug: string) =>
    del(`/api/skills/ephemeral/${encodeURIComponent(session)}/${encodeURIComponent(slug)}`),
  skillMarketplaces: () => get<SkillMarketplace[]>('/api/skills/marketplaces'),
  // marketplace omitted → search across ALL marketplaces; pass one to scope.
  // `counts` is the per-source matched count BEFORE the global cap, so the source filter
  // can say how many of a large catalog matched even though only the top rows come back.
  // `installable_sources` counts catalogues you can install FROM — it excludes the two
  // `native` mirrors of what is already on this machine (bundled + your own skills). Zero of
  // those and zero MATCHES used to look identical, so a fresh install with no catalogue told
  // the user "No results — try a different search term".
  // `unreachable` names each catalogue the search could not reach, and why: its skills are missing
  // from `results`, so an empty list is "no match" only when nothing is in it.
  searchSkillsCounted: (q: string, marketplace?: string, limit = 30) =>
    get<{ results: SkillSearchResult[]; counts?: Record<string, number>; installable_sources?: number; unreachable: SkillSourceUnreachable[] }>(`/api/skills/search?q=${encodeURIComponent(q)}&limit=${limit}${marketplace ? `&marketplace=${encodeURIComponent(marketplace)}` : ''}`).then((d) => ({ results: d.results, counts: d.counts ?? {}, installableSources: d.installable_sources ?? 0, unreachable: d.unreachable })),
  searchSkills: (q: string, marketplace?: string, limit = 30) =>
    get<{ results: SkillSearchResult[] }>(`/api/skills/search?q=${encodeURIComponent(q)}&limit=${limit}${marketplace ? `&marketplace=${encodeURIComponent(marketplace)}` : ''}`).then((d) => d.results),
  skillMarketplaceDetail: (id: string, marketplace = 'skills.sh') =>
    get<SkillMarketplaceDetail>(`/api/skills/marketplace/detail?id=${encodeURIComponent(id)}&marketplace=${encodeURIComponent(marketplace)}`),
  // Returns the parsed body on ANY HTTP status — the supply-chain scan verdict +
  // findings are carried in the 409 (overridable warning) / 403 (dangerous) body, so a
  // thrown error would discard exactly what the install UI needs to show. Mirrors the
  // app-install pattern (_installReq). Only a true network/parse failure yields ok:false.
  installSkill: async (id: string, marketplace = 'skills.sh', force = false): Promise<SkillInstallResult> => {
    try {
      const r = await pairFetch('/api/skills/install', {
        method: 'POST', headers: { 'Content-Type': 'application/json', ...SK },
        body: JSON.stringify({ id, marketplace, force }),
      })
      const data = await r.json().catch(() => null)
      if (data && typeof data === 'object') return { httpStatus: r.status, ...data } as SkillInstallResult
      return { ok: false, error: `HTTP ${r.status}`, httpStatus: r.status }
    } catch (e) {
      return { ok: false, error: String((e as Error)?.message || e), httpStatus: 0 }
    }
  },

  // tools
  tools: () => get<{ tools: ToolItem[] }>('/api/tools').then((d) => d.tools),
  // the generated self-description document (tools + routes + providers)
  manifest: () => get<Manifest>('/api/manifest'),
  // full catalog envelope incl. operator-visible load failures (broken providers/sources)
  toolsIndex: () => get<{
    tools: ToolItem[]; load_failures?: ToolLoadFailure[]
  }>('/api/tools'),
  // `confirmRisk` is the caller's acknowledgement of the tier the route resolves (#506): a
  // call whose EFFECTIVE risk is `destructive` is refused with 403 risk_confirmation_required
  // unless the body names it. Omitted for safe/caution, which the route does not gate — so
  // passing it unconditionally would assert a ceremony that never happened.
  invokeTool: (tool: string, args: Record<string, unknown>, provider?: string, confirmRisk?: string) =>
    post<ToolInvokeResult>('/api/tools/invoke', {
      tool, arguments: args, provider, ...(confirmRisk ? { confirm_risk: confirmRisk } : {}),
    }),
  // The same route with `dry_run`: every refusal no confirmation changes (the tool switched off,
  // the deny-list, the tool's own refusal, such as a command the shell denylist refuses), asked
  // without running anything. Try it asks it before it shows its confirmation.
  checkTool: (tool: string, args: Record<string, unknown>, provider?: string) =>
    post<ToolInvokeResult>('/api/tools/invoke', { tool, arguments: args, provider, dry_run: true }),
  mcpServers: () => get<McpServer[]>('/api/mcp'),
  toggleMcpServer: (name: string, enabled: boolean) => post('/api/mcp/toggle', { name, enabled }),
  toggleMcpTool: (server: string, tool: string, enabled: boolean) => post('/api/mcp/toggle-tool', { server, tool, enabled }),
  // Native-provider tool enable/disable (writes tool_prefs.json). 409 if locked.
  toggleTool: (provider: string, name: string, enabled: boolean) => post('/api/tools/toggle', { provider, name, enabled }),
  // Whole NATIVE tool-provider enable/disable (tool_prefs.json disabledProviders). 409 if platform-locked.
  toggleToolProvider: (provider: string, enabled: boolean) => post('/api/tools/provider-toggle', { provider, enabled }),
  mcpPoolStats: () => get<McpPoolStats>('/api/mcp/pool-stats'),
  probeMcp: () => post<{ ok?: boolean }>('/api/mcp/probe'),
  // Reconnect (re-probe) a SINGLE MCP server — recover one timed-out provider
  // without re-probing the whole fleet.
  reconnectMcp: (name: string) => post<McpServer>(`/api/mcp/probe/${encodeURIComponent(name)}`),
  toggleAllMcp: (enabled: boolean) => post('/api/mcp/toggle-all', { enabled }),
  // Add or edit an MCP server — a command or a URL, the one write path for both: writes
  // ~/.personalclaw/mcp.json and rebuilds the agent config. Every `env` value is kept in the credential
  // store (mcp.json holds a reference) except the variables `plainEnv` names, which stay in the file as
  // settings; every header value is kept there too. `keepEnv` / `keepHeaders` name values whose saved
  // value stays as it is: the edit form sends a secret it only showed masked this way, so the value
  // never comes to the browser and back.
  //
  // ADDING a name nobody has configured replaces nothing, so it names no base; the gateway answers a
  // name that is already taken with `428 revision_required`.
  //
  // A new server, or an edit that changes what one runs, is the owner's yes to run it: the gateway
  // answers first with the sentence saying exactly what will run, and nothing is saved until they
  // agree. An edit that keeps what the server runs (a replaced secret) is not asked about.
  addMcpServer: (name: string, body: McpServerSave) =>
    withSecurityConsent((c) => put<{ ok?: boolean; name: string; revision: string }>(
      `/api/mcp/servers/${encodeURIComponent(name)}`, c ? { ...body, confirm: true } : body)),
  // EDITING one replaces its definition with the form's copy, so the save names the revision of the
  // definition the form was seeded from, and a stale one is refused with `409 stale_write`.
  saveMcpServer: (name: string, body: McpServerSave, base: string) =>
    withSecurityConsent((c) => put<{ ok?: boolean; name: string; revision: string }>(
      `/api/mcp/servers/${encodeURIComponent(name)}`, c ? { ...body, confirm: true } : body, basedOn(base))),
  // The owner's yes to a server that waits: one imported, brought over, set up by a pack or an app,
  // or changed since it was allowed. `revision` is the row's `allowRevision`; the gateway asks with
  // what the server runs, then starts it.
  allowMcpServer: (name: string, revision: string) =>
    withSecurityConsent((c) => post<{ ok: boolean; name: string; allowed: boolean }>(
      `/api/mcp/servers/${encodeURIComponent(name)}/allow`, c ? { revision, confirm: true } : { revision })),
  // What the edit form reads: names, plain values, and for a stored value only whether one is saved —
  // with the revision of exactly that view.
  mcpServerDefinition: (name: string) =>
    get<McpServerDefinition & { revision: string }>(`/api/mcp/servers/${encodeURIComponent(name)}`),
  // Removes the server from mcp.json AND the agent config, and deletes the values it owns in the
  // credential store. Never another tool's config.
  removeMcpServer: (name: string) => del(`/api/mcp/servers/${encodeURIComponent(name)}`),
  // Start signing in to a server at a URL with OAuth: the gateway finds its authorization server,
  // registers itself there (or uses the app the owner registered: `client`), and answers the page to
  // open. The browser comes back to the gateway's own callback, which stores the tokens.
  startMcpSignIn: (name: string, client?: { clientId: string; clientSecret?: string }) =>
    post<McpSignInStart>(`/api/mcp/servers/${encodeURIComponent(name)}/sign-in`, client ?? {}),
  // Sign out: the sign-in leaves mcp.json and the agent config, and its tokens the credential store.
  signOutMcp: (name: string) => del(`/api/mcp/servers/${encodeURIComponent(name)}/sign-in`),
  // Servers configured in an external backend (Claude Code) not yet in PClaw. A tool is looked in only
  // when `lookIn` names its place (the Tools page's Look in press) or the owner turned it on in
  // Settings › Security, so the page's own load reads nothing another tool keeps.
  importableMcp: (lookIn: string[] = []) => get<ImportableMcpList>(`/api/mcp/importable${lookInQuery(lookIn)}`),
  // Import a discovered server into ~/.personalclaw/mcp.json. The gateway copies it from the other
  // tool's own file, values included (stored in the credential store), and leaves that file as it is.
  // The imported server waits for the owner's Allow on its row before anything starts it.
  // The route answers 200 for a batch, so a change that did not land carries an `error` — thrown here,
  // so `reportingWrite` reports both failure shapes.
  /** Import one listed server: the row's `id` names it in its scope, and the gateway reads its
   *  definition again from the other tool's own files — from the row's `place`, which the import
   *  press names and nothing else. Claude Code's file is left as it is — the import used to send
   *  `ccGlobal: true`, which copied a local- or project-scope server into Claude Code's USER scope
   *  as a side effect. */
  importMcpServer: async (server: Pick<ImportableMcpServer, 'id' | 'name' | 'place'>) => {
    const r = await post<{ results?: Array<{ name?: string; error?: string }> }>(
      '/api/mcp/apply', { changes: [{ name: server.name, personalclaw: true, from: server.id, place: server.place }] })
    const failed = r.results?.find((c) => c.error)
    if (failed?.error) throw new Error(failed.error)
    return r
  },

  // system / auth (shell status)
  system: () => get<SystemInfo>('/api/system'),
  authStatus: () => get<AuthStatus>('/api/auth-status'),

  // voice — STT/TTS resolve through the use-case BINDING (same as chat/embedding):
  // the active model is /api/models/active; provider-agnostic behavior
  // (enabled/language/speed) lives in per-use-case settings. The file is saved WHOLE — and the
  // routing levers and channel apps write it too — so the read carries its revision and the save
  // names it; a file changed since is refused with `409 stale_write` rather than overwritten.
  useCaseSettings: (useCase: string) =>
    get<{ use_case: string; settings: Record<string, unknown>; revision: string }>(`/api/models/use-cases/${encodeURIComponent(useCase)}/settings`)
      .then((d): Revisioned<Record<string, unknown>> => ({ value: d.settings, revision: d.revision })),
  saveUseCaseSettings: (useCase: string, settings: Record<string, unknown>, base: string) =>
    put<{ ok: boolean; settings: Record<string, unknown>; revision: string }>(`/api/models/use-cases/${encodeURIComponent(useCase)}/settings`, settings, basedOn(base)),
  /** The ffmpeg that cuts a long recording into parts and takes the sound out of a video before it
   *  is transcribed: its absolute path, or `null` with the gateway's sentence saying where it looked
   *  and what to do (`message`, shown as it is). */
  sttFfmpeg: () => get<{ path: string | null; message: string }>('/api/stt/ffmpeg'),

  // terminal (PTY)
  createTerminal: (cwd?: string, sandbox?: string) => post<{ session_id: string; shell?: string; cwd?: string; sandbox?: string }>('/api/terminal/sessions', { ...(cwd ? { cwd } : {}), ...(sandbox ? { sandbox } : {}) }),
  sandboxProviders: () => get<{ providers: Array<{ name: string; display_name: string; available: boolean }> }>('/api/sandbox/providers'),
  // `persist_available` = a tmux binary exists on the HOST. Optional because an older backend does
  // not send it, and absent must mean "no capability claim" rather than a default either way — the
  // persistence promise is only true when the config flag AND this are both on (issue 545).
  // `sandbox` is the tier a session was opened in (`''` = this computer's own shell); it is part of
  // the session id, so a restored tab reopens and restarts in it.
  terminalSessions: () => get<{ enabled?: boolean; persist_available?: boolean; sessions: Array<{ session_id: string; pid?: number; alive?: boolean; cols?: number; rows?: number; connected?: boolean; cwd?: string; shell?: string; label?: string; sandbox?: string }> }>('/api/terminal/sessions'),
  deleteTerminal: (id: string) => del(`/api/terminal/sessions/${encodeURIComponent(id)}`),

  // lifecycle triggers (projected onto the legacy HookItem shape the shared
  // Lifecycle* components consume). All route through the unified /api/triggers.
  hooks: () => get<{ triggers: Trigger[] }>('/api/triggers?type=lifecycle').then((d) => d.triggers.map(_triggerToHook)),
  actionProviders: () => get<{ providers: ActionProvider[] }>('/api/action-providers').then((d) => d.providers),
  /** What a restart left for you to decide: each automation's missed runs, and each run the restart
   *  interrupted (`triggers/review.py`). Nothing on it runs on its own. */
  triggerReview: () => get<{ cards: TriggerReviewCard[] }>('/api/triggers/review').then((d) => d.cards),
  /** Decide one card: `run_now` runs the automation once, now, and records the run as late;
   *  `dismiss` records that you chose not to. */
  decideTriggerReview: (body: { trigger_id: string; kind: TriggerReviewCard['kind']; action: 'run_now' | 'dismiss' }) =>
    post<{ ok: boolean; outcome?: string; reason?: string; result?: string; refused?: string; status?: string }>('/api/triggers/review', body),
  createHook: (body: Record<string, unknown>) =>
    withSecurityConsent((c, shown) => post<{ ok: boolean; trigger: Trigger }>('/api/triggers', consented({
      trigger_type: 'lifecycle', name: body.name, event: body.event, matcher: body.matcher,
      action: { provider: body.provider, config: body.provider_config ?? {} },
    }, c, shown))).then((r) => ({ ok: r.ok, hook: _triggerToHook(r.trigger) })),
  // The edit form saves the whole trigger (every action setting it shows, an emptied one as cleared)
  // from the copy it read, so the save — and its consented resend — names that copy's revision
  // (`HookItem.revision`).
  updateHook: (id: string, body: Record<string, unknown>, base: string) =>
    withSecurityConsent((c, shown) => put<{ ok: boolean; trigger: Trigger }>(`/api/triggers/lifecycle:${encodeURIComponent(id)}`, consented(
      'provider' in body || 'provider_config' in body
        ? { ...body, action: { provider: body.provider, config: body.provider_config ?? {} } }
        : body,
      c, shown,
    ), basedOn(base))).then((r) => ({ ok: r.ok, hook: _triggerToHook(r.trigger) })),
  deleteHook: (id: string) => del(`/api/triggers/lifecycle:${encodeURIComponent(id)}`),
  // Asks first when switching ON grants what the action runs — see `enableSchedule`. Allow on a hook
  // that is on is the switch sent on again.
  toggleHook: (id: string, enabled: boolean) =>
    withSecurityConsent((c, shown) => post(`/api/triggers/lifecycle:${encodeURIComponent(id)}/toggle`,
      consented({ enabled }, c, shown))),
  testHook: (id: string, context?: string) => post<{ ok: boolean; result: { stdout: string; stderr: string; exit_code: number; error: string; duration_ms: number } }>(`/api/triggers/lifecycle:${encodeURIComponent(id)}/test`, { context: context ?? 'test' }),

  // store triggers — the unified TriggerStore kinds with no legacy backend
  // (file/web_watch/idle/…). Created via the automation_* chat tools; surfaced
  // here so the Automations page can list/pause/run/delete them. The raw_id is
  // itself <kind>:<slug>, so the namespaced route is `store:<raw_id>`.
  storeTriggers: () => get<{ triggers: Trigger[] }>('/api/triggers?type=store').then((d) => d.triggers),
  // Asks first when switching ON grants what the action runs — see `enableSchedule`.
  /** Use vN: let the automation `id` (the Triggers page's namespaced id) run what its row's `use`
   *  offered — its workflow's `version`, the one the workflow is at now, and the versions `steps`
   *  names of the workflows its steps start. The gateway asks first, naming who saved each version
   *  since the one it runs; any that is no longer what it offers now is `409 stale_write`. */
  allowWorkflowVersion: (id: string, use: { version: number; steps: Record<string, number> }) =>
    withSecurityConsent((c) => post<{ ok: boolean; trigger: Trigger }>(
      `/api/triggers/${encodeURIComponent(id)}/workflow-version`,
      c ? { ...use, confirm: true } : { ...use })),
  toggleStoreTrigger: (rawId: string, enabled: boolean) =>
    withSecurityConsent((c, shown) => post(`/api/triggers/store:${encodeURIComponent(rawId)}/toggle`,
      consented({ enabled }, c, shown))),
  /** Resume all: switch on every automation a restore holds (`triggers/restore_hold.py`), each the
   *  way its own switch would. One that refuses — its action needs your yes, which its own switch
   *  asks for — stays held, with why. Each resumed one carries what it should be told as it
   *  starts again (`warnings`): a file automation whose folder is not on this machine. */
  resumeRestoredTriggers: () =>
    post<{
      ok: boolean
      resumed: Array<{ id: string; name: string; warnings?: string[] }>
      still_held: Array<{ id: string; name: string; reason: string }>
    }>('/api/triggers/restore-hold/resume'),
  deleteStoreTrigger: (rawId: string) => del(`/api/triggers/store:${encodeURIComponent(rawId)}`),
  // Callbacks the agent registered (`hook_register`). Switching one ON is the owner's Allow: the
  // gateway asks first, and `seal` names the context this page showed, so a callback registered
  // again with other context since is refused (409) rather than allowed unseen.
  callbacks: () => get<{ triggers: CallbackRow[] }>('/api/triggers?type=callback').then((d) => d.triggers),
  toggleCallback: (rawId: string, enabled: boolean, seal: string) =>
    withSecurityConsent((c) => post(`/api/triggers/callback:${encodeURIComponent(rawId)}/toggle`,
      c ? { enabled, seal, confirm: true } : { enabled, seal })),
  deleteCallback: (rawId: string) => del(`/api/triggers/callback:${encodeURIComponent(rawId)}`),
  // The HEARTBEAT.md queue. Allow is the owner's yes to one task as the page listed it: the gateway
  // asks first, and a task that is no longer queued as written is refused (404).
  heartbeatTasks: () => get<{ tasks: HeartbeatTask[] }>('/api/heartbeat/tasks').then((d) => d.tasks),
  allowHeartbeatTask: (text: string) =>
    withSecurityConsent((c) => post<{ ok: boolean }>('/api/heartbeat/tasks/allow', c ? { text, confirm: true } : { text })),
  runStoreTrigger: (rawId: string, dryRun = false) =>
    post<TriggerRunResult>(`/api/triggers/store:${encodeURIComponent(rawId)}/run`, dryRun ? { dry_run: true } : {}),
  // The `view` kind's render caller. A render surface pings this as it mounts/refreshes;
  // any `view` trigger bound to `surface` and past its TTL refreshes (fire-and-forget on the
  // gateway), the rest serve cache. Deliberately NOT a poll: a view trigger costs nothing
  // when nobody looks, so a render calls it rather than a background loop. Callers fire-and-forget
  // (`.catch(() => {})`) — a background refresh must never block or error a render.
  viewRender: (surface: string) =>
    post<{ refreshed: string[]; served_cache: { trigger_id: string; reason: string }[] }>(
      '/api/triggers/view/render', { surface }),

  // knowledge — typed item library + entities/graph + sources
  knowledgeStats: () => get<KnowledgeStats>('/api/knowledge/stats'),
  knowledgeItems: (params?: { q?: string; type?: string; page?: number; limit?: number; includeArchived?: boolean }) => {
    const qs = new URLSearchParams()
    if (params?.q) qs.set('q', params.q)
    if (params?.type) qs.set('type', params.type)
    if (params?.includeArchived) qs.set('include_archived', '1')
    qs.set('page', String(params?.page ?? 1)); qs.set('limit', String(params?.limit ?? 50))
    return get<{ items: KnowledgeItem[]; total: number; page: number; limit: number }>(`/api/knowledge/items?${qs}`)
  },
  /** The whole library in one read: both stores, the reports and the intents' findings, one row
   *  per thing (`LibraryItem`). A multi-valued key is sent as a comma list. */
  library: (params: LibraryParams = {}) => {
    const qs = new URLSearchParams()
    for (const [key, value] of Object.entries(params)) {
      const v = Array.isArray(value) ? value.filter(Boolean).join(',') : value
      if (v) qs.set(key, v)
    }
    const q = qs.toString()
    return get<LibraryResponse>(`/api/library${q ? `?${q}` : ''}`)
  },
  /** One operation on many things across both stores (`POST /api/library/bulk`), answered for each
   *  ref in order, never stopping at the first that fails: the one write path for Pin, Archive,
   *  Mark as read, a project and a collection, on a row, the preview or the bulk bar. A delete
   *  names `expect`, the number of things its confirm showed. */
  libraryBulk: (body: LibraryBulkBody) => post<{ op: string; results: LibraryBulkResult[] }>('/api/library/bulk', body),
  /** The library's own settings, on the gateway (`entity_settings/library.json`): the same on every
   *  browser, the desktop app and the phone. */
  librarySettings: () => get<LibrarySettings>('/api/library/settings'),
  saveLibrarySettings: (body: Partial<LibrarySettings>) => put<LibrarySettings>('/api/library/settings', body),
  // ── Lexicon / Vocabulary ──
  lexiconTerms: (opts: { source?: string; search?: string } = {}) =>
    get<{ terms: LexiconTerm[]; total: number }>(
      `/api/lexicon/terms?source=${encodeURIComponent(opts.source || '')}&search=${encodeURIComponent(opts.search || '')}`),
  lexiconAddTerm: (canonical: string, aliases?: string[]) =>
    post<{ ok: boolean; id: string }>('/api/lexicon/terms', { canonical, aliases: aliases || [] }),
  lexiconSetTermEnabled: (id: string, enabled: boolean) =>
    patch<{ ok: boolean }>(`/api/lexicon/terms/${encodeURIComponent(id)}`, { enabled }),
  lexiconDeleteTerm: (id: string) => del(`/api/lexicon/terms/${encodeURIComponent(id)}`),
  lexiconRebuild: () => post<{ ok: boolean; synced: number; total: number }>('/api/lexicon/rebuild'),
  lexiconCorrections: () => get<{ corrections: LexiconCorrection[] }>('/api/lexicon/corrections'),
  lexiconAddCorrection: (heard: string, meant: string, always = false) =>
    post<{ ok: boolean }>('/api/lexicon/corrections', { heard, meant, always }),
  lexiconSetCorrectionAuto: (id: string, auto_apply: boolean) =>
    patch<{ ok: boolean }>(`/api/lexicon/corrections/${encodeURIComponent(id)}`, { auto_apply }),
  lexiconDeleteCorrection: (id: string) => del(`/api/lexicon/corrections/${encodeURIComponent(id)}`),
  lexiconReset: () => post<{ ok: boolean }>('/api/lexicon/reset'),

  knowledgeItem: (id: string) => get<KnowledgeItem>(`/api/knowledge/items/${encodeURIComponent(id)}`),
  /** The whole positioned, edge-thinned entity graph. One method for both the full
   *  canvas and the reader's ego view — `KnowledgeGraph` used to raw-`fetch` this path with a
   *  `limit` the handler no longer honours, which is how two callers drift. */
  knowledgeGraph: () => get<{
    nodes: { id: string; name?: string; type?: string; x?: number; y?: number; placed?: boolean; degree?: number; cluster?: number | null }[]
    edges: { source: string; target: string; type?: string; weight?: number }[]
  }>('/api/knowledge/graph'),
  knowledgeItemRelated: (id: string) => get<KnowledgeItem[]>(`/api/knowledge/items/${encodeURIComponent(id)}/related`),
  /** Staleness for a synthesized item. 404 for an unknown id; a non-synthesized item
   *  answers `stale: false` rather than erroring, so the caller needs no kind check. */
  researchReports: () => get<{ reports: ResearchReport[] }>('/api/knowledge/reports'),
  createResearchReport: (body: Partial<ResearchReportInput>) =>
    post<ResearchReport>('/api/knowledge/reports', body),
  updateResearchReport: (id: string, body: Partial<ResearchReportInput>) =>
    put<ResearchReport>(`/api/knowledge/reports/${encodeURIComponent(id)}`, body),
  deleteResearchReport: (id: string) =>
    del(`/api/knowledge/reports/${encodeURIComponent(id)}`),
  /** Run one now, and say what the run found. A 409 means a scheduled fire already holds the
   *  lease — the manual run is idempotent against it rather than starting a second one. */
  runResearchReport: (id: string) =>
    post<ResearchReportRun>(`/api/knowledge/reports/${encodeURIComponent(id)}/run`),
  knowledgeStaleness: (id: string) =>
    get<KnowledgeStaleness>(`/api/knowledge/items/${encodeURIComponent(id)}/staleness`),
  /** The ONE action the staleness banner offers. It queues a proposal the owner accepts —
   *  generated prose never overwrites human writing on its own.
   *
   *  `already_pending` is `null` when the server could not tell (the update pipeline did
   *  not report it), which the UI must treat as "unknown", not as "no". */
  knowledgeRegenerate: (id: string) =>
    post<{
      ok: boolean
      item_id: string
      already_pending: boolean | null
      proposal: { proposal_id?: string; applied?: boolean; pending?: boolean; reason?: string } | null
    }>(`/api/knowledge/items/${encodeURIComponent(id)}/regenerate`),
  // Re-run the ingestion node-graph over a batch — scope 'missing' (un-enriched
  // items, default) or 'all'. Returns the count queued.
  regenerateKnowledgeIntelligence: (scope: 'missing' | 'all' = 'missing') =>
    post<{ queued: number; queued_indexed?: number; scope: string }>('/api/knowledge/regenerate-intelligence', { scope }),
  knowledgeEntityItems: (name: string) => get<KnowledgeItem[]>(`/api/knowledge/entities/by-name/${encodeURIComponent(name)}/items`),
  // Entities directly connected to this one in the graph (relation type + direction).
  knowledgeEntityRelated: (name: string) =>
    get<{ related: { name: string; entity_type?: string; relation_type: string; outgoing: boolean }[] }>(`/api/knowledge/entities/by-name/${encodeURIComponent(name)}/related`),
  generateKnowledgeIntelligence: (id: string) => post<KnowledgeItem>(`/api/knowledge/items/${encodeURIComponent(id)}/generate-intelligence`),
  // The URLs an <img>/<audio>/<video> loads by itself: give them to a Signed* element
  // (`ui/SignedMedia.tsx`), which signs them where the sign-in needs more than its cookie.
  knowledgeItemFileUrl: (id: string) => `/api/knowledge/items/${encodeURIComponent(id)}/file`,
  knowledgeItemThumbnailUrl: (id: string) => `/api/knowledge/items/${encodeURIComponent(id)}/thumbnail`,
  // node-graph ingestion: per-item extracted-content pool + live progress SSE.
  knowledgeExtracted: (id: string) => get<{ contents: ExtractedContent[] }>(`/api/knowledge/items/${encodeURIComponent(id)}/extracted`),
  knowledgeIngestStreamUrl: (id: string) => `/api/knowledge/items/${encodeURIComponent(id)}/ingest/stream`,
  // The ingestion node-graph SHAPE for an item's type — for the mini-DAG progress view.
  knowledgeItemGraph: (id: string) => get<KnowledgeIngestGraph>(`/api/knowledge/items/${encodeURIComponent(id)}/graph`),
  // intent-driven ingestion (Tier 3): natural-language intents + by-value outcomes.
  knowledgeIntents: () => get<{ intents: KnowledgeIntent[] }>('/api/knowledge/intents'),
  // A new intent omits the id (the backend derives the slug from the goal) and needs no base.
  createKnowledgeIntent: (body: Omit<KnowledgeIntentRecord, 'id'>) =>
    post<{ intents: KnowledgeIntent[]; id: string }>('/api/knowledge/intents', body),
  // An edit sends the id and replaces the WHOLE record, so it names the `revision` of the copy it
  // was built from; a record changed or deleted since is refused with `409 stale_write`.
  saveKnowledgeIntent: (record: KnowledgeIntentRecord, base: string) =>
    post<{ intents: KnowledgeIntent[]; id: string }>('/api/knowledge/intents', record, basedOn(base)),
  deleteKnowledgeIntent: (id: string) => del(`/api/knowledge/intents/${encodeURIComponent(id)}`),
  /** How many saved items a run of an intent over `enabledFor` would check (`GET …/intents/candidates`):
   *  the number "Also check the N items…" says, never the library's total. */
  intentCandidates: (enabledFor: string[] = []) =>
    get<{ total: number }>(`/api/knowledge/intents/candidates${enabledFor.length ? `?enabled_for=${encodeURIComponent(enabledFor.join(','))}` : ''}`),
  /** Check the saved items for an intent in the background (`POST …/intents/{id}/runs`, 202 `{total}`);
   *  409 `already_running`, and 409 `paused` for a paused intent. */
  startIntentRun: (id: string) => post<{ total: number }>(`/api/knowledge/intents/${encodeURIComponent(id)}/runs`, {}),
  /** The intent's latest background run: `running`, `done`, `stopped` or `failed`; 404 `no_run`. */
  intentRun: (id: string) => get<IntentRun>(`/api/knowledge/intents/${encodeURIComponent(id)}/runs/current`),
  /** Stop the run, keeping what it found. */
  stopIntentRun: (id: string) => del<IntentRun>(`/api/knowledge/intents/${encodeURIComponent(id)}/runs/current`),
  /** Clear the findings an intent kept; the intent keeps looking. */
  clearIntentFindings: (id: string) => del(`/api/knowledge/intents/${encodeURIComponent(id)}/outcomes`),
  /** Remove a feed or folder, keeping what it added. The artifacts' own mirror is refused. */
  deleteKnowledgeSource: (id: string) => del(`/api/knowledge/sources/${encodeURIComponent(id)}`),
  /** Check a feed now, in the background; 409 `already_running`. */
  checkKnowledgeSource: (id: string) => post<Record<string, unknown>>(`/api/knowledge/sources/${encodeURIComponent(id)}/check`, {}),
  /** Record which of two disagreeing items to go by: one's id, or `both`. */
  decideKnowledgeConflict: (id: string, choice: string) =>
    post<Record<string, unknown>>(`/api/knowledge/conflicts/${encodeURIComponent(id)}/decision`, { choice }),
  /** One page of an intent's findings, newest first: `before` is where the next page starts,
   *  "" after the last. */
  knowledgeIntentOutcomesPage: (id: string, limit: number, before = '') =>
    get<{ intent: KnowledgeIntent; outcomes: IntentOutcome[]; before: string }>(
      `/api/knowledge/intents/${encodeURIComponent(id)}/outcomes?limit=${limit}${before ? `&before=${encodeURIComponent(before)}` : ''}`),
  // Synthesize a reusable skill from what an intent has gathered (opt-in per click).
  generateSkillFromIntent: (id: string) =>
    post<{ skill: string; description: string }>(`/api/knowledge/intents/${encodeURIComponent(id)}/generate-skill`, {}),
  // The intents a given item contributed to (bidirectional link, item side).
  knowledgeItemIntents: (id: string) =>
    get<{ outcomes: IntentOutcome[] }>(`/api/knowledge/items/${encodeURIComponent(id)}/intents`),
  createKnowledgeItem: (body: Record<string, unknown>) => post<KnowledgeItem>('/api/knowledge/items', body),
  // Scalars, flags, and tags one name at a time (`add_tags`/`remove_tags`, applied to the tags
  // stored when it lands). Nothing here replaces a whole document, so it names no base.
  updateKnowledgeItem: (id: string, body: KnowledgeItemEdit) =>
    patch<{ ok: boolean; content_revision: string }>(`/api/knowledge/items/${encodeURIComponent(id)}`, body),
  // An edit carrying the BODY, which is replaced whole: it names the `content_revision` of the copy
  // it was built from, and a body rewritten since (the agent, the pipeline, a rename's relink,
  // another tab) is refused with `409 stale_write`. Answers with the body's new revision.
  saveKnowledgeItem: (id: string, body: Record<string, unknown> & { content: string; tags?: never }, base: string) =>
    patch<{ ok: boolean; content_revision: string }>(`/api/knowledge/items/${encodeURIComponent(id)}`, body, basedOn(base)),
  deleteKnowledgeItem: (id: string) => del(`/api/knowledge/items/${encodeURIComponent(id)}`),
  knowledgeProviders: () => get<{ providers: Array<{ name: string; display_name: string; always_on: boolean; kind: string }> }>('/api/knowledge/providers').then((d) => d.providers),
  // ── Watched sources ──
  // One GET for the rows AND the create flow's kind catalog: the list page and the create
  // page are one surface, and a second round trip to learn which kinds exist would just
  // make the create form flash.
  knowledgeSources: () => get<SourcesResponse>('/api/knowledge/sources'),
  createKnowledgeSource: (body: {
    name: string; provider: string; spec: Record<string, unknown>
    enrichment?: string; poll_interval_secs?: number; budget?: Record<string, unknown>
    listed?: boolean
  }) => post<{ source: WatchedSource }>('/api/knowledge/sources', body),
  // The lifecycle path: `enabled` to stop a source polling, a rename, a cadence. Partial — an absent
  // key is untouched — and scalar, so it names no base.
  updateKnowledgeSource: (id: string, body: {
    name?: string; enabled?: boolean; enrichment?: string; poll_interval_secs?: number
    listed?: boolean | null
  }) => patch<{ source: WatchedSource }>(`/api/knowledge/sources/${encodeURIComponent(id)}`, body),
  // The remediation path: `budget.allow_render` for a JS shell, `spec.url` for a wrong URL. Both
  // objects are written WHOLE, so the save names the `revision` of the copy they were built from;
  // settings changed since are refused with `409 stale_write`.
  saveKnowledgeSourceSettings: (id: string, settings: { spec: Record<string, unknown>; budget: Record<string, unknown> }, base: string) =>
    patch<{ source: WatchedSource }>(`/api/knowledge/sources/${encodeURIComponent(id)}`, settings, basedOn(base)),
  // The dry run. Persists nothing but DOES spend the request budget — it is a real fetch
  // at somebody else's server. Only the web kind has one (`SourceKind.previewable`).
  previewKnowledgeSource: (body: { provider: string; spec: Record<string, unknown>; budget?: Record<string, unknown> }) =>
    post<SourcePreviewResult>('/api/knowledge/sources/preview', body),
  // The recipe directory. With a `url` it answers the create flow's FIRST question — is this
  // site already worked out? — and each match carries a spec already resolved from the URL, so
  // the form is filled from what the user was shown rather than re-derived here.
  knowledgeSourceRecipes: (url?: string) =>
    get<SourceRecipesResponse>(
      url ? `/api/knowledge/source-recipes?url=${encodeURIComponent(url)}` : '/api/knowledge/source-recipes',
    ),
  // Distinct tags (frequency-ordered) for tag-input autocomplete.
  knowledgeTags: () => get<{ tags: string[] }>('/api/knowledge/tags').then((d) => d.tags),
  // ── Knowledge collections ──
  knowledgeCollections: () =>
    get<{ collections: KnowledgeCollection[] }>('/api/knowledge/collections').then((d) => d.collections),
  createKnowledgeCollection: (body: { name: string; kind?: 'manual' | 'smart'; query?: string; icon?: string }) =>
    post<{ ok: boolean; collection: KnowledgeCollection }>('/api/knowledge/collections', body),
  updateKnowledgeCollection: (id: string, body: { name?: string; kind?: 'manual' | 'smart'; query?: string; icon?: string; position?: number }) =>
    patch<{ ok: boolean; collection: KnowledgeCollection }>(`/api/knowledge/collections/${encodeURIComponent(id)}`, body),
  deleteKnowledgeCollection: (id: string) =>
    del(`/api/knowledge/collections/${encodeURIComponent(id)}`),
  knowledgeCollectionItems: (id: string, limit = 50) =>
    get<{ collection: KnowledgeCollection; items: KnowledgeItem[]; count: number }>(`/api/knowledge/collections/${encodeURIComponent(id)}/items?limit=${limit}`),
  addToKnowledgeCollection: (id: string, itemIds: string[]) =>
    post<{ ok: boolean; added: string[]; missing: string[] }>(`/api/knowledge/collections/${encodeURIComponent(id)}/items`, { item_ids: itemIds }),
  removeFromKnowledgeCollection: (id: string, itemId: string) =>
    del(`/api/knowledge/collections/${encodeURIComponent(id)}/items/${encodeURIComponent(itemId)}`),
  setKnowledgeReadState: (id: string, state: 'unread' | 'reading' | 'read') =>
    post<{ ok: boolean; read_state: string }>(`/api/knowledge/items/${encodeURIComponent(id)}/read-state`, { state }),
  setKnowledgeFavorited: (id: string, value: boolean) =>
    post<{ ok: boolean; favorited: boolean }>(`/api/knowledge/items/${encodeURIComponent(id)}/favorite`, { value }),
  // Reading highlights. Like read-state and favorites these are NON-TOUCHING writes with
  // their own endpoints, not `updateKnowledgeItem` fields: marking a passage is reading,
  // not editing, so it must not bump `updated_at` and reshuffle a recency-sorted library.
  knowledgeAnnotations: (id: string) =>
    get<{ annotations: KnowledgeAnnotation[] }>(`/api/knowledge/items/${encodeURIComponent(id)}/annotations`).then((d) => d.annotations),
  createKnowledgeAnnotation: (id: string, body: { quote: string; occurrence: number; note?: string }) =>
    post<{ ok: boolean; annotation: KnowledgeAnnotation }>(`/api/knowledge/items/${encodeURIComponent(id)}/annotations`, body),
  // Keyed by the highlight's OWN id, not nested under the item — repeating the item id
  // would let a caller delete row A while naming item B.
  deleteKnowledgeAnnotation: (annotationId: string) =>
    del(`/api/knowledge/annotations/${encodeURIComponent(annotationId)}`),
  // ── Dedup / merge ──
  // 🔴 NO `.catch(() => [])` HERE, and this one is sharper than the usual case: an empty
  // duplicates list is the NORMAL answer for almost every item, so a swallowed rejection
  // renders as "no duplicates" — indistinguishable from the truth, permanently, on the one
  // surface whose whole job is to tell you two copies exist. The rejection has to reach the
  // caller so the panel can say the lookup failed instead of silently claiming it is clean.
  knowledgeDuplicates: (id: string) =>
    get<KnowledgeDuplicateScan>(`/api/knowledge/items/${encodeURIComponent(id)}/duplicates`),
  // The SURVIVOR is the path id and the loser is in the body — the route's own shape, kept
  // in the same order here so a caller cannot silently swap them. `confirm: true` is sent by
  // this helper because the route requires it; the USER's confirmation is a separate, earlier
  // gate (a named dialog at the call site), not this flag.
  mergeKnowledgeItems: (keepId: string, mergeId: string) =>
    post<KnowledgeMergeResult>(`/api/knowledge/items/${encodeURIComponent(keepId)}/merge`, { merge_id: mergeId, confirm: true }),
  // ── Structural editing verbs ──
  // The boundaries a split may cut on. NO `.catch(() => [])`: an empty list is the normal
  // answer for a document with no headings, so a swallowed rejection renders as "this item
  // cannot be split" — indistinguishable from the truth, on the one call that decides whether
  // the verb is offered at all.
  knowledgeItemSections: (id: string) =>
    get<{ sections: KnowledgeSection[]; length: number }>(`/api/knowledge/items/${encodeURIComponent(id)}/sections`),
  /** Phase one. Sends no `confirm`, so the server returns the preview and touches nothing.
   *
   *  The returned `token` is a digest of the verb, its parameters, the affected items' current
   *  state AND the break list — so it is not a nonce the client may hold indefinitely. Anything
   *  that moves invalidates it, which is what makes the preview mandatory by construction rather
   *  than by this client remembering to ask first. */
  knowledgeRestructurePreview: (id: string, verb: string, params: Record<string, unknown>) =>
    post<KnowledgeRestructurePreview>(
      `/api/knowledge/items/${encodeURIComponent(id)}/restructure/${encodeURIComponent(verb)}`,
      params,
    ),
  /** Phase two. `token` MUST be the one phase one returned, and `params` MUST be the params it
   *  was previewed with — the server refuses a token whose plan no longer matches (409
   *  `preview_stale`, with the fresh plan attached) rather than applying a preview the user
   *  never saw. So callers pass what they PREVIEWED, not whatever the form now holds.
   *
   *  `relink: false` declines the repair the preview offered; the break then simply happens,
   *  which is a choice the reader is entitled to make. Re-sending the same token is safe —
   *  the server replays the first result instead of restructuring twice. */
  knowledgeRestructureApply: (
    id: string, verb: string, params: Record<string, unknown>, token: string, relink = true,
  ) =>
    post<KnowledgeRestructureResult>(
      `/api/knowledge/items/${encodeURIComponent(id)}/restructure/${encodeURIComponent(verb)}`,
      { ...params, confirm: true, token, relink },
    ),
  // The undo journal. Listed rather than only handed back by `apply`, because a reader who
  // navigates away or reloads has nowhere else to get the token from — and an undo the user
  // cannot find is not one they can rely on before a destructive restructure.
  knowledgeRestructureUndoable: () =>
    get<{ undoable: KnowledgeUndoEntry[] }>('/api/knowledge/restructure/undo').then((d) => d.undoable),
  knowledgeRestructureUndo: (token: string) =>
    post<{ ok: boolean; verb: string; item_id: string; summary: string }>('/api/knowledge/restructure/undo', { token }),
  // One curation op over many items. Per-item results, because a selection can go
  // stale between the click and the request — the UI reports "38 shelved, 2 not found"
  // rather than treating a partial success as a failure.
  knowledgeBulk: (op: KnowledgeBulkOp, itemIds: string[], args?: Record<string, unknown>) =>
    post<KnowledgeBulkResult>('/api/knowledge/bulk', { op, item_ids: itemIds, ...(args ?? {}) }),
  // Extracted text for a generated office document — powers the honest text preview
  // (never a fidelity render) beside the download.
  artifactExtractedText: (slug: string) =>
    get<{ slug: string; text: string; truncated: boolean }>(
      `/api/artifacts/${encodeURIComponent(slug)}/extract`),
  // ── Tag taxonomy ──
  // Distinct from knowledgeTags() above, which stays a flat frequency-ordered string
  // list for ChipInput autocomplete. Every mutation returns the WHOLE tree so the
  // management surface never has to guess what a rename/merge/delete did to parents.
  knowledgeTagTree: () =>
    get<{ tags: KnowledgeTag[] }>('/api/knowledge/tag-tree').then((d) => d.tags),
  renameKnowledgeTag: (id: number, body: { name?: string; parent_id?: number | null }) =>
    patch<{ ok: boolean; tags: KnowledgeTag[] }>(`/api/knowledge/tags/${id}`, body),
  // `confirm: true` is the route's own gate — merging DELETES the source tag. The UI asks the user
  // before calling, so this is that acknowledgement travelling with the request, not a second
  // prompt: the server refuses the bare body so a non-UI caller cannot fold two tags by accident.
  mergeKnowledgeTag: (id: number, into: number) =>
    post<{ ok: boolean; moved: number; already: number; tags: KnowledgeTag[] }>(
      `/api/knowledge/tags/${id}/merge`, { into, confirm: true }),
  // `del` is void-typed repo-wide, so the caller re-reads the tree rather than this
  // one method inventing a generic DELETE.
  deleteKnowledgeTag: (id: number) => del(`/api/knowledge/tags/${id}`),
  // ── Conflicts + typed relations ──
  // Read-only on purpose. Contradictions are flagged at ingest and BOTH claims are kept;
  // deciding which source to trust is the owner's judgement, so there is no resolve call
  // that would let the system settle one on its own.
  knowledgeConflicts: (limit = 100) =>
    get<{ conflicts: KnowledgeConflict[]; count: number }>(
      `/api/knowledge/conflicts?limit=${limit}`),
  knowledgeItemRelations: (id: string) =>
    get<{ outbound: KnowledgeItemRelation[]; inbound: KnowledgeItemRelation[] }>(
      `/api/knowledge/items/${encodeURIComponent(id)}/relations`),
  knowledgeEmbeddingStatus: () => get<{ enabled: boolean; available?: boolean; model?: string; total_items?: number; embedded_items?: number; stale_items?: number }>('/api/knowledge/embedding/status'),
  // Every uploaded file → ONE logical-document item run through its node-graph. Aborting `signal`
  // cancels the upload, and no item is made from it (`chunkedUpload`).
  ingestKnowledgeFile: async (
    file: File,
    onProgress?: (p: UploadProgress) => void,
    signal?: AbortSignal,
    /** The project it is filed in. The single post names it; a chunked upload, whose route
     *  takes none, files the new item afterwards through the library's one write path. */
    projectId?: string,
  ): Promise<{ item_id?: string; type?: string; status: string; deduped?: boolean }> => {
    const { needsChunked, chunkedUpload } = await import('./chunkedUpload')
    if (await needsChunked(file)) {
      const done: { item_id?: string; type?: string; status: string; deduped?: boolean } = await chunkedUpload(file, { target: 'knowledge', onProgress, signal })
      if (projectId && done.item_id && !done.deduped) {
        // The file is in the library either way: a failed filing says so rather than reading as a
        // failed upload.
        await post<{ op: string; results: LibraryBulkResult[] }>('/api/library/bulk', { op: 'project', refs: [`knowledge:${done.item_id}`], project_id: projectId })
          .catch(() => { throw new Error(`Added “${file.name}” to your library, but couldn't file it in the project.`) })
      }
      return done
    }
    const fd = new FormData(); fd.append('file', file)
    const at = projectId ? `/api/knowledge/ingest?project_id=${encodeURIComponent(projectId)}` : '/api/knowledge/ingest'
    const r = await pairFetch(at, { method: 'POST', headers: { ...SK }, body: fd, signal })
    if (!r.ok) throw new Error(await errText(r))
    return r.json()
  },

  // inbox — general triage entity over pluggable message-source providers
  inbox: (kind?: string) =>
    get<InboxItem[]>(kind ? `/api/inbox?kind=${encodeURIComponent(kind)}` : '/api/inbox'),
  // Kinds PRESENT in the store (not the whole enum) — a chip for an empty kind is a dead
  // control, so the backend drives the chip row from real data.
  inboxKinds: () => get<{ kinds: InboxKindCount[] }>('/api/inbox/kinds').then((d) => d.kinds),
  // Owners PRESENT in the store, same "real data drives the chips" reasoning as
  // `inboxKinds`. The shared view filters CLIENT-side off this census plus the full listing,
  // so switching owner chips costs no refetch; `?owner=` exists on the endpoint for callers
  // that want the narrowing server-side.
  inboxOwners: () => get<InboxOwners>('/api/inbox/owners'),
  // Advance PENDING → SEEN. Omit both fields to mark everything; a resolved item is never
  // dragged backwards. Idempotent.
  markInboxSeen: (body: { ids?: string[]; kind?: string } = {}) =>
    post<{ ok: boolean; seen: number }>('/api/inbox/seen', body),
  // The user writes their OWN inbox item. The tray's quick capture and the inbox
  // compose control are two entry points onto this one endpoint; 201 carries the created
  // row so a caller can render it without a refetch.
  createInboxNote: (text: string) =>
    post<{ ok: boolean; id: string; item: InboxItem }>('/api/inbox/notes', { text }),
  inboxStatus: () => get<InboxStatus>('/api/inbox/status'),
  inboxProviders: () => get<{ providers: InboxProvider[] }>('/api/inbox/providers').then((d) => d.providers),
  updateInboxItem: (id: string, body: Record<string, unknown>) => put<InboxItem>(`/api/inbox/${encodeURIComponent(id)}`, body),
  // Undo a verification filter — flips FILTERED→PENDING and fires the ONE
  // notification the second-opinion pass withheld (server enforces fire-exactly-once).
  restoreInboxItem: (id: string) => post<InboxItem>(`/api/inbox/${encodeURIComponent(id)}/restore`),
  // Sort a message again after its sorting failed: clears the reason and sends it with the next
  // batch. Answers the row, still unsorted until that batch lands.
  sortInboxItem: (id: string) => post<InboxItem>(`/api/inbox/${encodeURIComponent(id)}/sort`),
  // Someone new (a row a channel that speaks as you held back): let them talk to your agent on
  // that channel. Their message itself is not handed to the agent.
  // Letting them in asks your consent first: the server asks, and this confirms.
  pairInboxSender: (id: string) =>
    withSecurityConsent((c) => post<{ ok: boolean; paired: boolean }>(
      `/api/inbox/${encodeURIComponent(id)}/pair`, c ? { confirm: true } : {})),
  // Approve one proposal through the proposal apply dispatcher. `edited` is the
  // edit-then-approve payload and REPLACES the stored one (server refuses it for a
  // non-editable proposal). Resolves with ok:false on a failed apply — the item is still
  // PENDING and carries the error, so the caller renders the failure instead of throwing.
  applyInboxProposal: (id: string, edited?: InboxProposal) =>
    post<InboxProposalApplyResult>(
      `/api/inbox/${encodeURIComponent(id)}/apply`,
      edited ? { proposal: edited } : {},
    ),
  // `instructions`: what they say the reply should contain, for this draft only ('' says nothing).
  // Answers the row as it now stands and what the draft stood on. A file their words name that
  // cannot be read is a 422 `draft_source_unread` whose message says which and why.
  draftInboxReply: (id: string, instructions = '') =>
    post<InboxDraftResult>(`/api/inbox/${encodeURIComponent(id)}/draft`, { instructions }),
  // Generate a catch-up digest of a channel's recent messages — lands as a new
  // inbox item (source="digest"), which arrives live over the WS.
  // POST, not GET: it creates that item and spends a model call, so a prefetch or a
  // retry of a GET manufactured duplicates (#337).
  digestInboxChannel: (channelId: string, hours = 4) =>
    post<InboxItem>(`/api/inbox/digest?channel_id=${encodeURIComponent(channelId)}&hours=${hours}`),
  sendInboxReply: (id: string, text: string) => post<{ ok: boolean; delivered_to_session?: boolean }>('/api/inbox/send', { id, text }),
  // Engagement signals — recorded only when inbox.engagement_ranking_enabled is on
  // (backend gates it); open is best-effort fire-and-forget, favorite persists the star.
  openInboxItem: (id: string) => post<{ ok: boolean }>(`/api/inbox/${encodeURIComponent(id)}/open`),
  favoriteInboxItem: (id: string, favorited: boolean) =>
    post<{ ok: boolean; favorited: boolean }>(`/api/inbox/${encodeURIComponent(id)}/favorite`, { favorited }),
  // A message's attachment, served as a file to save (never shown in the page, whatever type the
  // message gave it), so a link with `download` is all a caller needs (`downloadFrom`).
  inboxAttachmentUrl: (id: string, attachmentId: string) =>
    `/api/inbox/${encodeURIComponent(id)}/attachments/${encodeURIComponent(attachmentId)}`,
  // `proposals_rejected`: dismissing a proposal row ANSWERS the proposal it mirrors, so the
  // Skills page's queue falls with the inbox's rather than the two reporting one queue twice.
  dismissAllInbox: () =>
    post<{ ok: boolean; dismissed: number; proposals_rejected: number }>('/api/inbox/dismiss-all'),
  restartInbox: () => post<{ ok: boolean; error?: string }>('/api/inbox/restart'),
  inboxSettings: () => get<{ settings: InboxSettings }>('/api/inbox/settings').then((d) => d.settings),
  saveInboxSettings: (s: Partial<InboxSettings>) => put<{ settings: InboxSettings }>('/api/inbox/settings', s),

  // audit log (SEL) — tamper-evident security-event chain.
  // Cursor-paginated, NOT offset-paginated: the log is append-only and read newest-first,
  // so an offset would re-serve rows after a concurrent append and skip rows after a prune.
  // Pass the previous page's `next_cursor` to continue.
  auditEvents: (opts: { limit?: number; cursor?: string; filters?: AuditFilters } = {}) => {
    const q = new URLSearchParams({ limit: String(opts.limit ?? 50) })
    if (opts.cursor) q.set('cursor', opts.cursor)
    for (const [k, v] of Object.entries(opts.filters ?? {})) if (v) q.set(k, v)
    return get<AuditPage>(`/api/security/audit?${q}`)
  },
  auditVerify: (full = false) => get<SelVerify>(`/api/security/audit/verify${full ? '?full=1' : ''}`),
  // desktop computer-use live view — a read-only mirror of what the agent is doing
  // on this desktop: keystone posture, the walked window, the cursor-motion trail, the
  // attempt feed. GET only; the one route that can act stays the internal dispatch POST.
  computerUseLiveView: () => get<ComputerUseLiveView>('/api/computer-use/live-view'),
  // Mirrors `SecurityEventLog.rotate()` (src/personalclaw/sel.py): the log is archived and a fresh
  // chain started. `archive_path` is the timestamped `.bak.jsonl` the old entries moved to (empty when
  // there was nothing to archive). The old `{ ok?: boolean }` shape silently dropped all of this.
  selRotate: () => post<{ rotated: boolean; entries_before: number; entries_after: number; archive_path: string }>('/api/sel/rotate'),
  // session archive (read-only browse)
  sessionArchives: () => get<{ archives: SessionArchive[] }>('/api/session/archive').then((d) => d.archives),
  // The read endpoint serves raw NDJSON text (application/x-ndjson), NOT a JSON
  // document — parse as text or every multi-line archive throws in r.json().
  sessionArchiveRead: (name: string) =>
    pairFetch(`/api/session/archive/${encodeURIComponent(name)}`, { headers: { ...SK } })
      .then(async (r) => { if (!r.ok) throw await apiError(r); return r.text() }),
  // ── document comments: the annotation layer over files, artifacts and planning docs ──
  // 🔴 These routes are why the layer is DURABLE. It persisted to one `localStorage` key, so
  // clearing site data destroyed the only copy and `personalclaw snapshot` could not carry
  // what the server never saw — while TASK comments next door were a real store the whole
  // time (#429). The wire is snake_case (the server's shape); `commentStore` owns the
  // mapping to its camelCase record so its consumers did not have to change.
  docCommentsList: () => get<{ comments: WireDocComment[] }>('/api/doc-comments'),
  docCommentCreate: (body: Omit<WireDocComment, 'id' | 'ts'>) =>
    post<{ comment: WireDocComment }>('/api/doc-comments', body),
  docCommentUpdate: (id: string, comment: string) =>
    patch<{ comment: WireDocComment }>(`/api/doc-comments/${encodeURIComponent(id)}`, { comment }),
  docCommentDelete: (id: string) => del(`/api/doc-comments/${encodeURIComponent(id)}`),
  /** One call rather than N so a bulk dismiss cannot half-fail. */
  docCommentsDeleteMany: (ids: string[]) =>
    post<{ ok: boolean; removed: number }>('/api/doc-comments/delete', { ids }),
  docCommentsClear: () => del('/api/doc-comments'),
  // Whole-home export/import live on the durability surface — see `durabilityExport`.
  // One PROJECT as a manifest ZIP — narrower than the whole-home archive above, so a user can hand
  // a colleague a single project without shipping their memory database. Credentials never travel;
  // the response headers name the ones the far side must re-enter.
  projectExportUrl: (projectId: string) => `/api/projects/${encodeURIComponent(projectId)}/export`,
  projectImport: (file: File, opts: { preview?: boolean } = {}) => {
    const fd = new FormData(); fd.append('file', file)
    const qs = opts.preview ? '?preview=1' : ''
    return pairFetch(`/api/projects/import${qs}`, { method: 'POST', headers: { ...SK }, body: fd }).then(j<ProjectImportResult>)
  },
  // updates + changelog
  // The status as the last check left it. It reaches GitHub only when an automatic check is due.
  updateCheck: () => get<UpdateCheck>('/api/update/check'),
  // Check now: one check the owner asked for, which runs even with automatic checks off.
  checkForUpdatesNow: () => post<UpdateCheck>('/api/update/check'),
  changelog: () => get<{ content: string }>('/api/changelog').then((d) => d.content),
  applyUpdate: () => post<UpdateApplyAnswer>('/api/update'),
  // Stop the update in progress. Answers once it has stopped, with the update progress it ended
  // on (`cancelled`: nothing was changed; `error`: what is not as it was); `stopping` when it is
  // still stopping; `not_running` when there was none. A 409 `update_not_cancellable` says why
  // it will finish instead.
  cancelUpdate: () => post<UpdateCancelled>('/api/update/cancel'),
  // Close what a failed or cancelled update said, so a reload does not show it again. Never
  // stops anything: a running update answers 409 `update_in_progress`.
  dismissUpdate: () => post<{ ok?: boolean }>('/api/update/dismiss'),
  // Auto-update mode is a plain `updates.auto` config field (off | staged) written
  // through the validated config PATCH — the dedicated /api/update/auto endpoint and the
  // legacy `auto_update` bool it wrote were RETIRED.
  setAutoUpdate: (staged: boolean) => api.patchConfig('updates.auto', staged ? 'staged' : 'off'),
  // restart-only (no git advance) — apply committed backend changes.
  // probe first for the active-work count powering the confirm gate.
  restartProbe: () => post<{ ok: boolean; running_agents: number; sessions: number }>('/api/system/restart?probe=1'),
  restartGateway: () => post<{ ok?: boolean; status?: string; error?: string }>('/api/system/restart'),

  // settings entities
  notificationSettings: () => get<{ settings: NotificationSettings; quiet_hours_zone?: string }>('/api/notifications/settings').then((d) => ({ ...d.settings, quiet_hours_zone: d.quiet_hours_zone })),
  saveNotificationSettings: (s: Partial<NotificationSettings>) => put<{ settings: NotificationSettings }>('/api/notifications/settings', s),
  // The full effective matrix: one row per REGISTERED kind, so a kind nobody has
  // customized still appears with its default rather than being invisible until edited.
  notificationRules: () => get<NotificationRulesDoc>('/api/notifications/rules'),
  // Merges: only the keys named in the body change. Rejects an unknown kind/mode/target
  // rather than persisting something the read path would silently ignore.
  // A rule value of `null` CLEARS the stored rule so the row inherits the registry default again
  // (#285). Every other value is a partial merge over what is stored — one control per PUT — and a
  // rule's two lists change one entry per PUT (`NotificationListEdit`), so no save here carries a
  // copy of the rules and none needs a revision.
  saveNotificationRules: (body: { rules?: Record<string, NotificationRulePatch | null>; digest?: { schedule?: string } }) =>
    put<NotificationRulesDoc & { ok: boolean }>('/api/notifications/rules', body),
  // ── The triage digest ──
  // The card makes ONE read. The server assembles the sections, so the browser never has to
  // chain run-list → node-output → ledger and guess what a partial chain means.
  proactiveDigest: () => get<TriageDigestView>('/api/proactive/digest'),
  // The tap. `text` is the SAME reply grammar a channel message uses ('3 yes', 'always no 4'),
  // so the digest has one parser rather than a button vocabulary that can drift from it.
  proactiveReply: (runId: string, text: string) =>
    post<TriageReplyResult>('/api/proactive/digest/reply', { run_id: runId, text }),
  // The pack card: install the Morning-triage schedule, or reconcile an installed one against
  // `proactive.triage_enabled`. Idempotent, so the same call is both the install and the repair.
  proactiveInstall: (cron?: string) =>
    post<{ ok: boolean; created: boolean; schedule: TriageSchedule }>(
      '/api/proactive/install', cron ? { cron } : {}),
  // ── The Decision Journal ──
  // ONE read for the rows AND the strip. The strip is an aggregate of the rows beside it, so
  // two fetches could render 11 resolved decisions next to a rate computed from 10 — two
  // answers to one question. `status`/`domain` narrow the LIST only; `calibration` is always
  // the whole journal, because narrowing it would silently redefine the claim it makes.
  decisionJournal: (status?: string, domain?: string) => {
    const p = new URLSearchParams()
    if (status) p.set('status', status)
    if (domain) p.set('domain', domain)
    const qs = p.toString()
    return get<DecisionJournalView>(`/api/knowledge/decisions${qs ? `?${qs}` : ''}`)
  },
  // The rules manager. These three routes had NO consumer until now.
  approvalRules: () =>
    get<{ rules: ApprovalRuleRow[]; unreadable: string[] }>('/api/memory/approval-rules'),
  saveApprovalRule: (body: { pattern: string; verdict: 'approve' | 'deny'; scope?: string; expires_at?: string | null; send_capable?: boolean }) =>
    post<{ ok: boolean; rule: ApprovalRuleRow }>('/api/memory/approval-rules', body),
  revokeApprovalRule: (key: string) => del(`/api/memory/approval-rules/${encodeURIComponent(key)}`),
  memorySettings: () => get<MemorySettings>('/api/memory/settings'),
  saveMemorySettings: (s: Partial<MemorySettings>) => put<MemorySettings>('/api/memory/settings', s),
  /** The push reflex's report card. */
  memoryVolunteerStats: (windowDays?: number, partition = '') =>
    get<VolunteerStats>(inMemory(`/api/memory/volunteer-stats${windowDays ? `?window_days=${windowDays}` : ''}`, partition)),
  memoryStats: (partition = '') => get<MemoryStats>(inMemory('/api/memory/stats', partition)),
  // memory vault (Obsidian markdown mirror) — status + on-demand sync.
  memoryVaultStatus: () => get<MemoryVaultStatus>('/api/memory/vault'),
  syncMemoryVault: () => post<MemoryVaultSyncResult>('/api/memory/vault/sync', {}),
  // daily-digest nodes — per-day rollups; rebuild=1 forces a build.
  dailyDigests: (rebuild = false, partition = '') =>
    get<{ digests: DailyDigest[] }>(inMemory(`/api/memory/daily-digests${rebuild ? '?rebuild=1' : ''}`, partition)).then((d) => d.digests),
  // memory explorer — semantic browse/CRUD, episodic search/list/delete, audit, inspector, consolidate.
  memorySemantic: (partition = '') => get<{ entries: SemanticEntry[] }>(inMemory('/api/memory/semantic', partition)).then((d) => d.entries),
  writeSemantic: (key: string, value: unknown, partition = '') => put<{ ok?: boolean }>(inMemory('/api/memory/semantic', partition), { key, value }),
  deleteSemantic: (key: string, partition = '') => del(inMemory(`/api/memory/semantic/${encodeURIComponent(key)}`, partition)),
  memoryEpisodic: (opts: { offset?: number; limit?: number; tags?: string } = {}, partition = '') =>
    get<{ entries: EpisodicEntry[] }>(inMemory(`/api/memory/episodic?limit=${opts.limit ?? 50}&offset=${opts.offset ?? 0}${opts.tags ? `&tags=${encodeURIComponent(opts.tags)}` : ''}`, partition)).then((d) => d.entries),
  // The search answers `{results, ranking}` (the list answers `{entries}`); reading `entries` here
  // made every search look empty.
  searchEpisodic: (q: string, tags?: string) =>
    get<{ results: EpisodicEntry[] }>(`/api/memory/episodic/search?q=${encodeURIComponent(q)}${tags ? `&tags=${encodeURIComponent(tags)}` : ''}`).then((d) => d.results),
  deleteEpisodic: (id: string, partition = '') => del(inMemory(`/api/memory/episodic/${encodeURIComponent(id)}`, partition)),
  memoryEvents: (opts: { offset?: number; limit?: number } = {}, partition = '') =>
    get<{ events: MemoryEvent[] }>(inMemory(`/api/memory/events?limit=${opts.limit ?? 50}&offset=${opts.offset ?? 0}`, partition)).then((d) => d.events),
  undoMemoryEvent: (eventId: number, partition = '') =>
    post<{ ok: boolean; message: string }>(inMemory(`/api/memory/events/${eventId}/undo`, partition), {}),
  memoryContextPreview: (q: string, partition = '') => get<MemoryContextPreview>(inMemory(`/api/memory/context-preview?q=${encodeURIComponent(q)}`, partition)),
  // consolidate fires a rollup for a session key (the handler expects `key`).
  consolidateMemory: (key: string) => post<{ ok?: boolean; key?: string; error?: string }>('/api/memory/consolidate', { key }),
  securityStats: () => get<SecurityStats>('/api/security/stats'),
  deniedCommands: () => get<DeniedCommands>('/api/security/denied-commands'),
  // One pattern in or out, applied to the stored list when it lands — never the page's whole copy
  // of the list, which another tab may have changed since. Removing a pattern loosens the denylist,
  // so it goes through the consent step with every other security write.
  addDeniedCommand: (pattern: string) => api.patchConfigItem('security.denied_commands', 'add', pattern),
  removeDeniedCommand: (pattern: string) => api.patchConfigItem('security.denied_commands', 'remove', pattern),
  // The overrides are ONE document (all three keys are saved together), so the read carries the
  // revision the write names.
  securityEgress: () => get<EgressPolicyConfig & { revision: string }>('/api/security/egress').then(
    ({ revision, ...value }): Revisioned<EgressPolicyConfig> => ({ value, revision })),
  outsideHome: () => get<OutsideHomeState>('/api/security/outside-home'),
  // One place in or out of the allowed list, applied to what is stored when it lands — never the
  // page's copy of the whole list, which another tab may have changed since. Adding one is a
  // loosening the gateway asks about unless `confirmed` says the panel already asked; removing one
  // never asks.
  setOutsideHomePlace: (id: string, allowed: boolean, confirmed = false) =>
    api.patchConfigItem('security.outside_home', allowed ? 'add' : 'remove', id, confirmed),
  // The credential store. Both writes send `confirm: true`: the flag is the
  // protocol-level record that the user was shown the snapshot step, and the backend
  // refuses without it independently, so this client cannot skip the consent.
  credentialStore: () => get<CredentialStoreState>('/api/security/credentials'),
  migrateCredentialsToKeychain: () =>
    post<CredentialMoveResult>('/api/security/credentials/migrate', { confirm: true }),
  rollbackCredentialsToKeychain: () =>
    post<CredentialMoveResult>('/api/security/credentials/rollback', { confirm: true }),
  // Turning the keychain OFF sends new credentials to .env — the gateway asks for consent.
  setCredentialKeychain: (on: boolean) => api.patchConfig('security.credential_keychain', on),
  // Which MCP servers may interrupt a tool call to ask the user a question
  // (`elicitation/create`). The grant is per SERVER: a boolean here would be the global
  // "MCP can interrupt me" switch the security shape forbids. Read via the config blob
  // rather than a bespoke GET — it is one plain field, and inventing an endpoint for it
  // would put the grant behind two doors that could disagree.
  mcpElicitationServers: () =>
    get<Record<string, any>>('/api/config/personalclaw').then(
      (c) => (c?.security?.mcp_elicitation_servers ?? []) as string[]),
  // ONE server's grant, in or out, applied to the stored allowlist when it lands. This used to send
  // the page's whole copy of the list with one name spliced in, so a tab opened before another tab
  // granted a server revoked that grant the moment it touched any other server.
  // `confirmed` is the Tools page's own "Let … ask you questions?" dialog, so the owner is not asked
  // a second time; a revoke needs no consent.
  grantMcpElicitation: (server: string, confirmed = false) =>
    api.patchConfigItem('security.mcp_elicitation_servers', 'add', server, confirmed),
  revokeMcpElicitation: (server: string) =>
    api.patchConfigItem('security.mcp_elicitation_servers', 'remove', server),
  // Trust a server's READ-ONLY labels (`readOnlyHint`), or review them once it lists changed tools:
  // the trust covers exactly the tools the page showed, each named with the digest of its
  // definition the card carried (`McpReadOnlyTrust.listed`). A tool the server changed after the
  // page read it is left out and still asks (`changedSince`). The page asks first, in its own
  // dialog, so the write carries the yes; stopping needs no question.
  trustMcpReadOnly: (server: string, tools: Record<string, string>) =>
    post<{ ok: boolean; name: string; sealed: string[]; changedSince: string[] }>(
      `/api/mcp/servers/${encodeURIComponent(server)}/read-only-trust`, { tools, confirm: true }),
  distrustMcpReadOnly: (server: string) =>
    del(`/api/mcp/servers/${encodeURIComponent(server)}/read-only-trust`),
  // Trust a project folder (`guardrails/project_trust.py`): an automation working in it then gets
  // the write access its own step asks for, where Preview held it to reading. `dir` is the folder as
  // the gateway resolved it (`HeldBack.folder`, an Inbox request's `refs.dir`).
  trustProjectFolder: (dir: string) =>
    post<{ dir: string; trusted: boolean; decided_at: string }>('/api/guardrails/project-trust', { dir, trusted: true }),
  // Stop trusting it: the folder is back in Preview, where an automation working in it only reads.
  distrustProjectFolder: (dir: string) =>
    post<{ dir: string; trusted: boolean; decided_at: string }>('/api/guardrails/project-trust', { dir, trusted: false }),
  // The secrets vault. The READ carries presence, scope and consumer links and NEVER a
  // value: `/api/secrets` has no code path to one (the server builds its rows from key names
  // only). So there is deliberately no `getSecret(name)` here — not "we chose not to add it",
  // but there is no endpoint it could call.
  secrets: (projectId = '') =>
    get<SecretsVaultState>(`/api/secrets${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ''}`),
  // The value travels ONE WAY, in this body, and is never returned. The result carries the new
  // row's PRESENCE plus the refreshed list, so the panel updates without a second round trip and
  // without ever holding a value it could accidentally render.
  putSecret: (name: string, value: string, projectId = '') =>
    post<SecretWriteResult>('/api/secrets', { name, value, project_id: projectId }),
  // Query params, not a body: DELETE bodies are inconsistently forwarded by proxies, and the
  // name is not secret — only values are.
  deleteSecret: (name: string, projectId = '') =>
    pairFetch(
      `/api/secrets?name=${encodeURIComponent(name)}${projectId ? `&project_id=${encodeURIComponent(projectId)}` : ''}`,
      { method: 'DELETE', headers: { ...SK } },
    ).then(j<SecretDeleteResult>),
  // The desktop shell's pushed capability manifest. In a browser tab this is
  // `{connected: false, capabilities: {}}` — an EMPTY map, not the capability names
  // with a placeholder state, so no surface can render a grant control for something
  // the gateway cannot deliver.
  desktopState: () => get<DesktopStateWire>('/api/desktop/state'),
  // Allowing a host or private addresses, or dropping a denied host, widens the guard. `confirmed`
  // is the panel's own "Allow egress to all private networks?" dialog.
  setSecurityEgress: (cfg: EgressPolicyConfig, base: string, confirmed = false) =>
    api.patchConfigDocument('security.egress', cfg, base, confirmed),
  // Tool-output projection rules (TokenJuice). Read from the whole-config GET
  // (tools.projection_rules) with the revision of that list; written whole via the config PATCH,
  // over that revision.
  projectionRules: () => api.configDocument<ProjectionRule[]>('tools.projection_rules', []),
  setProjectionRules: (rules: ProjectionRule[], base: string) =>
    api.patchConfigDocument('tools.projection_rules', rules, base),
  // TokenJuice savings (counterfactual) summary — estimated tokens saved by output
  // projection this month, top compressor, per-compressor breakdown.
  toolsSavings: () => get<ToolsSavings>('/api/tools/savings'),
  // Tool groups: the derived partition + per-surface
  // activation defaults. Read-only — the flag and defaults are config writes.
  toolGroups: () => get<ToolGroupsData>('/api/tools/groups'),
  setToolGroupsEnabled: (enabled: boolean) =>
    patch<Record<string, any>>('/api/config/personalclaw', { path: 'tools.groups_enabled', value: enabled }),
  // Feedback signal: 👍/👎 on AI judgment outputs + per-producer accuracy.
  recordFeedback: (body: FeedbackRecordBody) => post<{ ok: boolean; id: string; verdict: string }>('/api/feedback', body),
  feedbackTarget: (kind: FeedbackTargetKind, id: string) =>
    get<{ verdict: 'up' | 'down' | null; reason?: string } | SwitchedOffView>(`/api/feedback/target/${kind}/${encodeURIComponent(id)}`),
  feedbackProducers: (windowDays?: number) =>
    get<FeedbackProducersResponse | SwitchedOffView>(`/api/feedback/producers${windowDays ? `?window_days=${windowDays}` : ''}`),
  feedbackSnooze: (producer: FeedbackProducer) => post<{ ok: boolean }>('/api/feedback/producers/snooze', producer),
  feedbackClear: (producer: FeedbackProducer) => post<{ ok: boolean }>('/api/feedback/producers/clear', producer),
  // Investigate Anywhere: server-composed context envelope + staged session.
  investigate: (body: { kind: string; id: string; back_link?: string }) =>
    post<{ session_key: string; context: InvestigateOrigin & { snapshot: string; opening_prompt?: string } }>('/api/investigate', body),

  // upload (multipart — no JSON headers)
  // Extracted text content for an uploaded attachment (what the agent saw) — used
  // by the chat attachment-chip preview. Awaits the extraction started at upload, or starts it
  // (an image is read only when this asks).
  /** What extraction got from an uploaded attachment. `read` is false when `text` is only the
   *  file's size and format — nothing could read its content. */
  attachmentExtract: (path: string, opts: ReadOptions = {}) => get<AttachmentExtract>(`/api/attachment-extract?path=${encodeURIComponent(path)}`, opts),
  uploadFiles: async (
    files: File[],
    onProgress?: (fileIndex: number, p: UploadProgress) => void,
    signal?: AbortSignal,
  ): Promise<{ paths: string[]; error?: string }> => {
    const { needsChunked, chunkedUpload } = await import('./chunkedUpload')
    const paths: string[] = []
    // Small files (below the server threshold) → one multipart POST (unchanged).
    const small: File[] = []
    for (let i = 0; i < files.length; i++) {
      const f = files[i]
      if (await needsChunked(f)) {
        const res = await chunkedUpload(f, { target: 'attachment', onProgress: (p) => onProgress?.(i, p), signal })
        if (res?.paths) paths.push(...res.paths)
      } else {
        small.push(f)
      }
    }
    if (small.length) {
      const fd = new FormData()
      small.forEach((f) => fd.append('file', f))
      const r = await pairFetch('/api/upload/file', { method: 'POST', headers: { ...SK }, body: fd, signal })
      const data = await j<{ paths: string[]; error?: string }>(r)
      if (data.paths) paths.push(...data.paths)
    }
    return { paths }
  },

  // ── files (the workspace explorer) — endpoints are /api/file-* (singular) ──
  fileRoots: () => get<FileListResp>('/api/file-list'),
  fileList: (path: string) => get<FileListResp>(`/api/file-list?path=${encodeURIComponent(path)}`),
  fileRead: (path: string, resolve = false) => pairFetch(`/api/file-read?path=${encodeURIComponent(path)}${resolve ? '&resolve=1' : ''}`, { headers: { ...SK } }).then(async (r) => {
    if (!r.ok) throw await apiError(r)  // ApiError carries .status so the viewer can tell a 404 (file gone → close the stale tab) from a transient 5xx (offer retry)
    // X-Binary: the server detected non-text content (NUL bytes) — don't treat the
    // empty body as an editable file; the viewer shows a binary placeholder.
    // ETag: the revision of exactly this text — a save names it as its base (`fileWrite`). Absent
    // on a truncated or binary read, which is no copy of the file.
    const etag = r.headers.get('ETag')
    return {
      content: await r.text(), truncated: r.headers.get('X-Truncated') === 'true', binary: r.headers.get('X-Binary') === 'true',
      revision: etag ? etag.replace(/^W\//, '').replace(/"/g, '') : null,
    }
  }),
  // The body replaces the WHOLE file, so it names the revision of the copy it was built from; a
  // file changed since (the agent, another tab) is refused with `409 stale_write`
  // (`lib/staleWrite.ts`). Answers with the revision the file now reads at.
  fileWrite: (path: string, content: string, base: string) =>
    post<{ ok: boolean; revision: string | null }>('/api/file-write', { path, content }, basedOn(base)),
  fileCreate: (parent: string, name: string, kind: 'file' | 'dir', content?: string) =>
    post<{ ok: boolean; path: string; is_dir: boolean }>('/api/file-create', { path: parent, name, kind, content }),
  fileMove: (src: string, dest: string) => post<{ ok: boolean; path: string }>('/api/file-move', { src, dest }),
  fileDelete: (path: string) => post<{ ok: boolean }>('/api/file-delete', { path }),
  fileUpload: async (
    dir: string, files: File[],
    onProgress?: (fileIndex: number, p: UploadProgress) => void,
    signal?: AbortSignal,
  ): Promise<{ ok: boolean; paths?: string[]; error?: string }> => {
    const { needsChunked, chunkedUpload } = await import('./chunkedUpload')
    const paths: string[] = []
    const small: File[] = []
    try {
      for (let i = 0; i < files.length; i++) {
        const f = files[i]
        if (await needsChunked(f)) {
          const res = await chunkedUpload(f, { target: 'workspace', path: dir, onProgress: (p) => onProgress?.(i, p), signal })
          if (res?.paths) paths.push(...res.paths)
        } else {
          small.push(f)
        }
      }
      if (small.length) {
        const fd = new FormData()
        for (const f of small) fd.append('file', f, f.name)
        const r = await pairFetch(`/api/file-upload?path=${encodeURIComponent(dir)}`, { method: 'POST', headers: { ...SK }, body: fd, signal })
        // The refusal's own sentence, from either envelope this route answers: a coded refusal
        // (`{error: {code, message}}`, the content scan's) read as `data.error` showed the user
        // "[object Object]".
        if (!r.ok) return { ok: false, error: await errText(r) }
        const data = await r.json().catch(() => ({}))
        if (data?.paths) paths.push(...data.paths)
      }
    } catch (e) {
      // A user cancel must propagate (so the caller clears silently), not become a
      // {ok:false} error result that renders as an "Upload failed" banner.
      const { isAbortError } = await import('./chunkedUpload')
      if (isAbortError(e)) throw e
      return { ok: false, error: (e as Error).message }
    }
    return { ok: true, paths }
  },
  fileGitStatus: (path: string) => get<GitStatusResp>(`/api/file-git-status?path=${encodeURIComponent(path)}`),
  /** Recent commits for the repo containing `path` (newest first). */
  fileGitLog: (path: string, limit = 20) =>
    get<{ repoRoot: string; commits: { hash: string; subject: string; relative: string; author: string }[] }>(`/api/file-git-log?path=${encodeURIComponent(path)}&limit=${limit}`),
  /** One commit's unified diff (git show), for reviewing what a stage changed. */
  fileGitCommit: (path: string, hash: string) =>
    get<{ repoRoot: string; hash: string; subject: string; diff: string; truncated?: boolean; found?: boolean }>(`/api/file-git-commit?path=${encodeURIComponent(path)}&hash=${encodeURIComponent(hash)}`),
  /** Committed (HEAD) contents of a file, for a working-vs-HEAD diff. exists=false → newly added. */
  fileGitOriginal: (path: string) => get<{ content: string; exists: boolean; truncated?: boolean }>(`/api/file-git-original?path=${encodeURIComponent(path)}`),
  fileContentSearch: (path: string, q: string, include?: string) =>
    get<ContentSearchResp>(`/api/file-content-search?path=${encodeURIComponent(path)}&q=${encodeURIComponent(q)}${include ? `&include=${encodeURIComponent(include)}` : ''}`),
  // fuzzy filename search for the @-mention picker → {results:[{path,name,size,mtime}], root}
  fileSearch: (q: string, project?: string) =>
    get<{ results: { path: string; name: string; size: number; mtime: number }[]; root?: string }>(`/api/file-search?q=${encodeURIComponent(q)}${project ? `&project=${encodeURIComponent(project)}` : ''}`),
  fileComplete: (path: string) =>
    get<{ suggestions: FsEntry[] }>(`/api/file-complete?path=${encodeURIComponent(path)}`),
  /** Directory navigator (for the Code workspace picker): list subdirs of a path
   *  (empty → home). Walks arbitrary non-sensitive dirs, unlike file-list. */
  browseDirs: (path?: string) =>
    get<{ path: string; parent: string; in_repo?: boolean; dirs: { name: string; path: string; is_repo?: boolean }[] }>(`/api/browse-dirs${path ? `?path=${encodeURIComponent(path)}` : ''}`),
  /** Create an arbitrary directory (greenfield workspace). */
  createDir: (path: string) => post<{ ok: boolean; path: string }>('/api/create-dir', { path }),
  /** Raw URL for binary serve (images/pdf/svg/video) — used as an <img>/<object>/download src.
   *  `resolve` lets a relative chat file-mention serve its raw bytes from the resolved
   *  workspace path (matches fileRead's resolve — else media/binary 400 while text loads). */
  fileRawUrl: (path: string, resolve = false) => `/api/file-raw?path=${encodeURIComponent(path)}${resolve ? '&resolve=1' : ''}`,
  /** SSE URL for live content watch (resolve=1 lets relative chat mentions watch too). */
  fileWatchUrl: (path: string, resolve = false) => `/api/file-watch?path=${encodeURIComponent(path)}${resolve ? '&resolve=1' : ''}`,
  /** SSE URL for out-of-band config-tree changes (config.json/agents/skills/workflows). */
  configFsStreamUrl: () => `/api/config-fs/stream`,

  // ── workflows v2 (composable runs over a node DAG) ──
  // Every method hits `/api/workflows`, which the backend serves from the SAME
  // `workflows.service` the chat tools call — so the UI and an agent can never disagree
  // about what an operation does.
  workflowDefs: (f?: { tag?: string; source?: string }) => {
    const qs = new URLSearchParams(Object.entries(f ?? {}).filter(([, v]) => v) as [string, string][]).toString()
    return get<{ defs: WorkflowDefSummary[]; total: number }>(`/api/workflows${qs ? `?${qs}` : ''}`)
  },
  /** Templates with freshness, scope, packs and doctor findings. A SEPARATE call from
   *  `workflowDefs` on purpose: this one costs a run-history read per def, and the picker that
   *  only needs names should not pay it. */
  workflowSurfacing: () =>
    get<{ defs: WorkflowSurfacingRow[]; total: number; findings: WorkflowSurfacingFinding[] }>(
      '/api/workflows/surfacing',
    ),
  /** One definition, and the `revision` of exactly the definition handed out — what a save over it
   *  names (`saveWorkflowDef`'s `base`). */
  workflowDef: (name: string) =>
    get<{ definition: WorkflowDef; provider: string; revision: string }>(`/api/workflows/${encodeURIComponent(name)}`),
  /** Validate a definition and, unless `save: false` (the engine's dry run), save it — a new version.
   *
   *  The body is the WHOLE editable definition, not a subset: every field a definition has
   *  (`runtime_hints`, `defaults`, `on_overlap`, `workspace`…) has to come back, or the save
   *  writes a definition without it. `based_on` names what the edit started from — another
   *  definition for a copy, and `based_on_version` one recorded version for a restore — because
   *  the read this edit started from hid some values (`_has_<key>` flags) and the server restores
   *  them from THAT. A refused save is a 422 whose `detail` carries the same `issues`.
   *
   *  Saving over a definition of yours replaces it, so the save names the revision of the copy it
   *  was built from (`base`, the consent resend too): a stale one is refused with `409 stale_write`
   *  instead of undoing a change saved since, and none is `428 revision_required`
   *  (`lib/staleWrite.ts`). A new name — a copy — and a dry run replace nothing and send none. */
  saveWorkflowDef: (body: { name: string; root: WorkflowNode; description?: string; inputs?: Record<string, unknown>; tags?: string[]; metadata?: Record<string, unknown>; based_on?: string; based_on_version?: number; save?: boolean; [field: string]: unknown }, base?: string) =>
    // A step whose agent approves its own tool calls (or holds the write grant) is asked for
    // when a save loosens it; a dry run (`save: false`) writes nothing and is never asked.
    withSecurityConsent((c) => post<{ saved: boolean; definition?: WorkflowDef; revision?: string; valid: boolean; issues: Array<{ code: string; message: string; path?: string; severity?: string }>; lint?: { findings?: Array<{ code: string; message: string; path?: string; severity?: string }> }; levels?: string[][] }>('/api/workflows',
      c ? { ...body, confirm: true } : body, base ? basedOn(base) : undefined)),
  // Publish/unpublish one template as an A2A skill. Its own route, not a
  // field on `saveWorkflowDef`: one bool must not re-validate and re-save the whole definition.
  publishWorkflowToA2A: (name: string, published: boolean) =>
    post<{ ok: boolean; name: string; a2a_published: boolean }>(`/api/workflows/${encodeURIComponent(name)}/a2a-publish`, { published }),
  deleteWorkflowDef: (name: string) => del(`/api/workflows/${encodeURIComponent(name)}`),

  // ── template versions + refiner ──
  /** The monotonic version history, who saved each version, and the maturity badge. */
  workflowVersions: (name: string) =>
    get<{ versions: WorkflowVersionRow[]; maturity: WorkflowMaturity }>(
      `/api/workflows/${encodeURIComponent(name)}/versions`,
    ),
  /** The automations that run this workflow, each with the version of it it runs. */
  workflowAutomations: (name: string) =>
    get<{ name: string; automations: WorkflowAutomation[] }>(
      `/api/workflows/${encodeURIComponent(name)}/automations`,
    ),
  /** The typed-op diff between two versions (add/remove/reorder/update-node ops). */
  workflowVersionDiff: (name: string, a: number, b: number) =>
    get<{ a: number; b: number; ops: WorkflowVersionOp[] }>(
      `/api/workflows/${encodeURIComponent(name)}/versions/diff?a=${a}&b=${b}`,
    ),
  /** One recorded version's full definition — stripped like every definition read. The editor
   *  opens it to restore that version: saving it makes a NEW version, which is what runs execute. */
  workflowVersion: (name: string, version: number) =>
    get<{ version: number; saved_by: string; created_at: string; note: string; definition: WorkflowDef }>(
      `/api/workflows/${encodeURIComponent(name)}/versions/${version}`,
    ),
  /** Recent runs of this template with their ledger totals — the Run Ledger tab. */
  workflowLedger: (name: string) =>
    get<{ name: string; runs: WorkflowLedgerRow[]; total: number }>(
      `/api/workflows/${encodeURIComponent(name)}/ledger`,
    ),
  /** Fire the propose-only refiner over this template on demand ("Refine now"). */
  refineWorkflow: (name: string) =>
    post<{ run_id?: string; status?: string }>(`/api/workflows/${encodeURIComponent(name)}/refine`, {}),

  workflowRuns: (f?: { workflow?: string; status?: string; limit?: number; offset?: number }) => {
    const qs = new URLSearchParams(
      Object.entries(f ?? {}).filter(([, v]) => v !== undefined && v !== '').map(([k, v]) => [k, String(v)]),
    ).toString()
    return get<{ runs: WorkflowRunSummary[]; total: number; limit: number; offset: number }>(`/api/workflows/runs${qs ? `?${qs}` : ''}`)
  },
  startWorkflowRun: (body: { name: string; inputs?: Record<string, unknown>; mode?: 'blocking' | 'background'; project_id?: string; idempotency_key?: string }) =>
    post<{ run_id: string; status: string; blocking?: boolean; needs_input?: WorkflowContinuation[] }>('/api/workflows/runs', body),
  workflowRun: (id: string) => get<WorkflowRunDetailData>(`/api/workflows/runs/${encodeURIComponent(id)}`),
  /** How a batch `subagent_run` started stands (`batch_start.state_of`), what its card in the chat
   *  that started it follows from its one ask to its run. 404 for a name no batch has. */
  workflowBatch: (name: string) => get<WorkflowBatchState>(`/api/workflows/batches/${encodeURIComponent(name)}`),
  /** Replace the run's sparse SupervisorPolicy overlay. PUT with REPLACE
   *  semantics — the body IS the overlay, so `{}` clears every override. Prelaunch only:
   *  a launched run answers 409 `run_not_prelaunch` (the engine's own saves would silently
   *  revert a live edit), and an unknown knob is a 400 `unknown_policy_key` naming the
   *  offending keys and the overridable set. Because it replaces the whole overlay it names the
   *  revision of the copy it was built from (`revisions.policy_overrides` on the run read) — the
   *  consent resend too — and answers with the new one. */
  setWorkflowRunPolicyOverrides: (id: string, overrides: Record<string, unknown>, base: string) =>
    withSecurityConsent((c) => put<{ run_id: string; status: string; policy_overrides: Record<string, unknown>; revisions: { policy_overrides: string } }>(
      `/api/workflows/runs/${encodeURIComponent(id)}/policy-overrides`, c ? { ...overrides, confirm: true } : overrides, basedOn(base))),
  /** Resolve a pending confirmation by VERB — the backend the DagView's Approve/Deny binds to.
   *  Separate from `resumeWorkflowRun` because the verb vocabulary is the point: an unknown verb is
   *  REFUSED server-side rather than treated as a reject, so a typo cannot silently decline work the
   *  user meant to allow. */
  confirmWorkflowRun: (id: string, body: { verb: 'approve' | 'reject' | 'skip' | 'quit'; resume_token?: string; note?: string }) =>
    post<{ ok?: boolean; verb?: string; approved?: boolean; resumed?: boolean; still_pending?: boolean; code?: string; message?: string }>(
      `/api/workflows/runs/${encodeURIComponent(id)}/confirm`,
      body,
    ),
  workflowRunOutput: (id: string, nodeId: string) =>
    get<{ run_id: string; node_id: string; instance_path: string; state: string; output: unknown }>(
      `/api/workflows/runs/${encodeURIComponent(id)}/outputs/${encodeURIComponent(nodeId)}`),
  /** The reconstructability set for one TERMINAL node — resolved prompt, inputs,
   *  output, attempts, this node's ledger slice, and whether it was served from cache. Every
   *  text field arrives redacted. The inspector drawer consumes this. */
  workflowRunNodeInspect: (runId: string, nodeId: string) =>
    get<NodeInspect>(
      `/api/workflows/runs/${encodeURIComponent(runId)}/nodes/${encodeURIComponent(nodeId)}/inspect`),
  // `run_status` rides along so a caller can say WHY nothing is answerable: a terminal run and an
  // already-answered gate both return an empty list, and they are different sentences (#583).
  workflowContinuations: (id: string) =>
    get<{ continuations: WorkflowContinuation[]; run_status?: string }>(`/api/workflows/runs/${encodeURIComponent(id)}/continuations`),
  /** The run's workspace review: changed files + the two reintegration verbs. A GET
   *  because reintegration is OFFERED, never performed — there is no companion POST, and that
   *  is deliberate rather than a gap. 404s for an unknown run; a run with no managed
   *  workspace answers with an empty `workspace`, which the panel renders as "no diff". */
  workflowRunWorkspace: (id: string) =>
    get<WorkflowWorkspaceReview>(`/api/workflows/runs/${encodeURIComponent(id)}/workspace`),
  workflowRunOutbox: (id: string) =>
    get<{ files: WorkflowOutboxEntry[] }>(`/api/workflows/runs/${encodeURIComponent(id)}/outbox`),
  /** The nine-question introspection projection.
   *
   *  ONE call rather than five, because the checklist is a property of the whole surface: the
   *  backend's `checklist_gaps` can only name a hole in a payload it sees in full, and five
   *  routes would let this panel render eight answers and never learn the ninth was missing. */
  workflowRunIntrospect: (id: string) =>
    get<WorkflowIntrospection>(`/api/workflows/runs/${encodeURIComponent(id)}/introspect`),
  /** The run's two ledger rails — findings and verdict/ROI.
   *
   *  Its own call rather than a field on `introspect` because the costs differ: introspection reads
   *  this template's SIBLING runs to earn its p50/p95 card, while these rails are one run's own
   *  ledger, so the cockpit can paint them on connect.
   *
   *  Every measured field arrives as `number | null` and `null` means ABSENT, not zero. Render it
   *  as an em dash — a zero here would claim a step was free, or that a breaker never tripped on a
   *  side that has no breaker. */
  workflowRunLedgerRails: (id: string) =>
    get<WorkflowLedgerRails>(`/api/workflows/runs/${encodeURIComponent(id)}/ledger-rails`),
  /** The run's document deliverable + working log — the run-side `uLoopReport`.
   *
   *  The loop side answers the same question at `GET /api/loops/{id}/report`, and the loop cockpit
   *  renders it as its Deliverable tab. The filename is DERIVED per kind on the backend, so nothing
   *  here decides that a goal run produces `REPORT.md`.
   *
   *  Absence arrives NAMED (`absent_reason`), and rendering all five as one blank panel is the bug
   *  this shape exists to prevent: "this kind produces a passing check, not a document" is a
   *  finished answer, and "the worker has not written it yet" is a wait. */
  workflowRunDeliverable: (id: string) =>
    get<WorkflowRunDeliverable>(`/api/workflows/runs/${encodeURIComponent(id)}/deliverable`),
  workflowRunDropStatus: (id: string) =>
    get<WorkflowDropStatus>(`/api/workflows/runs/${encodeURIComponent(id)}/drop`),
  /** Drop files into a run. `confirm` ANSWERS the approval gate — the first
   *  call is deliberately made WITHOUT it so the 428 comes back carrying what would be accepted
   *  (name, size, MIME) for the operator to see before anything lands. */
  workflowRunDrop: (id: string, files: File[], confirm = false) => {
    const body = new FormData()
    for (const f of files) body.append('file', f)
    return pairFetch(
      `/api/workflows/runs/${encodeURIComponent(id)}/drop${confirm ? '?confirm=true' : ''}`,
      { method: 'POST', headers: { ...SK }, body },
    ).then(j<WorkflowDropStatus>)
  },
  // `preview_only` computes the cascade and queues NOTHING — the what-if a user sees
  // before accepting an edit that would re-run completed work. An edit that would let a step act
  // alone or change things, or give a step that does new work, is asked about first.
  editWorkflowRun: (id: string, body: { ops: Array<Record<string, unknown>>; expect_version?: number; confirm_cascade?: boolean; preview_only?: boolean }) =>
    withSecurityConsent((c) => post<{ ok?: boolean; queued?: boolean; preview: WorkflowCascadePreview; issues: Array<{ code: string; message: string; node_id?: string }> }>(
      `/api/workflows/runs/${encodeURIComponent(id)}/edit`, c ? { ...body, confirm: true } : body)),
  // Launch a run that already exists as a DRAFT — what a forked run had no verb for (#372).
  // Distinct from `startWorkflowRun`, which takes a def name and CREATES the row it starts:
  // pointing that at a fork would mint a second run and strand the lineage the fork recorded.
  startDraftWorkflowRun: (id: string) =>
    post<{ run_id: string; status: WorkflowRunStatus; started: boolean }>(`/api/workflows/runs/${encodeURIComponent(id)}/start`),
  cancelWorkflowRun: (id: string) => post<{ run_id: string; cancel_requested: boolean }>(`/api/workflows/runs/${encodeURIComponent(id)}/cancel`),
  // Refused with a 409 while the run can still move: cancel and delete are two different
  // intents, and one button doing both would delete work a user only meant to stop.
  deleteWorkflowRun: (id: string) => del(`/api/workflows/runs/${encodeURIComponent(id)}`),
  pauseWorkflowRun: (id: string) => post<{ run_id: string; pause_requested: boolean }>(`/api/workflows/runs/${encodeURIComponent(id)}/pause`),
  // Mid-run steering: queued, then consumed at the next iteration
  // boundary. Queued rather than applied because injecting mid-iteration races the
  // worker's own state — and because the alternative today is cancel-and-restart, which
  // throws away the cycle context that made steering worth doing.
  steerWorkflowRun: (id: string, body: { text: string }) =>
    post<{ ok?: boolean; run_id?: string; queued?: number; error?: { code: string; message: string } }>(
      `/api/workflows/runs/${encodeURIComponent(id)}/steer`, body),
  // Shown as pending in the UI: a queued instruction the user cannot see is
  // indistinguishable from one that was dropped, and they will queue it again.
  workflowSteering: (id: string) =>
    get<{ run_id: string; pending: Array<{ text: string; queued_at: string }>; count: number }>(
      `/api/workflows/runs/${encodeURIComponent(id)}/steering`),
  // Review findings, anchored against the run's diff AT READ TIME. The anchor verdict is
  // never cached client-side for the same reason the server never stores it: the worker keeps
  // working, and a stale `anchored` is how an accepted fix lands on the wrong line.
  workflowReview: (id: string) =>
    get<WorkflowReviewPayload>(`/api/workflows/runs/${encodeURIComponent(id)}/review`),
  workflowReviewTriage: (
    id: string,
    body: { decisions: Array<{ key: string; outcome: 'accept' | 'reject'; reason?: string }>; dry_run?: boolean },
  ) =>
    post<WorkflowTriageResult>(`/api/workflows/runs/${encodeURIComponent(id)}/review/triage`, body),
  // `budget` is the caps a cleared pause goes on with: how a run paused at its budget is resumed
  // (only its owner raises them; a resume still at a cap is refused 409 `at_budget`).
  resumeWorkflowRun: (id: string, body: { answer?: unknown; resume_token?: string; always_allow?: boolean; budget?: { max_tokens?: number; max_cost?: number } }) =>
    post<{ ok?: boolean; approved?: boolean; node_id?: string; resumed?: boolean }>(`/api/workflows/runs/${encodeURIComponent(id)}/resume`, body),
  rewindWorkflowRun: (id: string, body: { node_id: string; redo_effects?: boolean; force?: boolean; confirm_cascade?: boolean }) =>
    post<{ ok?: boolean; preview: WorkflowCascadePreview }>(`/api/workflows/runs/${encodeURIComponent(id)}/rewind`, body),
  workflowRunFrom: (id: string, body: { node_id: string; confirm_cascade?: boolean }) =>
    post<{ ok?: boolean; preview: WorkflowCascadePreview }>(`/api/workflows/runs/${encodeURIComponent(id)}/run-from`, body),
  forkWorkflowRun: (id: string, body?: { checkpoint_id?: string; note?: string }) =>
    post<{ child_run_id: string; fork_axis: string; shared_axes: string[]; isolation_notes: string[] }>(
      `/api/workflows/runs/${encodeURIComponent(id)}/fork`, body ?? {}),
  workflowAudit: (dryRun = true) =>
    dryRun
      ? get<WorkflowAuditReport>('/api/workflows/audit')
      : post<WorkflowAuditReport>('/api/workflows/audit/heal', {}),
  workflowManifest: () => get<WorkflowManifest>('/api/workflows/manifest'),
  /** Per-template attention summaries. Derived per request from run ledgers —
   *  stored nowhere — so an empty list means "no workflow runs yet", never a failure. */
  workflowAttention: () => get<{ scopes: AttentionScope[] }>('/api/workflows/attention'),
  // Bare URL for EventSource — auth rides the same-origin cookie, as with every other
  // per-resource stream.
  workflowRunStreamUrl: (id: string) => `/api/workflows/runs/${encodeURIComponent(id)}/events`,

  // ── artifacts (named, versioned content — a curated subset of files) ──
  artifacts: (f?: { tag?: string; kind?: string; q?: string; source?: string; source_path?: string }) => {
    const qs = new URLSearchParams(Object.entries(f ?? {}).filter(([, v]) => v) as [string, string][]).toString()
    return get<{ artifacts: Artifact[] }>(`/api/artifacts${qs ? `?${qs}` : ''}`).then((d) => d.artifacts)
  },
  artifact: (slug: string) => get<Artifact>(`/api/artifacts/${encodeURIComponent(slug)}`),
  /** The dashboard pin list. REFERENCES only — a slug plus when it was
   *  pinned. The widget resolves each slug against the artifact list, which is also how a DELETED
   *  artifact self-heals off the surface rather than leaving a broken card. */
  pinnedArtifacts: () => get<{ pins: PinnedArtifact[] }>('/api/artifacts/pinned'),
  /** Pin or unpin. ONE route for both directions: it is one piece of state with two values, and
   *  two endpoints would be two places to keep the cap and dedup rules right. */
  pinArtifact: (slug: string, pinned: boolean, runId = '') =>
    post<{ ok: boolean; pinned: boolean; pins: PinnedArtifact[] }>(
      `/api/artifacts/${encodeURIComponent(slug)}/pin`,
      { pinned, run_id: runId },
    ),
  // Existence check that returns 200 {exists} (no 404) — for "is this saved?"
  // probes that shouldn't spam the console with expected not-founds.
  artifactExists: (slug: string) =>
    get<{ exists: boolean }>(`/api/artifacts/${encodeURIComponent(slug)}?probe=1`).then((d) => d.exists),
  // A create replaces nothing, so it names no base. A save that points at a FILE is not one — it
  // writes its body through to the file (`saveFileAsArtifact`).
  createArtifact: (body: { name: string; content: string; kind?: string; source?: string; description?: string; tags?: string[]; slug?: string; project_id?: string }) =>
    post<Artifact>('/api/artifacts', body),
  // "Save as artifact" from the file viewer. The body is the viewer's draft of the file, and the
  // gateway writes it through to that file — so it names the revision of the copy the draft was
  // built from (the `fileRead` ETag), and a file changed since is refused with `409 stale_write`.
  saveFileAsArtifact: (body: { name: string; content: string; kind: string; source_path: string }, base: string) =>
    post<Artifact>('/api/artifacts', { ...body, source: 'manual' }, basedOn(base)),
  // "Save as artifact" for an image or PDF the viewer shows: the artifact is a COPY of the file's
  // bytes, which the gateway reads and checks itself, and the file is never written — so the save
  // carries no body and names no base. Saving the same file again adds its next version.
  saveFileCopyAsArtifact: (body: { name: string; kind: 'image' | 'pdf'; source_path: string }) =>
    post<Artifact>('/api/artifacts', { ...body, source: 'manual' }),
  // Metadata (name, description, collection) or a server-side revert. The body and the tags have
  // writers of their own below, because each needs something a metadata edit does not.
  updateArtifact: (slug: string, body: { name?: string; description?: string; collection?: string } | { event_type: 'reverted'; from_version: number }) =>
    patch<Artifact>(`/api/artifacts/${encodeURIComponent(slug)}`, body),
  // The body is replaced WHOLE, so a save names the `content_revision` of the copy it was built
  // from; one the artifact no longer has — the agent's update, a write to its source file,
  // another tab — is `409 stale_write`, and nothing is written. A snapshot is the same save
  // cutting a new version.
  saveArtifactBody: (slug: string, content: string, base: string) =>
    patch<Artifact>(`/api/artifacts/${encodeURIComponent(slug)}`, { content, snapshot: false, event_type: 'edited' }, basedOn(base)),
  snapshotArtifactBody: (slug: string, content: string, base: string) =>
    patch<Artifact>(`/api/artifacts/${encodeURIComponent(slug)}`, { content, snapshot: true, event_type: 'iterated' }, basedOn(base)),
  // Tags one name at a time, applied to the tags stored when the write lands — never the page's
  // copy of the list, which would be missing any tag added elsewhere since.
  editArtifactTags: (slug: string, edit: { add?: string[]; remove?: string[] }) =>
    patch<Artifact>(`/api/artifacts/${encodeURIComponent(slug)}`, { add_tags: edit.add ?? [], remove_tags: edit.remove ?? [] }),
  deleteArtifact: (slug: string) => del(`/api/artifacts/${encodeURIComponent(slug)}`),
  // Re-run image generation for a deleted/missing inline image AT THE SAME SLUG
  // (recovers the original prompt from the session's tool history) so the chat
  // transcript's existing /raw ref resolves again — no new chat message.
  regenerateArtifactImage: (slug: string, body: { session?: string; prompt?: string }) =>
    post<{ ok: boolean; slug: string }>(`/api/artifacts/${encodeURIComponent(slug)}/regenerate`, body),
  artifactVersions: (slug: string) => get<{ slug: string; versions: number[] }>(`/api/artifacts/${encodeURIComponent(slug)}/versions`),
  artifactVersion: (slug: string, n: number) => get<Artifact>(`/api/artifacts/${encodeURIComponent(slug)}/versions/${n}`),
  artifactEvents: (slug: string) => get<{ slug: string; events: ArtifactEvent[] }>(`/api/artifacts/${encodeURIComponent(slug)}/events`),

  // ── the document editor's read/save pair ──
  // Structure in both directions: the browser is handed a parsed MODEL and hands one
  // back, and the server re-renders it with the shipped writer. No OOXML crosses here.
  // `If-Match` is REQUIRED on the save (not optional): two tabs editing one document
  // must collide with a 409 rather than have the second silently overwrite the first,
  // so this is spelled out with `fetch` — the shared `put` helper carries no headers.
  artifactModel: (slug: string) => get<DocumentModelResponse>(`/api/artifacts/${encodeURIComponent(slug)}/model`),
  saveArtifactModel: (slug: string, version: number, model: DocumentModelJson) =>
    pairFetch(`/api/artifacts/${encodeURIComponent(slug)}/model`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json', 'If-Match': String(version), ...SK },
      body: JSON.stringify({ model }),
    }).then(j<{ slug: string; version: number; mime: string }>),
  // The SAME two routes for a spreadsheet — one endpoint pair, the kind decides which
  // model shape crosses it (`documents/model_codec.py`). Separate accessors rather than a
  // union return, so the caller that knows it opened an .xlsx is not made to narrow a type
  // it already knows: a `DocumentModelJson | SheetModelJson` would push a `'blocks' in m`
  // check into every editor, which is a discriminator the URL already carries.
  artifactSheetModel: (slug: string) => get<SheetModelResponse>(`/api/artifacts/${encodeURIComponent(slug)}/model`),
  saveArtifactSheetModel: (slug: string, version: number, model: SheetModelJson) =>
    pairFetch(`/api/artifacts/${encodeURIComponent(slug)}/model`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json', 'If-Match': String(version), ...SK },
      body: JSON.stringify({ model }),
    }).then(j<{ slug: string; version: number; mime: string }>),
  // …and again for a deck, for the same reason: one endpoint pair, three model shapes, the
  // kind decides which crosses (`documents/model_codec.py`).
  artifactDeckModel: (slug: string) => get<DeckModelResponse>(`/api/artifacts/${encodeURIComponent(slug)}/model`),
  saveArtifactDeckModel: (slug: string, version: number, model: DeckModelJson) =>
    pairFetch(`/api/artifacts/${encodeURIComponent(slug)}/model`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json', 'If-Match': String(version), ...SK },
      body: JSON.stringify({ model }),
    }).then(j<{ slug: string; version: number; mime: string }>),

  // ── local static artifact deploy ──
  // Deploying publishes an html/widget/react artifact at an IN-GATEWAY url of its own
  // (`/artifacts/serve/<slug>/<capability>/`), served sandboxed into an opaque origin under
  // a strict CSP fence (`connect-src 'none'` — the served page cannot call /api).
  // Teardown removes the route and revokes the URL; the artifact itself is untouched.
  deployedArtifacts: () => get<{ deployments: ArtifactDeployment[] }>('/api/artifacts/deployed').then((d) => d.deployments),
  deployArtifact: (slug: string, body?: { entry?: string }) =>
    post<{ ok: boolean; deployment: ArtifactDeployment }>(`/api/artifacts/${encodeURIComponent(slug)}/deploy`, body ?? {}),
  teardownArtifact: (slug: string) =>
    del(`/api/artifacts/${encodeURIComponent(slug)}/deploy`),

  // ── dashboard-as-views registry ──
  // Presets are read-only: updateView/deleteView on a preset return 403. Pinning
  // (pinTile) POSTs an artifact:<slug> tile; resolveTile accepts (keep) or removes
  // (dismiss/unpin) an overlay tile.
  dashboardViews: () => get<{ views: DashboardView[] }>('/api/dashboard/views').then((d) => d.views),
  createView: (body: { name: string; icon?: string }) => post<{ view: DashboardView }>('/api/dashboard/views', body).then((d) => d.view),
  updateView: (id: string, body: Partial<Pick<DashboardView, 'name' | 'icon' | 'nav_pinned'>>) =>
    put<{ view: DashboardView }>(`/api/dashboard/views/${encodeURIComponent(id)}`, body).then((d) => d.view),
  deleteView: (id: string) => del(`/api/dashboard/views/${encodeURIComponent(id)}`),
  pinTile: (viewId: string, body: { slug: string; size?: TileSize }) =>
    post<{ view: DashboardView }>(`/api/dashboard/views/${encodeURIComponent(viewId)}/tiles`, body).then((d) => d.view),
  resolveTile: (viewId: string, body: { ref: string; keep: boolean }) =>
    post<{ view: DashboardView }>(`/api/dashboard/views/${encodeURIComponent(viewId)}/tiles/resolve`, body).then((d) => d.view),

  // ── the L2 user/agent surface overlays ──
  // READ only, on purpose: an overlay is authored with the ordinary file tools under
  // $PERSONALCLAW_HOME/surfaces/, so an HTTP writer would be a second producer with a
  // second set of refusals.
  surfaceOverlays: () => get<SurfaceOverlayPayload>('/api/surfaces/overlays'),

  // ── chatless refresh ──
  // `refreshTile` is TTL-GATED server-side unless `force` — a rendered dashboard may poll it
  // without turning a cadence into a fetch-per-paint. `tileRefreshRow` reads the newest ledger
  // row: the freshness stamp, the per-source chips and the cost the header shows all come from
  // that ONE row, so the chip and the ledger cannot disagree.
  bindTile: (viewId: string, body: { ref: string } & Partial<TileRefresh>) =>
    put<{ tile: DashboardTile }>(`/api/dashboard/views/${encodeURIComponent(viewId)}/tiles/binding`, body).then((d) => d.tile),
  refreshTile: (viewId: string, body: { ref: string; force?: boolean }) =>
    post<TileRefreshResult>(`/api/dashboard/views/${encodeURIComponent(viewId)}/tiles/refresh`, body),
  tileRefreshRow: (viewId: string, ref: string) =>
    get<{ row: TileRefreshRow }>(`/api/dashboard/views/${encodeURIComponent(viewId)}/tiles/refresh?ref=${encodeURIComponent(ref)}`).then((d) => d.row),
  tileLedgerHref: (viewId: string, ref: string) =>
    `/api/dashboard/views/${encodeURIComponent(viewId)}/tiles/refresh?ref=${encodeURIComponent(ref)}`,
  /** What a pinned widget keeps, by name, and the names that changed in it (`tileKept.ts`). */
  tileKept: (viewId: string, ref: string) =>
    get<{ kept: Record<string, string> }>(`/api/dashboard/widget-state/${encodeURIComponent(viewId)}?ref=${encodeURIComponent(ref)}`).then((d) => d.kept),
  keepInTile: (viewId: string, body: { ref: string; changes: Record<string, string | null>; page: string; number: number }) =>
    put<{ kept: Record<string, string> }>(`/api/dashboard/widget-state/${encodeURIComponent(viewId)}`, body).then((d) => d.kept),
  /** Undo the removal of a tile: it comes back whole, for a few minutes after it went. */
  restoreTile: (viewId: string, ref: string) =>
    post<{ ok: boolean }>(`/api/dashboard/widget-state/${encodeURIComponent(viewId)}/restore`, { ref }),
  /** A genui control inside a TILE widget re-firing the tile's bound workflow.
   *  Server-side the request is checked against that tile's FROZEN capability set, so a
   *  rendered button cannot introduce an action the binding never declared — hence a
   *  refusal is a normal, expected answer here (`ok:false` + `code`), not an error. */
  tileWidgetAction: (viewId: string, body: { ref: string; action: string; payload?: Record<string, unknown> }) =>
    post<{ ok: boolean; code?: string; message?: string; outcome?: string; violations?: string[][]; row?: TileRefreshRow }>(
      `/api/dashboard/views/${encodeURIComponent(viewId)}/tiles/action`, body),

  // App Platform — install/manage apps that extend PClaw.
  // Normalize the app-category flag at the boundary: `native` is the single source
  // of truth downstream. A gateway that hasn't restarted yet still emits the legacy
  // `platform` flag for always-on providers — fold it into `native` here so the whole
  // UI stays pure-`native` and is correct against both old and new backends. (The
  // `platform` field is dropped from AppSummary; this coercion is the only place that
  // still reads it, and can be deleted once every gateway ships `native`.)
  apps: () => get<{ apps: (AppSummary & { platform?: boolean })[] }>('/api/apps')
    .then((d) => d.apps.map((a) => (a.native ?? a.platform) ? { ...a, native: true } : a)),
  app: (name: string) => get<AppDetail>(`/api/apps/${encodeURIComponent(name)}`),
  // The review every install — and every update — starts with: what installing `source`
  // (or updating `name` to it) grants and runs, the scan of those exact bytes, and the
  // `consent` digest the commit must echo. Commits nothing. A bundle it could read always
  // answers 200, a refusal included; an unreadable source rejects with the envelope's message.
  // `listedBy` names the registry whose listing the source came from (a Store card's own
  // field): the fetch is then held to the listing rules, and it can only ever make it stricter.
  previewApp: (source: string, name?: string, listedBy?: string) =>
    post<AppInstallResult>('/api/apps/preview', {
      source, ...(name ? { name } : {}), ...(listedBy ? { listedBy } : {}),
    }),
  // install/update return the InstallResult body on ANY status (a 409 carries the fresh
  // review when the bytes changed since `consent` was issued, so we must NOT throw on
  // non-2xx). Network failures still surface as a thrown error with ok:false.
  installApp: (source: string, consent: string, listedBy?: string) =>
    _installReq('/api/apps', { source, consent, ...(listedBy ? { listedBy } : {}) }),
  updateApp: (name: string, source: string, consent: string) =>
    _installReq(`/api/apps/${encodeURIComponent(name)}/update`, { source, consent }),
  enableApp: (name: string) => post<{ ok: boolean; providerErrors?: string[] }>(`/api/apps/${encodeURIComponent(name)}/enable`),
  disableApp: (name: string) => post<{ ok: boolean; kept?: string[] }>(`/api/apps/${encodeURIComponent(name)}/disable`),
  // The three removal rungs (issue #2541), each a different promise about `data/`:
  //   uninstallApp(name)        → deactivate. Nothing leaves disk.
  //   removeApp(name)           → the app's files go, the user's `data/` is KEPT.
  //   uninstallApp(name, true)  → everything goes, `data/` included.
  // Kept as two functions rather than one flag pair so a call site cannot land on the
  // destructive rung by getting a boolean the wrong way round.
  // Each answers with `kept`: the seeded skills it kept because their owner changed them.
  uninstallApp: (name: string, force = false) =>
    del<{ ok: boolean; kept?: string[] } | undefined>(`/api/apps/${encodeURIComponent(name)}${force ? '?force=1' : ''}`),
  removeApp: (name: string) => del<{ ok: boolean; kept?: string[] } | undefined>(`/api/apps/${encodeURIComponent(name)}?remove=1`),
  appUninstallPreview: (name: string) =>
    get<{ name: string; dependencies: AppDepClassification[]; data?: AppDataFacts }>(`/api/apps/${encodeURIComponent(name)}/uninstall-preview`),
  // The save REPLACES the app's settings file, so it names the revision of the (masked) config it
  // was built from; one saved elsewhere since — Settings → Providers writes the same file, and so
  // does the app itself — is refused with `409 stale_write` rather than overwritten.
  appConfig: (name: string) =>
    get<{ name: string; config: Record<string, unknown>; schema: Record<string, unknown>; _secret_set?: string[]; revision: string }>(`/api/apps/${encodeURIComponent(name)}/config`),
  saveAppConfig: (name: string, config: Record<string, unknown>, base: string) =>
    put<{ ok: boolean; config: Record<string, unknown>; revision: string }>(`/api/apps/${encodeURIComponent(name)}/config`, config, basedOn(base)),
  // One capability's own settings (#3842), beside the account's above; #3845 builds the form.
  appCapabilityConfig: (name: string, capability: string) =>
    get<{ name: string; capability: string; config: Record<string, unknown>; schema: Record<string, unknown>; _secret_set?: string[]; revision: string }>(`/api/apps/${encodeURIComponent(name)}/capabilities/${encodeURIComponent(capability)}/config`),
  saveAppCapabilityConfig: (name: string, capability: string, config: Record<string, unknown>, base: string) =>
    put<{ ok: boolean; config: Record<string, unknown>; revision: string }>(`/api/apps/${encodeURIComponent(name)}/capabilities/${encodeURIComponent(capability)}/config`, config, basedOn(base)),
  // An app's accounts (#3842): the first is `default`; #3845 builds the Accounts section.
  appAccounts: (name: string) =>
    get<{ name: string; accounts: { id: string; label: string }[] }>(`/api/apps/${encodeURIComponent(name)}/accounts`),
  addAppAccount: (name: string, label: string) =>
    post<{ id: string; label: string }>(`/api/apps/${encodeURIComponent(name)}/accounts`, { label }),
  removeAppAccount: (name: string, account: string) =>
    del(`/api/apps/${encodeURIComponent(name)}/accounts/${encodeURIComponent(account)}`),
  appAccountConfig: (name: string, account: string) =>
    get<{ name: string; account: string; config: Record<string, unknown>; schema: Record<string, unknown>; _secret_set?: string[]; revision: string }>(`/api/apps/${encodeURIComponent(name)}/accounts/${encodeURIComponent(account)}/config`),
  saveAppAccountConfig: (name: string, account: string, config: Record<string, unknown>, base: string) =>
    put<{ ok: boolean; config: Record<string, unknown>; revision: string }>(`/api/apps/${encodeURIComponent(name)}/accounts/${encodeURIComponent(account)}/config`, config, basedOn(base)),
  appAccountCapabilityConfig: (name: string, account: string, capability: string) =>
    get<{ name: string; account: string; capability: string; config: Record<string, unknown>; schema: Record<string, unknown>; _secret_set?: string[]; revision: string }>(`/api/apps/${encodeURIComponent(name)}/accounts/${encodeURIComponent(account)}/capabilities/${encodeURIComponent(capability)}/config`),
  saveAppAccountCapabilityConfig: (name: string, account: string, capability: string, config: Record<string, unknown>, base: string) =>
    put<{ ok: boolean; config: Record<string, unknown>; revision: string }>(`/api/apps/${encodeURIComponent(name)}/accounts/${encodeURIComponent(account)}/capabilities/${encodeURIComponent(capability)}/config`, config, basedOn(base)),
  // Store catalog: available-to-install apps (bundled-not-installed + git sources).
  // `defaultGitSources` = the rows PersonalClaw shipped (labelled "Default"); `builtinGitSources`
  // = the subset that cannot be removed (bundled into every read), so the UI hides a remove
  // control that would silently do nothing. The seeded registry is in the first, not the second.
  appCatalog: () => get<AppCatalog>('/api/apps/catalog'),
  appSources: () => get<{ sources: string[] }>('/api/apps/sources').then((d) => d.sources),
  addAppSource: (url: string) => post<{ ok: boolean; sources: string[] }>('/api/apps/sources', { url }),
  removeAppSource: (url: string) => del(`/api/apps/sources?url=${encodeURIComponent(url)}`),
  // Local-directory app sources (a dir of app subdirs; its apps surface in the Store).
  addLocalAppSource: (path: string) => post<{ ok: boolean; sources: string[] }>('/api/apps/local-sources', { path }),
  removeLocalAppSource: (path: string) => del(`/api/apps/local-sources?path=${encodeURIComponent(path)}`),
}
