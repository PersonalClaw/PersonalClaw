# Information architecture and screen layouts

Where everything in the dashboard goes: the sidebar, each screen's layout, and the home of every
indicator. [`web/PRODUCT.md`](../../web/PRODUCT.md) and [`web/DESIGN.md`](../../web/DESIGN.md) win
every conflict. The rules this applies (decluttering, placement, keys, definition of done) are in
the redesign brief, [`web/REDESIGN.md`](../../web/REDESIGN.md).

## Product type

PersonalClaw is a delegation workbench for one technical owner. Agents do most of the work, often
while the owner is away, so the screen helps them delegate, supervise and review, in that order.
Configuration is a rare visit. The owner keeps the app open all day beside an editor and a
terminal, so it is dense, keyboard-first, and its chrome can be hidden. Nothing on it teaches the
interface after the first run.

How often the owner needs a thing decides how much room it gets:

- Every session: chats, review, approvals, running work. They get the sidebar and the work
  surface.
- Weekly: knowledge, memory, skills, automations. One click away.
- Rarely: providers, models, tool servers, agent definitions, prompts, the store, security. They
  live in Capabilities, Settings and the palette.

## The sidebar, top to bottom

The sidebar is a shell of three parts (#5878). The top and bottom blocks keep their height; only
the chat history between them scrolls, so a long list never carries a shortcut out of view. Below
the chat history's floor (its pinned bar and one row) the sidebar scrolls as one column instead.

1. **The top block:** the PersonalClaw icon and name, which is Home's link (#5880), then the leading
   destinations. Home is its Overview. Needs you, every ask waiting on you, has no row: the
   top-right needs-you badge opens it, and Home stays lit while it shows.
2. **The chat history** (#5877): New chat with Open Chat history (lit on the Chat history page) at
   its end, then a search with a small Sort and filter menu, pinned at its top. Then every chat,
   goal loop and code session as one list, in the view the menu picks: Recent activity (the
   default), Date created or Title, with pinned rows first under every sort; Active (the default),
   Archived or All; and a kind, or one or more folders or tags. The view is kept on the device, and
   ⌘1 to ⌘9 follow it. A row's kind changes its layout, never its address, and a goal loop or code
   session says its kind on its row, a pinned chat its pin, an archived chat its archive while the
   view lists both, and an app's chat the app. Rows are about 32 px high, and each carries a static
   pip (running, waiting on you, failed) that reads the same rule as Home's groups; a status change
   never moves a row. Nothing in the sidebar animates. The new chat's Chat history panel draws the
   same list, with its own view and no New chat, and its expand control opens the Chat history page.
   Each project's live work is on the Projects page, one list whose search finds a project's chats
   under it, with the chats in no project folded at its end, and a project's own page lists its
   chats under Recent.
3. **The bottom block:** Inbox (#3818), Automations (#3816) and Capabilities (#3817), the pinned
   app pages, then the phone's Companion and Settings.

Every destination is reachable five ways, and primary navigation stays reachable at every
supported width, 320 to 1440 px (#3812):

1. The expanded rail, the desktop default: every entry with its label, and the chat history.
2. The collapsed rail: the destinations as icons, each named in its tooltip. A chat is reached
   from Home, from the palette, or by ⌘1 to ⌘9 for the first nine.
3. The compact window: the same rail as a drawer the toolbar opens. It is never removed.
4. The command palette: "Go to" for every destination, tab and project, each with its shortcut
   shown; a project's row carries its mark and what needs you and runs in it, and a "Start a chat
   in" row each.
5. The keyboard: the keys in the brief's
   [keyboard model](../../web/REDESIGN.md#6-keyboard-model).

[The feature map](../feature-map.md) lists every page the router serves with each way to it: its
place in the sidebar, the palette rows that open it and the pages that link to it, and the pages
only a typed address opens. It is generated (`npm run docs:feature-map`), and a test fails when it
and the app differ.

The rail toggles from the toolbar, ⌘B and the palette, and comes back as it was: its open state,
its width, its chat list's view and how far it was scrolled are kept on the device, and the row it
lights is the address's. Opening it puts focus on the row that last had it, else the lit row;
closing it puts focus back on the toggle. Hiding it changes chrome only: the address, the open chat
and running work are untouched.

## Where the rest goes

- **Terminal** is the bottom drawer (⌘J or ⌘\`) on every page. "Open full" keeps a full-height
  terminal one click away: the Terminal page, on the session the drawer shows (#3826).
- **The workspace file tree** is a toggle inside a thread (⌘⇧E), rooted at the thread's working
  folder. Stored files are Library's Files tab (#3826, #3815).
- **Tasks** are a board or list view inside each project, with "All tasks" in the palette (#3818).
- **Notifications** are a filter of the Inbox. The bell opens the Inbox on it (#3818).
- **Discover** lives in empty states, first run and the palette (#3818).
- **Plan and diff review** is a pane inside the thread, not a page (#3821).
- **Needs you**, at `#/mission-control`, is every ask waiting on you (#6149). Mission Control and
  Home's Attention view were it before; `#/dashboard?view=attention` lands there.

**Old addresses keep working.** Every route the app has shipped resolves, as a redirect to its new
home or tab. The redirect replaces the history entry, so Back never bounces through the old
address, and query parameters and sub-paths carry over, so a deep link lands on the same item.
Each retired path, with the query keys it carries, is one row of the redirect table,
`web/src/app/routeRedirects.ts`: the old path, the new address, the segments and query keys the new
page reads, and the issue or pull request that retired it. A retired query value, such as an old
Settings → Memory tab, is not a row: the page that still accepts it maps it. The router rewrites an old
address before any page draws it, and no row lands on another row's old address, so a redirect
never chains: when a page moves again, the rows that point at it move with it. A page sends its
own address elsewhere only for what it holds at that moment, such as a room link that names no
room, and never for a move. Every desktop page the router serves has a palette row. A moved route
keeps a compact path, a palette entry and a route alias, and the old shell's stored state still
opens it (#3818, #3819). Every route and substate round-trips through the URL, browser history and
`personalclaw://` links, and a link restores state without ever acting (#3827).

## Screen specs

| Screen | Primary job | Work surface | Header (at most 3) | Right pane |
|---|---|---|---|---|
| Home | see what your agents are doing and did today | the Overview: Your agents today (every live run, what waits on you and what failed, on the hours around now), the tiles and pins you keep on Home, the live views while one is live, Discover and recent activity, and your own overlays last | New chat | none |
| Needs you | answer what waits on you | Waiting on your answer (every ask, in the order the waiting list serves it), then To review (proposals and notes), each answered on its card, one column of every card, each a headline and one line with its answers at its right edge (under its text beside an open panel) | the "…" | the selected ask itself (a proposal as its producer wrote it, an ask's own lines), its tag row as the header and what Accept does in a decide bar at its foot, in the panel beside the list from 840 px, over it below |
| Projects | see what is happening in each project, and open the one to work in | one list: a card per project with what needs you, what is running in it, when it last moved, and those rows under it, pinned first, then by activity, in columns on a wide screen; the projects a loop made for itself and the chats in no project fold at its end | Search, Show, New project, and the "…" | none |
| Project | run and supervise the work in one project | Home's shape for one project: a box to start a chat here, then Needs you, Running now, Up next, Tasks, Results (what its work made, the library's cards) and Recent, its work alone, and About this project (its brief, instructions, folder, its knowledge as the library's rows with Add, what a new chat there is told, and its secrets) beside them on a wide screen and under them on a narrow one; an empty group is not drawn | Search, an overflow (Pin, Make default project, Rename, Export, Archive, Delete project), New | the detail opened from the page (a need, a task, the folder, what a new chat is told, a result's or knowledge item's preview, an add form), in About's column; below 60rem it opens under the work |
| Thread | delegate and converse | the reading column, folded work lines, artifact cards, the composer | the title (renamed inline), Share, overflow | activity, artifacts and sources, closed by default |
| Goal loop | supervise an autonomous run | the run as a thread: the plan on top, cycles below, and at its foot a progress strip (its cycle, Start, Pause or Resume, a two-step Stop and how it reports) over the composer, which is its nudge | the title (renamed inline) and its link, Delete once it has ended, Details | plan review beside its planning; a cycle picked from Details, beside the thread, while Details keeps its list |
| Code session | review the agent's changes | the thread, with the review pane open on uncommitted changes | Commit or open PR, overflow | the diff and its inline comments |
| Library | find and use what you kept, what the agent made and the apps you installed | tabs Artifacts, Memory, Files, Apps and More: Artifacts one list of everything kept, the item you open in the side panel beside it; Files the explorer with the file you open in the panel; Apps the apps you installed; More the Power user view's switch and its tabs | Search, Filter, View, overflow, Add (on More, the Power user view switch) | the selection's preview |
| Automations | trust what runs without you | one list, with each item's next run, last result and the chat it reports to | New, overflow | detail and run history |
| Capabilities | configure what the agent can do | tabs for Agents, Skills, Tools, Prompts and the Store (`#/store`), each a list beside a detail, and Learning, beside Skills, the page of what the agent learned and the proposals it links to | Add (Install on the Store tab) | detail and permissions |
| Settings | configure the system | a section list beside the form, search on top | none | none |

Automations, as built (#3816): the sidebar row's address, `#/automations`, is the one list, and
Workflows (definitions and the runs no automation started) is its second tab, at `#/workflows`.
A row of it opens beside the list (`?open=run:<id>`, `?open=def:<name>`): a run's state, whose it
is, its asks to answer, its error with Retry and its last steps, with Open run for its page (the
panel and the page share their controls, `useRunControls`); a definition's page body with Run, Edit
and Delete at its top. Each row is one line: its mark, its name and one fact.
`GET /api/triggers` states the list's order once (`src/personalclaw/triggers/listing.py`): Needs
you (a failed last run, a missed or interrupted run waiting for a decision, a change waiting for the
owner's Allow), oldest first; Next to run, soonest first; Not on a clock, by name; ties by id. Each
row carries its group, its place in the list and where it reports (to an app's read, a thread only
of a conversation that app started), and the page shows the groups
under their headings as served (`web/src/pages/automations/listGroups.ts`). The selected
automation is `?open=<id>` and the run its history has open `?run=<run id>`; the history is newest
first by each run's start, ties by run id, and a run that started a workflow opens the run's
detail tile (`WorkflowProgressCard`), the one the thread and the session inspector open. `#/triggers` and its sub-routes open the list as they
always did, inside Automations, so no address is retired.

A list beside a detail shows both from 840 px of content up: the room the page has beside the
sidebar, not the window, so a collapsed and an expanded sidebar at one window width each get the
layout their room allows. Below it they show one at a time, the detail in place of the list, and
Back returns to the list. Beside the list, the detail is a panel that slides out from the right
edge and back on close (at once under reduced motion), and the list takes the rest of the room.
The panel opens at 480 px; its left edge is a splitter (drag, arrow keys, Home and End, a double
click back to 480), and the list keeps at least 24rem beside it. Each page keeps its own width in
the browser's storage (`web/src/ui/ListBesideDetail.tsx`, `list-panel-<page>-w`), so it is per
device. A page whose detail reads well at full width (a file, an artifact) offers Expand.

## Inside a thread

Top to bottom:

- **The header** holds the thread's own actions only: its title, then Share (Copy chat link and
  the "Continue on" hand-offs), the Session map and Activity, and the overflow (Save as starter,
  New chat). Configuration never appears here.
- **The thread** spans the chat's pane, inside its inner padding, and holds the turns and the
  composer under them; a page's main section spans the pane the same way (#5718). Code,
  tables, diffs and artifacts open beside it in an adjustable split that remembers its size; a
  compact window stacks them under it.
  A reply's code block, diff or table opens there from its own Open beside, in the chat's pane host
  (`web/src/ui/PaneHost.tsx`, `pane-host-chat-w`), and the address names it: `?beside=<block>` is
  the split, its absence is the thread read in its column alone
  (`web/src/pages/chat/beside/blockBeside.tsx`). A block's address is its kind and a fingerprint of
  its content (`web/src/ui/OpenBeside.tsx`), so a reply names it the same live and after a reload.
  The pane host stacks the block under the thread where its own box is narrower than the pane's
  smallest width beside the work's 12rem.
- **Each turn** opens with the agent orb and one status line at its head
  ([`agent-orb.md`](agent-orb.md)). Its tool calls are dense rows (an icon, the tool's own label, a
  status pip) that fold, once the turn ends, into one line: "Worked for 12s · 6 steps", with any
  failed or unasked steps counted on it, and no tool named. The time is the turn's own, from when
  the gateway started it to when it ended; after a reload, the time the gateway measured and stored
  with the turn's answer, and only for a turn stored without one, from the first thing the turn
  recorded to the last. Helpers the turn started sit inside its folded steps.
- **Changes and plans** show in their turn as compact cards, and open in place or in the review
  pane on demand.
- **Artifacts** the turn saved show as cards under its answer, never folded away with the steps:
  each by the name it was saved under, opening beside the conversation in the detail tile, and
  in the Library.
- **A loop the chat started** shows as one compact card where the chat first names it, never
  folded away: its name and status, its kind, cycle, elapsed time and agents, its phase matrix
  with every cell's state in words, what it needs from you while it waits, and Details, which
  opens it in the detail tile. The card changes nothing about the loop; the tile carries its
  strip.
- **Approval and question cards** sit where the agent asked. A card states the action and its
  consequence plainly, so the owner can answer from it alone.
- **Sources** are the links the answer cites that its own turn retrieved: a result of its web
  searches or a page its fetches read, matched on scheme, host and path with tracking parameters
  dropped. Each is numbered beside its link in the text and listed under the answer by the title
  the search or the fetch returned; the session inspector's Sources section lists the chat's. A link the
  model wrote from memory is no source and stays a plain link. Showing them fetches nothing.
- **The composer** is the anchor: attachments, `@` mentions and `/` commands in it, and Brief the
  agent in its `+` menu; the one agent-and-model pill, the task mode and Chat preferences (the gear
  behind which this chat's explanations, its reply style and Optimize sit) in its footer; and the
  Execution Boundary control beside them, which shows the permission mode, the working folder, the
  sandbox, the network reach and the memory mode, and changes the permission mode, the folder and a
  new chat's memory mode. While a turn runs, the send button is its Stop. In reading mode the
  composer folds away until the owner wants to type.
- **The session inspector** is the right pane, the Activity rail, closed until the owner opens it:
  a slim column of sections, each a disclosure with a one-line summary while it is folded, which
  she opens, folds and moves up and down, kept for this browser. Environment (the project, the
  working folder, the sandbox, the reach, the permission and the memory mode, as the composer's
  Execution Boundary shows them; its Change opens that control), Context (used and total, free,
  when Compact is offered, and what fills it part by part), Connectors (the tool servers, the ones
  that need her first; Reconnect, and the Tools page for a sign-in or an Allow), Outputs (the
  artifacts the chat saved and the files it wrote), Files, Sources, Background tasks (the helpers,
  runs and loops the chat started, each running one with how long it has run and its Stop, and the
  ones that just ended) and the Side question. Opening a section reads; it signs in, reconnects or
  stops nothing.
- **The detail tile** is the pane host beside the turns (the one a reply's code, table or diff
  opens in): an output, a run or a helper opened from the inspector, or a run or a loop from its
  card in the thread, under its address (`?beside=artifact:<slug>`, `file:<path>`, `run:<id>`,
  `helper:<id>`, `loop:<id>`),
  so a reload, Back and a copied link open it again. It resizes and remembers its width, gives
  focus back to the row it was opened from, and closing it, or the inspector, stops nothing. On a
  phone the inspector is a drawer, and a detail takes its place with a Back to Activity.

## What leaves Home and the thread header

- **From Home:** the count pills (one needs-you badge in the toolbar replaces them, and it shows
  nothing at 0), the chip row that repeats the sidebar, the system telemetry (to Settings ›
  System), and suggestions outside Needs you or the empty state. #3803 made the first cut, and
  #3813 made Home the three groups.
- **From Home's Attention view (#6149):** Needs you became a page of its own. Start something
  (New chat, the sidebar and ⌘N start a chat), Running now (Your agents today shows every live
  run), Recent and completed and Your chats (the band's done blocks and the sidebar), and the View
  switch left with it. The tiles you keep on Home and your own overlays moved to the Overview.
- **From the thread header:** the task-mode and permission-mode pills (to the composer and the
  Execution Boundary control), the agent and model selectors (one composer pill), Brief the agent (a
  row in the composer's `+` menu), the working directory (the Execution Boundary control), Save as
  starter (the overflow) and New chat (⌘N, the sidebar and the overflow). Copy chat link and the
  hand-offs go under Share. Activity stays, as the right pane's toggle.

## Indicator homes

| Indicator | Home | Escalates to |
|---|---|---|
| Pending approval | the inline card where the agent asked; Needs you; one toolbar badge | the tray and the buddy while the window is not focused |
| Working, this thread | the orb and its status line at the turn head | none |
| Working, another thread | a static pip on its sidebar row; Home's Your agents today | none |
| A loop waiting for input | Needs you; its sidebar pip | the buddy while the owner is away |
| Permission mode | the Execution Boundary control beside the composer, wherever the agent can act (a new loop's Mode, beside the loop composer) | the approval card itself |
| Task mode (autonomy) | the composer's footer, beside the Execution Boundary control | the plan review, while a plan waits |
| Memory mode (temporary or incognito) | the Execution Boundary control, on the control itself, plus a subtle tint on the thread | none |
| Context, tokens and cost | collapsed: opened from the composer, or pinned to the status line by the owner | a composer warning near the limit; one ask, with both prices, before a mid-chat switch of a long chat to a model that may cost more |
| Working directory, sandbox and network reach | the Execution Boundary control | none |
| Sources and grounding | inline citations at the answer; the full list in the right pane | none |
| Gateway connection and sync | the status line, quiet while connected; in words, with when it was last reached, while not. Focus mode hides the line unless the connection is lost | a banner, once the connection has stayed lost for 2 s, and gone when it is back |
| Background helpers | inside the parent turn's folded steps; counted on Home's Your agents today | none |
| YOLO (every tool call approved without asking) | the YOLO chip in the shell's right corner, on every page | none |
| Blocked or failed actions (the egress guard, the scanner, tool errors) | inline at the action; their history in Settings › Security | the blocked state of the orb and the buddy |

## The four rules

1. Only approvals, questions and errors interrupt. Completions update a group and a pip (#4572
   makes this the default for notifications).
2. Wherever the agent can act, its permission mode is visible next to the input.
3. Configuration never appears in the sidebar or a thread header.
4. Background work always shows on Home's Your agents today, so chat is never the only lens.
