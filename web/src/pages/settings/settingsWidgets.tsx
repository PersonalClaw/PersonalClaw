import {
  User, Palette, MessageSquare, Plug, Cpu, FileText, Bot, AudioLines,
  Inbox, Bell, Shield, ShieldAlert, ScrollText, Archive, FolderSync, DownloadCloud, CheckCircle2, Search, Blocks, Activity, Compass, Stethoscope, Scissors, ThumbsUp, HardDriveDownload, Coins, Route, Trophy,
  MonitorSmartphone, Plug2, FileType2, LayoutDashboard, Smartphone, Smile, Rss, Package, FlaskConical, KeyRound,
  MessageCircle, Workflow, RefreshCcw, Gauge,
} from 'lucide-react'
import { verifiedScope } from './AuditPanel'
import type { LucideIcon } from 'lucide-react'
import { notify } from '../../app/appSdk'
// 🔑 FOURTEEN RESPONSE TYPES LEFT THIS IMPORT when the hub stopped swallowing, and the reason is
// worth keeping: every one of them was here ONLY to annotate a fabricated value —
// `.catch(() => null as MemoryStats | null)`. A substitute has to be typed; a rejection does not.
// So the import list shrinking by fourteen names is not tidying, it is the measure of how much of
// this file existed to describe data the server never sent.
import { api, isSwitchedOff, type SavedAgent } from '../../lib/api'
import { modelIdOf } from '../../lib/modelRef'
// One spelling for a poll cadence: `#/knowledge/sources` renders every source row's cadence
// through THIS function (`SourcesPage.tsx:177`, `· every {fmtInterval(poll_interval_secs)}`), and
// the number this tile shows is the DEFAULT those rows fall back to. A second formatter here would
// print the same seconds two ways on two surfaces one click apart — the shape `lib/epoch.test.ts`
// already rules for relative time. Reused, not re-derived.
import { fmtInterval } from '../knowledge/sourceMeta'
import { useQuery, invalidateKeys, invalidateSpecs, type CacheKeySpec } from '../../lib/data'
import { HELD_CHANGE_REASON, rebaseRecord, type Revisioned } from '../../lib/staleWrite'
import { useStaleWriteGuard } from '../../lib/useStaleWriteGuard'
import { StaleWriteNotice } from '../../ui/StaleWriteNotice'
import { useIdentity } from '../../app/identity'
import { useAppearance } from '../../app/appearance'
import { useMode } from '../../app/theme'
import {
  BentoCard, BigStat, KVList, StatusPill, ChipRow, Highlight,
  Switch, OneWaySwitch, SegToggle, InlineSelect,
} from './bento'
import { fvs } from '../../design/fontWeight'
import { NO_READING, fixedReading, isReading } from '../../lib/readings'
import { setAgentYolo } from './agentYolo'
import { APPROVAL_MODES } from './approvalModes'
import { hasSearchTool, SEARCH_TOOL, SEARCH_TOOL_APP } from './searchTool'
import { updateVerdict, updateVerdictLabel, type UpdateVerdict } from './updateVerdict'
import { askWhyAndStop } from './incidentWords'

/** A settings widget: surfaces its subpage's most essential info on a bento card,
 *  deep-links into the subpage on click, contributes its data to the search index
 *  (`searchText`), and highlights query matches in its rendered body. */
export interface SettingsWidget {
  id: string
  label: string
  icon: LucideIcon
  description: string
  /** A React hook returning the text blob this card surfaces (for search match +
   *  highlight). Returns '' while loading. Each widget owns its own cached fetch. */
  useSearchText: () => string
  /** Render the card. `query` drives highlight; `go` opens the subpage. */
  render: (query: string, go: (id: string) => void) => React.ReactNode
}

// ─────────────────────────────────────────────────────────────────────────────
// Per-subpage data hooks (cache keys mirror each panel so paint is shared/instant)
// ─────────────────────────────────────────────────────────────────────────────
const useSecurity = () => useQuery('settings:security', () => api.securityStats(), { persist: true })
// A DISTINCT cache key from the panel's `settings:secrets`. The key split is KEPT; the reason it
// was given is gone. It used to read "this card swallows a failed read … the panel's read is BARE",
// i.e. the two surfaces needed different keys because they wanted different LIES about the same
// fetch. Both reads are bare now and the tile says it failed, so nothing is being kept apart except
// two independent revalidation clocks — harmless, and cheaper to leave than to merge under the
// panel's rails.
const useSecretsVault = () => useQuery('settings:secrets-card', () => api.secrets(), { persist: true })
// Today's spend for the Usage bento tile: the Usage panel's "Today", the day in the owner's
// timezone that the daily cap counts. A ledger read that FAILS now rejects and the tile says so;
// `null` is once again only what the ledger itself returns.
const useUsageToday = () => useQuery('settings:usage-today',
  () => api.usageTotals({ window: 'day' }).then((d) => d.totals), { persist: false })
const useModelsActive = () => useQuery('settings:models-active', () => api.modelsActive(), { persist: true })
// Routing efficiency for the default (chat, short_chat) bucket — the card's headline
// is how many models are on the Pareto frontier there; deep-links into the subpage,
// which lets the user pick any bucket. A read failure rejects (the tile shows it); `[]` still means
// "measured, nothing on the frontier" — the two are no longer spelled the same way.
// 🔴 THIS CARD COULD NEVER FILL. It asked for `use_case: 'chat'`, and chat is the one axis routing
// telemetry is never recorded for: the fold lives in `ModelCallGuard._audit`, `provider_bridge` applies
// that guard only when `_guard_use_case` is set, and that happens for exactly
// ("reasoning", "background", "loops", "orchestration") — "The interactive chat/code_tools stream stays
// OUT OF SCOPE … both human-watched", in the bridge's own words. So the Settings home showed a
// permanently empty "Routing & Efficiency" card to every user, under copy promising the numbers would
// "land here as models handle work".
//
// Reading it as an oversight rather than a choice: the cache key and params mirror `RoutingPanel`'s
// DEFAULT tab, and this card's own description says "for each kind of request" — plural — while it
// queried exactly one kind that has no data. So it now asks for the axis the panel itself maps to
// (`reasoning` → `long_reasoning`), which is a measured one, and the empty copy says what is measured.
const useRoutingTelemetry = () => useQuery('settings:routing-telemetry:reasoning:long_reasoning',
  () => api.modelsTelemetry({ use_case: 'reasoning', query_class: 'long_reasoning' }).then((d) => d.rows), { persist: false })
// 🪤 A KEY OF ITS OWN, and the reason is the rule this file states twice: match the PANEL exactly, or
// take a key of your own. This shared `settings:search` with `SearchPanel` while reading something
// else — no `/api/tools`, and none of the panel's two fallbacks — so whichever surface mounted first
// decided the shape the other painted: hub first, and the panel read `tools` as absent and withheld
// its "no web_search tool" note. It needs the tool list for its own claim now, bare, like every read
// on this hub, so a failed read says so instead of choosing a sentence. `SearchPanel` busts by PREFIX,
// so its binding changes still reach this key.
const useSearchEntity = () => useQuery('settings:search-card', async () => {
  const [providers, active, tools] = await Promise.all([
    api.searchProviders(),
    api.searchActive(),
    api.tools(),
  ])
  return { providers, active, tools }
}, { persist: true })
const useRuntimes = () => useQuery('settings:agent-runtimes', () => api.agentRuntimes(), { persist: true })
const useProviders = () => useQuery('settings:providers', () => api.settingsProviders(), { persist: true })
const useDashCfg = () => useQuery('settings:dashboard-config', () => api.dashboardConfig(), { persist: true })
// The swallow here is what POISONED the shared `'settings:inbox'` key: it resolved with `null`, which the
// hook then persisted, so both inbox-settings panels seeded `null` from cache and read it as loaded.
const useInbox = () => useQuery('settings:inbox', () => api.inboxSettings(), { persist: true })
// 🔴 NO `.catch(() => [])` HERE EITHER, and the reason is subtler than one surface's empty state:
// `useQuery` caches by KEY, and this hook shares the `'apps'` key with `#/apps`. Swallowing the
// rejection made this call RESOLVE with `[]`, which the hook then persisted to sessionStorage — so
// `#/apps` read `[]` as a successful value and its `data === undefined && error` branch could never
// fire, even after that surface stopped swallowing. `{appsUndef: false, appsErr: ApiError,
// n: 0}` on the failing render. One swallowing caller defeats every other consumer of the same key.
const useApps = () => useQuery('apps', () => api.apps(), { persist: true })
const useNotif = () => useQuery('settings:notification-settings', () => api.notificationSettings(), { persist: true })
const useUpdates = () => useQuery('settings:update-check', () => api.updateCheck(), { persist: true })
const usePromptBindings = () => useQuery('settings:prompt-bindings', () => api.promptBindings(), { persist: true })
const useDurability = () => useQuery('settings:durability-card', async () => {
  const [status, snaps] = await Promise.all([
    api.durabilityStatus(),
    api.durabilityArchive(),
  ])
  return { status, snaps }
}, { persist: true })
// 🔴 SAME KEY-POISONING SHAPE AS `'apps'` ABOVE, and it made a fix on another surface INERT.
// `#/settings/archive` now branches on the load error — but this tile shares its key, so while this
// caller swallowed, the hub primed `cache:settings:archives` with `[]` and the panel read a success.
// A cold-cache probe missed it entirely (navigating straight to the panel never runs this hook); the
// key-consumer rail in `ui/loadErrorCensus.test.ts` is what caught it.
// Consequence, stated: on failure this tile now stays in its `loading` shimmer instead of claiming
// "0 archived sessions". Every hub tile turns a failure into a permanent shimmer — one idiom, ~30
// tiles, logged as its own family rather than fixed inside this change.
const useArchives = () => useQuery('settings:archives', () => api.sessionArchives(), { persist: true })
const useAudit = () => useQuery('settings:audit-verify', () => api.auditVerify(), { persist: false })
// 🔴 THE ONLY HOOK HERE THAT DISCARDED THE FAILURE AT THE HOOK BOUNDARY, with a trailing `.data`.
// Every other hook hands back the whole `QueryResult`, so a tile CAN read `status`; this one made the
// error unreachable for any caller, however careful — no call-site fix was possible. The Diagnostics
// tile therefore rendered `Level: —` from `level ?? '—'` on a failed `GET /api/config/log-level`: a
// dash offered as the runtime's verbosity. It returns the full result now, like its thirty siblings.
const useLogLevel = () => useQuery('settings:log-level', () => api.logLevel(), { persist: true })
// The System card's one reading. Not persisted across a reload; within a session the cache paints
// the last visit's figure until the refetch lands, so the card marks it stale while it revalidates.
const useSystemReading = () => useQuery('settings:system-card', () => api.system(), { persist: false })
const useVoice = () => useQuery('settings:voice', async () => {
  const [active, stt, tts] = await Promise.all([
    api.modelsActive(),
    api.useCaseSettings('stt'),
    api.useCaseSettings('tts'),
  ])
  return { active, stt, tts }
}, { persist: true })
/** What a speech switch saves through: the use case's WHOLE settings file, over the revision this
 *  tile read it at. The Voice page, the Slack voice modal and the routing levers write the same
 *  file, so a stale copy is refused and the one change re-applied on top of what is stored. */
const useSpeechGuard = (useCase: 'stt' | 'tts') => useStaleWriteGuard<Record<string, unknown>>({
  read: () => api.useCaseSettings(useCase),
  write: (next, base) => api.saveUseCaseSettings(useCase, next, base),
  onSaved: () => invalidateKeys('settings:voice'),
  onDiscard: () => invalidateKeys('settings:voice'),
})
// 🔴 KEY POISONING, MEASURED ON THE JOURNEY. `#/settings/legibility` already refuses to show fabricated
// values — but this tile shares its key, so opening `#/settings` first primed `cache:settings:legibility`
// with `{}` and the panel read it as a success. Driven with `/api/config/personalclaw` at 500:
//
//   direct to the panel   cache=null   → "Couldn't load your settings" + Retry   ✅ its fix works
//   hub → the panel       cache="{}"   → **2 switches, no alert**                🔴 its fix was inert
//
// The tile can now fail, so it carries the failure line the other four tiles got in #1194.
const useLegibility = () => useQuery('settings:legibility', () =>
  api.personalclawConfig().then((c) => (c.legibility ?? {}) as Record<string, unknown>), { persist: true })
// Shares its key with `EvalsPanel`, so the hub tile and the panel are one read. NO `.catch` here
// either, for the reason the legibility key records below: this tile carries a live SWITCH, and a
// substituted `{}` would render its "off" position as saved state on a config that never loaded.
const useEvals = () => useQuery('settings:evals', () =>
  api.personalclawConfig().then((c) => (c.evals ?? {}) as Record<string, unknown>), { persist: true })
// The `.catch(() => null)` here resolved the fetcher, so `loading` (`d === undefined`) went false
// and the card rendered `{d && …}` = NOTHING: a blank health card, which on a health surface reads
// as "nothing to report". Let the rejection through and say we could not check.
const useDoctor = () => useQuery('settings:doctor', () => api.doctor(), { persist: false })
// Same shape as the doctor tile above, on a SAFETY control: the swallowed rejection resolved to
// `null`, so the card stopped "loading" and rendered nothing at all — no "Normal operation", no
// incident pill. On the one card that says whether unattended work is suspended, blank is not an
// answer. (`toolsSavings` below used to keep its catch on the grounds that "a missing SAVINGS
// number is genuinely no data" — true of a null the server SENDS, and not true of a rejection, which
// is why that one went too.)
const useIncident = () => useQuery('settings:incident', () => api.incident(), { persist: true })
// `persist: false` — this reports which network surfaces are reachable right now. A
// cached "no inbound access" surviving a restart is the one wrong answer that matters.
const useExternalAccess = () =>
  useQuery('settings:external-access', () => api.externalAccess(), { persist: false })
// A SEPARATE key from the panel's `settings:devices` (like `settings:durability-card`). Same
// correction as `settings:secrets-card` above: the split was justified by this one swallowing into
// `null` so the card could say "couldn't check" while the panel needed the raw error. Both read the
// error now — through one shared treatment rather than two — so the split is vestigial, not load-
// bearing. Left in place because merging keys is a change to the PANEL's rails, not this one's.
const useDevices = () => useQuery('settings:devices-card',
  () => api.devices(), { persist: true })
// Same split, and the same correction, as `devices` above: a SEPARATE key from the panel's
// `settings:sender-trust`, no longer because the two want different substitutes.
const useSenderTrust = () => useQuery('settings:sender-trust-card',
  () => api.channelTrust(), { persist: true })
// Same story: `#/settings/tool-output` reads the error now, and this tile shares its key.
const useProjectionRules = () => useQuery('settings:projection-rules', () => api.projectionRules(), { persist: true })
// 🔑 THIS ONE KEEPS ITS FALLBACK, AND IT IS THE EXCEPTION THAT PROVES THE RULE. Everything else on
// the hub was de-swallowed; this read is decorative — the Tool-output tile headlines the RULE count
// when there is no savings number, so an absent meter is a designed state rather than a gap. That is
// a deliberate prior decision with a rail of its own (`dashboard/healthUnknown.test.ts`: "not every
// swallowed read is a defect. A savings metric that cannot be computed has nothing to assert; a
// health card that cannot probe does"), and removing it here would also have been a NO-OP on screen:
// `savedTokens` derives from `savings?.…`, so a rejection and a null render identically. Overturning
// a reasoned decision for no visible gain is not a fix.
const useToolsSavings = () => useQuery('settings:tools-savings', () => api.toolsSavings().catch(() => null), { persist: true })
const useFeedbackProducers = () => useQuery('settings:feedback-producers', () => api.feedbackProducers(), { persist: false })
// 🔴 THE SAME KEY POISONING AS `settings:legibility`, ON THE APP'S MOST DANGEROUS SWITCH. This tile
// shares `settings:agent-defaults` with `AgentDefaultsPanel`, whose own 🔴 comment records that it
// REMOVED exactly this `.catch(() => ({}))` because *"a settings panel must not present FABRICATED
// values as saved state"*. The hub kept it, so on the real journey the panel's fix was inert: opening
// `#/settings` first primed the shared key with `{}`, the fetcher RESOLVED, and the panel's
// `if (!data && loadErr)` guard never fired — `data` was defined, just empty.
//
// What that fabricated `{}` claimed, on a config that never loaded:
//   · Approval mode read **"Ask each time"** from `?? 'interactive'` — while the stored default was
//     then `auto` (`loader.py`'s `AgentConfig.approval_mode`). The UI showed the SAFE mode and the
//     runtime ran the permissive one, so a user checked their setting, saw what they wanted, changed
//     nothing, and every tool call still executed unprompted.
//   · YOLO read **off** from `!!c.yolo`, on a switch whose whole job is auto-approve-everything.
//
// The block comment below states the rule this broke — *"match the PANEL exactly, or take a key of
// your own"* — and its compliance table never listed this key. It is listed now.
const useAgentDefaults = () => useQuery('settings:agent-defaults', async () => {
  const [cfg, agents] = await Promise.all([
    // NO `.catch` — byte-identical to `AgentDefaultsPanel`'s read, which is the whole point.
    api.personalclawConfig().then((c) => (c.agent ?? {}) as Record<string, unknown>),
    // This one KEEPS its fallback, spelled exactly as the panel spells it: `null`. Here the default
    // agent's NAME only decorates the tile, which renders '—' for `null` as for none. The panel seeds
    // its picker from the same value, where `''` claimed "no default" for a default nobody had read.
    api.agents().then((a) => a.default_agent).catch(() => null),
  ])
  return { cfg, defaultAgent: agents }
}, { persist: true })
// ── The four subpages that had no card at all (see the block comment at their widgets) ───────
//
// FIVE reads for four tiles, and the rule per read is "match the PANEL exactly, or take a key of
// your own" — never a third thing. Where a tile shares the panel's key its fetcher is BYTE-IDENTICAL,
// for the two reasons this file already records: the hub tile and the panel become one read, and —
// the sharper one — a DIFFERENT swallow here would prime the shared key with a substitute the panel
// then reads as a success, making its `LoadError` branch unreachable
// (`configReadNotFabricated.test.ts`, the legibility tile: `direct → the alert` but
// `hub → the panel → 2 switches, no alert`). Measured against the four panels, the split is:
//
//   settings:ambient             shared, no `.catch`   AmbientPanel's fetcher, verbatim
//   settings:packs               shared, no `.catch`   PacksPanel's config read, verbatim
//   settings:packs:installed     shared, WITH `.catch` PacksPanel's ledger read, verbatim — see below
//   settings:companion:discovery shared, no `.catch`   CompanionPanel's advertiser read, verbatim
//   settings:sources-card        SEPARATE key          the panel's is a composite — see below
//
// So the honesty claim is per-key, not a blanket "no `.catch`": three of the four shared keys carry
// no substitute and their tiles render a failure line instead, and the fourth copies the panel's own
// swallow rather than diverging from it.
//
// 🪤 AND THE RULE WAS STATED HERE WHILE A SIXTH SHARED KEY BROKE IT, unlisted, twenty lines above:
//
//   settings:agent-defaults      shared, WAS DIVERGENT  AgentDefaultsPanel's read + an extra `.catch`
//
// That is the discipline's own blind spot worth remembering — this table enumerates the keys ONE change
// introduced, so it reads like a registry of every shared key and is not one. `settings:agent-defaults`
// predates it, shares `AgentDefaultsPanel`'s key, and carried precisely the divergent swallow the
// paragraph above forbids, on the approval-mode and YOLO controls. Fixed at its hook; listed here so the
// next reader inherits a table that covers every shared key rather than four of six.
//
// ✅ DRIVEN, not just read. With `/api/config/personalclaw` held at 500 and the service worker
// blocked, on the hub→panel journey (the one that defeated legibility's own fix): all four tiles say
// "Couldn't load your … settings" — none shimmers forever, none shows a fabricated value — and
// `#/settings/ambient` and `#/settings/packs` then render `LoadError` with **0 editable controls**,
// so the shared keys are not poisoned. The companion tile is the one that still reports state at
// 500, correctly: it reads no config at all.
const useAmbient = () => useQuery('settings:ambient', () =>
  api.personalclawConfig().then((c) => (c.ambient ?? {}) as Record<string, unknown>), { persist: true })
// 🪤 A SEPARATE KEY FROM THE PANEL'S, deliberately — the `settings:devices-card` precedent, for the
// reason stated there: one key with two fetchers makes which SHAPE you get depend on which surface
// mounted first. `SourcesPanel`'s `settings:sources` is a COMPOSITE (`{ sources, scratchpadPath,
// knowledge }`, three config sections in one read, because the panel edits all three), and this tile
// needs only `sources.*`. Sharing the key would have this tile read `data.enabled` off an object
// that has `data.sources.enabled` — undefined, i.e. "Parked", on every hub visit that followed a
// panel visit. Same namespace, so the freshness policy is the one `lib/data/keys.ts` declares.
const useSourcesCfg = () => useQuery('settings:sources-card', () =>
  api.personalclawConfig().then((c) => (c.sources ?? {}) as Record<string, unknown>), { persist: true })
const usePacksCfg = () => useQuery('settings:packs', () =>
  api.personalclawConfig().then((c) => (c.packs ?? {}) as Record<string, unknown>), { persist: true })
// Shared with `WorkflowsPanel`/`LoopsPanel` on purpose — unlike the `sources` case above, both
// panels read exactly this shape (one config section, no composite), so one key means the card and
// the panel paint from one fetch instead of two.
const useWorkflowsCfg = () => useQuery('settings:workflows', () =>
  api.personalclawConfig().then((c) => (c.workflows ?? {}) as Record<string, unknown>), { persist: true })
const useLoopsCfg = () => useQuery('settings:loops', () =>
  api.personalclawConfig().then((c) => (c.loops ?? {}) as Record<string, unknown>), { persist: true })
// The installed ledger, byte-identical to `PacksPanel`'s read — which is what makes the key safe to
// share, and why this fetcher moved in the SAME commit the panel's did (#532). The note here used to
// say the swallow was the panel's fix to make, "not something to do from the hub in half"; that was
// the right reading of the constraint and this is the other half of it. A divergent fetcher primes
// `settings:packs:installed` with a different substitute, so leaving `.catch(() => [])` here would
// have made the panel's new error branch unreachable on every hub→panel journey — the panel would
// paint "No packs installed yet" off the hub's cached `[]` while its own read was never attempted.
const usePacksInstalled = () => useQuery('settings:packs:installed', () =>
  api.packsInstalled(), { persist: true })
// The LIVE advertiser, not the flag that requests it — `CompanionPanel`'s own key and fetcher. The
// two legitimately disagree (a loopback-only gateway advertises nothing by design), and a tile that
// showed only `discovery_enabled` would render that disagreement as success. This read is why the
// companion tile needs no config read at all: the record carries the instance name too.
const useCompanionDiscovery = () => useQuery('settings:companion:discovery', () => api.companionDiscovery())
// The same key Settings → Buddy reads, so the card and the panel share one read.
const useBuddyPolicy = () => useQuery('settings:buddy:policy', () => api.buddyPolicy())
// `RoutingPanel`'s Router section's key and fetcher, verbatim, for the Adaptive routing switch the
// Routing part of the Models & Providers card carries (#5897): one read for the card and the panel.
const useRoutingConfig = () => useQuery('settings:routing-config', () =>
  api.personalclawConfig().then((c) => (c.routing ?? {}) as Record<string, unknown>),
  { persist: true },
)
// `CompanionPanel`'s key and fetcher, verbatim, for the LAN discovery switch the Companion apps part
// of the Devices & Access card carries (#5897). The STORED flag, which is what the switch turns:
// the live advertiser (`useCompanionDiscovery`) is what the part reports, and the two can disagree.
const useCompanionCfg = () => useQuery('settings:companion', () =>
  api.personalclawConfig().then((c) => ({
    companion: (c.companion ?? {}) as Record<string, unknown>,
    browse: (c.browse ?? {}) as Record<string, unknown>,
  })),
  { persist: true },
)

/** Run an async mutation, then invalidate the widget's cache key(s) so its data re-reads the new
 *  value — so a REJECTED write reconciles: the control snaps back to the server's answer.
 *
 *  That reconcile was already right, and it was also the whole story, which is the defect this
 *  replaces: the toggle flipped back on its own with nothing said, which reads as a glitchy UI
 *  rather than as a write the server refused. Reconciling is not the same as reporting. The
 *  server's own message carries the reason (it usually names the field), so no per-tile copy is
 *  invented here — the same funnel every other failed action in the app uses.
 *
 *  `fn` resolving the literal `false` means NOTHING CHANGED and nothing is left to say — a consent
 *  the user declined, or a write whose own writer already reported its refusal (the YOLO switch,
 *  whose control renders the fetched value and so never moved). There is nothing to reconcile, so
 *  there is no re-read: a cancelled dialog sends no request at all. Every other outcome, a
 *  rejection included, re-reads. */
async function mutate(fn: () => Promise<unknown>, ...affects: CacheKeySpec[]) {
  try {
    if ((await fn()) === false) return
  } catch (e) {
    notify(`Couldn't save that change: ${String((e as Error)?.message || e)}`, 'error')
  }
  // Runs on both paths on purpose: after a failure the re-read is what makes the control honest.
  //
  // `invalidateSpecs` is the one data layer's entry point, so the busted keys reach every
  // MOUNTED reader — not just the widget that saved. Before the layer existed each tile called
  // its own `refresh()` beside its bust, so a second surface reading the same config kept
  // painting the pre-save value until its own next mount.
  invalidateSpecs(affects)
}

/** The Updates tile's pill tone per verdict. Tone is the second channel, never the only one — the
 *  label carries the state in words (WCAG 1.4.1). `warn` is kept for the state the user caused and
 *  can fix in place (a pin naming no release); a check that could not run or is switched off is not
 *  a fault in the install, so it stays neutral. */
const UPDATE_PILL_TONE: Record<UpdateVerdict, 'ok' | 'warn' | 'muted' | 'primary'> = {
  available: 'primary',
  pin_miss: 'warn',
  pin_older: 'warn',
  checks_off: 'muted',
  up_to_date: 'ok',
  not_checked: 'muted',
}

// ─────────────────────────────────────────────────────────────────────────────
// The widgets (working backward from each subpage's most critical info)
// ─────────────────────────────────────────────────────────────────────────────
export const SETTINGS_WIDGETS: SettingsWidget[] = [
  // ── General ──────────────────────────────────────────────────────────────
  {
    id: 'account', label: 'Account', icon: User,
    description: 'Your name and onboarding.',
    useSearchText() { const { name } = useIdentity(); return `account name ${name ?? ''}` },
    render(query, go) {
      const { name } = useIdentity()
      return (
        <BentoCard icon={User} title="Account" query={query} onClick={() => go('account')}>
          <div className="truncate text-on-surface text-[1.0625rem]" style={fvs(550)}>{name || 'PersonalClaw'}</div>
          <div data-type="caption" className="text-on-surface-low">Display name &amp; onboarding</div>
        </BentoCard>
      )
    },
  },
  {
    id: 'design', label: 'Design', icon: Palette,
    description: 'Theme, accent, typography, and surface tokens.',
    useSearchText() { const { activeScheme, allSchemes } = useAppearance(); const { preference } = useMode(); const sc = allSchemes.find((s) => s.id === activeScheme); return `design theme appearance color accent typography scheme ${sc?.label ?? activeScheme} ${preference} mode` },
    render(query, go) {
      const { activeScheme, allSchemes } = useAppearance()
      const { preference, mode, setPreference } = useMode()
      const dark = mode === 'dark'
      const scheme = allSchemes.find((s) => s.id === activeScheme)
      // A few representative token colors from the active scheme for the swatch.
      const tokens = ['--color-primary', '--color-secondary', '--color-surface-high']
      const dots = scheme ? tokens.map((t) => scheme.colors[t]?.[dark ? 'dark' : 'light']).filter(Boolean) as string[] : []
      const label = scheme?.label || activeScheme
      return (
        <BentoCard icon={Palette} title="Design" query={query} onClick={() => go('design')}>
          <div className="flex items-center gap-2">
            <div className="flex -space-x-1">
              {(dots.length ? dots : [scheme?.swatch[dark ? 'dark' : 'light'] || '#ff6b5b']).map((c, i) => (
                <span key={i} className="size-4 rounded-full border border-outline-variant/40" style={{ background: c }} />
              ))}
            </div>
            <span data-type="body-s" className="truncate text-on-surface">{query ? <Highlight text={label} query={query} /> : label}</span>
          </div>
          {/* Mode is an inline choice; full theme/token editing lives in the subpage. */}
          <div className="mt-2.5 flex items-center justify-between gap-2">
            <span data-type="caption" className="text-on-surface-low">Mode</span>
            <SegToggle value={preference} onPick={(p) => setPreference(p)} ariaLabel="Mode"
              options={[{ key: 'light', label: 'Light' }, { key: 'dark', label: 'Dark' }, { key: 'auto', label: 'Auto' }]} />
          </div>
        </BentoCard>
      )
    },
  },
  {
    id: 'chat', label: 'Chat', icon: MessageSquare,
    description: 'Message behavior, history, and session preferences.',
    // `agent routing … muted unmute` is in here on purpose: the panel's Agent-routing section is the
    // ONLY place a muted agent can be un-muted from the whole list, and a user hunting for it has no
    // reason to guess "Chat" — the state was created by an ✕ in a chat, not by a chat setting.
    useSearchText() { const { data } = useDashCfg(); const c = data; return `chat message session restore history send enter timestamps agent routing suggestions specialist dismiss cooldown muted unmute re-enable ${c ? `restore ${c.restore_sessions} send-on-enter ${c.send_on_enter} timestamps ${c.show_timestamps} inline widget density ${c.widget_density}` : ''}` },
    render(query, go) {
      const { data: c, refresh, stale: cStale, status: cStatus, error: cErr } = useDashCfg()
      // This card is the SECOND writer of these prefs (the Chat settings panel is the other), so it
      // owes the same reader busts, and there are TWO of them: chat reads the timestamp preference
      // under its own persisted key, and the composer reads the Enter binding under another.
      // Refreshing only this card's copy would leave the transcript — or the keyboard — on the value
      // you just changed.
      const save = (patch: Record<string, unknown>) => mutate(
        () => api.saveDashboardConfig(patch).then(refresh),
        'settings:dashboard-config', 'chat:show-timestamps', 'chat:send-on-enter',
      )
      return (
        <BentoCard icon={MessageSquare} title="Chat" query={query} onClick={() => go('chat')} loading={c === undefined} rows={4} stale={cStale} failed={cStatus === 'error'} error={cErr} onRetry={refresh}>
          {c && <KVList query={query} rows={[
            { k: 'Restore sessions', control: true, v: <Switch on={c.restore_sessions} label="Restore sessions" onToggle={(v) => save({ restore_sessions: v })} /> },
            { k: 'Send on Enter', control: true, v: <Switch on={c.send_on_enter} label="Send on Enter" onToggle={(v) => save({ send_on_enter: v })} /> },
            { k: 'Timestamps', control: true, v: <Switch on={c.show_timestamps} label="Timestamps" onToggle={(v) => save({ show_timestamps: v })} /> },
            // Widget density is the Chat page's, by its own label there (#5897): the card keeps the
            // three switches people flip, and how readily the agent reaches for inline widgets is
            // set once and rarely.
          ]} />}
        </BentoCard>
      )
    },
  },
  // ── AI & Models ──────────────────────────────────────────────────────────
  {
    id: 'providers', label: 'Providers', icon: Plug,
    description: 'Model backends and capability providers; credentials and runtimes.',
    useSearchText() {
      const { data: provs } = useProviders(); const { data: rt } = useRuntimes()
      const enabled = (provs ?? []).filter((p) => p.enabled).map((p) => p.name).join(' ')
      const runtimes = (rt ?? []).map((r) => r.name.replace(/^acp:/, '')).join(' ')
      return `providers backends credentials runtimes enabled ${enabled} ${runtimes}`
    },
    render(query, go) {
      const { data: provs, stale: provsStale, status: provsStatus, error: provsErr, refresh: provsRefresh } = useProviders(); const { data: rt } = useRuntimes()
      const enabled = (provs ?? []).filter((p) => p.enabled)
      const ready = (rt ?? []).filter((r) => r.ready).length
      return (
        <BentoCard icon={Plug} title="Providers" query={query} onClick={() => go('providers')} loading={provs === undefined} stale={provsStale} failed={provsStatus === 'error'} error={provsErr} onRetry={provsRefresh}>
          <div className="flex items-start justify-between gap-3">
            <BigStat value={enabled.length} caption="enabled" />
            {rt && <BigStat value={`${ready}/${rt.length}`} caption="runtimes ready" tone={ready ? 'var(--color-ok)' : undefined} />}
          </div>
          {rt && rt.length > 0 && (
            <div className="mt-2.5">
              <ChipRow query={query} chips={rt.map((r) => ({ label: r.name.replace(/^acp:/, ''), tone: r.ready ? 'ok' : 'warn' }))} />
            </div>
          )}
        </BentoCard>
      )
    },
  },
  {
    id: 'models', label: 'Models', icon: Cpu,
    description: 'Which model serves each use case (chat, embeddings, voice).',
    useSearchText() {
      const { data: a } = useModelsActive()
      const parts = ['chat', 'embedding', 'stt', 'tts'].map((uc) => `${uc} ${(a?.[uc] ?? []).map(modelIdOf).join(' ')}`)
      return `models bindings use case ${parts.join(' ')}`
    },
    render(query, go) {
      const { data: active, stale: activeStale, status: activeStatus, error: activeErr, refresh: activeRefresh } = useModelsActive()
      const CORE = [['chat', 'Chat'], ['embedding', 'Embed'], ['stt', 'STT'], ['tts', 'TTS']] as const
      /* All-unbound gets WORDS, not a column of dashes. Every sibling tile on this
         bento speaks a sentence for its empty state (Routing, Web Search, Prompts…),
         and on a never-configured instance this is the tile that matters most — four
         mute '—' rows say nothing about what belongs here or how to get it. A single
         unbound row beside bound ones keeps the '—' (label carries the meaning there,
         same contrast rule as the 'Default agent' dash below). Wording echoes the
         DegradedChip's 'Set up a model' invitation so chrome and tile agree. */
      const anyBound = active !== undefined && active !== null && CORE.some(([uc]) => (active[uc] ?? []).length > 0)
      return (
        <BentoCard icon={Cpu} title="Models" query={query} onClick={() => go('models')} loading={active === undefined} stale={activeStale} failed={activeStatus === 'error'} error={activeErr} onRetry={activeRefresh}>
          {active && (anyBound ? <KVList query={query} rows={CORE.map(([uc, label]) => {
            const bound = (active[uc] ?? [])[0]
            return { k: label, mono: true, vText: bound ? modelIdOf(bound) : '—', v: bound
              ? <span className="inline-flex items-center gap-1"><CheckCircle2 size={11} className="shrink-0 text-ok" /> <span className="truncate">{modelIdOf(bound)}</span></span>
              : <span className="text-on-surface-low">—</span> }
          })} /> : <div data-type="body-s" className="text-on-surface-low">No models bound yet. Set up a model provider and the bindings for chat, embeddings, and voice appear here.</div>)}
        </BentoCard>
      )
    },
  },
  {
    id: 'routing', label: 'Routing & Efficiency', icon: Route,
    description: 'Per-model efficiency for each kind of request — success, latency, cost — and which models are on the Pareto frontier. Observation only.',
    useSearchText() {
      const { data } = useRoutingTelemetry()
      const frontier = (data ?? []).filter((r) => r.on_frontier).length
      return `routing efficiency telemetry pareto frontier model latency cost success p50 p95 ${data ? `${data.length} models ${frontier} frontier` : ''}`
    },
    render(query, go) {
      const { data, stale: isStalePaint, status, error, refresh } = useRoutingTelemetry()
      const { data: router } = useRoutingConfig()
      const frontier = (data ?? []).filter((r) => r.on_frontier).length
      return (
        <BentoCard icon={Route} title="Routing & Efficiency" query={query} onClick={() => go('routing')} loading={data === undefined} stale={isStalePaint} failed={status === 'error'} error={error} onRetry={refresh}>
          {data === null || (data && data.length === 0)
            // Three lines at most: on the overview this sits beside Models in one row, and its whole
            // sentence is on the Routing section a click away (#5897).
            ? <div data-type="body-s" className="line-clamp-3 text-on-surface-low">Per-model success, latency, and cost land here as models answer the calls PersonalClaw makes on its own — every call on reasoning, background, loops and orchestration, and automation’s calls on any other axis — showing which is most efficient.</div>
            : data && <><BigStat value={data.length} caption={data.length === 1 ? 'model measured' : 'models measured'} />
                <div data-type="body-s" className="mt-1 inline-flex items-center gap-1 text-on-surface-low">
                  <Trophy size={11} className="text-ok" /> {frontier} on the frontier
                </div></>}
          {/* The router's master switch, by the Routing page's label, writing the key it writes. Shown
              once the router's own settings are read: a guessed position is never offered. */}
          {router && <div className="mt-2"><KVList query={query} rows={[
            { k: 'Adaptive routing', control: true, v: <Switch on={!!router.enabled} label="Adaptive routing"
              onToggle={(v) => mutate(() => api.patchConfig('routing.enabled', v), 'settings:routing-config')} /> },
          ]} /></div>}
        </BentoCard>
      )
    },
  },
  {
    id: 'search', label: 'Search', icon: Search,
    description: 'Which search provider serves each web search use case.',
    useSearchText() {
      const { data } = useSearchEntity()
      const provs = (data?.providers ?? []).map((p) => p.name).join(' ')
      const binds = Object.entries(data?.active ?? {}).map(([uc, names]) => `${uc} ${(names ?? []).join(' ')}`).join(' ')
      return `search web provider use case duckduckgo tavily searxng exa perplexity brave ${provs} ${binds}`
    },
    render(query, go) {
      const { data, stale: isStalePaint, status, error, refresh } = useSearchEntity()
      const USE_CASES = [['search-general', 'General'], ['search-news', 'News'], ['fetch-article', 'Fetch']] as const
      const active = data?.active
      const registered = new Set((data?.providers ?? []).map((p) => p.name))
      return (
        <BentoCard icon={Search} title="Search" query={query} onClick={() => go('search')} loading={data === undefined} stale={isStalePaint} failed={status === 'error'} error={error} onRetry={refresh}>
          {/* 🔴 THIS USED TO PROMISE A SEARCH THAT DID NOT EXIST. With no provider it read "DuckDuckGo
              (keyless) is the default; add a provider in Providers to upgrade" — fixed text, shown
              exactly when nothing could search: core names no vendor, so with no provider app
              installed `resolve_search_provider_for_use_case` returns None and there is no default at
              all. And the remedy pointed at the wrong page: search providers are apps from the Store.
              Three real states now, each read from the server — no provider, a provider but no tool
              to call it (#278's trap), or the bindings, with a binding whose provider is gone said as
              such rather than ticked. */}
          {data && (data.providers.length === 0
            ? <><StatusPill query={query} label="No search provider" tone="muted" />
                <div data-type="caption" className="mt-1.5 text-on-surface-low">The agent can’t search the web until you install a search provider app from the Store.</div></>
            : !hasSearchTool(data.tools)
              ? <><StatusPill query={query} label="No search tool" tone="warn" />
                  <div data-type="caption" className="mt-1.5 text-on-surface-low">A chat turn can’t search until the {SEARCH_TOOL_APP.label} app is installed from the Store — it ships the {SEARCH_TOOL} tool.</div></>
              : <KVList query={query} rows={USE_CASES.map(([uc, label]) => {
                  const bound = (active?.[uc] ?? [])[0]
                  // A binding outlives its provider (uninstalling the app leaves it stored), and the
                  // resolver skips it — the panel's picker marks it `not installed`, and so does this.
                  const gone = bound !== undefined && !registered.has(bound)
                  return { k: label, mono: false, vText: !bound ? 'falls back' : gone ? `${bound} not installed` : bound, v: !bound
                    ? <span className="text-on-surface-low">— falls back</span>
                    : gone
                      ? <span className="truncate text-on-surface-low">{bound} — not installed</span>
                      : <span className="inline-flex items-center gap-1"><CheckCircle2 size={11} className="shrink-0 text-ok" /> <span className="truncate">{bound}</span></span> }
                })} />)}
        </BentoCard>
      )
    },
  },
  {
    id: 'prompts', label: 'Prompts', icon: FileText,
    description: 'Which system prompt serves each context.',
    useSearchText() {
      const { data: b } = usePromptBindings()
      const names = (b?.bindings ?? []).map((x) => `${x.use_case} ${x.ref || x.effective_ref || 'default'}`).join(' ')
      return `prompts system prompt context binding ${names}`
    },
    render(query, go) {
      const { data: b, stale: bStale, status: bStatus, error: bErr, refresh: bRefresh } = usePromptBindings()
      const rows = (b?.bindings ?? []).slice(0, 4).map((x) => {
        const name = (x.ref || x.effective_ref || 'Default').replace(/\.md$/, '')
        return { k: x.use_case.replace(/_/g, ' '), v: name, vText: name, mono: false }
      })
      return (
        <BentoCard icon={FileText} title="Prompts" query={query} onClick={() => go('prompts')} loading={b === undefined} stale={bStale} failed={bStatus === 'error'} error={bErr} onRetry={bRefresh}>
          {b && (rows.length ? <KVList query={query} rows={rows} /> : <div data-type="body-s" className="text-on-surface-low">All contexts use the default prompt.</div>)}
        </BentoCard>
      )
    },
  },
  {
    id: 'evals', label: 'Evaluations', icon: FlaskConical,
    description: 'Paired A/B studies over prompt templates, retrieval and judge benchmarks, and monthly ablations — the substrate that says whether a change actually helped.',
    // 🔑 THE HUB IS THE ONLY NAVIGATION. `#/settings` renders `SETTINGS_WIDGETS` and nothing else
    // (`SettingsHome` has no second list), so a subpage without a widget here is reachable only by
    // typing its URL — and invisible to the settings search, which reads `label`/`description`/
    // `useSearchText`. That is why "Evaluations" is spelled out in the search text alongside the
    // "evals" the config key uses: a user searching for either word must find this.
    useSearchText() {
      const { data: e } = useEvals()
      // The benchmark ref is included as its SAVED VALUE, not just as the words "benchmark model":
      // a user who bound `LocalOllama:gemma4:12b` and later wonders where that name is configured
      // will search for the provider, and this tile is the only place that answers.
      const on = e ? `${e.enabled ? 'on enabled' : 'off disabled'} k ${e.study_default_k} budget ${e.default_budget_usd} agreement ${e.judge_agreement_floor} ablation every ${e.ablation_cadence_days} days ${e.benchmark_model_ref || 'default chat model fallback'}` : ''
      return `evals evaluations eval substrate study studies a/b ab test template judge benchmark retrieval benchmark ablation bake-off budget agreement floor benchmark model provider binding gate ${on}`
    },
    render(query, go) {
      const { data: e, error: evalErr, refresh, stale: eStale, status: eStatus } = useEvals()
      const save = (value: boolean) => mutate(
        () => api.patchConfig('evals.enabled', value).then(refresh), 'settings:evals',
      )
      return (
        <BentoCard icon={FlaskConical} title="Evaluations" query={query} onClick={() => go('evals')} loading={e === undefined} stale={eStale} failed={eStatus === 'error'} error={evalErr} onRetry={refresh}>
          {e && <><KVList query={query} rows={[
            { k: 'Evals enabled', control: true, v: <Switch on={!!e.enabled} label="Evals enabled" onToggle={save} /> },
          ]} />
            {/* Off is the default and the interesting state: it is why `#/learning`'s four eval
                panels are empty, so the tile says where the results would appear rather than
                repeating the switch's own label back at the reader. */}
            <div data-type="caption" className="mt-1.5 text-on-surface-low">
              {e.enabled
                ? `k=${Number(e.study_default_k) || 5} per arm · ablation every ${Number(e.ablation_cadence_days) || 30} days`
                : 'Off — the four eval panels on Learning stay empty'}
            </div></>}
        </BentoCard>
      )
    },
  },
  {
    id: 'agent', label: 'Agent defaults', icon: Bot,
    description: 'Default agent, approval mode, and execution settings.',
    useSearchText() { const { data } = useAgentDefaults(); const c = data?.cfg ?? {}; return `agent defaults default agent approval sandbox subagents ${data?.defaultAgent ?? ''} ${String(c.approval_mode ?? '')} ${c.yolo ? 'yolo' : ''}` },
    render(query, go) {
      const { data, error: agentErr, refresh, stale: isStalePaint, status } = useAgentDefaults()
      const c = (data?.cfg ?? {}) as Record<string, unknown>
      // 🪤 The DEFAULT, whatever it is. This is now unreachable on a failed read — the fetcher rejects,
      // so `data` is undefined and the rows below never render — but the value it substitutes still has
      // to be TRUE if the key is ever absent from a successful read. The stored default is
      // `interactive` (`loader.py`'s `AgentConfig.approval_mode`, the first of `APPROVAL_MODES`); it
      // was `auto`, and a guess that differs from the default in either direction is a readout the
      // config does not back, because this string governs only the READOUT.
      const approval = String(c.approval_mode ?? 'interactive')
      const setCfg = (key: string, value: unknown) => mutate(
        () => api.patchConfig(`agent.${key}`, value).then(refresh), 'settings:agent-defaults',
      )
      // 🔴 THE YOLO SWITCH USED `setCfg('yolo', v)` — and so turned on auto-approve-everything in ONE
      // click: `PATCH agent.yolo true` ~41 ms later, persisted, no dialog, while the panel one click
      // away asked first. It goes through the one writer the panel uses now, which asks before ON,
      // sends the consent the server requires, and reports a refused write itself. `false` means
      // nothing changed (declined, or refused and already reported), which `mutate` reads as
      // "nothing to reconcile": no PATCH on a cancel, and no re-read either — this switch renders
      // the fetched value, so it never moved.
      const setYolo = (next: boolean) => mutate(async () => {
        if (!(await setAgentYolo(next))) return false
        refresh()
      }, 'settings:agent-defaults')
      return (
        // `!agentErr` so a failed read stops pretending to load — the treatment the legibility tile and
        // the other four already carry. Without it the card spins forever on a read that has finished.
        <BentoCard icon={Bot} title="Agent defaults" query={query} onClick={() => go('agent')} loading={data === undefined} rows={3} stale={isStalePaint} failed={status === 'error'} error={agentErr} onRetry={refresh}>
          {data && <KVList query={query} rows={[
            { k: 'Default agent', v: data.defaultAgent || '—', vText: data.defaultAgent || '—' },
            { k: 'Approval mode', control: true, v: <InlineSelect value={approval} ariaLabel="Approval mode" onPick={(v) => setCfg('approval_mode', v)}
              options={APPROVAL_MODES.map((m) => ({ value: m.key, label: m.label }))} /> },
            { k: 'YOLO auto-approve all', control: true, v: <Switch on={!!c.yolo} label="YOLO auto-approve all" onToggle={setYolo} /> },
          ]} />}
        </BentoCard>
      )
    },
  },
  {
    id: 'voice', label: 'Speech & Transcription', icon: AudioLines,
    description: 'Speech-to-text, text-to-speech, and the vocabulary that biases all transcription.',
    useSearchText() { const { data } = useVoice(); const stt = !!data?.stt?.value.enabled; const tts = !!data?.tts?.value.enabled; return `voice speech text stt tts streaming speaking speed transcription vocabulary lexicon corrections terms ${stt ? 'stt on' : 'stt off'} ${tts ? 'tts on' : 'tts off'}` },
    render(query, go) {
      const { data, refresh, stale: isStalePaint, status, error } = useVoice()
      const guards = { stt: useSpeechGuard('stt'), tts: useSpeechGuard('tts') }
      // Enabling needs a bound model (same gate as the subpage). Without one, the
      // toggle is disabled and the card nudges the user into Speech & Transcription → Models.
      // The switch renders the READ value, so a refused save leaves nothing to re-read: the
      // notice below holds the change, and the guard re-reads once it lands or is dropped.
      const toggle = (uc: 'stt' | 'tts', doc: Revisioned<Record<string, unknown>>, next: boolean) => mutate(async () => {
        const mine = { ...doc.value, enabled: next }
        await guards[uc].save(doc, mine, rebaseRecord(doc.value, mine))
      })
      const sttBound = !!(data?.active?.['stt'] ?? [])[0]
      const ttsBound = !!(data?.active?.['tts'] ?? [])[0]
      return (
        <BentoCard icon={AudioLines} title="Speech & Transcription" query={query} onClick={() => go('voice')} loading={data === undefined} rows={2} stale={isStalePaint} failed={status === 'error'} error={error} onRetry={refresh}>
          {/* 🔴 THE COMMENT ABOVE PROMISED A NUDGE THE MARKUP NEVER RENDERED. With no bound model these
              two rows showed a DISABLED switch and nothing else — `Switch` takes no reason prop, so a
              user (and a screen reader) got "Speech-to-text, dimmed" with no way to learn that a model
              has to be bound first. A dead control is worse than no control, so where nothing is bound
              the row says so instead; the card itself already navigates to Speech & Transcription, which
              is the nudge that was described. */}
          {data && <KVList rows={[
            { k: 'Speech-to-text', control: true, vText: sttBound ? undefined : 'No model bound',
              v: sttBound
                ? <Switch on={!!data.stt.value.enabled} label="Speech-to-text" onToggle={(v) => toggle('stt', data.stt, v)}
                    disabled={guards.stt.conflict !== null} disabledReason={HELD_CHANGE_REASON} />
                : <span className="text-on-surface-low">No model bound</span> },
            { k: 'Text-to-speech', control: true, vText: ttsBound ? undefined : 'No model bound',
              v: ttsBound
                ? <Switch on={!!data.tts.value.enabled} label="Text-to-speech" onToggle={(v) => toggle('tts', data.tts, v)}
                    disabled={guards.tts.conflict !== null} disabledReason={HELD_CHANGE_REASON} />
                : <span className="text-on-surface-low">No model bound</span> },
            // The page offers it once text-to-speech is on and bound, and so does the card: the same
            // switch over the same settings file, through the same stale-write guard (#5897).
            ...(ttsBound && data.tts.value.enabled ? [{ k: 'Speak replies aloud', control: true,
              v: <Switch on={!!data.tts.value.auto_speak} label="Speak replies aloud"
                onToggle={(v) => mutate(async () => {
                  const mine = { ...data.tts.value, auto_speak: v }
                  await guards.tts.save(data.tts, mine, rebaseRecord(data.tts.value, mine))
                })}
                disabled={guards.tts.conflict !== null} disabledReason={HELD_CHANGE_REASON} /> }] : []),
          ]} />}
          {/* A refused save's notice sits in the card's click-through layer like the switches do:
              pointer events back on, and a click on it kept from reaching the nav overlay. */}
          {(guards.stt.conflict || guards.tts.conflict) && (
            <div className="pointer-events-auto" onClick={(e) => e.stopPropagation()}>
              <StaleWriteNotice guard={guards.stt} what="Your speech-to-text settings" className="mt-s" />
              <StaleWriteNotice guard={guards.tts} what="Your text-to-speech settings" className="mt-s" />
            </div>
          )}
        </BentoCard>
      )
    },
  },
  // ── Workspace ──────────────────────────────────────────────────────────────
  {
    id: 'inbox', label: 'Inbox', icon: Inbox,
    description: 'Retention policy and automatic cleanup.',
    useSearchText() { return 'inbox retention auto cleanup' },
    render(query, go) {
      // Alert keywords moved to the notification rules matrix, so this card
      // now surfaces what the inbox itself still owns: how long items are kept.
      const { data: s, error: inboxErr, stale: inboxStale, refresh, status: sStatus } = useInbox()
      return (
        <BentoCard icon={Inbox} title="Inbox" query={query} onClick={() => go('inbox')} loading={s === undefined} stale={inboxStale} rows={2} failed={sStatus === 'error'} error={inboxErr} onRetry={refresh}>
          {/* A tile that shimmers forever is the same lie in miniature — say it failed instead. */}
          {s && <>
            <div className="flex items-baseline gap-1.5">
              <BigStat value={s.retention_days} caption="day retention" />
            </div>
            {/* Said, not switched: this is the Inbox part of the Notifications & Inbox card (#5897),
                whose three controls are Notifications'. Cleanup is set on the page. */}
            <div data-type="caption" className="mt-1.5 text-on-surface-low">
              {s.auto_cleanup_enabled ? 'Older items are cleaned up automatically' : 'Old items are kept'}
            </div>
          </>}
        </BentoCard>
      )
    },
  },
  {
    id: 'notifications', label: 'Notifications', icon: Bell,
    description: 'Mute, quiet hours, and severity filtering.',
    useSearchText() { const { data: s } = useNotif(); return `notifications quiet hours severity mute ${s ? `${s.min_severity} ${s.mute_all ? 'muted' : ''} ${s.quiet_hours_enabled ? 'quiet hours' : ''}` : ''}` },
    render(query, go) {
      const { data: s, refresh, stale: sStale, status: sStatus, error: sErr } = useNotif()
      const save = (patch: Record<string, unknown>) => mutate(
        () => api.saveNotificationSettings(patch).then(refresh), 'settings:notification-settings',
      )
      return (
        <BentoCard icon={Bell} title="Notifications" query={query} onClick={() => go('notifications')} loading={s === undefined} rows={3} stale={sStale} failed={sStatus === 'error'} error={sErr} onRetry={refresh}>
          {/* The page's own two switches by the page's own names (#5897), so a card and its page say
              one thing one way: "Mute all" where this read "Delivery" over the inverse of the same
              flag, and quiet hours as a switch, with its window beside it once it is on. */}
          {s && <KVList query={query} rows={[
            { k: 'Mute all notifications', control: true, v: <Switch on={!!s.mute_all} label="Mute all notifications" onToggle={(v) => save({ mute_all: v })} /> },
            { k: 'Quiet hours', control: true, vText: s.quiet_hours_enabled ? `${s.quiet_hours_start}-${s.quiet_hours_end}` : undefined,
              v: <span className="inline-flex items-center gap-2">
                {s.quiet_hours_enabled && <span className="tabular-nums text-on-surface-low">{s.quiet_hours_start}–{s.quiet_hours_end}</span>}
                <Switch on={!!s.quiet_hours_enabled} label="Quiet hours" onToggle={(v) => save({ quiet_hours_enabled: v })} />
              </span> },
            { k: 'Minimum severity', control: true, v: <SegToggle value={s.min_severity} onPick={(v) => save({ min_severity: v })} ariaLabel="Minimum severity"
              options={[{ key: 'info', label: 'All' }, { key: 'warning', label: 'Warnings and up' }, { key: 'error', label: 'Errors only' }]} /> },
          ]} />}
        </BentoCard>
      )
    },
  },
  {
    id: 'apps', label: 'Apps', icon: Blocks,
    description: 'Settings contributed by installed (non-provider) apps.',
    useSearchText() {
      const { data } = useApps()
      const nonProvider = (data ?? []).filter((a) => !a.isProvider)
      return `apps installed extensions settings configure ${nonProvider.map((a) => a.displayName).join(' ')}`
    },
    render(query, go) {
      const { data, error: appsErr, stale: isStalePaint, status, refresh } = useApps()
      const nonProvider = (data ?? []).filter((a) => !a.isProvider)
      const configurable = nonProvider.filter((a) => a.hasConfig).length
      return (
        <BentoCard icon={Blocks} title="Apps" query={query} onClick={() => go('apps')} loading={data === undefined} stale={isStalePaint} failed={status === 'error'} error={appsErr} onRetry={refresh}>
          {/* Same shape as the Inbox tile: a tile that shimmers forever is the same lie in miniature. */}
          {data && <>
            {/* #615: the stat names exactly what it counts, like every sibling tile.
                Counting non-provider apps under the caption "installed apps" read as
                "0 installed apps" on an instance with 33 — provider apps configure
                under Settings › Providers (the panel this opens says so), so the
                honest subject here is the apps that expose settings IN this panel,
                with the installed total as context so 0 can't read as "no apps". */}
            <BigStat value={configurable} caption={configurable === 1 ? 'app with settings' : 'apps with settings'} />
            <div data-type="caption" className="mt-1.5 text-on-surface-low">
              {data.length > 0 ? `of ${data.length} installed` : 'Nothing installed yet — browse the Store'}
            </div>
          </>}
        </BentoCard>
      )
    },
  },
  // ── The four subpages the hub never had a card for ────────────────────────────────────────
  //
  // 🔑 THE HUB IS THE ONLY NAVIGATION. `SettingsHome` renders `SETTINGS_WIDGETS` and holds no
  // second list, so a `SUBPAGES` entry with no widget here is reachable only by TYPING ITS URL —
  // and invisible to the settings search, whose haystack is `${label} ${description} ${text}`
  // (`SettingsHome.tsx`'s `Cell`), all three of which live on the widget. Measured on this tree:
  // `ambient`, `companion`, `sources` and `packs` were four such entries, and a code grep for
  // `'settings/(ambient|companion|sources|packs)'` across all of `web` returned ZERO hits — every
  // textual match was prose inside a comment or a test header. So no other surface deep-linked
  // them either. `settingsHubCoverage.test.ts` is the rail that keeps the count at zero.
  //
  // 🔑 EVERY TITLE AND DESCRIPTION BELOW IS THE PANEL'S OWN `PanelHeader`, VERBATIM — its
  // `title`, and its `hint` up to the first sentence break. Checked byte-for-byte against all
  // four panels. Writing fresh copy for a card would mean two answers to "what is this page", and
  // the one on the card is the one a user reads FIRST.
  //
  // The BODY lines are borrowed too, but not all of them are verbatim, and the difference is
  // worth stating rather than glossing:
  //   · sources, off   — verbatim from the panel's own toggle hint ("Off parks the loop; sources
  //                      you add are not fetched until you turn it back on"), including its word
  //                      "Parked" for the pill, which says more than "Off": the loop is stopped,
  //                      the sources you added are still there.
  //   · ambient        — the three row labels are the panel's `ToggleRow label`s verbatim.
  //   · companion      — `discovery.detail` is the BACKEND's sentence, the same string the panel's
  //                      Status row shows as its hint. Not our prose at all.
  //   · packs          — RECOMBINED from the panel's two sentences ("Let the zero-LLM scanner
  //                      propose matching packs for a project" + "it never installs anything on
  //                      its own"), because neither alone fits one line. Recombined, not invented:
  //                      it asserts nothing the panel does not.
  // The rule the whole block obeys is the same either way — the hub may not promise a capability
  // the panel does not have.
  //
  // 🪤 AND NONE OF THE FOUR CARRIES A LIVE SWITCH, unlike Inbox/Notifications/Legibility. Not an
  // omission: each of these master toggles spends something the card cannot explain — LAN
  // discovery ANNOUNCES this gateway on your network, watched sources starts FETCHING third-party
  // URLs on a schedule, fingerprinting SCANS your project directories, and the composable home
  // decides what the DASHBOARD composes. A one-click flip on a hub tile, with the consent
  // sentence one navigation away, is the wrong trade for all four. They report state and open the
  // page that explains it — the `Documents`/`Diagnostics` shape, which is also a shipped one.
  {
    id: 'packs', label: 'Packs', icon: Package,
    description: 'Importable capability bundles — skills, templates, agents and connector declarations one user can hand to another.',
    // Beside Apps because they are the two INSTALL surfaces: an app is a running extension, a pack
    // is a bundle you import. A user looking for either looks in one place.
    useSearchText() {
      const { data: p } = usePacksCfg()
      const { data: installed } = usePacksInstalled()
      const names = (installed ?? []).map((x) => x.name).join(' ')
      return `packs pack capability bundles skills templates agents connectors connector declarations import export fingerprint fingerprinting project scan propose catalog installed setup interview ${p ? (p.fingerprint_enabled ? 'fingerprinting on' : 'fingerprinting off') : ''} ${names}`
    },
    render(query, go) {
      const { data: p, status: pStatus, error: packsErr, refresh: pRefresh, stale: pStale } = usePacksCfg()
      // TWO reads, and EITHER of them failing is a failure of this card (#532). The ledger read no
      // longer swallows, so `undefined` is now loading OR failed, and `installed?.length ?? 0` would
      // print a hard `0` beside "installed packs" — a COUNT, which is precisely the thing a failed
      // read does not have. The big number is the card's whole claim, so it is gated on both.
      const { data: installed, status: iStatus, error: installedErr, refresh: iRefresh } = usePacksInstalled()
      const n = installed?.length ?? 0
      return (
        <BentoCard icon={Package} title="Packs" query={query} onClick={() => go('packs')}
          loading={p === undefined || installed === undefined} stale={pStale}
          failed={pStatus === 'error' || iStatus === 'error'} error={packsErr ?? installedErr}
          onRetry={() => { pRefresh(); iRefresh() }}>
          {p && installed && <>
            <BigStat value={n} caption={n === 1 ? 'installed pack' : 'installed packs'} />
            <div data-type="caption" className="mt-1.5 text-on-surface-low">
              {p.fingerprint_enabled
                ? 'Matching packs are proposed for a project — never installed on their own'
                : 'Fingerprinting off — no packs are proposed for a project'}
            </div></>}
        </BentoCard>
      )
    },
  },
  {
    id: 'documents', label: 'Documents', icon: FileType2,
    description: 'Whether generated Word documents can be edited in place.',
    useSearchText() { return 'documents word docx office editing edit in place download only fidelity lossy re-render' },
    render(query, go) {
      // Reads the SAME flag the panel writes, and says which way it is set — a card that
      // only described the feature would leave "is it on?" unanswered, which is the one
      // thing a settings overview exists to answer. Shares `useDashCfg`'s key with the
      // other dashboard-config tiles rather than opening a third namespace over one
      // collection (see `splitCollectionBusts.test.ts`).
      const { data, stale, status, error, refresh } = useDashCfg()
      return (
        <BentoCard icon={FileType2} title="Documents" query={query} onClick={() => go('documents')} loading={data === undefined} stale={stale} failed={status === 'error'} error={error} onRetry={refresh}>
          {data && <>
            <div data-type="body-s" className="text-on-surface-var">
              {data.document_editing ? 'Editing generated documents in place' : 'Generated documents are download-only'}
            </div>
            <div data-type="caption" className="mt-1.5 text-on-surface-low">
              {data.document_editing ? 'A save re-renders the file — the editor names what it cannot keep' : 'Turn on editing to change one in place'}
            </div>
          </>}
        </BentoCard>
      )
    },
  },
  {
    id: 'sources', label: 'Watched sources', icon: Rss,
    description: 'Poll feeds, pages and local directories into your knowledge library on a schedule.',
    // Workspace, not AI & Models: the panel's other two sections govern `knowledge.*` (the artifact
    // mirror) and `planning.scratchpad_path` (a notes file), so everything on it is about content
    // arriving in the workspace — not about the model stack Memory/Prompts/Models configure.
    useSearchText() {
      const { data: s } = useSourcesCfg()
      const live = s
        ? `${s.enabled ? 'on enabled polling' : 'off disabled parked'} interval ${s.poll_interval_default_secs} floor ${s.network_floor_secs} max ${s.max_sources} sources ${s.max_items_per_poll} items`
        : ''
      return `watched sources poll polling feeds rss pages directories folders ingest knowledge library schedule interval network floor rate limit artifacts scratchpad ${live}`
    },
    render(query, go) {
      const { data: s, error: srcErr, stale: sStale, status: sStatus, refresh: sRefresh } = useSourcesCfg()
      const on = !!s?.enabled
      return (
        <BentoCard icon={Rss} title="Watched sources" query={query} onClick={() => go('sources')} loading={s === undefined} stale={sStale} failed={sStatus === 'error'} error={srcErr} onRetry={sRefresh}>
          {/* "Parked" rather than "Off" because that is the panel's own word for this state, and it
              says more: the loop is stopped, the sources you added are still there. */}
          {s && <><StatusPill query={query} label={on ? 'Polling' : 'Parked'} tone={on ? 'ok' : 'muted'} />
            <div data-type="caption" className="mt-1.5 text-on-surface-low">
              {on
                ? `Every ${fmtInterval(Number(s.poll_interval_default_secs) || 0)} by default; network sources never faster than ${fmtInterval(Number(s.network_floor_secs) || 0)}`
                : 'Sources you add are not fetched until you turn it back on'}
            </div></>}
        </BentoCard>
      )
    },
  },
  {
    id: 'workflows', label: 'Workflows', icon: Workflow,
    description: 'How the workflow engine runs — what may start, how much runs at once, and what a new workflow may do on its own.',
    useSearchText() {
      const { data: w } = useWorkflowsCfg()
      const live = w
        ? `${w.enabled ? 'on enabled' : 'off disabled'} surfacing ${w.surface_mode_default} workspace ${w.workspace_default_mode} llm lane ${w.max_concurrent_llm_nodes} io lane ${w.max_concurrent_io_nodes} retention ${w.retention_per_def}`
        : ''
      return `workflows engine runs nodes concurrency lanes timeout stall lease retention fan-out foreach approval confirmation quiet hours duty gate workspace scratch worktree model tier reasoning standard fast surfacing passive suggest ${live}`
    },
    render(query, go) {
      const { data: w, error: wfErr, stale: wStale, status: wStatus, refresh: wRefresh } = useWorkflowsCfg()
      const on = w?.enabled !== false
      return (
        <BentoCard icon={Workflow} title="Workflows" query={query} onClick={() => go('workflows')} loading={w === undefined && !wfErr} stale={wStale} failed={wStatus === 'error'} error={wfErr} onRetry={wRefresh}>
          {/* The engine's switch, which a card turns only OFF (#5897): stopping is one click from here,
              and starting it again, which lets new runs begin, is the Workflows page's. */}
          {w && <><StatusPill query={query} label={on ? 'Running' : 'Stopped'} tone={on ? 'ok' : 'muted'} />
            <KVList query={query} rows={[{ k: 'Workflow engine', control: true,
              v: <OneWaySwitch on={on} allow="off" label="Workflow engine" reason="Start the workflow engine from Automations › Workflows"
                onToggle={() => mutate(() => api.patchConfig('workflows.enabled', false), 'settings:workflows')} /> }]} />
            <div data-type="caption" className="mt-1.5 text-on-surface-low">
              {on
                ? `New workflows surface: ${String(w.surface_mode_default ?? 'off')} · workspace: ${String(w.workspace_default_mode ?? 'scratch')}`
                : 'Stored definitions are untouched — no new runs start'}
            </div></>}
        </BentoCard>
      )
    },
  },
  {
    id: 'loops', label: 'Autonomous loops', icon: RefreshCcw,
    description: 'Long-horizon goal loops — which model certifies a cycle, and when one counts as stalled.',
    useSearchText() {
      const { data: l } = useLoopsCfg()
      const live = l
        ? `judge ${l.judge_use_case} stagnation ${l.stagnation_window} check work ${l.check_work_stages ? 'on' : 'off'} sparse ${l.worktree_sparse ? 'on' : 'off'}`
        : ''
      return `loops autonomous goal loop judge model axis use case stagnation window stalled supervisor check work stage gates sdlc sparse worktree parallel tasks hydrate ${live}`
    },
    render(query, go) {
      const { data: l, error: loopErr, stale: lStale, status: lStatus, refresh: lRefresh } = useLoopsCfg()
      const onOff = (v: unknown) => (v ? 'On' : 'Off')
      return (
        <BentoCard icon={RefreshCcw} title="Autonomous loops" query={query} onClick={() => go('loops')} loading={l === undefined && !loopErr} rows={3} stale={lStale} failed={lStatus === 'error'} error={loopErr} onRetry={lRefresh}>
          {l && <KVList query={query} rows={[
            { k: 'Judge axis', v: String(l.judge_use_case ?? 'reasoning'), vText: String(l.judge_use_case ?? 'reasoning') },
            { k: 'Stagnation window', v: `${Number(l.stagnation_window) || 5} cycles`, vText: `${Number(l.stagnation_window) || 5} cycles` },
            { k: 'Check work after gates', v: onOff(l.check_work_stages), vText: onOff(l.check_work_stages) },
          ]} />}
        </BentoCard>
      )
    },
  },
  {
    id: 'ambient', label: 'Ambient surfaces', icon: LayoutDashboard,
    description: 'Your composable home and agent-authored widgets.',
    useSearchText() {
      const { data: a } = useAmbient()
      const live = a
        ? `tiles ${a.tiles_enabled ? 'on' : 'off'} max ${a.max_tiles} refresh ${a.default_refresh_ttl_secs} genui ${a.genui_enabled ? 'on' : 'off'}`
        : ''
      // No `surface layers` / `menu-bar` / `tray` terms: their controls and config leaves are
      // gone (issue #3490), and a search term that routes to a panel with no matching row is
      // the same broken promise one level up.
      return `ambient surfaces composable home dashboard tiles pinned artifacts refresh generative ui genui agent-authored widgets ${live}`
    },
    render(query, go) {
      const { data: a, error: ambErr, stale: aStale, status: aStatus, refresh: aRefresh } = useAmbient()
      // Two independent switches and no headline between them, so the tile lists both by the
      // labels the panel gives them. On/Off in WORDS, not by tone: coral-vs-grey pills would
      // carry the whole state in hue (WCAG 1.4.1) on the one card whose content IS booleans.
      const onOff = (v: unknown) => (v ? 'On' : 'Off')
      return (
        <BentoCard icon={LayoutDashboard} title="Ambient surfaces" query={query} onClick={() => go('ambient')} loading={a === undefined} rows={2} stale={aStale} failed={aStatus === 'error'} error={ambErr} onRetry={aRefresh}>
          {a && <KVList query={query} rows={[
            { k: 'Composable home', v: onOff(a.tiles_enabled), vText: onOff(a.tiles_enabled) },
            { k: 'Generative UI', v: onOff(a.genui_enabled), vText: onOff(a.genui_enabled) },
          ]} />}
        </BentoCard>
      )
    },
  },
  // ── System ──────────────────────────────────────────────────────────────
  {
    id: 'security', label: 'Security', icon: Shield,
    description: 'Enforcement posture and defense layers.',
    useSearchText() { const { data: s } = useSecurity(); return `security enforcement denied commands suspicious patterns redaction tool schemas ${s ? `${s.denied_commands} denied ${s.suspicious_patterns} suspicious` : ''}` },
    render(query, go) {
      const { data: s, stale: sStale, status: sStatus, error: sErr, refresh: sRefresh } = useSecurity()
      return (
        <BentoCard icon={Shield} title="Security" query={query} onClick={() => go('security')} loading={s === undefined} stale={sStale} failed={sStatus === 'error'} error={sErr} onRetry={sRefresh}>
          {s && <>
            <BigStat value={s.denied_commands} caption="denied-command rules" />
            <div className="mt-2"><KVList query={query} rows={[
              { k: 'Suspicious patterns', v: s.suspicious_patterns, vText: String(s.suspicious_patterns) },
              { k: 'Redaction paths', v: s.redaction_paths, vText: String(s.redaction_paths) },
              { k: 'Tool schemas', v: s.tool_schemas, vText: String(s.tool_schemas) },
            ]} /></div>
          </>}
        </BentoCard>
      )
    },
  },
  {
    id: 'secrets', label: 'Secrets', icon: KeyRound,
    description: 'Stored credentials, their scope, and what uses them.',
    useSearchText() {
      const { data: v } = useSecretsVault()
      return `secrets vault credentials tokens api keys presence global project inherited host ${v ? `${v.counts.total} secrets ${v.secrets.map((s) => s.name).join(' ')}` : ''}`
    },
    render(query, go) {
      const { data: v, stale, status: vStatus, error: vErr, refresh: vRefresh } = useSecretsVault()
      return (
        <BentoCard icon={KeyRound} title="Secrets" query={query} onClick={() => go('secrets')} loading={v === undefined} stale={stale} failed={vStatus === 'error'} error={vErr} onRetry={vRefresh}>
          {v && <>
            <BigStat value={v.counts.total} caption="secrets known" />
            <div className="mt-2"><KVList query={query} rows={[
              { k: 'Global', v: v.counts.global, vText: String(v.counts.global) },
              { k: 'Per-project', v: v.counts.project, vText: String(v.counts.project) },
              { k: 'From host env', v: v.counts.host, vText: String(v.counts.host) },
            ]} /></div>
          </>}
        </BentoCard>
      )
    },
  },
  {
    id: 'audit', label: 'Audit log', icon: ScrollText,
    description: 'The live security-event log stream.',
    useSearchText() { return 'audit log security event chain tamper evident verify' },
    render(query, go) {
      const { data: v, stale: vStale, status: vStatus, error: vErr, refresh: vRefresh } = useAudit()
      return (
        <BentoCard icon={ScrollText} title="Audit log" query={query} onClick={() => go('audit')} loading={v === undefined} stale={vStale} failed={vStatus === 'error'} error={vErr} onRetry={vRefresh}>
          {/* TWO states, not three, and #536's third was measured unreachable. The tile must never
              read `v.error` — that field is client-fabricated and the conflation #536 flagged, so
              `auditVerifyScope.test.tsx` locks it out; do not reintroduce it. But "the check did
              not run" is NOT `v === null` either: `api.auditVerify()` goes through `get()`, and
              `j()` (`lib/api.ts`) `throw`s `apiError(r)` on any non-2xx while `fetch` itself
              rejects on a dead connection — so a failed read REJECTS. `useQuery` stores nothing
              for a rejection, leaving `data` undefined and `status === 'error'`, never `null`.
              `v === null` therefore needed the server to emit literal JSON `null`, which the
              6-field handler body cannot do. So the did-not-run state is `failed`, which paints
              BentoCard's one failure band with the server's own words and a retry. The scope
              phrase comes from `verifiedScope` so this tile cannot drift from the panel's
              wording. */}
          {v && (v.ok
            ? <><StatusPill label="Chain intact" tone="ok" />{typeof v.checked === 'number' && <div data-type="caption" className="mt-1.5 text-on-surface-low">{verifiedScope(v)} verified</div>}</>
            : <><StatusPill label="Chain broken" tone="warn" />{!!v.tampered && <div data-type="caption" className="mt-1.5 text-on-surface-low">{v.tampered} of {verifiedScope(v)} altered</div>}</>)}
        </BentoCard>
      )
    },
  },
  {
    id: 'system', label: 'System', icon: Gauge,
    description: 'This machine, read live: cpu, memory, network, disk, load, uptime, and which local models hold memory.',
    useSearchText() { return 'system health telemetry machine cpu memory mem network disk load uptime version triggers subagents yolo sparkline on this machine local models loaded unload memory pressure' },
    render(query, go) {
      const { data: s, stale, status, error, refresh } = useSystemReading()
      const cpu = s && isReading(s.cpu_pct) ? `${Math.round(s.cpu_pct)}%` : NO_READING
      const mem = s && isReading(s.mem_total_gb) && s.mem_total_gb > 0
        ? `${fixedReading(s.mem_used_gb, 1)}/${s.mem_total_gb}GB` : NO_READING
      return (
        <BentoCard icon={Gauge} title="System" query={query} onClick={() => go('system')}
          loading={s === undefined} stale={stale} failed={status === 'error'} error={error} onRetry={refresh}>
          <div data-type="title-m" className="text-on-surface tabular-nums" style={fvs(550)}>CPU <Highlight text={cpu} query={query} /></div>
          <div data-type="caption" className="mt-1 text-on-surface-low tabular-nums">Memory <Highlight text={mem} query={query} /></div>
        </BentoCard>
      )
    },
  },
  {
    id: 'diagnostics', label: 'Diagnostics', icon: Activity,
    description: 'Live backend log stream and runtime log level.',
    useSearchText() { const { data: l } = useLogLevel(); return `diagnostics logs live log stream tail level debug info warning error verbosity troubleshoot ${l ?? ''}` },
    render(query, go) {
      const { data: level, status, error, refresh } = useLogLevel()
      return (
        <BentoCard icon={Activity} title="Diagnostics" query={query} onClick={() => go('diagnostics')}
          loading={level === undefined} failed={status === 'error'} error={error} onRetry={refresh}>
          <div data-type="title-m" className="text-on-surface" style={fvs(550)}>Live log stream</div>
          {/* `?? '—'` stays, and now means only what it says: the server answered and named no level.
              It used to also mean "the request failed", which is how a dash came to stand in for the
              runtime's verbosity on a surface people open precisely when something is wrong. */}
          <div data-type="caption" className="mt-1 text-on-surface-low">Level: <Highlight text={level ?? '—'} query={query} /></div>
        </BentoCard>
      )
    },
  },
  {
    id: 'doctor', label: 'Doctor', icon: Stethoscope,
    // 🔴 SAME FALSE PROMISE AS THE PANEL'S OWN HEADER (issue 537), one surface EARLIER. This said
    // "Read-only health probes", and the hub tile is what a user reads BEFORE opening the panel —
    // so fixing only `DoctorPanel`'s hint would have left the claim standing on the surface that
    // sets the expectation. The panel repairs state through a failed probe's Fix and Maintenance →
    // Run now; "read-only" is true of the PROBING and of nothing else here.
    description: 'Health probes across every subsystem — memory, channels, models, apps, the SPA symlink — plus the confirm-gated repairs a failed probe offers.',
    useSearchText() {
      const { data } = useDoctor()
      const d = isSwitchedOff(data) ? undefined : data
      const failed = d ? Object.entries(d.capabilities).filter(([, c]) => !c.ok).map(([k]) => k).join(' ') : ''
      return `doctor health probes diagnostics memory channels local models apps serving symlink breakers ${isSwitchedOff(data) ? 'off disabled' : d ? (d.ok ? 'healthy ok' : `degraded ${failed}`) : ''}`
    },
    render(query, go) {
      const { data, error: dErr, stale: dStale, status: dStatus, refresh: dRefresh } = useDoctor()
      // `{"enabled": false}` while `resilience.doctor_enabled` is off: a decided 200 (it used to
      // 404, which this tile drew as a failed read with a Retry that could never succeed). The
      // Doctor page is where it turns back on, and the tile opens it.
      const off = isSwitchedOff(data)
      const d = off ? undefined : data
      return (
        <BentoCard icon={Stethoscope} title="Doctor" query={query} onClick={() => go('doctor')} loading={data === undefined} stale={dStale} failed={dStatus === 'error'} error={dErr} onRetry={dRefresh}>
          {off && <div data-type="body-s" className="text-on-surface-low">Off — nothing is probing health. Open the Doctor to turn it on.</div>}
          {d && (d.ok
            ? <StatusPill label="All systems healthy" tone="ok" />
            : !d.core_ok
              ? <StatusPill label="Gateway core failing" tone="warn" />
              : <><StatusPill query={query} label={`${d.worst} degraded`} tone="warn" />
                  <div data-type="caption" className="mt-1.5 text-on-surface-low">Core healthy · one capability needs attention</div></>)}
        </BentoCard>
      )
    },
  },
  {
    // Devices sits beside Security because "what is paired to my gateway" is a security
    // question. Without a card here the panel would be reachable only by typing the URL —
    // this home grid IS the navigation, and it renders SETTINGS_WIDGETS with no fallback.
    id: 'devices', label: 'Devices', icon: MonitorSmartphone,
    description: 'Paired phones, tablets and browsers — and the switch that locks one out.',
    useSearchText() {
      const { data: d } = useDevices()
      return `devices paired device phone tablet browser desktop pairing code qr revoke lock out last seen session ${d ? `${d.length} paired ${d.map((x) => x.name).join(' ')}` : ''}`
    },
    render(query, go) {
      const { data: d, error: dErr, stale: dStale, status: dStatus, refresh: dRefresh } = useDevices()
      return (
        <BentoCard icon={MonitorSmartphone} title="Devices" query={query} onClick={() => go('devices')} loading={d === undefined} stale={dStale} failed={dStatus === 'error'} error={dErr} onRetry={dRefresh}>
          {/* `d &&` is a TYPE narrowing, not a UI branch: `BentoCard` renders children only once the
              read has succeeded, so this is never false at runtime — but the compiler cannot see that
              through a prop, and `d.length` on a possibly-undefined value is a real error. The
              difference from what stood here before is that the false case no longer RENDERS
              anything, so there is no second, quieter answer to "did this load?". */}
          {d && (d.length === 0
            ? <><StatusPill label="No devices paired" tone="muted" />
                  <div data-type="caption" className="mt-1.5 text-on-surface-low">Pair a phone or another browser</div></>
              : <><BigStat value={d.length} caption={d.length === 1 ? 'paired device' : 'paired devices'} />
                  <div data-type="caption" className="mt-1.5 truncate text-on-surface-low">
                    <Highlight text={d.map((x) => x.name || 'Unnamed device').join(' · ')} query={query} />
                  </div></>)}
        </BentoCard>
      )
    },
  },
  {
    // Beside Devices, and drawing the same line its comment draws: Devices is what holds a
    // SESSION on this gateway; this is who may talk to the agent through a messaging channel.
    // Without a card here the panel is reachable only by typing the URL — this home grid IS
    // the navigation and renders SETTINGS_WIDGETS with no fallback.
    id: 'sender-trust', label: 'Sender trust', icon: MessageCircle,
    description: 'Who may talk to your agent on a messaging channel — and the switch that cuts one off.',
    useSearchText() {
      const { data: t } = useSenderTrust()
      const senders = t ? t.providers.flatMap((p) => p.allowed_senders.map((s) => s.name || s.sender_id)) : []
      return `sender trust channel allowlist allowed senders pairing code revoke telegram discord slack email stranger dm policy ${t ? `${senders.length} trusted ${senders.join(' ')} ${t.providers.map((p) => p.provider).join(' ')}` : ''}`
    },
    render(query, go) {
      const { data: t, error: tErr, stale: tStale, status: tStatus, refresh: tRefresh } = useSenderTrust()
      const count = t ? t.providers.reduce((n, p) => n + p.allowed_senders.length, 0) : 0
      const names = t ? t.providers.flatMap((p) => p.allowed_senders.map((s) => s.name || s.sender_id)) : []
      return (
        <BentoCard icon={MessageCircle} title="Sender trust" query={query} onClick={() => go('sender-trust')} loading={t === undefined} stale={tStale} failed={tStatus === 'error'} error={tErr} onRetry={tRefresh}>
          {count === 0
            ? <><StatusPill label="No trusted senders" tone="muted" />
                  <div data-type="caption" className="mt-1.5 text-on-surface-low">Strangers must pair before they can talk</div></>
              : <><BigStat value={count} caption={count === 1 ? 'trusted sender' : 'trusted senders'} />
                  <div data-type="caption" className="mt-1.5 truncate text-on-surface-low">
                    <Highlight text={names.join(' · ')} query={query} />
                  </div></>}
        </BentoCard>
      )
    },
  },
  {
    id: 'companion', label: 'Companion apps', icon: Smartphone,
    description: 'Native clients — phone or desktop — that connect to this gateway.',
    // Beside Devices, and the `SUBPAGES` comment draws the line this card must not blur: Devices is
    // the ONE device registry, this is the LAN/PWA transport. So the tile states the TRANSPORT's
    // state — is this gateway announcing itself — and never a device count.
    useSearchText() {
      const { data: d } = useCompanionDiscovery()
      const live = d ? `${d.advertising ? 'advertising' : 'not advertising'} ${d.reason} ${d.detail} ${d.instance_name}` : ''
      return `companion apps native clients phone desktop mobile lan local network discovery advertise announce bonjour mdns zeroconf instance name install offline pwa app shell ${live}`
    },
    render(query, go) {
      const { data: d, error: discErr, stale: dStale, status: dStatus, refresh: dRefresh } = useCompanionDiscovery()
      const { data: cfg } = useCompanionCfg()
      return (
        <BentoCard icon={Smartphone} title="Companion apps" query={query} onClick={() => go('companion')} loading={d === undefined} stale={dStale} failed={dStatus === 'error'} error={discErr} onRetry={dRefresh}>
          {/* The advertiser's LIVE state plus the backend's own sentence for the reason code — the
              same two things the panel's Status row shows, in the same vocabulary, so "on but
              inert" can never read here as "on". State in words as well as tone (1.4.1). */}
          {/* LAN discovery's STORED switch, which a card turns only OFF (#5897): announcing this
              gateway on the network again is the page's, which says what the network is told. */}
          {d && <><StatusPill query={query} label={d.advertising ? 'Advertising' : 'Not advertising'} tone={d.advertising ? 'ok' : 'muted'} />
            {cfg && <KVList query={query} rows={[{ k: 'LAN discovery', control: true,
              v: <OneWaySwitch on={!!cfg.companion.discovery_enabled} allow="off" label="LAN discovery" reason="Turn LAN discovery on from Devices & Access › Companion apps"
                onToggle={() => mutate(() => api.patchConfig('companion.discovery_enabled', false), 'settings:companion', 'settings:companion:discovery')} /> }]} />}
            <div data-type="caption" className="mt-1.5 text-on-surface-low"><Highlight text={d.detail} query={query} /></div></>}
        </BentoCard>
      )
    },
  },
  {
    id: 'buddy', label: 'Buddy', icon: Smile,
    description: 'Whether the buddy shows, on which surfaces, and when it steps back.',
    useSearchText() {
      const { data: p } = useBuddyPolicy()
      return `buddy status presence window tray dock menu bar alerts notifications away quiet hours reduced motion ${p ? (p.show ? 'on shown' : 'off hidden') : ''}`
    },
    render(query, go) {
      const { data: p, error: pErr, stale: pStale, status: pStatus, refresh: pRefresh } = useBuddyPolicy()
      return (
        <BentoCard icon={Smile} title="Buddy" query={query} onClick={() => go('buddy')} loading={p === undefined} stale={pStale} failed={pStatus === 'error'} error={pErr} onRetry={pRefresh}>
          {/* Buddy status as the switch the Buddy page has, by its label there, writing the key it
              writes (#5897). The state stays said in words beside it (1.4.1), from the policy every
              window reads; a change re-reads that policy, which is what the windows follow. */}
          {p && <KVList query={query} rows={[
            { k: 'Buddy status', control: true, vText: p.show ? 'On' : 'Off',
              v: <span className="inline-flex items-center gap-2">
                <span className="text-on-surface-low">{p.show ? 'On' : 'Off'}</span>
                <Switch on={!!p.show} label="Buddy status"
                  onToggle={(v) => mutate(() => api.patchConfig('buddy.show', v), 'settings:buddy:policy', 'settings:buddy')} />
              </span> },
          ]} />}
        </BentoCard>
      )
    },
  },
  {
    id: 'guardrails', label: 'Guardrails', icon: ShieldAlert,
    description: 'Autonomy safety floor — incident kill switch, spend budgets, and outbound scanning.',
    useSearchText() { const { data: i } = useIncident(); return `guardrails autonomy safety incident kill switch budgets spend scan denylist ${i ? (i.active ? 'incident active suspended' : 'normal') : ''}` },
    render(query, go) {
      const { data: i, error: iErr, stale: iStale, status: iStatus, refresh: iRefresh } = useIncident()
      return (
        <BentoCard icon={ShieldAlert} title="Guardrails" query={query} onClick={() => go('guardrails')} loading={i === undefined} stale={iStale} failed={iStatus === 'error'} error={iErr} onRetry={iRefresh}>
          {/* The kill switch, which a card turns only ON (#5897): pausing every unattended run is one
              click from the overview, through the page's own writer, and resuming is the page's —
              resuming widens what runs. */}
          {i && <>
            {i.active
              ? <StatusPill label="Incident mode — unattended work paused" tone="warn" />
              : <StatusPill label="Normal operation" tone="ok" />}
            <KVList rows={[{ k: 'Pause unattended work', control: true,
              v: <OneWaySwitch on={i.active} allow="on" label="Pause unattended work" reason="Resume unattended work from Security › Guardrails"
                onToggle={() => mutate(() => askWhyAndStop(), 'settings:incident')} /> }]} />
            {i.active
              ? i.reason && <div data-type="caption" className="mt-1.5 truncate text-on-surface-low">{i.reason}</div>
              : <div data-type="caption" className="mt-1.5 text-on-surface-low">Kill switch · budgets · outbound scan</div>}
          </>}
        </BentoCard>
      )
    },
  },
  {
    id: 'external-access', label: 'External access', icon: Plug2,
    description: 'Ways in from outside — inbound surfaces, their tokens, and per-client limits.',
    useSearchText() {
      const { data: e } = useExternalAccess()
      const on = e?.surfaces.filter((s) => s.enabled && s.token_configured).length ?? 0
      return `external access inbound mcp openai a2a capture bridge tokens clients rate limit kill switch ${e ? (e.enabled ? `on ${on} serving` : 'off disabled') : ''}`
    },
    render(query, go) {
      const { data: e, error: eErr, stale: eStale, status: eStatus, refresh: eRefresh } = useExternalAccess()
      // "Serving" is enabled AND holding a usable token — the two conditions that must
      // BOTH hold for a surface to answer. Counting only `enabled` would report a
      // tokenless surface as live, which is the exact confusion the panel's per-row
      // "not serving" pill exists to clear up.
      const serving = e?.surfaces.filter((s) => s.enabled && s.token_configured) ?? []
      const pill = !e?.enabled
        ? <StatusPill label="No inbound access" tone="ok" />
        : serving.length === 0
          ? <StatusPill label="On, nothing serving" tone="warn" />
          : <StatusPill label={`${serving.length} surface${serving.length === 1 ? '' : 's'} reachable`} tone="warn" />
      return (
        <BentoCard icon={Plug2} title="External access" query={query} onClick={() => go('external-access')} loading={e === undefined} stale={eStale} failed={eStatus === 'error'} error={eErr} onRetry={eRefresh}>
          {/* The master switch under the state it sets, on a row of its own name, which a card turns only OFF (#5897): cutting
              every way in is one click from here, and opening them again is the page's, which says
              what opens. */}
          {e && <>{pill}
            <KVList rows={[{ k: 'Allow inbound access', control: true,
              v: <OneWaySwitch on={!!e.enabled} allow="off" label="Allow inbound access" reason="Allow inbound access from Devices & Access › External access"
                onToggle={() => mutate(() => api.patchConfig('external_access.enabled', false), 'settings:external-access')} /> }]} /></>}
          {e && (!e.enabled
            ? <div data-type="caption" className="mt-1.5 text-on-surface-low">Nothing outside can reach in</div>
            : serving.length === 0
              ? <div data-type="caption" className="mt-1.5 text-on-surface-low">Each surface still needs its own token</div>
              : <>
                  <div data-type="caption" className="mt-1.5 truncate text-on-surface-low">
                    {serving.map((s) => s.surface).join(' · ')}
                    {e.clients.length > 0 && ` · ${e.clients.length} client${e.clients.length === 1 ? '' : 's'}`}
                  </div></>)}
        </BentoCard>
      )
    },
  },
  {
    id: 'legibility', label: 'Legibility', icon: Compass,
    description: 'How PersonalClaw describes its capabilities — always-on conventions, dashboard tips, project context files.',
    // "always-on conventions" is searchable here because the viewer lives INSIDE this subpage
    // rather than as its own tile; a surface nobody can search for is one nobody finds.
    useSearchText() { const { data: c } = useLegibility(); return `legibility always-on conventions always on rules injected every session project instructions overview provenance discover tips tour features context adapters claude.md agents.md cursorrules ${c ? `tips ${!!c.discover_tips} context ${!!c.context_adapters}` : ''}` },
    render(query, go) {
      const { data: c, error: legErr, refresh, stale: cStale, status: cStatus } = useLegibility()
      const save = (key: string, value: boolean) => mutate(
        () => api.patchConfig(`legibility.${key}`, value).then(refresh), 'settings:legibility',
      )
      return (
        <BentoCard icon={Compass} title="Legibility" query={query} onClick={() => go('legibility')} loading={c === undefined} rows={2} stale={cStale} failed={cStatus === 'error'} error={legErr} onRetry={refresh}>
          {/* This tile carries live SWITCHES, so a fabricated `{}` did more than mis-state a count — it
              offered two toggles whose "off" position was invented. #1194's line, fifth adopter. */}
          {c && <KVList query={query} rows={[
            { k: 'Discover tips', control: true, v: <Switch on={!!c.discover_tips} label="Discover tips" onToggle={(v) => save('discover_tips', v)} /> },
            { k: 'Context files', control: true, v: <Switch on={!!c.context_adapters} label="Context files" onToggle={(v) => save('context_adapters', v)} /> },
          ]} />}
        </BentoCard>
      )
    },
  },
  {
    id: 'tool-output', label: 'Tool output', icon: Scissors,
    description: 'TokenJuice shrinks large tool output before it reaches the model — with custom projection rules and a savings meter.',
    useSearchText() {
      const { data: r } = useProjectionRules()
      const { data: s } = useToolsSavings()
      const saved = s && s.saved_tokens_estimated > 0 ? `saved ${s.saved_tokens_estimated} tokens top ${s.top_compressor ?? ''}` : ''
      return `tool output projection rules trim shrink token juice tokenjuice savings saved tokens compressor regex marker strategy ${saved} ${(r?.value ?? []).map((x) => `${x.name} ${x.strategy}`).join(' ')}`
    },
    render(query, go) {
      const { data: rules, error: rulesErr, stale: rulesStale, status: rulesStatus, refresh: rulesRefresh } = useProjectionRules()
      const { data: savings } = useToolsSavings()
      const list = rules?.value ?? []
      const savedTokens = savings?.saved_tokens_estimated ?? 0
      return (
        <BentoCard icon={Scissors} title="Tool output" query={query} onClick={() => go('tool-output')} loading={rules === undefined} stale={rulesStale} failed={rulesStatus === 'error'} error={rulesErr} onRetry={rulesRefresh}>
          {/* The savings meter is a SEPARATE read that keeps its own fallback, so it can still headline
              here while the rules read has failed — the failure line only speaks for the rules. */}
          {/* Headline the savings meter once there's data (the feature's whole point);
              fall back to the rule count / builtin-projectors hint otherwise so the card
              is never empty and the feature is always discoverable from the grid. */}
          {savedTokens > 0
            ? <><BigStat value={`~${savedTokens.toLocaleString()}`} caption="tokens saved by projection" />
                <div data-type="body-s" className="mt-1 text-on-surface-low">
                  {list.length ? `${list.length} custom rule${list.length === 1 ? '' : 's'} · ` : ''}
                  top compressor: {savings?.top_compressor ?? '—'}
                </div></>
            : rules && (list.length
              ? <><BigStat value={list.length} caption={list.length === 1 ? 'custom rule' : 'custom rules'} />
                  <div className="mt-2"><ChipRow query={query} chips={list.slice(0, 6).map((r) => ({ label: r.name, tone: 'muted' as const }))} /></div></>
              : <div data-type="body-s" className="text-on-surface-low">Builtin projectors shrink logs, diffs, JSON, tests, CSV, and code; the full raw stays recoverable. A savings meter appears here once projection kicks in.</div>)}
        </BentoCard>
      )
    },
  },
  {
    id: 'feedback', label: 'AI feedback', icon: ThumbsUp,
    description: 'Per-source accuracy from your 👍/👎 on AI judgments — a source that keeps missing asks to be reviewed.',
    useSearchText() {
      const { data } = useFeedbackProducers()
      const rows = (isSwitchedOff(data) ? undefined : data)?.producers ?? []
      return `feedback thumbs accuracy judgment verdict up down retire suppress collect ${isSwitchedOff(data) ? 'off disabled' : ''} ${rows.map((r) => r.producer_id).join(' ')}`
    },
    render(query, go) {
      const { data, stale: isStalePaint, status, error, refresh } = useFeedbackProducers()
      // `{"enabled": false}` while "Collect feedback" is off: a decided 200 (it used to 404, so every
      // visit to the hub with feedback off logged a failed request). The tile then carries the
      // switch itself, as the Evaluations tile does, so turning it back on is one click here.
      const off = isSwitchedOff(data)
      const rows = (off ? undefined : data)?.producers ?? []
      const rated = rows.filter((r) => !r.collecting)
      const suppressed = rows.filter((r) => r.suppressed).length
      const turnOn = () => mutate(
        () => api.patchConfig('feedback.enabled', true), 'settings:feedback-producers', 'settings:feedback',
      )
      return (
        <BentoCard icon={ThumbsUp} title="AI feedback" query={query} onClick={() => go('feedback')} loading={data === undefined} stale={isStalePaint} failed={status === 'error'} error={error} onRetry={refresh}>
          {off
            ? <><KVList query={query} rows={[
                { k: 'Collect feedback', control: true, v: <Switch on={false} label="Collect feedback" onToggle={turnOn} /> },
              ]} />
                <div data-type="caption" className="mt-1.5 text-on-surface-low">Off — no 👍/👎 are shown on AI judgments</div></>
            : rows.length === 0
            ? <div data-type="body-s" className="line-clamp-3 text-on-surface-low">👍/👎 on inbox triage, drafts, digests, and loop findings collect here per judgment source. A source that keeps missing asks to be reviewed; where that kind of source has a surfacing gate (today, skills) it also stops surfacing.</div>
            : <><BigStat value={rows.length} caption={rows.length === 1 ? 'judgment source' : 'judgment sources'} />
                <div data-type="body-s" className="mt-1 text-on-surface-low">
                  {rated.length ? `${rated.length} rated` : 'collecting verdicts'}
                  {suppressed ? ` · ${suppressed} suppressed` : ''}
                </div></>}
        </BentoCard>
      )
    },
  },
  {
    id: 'usage', label: 'Usage', icon: Coins,
    description: "Real cost + tokens spent across every turn — chat, subagents, loops, automations.",
    useSearchText() {
      const { data } = useUsageToday()
      return `usage cost tokens spend dollars price budget model source ${data ? `${data.cost_usd} ${data.turns} turns` : ''}`
    },
    render(query, go) {
      const { data, stale: isStalePaint, status, error, refresh } = useUsageToday()
      const tokens = data ? (data.input_tokens || 0) + (data.output_tokens || 0) : 0
      return (
        <BentoCard icon={Coins} title="Usage" query={query} onClick={() => go('usage')} loading={data === undefined} stale={isStalePaint} failed={status === 'error'} error={error} onRetry={refresh}>
          {!data || data.turns === 0
            ? <div data-type="body-s" className="text-on-surface-low">Real cost + tokens for every turn — chat, subagents, loops, automations — land here once usage is recorded.</div>
            : <><BigStat value={data.priced ? (data.cost_usd >= 1 ? `$${data.cost_usd.toFixed(2)}` : `$${data.cost_usd.toFixed(4)}`) : 'unpriced'} caption="today" />
                <div data-type="body-s" className="mt-1 text-on-surface-low">
                  {tokens >= 1000 ? `${Math.round(tokens / 1000)}k` : tokens} tokens · {data.turns} {data.turns === 1 ? 'turn' : 'turns'}
                </div></>}
        </BentoCard>
      )
    },
  },
  {
    id: 'archive', label: 'Archive', icon: Archive,
    description: 'Browse and inspect archived chat sessions.',
    useSearchText() { return 'archive archived chat sessions transcripts browse' },
    render(query, go) {
      const { data: a, error: archErr, stale: aStale, status: aStatus, refresh: aRefresh } = useArchives()
      return (
        <BentoCard icon={Archive} title="Archive" query={query} onClick={() => go('archive')} loading={a === undefined} stale={aStale} failed={aStatus === 'error'} error={archErr} onRetry={aRefresh}>
          {a && <BigStat value={a.length} caption={a.length === 1 ? 'archived session' : 'archived sessions'} />}
        </BentoCard>
      )
    },
  },
  {
    id: 'portability', label: 'Import / Export', icon: FolderSync,
    description: 'Export a portable archive, or import from another instance.',
    useSearchText() { return 'import export portability backup migrate archive transfer instance' },
    render(query, go) {
      return (
        <BentoCard icon={FolderSync} title="Import / Export" query={query} onClick={() => go('portability')}>
          <div data-type="body-s" className="text-on-surface-var">Back up or migrate this instance.</div>
          <div data-type="caption" className="mt-1.5 text-on-surface-low">Export a portable archive · import from another instance</div>
        </BentoCard>
      )
    },
  },
  {
    id: 'durability', label: 'Backups', icon: HardDriveDownload,
    description: 'Automatic snapshots, how long they are kept, and restore drills.',
    useSearchText() {
      const { data: s } = useDurability()
      return `backups backup durability snapshot snapshots retention restore drill schedule automatic ${
        s ? (s.status?.enabled ? 'on enabled' : 'off disabled') : ''
      } ${s?.snaps ? `${s.snaps.archives.length} snapshots` : ''} ${
        s?.status?.snapshot?.problem || s?.status?.export?.problem ? 'failed failing' : ''
      }`
    },
    render(query, go) {
      const { data: s, stale: sStale, status: sStatus, error: sErr, refresh: sRefresh } = useDurability()
      const count = s?.snaps?.archives.length
      // A failing backup comes first: the count of snapshots kept says nothing about whether
      // tonight's was taken, and "Nightly + hourly, automatic" above a snapshot that fails every
      // night is the lie the Backups page used to tell.
      const failing = s?.status?.snapshot?.problem ? 'snapshot' : s?.status?.export?.problem ? 'export' : ''
      return (
        <BentoCard icon={HardDriveDownload} title="Backups" query={query} onClick={() => go('durability')} loading={s === undefined} stale={sStale} failed={sStatus === 'error'} error={sErr} onRetry={sRefresh}>
          {s && (count === undefined
            ? <div data-type="body-s" className="text-on-surface-var">Snapshot schedule and retention.</div>
            : <>
                <BigStat value={count} caption={count === 1 ? 'snapshot kept' : 'snapshots kept'} />
                <div data-type="caption" className="mt-1.5 text-on-surface-low">
                  {failing
                    ? <StatusPill query={query} label={`The last ${failing} failed`} tone="warn" />
                    : s.status?.enabled ? 'Nightly + hourly, automatic' : 'Automatic backups are off'}
                </div>
                {/* `status.enabled` IS `durability.auto_backup` (`durability.service.enabled`), so the
                    switch reads the read this tile already makes and writes the key the page writes. */}
                {s.status && <div className="mt-2"><KVList query={query} rows={[
                  { k: 'Automatic backups', control: true, v: <Switch on={!!s.status.enabled} label="Automatic backups"
                    onToggle={(v) => mutate(() => api.patchConfig('durability.auto_backup', v), 'settings:durability-card', 'settings:durability')} /> },
                ]} /></div>}
              </>)}
        </BentoCard>
      )
    },
  },
  {
    id: 'updates', label: 'Updates', icon: DownloadCloud,
    description: 'Version, licences, changelog, and update controls.',
    useSearchText() { const { data: u } = useUpdates(); return `updates version licences licenses notices third-party open-source changelog upgrade pin ${u ? `${u.version ?? ''} ${updateVerdictLabel(u)} ${u.auto === 'staged' ? 'auto-update' : ''}` : ''}` },
    render(query, go) {
      const { data: u, refresh, stale: uStale, status: uStatus, error: uErr } = useUpdates()
      return (
        <BentoCard icon={DownloadCloud} title="Updates" query={query} onClick={() => go('updates')} loading={u === undefined} rows={2} stale={uStale} failed={uStatus === 'error'} error={uErr} onRetry={refresh}>
          {u && <>
            <div data-type="body-m" className="text-on-surface font-mono">{u.version || '—'}</div>
            {/* 🔴 THIS SAID "Up to date" WHENEVER `available` WAS FALSE — for an install never compared
                with anything, one whose pin names no release, and one with checking switched off.
                The panel's words for the same install, from the one derivation both now read. */}
            <div className="mt-1.5">
              <StatusPill query={query} label={updateVerdictLabel(u)} tone={UPDATE_PILL_TONE[updateVerdict(u)]} />
            </div>
            <div className="mt-2.5 flex items-center justify-between gap-2">
              <span data-type="caption" className="text-on-surface-low">Auto-update</span>
              <Switch on={u.auto === 'staged'} label="Auto-update"
                onToggle={(v) => mutate(() => api.setAutoUpdate(v).then(refresh), 'settings:update-check')} />
            </div>
          </>}
        </BentoCard>
      )
    },
  },
]

// Avoid an unused-import lint for SavedAgent (kept for the agents typing surface).
export type { SavedAgent }
