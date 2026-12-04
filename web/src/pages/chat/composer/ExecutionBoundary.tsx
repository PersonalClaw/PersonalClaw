import { useEffect, useId, useRef, useState } from 'react'
import { Bot, ClipboardList, Eye, FolderCog, Hammer, MessageSquare, Shield, ShieldCheck, ShieldOff, type LucideIcon } from 'lucide-react'
import { Eyebrow } from '../../../ui/Eyebrow'
import { MenuRow } from '../../../ui/Popover'
import { menuCursorKeydown, useMenuCursor } from '../../../lib/useMenuCursor'
import { api, type ApprovalMode, type ChatBoundary, type MemoryMode, type TaskMode } from '../../../lib/api'
import { MEMORY_MODES } from '../memoryModeCopy'

// ── Where the next turn may act, in the chat's gear ───────────────────────────────────────────────
//
// Two menus in the chat's gear (`ChatPreferencesMenu`, at the composer's right edge) decide what the
// next turn may do, before it runs:
//
// - The task mode (Agent, Ask, Plan, Build): what the agent may do in this chat. It is the
//   "autonomy" the redesign names.
// - The Execution Boundary: where the turn may act. It shows the permission mode, the working
//   folder, the sandbox its commands run in, the network its work reaches and the memory mode, and
//   changes the permission mode, the folder (an open chat) and the memory mode (a new chat, the one
//   place it is chosen).
//
// Both change what they change through the calls the chat header's pills made (`POST
// /api/chat/mode`, `POST /api/chat/task-mode`), and both show only what the gateway took: a pick is
// shown once the gateway answers it, and one it refuses leaves the menu as it was, with the
// gateway's reason beside the gear until it is seen. A pick the gateway does not answer is given up
// after a short wait and says so. Picking the mode the chat is in asks for it again, as the header's
// pills did: that is how YOLO, which expires, is extended. The sandbox and the network are the
// gateway's words (`GET /api/chat/boundary`), shown as they come.
//
// Each menu is a `role="menu"` of radio items with the shared cursor (`lib/useMenuCursor`), and one
// tab stop: the gear opens on the task mode's checked item, Tab walks to the Execution Boundary's,
// the arrows move without choosing anything, Enter or Space chooses, and Escape closes the gear with
// focus back on it. Moving never chooses, because choosing Trust or YOLO answers the approvals the
// chat is waiting on.

/** One choice of a mode menu: its words and its hint, which the pill's tooltip says whole. */
interface Mode<T extends string> { id: T; label: string; icon: LucideIcon; hint: string }

/** The permission modes, with the hints the header's pill gave them, word for word: security copy
 *  is not reworded in a move. */
export const PERMISSION_MODES: Mode<ApprovalMode>[] = [
  { id: 'normal', label: 'Normal', icon: Shield, hint: 'a tool that only reads runs; the rest ask when they need approval' },
  { id: 'trust_reads', label: 'Trust reads', icon: Eye, hint: 'read-only shell commands run without asking too' },
  { id: 'trust', label: 'Trust', icon: ShieldCheck, hint: 'auto-approve every tool in this chat' },
  // Approvals switched off, beside the shields of the others; the bolt is Automations'.
  { id: 'yolo', label: 'YOLO', icon: ShieldOff, hint: 'auto-approve everywhere for a day; pick it again to extend' },
]

/** The task modes, orthogonal to the permission mode: which tools run and how the agent frames the
 *  work. The hints are the header pill's, word for word. */
export const TASK_MODES: Mode<TaskMode>[] = [
  { id: 'agent', label: 'Agent', icon: Bot, hint: 'full execution (default)' },
  { id: 'ask', label: 'Ask', icon: MessageSquare, hint: 'read-only Q&A; mutating tools are blocked' },
  { id: 'plan', label: 'Plan', icon: ClipboardList, hint: 'plan the work without executing any tool' },
  { id: 'build', label: 'Build', icon: Hammer, hint: 'scoped to producing an artifact / widget / skill' },
]

/** A choice as its tooltip says it: "Trust — auto-approve every tool in this chat". */
const sentence = (m: { label: string; hint: string }) => `${m.label} — ${m.hint}`

/** A pick the gateway answers: `null` once it has taken it, else the reason it refused. */
export type Choose<T> = (value: T) => Promise<string | null>

/** What the gateway said when it refused a pick, or that it did not answer one, beside the pill until
 *  it is next opened or a mode is picked again. The answer to a pick made before it came back never
 *  clears it: picks are answered one at a time, so that answer can come a moment later and the
 *  reason would go unread. */
export function Refusal({ reason }: { reason: string }) {
  if (!reason) return null
  return <span role="alert" data-type="caption" className="max-w-[20rem] truncate text-danger" title={reason}>{reason}</span>
}

/** A pick-one menu's rows, with the shared cursor. Given `disabledReason`, every row stays
 *  reachable, dimmed, and says why it is not hers to pick. */
function ModeRows<T extends string>({ modes, value, onPick, disabledReason, tabIndexFor }: {
  modes: Mode<T>[]; value: T; onPick: (id: T) => void; disabledReason?: string
  /** The menu's roving tab stop, by the row's place in it. */
  tabIndexFor: (i: number) => number
}) {
  return (
    <>
      {modes.map((m, i) => {
        const Icon = m.icon
        return (
          <MenuRow key={m.id} role="menuitemradio" tabIndex={tabIndexFor(i)} label={m.label} hint={m.hint}
            title={disabledReason ? `${sentence(m)}. ${disabledReason}` : sentence(m)} nameIsLabel
            selected={m.id === value} disabled={!!disabledReason} icon={<Icon size={16} />}
            onClick={disabledReason ? undefined : () => onPick(m.id)} />
        )
      })}
    </>
  )
}

/** The task mode's menu, in the chat's gear (`ChatPreferencesMenu`). */
export function TaskModeMenu({ value, close, onPick, walkedByTab = false }: {
  value: TaskMode; close: () => void; onPick: (id: TaskMode) => void
  /** One of several menus in a flyout Tab walks (the chat's gear, `Popover`'s `tabWalks`): Tab
   *  moves on to the next instead of closing it. */
  walkedByTab?: boolean
}) {
  const ref = useRef<HTMLDivElement>(null)
  const { move, tabIndexFor } = useMenuCursor({
    containerRef: ref, count: TASK_MODES.length, openKey: 'open',
    initialIndex: Math.max(0, TASK_MODES.findIndex((m) => m.id === value)),
  })
  return (
    <div ref={ref} role="menu" aria-label="Task mode" className="flex flex-col gap-0.5"
      onKeyDown={(e) => { if (!(walkedByTab && e.key === 'Tab')) menuCursorKeydown(e.nativeEvent, { move, dismiss: close }) }}>
      <ModeRows modes={TASK_MODES} value={value} onPick={onPick} tabIndexFor={tabIndexFor} />
    </div>
  )
}

/** The sandbox and the reach of the next turn, read from the gateway: `undefined` while it is being
 *  read, `null` when it could not be. An open chat is read once its own read has landed (`ready`),
 *  for the agent it is bound to on the gateway, read again each time a binding of its agent answers
 *  (`bound`, a count): the agent picked is not the one the gateway reads until its binding has
 *  answered. A new chat is read for the agent CLI it is set to (`runtime`), or the built-in agent;
 *  a loop not created yet of the kind `kind` for its runtime and its Mode (`loop`). A change of
 *  any reads it again. */
export function useBoundaryReading(session: string | null, ready: boolean, runtime: string, loop?: 'attended' | 'unattended', kind = '', bound = 0): ChatBoundary | null | undefined {
  const [reading, setReading] = useState<ChatBoundary | null | undefined>(undefined)
  // An open chat is read for its binding, which the gateway holds: the runtime picked says nothing.
  const asked = session ? '' : runtime
  useEffect(() => {
    if (!ready) return
    let alive = true
    setReading(undefined)
    api.chatBoundary({ session: session ?? '', runtime: asked, loop, kind }).then(
      (r) => { if (alive) setReading(r) },
      () => { if (alive) setReading(null) },
    )
    return () => { alive = false }
  }, [session, ready, asked, loop, kind, bound])
  return reading
}

/** What a reading says while it has nothing to say yet, or could not be read: a gateway that does
 *  not serve the reading (an older one) answers nothing this can show, and says so rather than
 *  anything about the sandbox or the network. */
export function said(reading: ChatBoundary | null | undefined, part: 'sandbox' | 'reach'): { label: string; said: string } {
  if (reading === undefined) return { label: 'Reading…', said: 'Reading…' }
  const r = reading?.[part]
  if (!r || typeof r.label !== 'string' || typeof r.said !== 'string') return { label: 'Not read', said: 'Not read: the gateway did not answer.' }
  return r
}

/** The Execution Boundary: where the next turn may act, before it runs, as a section of the chat's
 *  gear (`ChatPreferencesMenu`). `close` closes the menu it sits in.
 *
 *  `folder` is the working folder in words (a path, or "the workspace"); `onChangeFolder` opens the
 *  Working directory prompt, for a chat that has started. `onMemoryMode` is given only for a chat
 *  not started yet, whose memory mode is chosen here; a started chat's is shown. `lockedReason` is
 *  why the permission mode is not the owner's to change (an app's conversation). */
export function ExecutionBoundaryPanel({ approval, onApproval, lockedReason, memoryMode, onMemoryMode, folder, onChangeFolder, reading, close, onRefused }: {
  approval: ApprovalMode
  onApproval: Choose<ApprovalMode>
  lockedReason?: string
  memoryMode: MemoryMode
  onMemoryMode?: (m: MemoryMode) => void
  folder: string
  onChangeFolder?: () => void
  reading: ChatBoundary | null | undefined
  close: () => void
  /** The gateway's reason when it refused a pick, for the menu to say. */
  onRefused?: (reason: string) => void
}) {
  return (
    <BoundaryPanel approval={approval} lockedReason={lockedReason} memoryMode={memoryMode} onMemoryMode={onMemoryMode}
      folder={folder} onChangeFolder={onChangeFolder} sandbox={said(reading, 'sandbox').said} reach={said(reading, 'reach').said}
      close={close} onPick={(id) => { close(); void onApproval(id).then((reason) => { if (reason) onRefused?.(reason) }) }} />
  )
}

/** The control's open panel: the menu of what it changes, and what it shows under it. */
function BoundaryPanel({ approval, lockedReason, memoryMode, onMemoryMode, folder, onChangeFolder, sandbox, reach, close, onPick }: {
  approval: ApprovalMode; lockedReason?: string; memoryMode: MemoryMode; onMemoryMode?: (m: MemoryMode) => void
  folder: string; onChangeFolder?: () => void; sandbox: string; reach: string; close: () => void; onPick: (id: ApprovalMode) => void
}) {
  const ref = useRef<HTMLDivElement>(null)
  const factsId = useId()
  const lockId = useId()
  const memory = MEMORY_MODES.find((m) => m.id === memoryMode) ?? MEMORY_MODES[0]
  const count = PERMISSION_MODES.length + (onMemoryMode ? MEMORY_MODES.length : 0) + (onChangeFolder ? 1 : 0)
  // In the chat's gear it is the second menu: the first takes the focus as the gear opens, and Tab
  // brings it here.
  const { move, tabIndexFor } = useMenuCursor({
    containerRef: ref, count, openKey: 'open', autoFocus: false,
    initialIndex: Math.max(0, PERMISSION_MODES.findIndex((m) => m.id === approval)),
  })
  return (
    <div className="flex max-h-[480px] flex-col overflow-y-auto">
      {/* The menu holds what the control changes; what it only shows is its description, read as
          the menu opens and drawn under it. */}
      <div ref={ref} role="menu" aria-label="Execution boundary" aria-describedby={factsId} className="flex flex-col gap-0.5"
        onKeyDown={(e) => { if (e.key !== 'Tab') menuCursorKeydown(e.nativeEvent, { move, dismiss: close }) }}>
        <div role="group" aria-label="Permission mode" aria-describedby={lockedReason ? lockId : undefined}>
          <div aria-hidden><Eyebrow className="px-m pt-s pb-1">Permission mode</Eyebrow></div>
          <ModeRows modes={PERMISSION_MODES} value={approval} onPick={onPick} disabledReason={lockedReason} tabIndexFor={tabIndexFor} />
          {lockedReason && <p id={lockId} aria-hidden data-type="caption" className="px-m pb-1 text-on-surface-var">{lockedReason}</p>}
        </div>
        {onMemoryMode && (
          <div role="group" aria-label="Memory" className="mt-xs border-t border-outline-variant/30">
            <div aria-hidden><Eyebrow className="px-m pt-s pb-1">Memory</Eyebrow></div>
            {MEMORY_MODES.map((m, i) => (
              <MenuRow key={m.id} role="menuitemradio" tabIndex={tabIndexFor(PERMISSION_MODES.length + i)} label={m.label} hint={m.hint} title={`${m.label} — ${m.hint}`} nameIsLabel
                selected={m.id === memoryMode} onClick={() => { onMemoryMode(m.id); close() }} />
            ))}
          </div>
        )}
        {onChangeFolder && (
          <div role="group" aria-label="Working folder" className="mt-xs border-t border-outline-variant/30 pt-xs">
            <MenuRow role="menuitem" tabIndex={tabIndexFor(count - 1)} icon={<FolderCog size={16} />} label="Change working folder…" hint={folder}
              title={folder} nameIsLabel onClick={() => { close(); onChangeFolder() }} />
          </div>
        )}
      </div>
      <dl id={factsId} data-type="caption" className="mt-xs flex flex-col gap-xs border-t border-outline-variant/30 px-m pt-s pb-xs text-on-surface-var">
        <Fact term="Working folder" said={folder} />
        <Fact term="Sandbox" said={sandbox} />
        <Fact term="Network" said={reach} />
        {!onMemoryMode && <Fact term="Memory" said={`${memory.label} — ${memory.hint}`} />}
      </dl>
    </div>
  )
}

/** One thing the control shows. Read as "Sandbox: <sentence>" when the menu's description is said
 *  as one line, so the colon and the space after it are there for a reader, not drawn. */
export function Fact({ term, said: words }: { term: string; said: string }) {
  return (
    <div>
      <dt className="text-on-surface-low">{term}<span className="sr-only">: </span></dt>
      <dd className="break-words text-on-surface">{words}<span className="sr-only"> </span></dd>
    </div>
  )
}
