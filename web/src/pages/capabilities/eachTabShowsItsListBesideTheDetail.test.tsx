/** Each Capabilities tab shows its list beside the selected item's detail (#3817).
 *
 *  `docs/design/information-architecture.md` gives Capabilities one layout for all six tabs: the
 *  list beside the selected item's detail, with the item's permissions in the right pane, and a
 *  header holding only Add (Install on the Store tab). From 840 px of content up the list keeps a
 *  fixed width and the detail takes the rest; below it they show one at a time, the detail in
 *  place of the list, with Back returning to it. The 840 px are the room the tab has beside the
 *  sidebar, not the window, so a collapsed and an expanded sidebar at one window width each get
 *  the layout their room allows. The selection is part of the address, so a reload, Back and a
 *  copied link restore it.
 *
 *  Each tab is drawn as the shell draws it: the real hash router under the Capabilities strip,
 *  around the tab's own page, over a gateway that answers the reads each page makes. What is
 *  asserted is what a person sees and the address the bar holds. The window is a width the media
 *  queries answer to, and the tab's box is that window less the sidebar beside it.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { AppCatalogEntry, AppDisclosure, AppSummary } from '../../lib/api'

/** What the gateway answers; every other read stays on its way. */
const answers: Record<string, unknown> = {}

vi.mock('../../lib/useChatSocket', () => ({ useChatSocket: () => {} }))
vi.mock('../../lib/api', async (orig) => {
  const real = await orig<typeof import('../../lib/api')>()
  const gateway = new Proxy({}, {
    get: (_t, method: string) => () => method in answers ? Promise.resolve(structuredClone(answers[method])) : new Promise(() => {}),
  })
  return { ...real, api: gateway }
})

const { useHashRoute } = await import('../../app/useHashRoute')
const { CapabilitiesSection } = await import('./CapabilitiesSection')
const { AgentsSection } = await import('../agents/AgentsSection')
const { SkillsPage } = await import('../skills/SkillsPage')
const { ToolsPage } = await import('../tools/ToolsPage')
const { PromptsSection } = await import('../prompts/PromptsSection')
const { AppsSection } = await import('../apps/AppsSection')
const { resetDataStore } = await import('../../lib/data')

/** The tab pages under the strip, routed as `App.tsx`'s `renderPage` routes them. */
function Capabilities() {
  const r = useHashRoute('capabilities')
  const page = r.route === 'skills' ? <SkillsPage {...r} />
    : r.route === 'tools' ? <ToolsPage {...r} />
    : r.route === 'prompts' ? <PromptsSection {...r} />
    : r.route === 'apps' ? <AppsSection {...r} />
    : <AgentsSection {...r} />
  return <CapabilitiesSection route={r.route} query={r.query} navigate={r.navigate} fallback={<p>Loading</p>}>{page}</CapabilitiesSection>
}

const DISCLOSURE: AppDisclosure = {
  permissions: { network: true }, crons: [], pythonDependencies: [], sidecarDependencies: [],
  requires: [], launches: [], npmPackages: [], writes: [], hasUI: false, uiComponents: '', hasBackend: false, backendSandbox: '',
  providers: [], onInstall: '', onUpdate: '', onEnable: '', onDisable: '', onUninstall: '',
  cliSetup: '', cliDoctor: '', sources: [], mcpServers: [], skills: [], runsAsYou: '',
}

const app = (name: string, displayName: string): AppSummary => ({
  name, displayName, version: '1.0.0', description: `${displayName} app`, enabled: true, origin: 'local',
  source: `/apps/${name}`, icon: '', hasBackend: false, hasUI: false, uiPages: [], isProvider: false, providerType: '',
  hasConfig: false, permissions: { network: true }, tags: [], backendRunning: false, backendPort: null, disclosure: DISCLOSURE,
})

const listing = (name: string, displayName: string): AppCatalogEntry => ({
  name, displayName, description: `${displayName} listing`, version: '1.0.0', icon: '', author: 'core',
  source: '', sourceKind: 'bundled', isProvider: false, providerType: '', tags: [],
  consentKnown: true, permissions: { network: true },
})

/** A gateway with two of everything each tab lists. */
function seed() {
  Object.assign(answers, {
    agents: {
      agents: [
        { name: 'scout', description: 'Finds things', tools: [], skills: ['tidy-notes'], approval_mode: 'auto', revision: 'a1' },
        { name: 'probe', description: 'Pokes things', tools: ['bash', 'read_file'], skills: [], revision: 'a2' },
      ],
      default_agent: 'scout',
    },
    agentProviders: [],
    skills: [
      { key: 'tidy-notes', name: 'tidy-notes', description: 'Tidies notes', always: true, source: 'local', type: 'skill', loaded_by_agents: ['scout'], integrity: 'intact' },
      { key: 'brief', name: 'brief', description: 'Writes a brief', always: false, source: 'local', type: 'skill', loaded_by_agents: [], integrity: 'intact' },
    ],
    skillProposals: { proposals: [], lastReview: null },
    toolsIndex: {
      tools: [
        { name: 'read_file', provider: 'core', description: 'Reads a file', risk_level: 'safe' },
        { name: 'mcp/files/hello', provider: 'files', serverTool: 'hello', description: 'Says hello', risk_level: 'caution', requires_approval: true },
      ],
      load_failures: [],
    },
    importableMcp: { servers: [], unreadable: [], tools: [] },
    mcpPoolStats: null,
    toolGroups: null,
    mcpElicitationServers: ['files'],
    mcpServers: [{ name: 'files', status: 'ok', tools: ['hello'], enabled: true, allowed: true, readOnlyTrust: { trusted: true, listed: { hello: 'd1' } } }],
    prompts: [
      { name: 'greeting', title: 'Greeting', kind: 'user', source: 'user', content: 'Hello {{name}}', variables: [], tags: [] },
      { name: 'farewell', title: 'Farewell', kind: 'user', source: 'user', content: 'Bye', variables: [], tags: [] },
    ],
    snippets: [],
    apps: [app('notes', 'Notes'), app('clips', 'Clips')],
    appCatalog: { bundled: [listing('weather', 'Weather'), listing('maps', 'Maps')], gitSources: [], localSources: [], localApps: [], remoteApps: [], gitApps: [] },
  })
}

/** Each tab: its address, the one action its header holds, a row of its list (`row`, the name its
 *  detail carries; `pick`, the name of the control that selects it) with the address that row
 *  selects, and a second row that stays in the list. */
const TABS = [
  { tab: 'Agents', address: 'agents', add: 'New agent', header: ['More actions', 'New agent'], row: 'scout', pick: 'scout', open: 'native:scout', other: 'probe', noun: 'agents' },
  { tab: 'Skills', address: 'skills', add: 'New skill', header: ['New skill'], row: 'tidy-notes', pick: 'tidy-notes', open: 'tidy-notes', other: 'brief', noun: 'skills' },
  { tab: 'Tools', address: 'tools', add: 'Add tool server', header: ['Show: Any risk', 'More actions', 'Add tool server'], row: 'mcp/files/hello', pick: /^mcp\/files\/hello/, open: 'mcp/files/hello', other: 'read_file', noun: 'tools' },
  { tab: 'Prompts', address: 'prompts', add: 'New prompt', header: ['Sorted by name', 'New prompt'], row: 'greeting', pick: 'greeting', open: 'greeting', other: 'farewell', noun: 'prompts' },
  { tab: 'Apps', address: 'apps', add: 'Install from URL', header: ['Show: All apps · Sorted by name', 'Install from URL'], row: 'Notes', pick: 'Notes — details', open: 'notes', other: 'Clips', noun: 'apps' },
  { tab: 'Store', address: 'apps?view=store', add: 'Install from URL', header: ['Show: All apps · Sorted by name', 'More actions', 'Install from URL'], row: 'Weather', pick: 'Weather — details', open: 'weather', other: 'Maps', noun: 'apps' },
] as const

/** The address with the selection `open` added to it. */
const withOpen = (address: string, open: string) => `${address}${address.includes('?') ? '&' : '?'}open=${encodeURIComponent(open)}`

/** What the shell's sidebar takes from the window beside the page, its 8 px margins included
 *  (`ui/NavRail.tsx`: 196 px expanded by default, 64 px collapsed). */
const SIDEBAR = { expanded: 196 + 16, collapsed: 64 + 16 } as const
type Sidebar = keyof typeof SIDEBAR

/** The window's width, and the sidebar beside the page. */
let room: { window: number; sidebar: Sidebar } = { window: 1440, sidebar: 'expanded' }

/** The tab's box: the window less the sidebar. */
const contentWidth = () => room.window - SIDEBAR[room.sidebar]

/** A narrow window, whichever way the sidebar is: 800 px less the expanded sidebar leaves 588. */
const narrow = () => { room = { window: 800, sidebar: 'expanded' } }

/** Whether `query` holds for the window: its width bounds, and nothing else (no reduced motion, no
 *  dark scheme). */
function windowMatches(query: string): boolean {
  const bounds = [...query.matchAll(/\((max|min)-width:\s*(\d+(?:\.\d+)?)px\)/g)]
  return bounds.length > 0 && bounds.every(([, side, px]) => side === 'max' ? room.window <= Number(px) : room.window >= Number(px))
}

/** The ResizeObservers the page holds, and what each watches. */
const watchers = new Set<{ callback: ResizeObserverCallback; targets: Set<Element>; observer: ResizeObserver }>()

/** The tab's own box, the one element whose size this file gives. */
const isTabBox = (el: Element) => el.matches('[data-capability-layout]')

/** The sidebar collapses or expands, or the window changes width: what watches the tab's box hears
 *  of it, as a ResizeObserver would. */
async function resize(next: Partial<typeof room>) {
  room = { ...room, ...next }
  await act(async () => {
    for (const w of [...watchers]) {
      const entries = [...w.targets].filter(isTabBox)
        .map((target) => ({ target, contentRect: target.getBoundingClientRect() }) as unknown as ResizeObserverEntry)
      if (entries.length) w.callback(entries, w.observer)
    }
  })
  await settle()
}

beforeEach(() => {
  vi.stubGlobal('fetch', () => new Promise(() => {}))
  room = { window: 1440, sidebar: 'expanded' }
  watchers.clear()
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: windowMatches(query),
    media: query, onchange: null,
    addEventListener: () => {}, removeEventListener: () => {}, addListener: () => {}, removeListener: () => {},
    dispatchEvent: () => false,
  }))
  vi.stubGlobal('ResizeObserver', class {
    readonly watcher: { callback: ResizeObserverCallback; targets: Set<Element>; observer: ResizeObserver }
    constructor(callback: ResizeObserverCallback) {
      this.watcher = { callback, targets: new Set(), observer: this as unknown as ResizeObserver }
      watchers.add(this.watcher)
    }
    observe(target: Element) { this.watcher.targets.add(target) }
    unobserve(target: Element) { this.watcher.targets.delete(target) }
    disconnect() { watchers.delete(this.watcher) }
  })
  // Only the tab's box has a width; every other element keeps jsdom's empty box, so nothing else
  // on the page sizes itself by this file's window.
  const box = HTMLElement.prototype.getBoundingClientRect
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    if (!isTabBox(this)) return box.call(this)
    const width = contentWidth()
    return { x: 0, y: 0, top: 0, left: 0, width, height: 800, right: width, bottom: 800, toJSON: () => ({}) } as DOMRect
  })
  localStorage.clear()
  sessionStorage.clear()
  resetDataStore()
  for (const key of Object.keys(answers)) delete answers[key]
  seed()
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

/** Put `address` in the bar with the router's own `navigate`, as a copied link or a reload leaves it
 *  there before the page draws. The URL-navigation doctrine keeps every history write in
 *  `useHashRoute.ts`, so the test borrows the router for one render rather than writing the bar. */
function putInTheBar(address: string) {
  let go: ReturnType<typeof useHashRoute>['navigate'] | undefined
  function Bar() { go = useHashRoute('capabilities').navigate; return null }
  render(<Bar />)
  act(() => go?.(address, { replace: true }))
  cleanup()
}

/** Open `address` as a copied link or a reload does, and let the page settle. */
async function open(address: string) {
  cleanup()
  resetDataStore()
  putInTheBar(address)
  render(<Capabilities />)
  await settle()
}

async function settle() {
  for (let i = 0; i < 12; i++) await act(async () => { await new Promise((r) => setTimeout(r, 15)) })
}

/** The tab page's own header: the bar under the Capabilities strip. */
const pageHeader = () => document.querySelectorAll('header')[1] as HTMLElement

/** The buttons a person can reach in it, by what they say. */
const headerActions = () => within(pageHeader()).queryAllByRole('button').map((b) => (b.getAttribute('aria-label') ?? b.textContent ?? '').trim())

/** The list pane, and the detail open beside it or in its place. */
const listPane = () => document.querySelector('[data-capability-list]') as HTMLElement | null
const detail = (name: string) => screen.queryByRole('region', { name })

/** The rows of the Permissions section in `region`, as label → what it says. */
function permissions(region: HTMLElement): Record<string, string> {
  const heading = within(region).getByRole('heading', { name: 'Permissions' })
  const section = heading.closest('section') as HTMLElement
  const out: Record<string, string> = {}
  for (const dt of section.querySelectorAll('dt')) out[dt.textContent ?? ''] = (dt.nextElementSibling?.textContent ?? '').trim()
  return out
}

describe('the header holds the tab’s controls, the one that adds last', () => {
  // Its filter, named for what it shows; the `…` with the tab's other actions; and the action that
  // adds, last when it is the tab's primary (it ends the row, after the `…`). The search and the
  // view switch are a field and radios, not buttons.
  it.each(TABS)('$tab: $header', async ({ address, add, header }) => {
    await open(address)
    expect(headerActions()).toEqual(header)
    expect(headerActions().filter((n) => n !== 'More actions').at(-1)).toBe(add)
  })

  it('the Agents header’s `…` holds Sync and Export, and they still act', async () => {
    await open('agents')
    fireEvent.click(screen.getByRole('button', { name: 'More actions' }))
    expect(screen.getByRole('button', { name: 'Sync agents' })).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Export to Claude Code' }))
    await settle()
    expect(location.hash).toBe('#/agents?export=1')
  })

  it('the Tools header’s `…` holds Re-probe', async () => {
    await open('tools')
    fireEvent.click(screen.getByRole('button', { name: 'More actions' }))
    expect(screen.getByRole('button', { name: 'Re-probe MCP servers' })).toBeTruthy()
  })

  it('the Store header’s `…` holds Manage Sources, and opens them', async () => {
    await open('apps?view=store')
    fireEvent.click(screen.getByRole('button', { name: 'More actions' }))
    fireEvent.click(screen.getByRole('button', { name: 'Manage Sources' }))
    await settle()
    expect(detail('Manage Sources')).toBeTruthy()
  })

  it('Proposals is a view of Skills beside Installed and Browse', async () => {
    await open('skills')
    const views = screen.getByRole('radiogroup', { name: 'Skills view' })
    expect(within(views).getAllByRole('radio').map((r) => r.textContent)).toEqual(['Installed', 'Browse', 'Proposals'])
    fireEvent.click(within(views).getByRole('radio', { name: 'Proposals' }))
    await settle()
    expect(location.hash).toBe('#/skills?mode=proposals')
  })

  it('the Prompts view switch is in the header\'s actions, before the one that adds', async () => {
    await open('prompts')
    const views = within(pageHeader()).getByRole('radiogroup', { name: 'Prompts view' })
    expect(within(views).getAllByRole('radio').map((r) => r.textContent)).toEqual(['User', 'System', 'Bundled', 'Snippets'])
    expect(views.closest('[data-header-left]'), 'in the actions cluster, not beside the title').toBeNull()
    const add = within(pageHeader()).getByRole('button', { name: 'New prompt' })
    expect(views.compareDocumentPosition(add) & Node.DOCUMENT_POSITION_FOLLOWING, 'New prompt comes after it').toBeTruthy()
  })
})

describe('the list sits beside the selected item\'s detail', () => {
  it.each(TABS)('$tab: the detail opens in a panel of its own width, and the list takes the rest', async ({ address, open: id, row, other }) => {
    await open(withOpen(address, id))
    const pane = detail(row)
    expect(pane, `no detail named ${row}`).toBeTruthy()
    const list = listPane()
    expect(list, 'no list pane').toBeTruthy()
    expect(list!.style.width, 'the list has no width of its own beside a panel').toBe('')
    expect(list!.className.split(/\s+/)).toContain('flex-1')
    const frame = pane!.closest<HTMLElement>('[data-list-panel]')
    expect(frame, 'the detail is in the panel').toBeTruthy()
    // The detail comes with the tab's read, after the list.
    await waitFor(() => expect(frame!.style.width, 'the panel opens at its default width').toBe('480px'))
    expect(list!.parentElement, 'the list and the panel share one row').toBe(frame!.parentElement)
    expect(list!.compareDocumentPosition(frame!) & Node.DOCUMENT_POSITION_FOLLOWING, 'the panel is to the right').toBeTruthy()
    expect(within(list!).getAllByText(other).length, 'the rest of the list stays in view').toBeGreaterThan(0)
  })

  it('Close and Escape each close the detail, and the list takes the whole width again', async () => {
    await open(withOpen('agents', 'native:scout'))
    fireEvent.click(within(detail('scout')!).getByRole('button', { name: 'Close' }))
    await settle()
    expect(location.hash).toBe('#/agents')
    expect(detail('scout')).toBeNull()
    expect(listPane()!.style.width).toBe('')

    await open(withOpen('agents', 'native:scout'))
    fireEvent.keyDown(window, { key: 'Escape' })
    await settle()
    expect(location.hash).toBe('#/agents')
    expect(detail('scout')).toBeNull()
  })

  it('with nothing selected the list takes the whole width and no detail is open', async () => {
    await open('agents')
    expect(listPane()!.style.width).toBe('')
    expect(screen.queryByRole('region')).toBeNull()
  })

  it.each(TABS)('$tab: under 840 px of content the detail shows in place of the list, and Back returns to it', async ({ address, open: id, row, other, noun }) => {
    narrow()
    await open(withOpen(address, id))
    expect(detail(row), `no detail named ${row}`).toBeTruthy()
    expect(listPane()!.hidden, 'the list is out of view while the detail shows').toBe(true)
    fireEvent.click(screen.getByRole('button', { name: `Back to ${noun}` }))
    await settle()
    expect(location.hash, 'Back clears the selection from the address').toBe(`#/${address}`)
    expect(detail(row)).toBeNull()
    expect(listPane()!.hidden).toBe(false)
    expect(within(listPane()!).getAllByText(other).length).toBeGreaterThan(0)
  })
})

/** Whether the list and the detail sit side by side: the detail with its Close in a panel beside a
 *  list kept in view, or the detail in the list's place with Back to it. */
function layoutOf(name: string): 'beside' | 'one at a time' {
  const pane = detail(name)
  expect(pane, `no detail named ${name}`).toBeTruthy()
  const list = listPane()!
  if (!list.hidden) {
    expect(pane!.closest('[data-list-panel]'), 'beside the list, the detail is in its panel').toBeTruthy()
    expect(within(pane!).getByRole('button', { name: 'Close' })).toBeTruthy()
    return 'beside'
  }
  expect(within(pane!).getByRole('button', { name: 'Back to agents' })).toBeTruthy()
  return 'one at a time'
}

describe('the switch reads the room the tab has beside the sidebar, not the window', () => {
  // The window media queries answer to, the sidebar beside the page, the room that leaves the tab,
  // and the layout that room gets. 840 px of content is the line: an expanded sidebar at an 840 px
  // window leaves 628, where a detail beside the 360 px list would get under 270.
  it.each([
    { window: 840, sidebar: 'expanded', content: 628, layout: 'one at a time' },
    { window: 840, sidebar: 'collapsed', content: 760, layout: 'one at a time' },
    { window: 919, sidebar: 'collapsed', content: 839, layout: 'one at a time' },
    { window: 920, sidebar: 'collapsed', content: 840, layout: 'beside' },
    { window: 920, sidebar: 'expanded', content: 708, layout: 'one at a time' },
    { window: 1051, sidebar: 'expanded', content: 839, layout: 'one at a time' },
    { window: 1052, sidebar: 'expanded', content: 840, layout: 'beside' },
  ] as const)('a $window px window with the sidebar $sidebar leaves $content px: $layout', async ({ window: w, sidebar, content, layout }) => {
    room = { window: w, sidebar }
    expect(contentWidth()).toBe(content)
    await open(withOpen('agents', 'native:scout'))
    expect(layoutOf('scout')).toBe(layout)
  })

  it('at one window width, collapsing and expanding the sidebar moves the detail in and out beside the list', async () => {
    room = { window: 920, sidebar: 'collapsed' }
    await open(withOpen('agents', 'native:scout'))
    expect(layoutOf('scout')).toBe('beside')

    await resize({ sidebar: 'expanded' })
    expect(layoutOf('scout'), 'the expanded sidebar leaves 708 px').toBe('one at a time')
    expect(location.hash, 'the selection stays open through it').toBe(`#/${withOpen('agents', 'native:scout')}`)

    await resize({ sidebar: 'collapsed' })
    expect(layoutOf('scout'), 'collapsed again, 840 px').toBe('beside')
    expect(within(listPane()!).getAllByText('probe').length, 'the rest of the list is back in view').toBeGreaterThan(0)
  })

  it('the window narrowing under a collapsed sidebar is read the same way', async () => {
    room = { window: 1440, sidebar: 'collapsed' }
    await open(withOpen('agents', 'native:scout'))
    expect(layoutOf('scout')).toBe('beside')
    await resize({ window: 900 })
    expect(layoutOf('scout'), '820 px of content').toBe('one at a time')
  })
})

describe('the focus follows a choice under 840 px of content', () => {
  it('a row chosen there hands the focus to the detail\'s heading, and Back hands it back to the row', async () => {
    narrow()
    await open('agents')
    const row = screen.getByRole('button', { name: 'probe' })
    row.focus()
    fireEvent.click(row)
    await settle()
    expect(document.activeElement, 'the chosen row left the screen, so the focus is on what took its place')
      .toBe(within(detail('probe')!).getByRole('heading', { name: 'probe' }))
    fireEvent.click(screen.getByRole('button', { name: 'Back to agents' }))
    await settle()
    expect(document.activeElement, 'back on the row it came from').toBe(screen.getByRole('button', { name: 'probe' }))
  })

  it('a detail an address opens takes no focus', async () => {
    narrow()
    await open(withOpen('agents', 'native:probe'))
    expect(document.activeElement).toBe(document.body)
  })
})

describe('the right pane says what the selected item may do', () => {
  it('an agent: its approval, and the tools and skills it may use', async () => {
    await open(withOpen('agents', 'native:scout'))
    expect(permissions(detail('scout')!)).toEqual({ Approval: 'Auto-approve all', Tools: 'All available tools', Skills: 'tidy-notes' })
    await open(withOpen('agents', 'native:probe'))
    expect(permissions(detail('probe')!)).toEqual({ Approval: 'Default (hook-based)', Tools: 'bash, read_file', Skills: 'All available skills' })
  })

  it("an agent on an agent CLI: its tool list holds for PersonalClaw's tools, its skill list not", async () => {
    (answers.agents as { agents: Record<string, unknown>[] }).agents[0].provider = 'acp:kiro-cli'
    await open(withOpen('agents', 'native:scout'))
    const rows = permissions(detail('scout')!)
    expect(rows.Tools).toMatch(/^All of PersonalClaw's tools\. .*'s own built-in tools follow its permission mode\.$/)
    expect(rows.Skills).toMatch(/^Not applied: .* loads its own skills, and a skill list holds only on PersonalClaw's own agent\.$/)
  })

  it('a skill: where it loads, and the agents it reaches', async () => {
    await open(withOpen('skills', 'tidy-notes'))
    expect(permissions(detail('tidy-notes')!)).toEqual({ Loads: 'Into every session', Agents: 'scout, and every agent with no skill list' })
    await open(withOpen('skills', 'brief'))
    expect(permissions(detail('brief')!)).toEqual({ Loads: 'When it is relevant', Agents: 'Every agent with no skill list' })
  })

  it('a tool server\'s tool: what it is, and the trust its server holds', async () => {
    await open(withOpen('tools', 'mcp/files/hello'))
    expect(permissions(detail('mcp/files/hello')!)).toEqual({
      Risk: 'Caution', Approval: 'Needed before it runs',
      Server: 'files', 'Read-only labels': 'Trusted', Questions: 'May ask you questions',
    })
    await open(withOpen('tools', 'read_file'))
    expect(permissions(detail('read_file')!)).toEqual({ Risk: 'Safe', Approval: 'Not needed' })
  })

  it.each([['Apps', 'apps', 'notes', 'Notes'], ['Store', 'apps?view=store', 'weather', 'Weather']] as const)(
    '%s: the app\'s declared permissions are in the right pane', async (_tab, address, id, name) => {
      await open(withOpen(address, id))
      expect(within(detail(name)!).getByTestId('app-disclosure').textContent).toMatch(/Network access/)
    })
})

describe('the selection is part of the address', () => {
  it.each(TABS)('$tab: choosing a row writes it, Back closes it, and a reload or a copied link opens it again', async ({ address, open: id, row, pick }) => {
    await open(address)
    fireEvent.click(screen.getAllByRole('button', { name: pick })[0])
    await settle()
    expect(location.hash).toBe(`#/${withOpen(address, id)}`)
    expect(detail(row)).toBeTruthy()

    // Choosing a row is a step of its own, so Back undoes it.
    history.back()
    await act(async () => {
      for (let i = 0; i < 100 && location.hash !== `#/${address}`; i++) await new Promise((r) => setTimeout(r, 10))
    })
    await settle()
    expect(location.hash).toBe(`#/${address}`)
    expect(detail(row), 'Back closes the detail').toBeNull()

    await open(withOpen(address, id))
    expect(detail(row), 'the copied link opens the same item').toBeTruthy()
  })
})
