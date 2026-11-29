import { useEffect, useState, type ReactNode } from 'react'
import { Check, Eye, Loader2, Sparkle } from 'lucide-react'
import { fvs } from '../design/fontWeight'
import { Modal } from './Modal'
import { Markdown } from './Markdown'
import { InlineLoadError } from './ListScaffold'
import { api, type SkillItem } from '../lib/api'
import { accentChip } from '../design/accent'

/** A selectable capability row (a skill today) with a checkbox + suggested chip.
 *  The single picker row shared by the goal-loop and code-loop plan reviews — the
 *  full-width row body toggles selection; an optional peek button (Eye) opens the
 *  {@link CapabilityPeekModal} to study the capability before committing it. */
export function CapRow({ id, name, description, checked, suggested, onToggle, onPeek, icon }: {
  id: string; name: string; description?: string; checked: boolean; suggested: boolean
  onToggle: () => void; onPeek?: () => void; icon: ReactNode
}) {
  return (
    <div key={id}
      className={`group flex w-full items-start gap-s rounded-lg px-m py-2.5 transition-colors ${checked ? 'bg-surface-high ring-1 ring-primary' : 'bg-surface-container hover:bg-surface-high'}`}>
      {/* the row body toggles selection; the peek button is separate (stopPropagation) */}
      <button type="button" onClick={onToggle} className="flex flex-1 min-w-0 items-start gap-s text-left">
        <span className="mt-0.5 shrink-0 inline-flex size-4 items-center justify-center rounded-sm border" style={{ borderColor: checked ? 'var(--color-primary)' : 'var(--color-outline-variant)', background: checked ? 'var(--color-primary)' : 'transparent' }}>
          {checked && <Check size={11} className="text-on-primary" />}
        </span>
        <span className="shrink-0 mt-0.5 text-on-surface-low">{icon}</span>
        <span className="flex-1 min-w-0">
          <span className="flex items-center gap-1.5">
            <span data-type="label-s" className="text-on-surface truncate" style={fvs(550)}>{name}</span>
            {suggested && <span data-type="caption" className="shrink-0 rounded-pill px-1.5 h-4 inline-flex items-center uppercase tracking-wide" style={accentChip}>suggested</span>}
          </span>
          {description && <span data-type="caption" className="block text-on-surface-low truncate">{description}</span>}
        </span>
      </button>
      {onPeek && (
        <button type="button" onClick={(e) => { e.stopPropagation(); onPeek() }} title="Preview — read the full skill"
          aria-label={`Preview ${name}`}
          className="shrink-0 mt-0.5 rounded-md p-1 text-on-surface-low opacity-0 transition-opacity hover:bg-surface-highest hover:text-on-surface group-hover:opacity-100 hover-none:opacity-100 focus-within:opacity-100 focus:opacity-100">
          <Eye size={14} />
        </button>
      )}
    </div>
  )
}

/** Preview the full content of a suggested skill, so the user can study it before
 *  committing it to the loop. Paired with {@link CapRow}'s `onPeek`.
 *
 *  The `kind` discriminant is kept even though 'skill' is its only member today: the
 *  workflow branch was removed with the old feature and
 *  a v2 def preview is meant to bring it back. Collapsing the union now would mean
 *  re-threading `kind` through both plan reviews to reintroduce it.  */
export function CapabilityPeekModal({ peek, onClose }: {
  peek: { kind: 'skill'; skill?: SkillItem }
  onClose: () => void
}) {
  const [content, setContent] = useState<string | null>(null)
  const [loading, setLoading] = useState(peek.kind === 'skill')
  // #532: an unreadable skill body used to become `''`, which fell through to the description —
  // or, for a skill with none, to "No content available." The user opened this modal to STUDY a
  // capability before committing it, so a failed read that reads as "there is nothing to study"
  // is the one answer that cannot be allowed here.
  const [err, setErr] = useState<unknown>(null)
  useEffect(() => {
    if (peek.kind !== 'skill' || !peek.skill) return
    let alive = true
    setLoading(true)
    setErr(null)
    api.skillContent(peek.skill.key)
      .then((c) => { if (alive) setContent(c) })
      .catch((e) => { if (alive) setErr(e) })
      .finally(() => { if (alive) setLoading(false) })
    return () => { alive = false }
  }, [peek])

  const title = peek.skill?.name
  const icon = <Sparkle size={18} className="text-primary" />
  return (
    <Modal title={title || 'Preview'} icon={icon} onClose={onClose}>
      <div className="-mx-[4px] max-h-[60vh] overflow-y-auto p-[4px]">
        {peek.kind === 'skill' ? (
          loading ? (
            <div data-type="body-s" className="flex items-center gap-2 text-on-surface-low py-4"><Loader2 size={14} className="animate-spin" /> Loading skill…</div>
          ) : err !== null ? (
            /* Before the content test, which a rejection also fails (#532). */
            <InlineLoadError what="this skill" error={err} />
          ) : content ? (
            <Markdown>{content}</Markdown>
          ) : (
            <p data-type="body-s" className="text-on-surface-low">{peek.skill?.description || 'No content available.'}</p>
          )
        ) : null}
      </div>
    </Modal>
  )
}
