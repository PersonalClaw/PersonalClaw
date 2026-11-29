import { useEffect, useState } from 'react'
import { Code2, Plus, Loader2, Trash2, FolderOpen, Search, Filter, Square } from 'lucide-react'
import type { CodeDraft } from './codeDraft'
import { codeDeleteBody } from './codeMeta'
import { CodePlanReview } from './CodePlanReview'
import { PlanBesideItsPlanning } from '../loop/PlanBesideItsPlanning'
import { CodePlanningView } from './CodePlanningView'
import { cancelPlanningToEdit } from '../loop/editTask'
import { canStopLoop, stopLoop } from '../loop/stopLoop'
import { CodeCockpitPage } from './CodeCockpitPage'
import { TopBar } from '../../ui/TopBar'
import { HeaderActions, HeaderControl } from '../../ui/HeaderActions'
import { SquareIconButton } from '../../ui/SquareIconButton'
import { Button } from '../../ui/Button'
import { InlineError } from '../../ui/InlineError'
import { ListStatus } from '../../ui/ListControls'
import { type FilterSectionDef } from '../../ui/FilterMenu'
import { HeaderSearch } from '../../ui/HeaderSearch'
import { HeaderFilter } from '../../ui/HeaderFilter'
import { EmptyState, ListSkeleton, LoadError } from '../../ui/ListScaffold'
import { confirmDelete } from '../../ui/dialog'
import { WorkspacePicker } from './WorkspacePicker'
import { phaseKey } from '../loops/loopPhases'
import { api, sdlcStageLabel, type Loop, type LoopPhase } from '../../lib/api'
import { loopStatusLabel, effectiveLoopStatus, loopStatusTone, ACTIVE_LOOP_STATUSES } from '../../lib/loopStatus'
import { useVisiblePoll } from '../../lib/useVisiblePoll'
import { useLoopStatusRead } from '../../lib/useLoopStatusRead'
import { useQuery, invalidateKeys } from '../../lib/data'
import type { RouteProps } from '../../app/useQueryState'

/** Code navigation — URL-driven, mirroring the Goal section:
 *    #/code            → the NEW task composer (default landing)
 *    #/code/history    → the project list
 *    #/code/<id>       → that project's cockpit (the mini-IDE)
 *  A freshly composed task becomes a draft, goes through Plan Review, then
 *  launches into the cockpit.
 */
export function CodeSection({ sub, navigate, query, setQuery }: RouteProps) {
  const seg = (sub || '').split('/')[0]
  // A created project awaiting Plan Review takes precedence over the URL (it holds
  // an in-memory draft) until the user launches (→ cockpit) or backs out.
  const [review, setReview] = useState<CodeDraft | null>(null)
  // A draft whose agentic deep planner is running — shows the live Planning view
  // until the plan lands (status review), then it flips into Plan Review.
  const [planningId, setPlanningId] = useState<string | null>(null)

  // An explicit URL navigation to a DIFFERENT, concrete project (sidebar click,
  // notification deep-link, bookmark) or to history must win over a lingering
  // in-memory review — otherwise the review screen traps the user, silently
  // swallowing the navigation. Navigating to the review's OWN project keeps the
  // review (that is the project being reviewed); the composer (`new`/empty) keeps
  // it too (that's where onDraft set it).
  useEffect(() => {
    if (!review) return
    if (seg === 'history' || (seg && seg !== review.projectId)) setReview(null)
  }, [seg, review])
  // The same escape for the planning view (don't trap a navigation away).
  useEffect(() => {
    if (!planningId) return
    if (seg === 'history' || (seg && seg !== planningId)) setPlanningId(null)
  }, [seg, planningId])
  // Bare #/code folded into the unified Loop front door (#/loop) — redirect there
  // unless mid create→plan→review (bare #/code is the transient plan-review address
  // and internal onBack target). The reuse-workspace flow is
  // #/loop?kind=code&ws=<dir> (the cockpit's "New target").
  useEffect(() => {
    if (!seg && !review && !planningId) navigate('loop?kind=code', { replace: true })
  }, [seg, review, planningId, navigate])

  // Resume the right PRE-EXECUTION surface on a direct URL/refresh/deep-link/list-
  // click: a project still in `intake`/`planning` must reopen the live breakdown
  // walkthrough, and one in `review` (planning done, not launched) must open Plan
  // Review — NOT drop into the (empty) cockpit, which is for launched projects only.
  // We probe the status for a concrete-id route and route accordingly.
  const [resume, setResume] = useState<{ id: string; status: 'planning' | 'review'; project: Loop } | null>(null)
  const probeId = seg && seg !== 'history' && planningId !== seg && review?.projectId !== seg ? seg : null
  useEffect(() => { if (!probeId) setResume(null) }, [probeId])
  // Read again while a read fails in a way that passes (`useLoopStatusRead`): a failed first read
  // on a reload left a still-planning project on the cockpit, which said it had finished. A refusal
  // no retry mends (a 404: the project is gone) clears the routing, and the cockpit says so.
  const probeAgain = useLoopStatusRead(probeId, (p) => {
    // intake (classifier running) + planning both belong in the walkthrough.
    const planningLike = !!p && (p.status === 'planning' || p.status === 'intake')
    setResume(p && (planningLike || p.status === 'review')
      ? { id: p.id, status: (planningLike ? 'planning' : 'review'), project: p } : null)
  }, () => setResume(null))

  const activePlanningId = planningId || (resume?.status === 'planning' ? resume.id : null)

  // Plan Review — from the create flow's in-memory draft, OR resumed from a
  // `review`-status project reached by URL/list (build a minimal draft from it).
  const draftOf = (p: Loop): CodeDraft => ({ projectId: p.id, classification: { stage_plan: p.plan, entry_stage: kindCfg(p).entry_stage, summary: p.summary } as unknown as CodeDraft['classification'], rigor: p.intake_rigor || 'grill', attended: !!p.attended })
  const reviewDraft: CodeDraft | null = review || (resume?.status === 'review' ? draftOf(resume.project) : null)
  // The walkthrough runs until the plan lands and stays as the page once it has, with Plan Review
  // beside it in the pane host (`PlanBesideItsPlanning`), so the planning is still there to read.
  const walkId = activePlanningId || reviewDraft?.projectId || null
  if (walkId) {
    // Both of the review's exits can follow a create/launch mutation (the draft was persisted
    // during create, and launch flips it ready→running) — invalidate the SWR list cache so the
    // list shows the new project + its fresh status when next visited, instead of the
    // stale snapshot (missing the draft, or showing it still 'ready'). Matches the
    // delete path; the list's mount-revalidate alone would lag a poll behind.
    return <PlanBesideItsPlanning surface="code-plan"
      review={reviewDraft ? <CodePlanReview embedded draft={reviewDraft}
        onBack={() => { setReview(null); setResume(null); invalidateKeys('code:projects'); navigate('code/history') }}
        onLaunched={(id) => { setReview(null); setResume(null); invalidateKeys('code:projects'); navigate(`code/${id}`) }} /> : null}
      planning={(planned, actions) => <CodePlanningView projectId={walkId} planned={planned} actions={actions}
        // The walkthrough says it is ready on every poll; Plan Review opens beside it once.
        onReady={(p) => { if (review?.projectId === p.id) return; setPlanningId(null); setResume(null); setReview(draftOf(p)) }}
        onBack={() => { setPlanningId(null); setResume(null); setReview(null); navigate('code') }}
        // The composer is another route, so leaving unmounts this section and its planning state.
        onCancel={async () => {
          const to = await cancelPlanningToEdit(walkId)
          if (to === null) return false
          invalidateKeys('code:projects'); navigate(to)
          return true
        }}
        onStop={async () => {
          if (!(await stopLoop(walkId))) return false
          // The stopped loop's own page (the cockpit), which says it stopped.
          invalidateKeys('code:projects'); setPlanningId(null); setResume(null); setReview(null); navigate(`code/${walkId}`)
          return true
        }} />} />
  }

  if (seg === 'history') {
    return <CodeListPage onCreate={() => navigate('code')} onOpen={(id) => navigate(`code/${id}`)} />
  }

  if (seg) {
    // The cockpit shows its own loader while it fetches the project, so a deep-link
    // to a still-pre-launch project briefly shows that loader, then the resume probe
    // (above) re-routes it to the walkthrough / Plan Review. A cockpit that shows such a
    // project meanwhile says it hasn't started yet.
    return <CodeCockpitPage key={seg} id={seg} navigate={navigate}
      // A status its own read or stream brings in that belongs on the walkthrough or Plan Review
      // (the read above failed, or the project went back to planning): read it here again.
      onStatus={(s) => { if (s === 'intake' || s === 'planning' || s === 'review') probeAgain() }}
      onBack={() => navigate('code/history')}
      // Invalidate the cached project list BEFORE navigating to it — else the SWR cache
      // paints the just-deleted project as a ghost row (clickable → "no longer exists")
      // until the next 6s poll. The list's own delete already does this via load(); the
      // cockpit-delete path didn't.
      onDeleted={() => { invalidateKeys('code:projects'); navigate('code/history') }}
      // "New target" reuses this project's codebase → the unified composer, pre-set to
      // Code with the workspace pre-bound (the reuse-workspace flow, folded into #/loop).
      onNewTarget={(ws) => navigate(`loop?kind=code&ws=${encodeURIComponent(ws)}`)}
      onOpenProject={(pid) => navigate(`projects/${pid}`)}
      onStartNew={() => navigate('code')}
      query={query} setQuery={setQuery} />
  }

  // bare #/code (and any non-detail seg) → redirected to #/loop (handled above → null).
  return null
}

// Code-kind field accessors over the unified Loop: the SDLC entry_stage/project_kind
// live in kind_config; the stage plan + per-stage status are the unified plan/
// phase_status. Centralized here so the list rows read cleanly off one Loop shape.
const kindCfg = (p: Loop): Record<string, unknown> => (p.kind_config || {}) as Record<string, unknown>
const entryStage = (p: Loop): string => String(p.kind_config?.entry_stage ?? '')
const projectKind = (p: Loop): string => String(p.kind_config?.project_kind ?? '')
const stagePlan = (p: Loop): LoopPhase[] => (p.plan ?? []) as LoopPhase[]
const stageStatus = (p: Loop): Record<string, string> => (p.phase_status ?? {}) as Record<string, string>

// A COMPLETE project whose stop_reason names a ceiling rather than 'done' finished
// NON-genuinely (budget/deadline/cost exhaustion) → the synthetic 'ended_early' (warn tone
// + label), so it doesn't read as an identical green "Completed". Shared helper so the
// distinction matches everywhere.
const effectiveStatus = (p: Loop): string => effectiveLoopStatus(p.status, p.stop_reason, p.held)

// Pill tone for the list rows — the shared map (18% bg for a touch more presence in
// a scanned list). needs_input/review/ready=info, blocked/stagnant/ended_early=warn,
// running/intake/planning=primary; the rest neutral.
const statusPill = (status: string): React.CSSProperties => loopStatusTone(status, 18)

// Attention-priority order for the list: projects waiting on the USER come
// first, then actively running, then idle/pre-launch, then finished. The API
// returns newest-first; this re-tiers so an actionable project never sits buried
// below older finished ones. Lower rank = higher in the list.
const STATUS_RANK: Record<string, number> = {
  needs_input: 0, blocked: 1, stagnant: 2, failed: 3,    // need the user
  running: 4, planning: 5, intake: 6,        // in flight (planner/classifier actively working)
  paused: 7,                                 // in flight, deactivated
  review: 8, ready: 9,                        // pre-launch (awaiting the user's launch)
  complete: 10, stopped: 11,                  // terminal
}
const _RANK_FALLBACK = 12  // unknown/future status → sorts AFTER everything known
function byAttention(a: Loop, b: Loop): number {
  const ra = STATUS_RANK[a.status] ?? _RANK_FALLBACK, rb = STATUS_RANK[b.status] ?? _RANK_FALLBACK
  if (ra !== rb) return ra - rb
  return (b.created_at ?? 0) - (a.created_at ?? 0)  // newest-first within a tier
}

// A brownfield project that hasn't launched yet and has no workspace bound can't
// start — the cockpit prompts for one, but flag it on the list row too.
function needsWorkspace(p: Loop): boolean {
  return projectKind(p) === 'brownfield' && !p.workspace_dir && (p.status === 'ready' || p.status === 'review')
}

// Status filter (mirrors the Goal Loop list's Active/All/Needs-you/Done): a
// growing project list stays scannable by lifecycle, not just findable by name.
type CodeFilter = 'active' | 'attention' | 'all' | 'done'
const _ACTIVE_ST = ['running', 'planning', 'intake', 'paused']
const _ATTENTION_ST = ['needs_input', 'blocked', 'stagnant', 'failed', 'review', 'ready']
const _DONE_ST = ['complete', 'stopped']
function matchesFilter(p: Loop, f: CodeFilter): boolean {
  return f === 'all' ? true
    : f === 'active' ? _ACTIVE_ST.includes(p.status)
    : f === 'attention' ? _ATTENTION_ST.includes(p.status)
    : _DONE_ST.includes(p.status)  // done
}

/** Minimal project list (full board/search lands with the cockpit cycle). */
function CodeListPage({ onCreate, onOpen }: { onCreate: () => void; onOpen: (id: string) => void }) {
  // Cached list (instant paint on revisit) that still polls — persist:false so the
  // live build status + stage progress never go stale across a hard reload.
  // Don't swallow a failed list load into [] — that rendered the "No code projects
  // yet" empty state on a transient 5xx / gateway blip / network drop, a FALSE-empty
  // that hid the user's real projects (and could prompt them to recreate work they
  // already have). Let useQuery capture the error; render a distinct, retryable
  // error state below. data stays undefined on a first-load failure (→ the error
  // branch), and a prior successful list stays shown if a later poll fails.
  const { data: projects, error: loadErr, refresh } = useQuery('code:projects', () => api.uLoops({ kind: 'code' }), { persist: false })
  // After a mutation, revalidate against the changed list.
  const load = () => { invalidateKeys('code:projects'); refresh() }
  // The project we're choosing a workspace for (from the 'needs workspace' pill) —
  // lets the user resolve the brownfield blocker without opening the cockpit.
  const [pickFor, setPickFor] = useState<Loop | null>(null)
  // Name/stage/kind search — matches the nav-search every other list page now has,
  // so a growing project list stays findable.
  const [q, setQ] = useState('')
  // Lifecycle filter (Active / Needs you / All / Done) — parity with the Goal Loop
  // list so a long project list is scannable by state, not just searchable by name.
  const [filter, setFilter] = useState<CodeFilter>('all')
  // A transient error from a list-level mutation (delete / workspace-pick) — surfaced
  // in an inline banner instead of the old silent .catch(){} so a failed action
  // (worker gone, bad dir, 5xx) tells the user why nothing changed.
  const [actionErr, setActionErr] = useState<string | null>(null)

  // Hoisted out of the body's IIFE so the controls bar and the rows read the SAME list: the
  // announcement's count is `shown.length`, not a second filter chain that could drift from it.
  const needle = q.trim().toLowerCase()
  const shown = (projects ?? [])
    .filter((p) => matchesFilter(p, filter))
    // Include the human status label in the haystack so a user can find a
    // project by state ("failed", "running", "needs you", "ended early") —
    // not just by name/stage/kind. effectiveStatus surfaces the synthetic
    // 'ended_early' so that's searchable too.
    .filter((p) => {
      if (!needle) return true
      const es = effectiveStatus(p)
      return `${p.name} ${entryStage(p)} ${sdlcStageLabel(entryStage(p))} ${projectKind(p)} ${es} ${loopStatusLabel(es)}`.toLowerCase().includes(needle)
    })
    .slice().sort(byAttention)
  // Live-refresh while away (skips when the tab is hidden) so a running build's
  // status + stage progress update without a manual reload. Gated on a live project:
  // a list of only finished projects never changes, so pass null to disable polling
  // (no point hammering the API every 6s for static data) until a live one appears.
  const codeHasLive = (projects ?? []).some((p) => !['complete', 'stopped', 'failed'].includes(p.status))
  useVisiblePoll(refresh, codeHasLive ? 6000 : null)

  // A project at work (running, or still planning) can be stopped from its row: a planner that
  // runs on had no way to be stopped from anywhere it showed as working.
  async function stop(p: Loop) {
    setActionErr(null)
    if (await stopLoop(p.id)) load()
  }

  async function del(p: Loop) {
    setActionErr(null)
    // A row the store can't open has no workspace, branches or kept work of its own: its Delete
    // removes that row alone, and the dialog says only that.
    if (p.broken) {
      if (!(await confirmDelete('project', p.name, { body: p.broken }))) return
      try { await api.deleteULoop(p.id) }
      catch (e) { setActionErr(`Couldn't delete that project: ${(e as Error).message || 'unknown error'}`) }
      load()
      return
    }
    // Through the shared delete ritual: confirmDelete composes the identical
    // title/danger/label, so hand-rolling confirm() here was drift, not a design choice.
    // The custom body stays — it carries the destruction warning `confirmDelete` has no room for.
    //
    // 🔴 THAT BODY USED TO BE BUILT HERE, and byte-identically again in `CodeCockpitPage` — which is
    // how both copies came to promise "your workspace folder and its files are left untouched" while
    // the handler force-deleted `pclaw/task-*` branches from the user's repo. One owner now:
    // `codeMeta.codeDeleteBody`, whose doc comment carries the full chain.
    // The dialog names the work an ended run kept unmerged, which the delete discards.
    const kept = p.workspace_dir ? await api.uLoopKeptWork(p.id).then((r) => r.kept, () => []) : []
    if (!(await confirmDelete('project', p.name, { body: codeDeleteBody(p, kept) }))) return
    try { await api.deleteULoop(p.id) }
    catch (e) { setActionErr(`Couldn't delete that project: ${(e as Error).message || 'unknown error'}`) }
    load()
  }

  // done-stages / total, for an at-a-glance progress sense. For a LIVE project, also
  // name the stage in play (first not-done) — "2/4 stages · Implementation" — so the
  // list conveys WHAT's happening now, not just how far along (parity with the Goal
  // list's live cycle position). The active-stage label is humanized like everywhere.
  const progress = (p: Loop) => {
    const plan = stagePlan(p)
    const total = plan.length
    if (!total) return ''
    const ss = stageStatus(p)
    const done = Object.values(ss).filter((s) => s === 'done').length
    const base = `${done}/${total} stages`
    // Name the stage in play (first not-done) for any MID-RUN state — not just running.
    // A blocked / needs_input / stagnant / paused project is stalled AT a stage, and
    // that's exactly what the user needs to see in the list to triage where it's stuck
    // ("2/4 stages · Implementation"). Pre-launch + terminal states show the bare count
    // (no single stage is "in play" there).
    // Exactly the backend's ACTIVE_STATUSES — the one set, not a fourth hand-written copy.
    if (!ACTIVE_LOOP_STATUSES.has(p.status) || done >= total) return base
    // Key via the SHARED `phaseKey` (`loopPhases.PHASE_KEY_FIELDS`) — the backend's own
    // resolution: a stageless-but-titled row (stage==='') is keyed by its TITLE. A plain
    // nullish `??` kept the empty stage → keyed by '' → the stage_status lookup missed, so a
    // project with a stageless row showed the wrong stage-in-play. This used to be spelled
    // out here, one of four copies that had already drifted apart (issue 494).
    const active = plan.find((s) => (ss[phaseKey(s)] ?? 'pending') !== 'done')
    const name = active ? String(active.title || active.stage || '') : ''
    return name ? `${base} · ${sdlcStageLabel(name)}` : base
  }

  return (
    <div className="relative flex h-full flex-col overflow-hidden">
      <TopBar
        left={<div className="flex items-center gap-2"><Code2 size={18} className="text-primary" /><span data-type="title-l" className="text-on-surface">Code projects</span></div>}
        // The search and the lifecycle filter, once there are projects, then New project last.
        right={<HeaderActions>
          {!!projects?.length && <HeaderSearch value={q} onChange={setQ} placeholder="Search projects" />}
          {!!projects?.length && (
            <HeaderFilter sections={[{
              title: 'Show', value: filter, defaultKey: 'all',
              onChange: (k) => setFilter(k as CodeFilter),
              options: [
                { key: 'all', label: 'All projects', count: projects!.length },
                { key: 'active', label: 'Active', count: projects!.filter((p) => matchesFilter(p, 'active')).length },
                { key: 'attention', label: 'Needs you', count: projects!.filter((p) => matchesFilter(p, 'attention')).length },
                { key: 'done', label: 'Done', count: projects!.filter((p) => matchesFilter(p, 'done')).length },
              ],
            } satisfies FilterSectionDef]} />
          )}
          <HeaderControl icon={Plus} label="New project" onClick={onCreate} variant="primary" priority="primary" />
        </HeaderActions>} />
      {!!projects?.length && (
        // No loading guard here on purpose: this announcement renders only inside
        // `!!projects?.length`, so by the time it exists the list has arrived and is non-empty. The
        // siblings in `AppsSection` and `ToolsPage` DO need one, because they render during their
        // skeleton.
        <ListStatus results={{ count: shown.length, noun: 'projects', active: !!needle || filter !== 'all' }} />
      )}
      {/* Inline error for a failed list-level action (delete / workspace-pick) —
          dismissible; replaces the old silent .catch(){}. */}
      {actionErr && (
        <InlineError icon className="mx-l mt-2" onDismiss={() => setActionErr(null)}>{actionErr}</InlineError>
      )}
      <div className="min-h-0 flex-1 overflow-y-auto px-l py-l">
        <div className="mx-auto w-full">
          {projects === undefined && loadErr ? (
            // First-load failure — distinct from a genuine empty list. This surface WROTE the
            // pattern; it now uses the shared primitive so the other 100+ useQuery
            // consumers can adopt one form instead of re-deriving it.
            <LoadError what="projects" error={loadErr} onRetry={load} />
          ) : projects === undefined ? (
            <ListSkeleton rows={6} what="projects" />
          ) : projects.length === 0 ? (
            <EmptyState
              icon={Code2}
              title="No code projects yet"
              hint="Describe an SDLC task — an idea, a spec, a task list, or a bugfix — and an agent will detect its stage, plan the work, and execute it in a workspace."
              action={{ label: 'Start a project', onClick: onCreate, icon: Plus }}
            />
          ) : (() => {
            // The canonical no-match shape (emptyStateNoMatch's rule) instead of the bare
            // centered sentence this list kept after its siblings were swept: shared icon/
            // title/hint rhythm, and an escape that names the control that narrowed —
            // clearing the SEARCH when the search did it, widening the FILTER otherwise.
            if (shown.length === 0) return (
              needle ? (
                <EmptyState
                  icon={Search}
                  title={`No projects match “${q.trim()}”`}
                  hint={`You have ${(projects ?? []).length} project${(projects ?? []).length === 1 ? '' : 's'} — just none matching the search.`}
                  action={{ label: 'Clear search', onClick: () => setQ('') }}
                />
              ) : (
                <EmptyState
                  icon={Filter}
                  title="No projects in this view"
                  hint={`You have ${(projects ?? []).length} project${(projects ?? []).length === 1 ? '' : 's'} — just none in this view.`}
                  action={{ label: 'View all projects', onClick: () => setFilter('all') }}
                />
              )
            )
            return (
            <div className="flex flex-col gap-2">
              {shown.map((p) => (
                // role=button (not <button>) so the nested action buttons (needs-
                // workspace, delete) are valid HTML and their clicks don't bubble to
                // the row's open-navigation.
                // Enter/Space open the row only when the ROW has focus: one pressed on a control
                // inside it (Stop, Delete, needs workspace) is that control's, and it used to be
                // swallowed here (`preventDefault`) and open the project instead.
                <div key={p.id} role={p.broken ? undefined : 'button'} tabIndex={p.broken ? undefined : 0} onClick={p.broken ? undefined : () => onOpen(p.id)}
                  onKeyDown={p.broken ? undefined : (e) => { if (e.target === e.currentTarget && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); onOpen(p.id) } }}
                  className="group flex cursor-pointer items-center gap-3 rounded-xl border border-outline-variant/50 bg-surface-container/60 px-4 py-3 text-left transition-colors hover:bg-surface-high">
                  <Code2 size={16} className="shrink-0 text-on-surface-low" />
                  <div className="min-w-0 flex-1">
                    <div data-type="body-m" className="truncate text-on-surface">{p.name}</div>
                    <div data-type="caption" className="truncate text-on-surface-low">{p.broken ?? `${sdlcStageLabel(entryStage(p))} · ${projectKind(p)}${progress(p) ? ` · ${progress(p)}` : ''}`}</div>
                  </div>
                  {/* A brownfield project that's pre-launch with no workspace can't start
                      until one is chosen — flag it on the row AND let the user fix it
                      in place (opens the workspace picker) without entering the cockpit. */}
                  {needsWorkspace(p) && (
                    <button type="button" onClick={(e) => { e.stopPropagation(); setPickFor(p) }}
                      data-type="caption" className="shrink-0 inline-flex items-center gap-1 rounded-pill px-2 py-0.5 transition-colors hover:brightness-110"
                      style={{ background: 'color-mix(in srgb, var(--color-warn) 16%, transparent)', color: 'var(--color-warn)' }}
                      title="Choose a workspace folder before this project can start">
                      <FolderOpen size={11} /> needs workspace
                    </button>
                  )}
                  {(p.status === 'running' || p.status === 'planning' || p.status === 'intake') && <Loader2 size={12} className="shrink-0 animate-spin text-primary" />}
                  {canStopLoop(p.status) && (
                    <Button variant="ghost" size="xs" className="shrink-0 gap-xs"
                      onClick={(e) => { e.stopPropagation(); void stop(p) }}>
                      <Square size={11} /> Stop
                    </Button>
                  )}
                  {(() => { const es = effectiveStatus(p); return (
                    // Show the reason on hover for ANY status that carries one — blocked
                    // (the stall-pause explanation), failed, and the synthetic ended_early
                    // — so the user can triage which project needs them without opening it.
                    <span data-type="caption" className="shrink-0 rounded-pill px-2 py-0.5" style={statusPill(es)}
                      title={p.error_message || undefined}>{loopStatusLabel(es)}</span>
                  ) })()}
                  {/* focus-visible:opacity-100 so a keyboard user who tabs to Delete can
                      actually see it — a hover-only reveal hid this destructive action
                      from keyboard + touch entirely (matches LoopPlanReview's pattern). */}
                  <SquareIconButton icon={Trash2} tone="danger" label="Delete project"
                    onClick={(e) => { e.stopPropagation(); del(p) }}
                    className="shrink-0 opacity-0 transition-opacity group-hover:opacity-100 hover-none:opacity-100 focus-visible:opacity-100" />
                </div>
              ))}
            </div>
            )
          })()}
        </div>
      </div>
      {pickFor && (
        <WorkspacePicker mode="brownfield" onClose={() => setPickFor(null)}
          onPick={async (dir) => {
            const id = pickFor.id
            setPickFor(null); setActionErr(null)
            // Surface a failed bind (dir vanished, permission, 5xx) — a silent catch
            // left the 'needs workspace' pill stuck with no explanation.
            try { await api.updateULoop(id, { workspace_dir: dir }) }
            catch (e) { setActionErr(`Couldn't set the workspace: ${(e as Error).message || 'unknown error'}`) }
            load()
          }} />
      )}
    </div>
  )
}
