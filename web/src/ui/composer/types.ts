import type { ReactNode } from 'react'
import type { AgentDef, AgentProvider, DiscoveredAgent, ModelItem, ApprovalMode, TaskMode, ReasoningEffort, RunAct } from '../../lib/api'
import type { TurnEnding } from '../turnEnding'
import type { WorkPhase } from '../../lib/workPhase'
import type { AskBeforeSwitch } from './dearerSwitch'
import type { ContextAction, ContextCost } from './ContextDisclosure'
import type { ContextPart } from '../../lib/api'
import type { KeptEditor } from './MarkdownInput'

/** Which controls a composer instance surfaces. Chat enables most; the goal
 *  composer enables only the shared core (send + optimize) and supplies its own
 *  chip-form for goal params. This is the single configurability seam. */
export interface ComposerControls {
  agent?: boolean          // the agent half of the agent-and-model pill
  model?: boolean          // its model half
  approval?: boolean
  reasoning?: boolean      // its effort row, shown only for a model that declares levels
  attach?: boolean
  mic?: boolean
  optimize?: boolean
  slash?: boolean          // "/"-command autocomplete in the input (chat only)
}

export interface ComposerValue {
  agent: string            // bound agent label/id
  model: string
  approval: ApprovalMode
  taskMode: TaskMode       // orthogonal to approval — gates which tools + framing
  reasoning: ReasoningEffort
}

export interface ComposerData {
  agents: AgentDef[]
  providers: AgentProvider[]
  discovered: Record<string, DiscoveredAgent[]>
  models: ModelItem[]
  /** False until the option lists have been read. Optional so a caller supplying
   *  fixed lists (tests, the goal composer) need not fake it — but a picker MUST
   *  NOT state an emptiness while this is false, because an unread list and an
   *  empty one are the same `[]`. */
  ready?: boolean
  /** The rejection from the agents read, when it failed. Distinguishes "the roster
   *  is empty" from "the roster could not be read" — `ready` alone cannot, since
   *  `useComposerData` uses `Promise.allSettled` and readies even on a failed leg. */
  agentsErr?: unknown
  /** Re-runs the option reads. Present only when the host uses `useComposerData`. */
  retry?: () => void
}

export interface ComposerProps {
  value: string
  onChange: (v: string) => void
  /** Where the editor leaves its caret and focus when the page moves the composer, for the one
   *  built in its place (MarkdownInput's `keep`). A host that outlives the move owns it. */
  editorKeep?: { current: KeptEditor | null }
  onSend: () => void
  streaming?: boolean
  /** The running turn's phase (`lib/workPhase.ts`), `null` until the gateway has said one. The Stop
   *  control reads it as the agent orb does: its sweep holds still while the turn waits on the
   *  owner (an approval or a question) and turns again when the turn runs again. A host with no
   *  phase to give leaves it out, and the sweep turns for as long as the turn streams. */
  phase?: WorkPhase | null
  /** What the running call does while the phase is `tool` (`work_phase`'s `act`): voice mode's orb
   *  draws it as the turn's live line does. */
  act?: RunAct | null
  /** How the running turn ended, once its last frame said so (`ui/turnEnding.ts`). Voice mode's orb
   *  shows it, done or a failure, until its orb has settled and `MIN_HOLD_MS` more, then rests. */
  ending?: TurnEnding | null
  /** Send button shows a circular spinner (no stop/send) — for a one-shot
   *  pre-send processing step like the goal composer's analyze pass. */
  processing?: boolean
  onStop?: () => void
  placeholder?: string
  controls?: ComposerControls
  data?: ComposerData
  /** current selections + setters (wired to the session by the host page) */
  selection?: ComposerValue
  onSelect?: (patch: Partial<ComposerValue>) => void
  onAttach?: (files: File[]) => void
  /** Open the saved-prompt palette. When set, the "+" toolbar menu offers "Saved
   *  prompts" — replacing the old floating chip that overlapped the composer edge. */
  onOpenPrompts?: () => void
  /** Extra items rendered at the bottom of the "+" menu (host-owned, session-scoped
   *  affordances like Auto-nudge). Receives `close` to dismiss the menu on action. */
  plusMenuExtra?: (close: () => void) => ReactNode
  onFocusChange?: (focused: boolean) => void
  /** workspace dir to scope the @-mention file search (optional) */
  mentionProject?: string
  /** notified when a file is picked via @-mention (host records the path for send) */
  onMentionFile?: (file: { path: string; name: string }) => void
  /** notified when a knowledge item is picked via @-mention (host records the id) */
  onMentionKnowledge?: (item: { id: string; name: string }) => void
  /** large-paste handler — host collapses it to an attachment + inline marker.
   *  Return true if the paste was consumed (Composer then suppresses default). */
  onLargePaste?: (text: string) => boolean
  /** Optimize the current draft via the prompt optimizer; host swaps `value`. */
  onOptimize?: () => void
  /** True while an optimize round-trip is in flight (spinner + disabled). */
  optimizing?: boolean
  /** Prior user messages, oldest→newest, for ↑/↓ history recall in an empty draft. */
  history?: string[]
  /** ↑/↓ is bringing back `history[index]`: the text to show for it. A host that keeps more of a
   *  message than its text (the blocks pasted into it) restores that here, and may renumber its
   *  markers so they meet nothing the draft already holds. Absent → the entry's text as it is. */
  onRecall?: (index: number) => string
  /** Transcribe a recorded audio blob to text (host inserts it into the draft).
   *  `opts.duplex` marks a hands-free capture so the host can ask the backend to
   *  filter the assistant's own speech back out. `opts.seconds` is the clip's length (the wait
   *  scales with it), and `opts.signal` aborts when the owner cancels. A host that has said why a
   *  clip failed throws `TranscriptionRefused`; the composer keeps the clip for a retry. */
  onTranscribe?: (blob: Blob, opts?: { duplex?: boolean; seconds?: number; signal?: AbortSignal }) => Promise<string>
  /** Report a voice-input failure (mic blocked / no STT) so the host can surface it. */
  onMicError?: (msg: string) => void
  /** Hands-free voice loop. Supplying it adds the hands-free
   *  toggle beside the mic: dictation accumulates in the draft and is sent only when
   *  a confirmation phrase lands. Without it the mic stays push-to-talk. */
  handsFree?: {
    confirmationPhrases: readonly string[]
    exitPhrases: readonly string[]
    /** True while a spoken reply plays — mutes the mic and drops its buffered audio. */
    speaking?: boolean
    /** True when the loop should mute during playback at all (voice.duplex_mute_enabled). */
    muteWhileSpeaking?: boolean
  }
  /** Called with the accumulated dictation once a confirmation phrase fires the
   *  turn. Required for the hands-free toggle to appear. */
  onHandsFreeSubmit?: (text: string) => void
  /** Screen-context sharing. The host owns the display stream
   *  (it also owns the header chip that must stay lit for its duration), so the
   *  composer only renders the control. Absent or `available:false` → no control at
   *  all, which is what the OFF-by-default config flag produces. */
  screenShare?: {
    /** `dashboard.screen_share_enabled` is on. */
    available: boolean
    /** A display stream is live now. */
    sharing: boolean
    /** Non-empty → render the control disabled carrying this as its reason. */
    disabledReason?: string
    onToggle: () => void
  }
  /** Pills a host owns, drawn in the toolbar after the built-in ones: the chat's Chat preferences
   *  gear (its explanations, reply style and Optimize), then its task mode and Execution Boundary
   *  control (what the next turn may do, and where), and the loop composer's "Runs on", a choice
   *  that belongs to what that host creates. */
  hostPills?: ReactNode
  /** The host's preferences control, drawn at the composer's right edge, before the actions: the
   *  chat's gear. */
  preferences?: ReactNode
  /** When true, a draft can be sent while a turn runs instead of being dropped. */
  canQueue?: boolean
  /** Whether the running turn takes a draft in (Steer) rather than running it after the turn
   *  ends (Queue). Follows the turn the host is showing, never assumed. */
  canSteer?: boolean
  /** Why a ready draft cannot be sent yet: a file it carries is still uploading, or a widget's
   *  message has just landed in it. Non-empty → the Send button is off and carries this as its
   *  reason. Enter still hands the draft to `onSend`, so the host refuses it with this same
   *  sentence where the user is looking — a key that did nothing would explain nothing. A steer
   *  or a queued message is held too only with `sendHeldEverywhere`. */
  sendHeldReason?: string
  /** The held reason holds its Send, Steer, Queue and Enter (a widget's message has just
   *  landed in the draft): Steer and Queue are off and carry it, as Send does. */
  sendHeldEverywhere?: boolean
  /** Put words in the draft that are the owner's alone (hands-free's dictation): the host
   *  replaces the draft with them, so they carry nothing of a widget's. Defaults to onChange. */
  onReplace?: (value: string) => void
  /** Hands-free is turning on: the host clears what its notice said when the mode last stopped,
   *  which the mode working again answers. */
  onHandsFreeStart?: () => void
  /** True while the draft holds a widget's message. Hands-free keeps the owner's own draft in
   *  front of what they say; a widget's message it replaces, so a spoken turn never carries a
   *  widget's words as the owner's. */
  draftHoldsWidgetMessage?: boolean
  /** 0–100 context-window usage for the bound session, read in the composer's Context control
   *  (`ContextDisclosure`) and nowhere else until the owner pins it. `undefined` means the backend
   *  reported NO measurement — the control then says why rather than show a fabricated 0%. A
   *  measured `0` reads 0%. From `CONTEXT_NEAR_LIMIT_PCT` the composer warns in a line of its own. */
  contextPct?: number
  /** The window, in tokens, the bound session's model is served with, as the gateway said with its
   *  last reading. `null` means the gateway said NO window is declared or served — the one state in
   *  which the Context control sends the user to declare it; `undefined` means it has said nothing
   *  yet. Read only while `contextPct` is `undefined`, to say why there is no reading. */
  contextWindow?: number | null
  /** What the bound session has cost so far, read in the Context control. `null`/absent before any
   *  usage is recorded; `priced: false` when a model in it has no price, so there is no total. */
  sessionCost?: ContextCost | null
  /** The status-line pin for the context reading (`app/pinnedContext`). Absent: the Context control
   *  offers no pin. */
  contextPin?: { pinned: boolean; onPin: (pinned: boolean) => void }
  /** Compacts the bound session's conversation (`/compact`), offered beside the near-limit line
   *  while no turn runs. Absent: the line states the reading only. */
  onCompact?: () => void
  /** What fills the bound session's context, part by part, as the gateway measured it where the
   *  request is assembled; the Context control lists every part and says "not measured" for one
   *  absent here. `null`/absent: no part was measured. */
  contextParts?: ContextPart[] | null
  /** What each part's action does in this host (open the Tools page, open what memory recalls,
   *  compact). A part whose action is absent here, and Compact while a turn runs, shows none. */
  contextActions?: Partial<Record<ContextAction, () => void>>
  /** The model that answered the bound chat's latest turn and how it was chosen ("from your Code &
   *  tools chain"), which the model pill's Auto names. Absent before any turn named one. */
  servedModel?: { model: string; chosen: string }
  /** Asked before a switch to another of the open chat's models, so a switch that may cost more
   *  is asked about once (`dearerSwitch`). Absent: every switch goes straight through. */
  askBeforeModelSwitch?: AskBeforeSwitch
  /** The bound chat's private mode ("Incognito", "Temporary"), absent for a chat that keeps its
   *  words: the model pill then offers a model whose vendor may train on what is sent to it
   *  disabled, with the reason, as the gateway refuses its turn. */
  privateMode?: string
  /** The Settings → Models chain the bound chat's turns run on while the pill is on Auto ("Code &
   *  tools", "Chat"), which the Auto row names. `''`/absent when the host does not know it. */
  autoChain?: string
  /** Minimum trimmed length before Send enables (default 1). The goal composer
   *  needs ≥20 chars to plan, so the button stays disabled (not a silent no-op)
   *  until the draft is long enough. */
  minChars?: number
  /** The new-chat hero's composer, until its chat starts (`ComposerStage` passes its own
   *  `settled`): the composer's moves land at once, as the stage's do. Its rise on focus and
   *  drag-over still springs. */
  settled?: boolean
  /** Monotonic counters — incrementing any of them opens the agent-and-model pill, and the
   *  reasoning one opens its effort levels too. Drives the "/model", "/agent" and "/effort"
   *  GUI-affordance slash commands. */
  openModelSignal?: number
  openAgentSignal?: number
  openReasoningSignal?: number
}
