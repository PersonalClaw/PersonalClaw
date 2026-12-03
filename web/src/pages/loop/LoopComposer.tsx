import { useEffect, useRef, useState } from 'react'
import { reportingWrite } from '../../app/reportingWrite'
import { motion } from 'framer-motion'
import { ListChecks, Palette, Link as LinkIcon, Paperclip, X, FolderGit2 } from 'lucide-react'
import { DesignSystemPreview } from '../loops/DesignSystemPreview'
import { TopBar } from '../../ui/TopBar'
import { HeaderActions, HeaderControl } from '../../ui/HeaderActions'
import { Segmented } from '../../ui/Segmented'
import { ProjectPicker } from '../../ui/ProjectPicker'
import { useDefaultProject } from '../../lib/defaultProject'
import { ClawMark } from '../../ui/ClawMark'
import { ComposerStage } from '../../ui/ComposerStage'
import { DotGlow } from '../../ui/DotGlow'
import { spring } from '../../design/motion'
import { api, isCreatedLoopRun, transcriptionFailure, type Granularity, type LoopCreateResult, type LoopKind, type LoopReport } from '../../lib/api'
import { notify } from '../../app/appSdk'
import { optimizeFailure, optimizeOutcome } from '../../ui/composer/optimizeOutcome'
import { ComposerNoticeLine, useComposerNotice } from '../../ui/composer/ComposerNotice'
import { TranscriptionRefused } from '../../ui/composer/useMicRecorder'
import { classifyFailure } from './classifyFailure'
import type { ComposerControls } from '../../ui/composer/types'
import { LoopRuntimePill } from './LoopRuntimePill'
import { DEFAULT_REPORT, LoopReportPill } from './LoopReportPill'
import { isRunBackedKind } from '../../lib/loopMode'
import { LoopBoundary } from './LoopBoundary'
import { ON_PERSONALCLAW, runtimeFields, type LoopRuntime } from './loopRuntime'

/** The ONE Loop front door — a single composer with a kind slider (General / Goal /
 *  Code / Design) + an optional project chooser. The slider drives which kind is
 *  classified + created; on send the loop is created pre-run and the host routes it
 *  into that kind's planning/cockpit (every kind shares the unified plan walkthrough
 *  + cockpit). Project binding is OPTIONAL — defaults to the active project if one is
 *  set, else none (a project-less loop picks a workspace later, like Code today).
 *  Replaces the separate Goal + Code composer pages. */

const KINDS: { id: LoopKind; label: string; blurb: string }[] = [
  { id: 'general', label: 'General', blurb: 'A generic iterative task — loop until done.' },
  { id: 'goal', label: 'Goal', blurb: 'Research + action toward a goal — verifiable, open-ended, or monitoring.' },
  { id: 'code', label: 'Code', blurb: 'SDLC work in a codebase — staged plan, gated execution, mini-IDE.' },
  { id: 'research', label: 'Research', blurb: 'Deep web research — evolving subtopics, search + fetch, synthesized into a report in the manner you ask for.' },
  { id: 'design', label: 'Design', blurb: 'Build a design system — tokens, components, live canvas, exports.' },
]

const COMPOSER_CONTROLS: ComposerControls = { agent: false, model: false, reasoning: false, attach: false, mic: true, optimize: true }
const GRANULARITIES: Granularity[] = ['quick', 'balanced', 'exhaustive', 'forever']
/** What the picker's empty option means for each kind: a code session makes its own project, named
 *  from its task; a goal loop does when its plan has sub-goals to split; the others make none. */
export const OWN_PROJECT: Record<LoopKind, string> = {
  code: 'Its own project (named from the task)',
  goal: 'Its own project (if its plan has sub-goals)',
  research: 'No project',
  design: 'No project',
  general: 'No project',
}

const PLACEHOLDER: Record<LoopKind, string> = {
  general: 'Describe the iterative task…',
  goal: 'Describe the goal — a report, a green build, an investigation…',
  code: 'Describe the coding task — an idea, a spec, a bugfix, a refactor…',
  research: 'Describe what to research — and how you want the report (structure, depth, manner)…',
  design: 'Describe the design system you want to build…',
}
const HEADLINE: Record<LoopKind, string> = {
  general: 'What do you want to iterate on?',
  goal: 'What do you want to accomplish?',
  code: 'What do you want to build?',
  research: 'What do you want to research?',
  design: 'What do you want to design?',
}

/** Minimum task length per kind (mirrors each classify route's floor). */
const MIN_CHARS = 12

/** Classify a design attachment's filename → its design_input `type` (so the planner's
 *  brief tells it how to consume each). Mirrors design_plan_briefs' input types. */
function designInputType(name: string): string {
  const ext = (name.split('.').pop() || '').toLowerCase()
  if (['png', 'jpg', 'jpeg', 'gif', 'webp', 'svg', 'avif', 'bmp'].includes(ext)) return 'image'
  if (['mp4', 'mov', 'webm', 'm4v', 'avi'].includes(ext)) return 'video'
  if (['html', 'htm'].includes(ext)) return 'html'
  if (['jsx', 'tsx', 'js', 'ts'].includes(ext)) return 'react'
  if (ext === 'md') return 'design_md'
  return 'file'
}

/** Accept filter for the design attachment picker. */
const DESIGN_ACCEPT = '.png,.jpg,.jpeg,.gif,.webp,.svg,.avif,.bmp,.mp4,.mov,.webm,.m4v,.html,.htm,.jsx,.tsx,.js,.ts,.md'

export function LoopComposer({ onCreated, onHistory, initialProjectId, initialKind, initialWorkspace, initialTask, initialAttended, suggestsUnattended, initialCodebase, initialRuntime }: {
  // Hand the CREATE RESPONSE + its kind to the host, which routes into the kind's
  // planning walkthrough (non-minimal rigor) or straight to the cockpit.
  //
  // The whole response, not an id, because `POST /api/loops` answers two shapes: a ported
  // kind gets a run that is already driving, and an id alone cannot tell the host
  // which one it holds — it would start a plan session against a run id and navigate to a
  // loop cockpit with nothing in it.
  onCreated: (created: LoopCreateResult, kind: LoopKind, planning: boolean) => void
  onHistory: () => void
  // Optional preselected project + kind + a directly-supplied workspace to reuse
  // (Code's "New target" deep-links here with the source loop's workspace_dir + code
  // kind, so the new target operates on the same codebase without re-picking).
  initialProjectId?: string
  initialKind?: LoopKind
  initialWorkspace?: string
  // What was typed for a loop whose planning was cancelled to edit it ("Cancel and edit the
  // task"): its task, its Mode, the codebase path typed for it and what it runs on come back
  // with it (`editTask.composerRouteFor`).
  initialTask?: string
  initialAttended?: boolean
  /** A link asked for Unattended by its word alone: said, never picked (`LoopSection`). */
  suggestsUnattended?: boolean
  initialCodebase?: string
  initialRuntime?: LoopRuntime
}) {
  const composerRef = useRef<HTMLDivElement>(null)
  const [kind, setKind] = useState<LoopKind>(initialKind ?? 'goal')
  const [task, setTask] = useState(initialTask ?? '')
  const [focused, setFocused] = useState(false)
  const [busy, setBusy] = useState(false)
  const [granularity, setGranularity] = useState<Granularity>('balanced')
  // Attended unless the route brings back an Unattended loop's Mode: a loop runs on a
  // standing grant only once its owner picks Unattended on the footer pill.
  const [attended, setAttended] = useState(initialAttended ?? true)
  // How a goal loop reports (#3824), asked once here: only its outcome unless the owner says otherwise.
  const [report, setReport] = useState<LoopReport>(DEFAULT_REPORT)
  // What the loop's planner and workers run on — PersonalClaw unless she picks an agent CLI here.
  // Settings → Agent defaults' Default agent is a CHAT's default and never reaches a loop: a loop
  // moves onto another program only when it is chosen for that loop.
  const [runtime, setRuntime] = useState<LoopRuntime>(initialRuntime ?? ON_PERSONALCLAW)
  // Scratch-workspace lifecycle: when on, the loop's own dir is reclaimed after it
  // completes (its report is graduated to Artifacts first). Off = keep (default).
  const [scratch, setScratch] = useState(false)
  const [projectKind, setProjectKind] = useState<'greenfield' | 'brownfield'>(initialCodebase ? 'brownfield' : 'greenfield')
  // Seeded from the deep-linked project, else the user's DEFAULT project (an account setting).
  // The default can land after the first render (its first-ever read), so it is applied when it
  // arrives — unless the user has already chosen here, which always wins. Picking a project here
  // scopes this loop; it does not move the default (see `lib/defaultProject`).
  const { defaultProjectId } = useDefaultProject()
  const [projectId, setProjectId] = useState(initialProjectId || defaultProjectId)
  const projectChosen = useRef(!!initialProjectId)
  useEffect(() => {
    if (!projectChosen.current && defaultProjectId) setProjectId(defaultProjectId)
  }, [defaultProjectId])
  // A Code loop can reuse a bound codebase: a directly-supplied workspace (the "New
  // target" reuse flow) wins; else inherit the picked project's workspace_dir. Either
  // flips to brownfield so the new target operates on the same repo without re-picking.
  // '' when none / non-Code; the workspace is otherwise chosen later on Plan Review.
  const [inheritedWs, setInheritedWs] = useState(initialWorkspace || '')
  // Brownfield Code loop with NO project-inherited workspace: the user types the
  // codebase path here. Without this, a brownfield loop created off the default flow
  // (no project bound + minimal rigor skips Plan Review, where the workspace is
  // otherwise picked) lands with an empty workspace_dir and can't touch any files.
  const [brownfieldWs, setBrownfieldWs] = useState(initialCodebase ?? '')
  const [optimizing, setOptimizing] = useState(false)
  // What failed — a microphone refused, a task the classifier or validation refused, a create
  // that did not go through. It stays until dismissed or the next send, as the chat's does.
  const notice = useComposerNotice()
  const [previewDesignSystem, setPreviewDesignSystem] = useState(false)
  // Design multi-modal intake: a reference URL + file attachments (image/video/
  // html/react/DESIGN.md). Persisted as kind_config.design_inputs + uploaded into the
  // loop's files dir so the design-pass planner works through each.
  const [designUrl, setDesignUrl] = useState('')
  const [designFiles, setDesignFiles] = useState<File[]>([])

  // `initialKind` seeds the slider, but a deep-link that arrives while the composer is
  // ALREADY mounted (e.g. #/code redirecting to #/loop?kind=code) only changes the prop —
  // so sync it, or the preselect is silently ignored for the life of the mount.
  useEffect(() => { if (initialKind) setKind(initialKind) }, [initialKind])

  useEffect(() => {
    if (kind !== 'code') { setInheritedWs(''); return }
    if (initialWorkspace) { setInheritedWs(initialWorkspace); setProjectKind('brownfield'); return }
    if (!projectId) { setInheritedWs(''); return }
    let alive = true
    api.project(projectId).then((pr) => {
      if (!alive) return
      const dir = (pr?.workspace_dir || '').trim()
      setInheritedWs(dir)
      if (dir) setProjectKind('brownfield')
    }).catch(() => { if (alive) setInheritedWs('') })
    return () => { alive = false }
  }, [projectId, kind, initialWorkspace])

  async function optimize() {
    const t = task.trim()
    if (!t || optimizing) return
    setOptimizing(true)
    // #277: the one-line version of this swallowed BOTH non-rewrite answers — `changed:false`
    // fell out of the `if`, a thrown request fell into an empty `catch`. This is the surface the
    // report was filed from (a 514-char prompt, ~15s spinner, byte-identical text, clean console).
    try {
      const out = optimizeOutcome(await api.optimizePrompt(t, ''))
      if (out.kind === 'rewritten') setTask(out.optimized)
      else notify(out.message, out.level)
    }
    catch (e) { const f = optimizeFailure(e); notify(f.message, f.level) }
    finally { setOptimizing(false) }
  }
  // A recording that did not become text says why, as the chat composer's does; this dropped it
  // with nothing said, so a microphone that "worked" left the task box empty.
  async function transcribe(blob: Blob, opts?: { seconds?: number; signal?: AbortSignal }): Promise<string> {
    // A failure is said once, here, and refused, so the composer keeps the recording for a retry.
    const r = await api.transcribeAudio(blob, { seconds: opts?.seconds, signal: opts?.signal })
    const failed = transcriptionFailure(r)
    if (failed) { notice.showError(failed); throw new TranscriptionRefused(failed) }
    return r.text ?? ''
  }

  async function submit() {
    if (task.trim().length < MIN_CHARS || busy) return
    setBusy(true); notice.clear()
    try {
      // #3470: keep the rejection. The backend authors a remediation for the case that
      // actually happens here (409 `model_unresolved` names Settings → Models), so the
      // handler relays it rather than substituting a shorter question of its own.
      const cls = await api.classifyULoop(kind, task.trim()).catch((e) => {
        notice.showError(classifyFailure(e)); return null
      })
      if (!cls) { setBusy(false); return }
      // Build the unified create body: spine fields at top level, kind-specific in
      // kind_config (the classify result's kind_config round-trips; we layer the
      // composer's choices over it). Goal: granularity. Code: project_kind.
      const kc: Record<string, unknown> = { ...(cls.kind_config ?? {}) }
      if (kind === 'goal') kc.granularity = granularity
      if (kind === 'code') kc.project_kind = projectKind
      // Design multi-modal intake: record the reference URL + each attachment as a
      // {type, ref} input. Files upload into the loop's files dir AFTER create (below);
      // ref is the filename the planner reads from its cwd. URL ref is the URL itself.
      if (kind === 'design') {
        const inputs: { type: string; ref: string }[] = []
        if (designUrl.trim()) inputs.push({ type: 'url', ref: designUrl.trim() })
        for (const f of designFiles) inputs.push({ type: designInputType(f.name), ref: f.name })
        if (inputs.length) kc.design_inputs = inputs
      }
      const body: Record<string, unknown> = {
        kind,
        task: task.trim(),
        name: (cls.title || '').trim() || task.trim().slice(0, 60),
        plan: cls.plan ?? [],
        summary: cls.summary ?? '',
        intake_rigor: cls.intake_rigor ?? 'grill',
        execution: cls.execution ?? 'solo',
        roster: cls.roster ?? [],
        strategy_id: cls.strategy_id ?? 'orchestrator',
        max_cycles: kind === 'goal' && granularity === 'forever' ? 0 : 30,
        attended,
        ...(!isRunBackedKind(kind) ? { report } : {}),
        auto_teardown_on_complete: scratch,
        project_id: projectId,
        ...runtimeFields(runtime),
        // A Code loop on a brownfield project inherits the project's bound codebase
        // (reuse-workspace); else the user's typed brownfield path; else the workspace
        // is picked later on Plan Review (only reachable at non-minimal rigor).
        ...(kind === 'code' && (inheritedWs || (projectKind === 'brownfield' && brownfieldWs.trim()))
          ? { workspace_dir: (inheritedWs || brownfieldWs.trim()) } : {}),
        success_criteria: cls.success_criteria || null,
        skill_ids: cls.suggested_skill_ids ?? [],
        workflow_ids: cls.suggested_workflow_ids ?? [],
        kind_config: kc,
      }
      const v = await api.validateULoop(body).catch(() => null)
      if (v && !v.can_start) { notice.showError((v.errors ?? ['Validation failed']).join(' · ')); setBusy(false); return }
      const created = await api.createULoop(body)
      // Upload design attachments into the loop's files dir so the design-pass planner
      // (cwd'd there) can read them. Best-effort: a failed upload shouldn't block launch
      // — the planner still has the URL + prompt + the input list in its brief.
      //
      // A run-backed create has no files dir because it has no loop row; `design` is not a
      // ported kind, so the narrowing is what proves that rather than an assumption — if
      // `design` is ported later this reads as "no dir", which is the truth, and the upload
      // is skipped instead of writing into a path that does not exist.
      const filesDir = isCreatedLoopRun(created) ? '' : created.files_dir
      if (kind === 'design' && designFiles.length && filesDir) {
        // 🪤 "Best-effort" was right about NOT BLOCKING and wrong about not telling. A failed upload
        // launches the design pass without the reference images the user attached, so the planner
        // works from the URL and prompt alone and produces a pass that ignored them — with no sign
        // anything was lost. Reporting keeps the documented decision (launch proceeds) and removes
        // the silence, which is the only part that was a defect.
        await reportingWrite(`upload ${designFiles.length === 1 ? 'that file' : `those ${designFiles.length} files`}`,
          () => api.fileUpload(filesDir, designFiles))
      }
      // Non-minimal rigor → the stepwise planning walkthrough; minimal → straight to
      // the cockpit (the host starts it). The kind drives which screens render.
      onCreated(created, kind, (cls.intake_rigor ?? 'grill') !== 'minimal')
    } catch (e) {
      notice.showError((e as Error).message || 'Could not create the loop'); setBusy(false)
    }
  }

  const cur = KINDS.find((k) => k.id === kind)!

  const headerControls = (
    // Composer knobs (project + kind-specific Segmenteds) live in the TopBar's left
    // (flex-1 min-w-0) slot. On a narrow header the widest control (the 4-option
    // granularity dial) self-collapses to a compact pill+menu (Segmented collapse='menu'),
    // so the row stops needing a horizontal scroll; min-w-0 makes the flex bound bite and
    // shrink-0 keeps each control its natural size.
    //
    // 🪤 ONE control collapsing was not enough. Measured at 390px: this row rendered **691px**
    // of content into a 390px viewport, so `ux-audit` reported clipped text (691>390), the
    // "Unattended" label at **1.48:1** where it ran under the frosted shell-corner chrome, and
    // axe `[serious] target-size` on the granularity dial. Every control here is `shrink-0` by
    // design (they must keep their natural size), so the row can only fit by each wide control
    // having its OWN collapse strategy — which only the granularity dial had.
    <div className="flex min-w-0 items-center gap-s [&>*]:shrink-0">
      <ProjectPicker value={projectId} onChange={(id) => { projectChosen.current = true; setProjectId(id) }} disabled={busy}
        emptyLabel={OWN_PROJECT[kind]} emptyHint="" emptyMakesProject={kind === 'code' || kind === 'goal'} />
      {/* Goal-only: the stop-granularity dial. 4 options → collapses to a menu when narrow. */}
      {kind === 'goal' && (
        <Segmented ariaLabel="Granularity" disabled={busy} collapse="menu" value={granularity} onChange={(v) => setGranularity(v as Granularity)}
          options={GRANULARITIES.map((g) => ({ key: g, label: g.charAt(0).toUpperCase() + g.slice(1) }))} />
      )}
      {/* Code-only: greenfield vs an existing codebase (workspace is picked on Plan Review).
          🔴 THE ACTIVE OPTION USED TO PAINT THE SAME WORDS AS THE CONTROL BESIDE IT. Measured on
          `#/code` against the live gateway: `ProjectPicker`'s idle trigger paints "New project", and
          this tab painted "New project" too — **12px apart at 1440px** (picker x=240..372, tab
          x=384..483), and **8px apart at 1024px and 640px**, where this Segmented has collapsed to a
          pill so the two are the same shape as well as the same text. Two controls, one row, adjacent,
          identical words, unrelated jobs: one chooses WHICH project the work attaches to, the other
          whether there is a codebase to attach to at all.
          The accessible tree was already fixed — `ProjectPicker` announces "Project: New project" and
          this group announces "Project kind" (see ui/composer/pillDimension.test.tsx, whose own
          comment records that pass as "a naming fix, not a redesign" and deliberately left the visible
          label alone). This is the other half: what a SIGHTED user reads.
          The picker is not the side that moves: its label is product vocabulary the backend honours
          ("New project (auto-named)" — it auto-creates one). So this option is reworded instead.
          🪤 AND IT MUST NOT GET WIDER. This row is already over its width budget (see the escalated
          overflow finding: the control row paints under the shell's right cluster at nine widths
          between 640 and 1180). "New codebase" was the obvious rewording and it measured **89.4px
          against this label's 73px** at the tab's real font (13px DM Sans) — enough to push the Mode
          dial past its collapse threshold, which fixed the 1440px overlap but made 900px newly steal
          the Scratch target. Trading one broken width for another is not a fix. "Fresh start" is
          **64.9px — 8px NARROWER than the label it replaces**, so it cannot create an overlap
          anywhere; measured, the whole 640-1440 sweep is unchanged or better.
          It also reads as the pair a developer actually chooses between: start fresh, or point at a
          codebase you already have. Distinct from the Scratch toggle on the same row, which is about
          what happens AFTER (reclaiming the dir), not what you start from.
          The KEYS are untouched (`greenfield`/`brownfield` — `ProjectKind` in lib/api), so nothing
          persisted or wire-facing moves, and `ariaLabel` stays "Project kind" so the group name the
          collapse rail asserts is unchanged. */}
      {kind === 'code' && (
        <Segmented ariaLabel="Project kind" disabled={busy} collapse="menu" value={projectKind} onChange={(v) => setProjectKind(v as 'greenfield' | 'brownfield')}
          options={[{ key: 'greenfield', label: 'Fresh start' }, { key: 'brownfield', label: 'Existing codebase' }]} />
      )}
      {/* The qualifier is the widest thing in this row and the least load-bearing — the title
          already explains it in full. It drops below `lg`, where the header is fighting for
          room. The checkbox carries an EXPLICIT aria-label so its accessible name is the same
          sentence at every viewport: a name that changes with screen width is worse than a long
          one, because "Scratch" and "Scratch (auto-clean when done)" are different controls to
          anyone searching by name. */}
      {/* `min-h-6` (24px) is the HIT AREA, not the look: the box stays 14px. Measured on `#/loop`, the
          label — which is the real pointer target, since it is natively associated — was **204x18**, so
          the 24px SC 2.5.8 minimum failed on the height axis even counting the whole label. The
          undersized-target spacing exception does not rescue it either: the nearest other target sits
          0px away, so the 24px circles intersect. Same move as the small Toggle: grow the target, leave
          the control's drawn size alone. */}
      <label data-type="caption" className="inline-flex min-h-6 cursor-pointer items-center gap-1.5 text-on-surface-low"
        title="When done, reclaim this loop's scratch dir. Its report is saved to Artifacts first, so nothing is lost.">
        <input type="checkbox" disabled={busy} checked={scratch} onChange={(e) => setScratch(e.target.checked)}
          aria-label="Scratch (auto-clean when done)"
          className="size-3.5 accent-[var(--color-primary)]" />
        Scratch<span className="hidden lg:inline"> (auto-clean when done)</span>
      </label>
    </div>
  )

  return (
    <div className="relative flex h-full flex-col overflow-hidden">
      <DotGlow focused={focused} composerRef={composerRef} />
      <TopBar left={headerControls} right={<HeaderActions><HeaderControl icon={ListChecks} label="All loops" onClick={onHistory} /></HeaderActions>} />

      <div className="relative min-h-0 flex-1 flex flex-col overflow-y-auto px-l py-l">
        <div className="m-auto flex w-full flex-col items-center">
          <motion.div initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} transition={spring.spatialDefault}
            className="flex flex-col items-center gap-l mb-xl">
            <ClawMark size={40} animated />
            <h1 data-type="display-s" className="text-on-surface text-center">{HEADLINE[kind]}</h1>
            {/* The kind slider — the heart of the unified front door. */}
            <Segmented ariaLabel="Loop kind" value={kind} onChange={(v) => setKind(v as LoopKind)}
              options={KINDS.map((k) => ({ key: k.id, label: k.label, title: k.blurb }))} />
            <p data-type="body-m" className="text-on-surface-low text-center max-w-[480px]">{cur.blurb}</p>
          </motion.div>

          <div className="flex w-full flex-col items-center gap-l">
            <ComposerStage
              ref={composerRef}
              value={task} onChange={setTask} onSend={submit}
              processing={busy}
              minChars={MIN_CHARS}
              placeholder={PLACEHOLDER[kind]}
              controls={COMPOSER_CONTROLS}
              onOptimize={optimize} optimizing={optimizing}
              onTranscribe={transcribe}
              onMicError={notice.showError}
              onFocusChange={setFocused}
              hostPills={<>
                <LoopRuntimePill value={runtime} onChange={setRuntime} />
                {/* The loop's Mode is its permission mode, so it sits by the input, as a chat's does,
                    with where the loop may act once it runs. */}
                <LoopBoundary attended={attended} onAttended={setAttended} kind={kind} runtime={runtime.provider}
                  folder={kind === 'code' ? (inheritedWs || (projectKind === 'brownfield' ? brownfieldWs.trim() : '')) : ''}
                  projectId={projectId} disabled={busy} />
                {/* Asked once how it should report (#3824). A run-backed kind reports as a run does,
                    through the run's notifications, so it is not asked. */}
                {/* Its icon below 768 px, so at 600 the footer stays one row (#3905). */}
                {!isRunBackedKind(kind) && <LoopReportPill value={report} onChange={setReport} iconBelowMd />}
              </>}
            />
            {suggestsUnattended && attended && (
              <p data-type="caption" className="text-on-surface-low">This link suggests Unattended. The loop runs that way only if you pick it on its Execution boundary pill.</p>
            )}
            {/* Reuse-codebase: the Code loop inherits the picked project's workspace. */}
            {kind === 'code' && inheritedWs && (
              <p data-type="caption" className="text-on-surface-low">Working in <code className="text-on-surface-var">{inheritedWs.split('/').slice(-2).join('/')}</code> — this project's codebase.</p>
            )}
            {/* Brownfield with no project workspace: the codebase path field. Without it a
                brownfield loop at minimal rigor (Plan Review skipped) has no way to bind a
                workspace and can't do file work. */}
            {kind === 'code' && projectKind === 'brownfield' && !inheritedWs && (
              <div className="flex w-full items-center gap-2 rounded-lg bg-surface-high/50 px-3 h-9 max-w-[480px] focus-within:ring-2 focus-within:ring-inset focus-within:ring-primary">
                <FolderGit2 size={13} className="shrink-0 text-on-surface-low" />
                <input type="text" value={brownfieldWs} onChange={(e) => setBrownfieldWs(e.target.value)}
                  disabled={busy} placeholder="Codebase path (e.g. /Users/you/projects/app) — the repo to work in"
                  data-type="body-s" className="min-w-0 flex-1 bg-transparent text-on-surface outline-none placeholder:text-on-surface-low/70" />
              </div>
            )}
            {/* Design-only: multi-modal intake — a reference URL + attachments (image/
                video/HTML/React/DESIGN.md) the planner works through, plus the
                default-system preview. */}
            {kind === 'design' && (
              <div className="flex w-full flex-col gap-2 max-w-[480px]">
                <div className="flex items-center gap-2 rounded-lg bg-surface-high/50 px-3 h-9 focus-within:ring-2 focus-within:ring-inset focus-within:ring-primary">
                  <LinkIcon size={13} className="shrink-0 text-on-surface-low" />
                  <input type="url" value={designUrl} onChange={(e) => setDesignUrl(e.target.value)}
                    disabled={busy} placeholder="Reference a site to mimic (https://…) — optional"
                    data-type="body-s" className="min-w-0 flex-1 bg-transparent text-on-surface outline-none placeholder:text-on-surface-low/70" />
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  {/* 🔴 "Attach reference" WAS POINTER-ONLY. A `<label>` around a `hidden` input looks
                      accessible and is not: the label is not focusable and the input was removed from
                      the tab order, so nothing here could be reached by keyboard. Same defect and same
                      fix as `#/knowledge/new`'s drop area (measured there: 0 of 55 Tab presses). The
                      input stays `sr-only` so Tab reaches it and Space opens the picker natively, and
                      because it sits INSIDE the label it takes "Attach reference" as its name with no
                      `aria-label` needed. The ring is drawn on the label, keyed off the input. */}
                  <label data-type="caption" className={`inline-flex items-center gap-1.5 rounded-pill bg-surface-high/50 px-2.5 h-7 transition-colors has-[input:focus-visible]:ring-2 has-[input:focus-visible]:ring-inset has-[input:focus-visible]:ring-primary ${busy ? 'opacity-50' : 'cursor-pointer hover:bg-surface-high'}`}>
                    <Paperclip size={13} /> Attach reference
                    <input type="file" multiple accept={DESIGN_ACCEPT} disabled={busy} className="sr-only"
                      onChange={(e) => { const fs = Array.from(e.target.files ?? []); if (fs.length) setDesignFiles((cur) => [...cur, ...fs]); e.currentTarget.value = '' }} />
                  </label>
                  {designFiles.map((f, i) => (
                    <span key={i} data-type="caption" className="inline-flex items-center gap-1 rounded-pill bg-surface-high px-2 h-7 text-on-surface-var">
                      <span className="max-w-[140px] truncate">{f.name}</span>
                      <button type="button" disabled={busy} onClick={() => setDesignFiles((cur) => cur.filter((_, j) => j !== i))}
                        className="text-on-surface-low hover:text-on-surface" aria-label={`Remove ${f.name}`}><X size={12} /></button>
                    </span>
                  ))}
                  <button type="button" onClick={() => setPreviewDesignSystem(true)}
                    data-type="caption" className="ml-auto inline-flex items-center gap-1.5 text-on-surface-low hover:text-on-surface transition-colors">
                    <Palette size={13} /> Default system
                  </button>
                </div>
              </div>
            )}
            {task.trim().length > 0 && task.trim().length < MIN_CHARS && (
              <p data-type="caption" className="text-on-surface-low">A few more words — then press send to plan it.</p>
            )}
            {busy && <p data-type="body-s" className="text-on-surface-low">Analyzing…</p>}
            {notice.notice && (
              <ComposerNoticeLine notice={notice.notice} onDismiss={notice.clear} className="w-full max-w-[480px]" />
            )}
          </div>
        </div>
      </div>
      {previewDesignSystem && <DesignSystemPreview onClose={() => setPreviewDesignSystem(false)} />}
    </div>
  )
}
