import { useMemo, useState } from 'react'
import { fvs } from '../../design/fontWeight'
import { Plus, FileText, Puzzle, Maximize2, User, Cog, Package } from 'lucide-react'
import { TopBar } from '../../ui/TopBar'
import { HeaderActions, HeaderControl, HeaderSegmented } from '../../ui/HeaderActions'
import { ListStatus } from '../../ui/ListControls'
import { type FilterSectionDef } from '../../ui/FilterMenu'
import { HeaderSearch } from '../../ui/HeaderSearch'
import { HeaderFilter } from '../../ui/HeaderFilter'
import { EmptyState, ListRow, ListSkeleton, LoadError } from '../../ui/ListScaffold'
import { ListBesideDetail, type CapabilityDetail } from '../../ui/ListBesideDetail'
import { comparePrompts, orderSaid } from '../capabilities/capabilityOrder'
import { ContextMenu, type ContextMenuItem, Disintegrate } from '../../ui/motion'
import { useQuery, invalidateKeys } from '../../lib/data'
import { api, type PromptItem, type PromptKind, type PromptSnippet } from '../../lib/api'
import { isBundled, promptVars, sourceTone, sourceLabel } from './promptMeta'
import { PromptDetail } from './PromptDetail'
import { EditedMark, SnippetDetail } from './SnippetDetail'
import { useQueryParam, useEditFlag, type RouteProps } from '../../app/useQueryState'
import { PageTitle } from '../../ui/PageTitle'

/** `user` is YOUR prompts of that kind; `system` is every system prompt, yours and the shipped
 *  ones, each row naming its origin; `bundled` is every prompt PersonalClaw and its apps ship,
 *  whatever its kind. Origin decides User, because `kind` is a prompt's role in a model call, not
 *  its audience — see `isBundled`: the internal prompts used to be split across User and System by
 *  kind, so the default tab listed 39 of them around the user's own. A system prompt is what an
 *  agent runs as, so System lists the shipped ones too; it read empty on an install whose only
 *  system prompts were the shipped ones. */
type Tab = 'system' | 'user' | 'bundled' | 'snippets'
const TABS: { key: Tab; label: string; icon: typeof User }[] = [
  { key: 'user', label: 'User', icon: User },
  { key: 'system', label: 'System', icon: Cog },
  { key: 'bundled', label: 'Bundled', icon: Package },
  { key: 'snippets', label: 'Snippets', icon: Puzzle },
]

const BUNDLED_HINT = 'Shipped with PersonalClaw and its apps, and run by them for their own work — agent system prompts, titles, classifiers, judges. Editing one changes how that task behaves. They stay out of your chat prompt picker.'

/** Whether a prompt is listed on a prompt tab: the rule the list filters with. */
function onTab(p: PromptItem, tab: Tab): boolean {
  if (tab === 'system') return p.kind === 'system'
  if (tab === 'bundled') return isBundled(p)
  return tab === 'user' && !isBundled(p) && (p.kind ?? 'user') === 'user'
}

/** The tab a prompt opens back to: the tab it is listed on now, else its home (`bundled` for a
 *  shipped one, else its kind's), so "Open full page" and its Back land where the row came from. */
function tabOf(p: PromptItem, current: Tab): Tab {
  if (onTab(p, current)) return current
  return isBundled(p) ? 'bundled' : ((p.kind ?? 'user') as Tab)
}

type SortKey = 'name' | 'updated' | 'source' | 'vars'
const SORTS: { key: SortKey; label: string }[] = [
  { key: 'name', label: 'Name (A–Z)' },
  { key: 'updated', label: 'Recently updated' },
  { key: 'source', label: 'Source' },
  { key: 'vars', label: 'Variable count' },
]
const SOURCES = [
  { key: 'all', label: 'All sources' },
  { key: 'user', label: 'User' },
  { key: 'bundled', label: 'Bundled' },
  { key: 'marketplace', label: 'Marketplace' },
]

// One row type covers both prompts and snippets for sorting/filtering (snippets
// have no `kind`; everything else is shared).
type Row = PromptItem & PromptSnippet

/** The list's search + source-filter + sort, as one pure function.
 *
 *  Exported for its test: it is the ONLY filter/sort path this page has (the memo below is its
 *  sole caller), so asserting it directly asserts the real production function rather than a
 *  copy of its logic. */
export function applyView(rows: Row[], q: string, sort: SortKey, source: string): Row[] {
  const n = q.trim().toLowerCase()
  let out = n
    ? rows.filter((r) => `${r.name} ${r.title ?? ''} ${r.description ?? ''} ${(r.tags ?? []).join(' ')}`.toLowerCase().includes(n))
    : rows.slice()
  // 🔴 `sourceLabel`, not the raw `source` field (#299). A shipped prompt is seeded to disk as an
  // EDITABLE native prompt and the provider stamps every on-disk record `source = 'user'` — that
  // stamp is load-bearing, because `isReadOnly` is `source !== 'user'` and changing it would flip
  // all 86 shipped records to read-only. So provenance lives in the tags, `sourceLabel` already
  // resolves it for the badge, and the filter must ask the SAME question the badge answers.
  // Measured before this: 42 prompts + 44 snippets all reported `source: 'user'`, so the "Bundled"
  // option filtered to nothing while every row's badge read "bundled".
  if (source !== 'all') out = out.filter((r) => sourceLabel(r.source, r.tags) === source)
  // The named order: by title, or name where there is none, A–Z, case-insensitive, equal titles by
  // name (`comparePrompts`). Every other order breaks its ties the same way.
  const byName = comparePrompts
  out.sort((a, b) => {
    switch (sort) {
      case 'updated': return (b.updated_at ?? 0) - (a.updated_at ?? 0) || byName(a, b)
      // Same resolution as the filter and the badge: sorting on the raw field put every shipped
      // record in one indistinguishable 'user' block, which is the same defect one surface over.
      case 'source': return sourceLabel(a.source, a.tags).localeCompare(sourceLabel(b.source, b.tags)) || byName(a, b)
      case 'vars': return (b.variables?.length ?? 0) - (a.variables?.length ?? 0) || byName(a, b)
      default: return byName(a, b)
    }
  })
  return out
}

/** A thin bar at the top of the side-panel detail that promotes opening the same
 *  record on its dedicated full page (view + edit, consistent with the create page). */
function OpenFullPageBar({ onOpen }: { onOpen: () => void }) {
  return (
    <button type="button" onClick={onOpen}
      data-type="body-s"
      className="mb-l inline-flex items-center gap-1.5 self-start rounded-md px-2 py-1 text-on-surface-low transition-colors hover:bg-surface-high hover:text-on-surface">
      <Maximize2 size={13} /> Open full page
    </button>
  )
}

export function PromptsListPage({ onCreate, onOpen, navigate, query, setQuery }: {
  onCreate: (kind: PromptKind | 'snippets') => void
  onOpen: (tab: Tab, name: string, opts?: { edit?: boolean }) => void
} & Pick<RouteProps, 'navigate' | 'query' | 'setQuery'>) {
  // No `.catch(() => [])` on either fetcher. Swallowing the rejection inside the fetcher hands the
  // hook an EMPTY LIST, which is a different claim than "the request failed" — and this surface then
  // said "No user prompts" with a New-prompt CTA to someone whose library is intact. Measured against
  // a 500 with a cold sessionStorage: no error text anywhere on the page, no live region. Letting the
  // rejection through is what makes `error` — and therefore the branch below — exist at all.
  const { data: items, error: itemsErr, refresh } = useQuery<PromptItem[]>('prompts', () => api.prompts(), { persist: true })
  const { data: snippets, error: snipsErr, refresh: refreshSnips } = useQuery<PromptSnippet[]>('prompt-snippets', () => api.snippets(), { persist: true })
  const [q, setQ] = useQueryParam(query, setQuery, 'q', '', { replace: true })
  const [tabRaw, setTabRaw] = useQueryParam(query, setQuery, 'tab', 'user', { replace: true })
  const tab = (TABS.some((t) => t.key === tabRaw) ? tabRaw : 'user') as Tab
  const setTab = (t: Tab) => setTabRaw(t)
  const [openNameRaw, setOpenName] = useQueryParam(query, setQuery, 'open', '')
  const openName = openNameRaw || null
  const [editing, setEditing] = useEditFlag(query, setQuery)
  const isSnips = tab === 'snippets'
  // The Source filter and sort exist only where origins still MIX — the snippets. On a prompt tab
  // the tab already is the origin, so "Bundled" there could only ever filter the User tab to
  // nothing — and a `src` left in the URL would do that with no visible control to clear it.
  const sorts = isSnips ? SORTS : SORTS.filter((s) => s.key !== 'source')
  const [sortRaw, setSort] = useQueryParam(query, setQuery, 'sort', 'name', { replace: true })
  const sort = (sorts.some((s) => s.key === sortRaw) ? sortRaw : 'name') as SortKey
  const [sourceRaw, setSource] = useQueryParam(query, setQuery, 'src', 'all', { replace: true })
  const source = isSnips ? sourceRaw : 'all'
  // A new prompt is always the user's own; from the Bundled tab it starts as a user prompt.
  const createKind: PromptKind | 'snippets' = tab === 'bundled' ? 'user' : tab

  const load = () => { invalidateKeys('prompts'); invalidateKeys('prompt-snippets'); refresh(); refreshSnips() }

  // A just-deleted record's row DISINTEGRATES in place before the list reloads —
  // the deletion is confirmed server-side by the time the detail panel calls
  // onDeleted, so we play the effect on the still-rendered row, then reload when it
  // settles (onDone) so the gap closes into the disintegration rather than a
  // jarring instant drop. Keyed by name (list is name-unique).
  const [deletingName, setDeletingName] = useState<string | null>(null)
  const onDeleted = (name: string) => { setOpenName(''); setDeletingName(name) }
  const finishDelete = () => { setDeletingName(null); load() }

  // Active-tab rows (prompts on the tab, or snippets) through search/sort/filter.
  const rows = useMemo<Row[] | null>(() => {
    if (isSnips) return snippets ? applyView(snippets as Row[], q, sort, source) : null
    if (!items) return null
    const listed = (items as Row[]).filter((p) => onTab(p, tab))
    return applyView(listed, q, sort, source)
  }, [isSnips, items, snippets, q, sort, source, tab])

  const openPrompt = items?.find((p) => p.name === openName) ?? null
  const openSnip = snippets?.find((s) => s.name === openName) ?? null
  const loading = rows === null
  const count = rows?.length ?? 0
  // Each tab reads its OWN fetch: the snippets tab must not claim failure because the prompt list
  // failed, and vice versa. Without the branch this state is an INFINITE SKELETON, since `rows` stays
  // null while nothing is still in flight.
  const loadErr = isSnips ? snipsErr : itemsErr
  const anyItems = isSnips ? (snippets === undefined || (snippets?.length ?? 0) > 0) : (items === undefined || (items?.length ?? 0) > 0)

  // What the list shows, then its order: the header filter's label reads them in that order, the
  // order in its own words ("Show: All sources · Sorted by name").
  const filterSections: FilterSectionDef[] = [
    ...(isSnips ? [{ title: 'Source', value: source, defaultKey: 'all', onChange: (k: string) => setSource(k), options: SOURCES.map((s) => ({ key: s.key, label: s.label })) }] : []),
    { title: 'Sort by', value: sort, defaultKey: 'name', onChange: (k) => setSort(k), said: orderSaid, options: sorts.map((s) => ({ key: s.key, label: s.label })) },
  ]

  // The open record's detail, beside the list (`?open=`), with its way to the full page.
  const closeDetail = () => setQuery({ open: null, edit: null })
  const detail: CapabilityDetail | null = isSnips
    ? openSnip && {
        id: `s:${openSnip.name}`, title: openSnip.name, onClose: closeDetail,
        icon: <Puzzle size={18} style={{ color: sourceTone(openSnip.source) }} />,
        body: (
          <>
            <OpenFullPageBar onOpen={() => onOpen('snippets', openSnip.name)} />
            <SnippetDetail snippet={openSnip} editing={editing} onEditingChange={setEditing} onSaved={() => load()} onDeleted={() => onDeleted(openSnip.name)} />
          </>
        ),
      }
    : openPrompt && {
        id: `p:${openPrompt.name}`, title: openPrompt.name, onClose: closeDetail,
        icon: <FileText size={18} style={{ color: sourceTone(openPrompt.source) }} />,
        body: (
          <>
            <OpenFullPageBar onOpen={() => onOpen(tabOf(openPrompt, tab), openPrompt.name)} />
            <PromptDetail prompt={openPrompt} editing={editing} onEditingChange={setEditing} onSaved={() => load()} onDeleted={() => onDeleted(openPrompt.name)} onNavigate={navigate} />
          </>
        ),
      }

  return (
    <ListBesideDetail noun={isSnips ? 'snippets' : 'prompts'} panelKey={isSnips ? 'snippets' : 'prompts'} detail={detail}
      header={
        <TopBar
          keepCornerPadding
          left={<PageTitle>Prompts</PageTitle>}
          right={
            <HeaderActions>
              {anyItems && <HeaderSearch value={q} onChange={setQ} placeholder={isSnips ? 'Search snippets' : 'Search prompts'} />}
              {/* Its label names the order the list shows, and on Snippets the source too. */}
              {anyItems && <HeaderFilter sections={filterSections} prefix={isSnips ? 'Show' : ''} />}
              <HeaderSegmented ariaLabel="Prompts view" value={tab}
                onChange={(v) => { setTab(v as Tab); setQuery({ open: null, edit: null }) }} options={TABS} />
              <HeaderControl icon={Plus} label={isSnips ? 'New snippet' : 'New prompt'} variant="primary" priority="primary" onClick={() => onCreate(createKind)} />
            </HeaderActions>
          }
        />
      }
    >
      {anyItems && <ListStatus results={{ count: (rows ?? []).length, noun: isSnips ? 'snippets' : 'prompts', active: !!q.trim() }} />}
      <div className="mx-auto px-l py-l">
        {rows === null && loadErr ? (
          <LoadError what={isSnips ? 'snippets' : 'prompts'} error={loadErr} onRetry={load} />
        ) : loading ? <ListSkeleton rows={6} what={isSnips ? 'snippets' : 'prompts'} /> : count === 0 ? (
          isSnips ? (
            <EmptyState icon={Puzzle} title={q ? 'No matching snippets' : 'No snippets'} hint={q ? 'Try a different term.' : 'Snippets are reusable fragments other prompts include with {{> name}}. Their variables merge into the including prompt.'} action={!q ? { label: 'New snippet', onClick: () => onCreate('snippets'), icon: Plus } : undefined} />
          ) : tab === 'bundled' ? (
            <EmptyState icon={Package} title={q ? 'No matching prompts' : 'No bundled prompts'} hint={q ? 'Try a different term.' : BUNDLED_HINT} />
          ) : (
            <EmptyState icon={FileText} title={q ? 'No matching prompts' : `No ${tab} prompts`} hint={q ? 'Try a different term.' : `${tab === 'system' ? 'System prompts are bound to a use-case (chat / background / code / goal loop) and injected as the agent system prompt.' : 'User prompts are invoked in chat with filled-in {{variables}}.'} The prompts PersonalClaw ships for its own work are on the Bundled tab.`} action={!q ? { label: 'New prompt', onClick: () => onCreate(createKind), icon: Plus } : undefined} />
          )
        ) : (
          <div className="flex flex-col gap-s">
            {/* The Bundled tab says what it holds, since its rows are not the reader's own and the
                tab name alone does not say why they are kept apart. */}
            {tab === 'bundled' && <p data-type="body-s" className="mb-xs text-on-surface-low">{BUNDLED_HINT}</p>}
            {rows!.map((r) => {
              const Icon = isSnips ? Puzzle : FileText
              const vars = promptVars(r)
              // Right-click / long-press → scoped actions (the shared ContextMenu
              // primitive). Both reuse handlers this surface already invokes: the
              // row-click side-panel open, and the dedicated full-page open the
              // panel's OpenFullPageBar uses (tab-resolved per snippet vs kind).
              const menuItems: ContextMenuItem[] = [
                { icon: <Icon size={15} />, label: 'Open', onSelect: () => setQuery({ open: r.name, edit: null }) },
                { icon: <Maximize2 size={15} />, label: 'Open full page', onSelect: () => onOpen(isSnips ? 'snippets' : tabOf(r, tab), r.name) },
              ]
              return (
                <Disintegrate key={r.name} active={deletingName === r.name} onDone={finishDelete}>
                <ContextMenu items={menuItems}>
                <ListRow accent={sourceTone(r.source)} onClick={() => setQuery({ open: r.name, edit: null })} label={r.name} selected={r.name === openName}>
                  <span className="shrink-0 inline-flex size-10 items-center justify-center rounded-lg" style={{ background: `color-mix(in srgb, ${sourceTone(r.source)} 16%, transparent)` }}><Icon size={19} style={{ color: sourceTone(r.source) }} /></span>
                  <div className="flex-1 min-w-0">
                    <span data-type="label-m" className="truncate text-on-surface font-mono" style={fvs(500)}>{r.name}</span>
                    <div data-type="body-s" className="mt-0.5 flex flex-wrap items-center gap-x-m gap-y-0.5 text-on-surface-low">
                      <span>{sourceLabel(r.source, r.tags)}</span>
                      {isSnips && r.edited && <EditedMark />}
                      {vars.length > 0 && <span>{vars.length} var{vars.length > 1 ? 's' : ''}</span>}
                      {/* 🪤 NO LITERAL `· ` HERE, AND A CONDITIONAL ONE WOULD NOT HELP. This read
                          `· {r.description}` — a separator hard-coded onto the description inside a
                          `flex-wrap` container, so the moment the description wrapped onto its own
                          line that line BEGAN with a bare middle dot. Measured on the demo fixture,
                          39 rows carry a description:

                            1920px   0 stranded        ← the width it was authored at
                            1440px   8
                            1024px  33
                             834px  39  (every row)
                             390px  39  (every row)

                          The canonical sibling (`TasksListPage`'s `MetaLine`) USED TO guard this with
                          `(lead.length > 0 || i > 0) ? '· ' : ''`, and that tests PRESENCE, not line
                          position — `sourceLabel` here always renders, so the conditional form would
                          still have stranded all 39. That sibling has since dropped its glyph for the
                          same reason (4 of 4 stranded at 320px, the width SC 1.4.10 mandates), so there
                          is no longer a conditional form to converge onto — only the gap. A content separator cannot survive wrapping;
                          only a gap can. So this row now uses the one mechanism it ALREADY uses
                          between its first two items — `gap-x-m` alone, no glyph. */}
                      {r.description && <span className="truncate">{r.description}</span>}
                    </div>
                  </div>
                  {(r.tags?.length ?? 0) > 0 && <div className="hidden md:flex shrink-0 gap-1">{r.tags!.slice(0, 2).map((t) => <span key={t} data-type="caption" className="rounded-pill bg-surface-high px-2 h-6 inline-flex items-center text-on-surface-var">{t}</span>)}</div>}
                </ListRow>
                </ContextMenu>
                </Disintegrate>
              )
            })}
          </div>
        )}
      </div>
    </ListBesideDetail>
  )
}
