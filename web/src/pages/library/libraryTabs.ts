import { Blocks, Database, Files, Gauge, Library } from 'lucide-react'
import type { DestinationTab } from '../../app/DestinationTabs'

/** Library's tabs: Artifacts, Memory, Files, Apps and More, with words.
 *
 *  Artifacts is one list of everything kept (notes, files you added, links, the pages and documents
 *  your chats made, report write-ups and what your intents found), at `#/library`. Knowledge and
 *  Artifacts, its two old tabs, are one list now: `#/knowledge` and `#/artifacts` are rows of
 *  `routeRedirects.ts` onto it, and their item pages (`#/knowledge/item/<id>`, `#/artifacts/<slug>`)
 *  draw under the Artifacts tab. Memory's page left Settings for `#/memory`, so `#/settings/memory`
 *  is a redirect row too. Apps is the apps you installed (`#/apps`); the Store, where you find more,
 *  is a tab of Capabilities. More is the Power user view, its switch and its tabs, at the address
 *  each tab always had (`#/library?view=<tab>`); `#/library?view=more` is More itself.
 *
 *  Pure data and two functions, so the shell can read which routes are Library's without loading
 *  a page. */

export type LibraryTabId = 'artifacts' | 'memory' | 'files' | 'apps' | 'more'

/** The Power user view's tabs, in its tab list's order, Library settings pinned last. Each is a
 *  view of the Library's own address (`?view=`), and each opens the More tab. */
export const POWER_TABS = ['graph', 'items', 'tags', 'conflicts', 'decisions', 'settings'] as const
export type PowerTab = (typeof POWER_TABS)[number]
export const isPowerTab = (v: string | undefined): v is PowerTab => (POWER_TABS as readonly string[]).includes(v ?? '')

/** More's own view, while no Power user tab is open: the switch, and what the view adds. */
export const MORE_VIEW = 'more'

/** The tabs, in the order the strip shows them. */
export const LIBRARY_TABS: readonly DestinationTab<LibraryTabId>[] = [
  { id: 'artifacts', label: 'Artifacts', icon: Library, address: 'library' },
  { id: 'memory', label: 'Memory', icon: Database, address: 'memory' },
  { id: 'files', label: 'Files', icon: Files, address: 'files' },
  { id: 'apps', label: 'Apps', icon: Blocks, address: 'apps' },
  { id: 'more', label: 'More', icon: Gauge, address: `library?view=${MORE_VIEW}` },
]

/** Every route Library draws: each tab's page, and the item pages of the two stores it lists. */
export const LIBRARY_ROUTES: ReadonlySet<string> = new Set(['library', 'memory', 'files', 'apps', 'knowledge', 'artifacts'])

/** Whether the shell draws `route` inside Library. */
export const isLibraryRoute = (route: string): boolean => LIBRARY_ROUTES.has(route)

/** The tab an address opens: More for the Library's More view and each Power user tab, else its
 *  route's tab; an item page is the Artifacts tab's. */
export function libraryTabOf(route: string, query: Readonly<Record<string, string>> = {}): LibraryTabId {
  if (route === 'library' && (query.view === MORE_VIEW || isPowerTab(query.view))) return 'more'
  return LIBRARY_TABS.find((t) => t.address === route)?.id ?? 'artifacts'
}
