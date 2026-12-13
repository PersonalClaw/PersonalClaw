import { useEffect, useMemo } from 'react'
import type { RouteProps } from '../../app/useQueryState'
import { AppsSection } from './AppsSection'

// ── The Apps page at its two addresses ────────────────────────────────────────────────────────────
//
// The apps you installed are the Library's Apps tab, `#/apps`, the page's own address (its Native
// and Library views, `?view=native` and the default). The Store, where you find more, is the last
// tab of Capabilities at `#/store`. One page draws both (`AppsSection`, its `view` key choosing), so
// each address here hands it the view it shows and sends a move to the other view to the other
// address.
//
// `#/apps?view=store` was the Store's address. A query value is not a row of `routeRedirects.ts`
// (it maps paths and their keys), so this page lands it, keeping the rest of its query: the address
// is replaced, so Back never returns to it.

/** The address of the view a patch moves to, with the rest of the query, when it is the other
 *  address's view. */
function elsewhere(query: Readonly<Record<string, string>>, view: string): string {
  const rest = new URLSearchParams(Object.entries(query).filter(([k]) => k !== 'view'))
  if (view === 'store') return `store${rest.size ? `?${rest}` : ''}`
  if (view !== 'library') rest.set('view', view)
  return `apps${rest.size ? `?${rest}` : ''}`
}

/** `#/apps`: the apps you installed. */
export function InstalledAppsPage(props: RouteProps) {
  const { query, navigate } = props
  const toStore = query.view === 'store'
  useEffect(() => { if (toStore) navigate(elsewhere(query, 'store'), { replace: true }) }, [toStore]) // eslint-disable-line react-hooks/exhaustive-deps
  const setQuery = useMemo<RouteProps['setQuery']>(() => (patch, opts) => {
    if (patch.view === 'store') navigate(elsewhere({ ...query, ...clean(patch) }, 'store'))
    else props.setQuery(patch, opts)
  }, [props.setQuery, navigate, query]) // eslint-disable-line react-hooks/exhaustive-deps
  if (toStore) return null
  return <AppsSection {...props} setQuery={setQuery} />
}

/** `#/store`: the Store, the Apps page's store view. */
export function StorePage(props: RouteProps) {
  const { query, navigate } = props
  const shown = useMemo(() => ({ ...query, view: 'store' }), [query])
  const setQuery = useMemo<RouteProps['setQuery']>(() => (patch, opts) => {
    // The view's default (Library) is written as no `view` at all.
    if ('view' in patch && patch.view !== 'store') navigate(elsewhere({ ...query, ...clean(patch) }, patch.view || 'library'))
    else {
      const { view: _view, ...rest } = patch
      props.setQuery(rest, opts)
    }
  }, [props.setQuery, navigate, query]) // eslint-disable-line react-hooks/exhaustive-deps
  return <AppsSection {...props} query={shown} setQuery={setQuery} />
}

/** A patch's keys that set a value (a `null` clears its key). */
function clean(patch: Record<string, string | null | undefined>): Record<string, string> {
  return Object.fromEntries(Object.entries(patch).filter((e): e is [string, string] => typeof e[1] === 'string' && e[1] !== ''))
}
