/** Every address the dashboard has shipped, and where each one came from (#3819).
 *
 *  An address is a hash route as the address bar holds it after `#/`: `<route>/<sub...>?<query>`
 *  (`useHashRoute`). Each entry is one the app has handed out, or still hands out: a row of the
 *  router's own tables, a command palette row, a link the desktop shell or a notification opens, a
 *  link the gateway writes into an Inbox item, a notification or a reply, and the sub-routes and
 *  substates each section documents in its header comment. A link someone kept (a bookmark, an old
 *  transcript, a copied URL) has to keep opening, so an entry is never dropped when its page moves:
 *  it gains a `lands` naming where it opens now, and the move retires it with a row of
 *  `routeRedirects.ts`, the one table the router sends an old address through.
 *
 *  What holds this list to its sources, and the app to this list:
 *
 *    · `everyShippedRouteResolves.test.tsx` opens every entry in the real shell, fresh, as a copied
 *      URL is opened, and asserts it settles on `lands` (the entry itself when it has none) and
 *      renders a page: not the dashboard the URL corrector falls back to, not the switch's "isn't
 *      available", not an error, not nothing;
 *    · `everyProducedLinkIsAShippedRoute.test.ts` reads each producer that can be read from here
 *      (the router's tables, the palette's rows, the `personalclaw://` parser, the menu-bar item,
 *      the notification and approval routes, the e2e route manifest) and fails on an address that
 *      producer makes and this list lacks, and on an entry naming a producer that does not make it.
 *
 *  The router's top-level routes and Settings' pages carry `since`: the first release tag whose
 *  `web/src/app/App.tsx` (`NAV`, `ROUTABLE`, `SHELL_ROUTES`) or `SettingsPage.tsx` (`SUBPAGES`)
 *  had them, read with `git show <tag>:<file>`. A route on main that no tag has yet carries
 *  `UNRELEASED`, and the tag cut later writes its own name in its place.
 *
 *  A parameter is a sample (`SAMPLE`), shaped like the real thing, never a record any home holds,
 *  so an entry opens its page's own state for an address whose record is missing. Pure data: no
 *  DOM, no imports, so a test that only reads it runs without one.
 */

/** The release tags, oldest first. */
export const RELEASES = ['v0.1.0', 'v0.1.1', 'v0.1.2', 'v0.1.3', 'v0.2.0', 'v0.2.1', 'v0.2.2', 'v0.2.3'] as const
export type Release = (typeof RELEASES)[number]

/** The `since` of a route main has and no tag does yet. */
export const UNRELEASED = 'unreleased' as const

/** Where an address came from. */
export type RouteSource =
  /** The router's tables, `web/src/app/App.tsx` `NAV`, `ROUTABLE` and `SHELL_ROUTES`, at a release
   *  tag or on main. Top-level routes only. */
  | 'router'
  /** A command palette row (`commands` in `App.tsx`, the keymap's rows among them). */
  | 'palette'
  /** A `personalclaw://` link, as `desktop/deepLinks.js` turns it into a hash. */
  | 'deep-link'
  /** The menu-bar item and Quick Capture, `desktop/trayPresence.js` `DEEP_LINKS`. */
  | 'tray'
  /** A native notification's tap, `lib/nativeNotifications.ts` `NOTIFICATION_SOURCE_ROUTES`. */
  | 'notification'
  /** Where an approval is answered, `app/approvalDestination.ts`. */
  | 'approval'
  /** The menu-bar companion app: it opens a loop's page, and an approval on the phone's page. */
  | 'companion-app'
  /** A link the gateway writes into a notification, an Inbox item, an agent's reply or a paired
   *  phone's way in. */
  | 'gateway'
  /** A section's header comment, a guide under `docs/`, or the e2e route manifest. */
  | 'documented'

export interface ShippedRoute {
  /** The address after `#/`, its parameters percent-encoded as the router writes them. */
  readonly route: string
  /** Every producer known to make it. */
  readonly from: readonly RouteSource[]
  /** The first release that had it, where the tags were read (see the header), or `UNRELEASED`. */
  readonly since?: Release | typeof UNRELEASED
  /** Where the shell settles when it opens this address, when that is not the address itself: a
   *  retired address's row in `routeRedirects.ts`, a page's own landing, or a link's own words
   *  rewritten into the ones the page reads. */
  readonly lands?: string
  /** Opened on a home whose first-run setup is not done. Every other entry is opened signed in,
   *  set up, on an empty home. */
  readonly home?: 'new'
}

/** The sample parameters. */
export const SAMPLE = {
  chat: 'chat-1-1792387100',
  room: 'team-review',
  project: 'p-0a1b2c3d',
  loop: 'a17c3f92',
  code: '950626ff',
  knowledge: 'k-0a1b2c3d',
  /** A knowledge item id as the store writes them (a uuid4): a report's write-up, which a report's
   *  notification opens only for an id of this shape. */
  writeUp: '0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d',
  intent: 'cheap-ways-to-cut-the-power-bill',
  artifact: 'report-1',
  /** A report's id as the store mints them (`rpt-` and eight hex digits). */
  report: 'rpt-0a1b2c3d',
  run: '11b9a34c',
  node: 'synthesize',
  workflow: 'daily-digest',
  trigger: 'tr-0a1b2c3d',
  task: 'ta-0a1b2c3d',
  app: 'an-app',
  approval: 'ap-0a1b2c3d',
  prompt: 'greeting',
  preset: 'morning-brief',
  agent: 'writer',
  commit: '0a1b2c3',
  server: 'files',
  notification: '2026-10-20T09:00:00+00:00',
} as const

const S = SAMPLE

export const SHIPPED_ROUTES: readonly ShippedRoute[] = [
  // ── The router's top-level routes ─────────────────────────────────────────────────────────────
  { route: 'dashboard', from: ['router', 'palette', 'deep-link', 'tray', 'documented'], since: 'v0.1.0' },
  { route: 'chat', from: ['router', 'palette', 'deep-link', 'notification', 'documented'], since: 'v0.1.0' },
  { route: 'projects', from: ['router', 'palette', 'deep-link', 'documented'], since: 'v0.1.0' },
  // Library (#3815): one sidebar row, whose tabs are Library, Memory and Files. Its list is the Knowledge
  // list and the Artifacts grid in one (#6101): their addresses are redirect rows onto it, and the
  // router still serves both for their item pages.
  { route: 'library', from: ['router', 'palette', 'deep-link', 'notification'], since: UNRELEASED },
  { route: 'knowledge', from: ['router', 'deep-link', 'documented'], since: 'v0.1.0', lands: 'library' },
  // Library's Memory tab, which was Settings › Memory.
  { route: 'memory', from: ['router', 'palette', 'deep-link', 'documented'], since: UNRELEASED },
  { route: 'tasks', from: ['router', 'palette', 'deep-link', 'notification', 'documented'], since: 'v0.1.0' },
  { route: 'inbox', from: ['router', 'palette', 'deep-link', 'tray', 'notification', 'approval', 'documented'], since: 'v0.1.0' },
  // Automations (#3816): one sidebar row, whose tabs are the one list and Workflows. The list's
  // address from before, `#/triggers`, opens it still.
  { route: 'automations', from: ['router', 'palette', 'deep-link', 'documented'], since: UNRELEASED },
  { route: 'triggers', from: ['router', 'deep-link', 'notification', 'gateway', 'documented'], since: 'v0.1.0' },
  { route: 'files', from: ['router', 'palette', 'deep-link', 'documented'], since: 'v0.1.0' },
  { route: 'artifacts', from: ['router', 'deep-link', 'documented'], since: 'v0.1.3', lands: 'library' },
  { route: 'terminal', from: ['router', 'palette', 'deep-link', 'documented'], since: 'v0.1.0' },
  // Capabilities (#3817): one sidebar row, whose tabs are the five routes below it and the Store.
  { route: 'capabilities', from: ['router', 'palette', 'deep-link'], since: UNRELEASED },
  { route: 'agents', from: ['router', 'palette', 'deep-link', 'notification', 'documented'], since: 'v0.1.0' },
  { route: 'tools', from: ['router', 'palette', 'deep-link', 'notification', 'documented'], since: 'v0.1.0' },
  { route: 'skills', from: ['router', 'palette', 'deep-link', 'notification', 'documented'], since: 'v0.1.0' },
  { route: 'learning', from: ['router', 'palette', 'deep-link', 'notification', 'documented'], since: 'v0.2.0' },
  { route: 'prompts', from: ['router', 'palette', 'deep-link', 'documented'], since: 'v0.1.0' },
  // Automations' Workflows tab (#3816), at the address its page always had.
  { route: 'workflows', from: ['router', 'palette', 'deep-link', 'documented'], since: 'v0.1.0' },
  { route: 'apps', from: ['router', 'palette', 'deep-link', 'notification', 'documented'], since: 'v0.1.0' },
  { route: 'settings', from: ['router', 'palette', 'deep-link', 'tray', 'documented'], since: 'v0.1.0' },
  // Notifications are a filter of the Inbox (#3818): the route stays, retired to the filter.
  { route: 'notifications', from: ['router', 'deep-link', 'notification', 'documented'], since: 'v0.1.0', lands: 'inbox?filter=notifications' },
  { route: 'discover', from: ['router', 'palette', 'deep-link', 'documented'], since: 'v0.1.2' },
  { route: 'mission-control', from: ['router', 'palette', 'deep-link', 'tray', 'documented'], since: 'v0.2.0' },
  { route: 'loop', from: ['router', 'palette', 'deep-link', 'documented'], since: 'v0.1.0' },
  // The bare loops and code routes fold into the one loop composer (`LoopsSection`, `CodeSection`).
  { route: 'loops', from: ['router', 'deep-link', 'notification', 'documented'], since: 'v0.1.0', lands: 'loop' },
  { route: 'code', from: ['router', 'deep-link', 'gateway'], since: 'v0.1.0', lands: 'loop?kind=code' },
  // The host of an app's page (`AppHostPage`). Bare, it names no app and says so.
  { route: 'app', from: ['router', 'deep-link'], since: 'v0.1.0' },
  // The shell's own full-screen routes. Setup is opened on a home that has not done it; on one that
  // has, `#/onboarding` leaves for Home.
  { route: 'onboarding', from: ['router', 'documented'], since: 'v0.1.0', home: 'new', lands: 'onboarding/name' },
  { route: 'onboarding', from: ['router', 'documented'], since: 'v0.1.0', lands: 'dashboard' },
  { route: 'companion', from: ['router', 'gateway', 'documented'], since: 'v0.2.0' },
  // The buddy playground (#3892), at its address only; `#/buddy` alone opens it too.
  { route: 'buddy', from: ['router'], since: UNRELEASED },
  { route: 'buddy/playground', from: ['documented'] },
  { route: 'buddy/playground?tab=day', from: ['documented'] },
  { route: 'buddy/playground?tab=poses', from: ['documented'] },
  { route: 'buddy/playground?tab=card', from: ['documented'] },

  // ── Home ──────────────────────────────────────────────────────────────────────────────────────
  { route: 'dashboard?safe=1', from: ['documented'] },
  // Home's Attention view became Needs you, a page of its own: its old address lands there with a
  // replace, an open card kept, and Needs you's old Overview address lands on Home.
  { route: 'dashboard?view=attention', from: ['documented'], lands: 'mission-control' },
  { route: `dashboard?view=attention&open=waiting%3Aapproval%3A${S.approval}`, from: ['documented'], lands: `mission-control?open=waiting%3Aapproval%3A${S.approval}` },
  { route: 'mission-control?view=overview', from: ['documented'], lands: 'dashboard' },
  // An ask opened on Needs you with its panel: the band's Answer, ⌘⌥A on a grant, a proposal or a note.
  { route: `mission-control?open=waiting%3Aapproval%3A${S.approval}`, from: ['documented'] },

  // ── Chat ──────────────────────────────────────────────────────────────────────────────────────
  { route: 'chat/new', from: ['palette', 'documented'] },
  { route: 'chat/history', from: ['documented'] },
  { route: 'chat/history?view=board', from: ['documented'] },
  { route: 'chat/history?origin=room', from: ['documented'] },
  { route: `chat/${S.chat}`, from: ['palette', 'approval', 'gateway', 'documented'] },
  // A search result opens its chat with the find bar seeded; the bar takes the term and the address
  // drops it (`useTranscript`).
  { route: `chat/${S.chat}?find=report`, from: ['palette', 'gateway'], lands: `chat/${S.chat}` },
  { route: `chat/room/${S.room}`, from: ['approval', 'documented'] },
  // No room named: the list of rooms, in place (`RoomsRedirect`).
  { route: 'chat/room', from: ['documented'], lands: 'chat/history?origin=room' },
  // A link's own words for a chat's state (`linkState.ts`): a new thread's draft rides as `seed`,
  // and the pane it names opens as that pane's own flag.
  { route: 'chat/new?prompt=draft+this', from: ['deep-link'], lands: 'chat/new?seed=draft+this' },
  { route: 'chat/new?pane=history', from: ['deep-link'], lands: 'chat/new?history=1' },
  { route: `chat/new?project=${S.project}`, from: ['deep-link', 'palette'] },
  { route: 'chat/new?mode=plan', from: ['deep-link'] },
  { route: `chat/${S.chat}?pane=activity&file=src%2Fapp.py`, from: ['deep-link', 'documented'], lands: `chat/${S.chat}?file=src%2Fapp.py&activity=1` },
  // Library items a link attaches (`attach`, `linkState.ts`): chips in the composer of a new chat
  // or a chat you were in, never sent; read together with `project`. The chat takes the key off
  // the address once it has read it (`linkAttachments`), so a chip taken out stays out.
  { route: `chat/new?attach=knowledge%3A${S.knowledge}%2Cartifact%3A${S.artifact}`, from: ['documented'], lands: 'chat/new' },
  { route: `chat/new?project=${S.project}&attach=knowledge%3A${S.knowledge}`, from: ['documented'], lands: `chat/new?project=${S.project}` },
  { route: `chat/${S.chat}?attach=artifact%3A${S.artifact}`, from: ['documented'], lands: `chat/${S.chat}` },

  // ── Projects ──────────────────────────────────────────────────────────────────────────────────
  { route: `projects/${S.project}`, from: ['palette', 'documented'] },
  // A project row's Rename opens its page with the title in edit mode; the page drops the key.
  { route: `projects/${S.project}?rename=1`, from: ['documented'], lands: `projects/${S.project}` },
  // The palette's New project and Import a project reach the list through its address, which it
  // reads once and drops: the dialog opens, and the file picker only within the palette's press.
  { route: 'projects?new=1', from: ['palette'], lands: 'projects' },
  { route: 'projects?import=1', from: ['palette'], lands: 'projects' },
  // Retired with the list's Chats by project view and its peek: the list keeps the search, and a
  // peek opens the project's own page.
  { route: 'projects?view=chats&q=garden', from: ['documented'], lands: 'projects?q=garden' },
  { route: `projects?peek=${S.project}`, from: ['documented'], lands: `projects/${S.project}` },
  // A project's page (PROJ PR 4): its search, and one detail beside the work at a time (`?open=`,
  // pushed, so Back closes it): a waiting item, a task, the task form, the folder's tree, and what a
  // new chat there is told. Each keeps its address and draws its detail's own loading state.
  { route: `projects/${S.project}?q=gate`, from: ['documented'] },
  { route: `projects/${S.project}?open=need%3Aapproval%3Aa-1`, from: ['documented'] },
  { route: `projects/${S.project}?open=task%3At-e2e-1`, from: ['documented'] },
  { route: `projects/${S.project}?open=task%3Anew`, from: ['documented'] },
  { route: `projects/${S.project}?open=folder`, from: ['documented'] },
  { route: `projects/${S.project}?open=told`, from: ['documented'] },
  // The library's parts beside a project's work (PROJ PR 4, its second PR): an item's preview, and the
  // library's note, link and recorder forms filing into the project.
  { route: `projects/${S.project}?open=artifact%3A${S.artifact}`, from: ['documented'] },
  { route: `projects/${S.project}?open=knowledge%3A${S.knowledge}`, from: ['documented'] },
  { route: `projects/${S.project}?open=note%3Anew`, from: ['documented'] },
  { route: `projects/${S.project}?open=link%3Anew`, from: ['documented'] },
  { route: `projects/${S.project}?open=audio%3Anew`, from: ['documented'] },
  // The old page's side panels, retired: the page maps each as it opens, before its project read
  // answers, replacing the entry.
  // The Tasks view keeps `list` for a list it holds; on an empty home there is none, so it settles on the view.
  { route: `projects/${S.project}?panel=tasks%3Atl-1`, from: ['documented'], since: 'v0.1.0', lands: `projects/${S.project}?tab=tasks` },
  { route: `projects/${S.project}?panel=dir%3Aworkspace`, from: ['documented'], since: 'v0.1.0', lands: `projects/${S.project}?open=folder` },
  { route: `projects/${S.project}?panel=dir%3Acontext`, from: ['documented'], since: 'v0.1.0', lands: `projects/${S.project}?open=told` },
  // A project's Tasks view (#3818), the task list and board held to it, with #/tasks's keys.
  { route: `projects/${S.project}?tab=tasks`, from: ['documented'] },
  { route: `projects/${S.project}?tab=tasks&view=board`, from: ['documented'] },

  // ── Knowledge ─────────────────────────────────────────────────────────────────────────────────
  { route: 'knowledge/new', from: ['documented'] },
  { route: `knowledge/item/${S.knowledge}`, from: ['palette', 'gateway', 'documented'] },
  // A report's write-up: the palette's report hit, the Inbox finding, and the report's notification.
  { route: `knowledge/item/${S.writeUp}`, from: ['palette', 'notification'] },
  { route: `knowledge/item/${S.knowledge}?read=1`, from: ['documented'] },
  // Opened from a project's page: its back control names the project and returns there (#6101).
  { route: `knowledge/item/${S.knowledge}?back=project:${S.project}`, from: ['documented'] },
  { route: `knowledge/item/${S.knowledge}?loc=p3`, from: ['gateway'] },
  // The old Sources and Reports pages: each lands on its own group of the library's set-up panel.
  { route: 'knowledge/sources', from: ['documented'], lands: 'library?setup=feeds' },
  { route: 'knowledge/sources/new', from: ['documented'], lands: 'library?setup=source:new' },
  { route: 'knowledge/reports', from: ['documented'], lands: 'library?setup=reports' },
  // The old Knowledge page's views: the library keeps `view`, and draws each in place.
  { route: 'knowledge?view=graph', from: ['documented'], lands: 'library?view=graph' },
  { route: 'knowledge?view=home', from: ['documented'], lands: 'library?view=home' },
  // The item list's own key, from when the view was called Library.
  { route: 'knowledge?view=library', from: ['documented'], lands: 'library?view=library' },
  { route: 'knowledge?view=intents', from: ['documented'], lands: 'library?view=intents' },
  { route: `knowledge?view=intents&intent=${S.intent}`, from: ['documented'], lands: `library?view=intents&intent=${S.intent}` },
  { route: 'knowledge?view=tags', from: ['documented'], lands: 'library?view=tags' },
  { route: 'knowledge?view=conflicts', from: ['documented'], lands: 'library?view=conflicts' },
  { route: 'knowledge?view=decisions', from: ['documented'], lands: 'library?view=decisions' },

  // ── Library ───────────────────────────────────────────────────────────────────────────────────
  // The set-up panel and its forms in the pane (#6101): the palette's Action rows open the panel and
  // its three New forms; the old Sources and Reports pages land on their groups.
  { route: 'library?setup=all', from: ['palette', 'documented'] },
  { route: 'library?setup=intent:new', from: ['palette', 'documented'] },
  { route: 'library?setup=source:new', from: ['palette', 'documented'] },
  { route: 'library?setup=report:new', from: ['palette', 'documented'] },
  { route: 'library?setup=feeds', from: ['documented'] },
  { route: 'library?setup=reports', from: ['documented'] },
  { route: 'library?manage=tags', from: ['documented'] },
  { route: 'library?q=backup', from: ['documented'] },
  { route: 'library?layout=grid', from: ['documented'] },
  // The Power user view's tabs, each at its own address (a link shows its tab whatever the setting).
  // More: the Power user view's switch and its tabs (each tab below opens it).
  { route: 'library?view=more', from: ['documented'] },
  { route: 'library?view=graph', from: ['documented'] },
  { route: 'library?view=tags', from: ['documented'] },
  { route: 'library?view=conflicts', from: ['documented'] },
  { route: 'library?view=decisions', from: ['documented'] },
  { route: 'library?view=settings', from: ['documented'] },
  { route: 'library?view=home', from: ['documented'] },
  { route: 'library?view=library', from: ['documented'] },
  { route: 'library?view=intents', from: ['documented'] },
  { route: `library?view=intents&intent=${S.intent}`, from: ['documented'] },
  // A project's things, and one thing selected: a copied link, and the palette's report and findings hits.
  { route: `library?project=${S.project}`, from: ['documented'] },
  { route: `library?project=${S.project}&store=knowledge`, from: ['documented'] },
  { route: `library?project=${S.project}&store=artifacts`, from: ['documented'] },
  { route: `library?item=artifact:${S.artifact}`, from: ['documented'] },
  { route: `library?item=knowledge:${S.knowledge}`, from: ['documented'] },
  // A report with no write-up yet: the palette's hit, and its finding's notification.
  { route: `library?item=report:${S.report}`, from: ['palette', 'notification'] },
  { route: `library?item=findings:${S.intent}`, from: ['palette'] },

  // ── Tasks ─────────────────────────────────────────────────────────────────────────────────────
  { route: 'tasks/new', from: ['documented'] },
  { route: 'tasks?view=board', from: ['documented'] },
  { route: `tasks?view=board&scope=${S.project}`, from: ['documented'] },
  { route: `tasks?open=${S.task}`, from: ['gateway', 'documented'] },

  // ── Inbox and notifications ───────────────────────────────────────────────────────────────────
  { route: 'inbox?capture=1', from: ['tray', 'documented'] },
  // The Notifications filter (#3818), its narrowing and the note it opens: the palette's row and
  // the bell's links, and where the old page's addresses land.
  { route: 'inbox?filter=notifications', from: ['palette', 'documented'] },
  { route: 'inbox?filter=notifications&show=unread', from: ['documented'] },
  { route: `inbox?filter=notifications&open=${encodeURIComponent(S.notification)}`, from: ['documented'] },
  // The page's own addresses from before, the bell's link to one note among them.
  { route: 'notifications?filter=unread', from: ['documented'], lands: 'inbox?filter=notifications&show=unread' },
  { route: `notifications?open=${encodeURIComponent(S.notification)}`, from: ['documented'], lands: `inbox?filter=notifications&open=${encodeURIComponent(S.notification)}` },

  // ── Automations ───────────────────────────────────────────────────────────────────────────────
  // The list, the automation it has open and the run that one's history has open (#3816), its week
  // view and its create page.
  { route: `automations?open=${S.trigger}`, from: ['documented'] },
  { route: `automations?open=${S.trigger}&run=${S.run}`, from: ['documented'] },
  { route: 'automations?view=week', from: ['documented'] },
  { route: 'automations/new', from: ['documented'] },
  { route: 'automations/new?kind=lifecycle', from: ['documented'] },
  { route: `automations/new?kind=schedule&preset=${S.preset}`, from: ['documented'] },
  // The same pages at the list's addresses from before it was Automations, which open as they did.
  { route: 'triggers/new', from: ['documented'] },
  { route: 'triggers/new?kind=lifecycle', from: ['documented'] },
  { route: 'triggers/new?kind=event', from: ['documented'] },
  { route: 'triggers/new?kind=run_completed', from: ['documented'] },
  { route: `triggers/new?kind=schedule&preset=${S.preset}`, from: ['documented'] },
  { route: 'triggers?view=week', from: ['documented'] },
  { route: `triggers?open=${S.trigger}`, from: ['gateway', 'documented'] },
  { route: `triggers?open=${S.trigger}&run=${S.run}`, from: ['documented'] },

  // ── Files and artifacts ───────────────────────────────────────────────────────────────────────
  // An artifact's link from before artifacts had their own page, kept in old transcripts.
  { route: `files/${S.artifact}`, from: ['documented'], lands: `artifacts/${S.artifact}` },
  { route: 'files?file=src%2Fapp.py', from: ['documented'] },
  { route: `artifacts/${S.artifact}`, from: ['palette', 'deep-link', 'documented'] },
  { route: `artifacts/${S.artifact}?back=project:${S.project}`, from: ['documented'] },
  { route: `artifacts/${S.artifact}?v=2`, from: ['documented'] },

  // ── Memory ────────────────────────────────────────────────────────────────────────────────────
  // Library's Memory tab: each of its views, a record the studio opens, and a learned preference.
  { route: 'memory?tab=studio', from: ['documented'] },
  { route: 'memory?tab=studio&sel=fact%3Apref.tone', from: ['documented'] },
  { route: 'memory?tab=health', from: ['documented'] },
  { route: 'memory?tab=recall', from: ['documented'] },
  { route: 'memory?tab=inspect', from: ['documented'] },
  { route: 'memory?tab=audit', from: ['documented'] },
  { route: 'memory?tab=settings', from: ['documented'] },
  { route: 'memory?tab=settings&pref=pref.tone', from: ['documented'] },

  // ── Capabilities ──────────────────────────────────────────────────────────────────────────────
  // Each tab keeps its page's address; the Store is the Apps page's store view at `#/store` (below).
  { route: 'agents/new', from: ['documented'] },
  { route: `agents?open=native%3A${S.agent}`, from: ['documented'] },
  { route: `tools?q=${S.server}`, from: ['gateway'] },
  { route: 'tools?add=1', from: ['palette'] },
  { route: 'skills?mode=browse', from: ['deep-link', 'documented'] },
  { route: 'skills?mode=proposals', from: ['deep-link', 'gateway', 'documented'] },
  { route: 'prompts/new?kind=user', from: ['documented'] },
  { route: `prompts/view?kind=user&name=${S.prompt}`, from: ['documented'] },
  { route: 'prompts?tab=system', from: ['documented'] },
  { route: 'prompts?tab=bundled', from: ['documented'] },
  { route: 'prompts?tab=snippets', from: ['documented'] },
  { route: 'workflows?tab=defs', from: ['documented'] },
  { route: `workflows/runs/${S.run}`, from: ['palette', 'gateway', 'documented'] },
  { route: `workflows/runs/${S.run}?node=${S.node}`, from: ['approval', 'documented'] },
  { route: `workflows/defs/${S.workflow}`, from: ['documented'] },
  { route: `workflows/defs/${S.workflow}/edit`, from: ['documented'] },
  { route: `workflows/defs/${S.workflow}/edit?from=2`, from: ['documented'] },

  // ── Apps ──────────────────────────────────────────────────────────────────────────────────────
  // The Store left the Apps page's address for its own; the old one lands there (`appRoutes.tsx`).
  { route: 'apps?view=store', from: ['documented'], lands: 'store' },
  { route: 'apps?view=native', from: ['documented'] },
  { route: 'apps?view=store&stag=search', from: ['documented'], lands: 'store?stag=search' },
  { route: 'apps?view=store&stag=ocr', from: ['gateway'], lands: 'store?stag=ocr' },
  { route: 'store', from: ['router', 'palette', 'deep-link'], since: UNRELEASED },
  { route: 'store?stag=search', from: ['documented'] },
  { route: `app/${S.app}`, from: ['palette', 'documented'] },

  // ── Loops and code ────────────────────────────────────────────────────────────────────────────
  { route: 'loop?kind=code', from: ['documented'] },
  { route: 'loop?mode=attended', from: ['deep-link', 'documented'] },
  { route: 'loops/history', from: ['palette', 'documented'] },
  { route: `loops/${S.loop}`, from: ['palette', 'approval', 'companion-app', 'gateway', 'documented'] },
  { route: 'code/history', from: ['documented'] },
  { route: `code/${S.code}`, from: ['palette', 'deep-link', 'gateway', 'documented'] },
  // A cockpit's center and its open task, as a `personalclaw://` link names them.
  { route: `code/${S.code}?file=src%2Fapp.py`, from: ['deep-link'] },
  { route: `code/${S.code}?pane=changes&commit=${S.commit}`, from: ['deep-link'] },
  { route: `code/${S.code}?pane=changes&diff=src%2Fapp.py&task=${S.task}`, from: ['deep-link', 'documented'] },

  // ── The phone's page ──────────────────────────────────────────────────────────────────────────
  { route: `companion?approval=${S.approval}`, from: ['companion-app', 'gateway', 'documented'] },

  // ── Setup ─────────────────────────────────────────────────────────────────────────────────────
  { route: 'onboarding/name', from: ['documented'], home: 'new' },

  // ── Settings: the home, then every page by its id ─────────────────────────────────────────────
  // Twenty-five pages became sections of the page they belong with (#5897). Each keeps its entry,
  // with the section it opens now as its landing, and that section's address is an entry below.
  // Vocabulary merged into Speech & Transcription, before the first tag; its link opens that section.
  { route: 'settings/vocabulary', from: ['documented'], lands: 'settings/voice?section=vocabulary' },
  { route: 'settings/voice?section=vocabulary', from: ['documented'] },
  { route: 'settings/account', from: ['documented'], since: 'v0.1.0' },
  { route: 'settings/agent', from: ['documented'], since: 'v0.1.0' },
  { route: 'settings/ambient', from: ['documented'], since: 'v0.2.0', lands: 'settings/automations?section=ambient' },
  { route: 'settings/apps', from: ['documented'], since: 'v0.1.0' },
  { route: 'settings/archive', from: ['documented'], since: 'v0.1.0', lands: 'settings/chat?section=archive' },
  { route: 'settings/audit', from: ['documented'], since: 'v0.1.0', lands: 'settings/security?section=audit' },
  { route: 'settings/chat', from: ['documented'], since: 'v0.1.0' },
  { route: 'settings/companion', from: ['documented'], since: 'v0.2.0', lands: 'settings/devices?section=companion' },
  // Every buddy setting in one place (#3901).
  { route: 'settings/buddy', from: ['documented'], since: UNRELEASED, lands: 'settings/design?section=buddy' },
  { route: 'settings/design', from: ['documented'], since: 'v0.1.0' },
  { route: 'settings/devices', from: ['documented'], since: 'v0.2.0' },
  { route: 'settings/diagnostics', from: ['documented'], since: 'v0.1.0', lands: 'settings/health?section=diagnostics' },
  { route: 'settings/doctor', from: ['documented'], since: 'v0.1.2', lands: 'settings/health?section=doctor' },
  { route: 'settings/documents', from: ['documented'], since: 'v0.2.0', lands: 'settings/durability?section=documents' },
  { route: 'settings/durability', from: ['gateway', 'documented'], since: 'v0.1.3' },
  { route: 'settings/evals', from: ['documented'], since: 'v0.2.0' },
  { route: 'settings/external-access', from: ['documented'], since: 'v0.2.0', lands: 'settings/devices?section=external-access' },
  { route: 'settings/feedback', from: ['documented'], since: 'v0.1.3', lands: 'settings/evals?section=feedback' },
  { route: 'settings/guardrails', from: ['documented'], since: 'v0.1.2', lands: 'settings/security?section=guardrails' },
  { route: 'settings/inbox', from: ['documented'], since: 'v0.1.0', lands: 'settings/notifications?section=inbox' },
  { route: 'settings/legibility', from: ['documented'], since: 'v0.1.2', lands: 'settings/agent?section=legibility' },
  { route: 'settings/loops', from: ['documented'], since: 'v0.2.0', lands: 'settings/automations?section=loops' },
  // Retired to Library's Memory tab (#3815), with its views (below).
  { route: 'settings/memory', from: ['documented'], since: 'v0.1.0', lands: 'memory' },
  { route: 'settings/models', from: ['gateway', 'documented'], since: 'v0.1.0' },
  { route: 'settings/notifications', from: ['documented'], since: 'v0.1.0' },
  { route: 'settings/packs', from: ['documented'], since: 'v0.2.0', lands: 'settings/apps?section=packs' },
  { route: 'settings/portability', from: ['documented'], since: 'v0.1.0', lands: 'settings/durability?section=portability' },
  { route: 'settings/prompts', from: ['documented'], since: 'v0.1.0', lands: 'settings/agent?section=prompts' },
  { route: 'settings/providers', from: ['deep-link', 'documented'], since: 'v0.1.0', lands: 'settings/models?section=providers' },
  { route: 'settings/routing', from: ['documented'], since: 'v0.2.0', lands: 'settings/models?section=routing' },
  { route: 'settings/search', from: ['documented'], since: 'v0.1.0', lands: 'settings/models?section=search' },
  { route: 'settings/secrets', from: ['documented'], since: 'v0.2.0' },
  // Secrets for one project, from its page's About (PROJ PR 4).
  { route: `settings/secrets?project=${S.project}`, from: ['documented'] },
  { route: 'settings/security', from: ['documented'], since: 'v0.1.0' },
  { route: 'settings/sender-trust', from: ['documented'], since: 'v0.2.0', lands: 'settings/devices?section=sender-trust' },
  { route: 'settings/sources', from: ['documented'], since: 'v0.2.0', lands: 'settings/automations?section=sources' },
  { route: 'settings/system', from: ['documented'], since: 'v0.2.2', lands: 'settings/health?section=system' },
  { route: 'settings/tool-output', from: ['documented'], since: 'v0.1.0', lands: 'settings/agent?section=tool-output' },
  { route: 'settings/updates', from: ['documented'], since: 'v0.1.0' },
  { route: 'settings/usage', from: ['documented'], since: 'v0.2.0' },
  { route: 'settings/voice', from: ['documented'], since: 'v0.1.0' },
  { route: 'settings/workflows', from: ['documented'], since: 'v0.2.0', lands: 'settings/automations?section=workflows' },
  // The two pages the fold made (#5897), and the address of each section a retired page became.
  { route: 'settings/automations', from: ['documented'], since: UNRELEASED },
  { route: 'settings/health', from: ['documented'], since: UNRELEASED },
  { route: 'settings/chat?section=archive', from: ['documented'] },
  { route: 'settings/design?section=buddy', from: ['documented'] },
  { route: 'settings/notifications?section=inbox', from: ['documented'] },
  { route: 'settings/models?section=providers', from: ['documented'] },
  { route: 'settings/models?section=routing', from: ['documented'] },
  { route: 'settings/models?section=search', from: ['documented'] },
  { route: 'settings/agent?section=prompts', from: ['documented'] },
  { route: 'settings/agent?section=tool-output', from: ['documented'] },
  { route: 'settings/agent?section=legibility', from: ['documented'] },
  { route: 'settings/evals?section=feedback', from: ['documented'] },
  { route: 'settings/automations?section=workflows', from: ['documented'] },
  { route: 'settings/automations?section=loops', from: ['documented'] },
  { route: 'settings/automations?section=sources', from: ['documented'] },
  { route: 'settings/automations?section=ambient', from: ['documented'] },
  { route: 'settings/apps?section=packs', from: ['documented'] },
  // The surface an earned-autonomy proposal names (`guardrails/ladder.py`).
  { route: 'settings/security?section=guardrails', from: ['gateway', 'documented'] },
  { route: 'settings/security?section=audit', from: ['documented'] },
  { route: 'settings/devices?section=sender-trust', from: ['documented'] },
  { route: 'settings/devices?section=external-access', from: ['documented'] },
  { route: 'settings/devices?section=companion', from: ['documented'] },
  { route: 'settings/health?section=system', from: ['documented'] },
  // The gateway's Investigate back link for a Doctor finding (`investigate.py`).
  { route: 'settings/health?section=doctor', from: ['gateway', 'documented'] },
  { route: 'settings/health?section=diagnostics', from: ['documented'] },
  { route: 'settings/durability?section=portability', from: ['documented'] },
  { route: 'settings/durability?section=documents', from: ['documented'] },
  // Memory's views, each its own surface, from when Memory was a page of Settings.
  { route: 'settings/memory?tab=health', from: ['documented'], lands: 'memory?tab=health' },
  { route: 'settings/memory?tab=recall', from: ['documented'], lands: 'memory?tab=recall' },
  { route: 'settings/memory?tab=inspect', from: ['documented'], lands: 'memory?tab=inspect' },
  { route: 'settings/memory?tab=audit', from: ['documented'], lands: 'memory?tab=audit' },
  { route: 'settings/memory?tab=settings', from: ['documented'], lands: 'memory?tab=settings' },
]
