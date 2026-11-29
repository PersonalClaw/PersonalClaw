import { useEffect, useRef, useState } from 'react'
import { toneChipSkin } from '../../design/accent'
import { Pencil, Trash2, Check, X, Play, Loader2, Lock, RotateCcw } from 'lucide-react'
import { Button } from '../../ui/Button'
import { FormFooter } from '../../ui/FormFooter'
import { Markdown } from '../../ui/Markdown'
import { LoadError } from '../../ui/ListScaffold'
import { Field, FieldError } from '../../ui/forms'
import { confirmDelete, confirmDestructive } from '../../ui/dialog'
import { useQuery, invalidateKeys } from '../../lib/data'
import { api, type PromptSnippet, type PromptVariable } from '../../lib/api'
import { HELD_CHANGE_REASON, rebaseRecord } from '../../lib/staleWrite'
import { useStaleWriteGuard } from '../../lib/useStaleWriteGuard'
import { StaleWriteNotice } from '../../ui/StaleWriteNotice'
import { isReadOnly, sourceTone, sourceLabel, promptVars, seedRenderValues, detectIncludes } from './promptMeta'
import { SnippetForm, toSnippetDraft, snippetDraftToPayload, type SnippetDraft } from './SnippetForm'

/** A snippet as its editor sends it — the one shape a stale save's re-apply merges in. */
const snippetDocument = (s: PromptSnippet) => snippetDraftToPayload(toSnippetDraft(s))

/** Snippet inspector: view ↔ in-panel edit, plus a "Try it" render panel. Bundled/
 *  marketplace snippets are read-only (edit/delete hidden). Mirrors PromptDetail. */
export function SnippetDetail({ snippet, onSaved, onDeleted, editing: editingProp, onEditingChange }: {
  snippet: PromptSnippet
  onSaved: (name: string) => void
  onDeleted: () => void
  editing: boolean
  onEditingChange: (v: boolean) => void
}) {
  const readOnly = isReadOnly(snippet.source)
  // Edit mode is owned by the URL (?edit=1), threaded in fully controlled;
  // read-only snippets can never enter the edit form.
  const editing = editingProp && !readOnly
  const setEditing = onEditingChange
  const [draft, setDraft] = useState<SnippetDraft>(() => toSnippetDraft(snippet))
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')

  // Same contract as `PromptDetail`, and the same failure: `full === undefined` gates a bare
  // spinner, so a failed `GET /api/snippets/{name}` spun forever over a snippet the user had just
  // picked out of the list. `error` bound, error branch first (#3394's (B) subclass).
  const { data: fetched, error: hydrateErr, refresh: refetch } = useQuery<PromptSnippet | undefined>(`snippet:${snippet.name}`, () => (snippet.content == null ? api.snippet(snippet.name) : Promise.resolve(undefined)), { persist: true })
  const upstream = snippet.content != null ? snippet : fetched

  // Seeded DURING RENDER, not in an effect — `PromptDetail` records why: an effect seeds after the
  // edit form's first commit, whose Save would send the list row's empty body. `seededFrom` is the
  // record the draft came from — the base its save names — and both it and `seen` start unseeded,
  // for the reasons `PromptDetail` gives.
  const [seededFrom, setSeededFrom] = useState<PromptSnippet | undefined>(undefined)
  const [seen, setSeen] = useState<PromptSnippet | undefined>(undefined)
  const seed = (s: PromptSnippet) => { setSeededFrom(s); setDraft(toSnippetDraft(s)) }
  const reread = useRef<PromptSnippet | null>(null)
  // 🔴 THE WHOLE SNIPPET IS SAVED OVER THE COPY IT WAS BUILT FROM — `PromptDetail`'s rule, for the
  // same reason: every field is rebuilt from the draft, so a stale copy used to replace a newer save.
  const guard = useStaleWriteGuard<Record<string, unknown>>({
    read: () => api.snippet(snippet.name).then((s) => {
      reread.current = s
      return { value: snippetDocument(s), revision: s.revision ?? '' }
    }),
    write: (next, revision) => api.saveSnippet(snippet.name, next, revision),
    // invalidateKeys alone is not enough: this component stays mounted after Save
    // (same list-row key), so the hydration hook never re-runs and the view keeps
    // showing the PRE-save record. Explicitly refetch after invalidating.
    onSaved: () => { invalidateKeys(`snippet:${snippet.name}`); refetch(); onSaved(snippet.name); setEditing(false) },
    onDiscard: () => {
      invalidateKeys(`snippet:${snippet.name}`); refetch()
      if (reread.current) seed(reread.current)
    },
  })
  if (upstream !== seen) {
    setSeen(upstream)
    if (upstream && guard.conflict === null) seed(upstream)
  }
  const full = seededFrom ?? upstream

  async function save() {
    if (!draft.name.trim()) { setErr('Name is required'); return }
    if (!seededFrom) return
    setSaving(true); setErr('')
    const base = { value: snippetDocument(seededFrom), revision: seededFrom.revision ?? '' }
    const mine = snippetDraftToPayload(draft)
    try { await guard.save(base, mine, rebaseRecord(base.value, mine)) }
    catch (e) { setErr(e instanceof Error ? e.message : 'Save failed') } finally { setSaving(false) }
  }
  /** Put the shipped words back over the owner's edit of a snippet PersonalClaw ships. */
  async function reset() {
    if (!(await confirmDestructive(`Reset ${snippet.name}?`, EDITED_RESET_BODY, { confirmLabel: 'Reset' }))) return
    setErr('')
    try { await api.resetSnippet(snippet.name); invalidateKeys(`snippet:${snippet.name}`); refetch(); onSaved(snippet.name) }
    catch (e) { setErr(e instanceof Error ? e.message : 'Reset failed') }
  }
  async function del() {
    if (!(await confirmDelete('snippet', snippet.name))) return
    // Surface the backend reason (e.g. the 409 usage guard "included by N items")
    // instead of a generic "Delete failed" — the user needs to know WHY.
    try { await api.deleteSnippet(snippet.name); onDeleted() }
    catch (e) { setErr(e instanceof Error ? e.message : 'Delete failed') }
  }

  // 🔴 THE FULL RECORD FIRST, THEN THE EDITOR — `PromptDetail`'s defect and fix, identically: the
  // draft starts as the list row, which carries no `content`, and Save PUTs the whole snippet.
  if (full === undefined && hydrateErr) {
    return <LoadError what="snippet" error={hydrateErr} onRetry={refetch} />
  }
  if (full === undefined) {
    return <div className="flex h-40 items-center justify-center"><Loader2 size={20} className="animate-spin text-on-surface-low" /></div>
  }

  if (editing) {
    return (
      <div className="flex flex-col gap-l">
        <div className="flex items-center gap-s">
          <span data-type="body-s" className="inline-flex items-center gap-1.5 text-on-surface-low"><Pencil size={13} /> Editing</span>
        </div>
        {/* Locked while a refused save waits for the user's choice, as in `PromptDetail`. */}
        <fieldset disabled={guard.conflict !== null} title={guard.conflict !== null ? HELD_CHANGE_REASON : undefined} className="contents">
          <SnippetForm draft={draft} onChange={setDraft} nameLocked />
        </fieldset>
        <StaleWriteNotice guard={guard} what="This snippet" />
        <FormFooter error={err}>
          <Button variant="ghost" size="sm" onClick={() => { setDraft(toSnippetDraft(full)); setEditing(false); setErr('') }}><X size={15} /> Cancel</Button>
          <Button size="sm" onClick={save} loading={saving} disabled={saving || !draft.name.trim() || guard.conflict !== null}
            disabledReason={guard.conflict !== null ? HELD_CHANGE_REASON : !draft.name.trim() ? 'Enter a name first' : undefined}><Check size={15} /> Save</Button>
        </FormFooter>
      </div>
    )
  }

  const vars = promptVars(full)
  const includes = detectIncludes(full.content || '')
  const usedBy = [...(full.used_by?.prompts ?? []), ...(full.used_by?.snippets ?? [])]
  return (
    <div className="flex flex-col gap-l">
      <div className="flex items-center gap-s">
        {readOnly ? (
          <span data-type="body-s" className="inline-flex items-center gap-1.5 text-on-surface-low"><Lock size={13} /> {sourceLabel(snippet.source)} — read-only</span>
        ) : (
          <>
            <Button size="sm" variant="secondary" onClick={() => setEditing(true)}><Pencil size={14} /> Edit</Button>
            {full.edited && <Button size="sm" variant="ghost" onClick={reset}><RotateCcw size={14} /> Reset</Button>}
            <Button size="sm" variant="ghost" onClick={del}><Trash2 size={14} /> Delete</Button>
          </>
        )}
        {full.edited && <EditedMark />}
        <span data-type="caption" className="ml-auto inline-flex items-center rounded-pill px-m h-6" style={toneChipSkin(sourceTone(snippet.source), 16)}>{sourceLabel(snippet.source, full?.tags)}</span>
      </div>
      {err && <FieldError>{err}</FieldError>}

      {full.title && <h2 data-type="title-m" className="text-on-surface">{full.title}</h2>}
      {full.description && <p data-type="body-m" className="text-on-surface leading-relaxed">{full.description}</p>}

      {(full.tags?.length ?? 0) > 0 && (
        <div className="flex flex-wrap gap-1.5">{full.tags!.map((t) => <span key={t} data-type="caption" className="rounded-pill bg-surface-high px-2 h-6 inline-flex items-center text-on-surface-var">{t}</span>)}</div>
      )}

      {usedBy.length > 0 && (
        <Section label={`Used by · ${usedBy.length}`}>
          <p data-type="caption" className="mb-1 text-on-surface-low">Prompts/snippets that include this — deleting it would break them.</p>
          <div className="flex flex-wrap gap-1.5">{usedBy.map((n) => <span key={n} data-type="caption" className="rounded-pill bg-surface-container px-2 h-7 inline-flex items-center font-mono text-on-surface-var">{n}</span>)}</div>
        </Section>
      )}

      {includes.length > 0 && (
        <Section label={`Includes · ${includes.length}`}>
          <div className="flex flex-wrap gap-1.5">{includes.map((n) => <span key={n} data-type="caption" className="rounded-pill bg-surface-container px-2 h-7 inline-flex items-center font-mono text-on-surface-var">{n}</span>)}</div>
        </Section>
      )}

      {vars.length > 0 && (
        <Section label={`Variables · ${vars.length}`}>
          <div className="flex flex-col gap-1.5">
            {vars.map((v) => (
              <div key={v.name} className="rounded-md bg-surface-container px-m py-1.5">
                <div className="flex items-center gap-s">
                  <span data-type="body-s" className="font-mono text-on-surface">{v.name}</span>
                  <span data-type="caption" className="text-on-surface-low">{v.type}</span>
                  {v.required && <span data-type="caption" className="text-danger">required</span>}
                </div>
                {v.description && <p data-type="body-s" className="mt-0.5 text-on-surface-var">{v.description}</p>}
              </div>
            ))}
          </div>
        </Section>
      )}

      <div>
        <div data-type="caption" className="text-on-surface-low uppercase tracking-wide mb-1.5">Content</div>
        <pre data-type="body-s" className="rounded-md bg-surface-container px-m py-2 text-on-surface-var font-mono overflow-x-auto whitespace-pre-wrap break-words">{full.content || '—'}</pre>
      </div>

      <SnippetRenderPanel name={snippet.name} vars={vars} />
    </div>
  )
}

/** What Reset does, said before it does it. */
export const EDITED_RESET_BODY = 'Your words for this snippet are replaced with the ones PersonalClaw ships. Your edit is not kept.'

/** A bundled snippet whose words here are no longer the shipped ones (`edited`). */
export const EDITED_TITLE = 'Your words differ from the ones PersonalClaw ships. Reset puts the shipped words back.'

/** The "Edited" mark on a bundled snippet the owner changed, here and on its row in the list. */
export function EditedMark() {
  return (
    <span data-type="caption" title={EDITED_TITLE}
      className="inline-flex items-center rounded-pill bg-surface-high px-2 h-6 text-on-surface-var">
      Edited<span className="sr-only">: {EDITED_TITLE}</span>
    </span>
  )
}

function SnippetRenderPanel({ name, vars }: { name: string; vars: PromptVariable[] }) {
  const [values, setValues] = useState<Record<string, unknown>>(() => seedRenderValues(vars))
  const [out, setOut] = useState<string | null>(null)
  const [err, setErr] = useState('')
  const [loading, setLoading] = useState(false)

  useEffect(() => { setValues(seedRenderValues(vars)); setOut(null); setErr('') }, [name])

  async function render() {
    setLoading(true); setErr(''); setOut(null)
    try { const r = await api.renderSnippet(name, values); setOut(r.rendered) }
    catch (e) { setErr(e instanceof Error ? e.message : 'Render failed') } finally { setLoading(false) }
  }

  return (
    <Section label="Try it">
      <div className="flex flex-col gap-2">
        {vars.map((v) => (
          <Field key={v.name} label={`${v.name}${v.required ? ' *' : ''}`}>
            {/* Raw input inside a publishing Field — only the form-family components read
                FieldLabelCtx, so it cannot claim the label and must name itself. Same wording as
                PromptDetail's Try-it fields, so the two surfaces announce alike. */}
            <input value={String(values[v.name] ?? '')} aria-label={`${v.name} value`}
              onChange={(e) => setValues((s) => ({ ...s, [v.name]: e.target.value }))} placeholder={v.description}
              data-type="body-s"
              className="w-full rounded-md bg-surface-container px-m py-2 text-on-surface placeholder:text-on-surface-low outline-none focus:ring-2 focus:ring-inset focus:ring-primary" />
          </Field>
        ))}
        <Button size="sm" onClick={render} loading={loading} className="self-start"><Play size={15} /> Render</Button>
      </div>
      {err && <FieldError className="mt-2">{err}</FieldError>}
      {out != null && (
        <div data-type="body-s" className="mt-2 rounded-md bg-surface-container px-m py-2 text-on-surface-var leading-relaxed"><Markdown>{out}</Markdown></div>
      )}
    </Section>
  )
}

function Section({ label, children }: { label: string; children: React.ReactNode }) {
  return <div><div data-type="caption" className="text-on-surface-low uppercase tracking-wide mb-1.5">{label}</div>{children}</div>
}
