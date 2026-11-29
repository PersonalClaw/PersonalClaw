import { useCallback, useEffect, useRef, useState } from 'react'
import { fvs } from '../../design/fontWeight'
import { createPortal } from 'react-dom'
import { Slash } from 'lucide-react'
import { api } from '../../lib/api'

interface Cmd { name: string; description: string }

// Slash commands are a fixed backend set — fetch once and reuse for the session.
let _cache: Cmd[] | null = null
let _inflight: Promise<Cmd[]> | null = null
function loadCommands(): Promise<Cmd[]> {
  if (_cache) return Promise.resolve(_cache)
  if (!_inflight) _inflight = api.slashCommands().then((c) => { _cache = c; return c }).catch(() => { _inflight = null; return [] })
  return _inflight
}

/** `/`-command menu — anchored over the composer, mirrors MentionMenu. Opens when
 *  the input starts with `/word` (commands only run as the FIRST token, matching
 *  the backend's is_slash check). ↑/↓ navigate, Enter/Tab select, Esc closes.
 *  onSelect replaces the input with the chosen command (+ trailing space).
 *  Portaled to body so it floats above everything. */
export function SlashMenu({ query, anchorRef, open, onSelect, onClose, idPrefix, onActiveIndex }: {
  query: string
  anchorRef: React.RefObject<HTMLElement | null>
  open: boolean
  onSelect: (command: string) => void
  onClose: () => void
  /** Id namespace shared with the editor that owns focus, so it can point `aria-activedescendant`
   *  at the option the cursor is on. */
  idPrefix: string
  /** The cursor's index while open, `null` when closed — the editor mirrors it. */
  onActiveIndex: (index: number | null) => void
}) {
  const [all, setAll] = useState<Cmd[]>(_cache ?? [])
  const [sel, setSel] = useState(0)
  const menuRef = useRef<HTMLDivElement>(null)
  const selItemRef = useRef<HTMLButtonElement>(null)

  useEffect(() => { if (open) loadCommands().then(setAll) }, [open])

  const q = query.toLowerCase()
  const results = q ? all.filter((c) => c.name.slice(1).toLowerCase().startsWith(q) || c.description.toLowerCase().includes(q)) : all
  const resultsRef = useRef<Cmd[]>(results); resultsRef.current = results
  const selRef = useRef(sel); selRef.current = sel

  const choose = useCallback((i: number) => {
    const c = resultsRef.current[i]
    if (c) onSelect(c.name)
  }, [onSelect])

  useEffect(() => { selItemRef.current?.scrollIntoView({ block: 'nearest' }) }, [sel])

  // Capture-phase key handling so it wins over the editor while open, for keys pressed IN the
  // composer only. It listens on `document`, and it claimed every Tab, Enter, arrow and Escape on the
  // page while open: Shift+Tab out of the composer picked an item, the command palette opened over it
  // lost its Enter and arrows to it, and Escape never reached a dialog that had focus.
  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => {
      if (!anchorRef.current?.contains(e.target as Node)) return
      // Shift+Tab closes the menu without picking and lets focus go back. Tab picks and stays, for
      // the command's arguments or the text after the name.
      if (e.key === 'Tab' && e.shiftKey) { onClose(); return }
      const r = resultsRef.current
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); onClose(); return }
      if (r.length === 0) return
      if (e.key === 'ArrowDown') { e.preventDefault(); e.stopPropagation(); setSel((i) => (i + 1) % r.length) }
      else if (e.key === 'ArrowUp') { e.preventDefault(); e.stopPropagation(); setSel((i) => (i - 1 + r.length) % r.length) }
      else if (e.key === 'Enter' || e.key === 'Tab') { e.preventDefault(); e.stopPropagation(); choose(selRef.current) }
    }
    document.addEventListener('keydown', onKey, true)
    return () => document.removeEventListener('keydown', onKey, true)
  }, [open, onClose, choose, anchorRef])

  // dismiss on click outside the menu AND outside the composer.
  useEffect(() => {
    if (!open) return
    const onDown = (e: MouseEvent) => {
      const t = e.target as Node
      if (menuRef.current?.contains(t) || anchorRef.current?.contains(t)) return
      onClose()
    }
    document.addEventListener('mousedown', onDown, true)
    return () => document.removeEventListener('mousedown', onDown, true)
  }, [open, onClose, anchorRef])

  // Tell the editor which option the cursor is on: focus stays in the composer, so the ONLY channel
  // that can announce this is `aria-activedescendant` on the focused element. `null` while closed or
  // empty, so the attribute never points at a node that no longer exists.
  //
  // 🪤 ABOVE the `if (!open …) return null` below: an effect placed after an early return runs a
  // different number of hooks per render, which React rejects outright.
  useEffect(() => { onActiveIndex(open && results.length ? sel : null) }, [open, results.length, sel, onActiveIndex])

  if (!open || !anchorRef.current || results.length === 0) return null
  const rect = anchorRef.current.getBoundingClientRect()
  const w = Math.min(Math.max(rect.width, 280), 460)
  const maxH = 320
  const roomAbove = rect.top - 8
  const dropBelow = roomAbove < 160
  const pos: React.CSSProperties = dropBelow
    ? { top: rect.bottom + 8, maxHeight: Math.min(maxH, window.innerHeight - rect.bottom - 16) }
    : { bottom: window.innerHeight - rect.top + 8, maxHeight: Math.min(maxH, roomAbove) }

  return createPortal(
    // 🪤 axe reports this list as `scrollable-region-focusable` (serious), and its golden records it as
    // known. The list scrolls and no option is a Tab stop, by design: the box keeps focus and its
    // arrows move the cursor (`aria-activedescendant`, `aria-controls`), which scrolls the option into
    // view, so the keyboard reaches every one. axe exempts that only for a `role=combobox` owner, and
    // the box is a multi-line `textbox`, where `aria-expanded` is not allowed (MarkdownInput's note).
    // The scroll below is pinned by `theSlashListScrollsToTheCursor.test.tsx`; the way out is the
    // Backlog row "The chat box owns its slash and @ lists as a combobox".
    <div ref={menuRef} role="listbox" aria-label="Slash commands" id={`${idPrefix}-list`}
      className="fixed z-[var(--z-menu)] overflow-y-auto rounded-lg border border-outline-variant/50 bg-surface/95 p-1 shadow-xl ring-1 ring-black/5 backdrop-blur-md"
      style={{ left: rect.left, width: w, ...pos }}>
      {results.map((c, i) => (
        <button key={c.name} type="button" role="option" aria-selected={i === sel} title={c.description} tabIndex={-1}
          id={`${idPrefix}-opt-${i}`}
          ref={i === sel ? selItemRef : undefined}
          onMouseEnter={() => setSel(i)}
          onMouseDown={(e) => { e.preventDefault(); choose(i) }}
          className="flex w-full items-center gap-2.5 rounded-md px-2.5 py-2 text-left transition-colors"
          style={i === sel ? { background: 'color-mix(in srgb, var(--color-primary) 14%, transparent)' } : undefined}>
          <Slash size={13} className={`shrink-0 ${i === sel ? 'text-primary' : 'text-on-surface-low'}`} />
          <span className="min-w-0 flex-1">
            <span data-type="label-s" className="block truncate font-mono text-on-surface" style={fvs(500)}>{c.name}</span>
            {c.description && <span data-type="caption" className="block truncate text-on-surface-low">{c.description}</span>}
          </span>
        </button>
      ))}
    </div>,
    document.body,
  )
}
