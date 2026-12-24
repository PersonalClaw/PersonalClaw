# Changelog

All notable changes to PersonalClaw are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project aims to
follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

The in-app Updates panel reads this file (`GET /api/changelog`) to show "what's new."

## [Unreleased]

## [0.4.7] — 2026-12-24

The Android app can open your own PersonalClaw at its public https address once you confirm it, and the mobile app takes the bare address `personalclaw status` prints.

### Added

- **The Android app opens your own PersonalClaw at a public https address, such as `https://claw.example.com`, once you confirm that one host in the phone's own dialog. It opens no other public host, and never over http.**
- **Apps that run a command in the host sandbox can now clean up after it through the SDK: once the command has ended, call `personalclaw.sdk.util.sandbox_remove_wrap` with the cleanup path that `sandbox_wrap_argv` returned.**

### Changed

- **On macOS, commands that agents run in the sandbox can no longer connect to other programs on your Mac through socket files, use the clipboard, or open apps. Outside Claude Code sessions, they can't use your login keychain either: if a command needs a sign-in kept there, such as one for GitHub, run it in your own terminal.**
- **Commands that agents run in the sandbox can now write to fewer places in PersonalClaw's own folder: the workspace, memory, task worktrees and loop folders. On Linux, each command also gets a `/tmp` of its own, so a file that one command leaves there is gone for the next.**
- **On Android, a gateway at a Tailscale name, such as `https://box.tail1234.ts.net`, opens in the app only once you confirm it, as a public address does, and otherwise in the browser after the app says so.**
- **The audit log's rotate answer now gives the archive as `sel_archive/<file>`, inside the home folder, rather than a full path. An app that opened the archive by its old path should join this path to PersonalClaw's home folder.**
- **While agents run in the sandbox, the warm pool is off: new chats start more slowly even with Warm Pool Size above 0, and the log says so. With the sandbox off, it works as before for agent CLIs, and stays off for PersonalClaw's built-in agent on a computer that has a sandbox.**
- **With the sandbox on, `personalclaw` commands that an agent, workflow step, hook or schedule runs can still list your schedules, agents and skills. Commands that open your memory or write to the security log, such as `memory list`, `learn list`, `config get` and `cron trigger`, do nothing and say to run them in your own terminal. They also work in the default dashboard terminal and in a step with the sandbox off.**

### Fixed

- **A sign-out that PersonalClaw can't save, because its disk is full or its folder can't be written, now fails with a message in Settings, `personalclaw logout` and `personalclaw auth revoke --all`, so you can fix the cause and try again. Replacing the sign-in key now says that the webhook token and webhook sender tokens keep working.**
- **A public gateway address no longer gets "not on your private network" in the mobile app: the app says what it refused and what to enter instead, and on iOS it offers to open a public gateway in the browser.**
- **On Android, a gateway given over http opens in the browser after the app says so, instead of a blank page inside the app, and the app says how to keep it in the app: its https address, or an https name you confirm, such as its Tailscale name.**
- **The mobile app's address field takes a bare address such as 192.168.1.10:10000, as `personalclaw status` prints it.**
- **Settings no longer says that an artifact indexed for search never reaches a model. It now says that your embedding model embeds it, that what a search finds can reach your chat model, and that the text goes to the provider if either model is hosted.**
- **Settings no longer says that a shared picture of your screen is never written to disk. It now says which model gets the picture, and that it is saved on the computer PersonalClaw runs on while a turn waits for your approval.**
- **In the desktop app, a window opened from a page stays on your gateway; any other address opens in your browser.**

### Security

- **Hosts you allow or block are now matched in both ways a name with accented or non-Latin letters can be written.**
- **PersonalClaw now protects your whole SSH folder from an agent's changes, not only from being read, even with YOLO on. The older sign-in files in your home folder (`.rhosts`, `.shosts`, `.k5login`, `.k5users`) are protected the same way. An agent's ssh or git can fail if your SSH settings keep shared connections in the SSH folder.**
- **When an agent puts several commands in one line, each is now checked more like a command on its own.**

### Notes

- **Apps that check PersonalClaw's requests with their own code, instead of through PersonalClaw's app library, need an update for this release. The dashboard marks an app once it refuses PersonalClaw's requests.**
- **After you install this release, we recommend replacing your sign-in key once: run `personalclaw auth rotate-key`, or use Settings › Security. Every browser and paired device is signed out and must sign in again.**

## [0.4.6] — 2026-12-16

Four pages open what you pick beside their lists. Needs you, Files, the Library and Workflows keep their list in view and slide the item you open out beside it, and each project on the Projects list is a card. Dialogs settle without bouncing, and an Android build made from a checkout installs beside the release app.

### Changed

- **Each project on the Projects list is a card: what it is, when it last moved, how many chats it holds, its folder and its last two chats, two or three cards to a row on a wide screen.**
- **Needs you is one column of every card, each with a one-line summary and its answers at the right edge, which wrap under it when a panel is open.**
- **Files opens on the explorer, and a file you open slides out beside it, with Expand for a full view.**
- **The Library's list takes the page, and the item you open slides out in the side panel with Expand; nothing stands in an empty pane any more.**
- **The Library has five tabs: Artifacts (what the Library tab was), Memory, Files, Apps (the apps you installed, moved from Capabilities) and More (the Power user view and its switch); the Store is at `#/store`, and its old address opens it.**
- **A workflow run or definition opens beside the Workflows list instead of leaving it. Each row is one line, and a run waiting on you shows its question. You can answer it or retry a failed run in the panel, just as on the run's page. A definition's panel leads with Run, Edit and Delete.**
- **A dialog closes the way it opened: it sinks back to the size and place it rose from. This holds for every dialog and confirm, the screen-snip crop and the update sheet.**
- **Dialogs, confirms, toasts and switches come to rest without bouncing. A dialog or a delete confirm used to grow about a third past its size and wobble before it settled. Now each one stops at its place in about 0.4 s.**

### Fixed

- **An Android build made from a checkout installs beside the release app, as PersonalClaw Dev with an app id of its own, so it can never stand in the way of a release's update: Android updates an installed app only with an APK signed by the same key, and a build made by hand carries its machine's key.**
- **On Settings › Health, a screen reader finds each card by its heading, hears its checks as a list, and hears which card each Investigate button asks about.**
- **With Reduce Transparency on (System Settings › Accessibility › Display), nothing frosts what is behind it. Dialog backdrops keep their dim without the blur, and glass menus and panels are solid.**
- **On a phone, a page's title has its own row under the top-right controls. Home's greeting and a chat's title read whole, or nearly, instead of "Goo…" and "A plan for …".**

### For maintainers

- **A release's Android APK must be signed by the release key and be newer than the last APK a release published: the sign job pins the key's certificate, and the release manifest reads the APK's app id, version, signer and versionCode before anything publishes. Every build also reads its APK for the release's app id and version, rehearsals included.**

### Notes

- **If your phone has a test build of the Android app from before 0.4.5, or one you built yourself from a checkout before 0.4.6, uninstall it once before you install this release's APK: the two are signed by different keys, so Android refuses one as an update of the other. Later releases install over this one in place.**

## [0.4.5] — 2026-12-10

A security release: an unattended task now refuses every call that only a person may answer. It also carries the changes made since 0.4.3.

### Added

- **For apps, the approval brief a channel reads (`personalclaw.sdk.channel.approval_brief_for`) has `action` and `why_asked`, and so do `GET /api/approvals` rows and the `approval` frame. `action` is the call as one question, with the facts to check and, for a file change, the change: `{sentence, rows: [{label, value}]}`, plus `change: {files: [{path, kind}], diff, diff_kind, truncated}` for an edit ("Run a command in ~/code/app?", "Change 2 files?", "Fetch a page from example.org?"). The diff is a unified diff of at most 400 lines, masked; a sensitive file's contents are never shown. `why_asked` is `{sentence, where}`: why the call is asked, and the settings link that changes it, `""` when no setting does. Both fields are additive; a channel app that ignores them needs no change.**
- **An app's capability that is on but can't act says how to fix it: Retry for one that failed, Check again for one this machine can't run, Open settings for one missing an account field, and, for one waiting on another, what gets that one running. Retry builds a failed capability again, a capability that can't act starts none of its scheduled jobs, and one measured unable to run on this machine is taken down until it can, without flapping. Nothing shows the repair yet; the app's panel reads it when it adopts it.**
- **Switching off a model app's chat capability stops its instances from answering, and its model discovery and image catalog with them; a chat that tries says which capability is off. No shipped app needs a change.**
- **The transcription, speech and image adapters PersonalClaw builds for an OpenAI-compatible account follow its app's capability: switched off, they stop, and the account's key is not read for them. No shipped app needs a change.**
- **For apps, `personalclaw.sdk.manifest.ProviderConfig` has `needs`: a capability that names other capabilities of its app it cannot act without waits, blocked and naming them, until they run, and stops before they do. No shipped app needs a change.**
- **For apps, `personalclaw.sdk.model.ProviderRegistry` has `held(type_, *, kind)`: why an app's model type does not serve a kind now, or "". No shipped app needs a change.**
- **For apps, a `connection` provider is an account's shared runtime: it has no switch, starts before the first capability that needs it and stops after the last, so a channel app's trigger can listen with its chat off. No shipped app needs a change.**
- **The chat box has two pickers, Agent and Model, and a gear at its right edge that holds the chat's mode and its Execution Boundary (permission, folder, memory), and opens Chat preferences. Whatever of these is not the default (Plan, YOLO, Incognito) is named beside the gear, and a project's start box has the same gear.**
- **Bring in helpers, a switch in the chat's gear, is on unless you turn it off. Off, the chat's agent starts no helpers on its own, and neither does a helper it already started: their `subagent_run` is refused with `helpers_off` and told to do the work itself. A helper already running finishes its work, and one you start yourself still starts. Whatever is off is named beside the gear (No helpers). `PATCH /api/chat/sessions/{session}/helpers` sets it.**
- **With YOLO on, an ask that YOLO doesn't answer waits 5 minutes in your own chats, then is declined and the agent carries on without that call, where it waited the whole approval wait (2 hours by default). Set it under Settings › Agent defaults › "While YOLO is on, an ask waits"; it is never longer than the approval wait. The agent is told "Nobody answered within 5 minutes, so this wasn't run", and the Inbox row offers Run it again as before.**
- **A project can set the agent, model, effort, permission mode, extra folders and starters its new chats start with, on `GET`/`PUT /api/project-defaults/{project_id}`: yours only, no app or agent reaches it. A new chat in the project takes them when it is made and keeps them, so editing a project changes only the chats started after the edit, never one already running; the chat's details say where each value came from ("From project Billing API"). A save that lets new chats do more without asking (Trust reads, an added folder) asks first, and anything looser than Trust reads is refused. The permission mode is checked and kept now, and takes effect in a later release.**
- **With YOLO on, `git pull` and `git fetch` from your repository's own remote run without asking, in your own chats with PersonalClaw's own agent: the address is the one you configured, read with `git remote get-url`, and it must be https, ssh or git with a host off Denied. Any other option of git's, another command beside it, a remote helper, a local path, an agent CLI's pull (its shell keeps the folder an earlier `cd` left it in) and every push still ask.**
- **A release can carry an Android APK of the companion shell, signed with the project's one release key, so a phone installs it from the release's page and each later release installs over it in place.**
- **Every Python test is quick or deep. `make quick` (`python -m tools.ci quick`) runs the quick ones, the tier every change runs; `make deep-changed` and `make deep M=<module>` run the deep tests of what a change touches, once before it is done; and `python -m tools.ci deep --since <tag>` runs a release cut's: the deep tests of everything changed since that tag, and every deep rail. A rail refuses a test module with no tier, or two, and a quick one that waits on a fixed sleep, sets a longer timeout, holds a quarantined test, asserts on how long something took, runs a large property test or starts a nested pytest, and a session stops on a test that reaches collection with no tier, or two.**
- **CI runs the security-marked deep tests on every pull request and queue run, in a `security-deep` job of their own: the ones no change can be said to reach every time, and the rest when the change reaches what they import. When the job cannot tell what a change reaches, it runs them all.**
- **When a command an agent runs, an MCP server, an app's backend or a scheduled script stops because it ran out of open files, its error now says the limit it hit and where to raise it: Settings › Security › Child process ceilings › Max open files. Doctor lists each one from the last day.**
- **An app's manifest can declare how its account signs in to a service, in `settings.signIn`: the service's addresses, the scopes it asks for and the features they serve. Validation refuses one it may not declare, naming the field, and until this core can sign an app in, an app that declares one is refused at install.**
- **`make quick` runs the web, desktop and browser quick tests beside the Python ones, and `make deep-changed` runs the deep tests a change can reach, through the web's imports, the gateway's web-facing routes and the files the desktop loads, and every test that reads the source tree on any change. A suite whose tools are not installed, or a stale web build, stops with the command to run; nothing installs.**
- **Every web, desktop and browser test is quick or deep, by one list per suite or a tag line of its own: `npm run test:web:quick` and `npm run test:desktop:quick` run the quick tests, the `:deep` scripts the deep ones, and a run of one tier refuses to start while a test file has no tier or two.**

### Changed

- **The Nix flake installs 0.4.3.**
- **Home's sections and empty states say more in fewer words: Your widgets is Pinned, Recent activity is Recent trigger runs (it only ever held those), an agent's spend line reads Unattended today, and an agents' day that couldn't load offers Retry.**
- **An automation's form says more in fewer words: Capability is Access, Model override is Model, Script entrypoint is Python function, its switches say what they do (Run exactly on time, Run tools without asking, which wears the same warning mark as Agent defaults' Auto), If a time is missed offers Wait for me or Run once, late, and Send results to offers Inbox only or a chat channel.**
- **Settings › Notifications & Inbox say more in fewer words, about a third of what they said: hints that repeated their label are gone, Quiet hours, Minimum severity's Warnings and up, Clean up old items and Keep items for say what they do, and Let the digest tidy up on its own names what the trivial tier was. The Inbox page's settings point to keyword alerts under Per-kind delivery.**
- **Per-kind delivery names each group and kind in people's words: Schedules, Triggers, Safety, Health checks, Goal loops and Tool servers instead of CRON, HOOK, GUARDRAILS, HEARTBEAT, LOOP and MCP, and kinds such as Agents waiting for you in a room, Autonomy taken back and Skipped: no one answered. Each kind's settings open from Options, with a dot when it has conditions.**
- **A new install opens on Auto, following your system's light or dark. An install that ran before keeps opening on Dark in a browser with no theme saved, and a theme you chose stays yours.**
- **A new chat's orb is alive at rest: it breathes, looks around, sparks and scans, each easing into the next, in a round of about 32 seconds at 30 frames a second. Under reduced motion it holds one still, as it did at rest before.**
- **A new install starts with safer defaults, and an existing one keeps its own. On a home no PersonalClaw has served, unattended work stops for the day at $20.00 of model spend, and an unattended run on an external runner needs a verified adapter. Setup and its recap name the cap and where to change it or set 0 to remove it. `personalclaw doctor` says whether the home began as a new install. An upgrade is never treated as one: its settings are left byte for byte as they were.**
- **A new loop starts Attended: its planner's and workers' tool calls ask you, as a chat's do, until you pick Unattended on the Execution boundary pill beside the loop's input. Loops you already made keep their Mode, and editing one brings its Mode back with it.**
- **The Android release build holds every library and plugin Gradle downloads to a committed sha256, so a changed or unrecorded download stops the build.**
- **YOLO says how long it lasts. The corner's chip says "On until you turn it off" when it's on from Settings, or the time a chat's day ends; Settings' YOLO mode says when a chat has it on for a day; a chat's YOLO says it lasts a day. The first start with YOLO on from Settings leaves one Inbox note saying where to turn it off.**
- **The CI catalogue refuses a merge tier, entry tier or every-push list that leaves out the `security-deep` job, as it does one that leaves out the security corpus.**
- **A pull request's checks and the merge queue run the quick tier of the Python suite on Linux and macOS (`pytest -m quick`), plus the deep security tests a change reaches, on both, and the nightly breadth still runs every test. So a change waits on the tests every change needs, and the slow and wide ones still run every night.**
- **filelock moves to 4.3.0, which takes the upstream fixes to its file locks.**

### Fixed

- **Jump to latest message, the round button a chat shows once you scroll up, is a 44 px target at every width: its 32 px circle is drawn inside a 44 px box, so on a phone it is the size a finger needs.**
- **An approval's line about where a call reaches names each host the way the call's input shows it.**
- **An off switch shows where its knob is, in both themes: the knob and a thin ring round the track are drawn in the muted text colour, where the knob used to vanish into the track.**
- **In dark mode, the small grey chips (Apps' Default and First-party, the prompt palette's variables count, the triage digest's chip and a rule's "cooling off") read at AA contrast.**
- **No text you read is smaller than 12 px: a library card's chip and details, a rewind's labels, the Learning and identity report counts, an agent's warnings and the terminal's hint were 11 px.**
- **On a phone or tablet, the controls that show on hover are shown: a message's actions (Copy, Edit & resend, Rewind, Regenerate, Branch, Speak), the chat header's, and row actions across chats, tasks, loops, files and notifications. They were invisible there but still took a tap.**
- **On a phone or tablet, every icon button, a header's segmented switch, a destination's tabs and Appearance's backdrop choices are 44 px targets: the space you can tap grows, and the button is drawn the same size it was. On a desktop nothing changes size.**
- **An agent CLI's turn has its 2 hours for its own work: the time it waits on your answer to one of its asks or questions no longer counts, up to one approval wait in all. One unanswered ask used to end the whole turn the moment it lapsed, instead of the agent hearing "declined" and carrying on.**
- **The chat's composer keeps its room beside a detail tile and the session inspector. The tile narrows first, then sits above the composer, instead of pushing the composer's controls over each other.**
- **A command an agent runs, a scheduled script and an app's backend can no longer lift their open-file limit past Settings › Security › Child process ceilings › Max open files: the setting now holds the hard limit as well as the soft one. A tool that needs more than 4096 open files gets them by raising that setting.**
- **The wheel, the gateway image and the desktop bundle install lxml-html-clean 0.4.7, which fixes cross-site scripting through a comment that closes `<noscript>` when a cleaner keeps comments (GHSA-vfhw-gfwp-vxfj).**

### Security

- **An unattended task, a heartbeat task included, refuses every call only a person may answer, whatever grant it holds: reading a project secret file, reaching a host off your allowed hosts, deleting a protected folder, or setting a commit's identity.**
- **An agent can no longer choose where your repositories' remotes point: `git remote add`, `set-url`, `rename`, `remove` and `set-branches`, and making a repository with settings of its own (`git init --template`, `git clone -c`, `--config` or `--template`, or git settings handed in by a variable, an export or a file the command sources), change a repository's git settings, which only you change, as `git config` already did.**
- **DOMPurify moves to 3.5.0.**
- **The install scanner reads install instructions in time linear in their length, and a skill or pack install scans on a worker thread: a file as large as the scanner reads, 16 MB, scans in seconds, and the gateway answers other requests meanwhile.**
- **cross-spawn moves to 7.1.2.**

### For maintainers

- **A change writes its CHANGELOG line in a file of its own under `changelog.d/`, and the release folds them into CHANGELOG.md, so merging one change no longer makes the others behind it conflict. Settings › Updates on a source checkout, and the update check's list of what an update brings, read the files as the release will print them.**
- **A test that sends a hostile value, or checks that a file is absent, names a file under its own temporary folder, and a rail refuses a test that checks a shared `/tmp` path or names one as the attacker's file. A stray `/tmp/pwned` on the machine no longer fails the suite, and a payload that ran can no longer pass the check meant to catch it.**
- **A test that reads the gateway's status no longer starts a real update check in the background. Every test starts with no automatic check due, and a test that wants one sets the last check's time itself. The first status read in a run used to reach GitHub, so a status test passed or failed by which test ran before it.**
- **Four quick tests that skipped on every Linux pull request now run there. The macOS driver resolves on any host. The Mach-O link check runs end to end through a stand-in `otool`, including the case where `otool` fails and the bundle is refused. The process table's `ps` fallback runs with `/proc` faked away. The settled-decisions comparison is now a rail (`tests/rails/test_product_decisions_are_superseded_not_rewritten_tree.py`), where the rails job has the change's base, and it also refuses any file in `docs/decisions/` other than a decision or the README.**
- **The table of session-key kinds (`session_keys`) imports nothing else of the package: whether anybody watches a session's work is now answered in `guardrails.policy`, which reads the table and the loop's Mode. `session_keys`, `constants` and `chat_threads` leave the biggest import cycle, which drops from 277 units to 274.**
- **A test run whose `TMPDIR` names a folder that is gone, or one it can't write in, stops before its first test and names it, instead of writing every temporary file to the machine's shared `/tmp`. A nested run's temporary folder is checked to be the one its parent gave it.**
- **The desktop and mobile build tools unpack with tar 8.0.2, which fixes every archive advisory the dependency audit waived for their tar 7, so those waivers are gone.**
- **The release's Android signing check finds the one signer's certificate whatever label apksigner gives it: the runner's build-tools 37 prints `V3.0 Signer:` where 35 printed `Signer #1`, and the check read only the second. It prints what apksigner said, and every rehearsal now signs with a throwaway key and runs the same check, so a change in apksigner shows in a rehearsal before a release.**

## [0.4.3] — 2026-11-29

This release brings calendars to the agent, lets an answer take a reaction, and keeps what you queue. Apps can add calendars beside the ones you share and say whether you're on duty. A finished answer takes a 👍, 👎, ❤️, 🎉 or 🤔 that the agent reads. Messages queued behind a running turn survive a restart. A model whose vendor may train on what you send is labelled, never picked for you, and kept out of Incognito and Temporary chats. A run whose model fails is answered by the next model in its chain. `personalclaw run` reports one typed result and exits by how the turn ended. It also tightens how keys and passwords are masked, what a restore brings back, how links inside the home are read, how a gateway proves it is yours, and how a memory change you deny is kept out. Home, Projects, the Inbox, Automations and Tools read more simply. 0.4.3 shipped without the companion's Android APK, which comes in the next release.

### Added

- **Apps can supply calendars the agent reads and say whether you are on duty, through published SDK contracts. For apps, `personalclaw.sdk.calendar` (`CalendarProvider`) adds calendars beside the calendar files you share, and a calendar capability starts off until you switch it on; `personalclaw.sdk.duty_gate` (`DutyGateProvider`, whose `DutyVerdict` gains `state` and `hours`) answers an automation's duty gate, and a gate must now subclass it. An app's calendar and gate are named by the app (`<app-id>/<name>`), so neither takes another app's name or core's own `manual` gate. An answer in an off-duty state holds the fire, whatever its `on_duty` says. Each ships a conformance kit, which `personalclaw app new --type calendar` and `--type duty_gate` call. No shipped app needs a change.**
- **Asked about your plans, the agent reads the calendars apps add beside the calendar files you share, once you switch them on. Its answer names where each comes from and when it last synced, says when a calendar's latest sync failed, lists an app whose calendars fail or don't answer as not read while still reading the rest, leaves out an event it cannot place and says so, and gives each event an id a follow-up can point at.**
- **A fire an app's duty gate held says, on its run in the Triggers page, whose gate held it, the working hours it judged against and why. A fire that went ahead because the gate failed (an error, a timeout, a gate no app supplies any more) says "fired: the duty gate failed open", with the reason.**
- **Switching off a model app's capability stops the image, video, embedding and speech adapters it served: a media scanner an app registers acts only while a capability that declares its kind is running. No shipped app needs a change.**
- **Each finished answer in a chat has a React control: 👍, 👎, ❤️, 🎉 or 🤔. The agent is told in PersonalClaw's own words, "The user reacted 👍 (thumbs up) to your message from 2:31 PM: …", the way a typed message reaches it: a running turn takes it at its next step, else it starts one. A quick change sends one message, a change or a removal says so, the answer keeps its reaction after a reload, and the Markdown and JSON exports carry it. A reaction answers no approval card or question, and memory learns nothing from it by itself.**
- **PersonalClaw has one readiness vocabulary for whether an MCP server, app, channel, provider or model can be used now: fifteen states, each with its words and one next step the owner takes, and where. Nothing shows it yet; the cards, the Doctor and agents read it as each of them adopts it.**
- **Messages you queue behind a running turn survive a restart. After one, the chat shows them as "Waiting to send · PersonalClaw restarted", each with Send now and Remove, and none is sent on its own. A queued message you removed, or that a Stop dropped, and then send again runs nothing. A chat's queue is kept in its record beside its transcript, so queueing never rewrites the transcript. Run `personalclaw snapshot` before you upgrade.**
- **The task modes' words are snippets you can read and change in the Prompts library; what each mode allows is unchanged. A snippet PersonalClaw ships that you edited shows Edited, with a Reset that puts the shipped words back.**
- **A workflow step, an automation's run or a loop's cycle whose model fails before it replies is answered by the next model of its chain in Settings › Models, as a chat turn is, and the switch is said where that run is read: on the step's row, in the automation's run and in the loop's activity. For apps, `personalclaw.sdk.channel.SubagentInfo` has `model_substituted`, each "Ran on Y instead of X" its run said; core sets it, and no shipped app needs a change.**
- **A model whose vendor may train on what you send is labelled "May train on what you send" in Settings › Models and the composer's model picker, PersonalClaw never picks one for you on its own, and an Incognito or Temporary chat sends nothing to one: not its turn, and not a file or screen you hand it to read. For apps, a model app declares it with `BrandedProviderSpec(trains_on_inputs={model_pattern: bool})` (or `register_type(..., trains_on_inputs=)`) and lists the `model-training-facts` core feature; a model on this computer always reads as not trained on.**
- **For apps, `personalclaw.sdk.channel.save_conversation_turn` takes `approvals`: each approval a channel's own turn asked, made by `approval_answered(event, ended)`, kept inside the turn in the conversation's log as the dashboard's chats keep theirs, where memory reads the owner's Deny of a change to memory. A channel that hands them declares the core feature `approvals-in-turns`. `slack-channel` hands its turns' approvals from its next release.**

### Changed

- **The Tools page leads with its tools: Tool groups and the MCP connection pool are one line each above the list, with Details for the rest.**
- **An agent's system prompt fills its panel before it scrolls, and a skill's accepted refinements scroll in their own box.**
- **Settings › Appearance shows a backdrop dial only when the chosen Background uses it: with no backdrop, the dot and glow dials are hidden.**
- **The Projects list shows Active, Archived or All from a segmented switch, and its Not in a project section is gone: Chat history holds those chats.**
- **A project's page lists every recent chat with no Show more, an untitled chat is named by more of its first message, and its search reads Search project.**
- **Home's Shown on Home is now Your widgets.**
- **Needs you shows every card it holds. Show all and Show fewer are gone.**
- **A list page's side panel slides out from the right again and resizes by dragging its edge; each page keeps its width on this device, and the list takes the rest.**
- **A workflow's judge passes no longer promise to end its loop: the bundled templates drop `stop_condition`, which nothing read, and a saved workflow that still declares it runs as before.**
- **The Inbox lists your inboxes and notes. App notices and what Needs you holds wait behind its Kind filter, and the header counts what is shown.**
- **Hooks on a tool call now run at the same time: the policy commands and scripts bound to an agent start together, so a call waits only for the slowest one, and the first block in the hooks' order still refuses the call in its words. Copies of one hook (the same action, matcher, timeout and grant) run once per fire. A hook that doesn't answer in time refuses the call too, naming itself and how long it had, and each hook keeps how long its last run took. A policy script that writes a file another hook also writes should lock it, or the two should be merged into one hook. A hook that sends a message, writes a store or comes from an app, and every hook on any other event, still runs one after another in its configured order.**
- **Where a session works is resolved in one place; an agent CLI's tools ask `GET /api/chat/sessions/place`, which replaces `GET /api/chat/sessions/bound-project`.**
- **`personalclaw run --format json` prints one typed result, a refused setup included: a script reading `.result` reads `.text`, and one reading `.outcome` for how the run ended reads `.ending`.**
- **`personalclaw run` exits 0 only for an answer and 1 for any other ending, and 3 where no gateway of this home could be reached or started, which exited 1 before: a script that starts the gateway after a failed run checks for 3, and reads the result's `ending` for why a run exited 1.**
- **The chat-completions endpoint ends `finish_reason: "stop"` only for an answer, where every turn ended so before: a reply cut off part way ends `"length"` with the text that arrived, a turn waiting on an approval answers `409 needs_approval`, and a stopped or failed turn `502` with its code, each in OpenAI's error shape with `x-should-retry: false`, so an OpenAI client raises it once, to catch and branch on by its `code`.**
- **`personalclaw run --format streaming-json` starts with a `run_started` record and ends with the `run_result` that `--format json` prints: a reader of the turn's frames skips the lines whose `type` is `run_started` or `run_result`, and reads the last line for how the run ended.**
- **Automations' first tab, the list of what runs on its own, is called Triggers.**
- **The Triggers list's filter for the automations an app brings is called App automations.**
- **The Nix flake installs 0.4.2.**

### Fixed

- **Discover leaves Home once every tip is used or hidden. Settings › Account restarts the guided tour and shows hidden tips again.**
- **A widget you can change, in a chat or on Home, says its changes aren't saved yet.**
- **Prompts › System lists the system prompts PersonalClaw ships too, each marked bundled, so it no longer reads empty.**
- **A library card renders a markdown body as its page does, never its raw marks, a document saved in markdown included.**
- **Voice input never hangs. A recording's transcription stops at a deadline its length sets and says why, and one stuck model answers at once; the composer shows Transcribing with Cancel and keeps the recording, in memory only, to Retry or Discard; a speech model running inside PersonalClaw no longer stalls it; and the Doctor names a speech model that won't start.**
- **An automation's workflow run, or its action, that the day's spend ceiling refused no longer counts toward pausing the automation: its run is held, as an agent the ceiling ended is, with the refusal's own sentence. A run its own spend cap stopped still counts, since nothing resets that cap. For apps, `personalclaw.sdk.action.ActionResult` has `budget_scope`: `"day"` on a failure classed `"budget"` that the day's ceiling refused, `"run"` for a run's own cap, and `""` when not said, which counts as before.**
- **An automation's run is held as the day's spend ceiling's only when that ceiling refused a call during it. An app's action that said the day's ceiling stopped it, with nothing refused, put PersonalClaw's own advice to raise your ceiling on its run; such a run now counts as a failure, as any other does.**
- **A workflow's judge gate that does not accept the work ends the run saying to fix what the judge found, not to change the step.**
- **A loop's next cycle is told why the judge's last pass was set aside, in the general, open-ended goal and verifiable goal templates.**
- **A workflow loop whose judge hands the decision to you stops after that round and asks you, in the judge's words, instead of running its next rounds first.**
- **A General loop started with a document holds its judge's pass to that document being there, found where its Document panel finds it, as deep research's judge already was.**
- **An open-ended goal loop's cycle judge can say it cannot tell whether the goal is met, and after two such cycles in a row the loop pauses and asks you with its reason, instead of running more cycles.**
- **A workflow step whose helper a spend cap stopped ends as the cap's stop, saying how to lift the cap, with Retry, instead of telling you to change the step.**
- **For apps, `personalclaw.sdk.channel.SubagentInfo` has `spend_cap`: the spend ceiling's own words when one refused a call the helper made (`headline`, `fix`, `scope`), `{}` otherwise. Core sets it; a channel app that builds a `SubagentInfo` needs no change.**
- **A write to your editor's project settings (`.vscode/settings.json`, a `.code-workspace` file, `.zed/settings.json`), which name the interpreter, formatter or terminal your editor starts when you open the folder, asks you every time, whatever Trust, YOLO or a standing grant would answer. The card names the file and what runs it, and unattended work is refused it.**
- **A call refused before it ran is read as refused, never as a failed step: Retry does not ask about it, and a turn read by its message id names the gate that refused it.**
- **A schedule's next runs that come back unreadable say they couldn't be worked out, with Retry, instead of taking the form down.**

### Security

- **Turning YOLO off in a chat now turns it off for good. When it was on from Settings (until you turn it off), your off on the chat's control also takes it out of your settings, so the next start no longer turns it back on, and if that can't be saved you are told. Turning it on for a day while it was on until you turn it off starts the day in its place.**
- **Calendar entries, from apps or shared .ics files, now reach the model screened and fenced as outside text.**
- **The credential mask covers more of the forms a printed private key or a password takes.**
- **A replace restore names the trust it gives back: each project folder's Trust, each chat channel's allowed senders, groups, paired owner and policies, and each autonomy rung granted by hand. A snapshot counts as this home's own only when it names this home and carries this home's audit key. From any other, that trust is kept to what this home already grants, and each grant left out is named with where to give it again. The lifecycle hooks and settings it brings back as that home had them are named too. A dry run says the same and changes nothing.**
- **The memory and knowledge vaults read, write and remove nothing through a link. A page that is a link, or lies behind a linked folder, is skipped with the reason recorded, never written over and never removed, and a linked tags folder's files are left as they are.**
- **A snapshot and a Settings export read nothing through a link. A database, file or folder reached through a symbolic link is neither checkpointed nor copied, and a symbolic link or a hard-linked file inside a folder is left out. Each one left out is named in the archive's manifest, and the snapshot names the first few on screen with a count of the rest.**
- **A pass that keeps what a chat said waits while a change to your memory there awaits your answer, and reads the conversation once you have answered: a change you deny is not kept, and the rest of the chat is. An ask that changes no memory holds no pass, and one that ends unanswered, as when you press Stop, lets the next pass run.**
- **The proof a gateway gives that it is this home's own covers the address it was asked at as well as its port, for the desktop app and for the commands and programs that use it.**

## [0.4.2] — 2026-11-27

This release holds a turn, a run and a file to where they belong: a stopped turn runs nothing more, a rewound or regenerated answer and a run's history keep what happened, a tool call, a command or a fetch that reaches past what you allowed is asked about first, and a file the agent sends shows only in its own chat. Each app capability has its own switch, every incident is kept with why and who, and Settings › Updates splits the desktop app from its gateway.

### Added

- **`personalclaw chat` opens on the folder, agent, project or named chat you give it: `--cwd DIR` (set before your first message; a folder the gateway refuses ends the command with its reason, and nothing is sent), `--agent NAME`, `--project` by its name or id, and `--session NAME` to go on with a chat.**
- **A message you are typing survives a reload, and one sent while PersonalClaw is away goes once it is back. Each chat keeps its draft in this browser (its text, what you pasted, attached and mentioned) through a reload, a closed tab or a quit desktop app, and its row in the chat list says Draft. A message sent while the connection is down or PersonalClaw restarts waits above the composer as Waiting to send and goes once, as one bubble, when the chat is connected again; after a day it asks Send now or Remove. A Temporary or Incognito chat keeps no draft. Deleting a chat takes its draft and its waiting messages, so nothing is sent into it afterwards, and signing out takes them all.**
- **A chat reply that says work happened which its own turn did not do now gets a short note after it. A reply saying a helper completed its work, from a turn that ran no helper, or that a file is staged when the repository has not staged it, ends with one line naming what the answer says and what the turn's record or the repository shows; a reply whose claims match gets none. `personalclaw run` also prints the check-work offer for a turn that earns it.**
- **Each capability of an app has its own switch and its own status. `POST /api/apps/{name}/capabilities/{id}/on` and `…/off` switch one capability without the others, a capability that is off is not built, and one that fails no longer stops the rest: `GET /api/apps` says which run, and why one does not, and the Doctor's `apps.capabilities` check names one that failed.**
- **For apps, `personalclaw.sdk.manifest.ProviderConfig` has `startsOn` (default `true`): `"startsOn": false` installs that capability switched off. No shipped app needs a change.**
- **For apps, `personalclaw.sdk.manifest.CronEntry` has `capability`: a scheduled job that names one of the app's capability ids runs only while that capability is switched on, and switching it off takes the job out at once. A job that names none is the app's own, as before. No shipped app needs a change.**
- **Switching off an agent CLI app's capability withdraws its runtime: what a capability's code registers as it is built (an `acp:<cli>` agent runtime, a catalog) leaves when it is switched off or fails to build, and the app's other capabilities keep theirs. What the app's modules register as they load stays until the app is switched off. No shipped app needs a change.**
- **Incident mode asks why when it starts and keeps a history of every incident, with your notes.**
- **Incident mode counts what it skipped, dropped or refused, and Resume says so: scheduled runs skipped, event and hook fires dropped, loop cycles held and helper starts refused, each with the first 50 by name. Work that catches up after Resume is not counted.**
- **In Settings › Guardrails, turning incident mode on asks why, and turning it off first shows what it held back and takes a note. Once it is off, each dropped hook or event fire can be run again, and Past incidents lists every incident with its reason, who started and ended it, its counts and its notes.**
- **Before a schedule is saved, its next runs can be read as the clock will make them, with each clock change, skip date, quiet window and spread said in words, and the agent's answer to making or moving one lists its next three runs. A schedule no date can match, such as the 30th of February, is refused when it is saved, with the reason, and one saved before says it never runs.**

### Changed

- **A skill already installed whose instructions pipe a download into a shell is refused at its next update, as a new install would be; the refusal names the file and line, says why, and says to remove the skill or update it to a version without that line.**
- **For apps: `personalclaw.sdk.channel.MemoryService.lint()` no longer purges unless asked. It only reads, and counts what its purge would remove under the report's `fixable`. A keyword-only `lint(purge=True)` runs the purge, a permanent delete of memories superseded more than 90 days ago. No shipped app calls it; `slack-channel` uses `MemoryService` only to read lessons.**
- **An agent's settings say its tool list holds for the PersonalClaw tools an agent CLI is offered, and that the CLI's own built-in tools follow its permission mode.**
- **Saving the tool list of an agent on an agent CLI warns of each entry that lets the CLI call nothing.**
- **For apps: `personalclaw.sdk.channel.trust_mode.YOLO_DASHBOARD_TTL_SECS` is now 24 hours, up from 6, and YOLO turned on from the dashboard lasts that long before it turns itself off, so a night left in YOLO no longer starts asking again part-way through. It covers every chat while it is on, those a channel runs included. `slack-channel` imports the constant and takes no length from it; a channel's `!yolo on` still lasts 30 minutes (`YOLO_CHANNEL_TTL_SECS`), and a restart still ends either.**
- **Four notices that wait on you interrupt by default again, as every other question does: someone unpaired writing to you on a chat channel (Allow or Deny), automations paused by the spend budget, an MCP server's sign-in that ended, and an action the denylist held for your approval. Each was a plain warning that only waited in the bell. Each now has its own row in Settings › Notifications, where you can quieten it.**
- **The System card's update button reads Check for Updates until an update is known, and says what the check found right there. Once one is known it reads Update & Restart, and its confirm names the version it updates to. It used to read Update & Restart on an install already up to date, and a press restarted the gateway for nothing. A container or desktop install keeps its Update, which says how it is updated.**
- **The lightning bolt marks Automations only. YOLO in a chat's permission menu, a tool step that ran without asking, and an automation that acts on its own wear a crossed-out shield, beside the menu's other shields.**
- **A button that's unavailable says why in the app's own tooltip: when you point at it, when you tab to it, and when you tap it on a phone, instead of the browser's slow native tooltip.**
- **On a phone, a project's detail opens as a full-height sheet over the page, closed with Close or Esc, with the focus on Close as it opens. It used to take the lower half of the page under the work.**
- **On a phone, every switch is a 44 px target: the switch is drawn the same, and the space you can tap around it grows, with its row. Only Settings › Chat's Keep my question in view had it before.**
- **Settings › Security's and Voice's Add buttons say what they add: Add host (to Allowed or Denied hosts), Add pattern, Add term and Add correction. Each read "Add", so a screen reader heard several alike.**
- **On a phone, every control in a page's header is a 44 px target, its `…` included: a page's New, Import, filters and menus were 40 px there unless the page asked for more.**
- **In the desktop app, Settings › Updates shows the desktop app and its gateway in sections of their own, names the gateway the app uses and says what finishing an update does to it.**
- **In the desktop app, the System status card's update row reads Update App, and a gateway built into the app no longer offers an Update of its own beside it.**
- **In the desktop app, rolling the gateway back past the app's own version says the app stays on its version, newer than the gateway, before it rolls back.**
- **Incident mode: a stop an app or alert sends now always engages; an over-long reason is shortened and a missing one recorded as "(no reason given)". Turning it on yourself still asks for a reason.**
- **For apps: the web fetch's link check now fails closed with no session. `personalclaw.sdk.net.web_fetch` and `web_extract` refuse a link when no `session_key` is given; pass the session's key, or `require_provenance=False` for a URL no model chose.**
- **The install scanner reads install instructions in skills, READMEs and prerequisites as code. A skill that tells the agent to pipe a download into a shell is refused at install or update, as a script would be; the same line in a README or a prerequisite's `how` is a warning on the review, with the sentence beside it. Rules for stripping the macOS quarantine mark, opening a password-locked archive, linking to a paste site, fetching text to follow and keeping a credential in notes read all three, and the scan report lists each instruction it read.**
- **The install review says why each security finding matters before showing its evidence.**

### Removed

- **Removed four unused safety profiles; the interactive and headless profiles are unchanged.**

### Fixed

- **A notice wraps a word wider than it, such as a folder's path, where it ran past the notice's edge and was cut off.**
- **A chat's permission and task mode controls show the mode it runs in when it was set elsewhere: a pick in another tab or on another device, or YOLO turned on, off or running out. An open chat's Execution Boundary reads its sandbox again once a switch of its agent has been taken, and a project's start box never shows a permission mode this computer's operator settings would refuse: it keeps Normal and says why.**
- **A gateway started outside the desktop app and added in the Gateways window by its address, `http://127.0.0.1:10000` say, is used as This computer: Buddy, the menu bar's Show Buddy and the app's own update work with it, and the Gateways window lists it once. While no gateway of this computer's is in use, Show Buddy says the buddy shows only with one.**
- **The buddy no longer stays on a failure: a click on a floating orb opens its alert's card, an approval or a question shows over an error, and an error leaves once its work or its chat has gone on, after it has shown. A second click on the orb, Esc, a click outside or a minute untouched closes the buddy's card. Opening PersonalClaw from the buddy, the menu bar or a notification on macOS brings it to the front.**
- **A call you decline in a workflow loop's judge, or in a read-only verifier step, no longer pauses the run. The judge goes on without that call, the loop's next cycle runs as it would have, and the run page still lists what you declined. A call you decline in the loop's work step still ends that cycle and waits for you, since the next cycle would ask you for it again.**
- **An artifact linked to a file says when it can't follow it: after a restore elsewhere, an upgrade from a release whose workspace was under your home folder, or the file's deletion, the artifact's page names the file and why it shows its last saved copy, and a save or revert that could not change the file says so. Before, both happened without a word.**
- **A helper in a batch whose file reads were refused says why. A batch of two or more tasks runs its helpers in their run's own folder, and one given no `cwd` reads nothing of the chat's folder; its helper now ends naming that, and that starting the batch with `cwd` set to the chat's folder lets it read there, instead of "it was refused". A file tool's refusal of a path outside its reach names the folder the session works in when that isn't the workspace.**
- **Settings › Devices shows when each client last used its token on every inbound surface: the OpenAI-compatible endpoint, A2A, the capture proxy and the control bridge, not only MCP and trigger runs. A refused request counts as no use. A last-used time ahead of the clock, from a clock set back or a hand-edited file, is written over at the next use.**
- **The approvals route answers an approval by the id `GET /api/waiting` lists it under (`approval:<id>`) as well as its own, and an id no approval waits under answers 404 `approval_not_found`, saying it was answered, it expired, or there never was one, where every such id read as expired.**
- **Stop ends a turn while one of its tool calls is still running. The call is told to stop and the turn ends at once; a call that doesn't stop within a few seconds is left behind, and what it returns is not read. Before, the turn ran until the call returned by itself, so a hung call kept it running, and a `personalclaw run` whose `--timeout` passed during one waited for it too.**
- **An agent can edit a file that holds two hidden values side by side. Before, every edit of such a file was refused, however far from the hidden values, and the refusal said the file had changed though it hadn't. A file whose masked view still can't be mapped back now says so plainly.**
- **When the model watchdog's record of your model bindings can't be read, it revokes every standing autonomy grant and queues the re-benchmarks, as a rebind does, and its one notice names the record and the copy kept of it. It used to read the damaged record as a first run and revoke nothing.**
- **Regenerating an answer that used a tool keeps every earlier answer, each whole: the switcher counts them all, and a version holds the whole answer's text rather than its last paragraph.**
- **A chat whose generated title came back without a title line is asked for it again, and a restart no longer forgets a title owed: the start asks again for every restored chat with a turn and no title.**
- **A turn you move to another agent before it answers is asked again with the steers it had taken, after your message and in order, so the new agent follows them; before, it answered your message as if you had never steered it.**
- **Rewind to here, and Edit & resend of a message you did not change, run the message as it was stored: a widget's action as its action, an optimized message as the text the model answered, and with the files you attached, the knowledge items and artifacts you @-mentioned and how you said it. An edited message keeps its attachments and mentions too.**
- **With YOLO on, a chat of your own in the dashboard now runs a download from a site its command names, such as an install or a clone, unless that site is on Denied hosts. Still asked: a network command that sends anything, a site the command doesn't name, a download link carrying a key or token PersonalClaw recognises, a delete of your home folder, the disk root, the chat's own folder or a path the command doesn't name, and a commit under another name.**
- **A Notify or Create task automation with no title to make is refused where it is saved, on the Triggers page and through the chat and the CLI, instead of being saved and failing at every fire; a config that set `title` is told the key the action reads is `title_template`.**
- **Self-remediation no longer wakes every five minutes for a fix it can only wait for. When every job a pass plans is in its cooldown, the pass runs nothing, and the engine looks again when the soonest of them is due, or after its long cadence, whichever comes first. A pass that ran a fix and still has work keeps the short cadence.**
- **An automation run that passes its 30-minute deadline is ended there, and its history holds one row saying it was cut off at the deadline. Its action ran on after the deadline freed the automation, so the next run started beside it, and the first wrote a second row when it ended. A run of yours by hand is ended the same way. A run another PersonalClaw process is running is left to that process until its hold expires, since only that process can end it.**
- **One automation's long action no longer holds every other scheduled automation: each fire runs beside the clock, which goes on to the next automation's fire. While a long command ran, no other scheduled automation fired, and their slots came back as missed. An automation that runs one at a time still waits for its own run to end, and one that may run beside itself still keeps to its hourly cap.**
- **A loop's question stays in Needs you when its worker wrote the time it asked in words of its own. Before, one such question took every loop's questions off the list at once. One loop whose question can't be read no longer hides the others either.**
- **Every steer you send a loop reaches its worker. Two steers sent before its next cycle both arrive, oldest first, each with when you sent it, and the worker is told to follow the later one where they disagree; before, the second replaced the first. A steer to a whole parallel Code loop also reaches the tasks that start after it, not only the ones running when you sent it.**
- **An Attended Code loop no longer pauses right after merging a task you approved to ask you to commit that work again under your name. A task whose branch its own merge removed is settled, and a branch that's gone no longer reads as a commit by someone else.**
- **A Code loop with no stage plan, as a chat's agent makes one, completes as done on the cycle its check first passes, or on its first finding when it has no check. It used to work on finished code until its cycle budget ran out and then read "Ended early". A check that could not run or ran out of time holds completion, and each check's result shows on the loop.**
- **A project's chats are listed, and counted before a delete, with the chats kept only on disk: after a restart with `restore_sessions` off, a project listed none of its chats until each was opened again, and a plain delete went through as if it had none.**
- **A proposed template that holds something shaped like a credential no longer offers Save template: its card and its review say it won't be saved and why, before you press anything, where pressing Save was refused. A template whose steps are clean still saves.**
- **A file's comments follow it into a home restored at another path: after a snapshot is restored, or an export imported, on another machine or under another account's name, a comment on a file in the old home's workspace or elsewhere in that home shows on the same file there, highlighted, and Submit to AI names the file where it is now. Comments on artifacts, and on files outside the home, are left as they were.**
- **Pressing Update on an auto-nudge that stopped at its Max cycles starts it again when the new limit leaves it cycles to spare (a higher limit, or 0 for no limit). It carries on from the cycles it has fired. A nudge you stopped yourself stays stopped.**
- **An auto-nudge saved before v0.3.9 without a number, which had no limit only because that was the old default, now stops after 10 cycles like a new one. A no limit you choose (Max cycles 0) is kept.**
- **One damaged byte in an automation's run history no longer breaks it. A line that is not UTF-8 (an append a crash cut inside a character, a damaged disk block) is skipped and said once in the log. The automation's History, the run feed and each later run's record carry on, its hourly cap still counts its fires, and every rewrite of the file keeps the line as it was.**
- **An automation's run whose text holds a character UTF-8 cannot write (a lone surrogate, as a payload's `\ud800` decodes to) is recorded in its History like any other. Its row was never written.**
- **An automation run whose row the run history cannot write, on a full disk or in a history folder that cannot be written, still counts as one of its automation's runs, and the log says once why its runs are not being recorded, where it said nothing above debug.**
- **An MCP server that never answers one call no longer blocks every call after it. The call is told it may have gone through, as before, and the next one is sent on the same connection, so you don't have to press Reconnect.**
- **Two connections to one MCP server that start together start one program. The second waits until the first has answered, ended or been left to finish installing, so two installs never run into one folder at once. Switching the server off or removing it, or stopping the gateway, now stops every program left to finish: before, one of the two could run on for up to 10 minutes.**
- **A notification from an app's event shows the event's words and nothing after them. A short text ended with a cut fence marker (`</untrusted_`), and a long one kept only a few of its words: the 200-character excerpt counted the fence's own marker. It now counts only the words.**
- **A loop resumed in a home restored at another path sends its task workers to this home's folders.**
- **audit-sweep ends when a round finds nothing new, and each round looks past the ones before.**
- **audit-sweep reads what it audits before it judges it, and a verifier's ruling counts only when it quotes what it judged by.**
- **A workflow step after a fan-out that reads a step inside it is refused when you save, and the refusal names the read that means every item.**
- **A workflow branch can be the case of another branch, the body of a fan-out or the body of a loop, and a branch inside a fan-out can route on its item.**
- **A workflow's judge gate that can't rule without you asks you.**
- **Rewind and Run from on a step inside a loop or foreach run it again, and a loop or foreach rewound starts again from its first cycle or item.**
- **An artifact linked to a file follows it into a home restored at another path: after a snapshot is restored, or an export imported, on another machine or under another account's name, an artifact saved from a file in the old home's workspace or elsewhere in that home shows that file's text there, shows the edits made to it, and a save writes it. An artifact linked to a file outside the home is left as it was.**
- **Self-remediation's schedule says when it is waiting for a fix to come off its cooldown. It used to read "now: every 60m", as though nothing needed repair, while the health score sat under target; it now reads "now: waiting for a fix in its cooldown", and it still looks again when the fix is due.**
- **A workflow step whose helper a restart of PersonalClaw found still running, its shell commands included, is ended before the step runs again. When PersonalClaw cannot tell that process is the step's, or cannot end it, the step fails and names the process instead of running a second time beside it.**
- **Until a chat has its title, it is named by its first message without its Markdown everywhere: the live chat list (no longer by its latest line, such as an answer's table), the title given after five turns with none, Regenerate's fallback, an export's file name (no longer its key) and the history list.**
- **Find in conversation opens a long message when the match it steps to sits below the message's fold, and scrolls to the match itself; a long message without a match stays folded.**
- **Library › New collection makes a collection you fill by hand again: leaving its search empty, as the dialog says, creates it instead of answering "Required".**
- **Settings › Models follows the models it shows: adding or removing an instance in the Providers section above it, or binding a model in another tab, updates each use case's models and chain at once instead of after a reload.**
- **The Library's Filter names a picked collection by its name when the collection holds nothing yet, as the count line beside it does, rather than by its id.**
- **A dialog no longer takes the key that opened it as its answer: Enter on New collection's name now shows its search step instead of making the collection at once.**
- **A Library search or filter that leaves the open item out of the list keeps it in its pane and says the search hides it, rather than saying nothing in your library has its address.**
- **A Projects address with `?peek=` opens the project it names: the value is one part of the address, so one carrying path characters no longer lands on another page.**
- **Switching an answer that used a tool to another version shows that version whole, its tool calls included, and a reload shows the same. It used to keep the other version's tool calls and text around the one you picked.**
- **A file automation whose folder is not on this machine says so on the Triggers page, where it read active and never fired, as one restored from another machine does with that machine's paths. Its row's warning names the folder, its badge reads "folder missing" rather than "check schedule", and Resume all says it as it switches one back on. A folder that is there with no file in it yet is not flagged.**
- **An automation's fire held because its action asks first (such as A2A Agent Call's) is now a question in the Inbox with Approve and Deny, where it said "waiting for you" with nothing to answer. Approve runs that fire once, as your run, with what fired it (the event, or the webhook's request), Deny records that you declined, and a question nobody answers in time lapses and says so in the automation's history. Later fires before an answer ask nothing new, and Approve runs the newest.**
- **The header's model chip changes as soon as the models it describes do: "Set up a model" goes the moment one is set up, from Settings, a provider connected or a local model downloaded, instead of up to 20 seconds later (longer on a page left idle).**
- **The code cockpit opens a changed file as itself when the workspace's folder name repeats below it (a Python `src/<name>/` or a Go `cmd/<name>/` layout): `src/feed/a.py` in the workspace `feed` opened as `a.py`. A sibling folder whose name starts with the workspace's no longer counts as inside it, a commit from the Changes panel keeps its place in the address whatever the repository abbreviates its hashes to, and opening a file, a diff or a commit from the address or a link keeps following the worker.**
- **A workflow run paused because its earlier steps didn't record the tokens they used can go on: its Resume asks once and goes on with no token budget, where every resume paused it again and the only way on was to cancel it and start over. The pause says why in plain words, not in red as a fault.**
- **A Code loop still planning opens on its planning after a reload, even when the page's first read of it fails: it opened on its cockpit, which said the project had finished, and nothing read its status again. Each loop page now reads it again every few seconds until it lands, a loop page no longer says a loop no longer exists because of one failed read, and a cockpit shown for a loop still being planned says it hasn't started yet.**
- **A lifecycle trigger (Settings → Hooks) whose action asks first, held when its event fired, is a question in your Inbox: Approve runs its action once for the event it held, and Deny records that you declined. It said it was waiting for you, with nothing to answer. A check made before a tool call cannot wait, so its notice now says it did not run.**
- **An app that adds an automation action, such as A2A Agent Call or HTTP Webhook, no longer offers its action's fields under Apps › Configure, where they were saved as settings nothing read, so an automation set up there failed on every run. Its Configure is now Set up in an automation, which opens the Automations page, where each automation's action takes those fields.**
- **A workflow's model tiers offer only the use cases its steps run on, and say what a stage runs on.**
- **A run page's Document panel shows the note a step keeps as soon as the step settles, without a reload, and a run that ended without its document says so instead of "The worker has not written it yet."**
- **The buddy playground's Running now list wraps each line in its column at 200% text zoom. A line cut short ran into Focused work beside it.**
- **A desktop app from 0.3.7 on a gateway newer than itself checks for its own update at once, instead of at its next daily check.**
- **A Self-QA run started by its commit watch, outside any project, seals its proof bundle. It had no folder of its own, so its captures landed in the shared agent workspace and the seal step refused. Each run now works in a scratch folder of its own, in a project or not.**
- **Each scenario of a self-qa run captures into, and seals, a folder of its own.**
- **A self-qa run's seal reads no link its drive left among a scenario's captures, so nothing outside the scenario's folder is copied into its evidence.**
- **A binary artifact's file opens only as the type the store keeps it as. Any other type downloads instead of opening as a page, every artifact file opened in a tab of its own runs nothing (a real PDF excepted, so its viewer works), a binary save refuses a type it can't name, and a generated image or video is stored as the type its bytes are, whatever its source said.**

### Security

- **Settings › Secrets, a pack's connector setup and `personalclaw setup --credential` refuse a secret under 8 characters or over 16 KB, and say why. Every secret is masked out of what work prints, so a shorter one would hide ordinary text there. A short secret saved before is kept and still works, and Settings › Secrets marks it with Replace. A sign-in setting such as `PERSONALCLAW_BYPASS_LOCAL_NETWORKS` keeps its own form, and `PERSONALCLAW_LOGIN_PASSWORD` needs the 12 characters any sign-in password needs.**
- **Downloading a copy of everything PersonalClaw keeps asks for a recent sign-in, as making a pairing code or an integration token does. From a device that signed in more than ten minutes ago, Export in Settings › Import / Export asks you to sign in again, then the download starts. The desktop app's own window never asks, and `personalclaw snapshot` is unchanged.**
- **Only you publish a workflow to outside A2A clients, with the switch on its page. A workflow a pack brings arrives unpublished.**
- **An agent on an agent CLI is offered, and may call, only the PersonalClaw tools its tool list allows, and a list you save holds a chat already open on it from its next call.**
- **An app granted the helper routes stops and clears only the helpers its own work started. Another chat's helper answers as an id that never existed and is left running, a fan-out holding one is not stopped, and an app's stop is recorded as the app's, so the helper's report reaches its chat as usual rather than reading as your own stop.**
- **Deleting a loop forgets every chat it made, its task workers' included, as deleting a chat does.**
- **Run in terminal runs a command only in the session it was meant for: the one the drawer shows, the Terminal page pane you're working in, or the one the drawer opens for it. When that session can't open, the command is dropped and you're told. It no longer runs later in the next terminal you open.**
- **A tool call that names a host off your allowed hosts in its arguments, as a URL or as a host, is asked about past every grant, as a command naming one is, and an unattended run refuses it. That holds for the built-in agent's tools, apps' and MCP tools, and an agent CLI's own. The built-in web fetch still opens the exact link the conversation was given, and a tool that only stores a link to such a host asks too.**
- **What a call's tool declares, a read or work that asks you itself, no longer answers a call that is put to you past every grant.**
- **A file the agent sends shows in the chat whose turn sent it, as a card with Open and Download, live and after a reload, and in no other chat. The agent's answer says where it shows.**
- **A file the agent sends from work no open chat is doing, such as an automation's or a workflow step's, or an app's notice, no longer shows in your newest chat: it is in Files › Outbox, and the agent is told it isn't shown in a chat.**
- **The Android app holds its navigation list to hosts Android can enforce: `localhost`, `127.0.0.1`, `.local` and Tailscale names. A gateway reached by its IP address on Android now opens in your browser, outside the app, and the app says so first and opens it only when you choose Open in browser; a `.local` or Tailscale name keeps it in the app. iOS is unchanged.**
- **The eval harvest leaves out the runs a Temporary or Incognito chat started, and any run whose chat's mode cannot be read. `personalclaw eval harvest` lists each as skipped (`private_run`), and the template optimizer scores none of them. A case harvested earlier from a Temporary or Incognito chat's run is removed the next time you harvest or run `personalclaw eval`, while the run is still kept. One whose chat cannot be read stays where it is and is left out of every eval, and one whose run is already gone cannot be told apart, and stays.**
- **The helpers a chat starts end with it. When a Temporary chat ends, a helper still working is stopped, as one is when you delete a chat; and once each helper has ended, what it kept (its task, its state and what it wrote) is removed with what the chat kept, a deleted workflow run's helpers' too. A backup or an export taken while a Temporary chat is open leaves out its helpers and its workflow runs, and the notice after a restart names a helper whose chat has ended only as that.**
- **A tool call's argument check reads only the schema its tool declared.**

## [0.4.1] — 2026-11-25

This release holds a workflow to the commands its owner chose: a run another door starts cannot name a command or a folder, and a command an agent writes into a workflow waits for the owner's yes. After upgrading, review once the workflows an agent saved and the automations an agent made or changed.

### Added

- **A workflow input can name the values it may take: a start must give one of them, the launch form offers them as a choice, and a run an agent, an app or an A2A client starts may choose one, even for an input a step runs as a command.**

### Changed

- **A workflow automation's Allow stands through an update that adds or removes a field of the workflow definition with its default: what it is bound to is what the workflow declares, not the defaults the update filled in. An update that changes what a default does still asks every Allow it covers again, and the automation says a PersonalClaw default changed, not the workflow, and offers Allow again rather than "Use v3" for v3.**

### Fixed

- **A workflow's judge reads the checks the engine ran for it, and is never told to run one.**

### Security

- **A workflow step runs a command, or works in a folder, an input names only with the definition's default or a value you chose, whatever door the value came through.**
- **A workflow run started before this release runs no command an input names until you start it again with the value.**
- **After upgrading, review once the workflows an agent saved and the automations an agent made or changed. An agent's change to an automation is marked from this release on, and one made before it is not.**
- **A workflow another door saved holds as yours only what you chose. A workflow an agent or an app saves asks you before it can hand a workflow it starts a command of its own, or pass on an input whose default it wrote, and a start by anyone else may not give such an input a value. A workflow it starts runs as yours only a value you gave, or one a definition of yours wrote: your own save, one your yes covered, or a release's. A workflow with a command of its own that an agent built before this release, or that a sync brought in, needs one save in its editor before an agent, an app or an A2A client can start it again, or an automation an agent or an app made can run it. An automation of yours whose action an agent changed gives its workflow nothing as yours until you save the action in its editor; you can start the workflow yourself as before.**
- **A command an agent or an app writes into a workflow it saves, or a run it starts from one, runs only after you allow it.**
- **A workflow run started by an agent, an app or an A2A client cannot name a command or a folder the workflow's steps run.**

## [0.4.0] — 2026-11-24

An automation client, a script or a runner, can be paired into a sign-in that reaches only what its scope allows. The chat's agent orb is redrawn as a halftone sphere that shows what the agent is doing, and a tool step says whether its call reads, edits or runs a command. A turn waiting on your answer is kept through a gateway restart, an automation keeps its claim while the computer sleeps, and a reload no longer waits on the gateway reading its settings, its apps or a long chat.

### Added

- **An agent's hooks hold while the files that bind them can't be read.**
- **An automation client, a script or a runner, can be paired into a sign-in that reaches only what its scope allows: `personalclaw pair --scope status,loops [--days N]` prints its one-time code, and the code redeems for a sign-in that reads the gateway's status and its loops and nothing else, for 1 to 90 days (30 unless given). Its socket hears only its loops' progress. It is signed out when it goes 14 days unused, and when what it sends no longer matches what was granted. It is never the owner, so it approves, answers and changes nothing. A scope is refused on a gateway where authentication is off or the local-network bypass is on, since nothing there would hold the sign-in to it.**
- **Settings › Diagnostics says how long the gateway keeps work waiting: its loop's lag and how long work waits for a worker thread, now, usually and at their worst in the last minute and ten.**
- **A chat's `work_phase` frame says what its tool call does: while the turn is in `tool`, `act` is `read`, `edit` or `run`, from the kind an agent CLI declares or the name of one of PersonalClaw's own tools, and `null` when the call does not say. It is the word alone, never a path or a command.**
- **A weekly pin refresh opens its own pull request: each workflow container whose tag has moved, and each action's newest week-old release, moved everywhere the tree holds them, through the pin-refresh App's token. It merges like any other pull request, on the normal checks, and the App is no bypass actor.**
- **For apps, `personalclaw.sdk.channel.SessionManager.get_or_create` takes a keyword-only `asked_apart` (default `False`): `True` asks for a runtime built for the one turn alone, which resumes no conversation and whose session id is not kept, as core asks for a turn someone other than the owner asked for on an agent CLI. `slack-channel` calls it and needs no change.**
- **For apps, `personalclaw.sdk.channel.SubagentInfo` has `started_on`: the source of the message whose turn started the helper (`arrived_on(thread, sender, channel)`), `{}` when nothing records it. Its reply goes into its session's channel thread only when that source is the thread's own. A channel app whose thread turns name their source with `turn_asked_by(session_key, arrived_on(session_key, …))`, as `slack-channel`'s do, needs no change.**

### Changed

- **The status bar's system reading answers at once from the last one taken, and an aging reading is taken again in the background, so a reload no longer waits seconds for it on a busy machine.**
- **A reload of Needs you or the Library starts the page's reads while the app learns who you are, so the page paints as soon as you're known instead of asking only then.**
- **The chat's agent orb is a halftone sphere of dots that becomes a picture of what the agent is doing: it ripples while it thinks, charts a route on a globe while it plans, sends its dots through a command's output, fills a reply's bubble, and for done, a wait on your OK or your answer, an error or offline it steps aside with its mark on a small plate. Each of its twenty states is named in Settings › Design's gallery.**
- **The desktop buddy, its tray icon and its dock icon draw the chat's halftone orb: the buddy shows the agent orb's own picture for each state, on a disc of its own over the desktop, and the tray's working icon is a command running, which reads apart from idle in the menu bar's one colour.**
- **The plan panel offers Cancel plan mode while a plan drafts and while it waits for a turn to end, not only once a draft is ready for review.**
- **The desktop app runs on Electron 45, packed by electron-builder 26.18.**
- **The chat's agent orb draws a tool step as what its call does: reading for a call that reads, editing for one that edits, and running a command for one that runs or doesn't say. Each step's drawing holds at least 1.2 s, so a read or an edit over in milliseconds is still seen. Settings › Design's gallery shows the two new ones.**
- **A read of a chat (`GET /api/chat/sessions/{session}`) that asks for no page is served its newest 200 messages, with `has_more` and `total`, and `before` pages back from there; `?all=1` serves the whole history, which the dashboard's chat page asks for. Its messages are redacted off the event loop, so reading a long chat no longer holds every other chat and the rest of the API: a script reading 28 chats a minute held health checks for up to 86 s. For apps: a read of your own chat that needs all of it asks `?all=1`.**
- **Restart to Finish the Update in the desktop app brings a gateway the app found to the new release first, through the gateway's own update, and only then installs the new app. The confirm says which gateway is updated, from and to which version, and what its restart interrupts. If the gateway can't be updated, the app keeps its download, stays as it is and says why: press Restart to Finish the Update to try again. The app now follows the home's version pin with a gateway it found too, so both land on the same release.**
- **The dashboard's memory and workflow repairs run only when you ask for them.**

### Fixed

- **A caller refused before any token admits it, by the MCP, OpenAI-compatible or A2A surface or by the origin check, writes at most 10 inbound audit rows and 10 Security-log rows a minute, and all such callers of one surface 100 between them. One more row in each says how many refusals it had besides, when and why, once the minute is over or the gateway stops. Every such call is still refused with the same answer, and a signed-in caller's refusals are each written as before.**
- **An agent CLI that asks again for an automation, a webhook, a tile or a proposal whose answer it lost no longer gets two. The gateway answers the same call from the same chat within ten minutes with the first one's result and makes nothing again, and a lost answer is said as "it may have made it, so look before you call it again", not as a call that was never made. A call the gateway made is answered as made even when the security log can't take its row.**
- **A permission mode picked on a new chat that the gateway refuses as the chat is made (an operator setting refuses Trust and YOLO) is no longer shown as the chat's: the control reads the mode back and shows Normal beside the refusal. The task mode is set the same way.**
- **The trigger spool keeps at most five copies of the damaged lines it sets aside, so a spool damaged again and again no longer fills the disk with them; past five, a damaged line still leaves the spool and its fires still run, nothing kept is let go, the warning says why no copy was made, and the Doctor's automations row says the most are kept.**
- **A question an MCP server asks you is read only in the chat whose call it interrupts. When several chats share the server, its Inbox row, and the note it leaves if nobody answers, are yours alone, and no other chat's agent or scheduled briefing reads them.**
- **A chat turn waiting on your answer to a tool call is kept through a gateway restart. The approval is asked again after the restart, and your answer carries the reply on from that call without asking the model again. A turn on an agent CLI, or in an Incognito or Temporary chat, ends at a restart, and the chat says it can't be carried on from there.**
- **The header no longer asks every page to "Choose a model" when the only thing without one is Transcription, which needs a speech-to-text app most setups never install. The degraded report marks such a surface `optional`; once a model is chosen for it and cannot answer, the header says so as before.**
- **`allow_remote` does what it says for the MCP, OpenAI-compatible and A2A surfaces. With it on, a program on another machine is taken when its `Host` is `external_access.public_url`'s and it carries the surface's token, and refused with a bare 401 or 403 otherwise. With it off, the default, nothing changes. Capture and the control bridge stay on this machine whatever it says, and Settings › External Access no longer marks capture as reachable from outside.**
- **The Doctor's two automations rows (Settings → Health) name what they check, "The automations file" and "Fires parked for the next tick", beside what they found, instead of each reading its one sentence twice.**
- **A library with nothing in it yet no longer reads "0 items" above "Your library is empty". The count line comes back with the first item, and stays while a search or a filter narrows the list to nothing.**
- **Pair a device names an address a phone can reach when the dashboard is open on this computer: the network address the gateway listens on, and the phone's redeem and changes are taken from there. A gateway that listens only on this computer says what to turn on instead of showing a QR code no phone could use.**
- **A reload draws every chat turn's own tool card when the model names each answer's calls from zero, as Ollama and some OpenAI-compatible servers do; before, every turn after the first lost its card, and an approval answered in a later turn could rewrite an earlier turn's card.**
- **A batch of helpers you allowed lets each one read, and edit files, inside its own folder without asking again. One task used to raise a card for every call, `git status` included, so a four-task batch needed an answer every few seconds. A command that may write, a delete, and anything outside the task's folder still ask, and so does a batch an app started.**
- **An automation running while the computer sleeps keeps its claim, so no second run of it starts beside the first when the machine wakes. A run's claim, and the half-hour deadline after which a run is called timed out, count the time the machine was awake, not the time it slept.**
- **An edit saved to an automation while the scheduler was deciding its fire, or to a lifecycle hook while it ran, is kept: the scheduler's and the hook's own bookkeeping no longer write the whole record back from the copy they read before. An automation or hook switched off meanwhile stays off.**
- **A message you send while a turn runs takes the files you attached and the knowledge items and artifacts you mentioned with it, and the composer lets them go. A message that carries any of them waits in the queue for a turn of its own, and its button says Queue, since a steer cannot add them to a turn already under way.**
- **A fire an automation's own rules held because something it needs was busy (a resource slot another run holds, a target that looks busy, or you, when it yields to you) is kept in its history as skipped this time, with the reason, where it left no row and was called deferred though nothing ran it later. A fire the incident switch or the capability fence refused is kept as refused. A one-shot held at its time, such as a reminder that yields to you, waits on the Triggers page's review to be run now or dismissed, where it was switched off with no run and no word.**
- **For apps, `personalclaw.sdk.channel.TriggerStore` has `write_changes(trigger, *, base)`: it writes the fields `trigger` changed since `base`, the row as you read it, onto the row as stored, under the file's lock. A field another writer changed meanwhile keeps that writer's value, `run_count` adds, and a row deleted meanwhile is not made again (it returns `None`).**
- **A turn that keeps making the same thing with a creating tool, the same call apart from a number in its name, is refused after eight and then stopped, and the stop names what it made. One turn at a dead end had left 19 throwaway automations, `noop-probe-2` to `noop-probe-19`, until the cap on agent-created automations stopped it. Things that differ in a time, a date or anything but a number in the name always run, and a series named only by its numbers, such as a week of days, runs up to eight.**
- **A document an agent makes from HTML has its credentials masked in what it holds, not only in the markup it was made from.**
- **The triage digest offers Always and Never only on a proposal a rule can answer on its own. A proposal to file a task always asks, unless the digest's own node lets a rule file one with nobody watching, so its card shows Yes and No and says it asks each time, and a reply of `always yes` or `always no` to one answers it once and says nothing was remembered, where Always saved a rule that never applied.**
- **A chat on an agent CLI that reports its context through ACP's usage update, as Claude Code's adapter does, shows its context ring filled and logs how full it is. The context threshold applies to it too: a CLI that doesn't compact its own context is restarted there, as the rule says, while Claude Code and Codex, which compact themselves, are left to.**
- **A local agent's open-a-page action (the control bridge's open_cockpit) now opens the page in the dashboard tab you used last on this computer, and says which agent opened it. A page you clicked or typed in a moment ago doesn't move under your hand: it says which page was asked for, with a link. Only the dashboard's own pages can be opened, and an agent asking for anything else, or with no dashboard open, is told it didn't work.**
- **A long chat no longer holds up the gateway at the end of every turn. The check for whether a preferences pass is due reads the count of messages the chat's save recorded, instead of reading and parsing the whole transcript again.**
- **A reload no longer has the gateway read its whole settings file once for every asset and read it answers. The public address every response's security header names is read again only when the settings file changes, so a page's many requests no longer each hold the gateway for a settings read.**
- **The triage digest's channel section lists a conversation from a chat channel whose messages wait for an answer, where it never listed one. It names the chat, its channel, how many messages wait and how long, never what they say, and it leaves out Temporary and Incognito chats.**
- **An app backend that runs in the container sandbox is published on this computer's loopback only, the address the gateway reaches it at, so no other device on the network can call it directly.**
- **A room's Continue, and a message to a room whose round was cut off, ask first before a cut-off member's turn that changed something runs again, as Retry asks in a chat.**
- **A reload no longer waits while the gateway reads every installed app's folder. The apps list reads each app's manifest, hero image, disclosure and interface files in a worker thread, so a home with many apps no longer holds the page's other requests while it does.**
- **A fire parked for the next tick, from the CLI or an agent CLI's tool server, runs once even when a line beside it is damaged. One byte that was not UTF-8 no longer stalls every parked fire, a damaged line no longer makes the fire before it run twice, and what a damaged line held is kept beside the spool and named by the Doctor. A row appended to a bounded log, the digest queue or the spool while it is being trimmed or drained is kept, where it was lost.**
- **A chat's cost chip no longer reads the whole usage ledger after every reply. Each chat's total is kept as the ledger grows, so asking for it reads only the rows written since, and a row whose text holds a line separator is no longer dropped from the totals, the Usage page or a trim of the ledger.**
- **Settings › Updates shows the changelog of the release you run on every install, offline too: one from pip, pipx or uv, the container image and the desktop app said "No changelog available." A source checkout still shows its own working copy.**
- **An automation's notices into a busy chat no longer push out a message you queued. Once 50 notices wait, the oldest one makes room, and the chat says which automation it came from; a message you or a person on a channel sent, the turn queued to run again and a helper's report are never dropped for one. When 200 messages wait, a new notice arrives as a notification instead.**
- **A failed or parked automation run's history keeps what its action printed: expanding the row shows its reason, then the action's output and error output, and Investigate is handed them, where both showed the reason again. That covers a failed command's whole error output, a browse run's account of its steps, and what a failed agent had written.**
- **Stopping an automation's agent, or a run budget or a fan-out stop ending it, no longer starts the automations chained after it, as a cancelled workflow run starts none. An agent that never ran starts none either, and work that finished or failed still does.**
- **A reasoning effort the model's app declares now reaches a model on the OpenAI wire whatever the model is called, and a declared max or xhigh level goes as itself rather than as high.**
- **An OpenAI-compatible provider's Base URL is read the same way by everything that uses it. Test connection and the model list read where chat goes, so a Base URL with a path and no version, such as `…/api`, no longer reads Connected while every chat on it fails, and when its server is under `/v1`, Test says to add it. Image generation, speech to text, text to speech and the capture proxy reach a bare-host Base URL under `/v1`, as chat does.**
- **Leaving plan mode, by Cancel or the task-mode pill, while the plan's own turn is running stops that turn first, so none of its tool calls runs in the mode the chat goes back to.**
- **Two chats whose names differ only in punctuation, such as `a:b` and `a?b` opened through the API, keep a transcript each. The second opened the first one's conversation as its own, and whichever saved last replaced the other's turns. A transcript records the chat it is now, and the chat list no longer shows a `personalclaw run` chat twice. Transcripts already kept stay where they are.**
- **The desktop app started at login on macOS opens no window, as Open at Login means: its menu-bar item or the Dock opens it.**
- **A workbook's next version keeps its formulas and formatting. When the agent changes a workbook artifact, each formula it sends back at its own cell stays a formula, and the cells it keeps keep their number formats, styles, column widths, merges and frozen header. A workbook holding what a version can't carry, such as a chart or conditional formatting, is refused, naming each, until you agree, and the reply names each formula a value replaced.**
- **After a crash, a kill or a power loss, the next start closes each automation run whose agent was working or waiting to start as interrupted, and puts it on the restart review on the Triggers page, as a stop or Restart does. Such a run no longer reads as launched for good.**
- **After an /undo, a regenerate or an edit-and-resend, what you say next is learned into memory. The chat's count of the messages memory has read now goes back to where the chat changed, so the edited message and each message after it are read once, and a pass that was running at the time no longer marks the new messages as read.**
- **Cancel or Approve of a plan that recorded no mode to go back to leaves the chat in Ask, where only read-only tools run, instead of Agent.**
- **Incident mode says what becomes of the work it stops, instead of saying nothing is lost: a recurring automation runs at its next time, a one-shot whose time passed waits to be run by hand, and a hook or event fire that comes while it is on is dropped and not run later. A hook's history row no longer says it will resume, and the Settings hint says the same.**
- **On macOS, a restart now stops the background agents the previous run left running, and its notice says which it stopped and which had already ended.**
- **A spreadsheet the agent makes from CSV text holds its plain numbers as numbers, so a column sums and sorts as one. A cell whose text would change its look as a number, such as 007, 1,234, $45.20 or a date, stays text, as the header row does.**
- **An automation run the day's spend ceiling refused as it ran is held, as one the ceiling holds before it runs is: its history row says the ceiling stopped it, and it no longer counts toward the automation pausing itself, which kept it paused after the ceiling reset. A run's own spend cap still counts, since it never resets.**
- **For apps, `personalclaw.sdk.channel.SubagentInfo` has `ended_by`: `"day_budget"` on a helper the day's spend ceiling ended by refusing one of its calls, and `""` on every other. A run's own spend cap leaves it `""`.**
- **The Run now card of an automation the chat made to run when you run it shows under the reply that points to it, not inside the folded steps, once per automation. Its words follow what the automation needs allowed now: once you allow it on the Triggers page it stops saying it can't run yet, and if it was deleted it says so and offers no Run now.**
- **A lifecycle hook runs in the working folder of the chat it fires for, and its payload's `cwd` says so, where it ran in the folder the gateway was started from. A helper's hook runs in the helper's folder, and a hook fired for no chat, tested from the Triggers page, or fired in a chat an app started, runs in the workspace. Its checks, such as a delete of the folder it runs in, judge that folder, and a chat folder that is gone refuses the hook rather than running it somewhere else.**
- **For apps, `personalclaw.sdk.action.ActionContext` has `cwd`: the folder the action runs in, which only its dispatch sets (a lifecycle hook's chat folder, or the workspace), and `""` from every other dispatch, whose command runs in the gateway's own folder as before.**
- **An MCP server's sign-in whose authorization server has forgotten PersonalClaw's registration registers again at the next Sign in instead of failing every time. A client ID you entered that it stops accepting is kept, and the next Sign in asks for a new one. A signed-out card offers Sign out too.**
- **The browser connector extension can pair from its own origin with a code from Settings › Devices, and attach, in the default sign-in mode. Its session reaches the connector's own routes and nothing else, and signing the device out forgets its origin.**
- **A file you attach in a chat reaches a tool that takes a file path. The agent is told where the file is saved, so a tool such as Design Critique can open your screenshot. The chat still shows the file by the name you attached it with.**
- **A chat read again while its answer streams (a reload, a reconnect, a rewind) keeps that answer's paragraph whole: a tool call, approval, question, segment break or thinking the chat already shows no longer splits it in two.**
- **A chat opened, or read again after its link came back, keeps what changed about it during the read: a queued message that started is gone from the queue, a new title stays, and a side-chat answer still being written shows what it has said so far and carries on.**
- **A turn someone else asked for, such as a colleague's message in a shared thread, reads none of your memory, nor does the work it starts. Its context carries none of your saved facts, lessons, standing instructions or earlier conversations, `memory_recall` and the other memory tools say who asked instead of answering, and your memory documents are withheld from its file tools. Your own message in the same thread reads it as before.**
- **An agent on an agent CLI reads the Inbox, so a Morning briefing on one says what is waiting. Its tool server offers `inbox_list`, in the built-in agent's words, and reads what the built-in agent would: its own chat's items and those about no chat, never another chat's.**
- **The gateway no longer stops answering for minutes after a write to a large knowledge library. Graph maintenance's dedup and grouping steps read both items' whole texts again for every pair they compared, in long stretches no other work could interrupt; they now read each item once, in short steps, and rest a moment between them, and a consolidation a workflow or the Knowledge panel starts no longer plans on the gateway's own event loop. A slow maintenance run logs each pass's time, and while one runs the running list shows Tidying the knowledge library, with the pass it is in.**
- **A chat a client names can't take a name another kind of session has, such as a loop's `loop-…` or a scheduled automation's `cron:…`: `POST /api/chat/sessions` refuses it with `chat_name_refused` and says why, and nothing is made or opened. A chat's own names and `personalclaw run --session` are taken as before.**
- **`POST /api/chat/sessions` takes an optional `title`, the chat's own title as a rename gives one, so auto-title leaves it alone. Until a chat has a title, its header names it by its first message instead of "Untitled chat".**
- **A file you drop into a workflow run reaches its steps. A workflow that declares `file_drop` took files on its run page and stored them, but no step was ever handed one. A step now reads them through `{{run.dropped}}`, each file screened for injection and fenced with its name, and a file named `manifest.json` no longer overwrites the drop's own list.**
- **A Code loop whose merge git refuses for anything but a conflict says what git said. Its question quotes git, and a lock file git names that was left behind is named, with when it was left. A failed merge, and a loop git step stopped for its time, are logged where the gateway's log keeps them, and the loop's status read takes no lock.**
- **A workflow's dollar and token caps now hold its steps that run on an agent CLI.**
- **A turn on Claude Code (or any agent CLI that says what its turn cost) now writes its Usage row and counts toward spend.**
- **The Usage page and the daily budget say which agent CLI turns they leave out.**
- **Deleting a chat asks whether the workflow runs it started stop with it: the dialog says how many are still going and offers to stop them too. Left unticked, they keep running, as they did before.**
- **Judge guidance you save on a project's run page now reaches that project's runs. Every stage's task and every judge's rubric opens with it, read as each step starts, as the panel always said. An agent can no longer write a project's instructions.**
- **A run's temporary folder no longer stays on disk for good.**
- **Accepting a workflow proposal in the Inbox starts its run. Every accept used to make a run that never started, and the row said only `WF_NO_SUPERVISOR`; a start the service refuses now says why in its own words.**
- **An A2A task starts its run. Every `POST /a2a/tasks` used to make a run that never started and answer that the workflow supervisor was unavailable.**
- **An A2A client's retry of a task returns the same task after a restart and however long after the first send, and the same key sent with another request is refused with 409 `idempotency_key_reused`. A retry the gateway had restarted since, or sent 15 minutes on, used to start a second run of the template, and two sends at once under one key started two.**
- **A payload the injection screen stopped no longer spends its automation's hourly cap (`rate_cap`, `max_runs_per_hour`, `max_actions_per_hour`); it did no work, and enough of them held the automation's real fires as running away.**

### Security

- **A chat's plan and its approval belong to that chat alone. Each chat's plan is kept in a file of its own, even when its name differs from another chat's only in punctuation, and a chat shows, approves and cancels only its own plan.**
- **A side chat's saved answer is masked as its live stream was.**
- **The gateway image runs its agent CLIs on Node 24.22.3, which carries Node's security fixes for HTTP/2 and TLS.**
- **Large merged ranges in a workbook are read within the cell cap.**
- **A long conversation that other people write in is condensed from your messages and the agent's only. Each message someone else sent follows the summary word for word, as theirs, so a summary never words their request as yours. A summary written before this is not read for a span that holds one.**
- **An agent's command that gives git an author or committer of its own, such as `git -c user.email=…`, `git commit --author`, `GIT_AUTHOR_EMAIL=…` or a change to git's settings, is asked about whatever the chat or its agent allows, and refused in an unattended run. And a helper's report names each commit it made whose author, committer or sign-off is anyone but who git commits as in its folder, so the chat that started it tells you instead of calling the commit signed.**
- **A turn someone other than you asked for, such as a colleague's message in a shared thread, reads nothing of your Inbox and no helper's report, as it reads none of your memory: a helper that worked for your own turn may hold what it read of your memory. It is told who asked, on the built-in agent, the tool route and an agent CLI alike.**
- **A colleague's turn in a shared thread is answered from the conversation as the channel showed it: what was said there and the replies the thread was shown, with a short note where a helper's report, a scheduled result, a reply the thread wasn't shown or anything else the channel never showed arrived. The owner's own turns there, as her model read them, and the calls they made are no longer part of it.**
- **The same holds when the chat runs on an agent CLI: a colleague's turn is sent to a CLI session of its own, handed the conversation as the channel showed it, instead of the session that holds the owner's turns. The owner's next turn goes back to her own session.**
- **A chat linked to a channel thread other people read no longer posts what you write on the dashboard there, nor its answer, nor any helper's report or scheduled result the chat receives. Only your own DM with PersonalClaw shows your dashboard messages, and the composer of a chat on a shared thread says that what you write there stays there.**
- **A chat you move from your DM with PersonalClaw into a shared thread, by linking it to a channel or handing it off there, shows a colleague's turn there nothing said or answered in your DM: only what that thread itself showed.**
- **A thread other people read is told only that a chat was compacted, linked or moved there: not the compaction's summary of the conversation, not the chat's title or last messages, and not a move of a turn the thread never saw. Your own DM with PersonalClaw is told as before.**
- **A helper's reply goes into a thread other people read only when the work was asked for in that thread. Work you started from the dashboard, or from anywhere else, is answered in your own DM with PersonalClaw, and stays in the dashboard when no channel reaches you. A chat moved after its helper started is judged by where the work was asked for.**
- **Deleting a workflow run, or its pruning by run retention, acts only on the folder this home made for it.**
- **A workflow's named workspace works in a folder of its own.**
- **Deleting a workflow run that worked in place, or its pruning by run retention, runs its teardown only in the tree its project binds in this home.**
- **A chat you delete stays deleted. A message waiting in its queue goes with it and never runs, and nothing that answers for it after the delete, such as the tags its title request brings, writes it back into Chat history.**
- **A chat you delete, or a Temporary chat that ends, leaves none of its words in your Inbox or notifications. Each approval it asked for stays in the Inbox as a short record of what was asked, when, and how it ended, and opens nothing. Its questions, notes and helpers' reports go, and so does every notification about it.**
- **Deleting a chat stops every helper it started, an earlier turn's too, and ends any helper still waiting for your Allow. Nothing they would still write is kept, and their reports start no turn and send no notification. Workflow runs the chat started go on.**

## [0.3.9] — 2026-11-16

A command prints only what it makes now, and a check exits 1 when it finds what it checks for, so read getting-started's Updating before you update a script that reads one. Five parts of the app are redesigned. Needs you is one list of what waits on your answer: each card leads with what it asks and answers it there, and its panel shows the proposal itself. Library is one page of everything you keep, with a preview beside it. The Projects page says what needs you and what is running in each project, and a project's page opens on a box to start a chat there. A plan step is approved only as you read it, and a change to it after you read it is put to you again. The agent orb shows each state in a form of its own, from a still ring when it is ready to the claw mark when a turn is done.

### ⚠️ Breaking changes — read before upgrading

- **A check exits 1 when it finds what it checks for, its report still on stdout: `status` when no gateway is running, `eval` when a scenario fails, `eval-gate` on a regression, and `security audit` and `memory audit` when the scan finds something or could not open memory to scan. `backup export` and `footprint --reclaim` exit 1 when another run holds the lock, said on stderr (`footprint --reclaim --json` still prints its document), and `project import` when it left something unchanged, as `restore` does. `learn add` no longer takes `--category`, which no lesson stored, and `learn list` shows no category.**
- **For apps, a lesson has no category: `POST /api/lessons` refuses one with a 400 that says so, `memory_remember` no longer takes one, and `GET /api/lessons` and `memory_list` show none, where every lesson read `knowledge`, and the Memory studio shows none. The Python client's `add_lesson` takes none and names its `scope` and `workspace`, and `list_lessons` and `list_subagents` return what the gateway lists, which they read as none. `MemoryService.write_lesson` takes no category, and every argument after the rule is named (`negative=`, `source=`), so a call that still passes a category raises `TypeError` (`slack-channel` builds one with `over_vector_store` and calls only `get_lessons`). A `MemoryWrite` hook, which fires for the lessons the after-turn review and consolidation write, is given `key=lesson`, where it was `preference` or the category consolidation's model chose (`tool`, `preference` or `knowledge`), so a Context matcher on `key=` no longer matches; one on `scope=` (`after_turn_review`, `facet_veto`, `consolidation`) tells them apart.**
- **`personalclaw token` prints one line, this computer's sign-in link: the `dashboard.url` link is `--remote`, and what it is and how long it lasts is `--explain`, on stderr. `pair`, `auth enroll`, `auth totp`, `inbound token create`, `inbound webhook create` and `spawn run --async` print only the code, link, token or id they make, so `| pbcopy` and `$(…)` get it alone. `config get KEY` writes `true`, `false` and `null` as JSON does and exits 1 for a credential key without `--reveal`. `auth totp` refuses to replace an enrolled 2FA secret without `--rotate`. The warnings an action prints are on stderr.**

### Fixed

- **A loop that stalled or is blocked, a folder waiting for your trust, an action held for your OK, a run waiting after you declined a step and an escalated run are listed in Needs you and counted by its badge, and answering a stalled loop from its card starts it again.**
- **`run` reads the gateway it starts to the end of its output, so a gateway that logs never stalls the run; `spawn run`'s wait ends, saying why, when the agent or the gateway is gone, asks again when a poll times out, and signs in again when its hour runs out; `status` reads a gateway too busy to give its stats in 3 s as running (`stats_unavailable` `timeout`), where it read as gone; `setup` names the port the gateway serves; `app new --list-types` counts the providers the installed apps register; `memory import` and `security deny-list` refuse a file that is not JSON with a sentence, exit 1.**
- **`retrieval-eval --card > card.json` is one document `--label` reads back, a folder memory with no records exports an empty document, and a refusing `update`, `restore`, `study --run` or `project import` prints nothing on stdout. `update --to` no longer pins a release it cannot install, `footprint --reclaim --json` always prints its document, and `snapshot --list` with no snapshots prints nothing. The dashboard finds marketplace skills again. `auth disable` no longer names a `--clear` that does not exist, and `cron pause` says why a job that is there was not paused. A sign-in sentence the dashboard shows another device, and `doctor`'s line for a phone at the tailnet address, name `personalclaw token --remote`, whose link that device can open.**
- **A chat starts helpers again once the helpers it had are stopped or have ended: after Stop fan-out or a stopped turn found them all waiting to start, after its last helper reached Max tokens / run, after five of its helpers failed in a row, or after a helper's start was denied or went unanswered. Until the gateway restarted, it refused every later helper with the old reason. A helper stopped while it runs, or ended at its time limit, now lets the next helper waiting to start begin at once; before, that helper waited for another one to end, and one asked for later could start first.**
- **A project's work board lists a loop once, no longer again as each of its steps.**
- **A workflow run's Max tokens / run and its failure breaker count every agent step of the run, one after another as well as side by side, until the run ends. A step that started after the one before it had ended began again at 0 tokens and 0 failures, so a run of steps in a row could spend Max tokens / run on each and fail five times per step. Once a run's steps are stopped (Stop fan-out, the ceiling or the breaker), its later steps are refused until the run ends.**
- **A gateway whose start-up fails starts no helper that was waiting for its slot while it closes, after its app processes have stopped.**
- **The gateway keeps answering while a code loop starts a stage's tasks: git checks the tree and cuts each task's worktree off the gateway's event loop, so a big repository no longer holds every request for seconds. A Stop, a Pause, a delete, or a task taken off the queue, cancelled or done meanwhile starts no worker for that task, and a stopped or deleted loop keeps no fresh checkout.**
- **What an agent makes in a project's chat now belongs to that project and shows on its page: the artifacts and documents an agent CLI saves, and the images and videos any agent makes. A save there is no longer refused because another project holds an artifact of that name.**
- **A folder in your artifacts with a name no artifact can have, or one that links out of the store, no longer makes every page that lists your artifacts fail: it is left out, and the rest are listed.**
- **The gateway keeps answering while a code loop lands a finished task and on every poll: git merges the task's work back, reads it for its owner's review and answers the poll's checks off the gateway's event loop. A loop stopped or paused meanwhile is asked nothing, a merge already under way is recorded, and a task taken off the queue meanwhile is not merged.**
- **Saving a fact again with the value it already has no longer hides the episodes that agree with it. Memory retires the episodes that mention a fact's old value only when the value changes, so a consolidation or an Add fact that restates a fact leaves them in recall.**
- **/compact no longer calls a conversation "already short enough" when its context is more than a quarter full. When compaction can fold nothing there, the chat says how full the context is and that it holds the session's opening and its latest messages, which compaction keeps word for word.**
- **The Tools page checks PersonalClaw's own tool server, `personalclaw-core`, from the gateway's own install. It started the first `personalclaw` in `~/.local/bin` or on PATH, so on a machine with another install, a gateway from a development clone, a wheel under test or the desktop app ran that install's server against its own home and listed that install's tools.**
- **The sidebar names a chat with no title by its first words with no Markdown mark left showing, in its row, its name and its tip, also when the cut falls inside bold text.**
- **Running a turn again asks first about a step that was still running when the turn ended, so a command a restart cut off is not run twice unasked.**
- **Auto-nudge stops by itself after 10 cycles unless you set Max cycles to 0, which the modal now says means no limit. Max cycles started at 0 with nothing saying so, so a nudge armed as the modal opened, or through `POST /api/autonudge` without `max_cycles`, ran an agent turn about every minute until you pressed Stop. The modal shows the limit beside the cycles fired, and says Stopped once a nudge has stopped.**
- **A Code loop whose workspace has no branch checked out (a detached HEAD) merges nothing and starts no task until you check one out, and says so. Its merge review, merge records and conflict question named `main` whatever the repository's branches were called, and an Unattended loop merged its tasks onto the detached HEAD and deleted their branches, which left the work on no branch once a branch was checked out. They now name a detached HEAD as one, with its commit.**
- **The gateway keeps answering while a code loop's stage gate reads what the stage changed: git reads it off the gateway's event loop, and a loop stopped, paused or deleted meanwhile is not judged.**
- **A code loop paused while its stage gate runs the stage's check, asks its judge or scores the stage's quality is no longer advanced over the Pause: the gate reads the loop again after each, so the stage stays where it was, and the stage worker's nudge and the loop's owner are left as the Pause left them.**
- **Accepting a proposed template saves it to Workflows, as the agent's save tool says.**
- **A workflow step that asks you to pick, to type an answer or to fill in a form is answered in Needs you as it asks, where it showed Approve and Deny and refused the answer: its choices on its card, a typed line in its reply field, its form in its panel, and a parked step woken. A step that asks for a pick and lists no choices takes your own words, on its run's page too, and an empty answer is refused.**
- **The Inbox's Proposals lens says beside each learning proposal's kind what its Accept does (saves the template, records that you agree), and offers no Approve on one that can't be accepted here. A refused Approve shows the gateway's sentence once, with no error's class name, and a learned template refused for a step holding something shaped like a credential says so, what to do, and that it still waits.**
- **A new chat scrolls on a phone: the last suggestions and the composer are in reach under the first-run small-model card, where the page cut them off at the fold.**
- **On a phone the Library's Power user view shows its tabs as a strip above the panel, which has the page's whole width: beside it, a 184 px column left each panel about 205 px and cut its headings and titles.**
- **Automations › Week names the automations it cannot plot in full by the names the list shows, no longer by their internal ids.**
- **Settings › Devices lists a sign-in link a browser opened as "Link opened in" that browser, with when, and that it still works as a token until it ends. It no longer reads as an unrecognised client among links no browser has opened.**
- **A missed-run card settles once its automation has run on schedule since the slots it missed and that run did its work: the history records the missed slots let go, as a Dismiss does. A card about a run a restart cut off still waits for you.**
- **Library settings' Being read row counts the items still being read or that couldn't be read, the ones its Show them lists, no longer the names the graph could not take without a model; those have a row of their own, with Set up a model. The Library settings tab and the Items count line count the same.**
- **A chat's cost after each answer, the Usage page and the first models list after a start no longer freeze the gateway. The usage totals, rollup and fold read every row the usage ledger keeps (up to 50,000) on the gateway's event loop, so every other request waited up to 0.9 s a call on a full ledger, and a chat asks for its total on every load and after every answer; the first models list imported the OpenAI SDK there to ask an image provider if it can make images, about a second. They run in a worker thread.**

### Security

- **A folder outside the workspace, the folders you allowed and a workflow run's own folder is refused for a subagent before anything reads it, with the one refusal every such folder gets.**
- **The credential mask covers a whole private key block, header to END line: RSA, DSA, EC, OpenSSH, PKCS#8, encrypted and OpenPGP keys, with their lines broken, escaped as JSON writes them, run onto one line, indented, marked as a diff, a quote or a `#` comment marks them, or written as string literals in code. A connection string's `Pwd=` or `PWD=` is masked as a password.**
- **A credential's value written in quotes is masked by its name, as one without quotes is: `"password": "…"` in JSON, a quoted value in YAML, `DB_PASSWORD="…"` in an env file, and a keyword argument or a JavaScript object's field, a line break after its `:` or `=` included, for `api_key`, `secret_key`, `access_token`, `refresh_token`, `client_secret`, `password`, `passwd` and `private_key`, and for the `SecretAccessKey` and `SessionToken` the AWS CLI writes. The mask replaces what the quotes hold, so the name and the quotes stay and a JSON document still parses, and a tool call's card masks such a value in the call's input as its preview does.**
- **A redaction warning names what kind of text it masked, and at most its length or a scheme or host the masked text keeps, never any of the value: a credential pattern's warning and a long URL query's warning held the first characters of what they matched.**
- **A path rule written with `~` or a `$VAR` names the paths its home or variable names: a trailing `/`, a doubled `/`, a `/./` or `/../` inside it, or text glued to it, and a path or a rule that starts with two or more slashes is read from `/`.**
- **The credential guard, the refusal of a change to what runs as you, and the question before a delete of your home folder, the filesystem root or the working folder compare a path in one Unicode form, so each is caught whether a letter in its path is written composed or decomposed.**
- **The credential mask reads an AWS secret key's or session token's name in any case, the session token's older `AWS_SECURITY_TOKEN` included, and an access key id's before a value without quotes, so `AWS_SECRET_ACCESS_KEY=…` as an env file, `printenv` or the AWS CLI's env export writes it is masked as `aws_secret_access_key = …` is, with or without quotes. After an AWS name, a value that starts with `$` and names where a secret is kept, such as a CI workflow's `${{ secrets.X }}`, a shell's `$(…)`, `$VAR` or an empty default, stays as it is, while `$'…'` and a literal default are masked, and an empty value never takes the next line's key as its value.**
- **A credential set with `:=`, as Go and Make write it, or with Make's `::=`, `?=` or `+=`, is masked by its name, and so is a quoted value after a map's `=>`, as PHP, Perl and Ruby write it, under every name.**
- **A plan step is approved only as it was shown: a change to a step after you read it, or after you approved it, is put to you again before anything builds or runs it, and so is a plan a step you approved is gone from. A deleted chat's plan goes with it.**
- **An app you installed reads only the learning and skill proposals from conversations it started, and reads a proposal, a waiting item and a run's open asks masked as their own views show them, never with the token that answers a gate. A notification carries its row's ids, not the row's card or token; deleting a chat withdraws the proposals still waiting that were learned from it; and the second-opinion check reads a row's words masked and fenced.**
- **A Library item's file is sent as a download unless it is a type that is shown inline (an image, audio, video or a PDF), and never runs script, even opened in a tab of its own.**
- **A loop's own records are PersonalClaw's, not an agent's. An agent's change to a loop's brief, run state, steers and their history, ledger, merges or plan is refused whatever the chat or the loop allows, and your steer reaches its worker in the cycle's own message, sent again until that worker's next finding, rather than through a file the worker deletes.**
- **A program an agent starts can no longer read the key that signs the security log, or change the log or its archive, at any sandbox level, in the home in use and in the default one, so the log's check no longer passes a row such a program wrote. The tool server an agent CLI runs hands its rows to the gateway to sign, marked as reported by it, and leaves them for the gateway's next start when no gateway answers.**

### Added

- **`personalclaw token --bearer` and `--json`, and `--json` on `status`, `cron list`, `cron add`, `spawn list`, `skills list`, `skills search`, `incident status`, `memory partitions`, `auth status`, `snapshot`, `auth totp`, `inbound token create` and `inbound webhook create`: one document, every key always there, `null` for what the command could not learn.**
- **For apps, `personalclaw.sdk.channel.SubagentManager` has `end_run_fanout(key)`: a workflow run's fan-out key (`workflow:<run_id>`) ends with the run, and what its agent steps shared (the breaker's count, a stop and the run's token total) ends once nothing of the run runs or waits.**
- **For apps, `personalclaw.sdk.channel.SubagentManager` has `stop_starting()`: the manager starts no helper from then on, and one still waiting for a slot stays recorded for the next start. `cancel_all` begins with it.**
- **The gateway lists your whole library in one read, `GET /api/library`: notes, files, links, artifacts, report write-ups and what each intent found, one row per thing, with a true total and the name of any store it couldn't read. A note or an artifact can move into a project, which takes it out of the one it was in, or leave its project. A note or a decision saved in a project's chat is filed under that project. An intent can write a report on a schedule, and its check of what you already saved can run in the background, with its progress and a way to stop it. The run that answers when it is done still works. A feed can be removed or checked at once. You can record which of two items that disagree to go by, and both are kept. Renaming or merging a tag keeps the reports that read it on the same items, and a report whose tags were all deleted stops running on its schedule and says why.**
- **A link can open a new chat, or one you were in, with items from your library attached, and nothing is sent until you send it. ⌘K's Library group finds your notes, files, pages and documents, and what your intents found, in one search. A report's Inbox note and its notification open its write-up.**
- **Library is one page of everything you keep: what you saved and what the agent made in one list, with a preview beside it, a Filter, a List or Grid, and Use in chat, Open, Pin and More on every item. What your intents find and the reports they write sit with everything else, and setting up feeds, intents and reports is part of the page, in the pane beside the list. Old Knowledge, Artifacts, Sources and Reports links open the same things in the library.**
- **Library's Power user view, a switch in its header, adds the graph, your tags, every conflict, the decision journal and the library's own settings, and opens on the graph. It is remembered on every device, and turning it off hides no control.**

### Changed

- **The Nix flake installs 0.3.8.**
- **Needs you's cards and a project's Running now say which project each piece of work is in, and a running card says what kind of work it is. A code session that made its own project is listed under it and reads its brief.**
- **The agent orb shows each state in a form of its own: ready holds still, thinking swells, working turns two rings, waiting on you locks into a clasp, and done closes into the claw mark, with one bloom when the turn completed; a finished turn's line now shows it before it goes. A row's state in the sidebar, a project's chats and Home's agents is the orb's still mark.**
- **Pages that list or search your artifacts answer faster when you have many: the Library's Artifacts tab and its search, Home's Pinned artifacts, the chat's artifact picker, and a project's or a loop's page.**
- **The Projects page is one list. Each project says what needs you, what is running and when it last moved, with those rows under it, and opens in one click.**
- **Approving a plan step names the step as you read it, in `If-Match` (its `review_revision` in the plan's read), as editing one names its draft. An approval without one is refused `428 revision_required`, and one of a step that changed since its read `409 stale_write`. Needs you's plan rows carry it in their answer's `headers`, so an answer sent as given approves the step as read.**
- **Needs you is one list of what waits on your answer, across the whole width beside the sidebar and in columns when nothing is open, with proposals and notes after the asks that stop work. What runs, what finished and your chats moved to Home and the sidebar, where they already showed, and Home shows its pinned tiles again, in the section for what you keep on Home. The YOLO chip in every page's corner says what YOLO covers, and the badge counts what waits on your answer.**
- **A project's page starts with a box to start a chat in it, then what needs you, what is running, what comes next, its tasks and the rest, with its brief, its instructions, its folder and what a new chat there is told beside it.**
- **The desktop buddy draws the same claw ring, its poses in strokes: done is its open ring with a check, and the closed mark stays the chat's.**
- **A project's page shows what its work made, as the library's cards under its tasks, and what its agents know, in About, with Add to write a note, add a link, record audio or upload files into the project. Each opens its preview beside the work.**
- **Needs you's cards lead with what they ask: what a template does and its steps, what went wrong in a run, the change to a skill, with the kind as a small tag and the time left to answer. Every card that holds a decision has its own answer, asking once more where its panel does, so you open the panel only for a question with several parts or choices, or a form.**
- **Needs you's panel shows the proposal itself, as its producer wrote it: a template's steps, a run's failure and its error, a skill's change as the block it appends, why it was proposed and where it came from, with what Accept does at its foot, and Next ask once it is decided. A question with several parts, a run's form and a loop's work waiting to merge or in conflict are shown and answered there too. Learning opens the proposal a link names.**

## [0.3.8] — 2026-11-11

A workflow reads its secrets from Settings → Secrets alone now, so save any secret that only the gateway's starting environment held in Settings → Secrets before you update, then take it out of that environment. Chat preferences, the gear on the chat box, holds a chat's explanations, reply style and Optimize; how replies explain things is a setting in Agent defaults that reaches every chat, asked once in a small window; and the sidebar's chat history is one list, with a search and a Sort and filter menu. Home's Overview shows your agents and what they did today, and tasks, Home and notifications render what agents wrote. The desktop app updates an older gateway it found and uses one only at its own version or newer, its sidebar paints the web UI's colours, and a theme switch reaches the whole window at once. Hands-free voice explains itself, sends only when a confirmation phrase ends what you said, and keeps what you typed. Stopping a workflow run ends the agents and runs its steps started, and skipping a step inside a loop skips it in every cycle. The web image runs nginx 1.31.8, and the gateway image's agent CLIs run on Node 24.22.2.

### ⚠️ Breaking changes — read before upgrading

- **A workflow's `{{secret:NAME}}` reads only Settings → Secrets, never the gateway's starting environment: a container's `env_file` or `environment:`, a service unit, the shell or app that starts it, or a `.env` in the folder it starts in. A workflow that references or declares a secret set only there is refused at run start, or the step that uses it fails. Save it in Settings → Secrets (in a container, `personalclaw setup --credential NAME`), then take it out of that environment, so every reader uses one copy. A model provider's key and an automation's own action read the environment as before.**

### Security

- **A workflow step whose provider an input or another step chooses is handed `{{secret:NAME}}` references as a step that names its provider is: an agent step (Run Prompt, Invoke Agent) and an app's model turn keep each reference as its name, and Run workflow hands the run it starts the reference. A step whose provider resolves to none fails without reading its secrets, and a step whose provider hands its config to a model or to a run it starts is refused when a secret's value was filled into it.**
- **The text a model reads keeps each `{{secret:NAME}}` as the reference wherever a workflow or an automation hands it one: a judge gate's prompt and evidence, a Browse step's or automation's goal, the triage digest's rules and a knowledge retrieval's query, as an agent step's task already does. A judge or a browse goal handed a value is refused before its model is asked, and a prompt sent through the model-call guard is masked of each secret value the step or automation sending it was handed, as written or encoded. A Browse start page is still filled, to be opened; while its step holds a secret's value, its vision grounding is off. A start page that names a secret in its scheme, host or port, pipes one, or would open another site is refused at save as written, and at dispatch and at each fire as filled, a run input's included, and so is a step's argument named by a binding.**
- **While a Browse step holds a stored secret's value, what it shows the model and writes to the security log names only the sites it was set to reach: its start page's and each host its egress allow-list names exactly (not a subdomain of one). Every other address, host, port and scheme is withheld, and a refusal is said in fixed words: to see which host a refusal was about, run the step once without its secret.**
- **An approval's choices and fields keep no secret's value, on the run's record or in what its status shows a model, as its question already did, and an approval, event or judge gate whose field names a secret in its name or type, or that pipes one in what it shows, is refused.**
- **A workflow reads its secrets from Settings → Secrets alone, never from the gateway's own environment. A `{{secret:NAME}}` whose name only that environment holds (the shell or app that launched the gateway, a container's `env_file`) is a secret that is not set: run start says so, and so does the step, and an automation, a hook or a step that would start a run handed it is refused before the run starts. A name both hold is read from Settings → Secrets.**
- **The first sign-in password a container sets with `PERSONALCLAW_LOGIN_PASSWORD` is taken out of the gateway's environment once it has been read, and out of the one its Restart or an applied update starts it with, so nothing the gateway starts inherits it.**
- **The command line and the gateway's log show each character a terminal would act on as a visible escape, whatever wrote the text, and a folder's `.env` names are checked before they're used.**
- **The gateway image's agent CLIs install fast-uri 3.1.9, which fixes URI scheme spoofing through a percent-encoded scheme and host confusion through an unchecked WHATWG host (GHSA-w74x-v6f9-j3xg, GHSA-wjr9-j795-jxcr, moderate), and two low-severity flaws in how it resolves and normalizes references (GHSA-333x-w4r6-6crp, GHSA-xhq7-xmqj-769h).**
- **The web image, the container install's HTTPS front, runs nginx 1.31.8, where it shipped 1.27.5, a line nginx stopped fixing in April 2025, and the gateway image runs its agent CLIs on Node 24.22.2, which carries 24.22.1's security fixes.**

### Added

- **Chat preferences, the gear on the chat box, holds this chat's explanations, its reply style and Optimize. A choice there applies to this chat only, the gear shows a dot while the chat has one, and /preferences opens it; ⌘↵ and /optimize still optimize.**

### Changed

- **"How should I explain things?" is a setting now, in Settings → Agent → Agent defaults → Explanations, and it reaches every chat, temporary and folder chats included. An answer you gave the old card moves there.**
- **The Nix flake installs 0.3.7.**
- **Home's Overview shows your agents, not their tasks. Its Tasks band is gone, since tasks are what agents keep their goals in, and they stay on their own page, All tasks, and in each project. The Overview's bands run Your agents today, Pinned artifacts, Discover, then Recent activity.**
- **The desktop app checks for its own update as soon as it finds its gateway on a newer version, and uses a gateway it found only at its own version or newer.**
- **The desktop app's sidebar paints the web UI's own colours in light and in dark instead of the system's translucent material, so the square box behind New chat and the search is gone and its text keeps its contrast. Reduce transparency no longer changes it.**
- **The page's theme colour follows your theme, so a browser that tints its title bar by it, and the dashboard installed as a web app, follow it too, and a stored light theme opens light from the first frame.**
- **The desktop app can update an older gateway it found, from the Gateways window, and then use it.**
- **Hands-free voice explains itself: its button beside the microphone has a waveform icon and says what it does when you point at it or tab to it, and while it listens the chat names the phrase that sends and the one that clears.**
- **Apps can't change the update settings, as they can't start an update. `updates.channel`, `updates.pin`, `updates.auto`, `updates.check_enabled` and `updates.last_version` are yours alone to change, with nothing new to confirm, and an app that lists one in `permissions.config` fails its next validation, and gets 403 for it until then.**
- **The sidebar's chat history is one list, with a search, a small Sort and filter menu and Open Chat history beside New chat. The menu starts at Recent activity and Active, sorts by Date created or Title, shows Archived or All, and narrows the list to a kind, or to one or more folders or tags. The new chat's Chat history panel shows the same list without New chat, so it now lists goal loops, code sessions and channel chats too, and its rows no longer show a time, and its expand control opens the Chat history page; View all chats is gone.**
- **"How should I explain things?" is asked once, in a small window on your first new chat after setup, instead of a card under every new chat. Pick an answer or keep the default; it does not come back.**

### Fixed

- **Home's "Your agents today" draws a schedule that runs more often than hourly as one strip, with its name once and how often it runs, and its line names each schedule once. It drew a mark and a name for each of up to 200 runs, which read as a row of broken glyphs, and a schedule that runs every minute seemed to stop after its 200th run.**
- **A description drawn in a row, on the Store card, in the Tools list, in a tool's parameters and in an app's setting hints, no longer draws a task-list checkbox or a footnote block inside the row, and shows an image as its alt text (it showed nothing, and still loads nothing). The Inbox's and the session map's previews keep a code span's underscores ("`__init__.py`" read "init.py") and no longer leave a stray ")" after a link whose address holds parentheses, such as a wiki page named Foo_(bar), and they drop the marks of an entity, an escape, an autolink, a formatting tag, a strikethrough and inline math. A prompt's Template Raw/Rendered switch matches the app's other buttons.**
- **A task shows what its agent wrote, rendered: its title in the list, the cards, the board, the graph, its panel, the pickers, a project's work board and both cockpits, its steps and exit criteria, the prerequisites it waits on, its notes (with their line breaks), its instructions (rendered, with Raw to see the source) and the code cockpit's description. Each tooltip and name built from a title is the same line as plain text.**
- **Home renders what agents and people wrote: an ask's title, a gate's prompt (without its widget), a question card's questions, a running or finished row's name and line, the line of each row in Your agents today (its ask, its work, or why it failed), a chat's title and last words, the conversation an ask came from, and Recent activity's reasons. A pinned markdown artifact renders as markdown. An approval's title, a tool's name, stays text.**
- **A notification's title and first line render in the Notifications list, the bell and the note's toast, the Inbox row renders the start of its message inline, and a thread's context, a proposal's title and text preview, and a triage digest's titles and reasons render. The system banner on the desktop app carries plain text with no marks. The app's own toasts stay text.**
- **A document's or an SVG's preview keeps no `class` attribute from its markup, and a document's HTML export and copied HTML keep none either.**
- **The status answer's summary line (`stats_summary` in `/api/status`) gives the gateway's uptime, the one its `uptime` field gives. It counted from the first time the gateway read or recorded a stat, not from its start, and on macOS not while the machine slept, so it could say 5h 37m beside a 35h 51m uptime. `slack-channel`'s `/status` reply, which has no gateway uptime to give, now says "counted for" that window instead of calling it the uptime.**
- **The desktop bridges are read only as the window's own properties.**
- **A document's or an SVG's preview and a diagram's labels keep no `aria-modal` attribute from their markup, nor do a document's HTML export and copied HTML.**
- **On a phone, a settings row stacks: its label and hint go above its control, so both read whole, and its pills wrap inside the screen. A row kept its two columns, so its label was cut short ("Reply style" read "Rep sty."), its hint wrapped a word to a line, and a wider set of pills ran past the screen.**
- **In the desktop app a switch between light and dark, from the Theme button, Settings → Appearance, or macOS while the theme is System, changes the sidebar, the strip above it and the window at once, with no need to leave the app and come back. With the theme on System the app follows macOS again, and the app opens in the theme you last used, from its second launch on this version.**
- **Stopping or deleting a workflow run ends the agents and the runs its steps launched (an Invoke Agent or Run Prompt step's agent and what it started, a subworkflow's run, and a Run workflow step's run, queued or running), each saying why, and a run that fails, escalates or is declined ends the subworkflow runs it was still waiting on.**
- **A workflow run's review list marks each finding its verify panel refuted, with the verifier's reason.**
- **A workflow step's done-criterion check runs in the run's own folder, and a file check outside that folder, or a run with no folder of its own, reports the check as not run.**
- **A verifiable goal loop's completion judge answers for each sub-goal, and the loop's record and its next cycle name the sub-goals not met yet.**
- **A code block offers Run in a chat's replies only. Anywhere else, a message in the Inbox and its thread, a notification, a tool's result, a scheduled run's result in its chat (after Regenerate too), a heartbeat's result in a chat, the list of saved prompts, a knowledge item, a skill or an app's text included, it offers Copy, and a scheduled run's result, a heartbeat's result and the list of saved prompts are drawn as what they are, not as the agent's reply.**
- **Math in a quoted message stays inside its quote box, and math in any message stays inside that message's box. A displayed formula wider than its column scrolls inside its own box, where it ran past the column before, and is a tab stop named Formula.**
- **Hands-free voice sends only when a confirmation phrase ends what you said and clears only when a discard phrase does, so "cancel my 3pm meeting" no longer throws your words away. It hears you between pieces, keeps what you typed, and turns off when the microphone is blocked, speech-to-text cannot run, or you press Listening.**
- **A dictation is set apart by a space from the text before and after it, instead of running into it.**
- **Skipping a step or a group of steps inside a loop or foreach skips it in every cycle and item that has not run it yet and lets the steps already under way finish, and a skip that reaches no step is refused, saying why.**
- **In the sidebar and the Chat history panel, the search field, the Sort and filter button, the open chat's row and the sidebar's lit page have a visible edge, at 3:1 or better.**

## [0.3.7] — 2026-11-07

A browser's sign-in needs more than its cookie now, so every browser and paired device signs in once after this update, and the desktop app needs 0.3.7 or newer to open this gateway. A widget's action waits for you to send it, a project's secret file opens only for a chat you allow, computer use refuses a click that moves the real pointer until it can be held to the app it names, and an image from another site loads only when you press Load. The desktop app starts its own gateway when it opens, can use the one already serving its home, and updates itself when you press for it, and a gateway refuses a home a newer PersonalClaw has used. Home's Overview shows your agents' day, its Desktop and Browse live views show only while an agent drives this computer or a browse runs, and a page's controls sit in its header, in one order. Stop stops only the turn you pressed it for, renaming or pinning a chat no longer rewrites its transcript, a gateway on Linux no longer stops answering when the loop list and a background read meet, an MCP server's paged tool list is read to its end, and quiet hours keep the configured timezone.

### ⚠️ Breaking changes — read before upgrading

- **Every browser and every paired phone or device signs in again once after this update: open a new link with `personalclaw token`, pair your phones again, and turn their notifications back on. A token anything but a script used, such as one sent by a client with no User-Agent, is signed out too: get a new one with `personalclaw token`. Reload the browse connector, then pair it again from Settings → Devices & Access → Devices in that browser, before any other sign-in there. The desktop app needs 0.3.7 or newer to open a gateway at this version: an older app's window says so and names the releases page.**

### Security

- **A browser's sign-in needs more than its cookie. Browsers send the gateway's session cookie to every server on the same computer, whatever its port, so a program serving on another port could act as you with it. Each sign-in a browser makes now comes with a value only the dashboard's own page keeps and sends with every request, and the cookie without it is refused.**
- **A widget's action waits for you to send it. In a chat it fills the composer for your Send when you clicked, tapped or tabbed into that widget, held a moment so a reflexive key or press does not send it; from any other widget, or while you are using the composer, it waits as a suggestion you can add after your own words, which stay yours. The page judges as best it can whether you gave the widget its focus, and a misjudgement changes only whether the message is put in the composer or offered. On a dashboard tile or an artifact preview the dashboard asks first, naming the widget and showing the exact message, with focus on Don't send, and it answers only a press made after a quiet moment, so typing, a held key or clicks that run on into it never say yes. Nothing a widget does sends anything. An action from a widget that doesn't hold focus, or with no click or key in the page a moment before, is dropped, a widget you turn down stays quiet while its chat is open, or elsewhere while it is shown, and a widget's annotation counts only while you are marking elements.**
- **A message that came from a widget, whether you pressed a control it drew or sent what it put in your composer, grants none of its links as yours, and neither does sending it while a turn runs, sending it again with Edit and resend or Rewind, or any of that in a branch of the chat: the agent's web fetch does not open them on your say-so.**
- **Computer use refuses the click method that moves the real pointer until it can be held to the named application. A refused click is audited with its method and the point it was aimed at, as an allowed one is; an element press and a click at a point in the named application work as before.**
- **A computer-use call runs only the driver operation its tool names, and hands the driver only the arguments that tool declares.**
- **The desktop app's windows send their sign-in to the gateway the app uses and nowhere else, and not at all while that gateway is away. They come back by themselves after the gateway restarts in place and after the app's own update; a gateway this app didn't start that is stopped and started again still reads as gone, and is used again from the This computer row, which also says when a gateway signed the app out, with Sign In Again.**
- **An image from another site in what the dashboard shows loads only when you press Load. Text the dashboard did not write (a reply, a tool's result, a message, a knowledge item, a document) can name an image on another site, and the page used to load it as soon as the text was shown, outside your network settings. Such an image is now a placeholder that names its site; Load fetches it through the gateway, under your network settings. Images from the artifact library load as before.**

### Added

- **A project's secret file opens for a chat you allow. When the agent's `read_file` meets a project's `.env`, `secrets.json` or another secret file by its name, the chat asks you, and `write_file` and `edit_file` ask the same to change one. The card has two answers, Allow for this session and Deny: an Allow opens that file for that operation in that chat until the chat is deleted or PersonalClaw restarts, and its values still reach the agent masked. Trust, YOLO, an approval mode, a saved grant and a hook's pattern never answer it, a channel gets the link rather than a prompt, and an unattended turn or an app's conversation gets the refusal it got before. PersonalClaw's own credential store, a sign-in file in your home and the files in a credential folder are never offered, a search and a listing still leave secret files out, and the shell still refuses them. The security log records each Allow and each read or change it lets through, with the file's path and never what it holds.**
- **For apps, the permission event has a new field: `personalclaw.sdk.channel.LLMEvent` carries `secret_file`, which is `""` on every event but the ask to open a project secret file, where it says `"read"` or `"write"`. Only your own chats on the dashboard make that ask, so a channel app's own conversations see `""`; nothing an app sends or answers changes.**
- **For apps, `personalclaw.sdk.channel.ConversationLog.update_metadata` takes `drop`, the chat-level fields to remove from a chat's record in the same write. It refuses to set or remove the record's own fields, or to remove the memory mode.**
- **The desktop app can use the gateway already serving its home, one started in a terminal or as a service, where its own start was refused and left it with no gateway. It finds that gateway the way `personalclaw token` does and offers it; once you choose it, or every time after you tick Use it automatically next time, it signs in with the home's local secret for 30 days, follows it through a restart, and marks it "already running" in the Gateways window. Quitting the app signs it out and leaves that gateway running, and when its sign-in ends the window says to quit PersonalClaw and open it again.**
- **A gateway refuses a home a newer PersonalClaw has used, since an older version could lose what the newer one saved. Its start ends before it writes anything into the home, with exit status 4 and a sentence naming both versions and how to update or roll back on purpose. The home keeps the newest version that has served it (`gateway.version.json`), which a snapshot and a replace restore carry and a sync never does. A rollback is said to be meant once, with `PERSONALCLAW_ROLL_BACK_FROM` naming that version: Settings → Updates' Roll back says it for the restart it makes, `personalclaw update` says how when it installs an older release, and `personalclaw restart` applies it itself for a home a service serves. The Linux service's unit no longer restarts a start its home refused (exit 3 or 4); an installed unit picks that up when the service is installed again (`personalclaw service install`).**
- **The desktop app's own gateway, refused a home a newer PersonalClaw used, says so on the Gateways window's This computer row, naming that version, and offers the releases page instead of a start, which would be refused again. The app never passes a rollback on to its own gateway.**
- **`GET /api/agents/day` answers what each agent did in a window of time, a day at most: its model calls in one session, merged across the short gaps its tools ran in, and the end of its latest work earlier that day. It reads the usage ledger off the event loop and answers names and times, never what was said, and its newest 500 blocks at most, saying how many it left out. It is yours alone: no app reaches it. `GET /api/spawn` now says when a finished helper ended.**
- **The desktop app updates itself when you press for it. It looks for a new release a minute after it starts and then once a day, on the home's release line (and its version pin while the app runs its own gateway), and says what it found in Settings › Updates › This app and in a row of the System status card; PersonalClaw › Check for Updates… looks now. Update downloads that release's copy for this computer in the background, into a private folder, and checks it against the size and digest the release publishes and, on macOS, the app's bundle id, version, seal and architecture; then the app says Restart to Finish the Update. Only that press, once confirmed, puts the new copy beside the app, and it takes the app's place after the app has quit and stopped its gateway, keeping the old copy until the new one is up. A copy it can't replace, and every failure, is pointed at the releases page; nothing downloads without the first press, and nothing in Applications changes without the second.**
- **For apps, the page SDK's API client has `mediaUrl(path)` and `bindMedia(element, path)`, for an `<audio>`, `<video>` or `<img>` that loads a gateway route the app declares in `permissions.api`. `mediaUrl` answers the URL to give it once, and `bindMedia` keeps the element on it, signing it again before the signature ends and once when it fails, from the same place and at the same speed. Each signs the path where the dashboard's sign-in needs more than its cookie to load it, and leaves it as it is everywhere else, so an app that uses them keeps working either way.**

### Changed

- **A link opened in a browser signs it in with a sign-in of its own that lasts what is left of the link: a startup link signs one browser in and ends, and a `personalclaw token` link stays a token beside it in Settings → Devices & Access → Devices. Signing out ends the sign-in that sent it, whichever way it came.**
- **The compose web front at `https://127.0.0.1:3443` passes every page to the gateway, so you can sign in there: open the `personalclaw token` link with `https://127.0.0.1:3443` in place of `http://127.0.0.1:10000`. The two addresses share one sign-in cookie, so signing in at one signs the other out.**
- **Stop stops only the turn you pressed it for, and a turn can be read by its message id. A Stop that reaches the gateway after its turn ended no longer stops the next one or empties its queue: it changes nothing, and the page says nothing failed. A soft Stop's answer names the queued messages it removed unsent, and sending one of them again runs nothing. A script, a channel or the page reads how one turn went at `GET /api/chat/sessions/{session}/turns/{message_id}`: queued, running with its run state, or settled with how it ended and its answer. An app reads only the turns of conversations it started.**
- **Renaming, pinning, archiving or tagging a chat no longer rewrites its whole transcript: each chat's settings are kept beside it, in `sessions/<chat>.chat.json`, made from the transcript's first line the first time the gateway starts. The first line stays, so a home that goes back to 0.3.6 or an earlier version still reads every chat: a save writes it as the chat's settings say, and so does a clean stop for every chat changed since. After a crash, a chat renamed since its last message shows its old title under 0.3.6, and one whose memory mode changed since its last save has its old mode there. A chat whose settings file cannot be read opens read-only, and the Doctor names any chat whose settings could not be made. Take a `personalclaw snapshot` before upgrading.**
- **Desktop capabilities attach only to a gateway proven to serve this app's home: the one the app started, or the one serving its home that proved it holds the home's local secret.**
- **Home's Overview shows your agents' day where the Agent world's orbit was: a row for each agent on the four hours before now and the four after, three each on a phone. A row says what the agent did, what it is doing, what it asks you, with a link to answer it in Attention, what failed today and what the schedule runs next (on a row that says no agent is named for it), each with its state in words beside its mark, and it counts what waits on you as Attention does. The rows that wait on you and the rows that failed come first, on their state's colour under a count of them: an ask says how long ago it was asked, a failure says when, and "Answer in Attention" is a link drawn as a button. It reads again when work changes, at most once every 30 seconds. A loop with only a cycle budget says the cycle it runs to and never a time, and nothing on the band moves.**
- **The Nix flake installs 0.3.6. It had stayed on 0.2.7, so a Nix install missed the seven releases since, 0.3.0 to 0.3.6, with every fix in them.**
- **Home's View switch reads Overview, then Attention. Each address still opens on its own view: Home on Overview, Mission Control on Attention.**
- **Home's Desktop live view shows only while an agent drives this computer, and draws the window it walked and its cursor together. The gateway says when the desktop is in use, an action or a walked window within the last 30 seconds (`live` on `GET /api/computer-use/live-view`), and tells open pages when a drive starts. The band's two switches are gone with the preference they kept, and whether desktop control is armed, with the apps it may drive, is in Settings › Security › Desktop control.**
- **Home's Browse live view shows only while a browse runs, and shows its steps alone. `GET /api/browse/status` says when a browse took a step within the last 30 seconds (`live`). The switch that stops all unattended browsing, and the sites whose saved sign-in expired, are in Settings › Security › Guardrails › Unattended browsing, where letting browsing run again is asked first. A browser grant is answered in Attention, and its card there names the sites the task asks for.**
- **Recent activity says "Nothing ran recently." when every recent fire was held, with no caveat and no fold of the held fires: they stay listed in Automations' history.**
- **A chat's title in the sidebar starts at the sidebar's own left edge, as New chat and the group headers do, with no indent before it, so the narrow sidebar shows more of each title. Its search field reads "Search" whole at the sidebar's narrowest: an empty search field keeps no room at its end for the clear button it does not show.**
- **Switching an automation back on after a time it would have run passed while it was off waits for its next time, where that time ran late or went to the missed-run review as if PersonalClaw had been paused or asleep. A one-time automation whose time passed while it was off is not switched on with nothing to run: Resume asks for a new time.**
- **An app page's call fails when its app token can't be minted, instead of going out on your sign-in alone with your whole reach, and its event socket waits for a token too. Every request the dashboard makes to its gateway now goes through one place, ready for a sign-in that needs more than the cookie: its event streams, sockets, uploads and the media, documents and downloads the browser loads itself.**
- **A page's controls are in its header, in one order: the search, the filter, the view switch, the other actions, the … and the primary action last. The filter holds every other choice (scope, status, kind, sort) and says what the list shows ("Show: Open"). The bars and rows of chips under the headers moved up, Knowledge's library filters and shelves, Chat history's tags, the Store's categories and sources, Memory's views and Settings' search among them. Where the row is tight it gives up labels before the title, keeps the primary action and the filter in sight, and folds the rest into its …, where a row that cannot act right now stays and leaves the menu open, saying why when its control gives a reason.**

### Fixed

- **The desktop app starts its own gateway when it opens, and opens no other window when that works. When it has no gateway, because its own did not start or the one it used stopped, the main window says it is not connected and a small Choose a Gateway window says why and offers the gateway already serving the home (when one proves it does), Add a Gateway…, or Try Again. The dialog it showed instead held the app, with the Gateways window behind it and out of reach.**
- **On Linux, the Docker image included, the gateway could stop answering for good when the loop list opened the workflow store while a background read closed it: from then on it took every request and answered none. It now uses Python's own SQLite wherever that has full-text search and JSON, which every build of PersonalClaw's does, and the loop list reads its stores without holding up the gateway's other requests.**
- **On the desktop app and in a container, the System status card's update button reads Update, with no restart to confirm, and it and Home's Update available say how the install updates, in the card and in a dialog, with a link to the releases page on the desktop app. Pressing them did nothing there before. On a checkout or a wheel install the confirm says what the update will do, and the update runs as before.**
- **The agent's automation history reads an automation's recorded runs, the rows the Triggers page's History lists, newest first. It answered that every automation had no recorded runs yet, so an agent asked whether one had run said the tool and the page disagreed.**
- **Quiet hours keep the configured timezone, the one the timed automations run in, and Settings › Notifications names it beside the window. They were read on the gateway process's own clock, so on a gateway whose clock is in another zone (a container on UTC) notices were held through the evening and interrupted again in the night. If you entered your window in the gateway's clock, as Settings asked ("server time"), check it now: it reads in the configured timezone. The buddy says when quiet hours next begin or end in that zone too.**
- **One damaged web-watch file stops only its own watch. A file that could not be read, or held a field of the wrong type, stopped every watch after it in the list, and the watches before it lost their new items' fires. Now its watch says on the Automations page that its record could not be read, keeps a copy of the file beside it where the file can be opened, and starts over with a fresh record; every other watch polls and fires as before. A record that can be neither read nor written over is said once per reason, on the page too: its watch checks nothing until a fresh record can be saved, and tries again after a minute, then less often, up to every half hour.**
- **Follow-up suggestions stop asking a failing model again on every page read. While the model that writes them was down, Home and a new chat asked it about 89 times a second, each a warning line in the gateway log. A refresh that failed now waits a minute, doubling while it keeps failing, up to half an hour; Refresh still asks at once.**
- **A generated image in a chat that can't be loaded right now no longer reads as deleted. Only an image the gateway says is gone shows its prompt and offers Regenerate; any other failure says the image can't be shown, so a refused load never offers a model call.**
- **The desktop app reaches the gateway it starts at the address that gateway listens on, `127.0.0.1`, where it used `localhost`.**
- **An MCP server that pages its tool list shows every tool. Its list was read to the first page only, so every tool after it was missing from the Tools page's card, from agents and from the trust review. A list that never ends is read up to 50 pages, a server that sends the same page again has it listed once, a page after the first that fails keeps the ones read, and in each case its card says only the first ones are shown.**
- **The agent's web_fetch names PersonalClaw to the sites it reads, where it sent a generic name some sites refuse, and a page a site answers with an error (a refusal, a missing page, a rate limit) is a failed fetch that names the status, not a page the chat read.**
- **A skill imported from another agent tool is invoked by the name its SKILL.md declares, where only its stored path worked. A name more than one skill the agent may use declares is refused, naming each.**
- **A reply draft reads a note named by a joined file name without its extension ("from talk-outline", "q3_plan"). A name that matches more than one note reads none of them, and names them. A single word is still a word.**
- **Memory › Settings › Consolidate now consolidates each chat it lists. It read no transcript and said it had started. A chat with no transcript now counts as not started, and the panel says how many chats it skipped, and why.**
- **A number written as text three or more levels deep in the config no longer stops it from loading. Such a value (or a boolean, or "inf" or "nan") takes its shipped default and a quoted number is read as the number, and the warning says which, where it said "using default" either way. A boolean that deep is repaired as before, and its warning says what it reads as. A value of another kind that deep is left for its section to read, and the warning says so. A spending ceiling written as a quoted number is read as it. One that names no ceiling stops the config loading: text, as before, and now a boolean (true read as a ceiling of 1, false as none), a negative number, and at the dollar ceiling NaN or infinity, which loaded as no limit. Written as text or a boolean, or as NaN or Infinity at a token ceiling, the warning says so. A JSON negative number, or NaN or Infinity at the dollar ceiling, warns nothing, and the load fails naming it.**
- **An OpenAI-compatible provider whose Base URL is a bare address (a vLLM server's) chats where its model list reads, under `/v1`. Test connection read Connected, and every chat then went to a path the server does not serve. A Base URL with a path chats as typed, as before.**
- **An in-app update right after a release waits for PyPI to list it. In the first minutes after a publish the installer could find no version of the release and the update failed with its resolver error; it now asks again after 30 seconds, then 90, which Cancel stops, and then says "PyPI is still publishing <version>. Try again in a few minutes."**

## [0.3.6] — 2026-11-03

Settings opens on seventeen cards in three groups, one for each of its pages, where it had forty pages: each page holds the settings that belong together, a card carries the switches people change most, search finds a setting by its own name, and every old link opens its section. An open page says when PersonalClaw's interface was updated and offers Reload, and a toast waits while you are on it. Turning off or removing a native app is refused with why, a skill an app seeded that you changed outlives the app, and an app update a stop cut short is finished at the next start. A pin on Home opens its artifact, the composer's agent-and-model menu works from the keyboard, and a loop's page names its work folder without your account's name and keeps its tab in the address. An answered approval's notification says how it ended, and an approval's note names the chat or the loop that asks, or the Inbox for work no page answers. In the sidebar, the Group by control sits in the search row, a chat's state is a dot that glows while it runs or waits on you, and the icon and name stay in its centre.

### Added

- **An open page tells you when PersonalClaw's interface was updated, and offers Reload. When an update restarts PersonalClaw into a newer interface, the page you had open says the changes take effect when you reload, once for each new interface in that tab. It goes after 30 seconds, and waits while the pointer or focus is on it.**

### Changed

- **Turning off or removing a native app is refused with why. The disable and uninstall routes answer 409 with the code `app_native` and a sentence saying the app ships with PersonalClaw and is always on, where uninstall said the app was not installed and disable gave no reason, and the security log records the refusal as refused. A name that is not installed still answers 404 on both.**
- **Settings opens on seventeen cards in three groups, General, AI & Automation, and Security & System, one card per page, and each page holds the settings that belong together. The forty pages Settings had are sections of those pages now, and an old link opens its section. A card that needs the room takes two columns, every row of cards ends even, and each card carries the switches people change most and the ones that cut something off, such as pausing unattended work or closing inbound access, which a card turns only one way. Search finds a setting by its own name, and a sentence that sends you to Settings names the page, and the section on it.**
- **The sidebar's Group by control sits at the end of the Search chats row, at the field's height and after it in tab order, and the "Chat history" label row above it is gone, so the chats start higher. A screen reader still hears the list named "Chat history".**
- **A chat in the sidebar shows its state as a dot, where it said it in words beside the title, which took the title's room: green with a pulsing glow while it runs, orange with the same glow while it asks or waits for your input, a steady grey dot when it finished and you have not seen it, and a steady red one when it failed. Under reduced motion each glow is a still ring. The state is the dot's tooltip and stays in the row's name.**
- **The PersonalClaw icon and name stay in the centre of the expanded sidebar at every width, while it is dragged too, and in the phone's drawer, where they kept to its left edge. The collapsed rail is as it was.**

### Fixed

- **A toast waits while the pointer or the keyboard focus is on the toasts, and then goes on with the time it had left, so a toast's link or Dismiss can be reached without the toast leaving first.**
- **A skill an app seeded that you changed is yours: disabling, updating or uninstalling the app keeps it, with your changes, and says so, and the app's own version is never seeded over it. A seeded skill you never changed still goes with its app.**
- **An app update the gateway stopped in after its files were swapped is finished at the next start: the new version is recorded, a renamed capability's settings, secrets and switches move to its new id, and an id it dropped is kept as retired. An update that never went live is forgotten, and the version that was there stays.**
- **A pinned artifact on Home opens that artifact. Each pin opened the Artifacts library instead, since its link carried the artifact in a query the page does not read.**
- **The agent-and-model pill in the composer works from the keyboard on every row. It opens on the chat's agent, the arrow keys move through the agents, the models and the effort levels, Enter picks, and Tab closes it; with the agent search shown, the arrows go from the field to the rows. A keyboard could reach only its first row before.**
- **A loop's page names the folder its worker writes in by the folder's name, with the whole path in its title, where it printed the whole path and with it your account's name. Its Outputs tab is in the address (`?tab=`), so a link or a reload opens the tab you were on, where the page always opened on the Deliverable.**
- **An answered approval's notification says how it ended, as its Inbox row does: "Approved", "Denied", "Expired" or "Cancelled", and why when nobody answered. It kept reading "Approval needed … is waiting for your decision" in the bell and the Inbox's notifications after the approval was settled.**
- **The note an approval raises while you are elsewhere says to open "the chat" or "the loop" that is asking, which it names, where it ended in the chat's key or the loop's id ("open main to respond").**
- **An approval asked by work no page answers (a webhook's, a schedule's, an app's) sends you to the Inbox, where its row answers it: the note says "open the Inbox" and links there, and the row no longer links to a chat named by the work's key, which did not exist.**

## [0.3.5] — 2026-11-02

The sidebar keeps its shortcuts fixed at the top and the bottom, with your chat history between them, grouped by your folders or your tags; the icon at the top opens Home, and the chats by project moved to the Projects page. A chat turn shows what it recalled where it recalled it, a file cut to its size limit tells the model so, and a Chat history board card gives its room to the chat's title. A rendered page's requests, a workbook added to Knowledge and an imported home export are each held to their limits, the gateway's children send its credential only to this home's gateway, and an automation's credentials are kept in the credential store. Pairing a new owner on a chat channel ends the previous owner's access there, an agent working for an automation changes only its own run, an app setting refuses an address with a password written into it, a command set to the strict sandbox isn't run where there's no sandbox, and Morning triage's install keeps a schedule you set. Apps can report a call an agent CLI ran without asking, and check a form's settings before they're saved.

### Added

- **A channel app that runs a conversation on an agent CLI reports a call the CLI ran without asking the way PersonalClaw's own chat does: `personalclaw.sdk.channel.report_ungated_call` (core feature `ungated-calls`) judges the call, records it in the security log as run without asking, under the app that asked for the session and only for that session, and stops the turn when the app's answer says so.**
- **An app can check the settings a form saves before they are written: a provider's `settingsCheck` (core feature `settings-check`) is asked by every settings route, off the event loop and bounded, and a sentence back refuses the save in the app's words.**

### Changed

- **The sidebar keeps its shortcuts in place: the PersonalClaw icon and name and the destinations under them stay at the top, and Inbox, Automations, Capabilities, your pinned app pages and Settings stay at the bottom, while only your chat history scrolls between them. In a window too short for both, the sidebar scrolls as one column, so every shortcut can still be reached.**
- **The PersonalClaw icon and name at the top of the sidebar open Home, and Home opens on Overview. Home has no row of its own in the sidebar any more. Attention is in Home's View control and behind the needs-you shortcut at the top right, and the `#/mission-control` and `?view=attention` addresses still open it.**
- **The middle of the sidebar is your Chat history, grouped by your folders, or by your tags from the Group by control on its heading, with No folder or No tag last and an empty folder or tag left out. A goal loop or code session says its kind on its row. The chats by project moved to the Projects page, as its Chats by project view. What the app called a thread is now a chat everywhere you read it: New chat, Your chats on Home, the Go menu and the keyboard shortcuts.**

### Fixed

- **A chat turn shows what it recalled where it recalled it: a line above the text it fed, or between the steps it came between, the same after a reload, with how much was recalled and a link to review it one tap away. The turn's footer no longer says it; it keeps what the turn learned, the model that answered and the telemetry.**
- **Morning triage's install no longer moves a schedule you've installed: a different time sent to it is refused, and its schedule changes on the Triggers page. The install is yours alone: an installed app is refused it.**
- **Pairing a new owner on a chat channel ends the previous owner's access there, and the Configure page says so before the code is made. Revoke on your owner's row in Settings › Sender trust unpairs them, so approvals and messages for you stop going to that account; the row is marked as your owner.**
- **A workbook you add to Knowledge is held to the same size limits as every other office document: one whose contents unpack past them isn't read, and the item fails saying which limit, and a very large sheet is read up to the cell limit, stopping on a whole row and saying where.**
- **On a computer that gives PersonalClaw no sandbox, a command set to the strict sandbox isn't run, and the refusal says which setting withholds the sandbox and how to change it. A connector pack's parse script runs at the strict level, so it isn't run there either, and its source's health shows the refusal. A command at the standard level still runs, and the chat's Execution Boundary and the Doctor now say it's held only by PersonalClaw's own checks, with the same fix.**
- **A Chat history board card gives its room to the chat's title: the title wraps to three lines, the tags sit on their own line under it, and the "N messages" count is gone, with tighter padding and no icon tile. Its selection tick hangs on the card's top-right corner, outside its content, and the column of chats with no tag is "No tag". The list view is unchanged.**
- **A page rendered with the `js-render` extra makes no request the egress guard doesn't see: everything it loads, its scripts' requests and each redirect are checked under the run's egress policy and fetched at the address the guard checked, a refused one is in the security log, and the sockets a page can open are refused.**
- **The gateway's children (the tool server an agent CLI runs and a scheduled script's calls back) send its credential only to this home's gateway: before every call each asks the port it was handed, at `127.0.0.1`, which home it serves, and has the gateway prove it holds the home's secret, and sends nothing to another home's gateway or a program that is not one. Every command that sends the home's secret asks for the same proof, so a gateway from an older PersonalClaw is asked to restart.**
- **An agent working for an allowed automation's run changes only a run of its own: an edit, a rewind, a run from a step or a fork of a run started by hand or by another fire is refused in words and leaves that run as it was, through its tools and the gateway's routes alike.**
- **A file attached in a chat that is cut to its size limit now tells the model so: a line after the file's text says how many of its characters the model was given, so an answer about a long log or document can say it covers only the beginning. Before, the model answered as if it had read the whole file.**
- **Importing a home export in Settings › Import / Export, or with `personalclaw restore <export.zip>`, holds the archive to what an export can be before anything is read or written. An archive with more members than an export holds, a manifest past its size, more to unpack than the disk has free, or a member larger than its manifest says is refused with a sentence naming the limit, and the upload stops once it passes the disk's free space. Members are checked and unpacked a piece at a time, never read whole, so a small archive that unpacks to many gigabytes can no longer exhaust the gateway's memory or fill its disk.**
- **An app setting saved as plain text refuses an address with a password or token written into it, such as `https://name:password@host/…`, on every settings form and when an app saves its own, so the credential is never saved, shown back or exported as typed. A user name alone, as in `ssh://git@host/…`, saves as before.**
- **An automation's credential settings, such as a webhook URL or a token in a request header, are kept in the credential store instead of the automation's own file: shown masked (a web address as its host, the rest masked), filled in only when the automation runs, and deleted with it. A lifecycle trigger fills `{{secret:NAME}}` as a scheduled one does, and an action named apart from its app shows its settings in the automation form. A snapshot or export made before this release still holds what was typed: change those credentials at their service.**

## [0.3.4] — 2026-11-01

An A2A client reads only the tasks it started, and its retry key names only its own request. Which search provider each search use goes to is yours: an installed app can no longer change it or test a provider. Every sign-in link PersonalClaw prints or opens names the exact address the gateway listens on. The agent's file tools, the Files view and the shell's screen refuse a project's secret files by name in every approval mode, so a step like copying `.env.example` to `.env` is now yours to do, and the git settings file and what runs at your login are yours to change. A command started in a folder takes only credentials from that folder's `.env`, and the shell's screen holds a glob it did not expand, and a bash action's payload keys, to stricter rules. A chat spans its pane's full width: its conversation, its composer and a new chat's prompts.

### Changed

- **A chat spans its pane's full width, inside the pane's padding: its turns, with their tables, code and tool cards, the composer and its toolbar, and a new chat's greeting, cards and prompt suggestions. They were held to a 768 px column centred in the pane; a sent message's bubble is still 80% of the column, and the editor that resends it matches.**
- **A chat opens at its latest message: opening one from the sidebar, from a link or by a reload lands the view at the end of its conversation, and it stays there while code blocks and images finish laying out, until you scroll. A scroll up while it loads stays where you put it.**
- **What a running turn is doing now is one bare line at the end of the conversation, under the latest message, with no box around it, and it scrolls with the thread; it goes when the turn ends. Stop stays in reach without a scroll: the composer's send button is Stop this turn while a turn runs, a Stop this turn sits beside Steer or Queue once you type a draft, and Esc stops it too.**

### Fixed

- **An A2A client's retry key names only its own request: a second client that sends the same `messageId` or `idempotencyKey` gets a task of its own, never the first client's task or its outputs.**
- **An A2A client reads only the tasks it started: `GET /a2a/tasks/{id}` for any other run, another client's task or a chat's, a schedule's or a loop's run, answers as an id that does not exist.**
- **Which search provider each search use goes to, and a provider's Test, are yours: an installed app is refused `PUT /api/search/active/{use_case}` and `POST /api/search/providers/{name}/test`, and keeps the provider list and the current binding.**
- **Every sign-in link PersonalClaw prints or opens names the exact address the gateway listens on, `127.0.0.1` by default, never `localhost` or `personalclaw.localhost`: the startup link, `personalclaw token`, setup's dashboard line, and the tunnel hints the banner and the Doctor give.**
- **A command started in a folder takes only credentials from that folder's `.env`, never a PersonalClaw setting (`PERSONALCLAW_*`) or any other name, and names on stderr each one it took and each it left out.**
- **The agent's file tools, the Files view and the shell's screen refuse a project's secret files by their names, wherever they sit: `.env` and its variants such as `.env.local` and `prod.env`, `.envrc`, a `secrets` data file such as `secrets.json` or `secrets.yaml`, `credentials*.json`, `service-account*.json`, `.npmrc`, `.pypirc` and `.netrc`. In every approval mode the agent can't read, write or name one, so a step like copying `.env.example` to `.env` is yours to do. A template such as `.env.example`, and a source module such as `secrets.py`, still read.**
- **The shell's credential screen refuses a glob it did not expand, past its bounds on folders listed or paths matched, when that glob could reach a protected place or name. A glob that could reach none still runs.**
- **A bash action's payload key written in capitals no longer reaches its command, unless it is one of PersonalClaw's own (`PC_…`, which a workflow's steps use), nor does one that names a variable a program reads whatever its case (a proxy, npm's settings) or one of the families that decide which code a program runs; the warning names each key left out and why. Lowercase and camelCase keys reach the command as before.**
- **The git settings file `GIT_CONFIG_GLOBAL` or `GIT_CONFIG_SYSTEM` names in place of the usual one is the owner's, as `~/.gitconfig` is: the agent's file tools and shell refuse a change to it, and the macOS sandbox denies writing it.**
- **What runs at the owner's login is the owner's: the agent's file tools, its shell, an agent CLI's own writes and an automation may not change `~/Library/LaunchAgents/`; `autostart/`, `systemd/user/`, `systemd/user.conf`, `systemd/user.conf.d/` and `environment.d/` in `$XDG_CONFIG_HOME`; `systemd/user/` in `$XDG_DATA_HOME`; or the X session scripts (`~/.xprofile`, `~/.xsessionrc`, `~/.xsession`, `~/.xinitrc`). The macOS sandbox denies writing there. Reading them still works.**

## [0.3.3] — 2026-11-01

A model call that a loop, a subagent or background work makes is now scanned before it leaves the machine, as one-shot calls were. Behind a trusted proxy, the sign-in lockout counts each visitor on its own. An Inbox reply goes out once, a skill proposal whose install is refused says why and stays waiting, an app install that fails during setup offers a copy of its error, and deleting a chat removes the lessons learned from its turns. A model that thinks has room to think and still answer on the Anthropic wire, a loop breaker stop in an agent CLI chat ends only the turn that looped, and push-to-talk records in the desktop tab you are using. A refused request leaves a line in the gateway log, a knowledge item the embedding model refused as too long is not sent again on every pass, and morning triage leaves a chat's own workflow runs out of the digest. A chat's pending self-model observation starts fresh after the upgrade, as its name moves to SHA-256.

### Changed

- **A chat's pending self-model observation and a new skill proposal's id are named by a SHA-256 digest of the chat, no longer MD5 or SHA-1, so an observation pending in a chat left open across the upgrade starts fresh from its next turn, while proposals already filed keep their ids and the learned evidence keeps its rows.**

### Fixed

- **Morning triage reads workflow runs as it reads the Inbox, as no chat's work: a chat's own run, a batch of its helpers or a run a Temporary or Incognito chat started, stays out of the digest and out of the re-check of a proposal it carried, and digests already written keep what they said.**
- **Deleting a chat removes the lessons the learning log captured from its turns, and withdraws a pending lesson batch that quoted one, giving its other lessons back to be filed again; a lesson captured from a chat deleted before this version is still kept until a batch compiled from it is decided.**
- **Behind a trusted proxy that sends `X-Real-IP`, the sign-in lockout counts each visitor on its own, as sessions read the address, so one visitor's failed sign-ins or pairing codes no longer lock out every visitor, you included; a proxy that sends no `X-Real-IP` is still counted as one address, and its lockout now says so.**
- **A model call that a loop, a subagent or background work makes is scanned before it leaves the machine, at the mode Settings › Guardrails › Outbound scan sets. Only one-shot calls were: a loop's request, with what its tools had read, went to a model off this machine as it was, and Block refused none of it. Each text in the request, what a model wrote included, is now scanned on its own and the same way on every call, so a model's prompt cache still holds: a secret or a suspicious link is replaced or refused as the mode says, and an email or a phone number is noted, not replaced. A long request is scanned off the event loop, and a model on this machine still only warns. The Guardrails page now says that a chat turn you send, and a turn an agent CLI runs, is not scanned.**
- **During setup, an app install that fails with a log offers Copy the error details in place of Fix with AI, which bounced straight back to setup and opened its chat afterwards without the log; Install still tries again.**
- **With more than one desktop tab open, the push-to-talk shortcut records in the tab you are using, or from another app in the tab you used last, instead of always the first tab, and each tab's capture is stopped after two minutes in that tab.**
- **A skill proposal whose install is refused shows the reason in the Inbox and on Home and stays waiting, where the Inbox said it was already answered; accepting or rejecting a proposal answered somewhere else now answers `404 skill_proposal_gone` (it was `409` on accept), and a refused install `409 skill_proposal_not_installed`.**
- **In a chat run by an agent CLI, a loop breaker stop ends the turn that was looping and the next turn runs normally, instead of every later turn being stopped at its first tool call; repeats are counted per turn, a turn with no failed call starts the failure count again, and the stop says how many turns it counted over.**
- **A refused request leaves one WARNING line in the gateway log with its method, path (never its query string), reason and the caller's address; one caller's refusals for one reason within a minute are counted into one line, and each refusal's full record stays in `personalclaw security events`.**
- **An Inbox reply goes out once: Send on a row already answered, from another tab or a phone still showing the draft, is refused with `409 reply_already_sent` instead of sending the reply again or starting a second turn in the posting chat; reopening the row lets a follow-up go.**
- **A model that thinks (Opus 5.5 always, Sonnet 5.5, Haiku 5.5 and Fable 5.1 by default) is sent room to think and still answer on the Anthropic wire, 32,000 output tokens where 4,096 ran out before it answered, whenever no cap was set; `personalclaw.sdk.model.default_output_cap` gives apps the same default under the `thinking-output-cap` core feature, and `AnthropicProvider`'s `max_tokens` now defaults to `0`, none set, in place of `4096`: `anthropic-models` can drop its fixed 4,096 for it once its core.lock reaches this core.**
- **A knowledge item the embedding model refused as too long is not sent again on every maintenance pass or Doctor run until its text or the model changes, so the items behind it get their vectors, and the Doctor's backfill says how many need a shorter text or another model.**

## [0.3.2] — 2026-10-31

A tool call cut off at the model's output limit now says so on its card, and a model app that allows it is asked again with twice the room. A tool card shows the same input after a reload as while its turn ran. Rewinding a chat puts back the files its agent wrote. Switching a chat to plan mode while its turn runs no longer stops the turn without a word, and leaving plan mode before its plan is drafted cancels the plan. Every line of `gateway.log` starts with its full date and time.

### Changed

- **A model app's provider can be asked for more output room on one request: a provider that declares `takes_output_cap` is sent `max_tokens` in its `complete()`, and holds it to its own configured cap and its model's ceiling. PersonalClaw sends one once in a turn, on the try after a tool call was cut at the output limit, at twice what that call stopped at. A provider that declares nothing is sent nothing new, and is asked again at its own limit, as before. Apps rely on it with the `per-call-output-cap` core feature (SDK additions no app has to change for).**

### Fixed

- **A tool call cut off at the model's output limit says so on its card: "Cut off at the output limit after 5 minutes. Trying again." The card showed the note written for the model, and nothing said the reply had hit its limit or that the agent would try again. A second cut in the same turn ends the turn there, with Retry, rather than asking again at the same limit. The model-call log's row for a cut attempt now has its tokens and cost.**
- **A tool card shows the same fields after a reload as while its turn ran, however long the call's input. A call whose input ran past 4,000 characters, a command carrying a script or a file write, was stored cut off mid-JSON and rebuilt from that. Each value of a call's input now keeps up to 8,000 characters and says how many more there were, and its secrets are masked before it is cut.**
- **Every line of `gateway.log`, and of the console a service manager keeps as the gateway's log, starts with its full local date and time, with milliseconds and the offset: `2026-10-30 19:03:24.512-07:00`. A line said only its time of day, and the file holds weeks of a quiet install's lines, so a warning's day could only be worked out by counting back from the end.**
- **Rewinding a chat puts back the files its agent wrote. The agent's file tools saved their backups apart from the chat's turns, so a rewind found none of them and could only say each file had changed with no backup. Backups taken before this fix join their turns the first time the chat's backups are read, each in the turn that was open when it was taken.**
- **Switching a chat to plan mode while its turn runs no longer stops the turn without a word. The + menu now offers "Plan after this turn", which lets the turn finish and plans from your next message, and "Stop and plan", which stops it as Stop does and shows the same stop card, live and after a reload. A stopped turn is no longer offered follow-up suggestions as if it had answered. For API clients, `POST /api/chat/sessions/{session}/plan/activate` stops a running turn only with `{"stop": true}`, and its answer says whether the plan waits for the turn (`after_turn`) and which task mode the chat is in (`task_mode`).**
- **Leaving plan mode before its plan is drafted cancels the plan, as Cancel does, and lets go of a run it stopped. The plan stayed open, so the next turn's answer, in agent mode, was offered for review as the plan, and approving it sent that answer back as a new run. Only a turn that runs in plan mode drafts a plan now.**

## [0.3.1] — 2026-10-31

A message you send now runs once, however many times it is sent, a chat that has gone quiet says for how long, and every page uses the window's full width, apart from the chat, which keeps its reading width. An app can offer more than one provider of a kind, each with its own settings, keep the settings they share once as account settings, hold more than one account, and show each account's connection health apart from its settings. An app's settings and account routes answer a malformed body with the API's standard error. The gateway no longer waits on the disk while it writes a security event, the sandbox check can no longer hang it, and each sandboxed command starts about 50 ms sooner. A burst of sign-in guesses now stops at the lockout's limit, a command whose network use the check couldn't read is now asked about like one reaching a host off Allowed hosts, an unattended run is held to its folders in such a command too, and automations and reports read their schedules for the time they decide. Scripts and apps that call the dashboard API need version 3 of it: read the breaking changes before you upgrade.

### ⚠️ Breaking changes — read before upgrading

- **A script or app that calls the dashboard API must speak version 3 of it: a client that declares version 2 is refused, with a sentence that says so.**
- **`GET /api/providers/{name}/schema` is gone: a capability's settings form is at `GET /api/providers/{name}/capabilities/{id}`.**
- **`POST /api/chat` answers with the message's receipt (`session`, `message_id`, `disposition` and the rest) in place of `{ok, session}` and its other replies.**

### Added

- **Each provider an app declares can now carry an id and a label, and the gateway keeps each one apart, under `<app>/<id>`: one is switched on, off or rebuilt without the app's others, and an app may declare two providers of one type when it names them. An app written before ids works as it did: its singular `provider` is read first, and each provider without an id is named by its type. Apps declare the `capability-ids` core feature to rely on it.**
- **A chat whose answer has gone quiet says for how long. Once the agent has done nothing for a minute while it works, the line above the composer says "No new activity for 1m", counted from the last thing the agent did, and the note goes away at its next step. A chat waiting on your OK or your answer, on a retry or on a local model says what it waits on instead. For API clients, a chat's `run_state` now also says what it waits on: `waiting` and `helpers_waiting` name the asks its turn and its helpers raised by their ids on `GET /api/waiting`, and `wait` gives the newest ask's reason, what ends it, its deadline and the registry it comes from.**

### Changed

- **A message you send runs once, however many times it is sent. A double click, a dropped connection or a script's retry sends the same message again, and it used to run again; now each message carries an id, and a repeat is answered as the first send was and runs nothing. A message typed to steer an answer that has just finished no longer lands in the next one: the chat says the turn is over and offers to send it as a message, or to queue it when another turn is running. For API clients, the dashboard API is version 3, and a client built for version 2 is refused with the version check's sentence: `POST /api/chat` takes `client_message_id` and answers with the message's receipt, `{session, message_id, accepted_at, disposition, turn_message_id, duplicate}` (`disposition`: started, steered, queued or replaced), in place of `{ok, session}`, `{ok, steered}`, `{ok, queued}` and `{ok, cancelled_and_replaced}`; a stream sends it first, as `event: receipt`. `meta.client_ts` is no longer read.**
- **`GET /api/providers` gives each row its capability's `id`, `key` and `label`, and `GET /api/providers/{name}/capabilities/{id}` reads one capability: what it is, whether it runs, and its settings form. It replaces `GET /api/providers/{name}/schema`, which answered with an app's first provider whichever was meant, so in Settings → Providers an app with two providers showed the first one's fields on both cards. An app's settings are still read and saved at `/api/providers/{name}/config`.**
- **An app update that renames a capability (`renamedFrom`) carries what was kept under the old id to the new one, once, and a store that fails to move is tried again at the next start until it does. An id an update drops is remembered with its last label and the version that dropped it: an id the app declared retired (`retiredCapabilities`) may never be declared again, one it left out without saying so may come back in a later version, and reading either says "Mail Demo removed its “Search the news” capability (news) in 1.1.0." An app an older core installed with two providers of one type and no ids stays off, saying which provider to give an id, and its files are left as they are.**
- **Editing and resending a message runs it once too, however many times it is sent: the message sent in its place carries an id of its own. A channel's message, a scheduled notice, a reply from the Inbox, a helper's report and a loop's next cycle now enter a chat the way a typed message does, each with an id and a receipt the chat keeps. For app authors, the channel test kit's `CapturedSession` (`personalclaw.sdk.channel`) takes a message in the same way, with `take_in_at_door`.**
- **Each command the agent runs in its sandbox starts about 50 ms sooner, each git step a coding loop takes included. The small program that sets a command's limits before it runs also loaded parts of PersonalClaw it never used, on every command; it now loads only what it needs.**
- **An app's settings can come in two parts: account settings every capability shares, declared once in the manifest's `settings`, and each capability's own, which only that capability reads (`ProviderSettings.load(app, capability)`, `ProviderSettings.load_account(app)`, and `GET`/`PUT /api/apps/{name}/capabilities/{id}/config`). Saving the account's rebuilds every capability that is on, and saving a capability's rebuilds that one; a capability's secrets are its own, and go with it. An app that declares `settings` lists the `account-settings` core feature. Every app installed today keeps its one settings file as it is, so going back to 0.3.0 loses nothing (SDK additions no app has to change for).**
- **CI: a pull request whose sign-off check (DCO) is red no longer merges. The merge verdict, the one required check, read the head's run, its dependency review and CodeQL but not DCO, so a head that GitHub's Update branch gave a merge commit with no sign-off stayed green. Its red now says to update with rebase, or rebase locally, and push again.**
- **An app that declares account settings can have more than one account. For now a further account is only stored: each capability still runs on the first account. Each is a full copy of the account settings and of each capability's own, and a capability reads only the account it runs under (`ProviderSettings.load(app, capability, account)`, `ProviderSettings.list_accounts`, `add_account`, `remove_account`, `clear_account`, and `/api/apps/{name}/accounts`). Every secret is its account's, and removing an account deletes exactly its own. An update that renames a capability carries its settings and secrets to the new id in every account, and one the app declares retired has them deleted (SDK additions no app has to change for).**
- **Every page uses the window's full width, apart from the chat, whose turns and composer keep their reading column. The Content width control is gone, and a saved choice is no longer read.**
- **An app's accounts show their connection's health apart from their settings: connected, signing in, refused or unreachable, with the sentence and the last good contact, on `/api/apps`. A capability reports it (`personalclaw.sdk.health`), and its failure stays until that capability next succeeds. An account with two connections (reading and sending mail) shows each. A capability may list the account settings it needs (`requiresAccountFields`): while one is empty it is not started and says which, and the account's other capabilities run (SDK additions no app has to change for).**
- **The app settings and account routes answer a malformed body with the standard error envelope (`invalid_json`, or `invalid_body` for a body that is no object), and adding an account needs no body.**

### Fixed

- **A lesson the memory-write scan refuses is no longer saved when the security log can't record the refusal. The refusal's row was written inside the scan's own error handling, so a log that could not take it (a full disk, say) read as a failed scan, and the flagged lesson was kept. The lesson is now refused whether or not its row is written.**
- **On a new chat, the message composer no longer springs for about a second when it moves while the page loads. Its outer box already took its place at once, but the box inside it still sprang to a move made while the composer alone was redrawn, and the page kept asking for animation frames after it looked still. The composer still flies down into its place under the conversation when the chat starts, and in a look that lifts it on focus, it still lifts.**
- **An automation's quiet hours and duty check read the time of the fire they decide, the one its schedule was checked at, never a second reading of the computer's clock. A check made for any other time was judged by the time of day it ran: under quiet hours of 00:00–23:59, every check made during the real 23:59 fired.**
- **A report's schedule names the time zone in force at the next run shown beside it, on either side of a daylight-saving change. Its words were read at the clock's own time and its next run at the time the page was read for, so the two could name different zones: "At 8:00 AM EST" beside a next run at 8:00 AM EDT.**
- **The gateway no longer waits on the disk while a handler writes its security event: uploads, Knowledge, Files, Memory, Skills, the terminal, chat and its turns, the chat list's tags and columns, Apps, Settings, Agents, subagents, sign-in, MCP servers, Models, messages to your chat channels, the Inbox, lessons, voice profiles, the search of earlier chats, automations, heartbeat results and the tool calls scripts and Try it make write theirs in a worker thread. The write ran on the gateway's event loop, so every other request waited on it: up to a third of a second beside a large upload, most of it the security log's key being made with a sync to disk. The key is now made before the gateway serves anything.**
- **A security event is still written when the request that caused it is given up, and a burst of them no longer holds up the gateway's other background work. The writes ran on the threads the gateway shares with file reads and uploads, so writes waiting on a slow disk could take every one of them, and a write still waiting when its request was cancelled was dropped. They now run one at a time, in the order asked, on a thread of the log's own.**
- **Checking whether the sandbox works no longer risks hanging the gateway or turning the sandbox off. On Linux the check forked the gateway, and a forked copy could wait forever on a lock another thread held, with the gateway waiting on the copy: it now runs in a new process. On Linux and macOS, a check that does not answer no longer reads as no sandbox here: the command that asked is refused, never run without it, and the next one checks again.**
- **A provider added or removed while a Knowledge search, a task lookup, or the list of image, video or diarization providers is being read no longer ends that call with an error. Each read the live set of providers while it waited on one of them, so a provider coming or going meanwhile broke the read off; each now reads the providers as they stood when it started.**
- **With mid-turn messages set to Replace (Settings → Chat), a message that stops the running answer now runs as soon as that answer stops. It was queued only after the stop finished, and an answer that ended during the stop had already looked for a next message and found none, so the message waited until something else was sent.**
- **Guesses at the sign-in password, or at a new device's code, sent all at once from one address now stop at the lockout's limit. Every guess in such a burst passed the limit before the first one was counted, so the limit held only for guesses sent one after another.**
- **A command whose network use the check couldn't read, such as one with a subshell, a `$(…)` or a background `&`, is now asked about, or refused when unattended, like any command reaching a host off Allowed hosts. The check read hosts only from a command it could split, so YOLO, Trust or an unattended run's grant let `( server & ); curl` to any host run unasked. A listed host in such a command still runs unasked.**
- **An unattended run is now refused a write outside its folders in a command the check couldn't read, such as one with a subshell, a group, a `$(…)` or a background `&`. The check read writes only from a command it could split, so `( echo x > ~/elsewhere )`, `echo x > ~/elsewhere &` or `{ cp a ~/notes/a; }` wrote outside the run's folders unasked. A write inside them still runs. A part the check still can't read, or one that runs a program it can't name, counts as a write it can't check, and once one part moves the shell with `cd` or changes its variables, a relative path in the others does too.**
- **A `cd`, `pushd` or `eval` after a variable assignment or a shell keyword (`NAME=value cd …`, `time cd …`, `if cd …; then`) now counts as moving the shell, so an unattended run's relative write after it is one the check can't place, as after any other move. The check found a move only in a command's first word, so it read such a write as one in the folder the command started in.**

### For maintainers

- **When the browser suite's gateway stops answering, its log says where: after 20 s with no answer from its event loop, the gateway writes every thread's stack into `gateway.log`, and a failed run keeps that log with the reports CI uploads. A Python test still running at 120 s dumps every thread's stack too.**
- **A test that fakes `subprocess.run` gets the sandbox check its worker found, whichever tests ran before it. The check of whether this computer can sandbox a command is asked once, as the suite starts, and put back as it answered before every test. A test that faked `subprocess.run` with a function that raises, and ran a command through the sandbox before any other test in its worker had asked, became the check's own runner: the check did not answer, and the command was refused. A test about the check clears it and asks again.**
- **No test's git reaches a remote repository over the network. Every test runs with the shipped app sources off, so `available_catalog()` no longer clones GitHub's PersonalClawApps on its own (it timed a catalog test out at 30 s); a test that needs them turns them on with the `shipped_app_sources` fixture. A git the suite starts that would fetch, clone or push off this machine is refused before it starts and fails its test by name, and each test's global git file sends github.com to a folder that is not there, so a git a child program starts fails at once too. A test that needs a remote plants one on disk.**

## [0.3.0] — 2026-10-26

Every release now ships a Mac dmg for Intel beside the Apple-silicon one, and `personalclaw doctor --crypto` checks the cryptography library an install carries. The Nix flake catches up from 0.2.2, with the image-library and certificate fixes it had missed. Memory search no longer matches a word in the folder a memory is kept in, every stop ends within 10 seconds, and the new-chat composer stays in its place. On a phone or a tablet, the controls around every page and the Inbox's own are 44 px targets. Behind them, nothing in a release is published before the owner approves the build it was given, and a release is tagged only on a commit whose own run and breadth run are green. No upgrade step is needed.

### Added

- **Every release ships a Mac dmg for Intel beside the Apple-silicon one: `PersonalClaw-<version>-x64.dmg`, built and started on an Intel runner, with its own Intel backend. cryptography publishes no Intel-Mac build since 49.0.0, so the Intel backend carries one CI compiles from the locked source, statically linked to the runner's OpenSSL (3.6.3 at this writing; each release's build record names its own).**
- **`personalclaw doctor --crypto` checks the cryptography library an install carries: a Fernet round trip and an X.509 certificate made and parsed back, with its version and its OpenSSL's.**
- **The `personalclaw-client` package on PyPI is now built, smoked and recorded with the rest of each release: its wheel is installed and imported on its own, checked to be the release's version, and its digest is in the release manifest beside every other artifact's. It used to be built from source at the moment it was published, and nothing checked it first.**
- **CI: `make check` and `make gate` start each job only once this machine has the memory it needs, its workers times its peak the last time it ran here, and wait for it. Jobs any run on the machine started in the last two minutes count as already holding their need; a job still waiting after `--admission-wait` (30 minutes by default), or needing more than the machine has, is not run, and the run is partial.**

### Changed

- **The Nix flake installs 0.2.7. It had stayed on 0.2.2, so a Nix install missed the five releases since, among them Pillow 13, which fixes the JPEG decoder's heap overflow and eight other image advisories, and the certifi bundle that drops the root certificates whose intermediate keys were compromised. Both are built from the files 0.2.7's lock pins, as `uv sync --locked` installs them.**
- **CI is two workflows, each running the catalogue's jobs as its plan names them: `PR`, a pull request's fast feedback, and `Merge`, its merge verdict, which also checks every push to `main` and runs only the security corpus, the SDK contract and the browse proof when a pull request's run already tested the pushed tree. The one `CI` workflow and its checks are gone; a pull request's checks are its plan's entries, each named by its catalogue job.**
- **`/api/healthz` answers from its last reading of whose gateway it is, so only its first answer waits on the disk. `root_ok` still turns false within about a second of the folder a gateway serves its code from being removed.**

### Fixed

- **A loop whose id PersonalClaw never makes (one a test seed wrote into a home) is listed as one that can't be opened, with the reason, and its Delete removes that row alone. It used to list like any loop, open as not found, and refuse its own Delete with "Invalid loop id". Nothing opens, runs or resumes such a row.**
- **Stopping `personalclaw update` with an interrupt (Ctrl-C, or a signal from a service manager) no longer leaves its installer running.**
- **PersonalClaw finishes a scheduled backup step it is running before it stops, and every stop ends within 10 seconds under Docker, launchd and systemd. The backup step gets up to 3 seconds, and a stop now gives up on anything still stopping after 7 seconds instead of 10. The step used to keep running on its own after the rest had stopped, and under Docker a stop that took its whole time was killed before it exited.**
- **Quitting the desktop app no longer waits on a gateway that has stopped answering: it signs out and stops its gateway within 8.5 seconds, and a quit cut short still ends the gateway. It used to ask the gateway two things in turn before it stopped it, waiting up to 5 seconds on each, and a quit cut short in that time left the gateway running.**
- **On a new chat, the message composer takes its place at once. It used to spring into the middle of the page whenever the page around it moved: Chat opened from the Loops page, a suggestion strip landed, or the column settled while the page loaded. It still flies down into its place under the conversation when the chat starts.**
- **The message composer appears at rest when a page opens. It used to grow its rounded corners and its shadow in over about half a second each time it was drawn, which also kept the page asking for animation frames after it looked still.**
- **Memory search finds what a memory says and its file's own name, not where its file is: a word in your home folder's path (a folder named for a person, a project or a tool) no longer matches every memory, and a memory is still found by its name (`preferences`, `projects`, a history file's day). An index made before this is rebuilt from the memory files the first time it is opened.**
- **The waiting list's ring no longer puts an error in the gateway's log when it cannot be sent. When something waiting on you is asked or answered, open pages are told a moment later, from a timer. A failed send there went into the gateway's event loop, where the ring's other failures are dropped quietly. Now it is dropped the same way, and open pages still see the change on their next poll.**
- **Switching off, updating or uninstalling an app no longer pauses the gateway while it looks for a task the app left running. It used to collect and read every object the gateway held, which took about a second in a large gateway; it now reads only the tasks that are still scheduled.**
- **Scanning an upload, a Knowledge write or an artifact no longer pauses the gateway on macOS: the scan's child is started without copying the gateway. In a large gateway on a busy Mac, that copy used to hold every other request for 30 to 90 ms each time.**
- **Settings › Models' memory reading says a whole percent, as its bar does. It read `12.5%` on one reading and `12%` on the next, so the line changed width as the number moved.**
- **`make check` and `make gate` call a run incomplete, never red, when every job that did not pass is one this machine cannot run, and name each with its reason; the last line is `incomplete: N jobs could not run here`, and the exit stays 2. On Linux, a job that runs Electron cannot run here while the kernel withholds the user namespaces Chromium's sandbox needs (Ubuntu 24.04's `kernel.apparmor_restrict_unprivileged_userns = 1`), and its reason names the `sysctl` that lifts it.**
- **On a phone or a tablet, the controls around every page are 44 px targets: the sidebar tab, Open terminal, Notifications, the theme button, the model chip and System status. From 1024 px up they keep their size. Below 768 px, Open terminal and the theme button are in one More menu (⋮) in the top-right corner, so a chat's header still fits on one line. A page title no longer loses the top and bottom of its letters at 200% text zoom.**
- **On a phone or a tablet, the Inbox's own controls are 44 px targets too: Mark all read and Clear all, each note's Investigate in chat, Mark read and Delete, Capture a note, Inbox settings, Restart sources, the triage digest's Install, Add a message source, Filter & sort and More actions. From 1024 px up they keep their size.**

### For maintainers

- **Nothing in a release is published before the owner approves it, and an approval holds only for the build it was given: a release whose artifacts are built again publishes nothing until it is approved again.**
- **The pre-push hook runs the change tier's jobs from the CI catalogue, as CI runs them, on the working tree: today `static` (lint, types, the asset licences, the installer's checks), in about two minutes. A change-tier job that runs a test suite says `prepush = false` and is left to CI. The hook no longer runs the clean-install and render-smoke chain for pushes to `main`, release branches and tags; CI's `e2e-shard` runs the render smoke on every pull request.**
- **Two releases never publish at once, and a release that runs again compares what it built with its record before it writes anything, and writes nothing it did not build.**
- **A release tag needs its commit's breadth green: every gating leg green on that commit, and each red advisory leg owned by an open issue.**
- **The gateway image a release pushes is the one it smoked, and every merge run builds and boots the gateway image it would ship.**
- **The dependency audit runs on every change to a lock or a manifest, and every night; a new advisory turns the nightly breadth run red, and the release gate holds a release on it until it is fixed or waived.**
- **CI plans more of its jobs from the paths they read, so fewer run on a change that cannot reach them, and a workflow's own path filter reaches every path its jobs read.**
- **`make check` runs the suite's test files a change can break, nearest first, after the change tier's jobs, and `python -m tools.ci rails select` names the rails a change can break from what each rail read on `main`.**
- **A test that takes over 30 seconds fails unless its own mark says why.**
- **The UI's visual baselines are made in one pinned browser image, for every axis they cover.**
- **The desktop smoke opens the packed app's `personalclaw://` links, a code cockpit's on its diff and task included, and reopens each copied address in the same window and in a new one; anything that acts or writes fails it.**
- **Breadth's nightly report finds every leg's issue with one search. When GitHub refuses it, the report fails once, in gh's own words: no green is recorded red for it, and no issue is opened, updated or closed. Since 2026-10-19 its one search per leg had been refused partway down the legs, so the last few legs' greens were recorded red and no leg's issue moved.**
- **A pull request that changes CI is judged by its own runs and by main's CI contract over its definitions, run on a branch of its own. A verdict that waits on anything is a waiting red, and every poster run judges it again until nothing waits.**
- **A merge-tier run holds at most three macOS runners and 14 jobs at once, the macOS suite in three shards of two workers, started before the rest.**
- **The CI history holds every `Merge` run's test cases, a tested push's suite from its pull request's run, and both entries' cases from a junit report two entries write. ui-quality's Vitest run writes its own report, not web-unit's.**
- **A test past its hard deadline is killed and named with every thread's stack, and the deadline keeps its own clock, so a test that patches time moves no deadline.**
- **The setup action checks for `docker` where a job names it, and never installs it.**

## [0.2.7] — 2026-10-23

A polish release before 0.3.0. A running turn's status now sits at the bottom of the chat, just above the composer. The code map finds definitions again on a machine that had not fetched its grammars, four controls that were hard to press on a phone are 44 px targets, Back from the code cockpit lands on a clean page, and a new loop's composer fits one row at 600 px. The gateway image, its agent CLIs and the desktop app take security fixes. No upgrade step is needed.

### Changed

- **A running turn's status sits at the bottom of the chat, just above the composer, wherever you have scrolled, and goes when the turn ends: the orb in the turn's state, what it is doing (the tool by name while one runs), a word that turns over while it works, the time since it began, the tokens the model reported for the turn (none until one is reported, never an estimate) and Stop, which Esc presses too. The animated orb at the head of the reply is gone. Under reduced motion the word holds still and the orb draws one frame.**

### Fixed

- **The code map finds definitions again on a machine that had not fetched its grammars yet. GitHub's answer to a grammar download now carries a header longer than PersonalClaw's HTTP client would read, so each fetch failed and the code map answered that a Python, TypeScript, JavaScript, Rust or Go symbol was not in the index. PersonalClaw now reads response headers up to 32 KiB, and still refuses one far past that.**
- **Four controls that were hard to press on a phone are 44 px targets on screens under 1024 px: Settings › Chat's "Keep my question in view" switch, All tasks in the Projects header, and a Discover tip's link and its dismiss. They look as they did; only the area you can press grew.**
- **Back from the code cockpit lands on the page you came from, clean. Pressed before the cockpit's changes had loaded, it used to carry the cockpit's first changed file into that page's address.**
- **A new loop's composer keeps its footer on one row at 600 px. Under 768 px its Reports pill shows only its bell, with its setting in its name and tooltip, so Send no longer wraps below the pills.**
- **Moving between pages quickly no longer leaves an unhandled error in the console when the browser skips the page transition.**

### Security

- **The gateway image installs filelock 4.2.1 and setuptools 84.1.0, which fix filelock's ReadWriteLock reopening its lock database through a planted symlink (GHSA-v4x8-3wr5-3wq8, high) and two Windows-only lock flaws (GHSA-9vhv-jxww-xfm5, GHSA-567q-5qvw-pf92), and setuptools' Windows path escape through `namespace_packages.txt` (GHSA-xmj3-9gf7-h52w). The wheel builds on setuptools 84.1.0 too.**
- **The gateway image's agent CLIs install body-parser 2.4.0, which fixes a denial of service through trailing bytes after a compressed request body (GHSA-27r3-jxmh-p828, high).**
- **The desktop app runs Electron 44.9.1, which stops trusting the compromised eMudhra intermediate certificates (GHSA-jr5w-w6x2-84p9, high).**

### For maintainers

- **`main` takes a change only as a merged pull request, under a checked-in ruleset no one can bypass (`.github/rulesets/main-protect.json`), and a weekly report compares the live repository settings with the checked-in ones.**
- **CI's supply chain is pinned: actions by commit SHA, workflow containers and image bases by digest, with secret scanning, push protection, dependency review, and a checked-in list of the write permissions a job may hold.**
- **A release builds and smokes every artifact once, through `release-artifacts.yml`, and records each in a digest-bound manifest with what built it: the runner image, every action by SHA, every base image by digest and the toolchain. The images it pushes are the layouts it smoked, and the weekly rehearsal runs the same build.**
- **A release tag is created only by the release controller's App, through `release-tag.yml`, and only for a `main` commit whose own push run is green.**

## [0.2.6] — 2026-10-22

The app's redesign. Home is what needs you, what is running and what finished, and starts a new thread from one line. Everything waiting on you is one list, which Home, the phone companion, the menu bar and the new desktop buddy all read. The buddy is one orb that stays where you put it, with what it says on a card beside it, and it is off until you turn on Show Buddy. The sidebar shows every destination and keeps its place, and a chat gets a Session Map rail, an Activity rail and a side pane that expands, moves and remembers its side. Loops and code sessions read like chats. No upgrade step is needed.

### Added

- **A chat's Session Map can move with PersonalClaw's own audio: turn on Settings › Speech & Transcription › "Session Map reacts to audio" (off by default), and the question whose reply is being read aloud, or whose answer has audio or video playing, shows as playing, and the newest message as listening while your microphone is on for dictation or hands-free voice, each named for screen readers and drawn thicker, with a line that moves with the sound. It never opens the microphone itself, measures only while the map is on screen, and keeps nothing: one loudness level a frame, read and dropped in the page. With reduced motion the marks hold still.**
- **A chat's Session Map is a navigation rail you can read at a glance and move through quickly: it appears once a chat holds four of your messages, each message a short line that is longer and in the accent while its exchange is on screen. Pointing at a line grows it and its neighbours with it, and opens one preview beside it: the message, the start of the reply, what the reply did (its first two tool calls or errors, and how many more) and the message's time. A click jumps there smoothly; pressing and dragging along the lines scrubs through the conversation, jumping as you go. ⌥↑ and ⌥↓ move between your messages from anywhere in the chat, the composer included. Messages can be bookmarked from the preview, or from the phone's map, and show a dot on the rail; the gateway keeps them, so every window and the phone show the same ones (`PUT /api/chat/sessions/{session}/bookmarks`). On a phone the map is a list of 44 px rows with the same lines, bookmarks and what is on screen. The rail does no animation work at rest, under reduced motion or in a hidden window.**
- **Hands-free voice shows the 64 px orb above the draft: listening while the microphone hears you, and the turn's own phase the rest of the time, muted while a reply is spoken, transcribing, or between segments. In an empty chat it takes the place of the chat's own orb, and under reduced motion it is one still frame.**
- **The buddy playground, at `#/buddy/playground`: the desktop buddy's state machine and orb, played with made-up work before the buddy ships, with a control for every input, a clock that fires its timers, an event log where an answer is written and never sent, a scripted day to play at speed, pause or step, and every pose at four sizes; it reads nothing from the gateway, and nothing links to it but its address.**
- **The helpers a step starts show under that step, inside the turn that started them: each with its task, its agent and whether it is running (with its latest call), done, failed, stopped or not started, read again after a reload, and with a Stop while it runs; a stopped helper reads Stopped, not failed. The Activity panel's Subagents tab still lists them all.**
- **Everything waiting on you is one list, `GET /api/waiting`: approvals, an agent's questions, a loop's question, merge and conflict, a workflow run's gate, an automation's parked action, a browser grant, a plan review and a control-bridge confirmation, each with its brief in its source's own words, what answering it lets happen, how long it has waited, until when it can be answered and the route its own source answers it through, by consequence and then age; an app reads it only when its manifest declares the route, and is handed no way to answer an item.**
- **The waiting list says when it moves: one `waiting_changed` frame per 150 ms window, carrying nothing, rings on the socket as soon as anything waiting on you is asked or ends, so a page or an app re-reads `GET /api/waiting` instead of polling it; an app hears it only when its manifest declares that route.**
- **An app can name the two lists as core features it needs: `waiting-list` for `GET /api/waiting` and `running-list` for `GET /api/running` (`personalclaw.sdk.features.WAITING_LIST`, `RUNNING_LIST`), so an app that reads them is refused at install on a PersonalClaw built before them instead of reading nothing there (an SDK addition no app has to change for).**
- **An answer lists its sources under it, each numbered beside its link in the text: only the links it cites that its own turn retrieved (a web search's result or a page a fetch read), by the title they came back with. A link the model wrote from memory stays a plain link, and showing the sources fetches nothing. The Activity panel's Links tab is now Sources and lists the chat's.**
- **A chat's Activity rail is its session inspector: a slim column of sections you open, fold and move, kept as you left them, with Environment (where the chat works, and Change opens the composer's Execution Boundary), Context (used, free, what fills it, Compact), Connectors (the ones that need you first, with Reconnect and the Tools page for a sign-in), Outputs (the artifacts it saved and the files it wrote), Files, Sources, Background tasks (its helpers, runs and loops with how long each has run and its Stop, and the ones that just ended) and the side question. An output, a run or a helper opens in a tile beside the thread under its own address, and closing the tile or the rail stops nothing.**
- **An artifact a turn saves shows as a card under its answer, by the name it was saved under, and opens beside the conversation or in the Library.**
- **A chat whose model call is retried, moved to the next model of its chain, sent again after its agent's connection was lost, or held behind other calls on a busy local model says so as it happens: "Retrying (2 of 2)", "Trying <model>" or "Waiting for <model> · 1 ahead", with why and when, and goes back to thinking when the retry or the model starts.**
- **A chat's plan gate says how the approved plan runs: Approve & run it keeps today's behaviour, and its menu adds "Approve, and run it in a fresh chat", a new chat in the same project and folder, as private as the planning chat, whose only message is the plan, which the gate opens; the planning chat says where the plan runs, and only you can choose it (#3821).**
- **A new chat can start a goal loop: type `/goal` and the task, or choose Start a goal loop in its + menu, and the draft goes to the loop composer as a goal loop's task, with the chat's project.**
- **Mission Control, the phone companion and the menu bar read everything waiting on you, not approvals alone: a workflow's gate, a loop's question and every other kind are listed (Mission Control's Needs approval and Your turn lanes, the phone's first section, in the list's one order, each with its text) and counted (the menu bar's "N waiting on you", which opens Mission Control), and a card past answering says so and keeps nothing that could still send.**
- **The menu bar's ● Listening shows for every capture, not only the push-to-talk shortcut: the composer's dictation, hands-free and the Knowledge recorder each say when they hold the microphone, every PersonalClaw window and your open pages hear it, and it clears when the window that captured closes or crashes.**
- **A comment on a change in a code session's review pane reaches the agent as guidance for its next step, quoting the lines you selected in the diff and naming the task whose work touched the file; once the session has ended it opens a new chat about it. A comment is sent only by Send, and an unsent one, there or on a chat's plan step, comes back after a reload (#3821).**
- **Home starts something from one line: type it at the top and press Enter, and a new thread opens with it as the first message. An ask that takes words (a run waiting for text, a loop's question, an agent's question) is answered from its detail with a typed line, under the last few lines of the conversation it came from. And Home can show one of its groups at a time, kept per browser, while the toolbar badge still counts everything that waits on you.**
- **The buddy has its own window, off until you turn on menu bar → Show Buddy: at the top centre of the screen just below the menu bar (below the notch on a notched Mac) until you drag it, then where you drop it, kept for each display and there again after a restart; it never takes your focus, clicks pass through everything but the buddy and its card, it is kept out of screen sharing and screenshots, and while hidden it schedules nothing and opens no connection of its own.**
- **Whether you have seen a chat is kept by the gateway, so every window and the phone agree: a chat whose reply you have not seen is marked unread in the sidebar, and its mark clears everywhere once the chat is in front of you (its page visible and its window focused, so a chat open in a background tab stays unread). Each row of `GET /api/chat/sessions` says `attention: {unread, needs_you, your_turn}`; `POST /api/chat/sessions/{session}/seen` and `POST /api/chat/seen` mark one chat or every chat seen, for you alone, and no app is told when you read the chats it started. The sidebar shows one mark per chat, waiting on you before running, failed and unread, and a helper waiting on your approval is named on its chat's row.**
- **A code session whose run has ended offers Commit in its header: it commits every uncommitted change in the session's workspace with the message you write, as git is set up to commit there, and pushes nothing. Open PR is not offered: no app opens a pull request yet (#3821).**
- **⇧Esc marks every chat as read: every unread mark in the sidebar clears, on every window and the phone, while a chat with something waiting on you keeps its mark. The palette lists it with its key.**
- **The buddy shows what your agents are doing, and asks only when something needs you: `#/buddy` shows the work running, then one request at a time in the waiting list's order, and it never answers without your click or key press, each answer going to the request's own route. It shows nothing while Buddy status, or its window's surface, is off, as `GET /api/buddy/policy` says.**
- **The buddy's settings have one home, in the gateway's config: Buddy status (`buddy.show`, off until you turn it on), which surfaces show it (its window, its tray and dock faces, its alerts' notifications) and how long you are away before it steps back. `GET /api/buddy/policy` answers all of it with the notification posture its alerts follow (muted, in quiet hours now, whether an alert may interrupt, and when that next changes), so every window and every machine follows one answer; it is yours alone, and a change rings your windows once (`buddy_policy_changed`) to read it again (`AppConfig.buddy`, an SDK addition no app has to change for).**
- **The buddy follows the desktop: drag it to float or dock it, rest the pointer on the top edge to make a docked buddy peek, and over a full-screen PersonalClaw window it shows only requests, as a quiet peek.**
- **Settings → Buddy: Buddy status, which surfaces show the buddy and when it steps back, each saved as you change it, with the notification posture its alerts follow and whether your system asks for reduced motion, shown with where to change them. In the desktop app it also says where the buddy sits on this computer, docks a floating one, and keeps it out of screen sharing and screenshots. It follows a change made in any window.**
- **The buddy can be hidden for an hour or until tomorrow, from its own menu or the menu bar, and it steps aside while you are away (three minutes idle unless its absence time is set otherwise, or a locked screen), saying what happened when you are back.**
- **With Show Buddy on, the menu-bar icon is the buddy's still orb for what is happening (idle, working, needs you, error, listening or offline), the menu's first line and the tooltip say the state in words, and on macOS the dock icon shows the needs-you orb while something waits on you; the menu no longer shows a bare count beside the orb.**

### Changed

- **The buddy is one orb of one size that stays where you put it, and what it says is on a card beside it: one line while work runs, the full card for an alert or a click, opening on the side of the orb that has room and never covering it. Nothing the buddy shows moves the orb or changes its size; its state is in its dots, its badge and its wash. The playground's tabs play it this way (#5216).**
- **Opening the sidebar, or the phone's navigation drawer, puts focus on the row that last had it (else the thread the page shows), and closing it puts focus back on its toggle, so focus never falls to the page; neither takes focus from a field you are typing in.**
- **The sidebar comes back to where it was scrolled after a reload or a collapse, as it already kept its width, its open state and each project's disclosure; when that place would hide the thread the page shows, it scrolls just far enough to show it.**
- **While the gateway isn't answering, the sidebar's threads say Offline, keep the threads it last listed and offer Retry, instead of saying the read failed or that there are no threads.**
- **A project's page lists its threads beside its detail: its chats, goal loops and code sessions as the sidebar lists them under it, each with its mark (running, waiting on you, failed), and a click opens the thread at its own address.**
- **Collapsing the sidebar and opening it again keeps what you typed in its search, and the threads it found; a reload starts with an empty search.**
- **Triggers and workflows are one Automations list, with next run and last result: one sidebar row whose list puts what needs you first (a failed last run, a missed run, a change waiting for your Allow), then what runs next, soonest first, then the rest by name, the order `GET /api/triggers` states; each row says where it reports, the automation and the run you open are in the address, and `#/triggers` and `#/workflows` open inside it (#3816).**
- **What an agent is doing is painted in one tone per phase on every surface: Agent World's working agents are coral, not green; a loop or a workflow run waiting on your answer is info and one waiting on your OK warn; queued and held work is coral; a stopped or cancelled loop or run is ok; and the Inbox's Needs you, the Projects board's needs-you group and the notifications read the same table, so a state looks the same wherever you see it.**
- **On the Automations page, a run that started a workflow opens that run's live card, the same one its thread and the chat's Activity open, and it stays open while the run finishes (#3816).**
- **The sidebar shows every destination to everyone, under its sections. The starter set a new install began with is gone, and so are its Everything row and the Show every surface switches in setup and Settings › Design.**
- **A goal loop's page ends like a chat: a thin strip with the cycles it has used ("cycle 4/10", or "cycle 4 · ongoing") and its Start, Pause or Resume and Stop, and under it a composer that nudges the next cycle, always open while the loop runs. The header keeps Rename, the link, Delete and Details.**
- **The pane beside a chat or a code session expands over the work and collapses back, moves to the other side by pointer or by a keyboard move mode that says its preview, its placing and its cancel, remembers the side for that page, and closes on Esc; none of it touches the work (#3821).**
- **A code session opens with its review pane on its first uncommitted change, beside the editor, and the pane lists every uncommitted change to step through; a review you close stays closed when the page reloads (#3821).**
- **A loop reports as you ask: the loop composer's Reports offers a note each cycle, only its outcome, or only if it gets stuck or fails, and the strip above the loop's composer changes it while the loop has cycles ahead; a new loop sends only its outcome unless asked, a loop you already started keeps its per-cycle notes, a loop waiting on you still raises its Inbox item whatever the choice, and a general loop reports as its workflow run does, so it is not asked.**
- **A goal loop's or code project's Plan Review opens in a pane beside its planning walkthrough, which stays on the page saying the plan is ready, instead of replacing it; closing the pane only hides it, and the walkthrough offers it back (#3821).**
- **A loop a chat started is one compact card in its thread, where the chat first names it: its name and status, its kind, cycle, running time and agents, a phase matrix that says each stage's or cycle's state in words (done, running, paused, stalled, failed or to go), and what it needs from you while it waits. Its Details opens the loop beside the conversation, with its strip (Start, Pause or Resume, a two-step Stop, offered as its route accepts them, and how it reports), its stages, sub-goals and latest cycles; closing that stops nothing. A run-backed loop's page offers what its run's route accepts.**
- **A loop's cycle opens in a pane beside its thread, where it used to replace the Details list: the list stays, with that cycle marked, so the next is one press away, and the address (`?details=1&sel=cycle-N`) opens it again. The Findings Log and the returns per cycle still open in Details; closing the pane stops nothing.**
- **Home is what needs you, what is running and what finished: Needs You lists everything waiting on your answer, most consequential first and then oldest, each answered from its card; Running Now lists each piece of live work with its phase and its last update; and Recent and completed lists what just finished and your latest threads. A selected item opens beside them, or in their place in a narrow window. One badge in the toolbar counts what waits on you on every page, View › Overview keeps the Agent world, the live views, tasks, Discover, pinned artifacts and recent activity, and `#/mission-control` opens Home.**
- **Work incident mode holds says what moves it again: "Held until incident mode is off", on Home, the phone, the menu bar and everywhere else that lists what is running.**
- **A loop's page says its Mode, Attended or Unattended, in the strip above its composer, as a chat's composer says its permission mode, with what the Mode means on the word; the loop's detail tile beside a chat says it too.**
- **Alert notifications show the buddy's still orb and one line, and are silent: an approval, a question or an error raised as a desktop notification carries that alert's still orb as its icon and the buddy's own line of what changed ("Chat “Release notes” needs your OK: shell.run", at most 120 characters), opens the buddy when clicked (or, with the buddy off, the item it is about), offers no answer buttons, and makes no sound. Every other desktop notification still sounds as before, and whether one is raised at all is decided as before: your rule's Desktop tick, mute and quiet hours.**
- **The menu bar and the buddy hear a change the moment it happens, over one connection the app holds to its gateway, instead of the menu bar asking every five seconds; a hidden buddy comes back only for something that may interrupt you now.**
- **A colour scheme, a dial or a personality chosen in one window is the look of every open window at once, the buddy's included, as the light and dark mode already was; the sound-cue switch shows what another window set.**
- **The phone companion shows everything running and waiting with the buddy's orbs: each row has the buddy's orb for its state, its kind of work's glyph, the one line the buddy would say ("Release notes needs your OK: Bash", at most 48 characters) and its exact phase, with what waits on you first, in the one order, and then what runs.**
- **A tap on a phone companion row gives that one piece of work the screen: the buddy's card for it, with its orb large, its exact phase, its steps as they happen, its approval or question answered with the same controls on its own route, and Open in PersonalClaw; a push's link opens an approval there, with focus on the card and never on Allow, and the orb moves between the two views (instantly under reduced motion).**

### Fixed

- **After a restart, work that runs again leaves Home's Interrupted rows in the same moment it shows as running, instead of reading as both for a frame.**
- **All tasks opens again for someone whose sidebar still shows the starter set: the visit kept re-pinning Tasks, which reads back as Projects, until the page stopped with an error.**
- **A link to setup on a home that has finished it opens Home, and Back from there returns to the page you followed it from instead of bringing you back to Home.**
- **Only you answer what waits on you, at every door: an app whose manifest declared `/api/browse` could approve a browser grant, and an agent's tool could answer the question it asked you, approve the plan it drafted, or answer a loop's question, merge, conflict, plan step or launch. Each is now refused, as an approval always was.**
- **Approval pings now honour mute and quiet hours: under mute, inside quiet hours, or with the Approval needed rule set to a badge or the digest, an approval no longer wakes your phone, asks on the channel you chose for approvals, or raises the dashboard's toast and sound; it waits in the list and every count, and the chat's own channel still shows it. Everything waiting on you says whether it may interrupt you now, decided once.**
- **A docked side panel no longer runs a pixel past the window's edge, and slides in from it as it opens and closes; a helper opened beside the conversation after a reload is named by the task its call gave it.**
- **A permission prompt's Deny and its Destructive chip are readable in both themes: the danger red is the same hue, a step darker in light and a step brighter in dark, and meets 4.5:1 on its tint over the card on every page ground.**
- **Plan Review's stage title, condition and task fields are named for a screen reader by their stage and task, where only a placeholder named them (#3821).**
- **A chat's Background tasks lists the loops and workflow runs it started, as it lists its helpers: a loop records the chat it was made for, a loop a chat's helper makes included, and each row names that chat; a loop opens beside the chat with its strip, a run as its run. An agent reads its own chat's loops and runs, and an app the ones its own chats started, and no other.**
- **The buddy keeps drawing while a screen saver, a sleeping display or a window above it covers it. macOS reported the covered window as hidden, so the buddy drew nothing and came back as a fresh page, and an approval that had just arrived could be gone for seconds (#3832).**
- **⌘Enter (Ctrl+Enter elsewhere) approves only in the window that has focus: with focus left on the buddy's approval card after you switched to another window, a key that still reached the card approved it (#3832).**

## [0.2.5] — 2026-10-22

A patch release on 0.2.4. A new install can add `bedrock-models`, and every other app built on
botocore, again: PersonalClaw keeps python-dateutil below 3, as every botocore requires, where
python-dateutil 3.0.0, released 2026-10-21, reached fresh installs. An Attended loop that asked you
a question no longer takes a paid worker turn at every idle interval while it waits, and no worker
turn starts for a loop at its cycle cap, deadline or cost budget. It installs over 0.2.4.

### Fixed

- **A new install can add the Amazon Bedrock app, and every other app built on botocore, again: PersonalClaw keeps python-dateutil below 3, since every botocore requires that and python-dateutil 3.0.0 (released 2026-10-21) reached fresh installs.**
- **A loop waiting on your answer spends nothing: an Attended loop whose worker asked you a question kept taking a paid worker turn at every idle interval while it waited, and the turn that asked was asked again for a finding. No worker turn starts while a loop waits on you, is paused or held, or is at its cycle cap, its deadline or its cost budget, in any state, so a loop capped at three cycles no longer reads "cycle 4/3".**
- **On the phone, each loop's Send nudge button names the loop it sends to, so a screen reader can tell one loop's nudge from another's.**
- **While Sync agents or Re-probe MCP servers is running, its row in the list's More menu says so and when it can run again, instead of only dimming.**
- **Home no longer asks for an animation frame each time one of its reads answers while you leave it be, from its buttons or its Discover deck: each button re-made its pointer sheen's subscription on every render, whether or not it drew the sheen, and the deck's cards measured themselves on every render rather than when one moves.**
- **A permission or task mode pick the gateway doesn't answer in 15 s now says so beside its control and lets the next pick through, instead of holding every later pick until a reload; and a pick that reaches the gateway after a newer one changes nothing; a refusal stays beside the control until you open it or pick again.**
- **An approval behind an open dialog no longer answers to ⌘Enter (Ctrl+Enter elsewhere), even while the browser still reports focus on it, and Escape in a dialog an approval opened closes that dialog's detail and leaves the approval's second confirmation as it was.**
- **With Bounciness at 0 (Settings → Design → Motion), nothing springs past where it lands: quick controls and the few playful moments still overshot a little there.**
- **When a message is sent, the composer's Send button pops once as it turns into a check: the pop asked a spring for three steps, which a spring cannot take, so it failed and never played.**

### Added

- **A chat's Context view lists what fills its context window, part by part: instructions and tools, memory and profile, attached files, the conversation and tool results, each with its tokens, its share of the window and the action that frees it (Review tools, Review what's recalled, Compact now), counted by the gateway where the request is assembled, and "not measured" for a part it doesn't count (an agent CLI's own history); `/context` prints the same list in the chat.**
- **`GET /api/running` lists everything running now (chats, helpers with queued ones marked, goal loops, workflow runs, automations' fires and webhook turns), each with its phase, what it is doing, which agent is doing it and what waits on you for it, with a short just-finished tail and a count at `/api/running/count`; an app that declares the route reads only the work of chats it started.**
- **A `running_changed` frame says the running list moved, at most once every 150 ms, naming the work that moved and nothing to render, and never for a streamed chunk or a running turn's liveness re-send; an app hears it only for work in chats it started.**
- **A pending approval says where it is answered: the work its session runs, a run's step and a room (`work`, `step`, `room`), on its registry row, its frame, its Inbox row and the note an unanswered one leaves, so the nudge, the Inbox and a loop's, a run's or a room's page link to it and claim it from those, and none reads the session key's shape.**
- **Switching a long chat (50,000 tokens or more) to a model that may cost more asks first, with what the next reply's re-read costs on each model at your prices; once you answer Switch, that chat doesn't ask again.**
- **A temporary or incognito chat's thread wears a faint tint, from the moment the mode is picked for a new chat to the chat's end, so the page itself says the chat is private, not only the Execution Boundary control and the notice above the composer; a kept chat has none (#3808).**
- **Settings › Chat › Keep my question in view (off by default): while a reply taller than the window streams, the thread pins a one-line banner with your question's first line, and a click scrolls back to it; it leaves once the reply settles or the question is back in view.**

### Changed

- **From 80% of a chat's context window the composer's warning line offers Compact now; the status line says when live updates are reconnecting instead of showing a context reading that may have gone stale, and a chat that reconnects reads its context again, so a compaction missed while the link was down shows; the Context view labels each reading in words, near the limit included, and an unknown context window reads as unknown on the status line.**
- **A chat's context and cost wait behind the composer's Context control until you open it: the model pill no longer wears a context ring and the chat header no longer carries a cost chip, so a started chat with nothing else to say keeps a one-row header. Opened, the control says how full the context window is (or why that isn't measured) and what the chat has cost so far, and a switch pins that reading to the status line, kept in this browser; from 80% of the window the composer says how full it is in a line of its own.**
- **The menu-bar item lists everything running now, as Mission Control does: each entry says the work's name, its phase, what it is doing and when that last changed, says when it is blocked or waits on you, and opens the work where it runs, and the menu says what just finished or failed, what a gateway restart interrupted, when nothing runs or the list cannot be read, and keeps the last entries it read while the gateway is away.**
- **Settings stays at the foot of the sidebar while the rest of it scrolls, so in a short window it no longer sits in the sidebar's edge with its focus ring cut off.**
- **A new loop's Mode (Attended or Unattended) sits beside the loop composer's input as its Execution Boundary control, with where the loop will work, the sandbox its commands run in and the network its work reaches; it left the page's header.**
- **Mission Control's Working lane and Agent World show one list of everything running now, the one `GET /api/running` serves: each Working row has the work's name, its exact phase as text, what it is doing, the agent doing it, its last update and a link that opens it, says when it is blocked (queued for a slot, retrying, or waiting on a busy model) and how much waits on you for it, and under the rows sits what just finished or failed and what a gateway restart interrupted (told in a browser tab whose rows were current as the gateway went; the desktop app reloads its window on a restart, and its menu bar says what was interrupted); a long list shows its first 25 rows and the rest a press away, and the lane says when it is reconnecting. Agent World paints helpers, workflow runs, automations' fires and webhook turns too, paints a blocked one apart from one at work, and paints a loop's workers as their loop, never as chats of their own.**
- **The phone's Running section (`#/companion`) lists everything running now, the list Mission Control reads, not only loops: each row has the work's name, its exact phase, what it is doing, the agent, when it last changed and a link to it when a page opens it, a loop keeps its Pause, Nudge and Stop, and the loops you can still steer that are not running, a paused one among them, are listed under the rows; under them, what just finished says how it ended, work a gateway restart cut off is listed as interrupted, as in Mission Control only when the rows were current as the gateway went (not after the page slept through the restart, nor, across a network, when the gateway came back more than two minutes after the connection dropped), and while the connection is down the section says its rows may be out of date.**
- **On a phone the composer's footer keeps two rows: `+` and the agent-and-model pill beside Send on the first, the reply style, task mode and Execution Boundary on the second, each pill shortening its label rather than wrapping, so the composer is no taller than it was before the footer took the Execution Boundary control (#3808).**
- **A project's tasks are a view of the project: its page switches between Overview and Tasks, the task list and board held to it; the sidebar drops its Tasks row, and All tasks, every project's, is a ⌘K row and a control on the Projects page, at `#/tasks` as before.**
- **An empty Knowledge, Memory, Triggers, Workflows, Agents, Skills or Apps page shows one Discover tip under its own empty state, for another page, with its link and its dismiss, and the end of first setup shows one too; a tip dismissed there is gone from Discover as well, and with Discover off or nothing left in it, no tip shows.**
- **The sidebar has no Terminal row: the terminal is the drawer on every page (⌘J or ⌘\`, or the corner's toggle), and its full page stays at `#/terminal`, the drawer's Open full and a ⌘K row.**

## [0.2.4] — 2026-10-21

A patch release on 0.2.3 that fixes a critical heap overflow in Pillow's JPEG decoder, eight more
Pillow advisories, and certifi's trust in root certificates whose intermediate keys were
compromised. PersonalClaw now requires Pillow 13 and certifi 2026.10.19 or newer, so any update
installs them, whether pip or uv made the install, and the gateway image and the desktop app ship
them.

The dashboard starts its new layout: agents, skills, tools, prompts, apps, Learning and the Store
are tabs of one Capabilities page, Knowledge, Memory, Files and Artifacts tabs of one Library, and
notifications a filter of the Inbox; the sidebar lists your chats, goal loops and code sessions
under their projects, the gateway's connection sits in a status line at the bottom of the window,
and an Execution Boundary control beside the composer shows where the next turn may act. Every old
address still opens.

After upgrading, update `bedrock-models`, `anthropic-models` and `openrouter-models`, and
`design-critique` if you have it, in Capabilities → Apps: an older model app declares no reasoning
levels, so its chats run at Default effort until it is updated, and an older `design-critique` asks
for a Pillow below 13, which holds up every app install that has Python packages to fetch. It
installs over 0.2.3.

### Security

- **PersonalClaw requires Pillow 13 (`Pillow>=13,<14`), which fixes nine advisories in its JPEG, GIF, TIFF, PDF and EPS readers, its TIFF writer and its morphology code, a critical heap overflow in the JPEG decoder (GHSA-8g5g-8vmr-9782) among them: any update installs it, and the gateway image and the desktop app ship 13.0.0.**
- **PersonalClaw requires certifi 2026.10.19 or newer (`certifi>=2026.10.19`), which no longer trusts root certificates whose intermediate keys were compromised (GHSA-6q48-6c7w-9gw2, critical): any update installs it, and the gateway image and the desktop app ship it.**

### Added

- **The sidebar lists your chats, goal loops and code sessions under their projects, with No project last, below New thread and a search that narrows them by name, both of which stay at its top while the threads scroll under them. Within a project, pinned threads come first and then the most recently active, a goal loop or a code session by when its newest cycle ran, which each `GET /api/loops` row says (`last_cycle_at`); each row says when it is running, waiting on you or failed, and a thread starting, waiting or failing, or a worker's turn under way, never moves its row. ⌘1 to ⌘9 open the threads the sidebar shows, top to bottom, where they opened the chat list's. The thread the address opens is the one lit and scrolled into view, so a reload, Back or a copied address shows the same one, and on a phone the sidebar's drawer holds them too.**
- **⌘⇧E shows a chat's working folder beside the conversation, and a click on a file opens it in the chat's file peek; a chat with no working folder says so.**
- **A code block, a diff or a table in a reply opens beside the conversation from its own Open beside, in a split you can resize that keeps its width; the address names the open block, so a reload, Back or a copied link opens the same one, and a narrow window stacks it under the conversation. A diff under review in a code project stacks the same way.**
- **Settings → Design → Motion has a slider for each animation length, the short, fade, medium and long transitions and each loop's cycle, and every animation takes its length from one of them: while a reply runs, the composer's Stop button turns a thin arc at the Loading sweep's pace, still while the reply waits for your OK or your answer and with reduced motion on.**
- **A chat's task mode is in its address (`?mode=plan`), so a reload, a copied address or a `personalclaw://` link opens a new thread in that mode, and an existing thread keeps its own, so an address never changes how a chat runs; a link into a new thread that is already open moves it to the link's mode with its approval back to Normal.**
- **A code project's cockpit opens a diff in a pane beside the editor instead of over it: resize it by its edge or the arrow keys, it opens at the same width next time, and closing it puts the keyboard focus back on the change you opened it from. The cockpit keeps its review in its address: the Files or Changes tab, the file, diff or commit it shows and the open task, so a reload, Back, a copied address or a `personalclaw://code/<id>` link opens the same review, and a link never steers, queues or runs anything.**
- **On macOS the desktop window's controls sit in the strip above the sidebar, and the sidebar takes the system's translucent material while the page stays opaque; with Reduce transparency on, or on Linux, the window stays opaque.**
- **Write reply styles of your own in Settings, and let an app add styles only when it holds the new `replyStyles` permission; a new chat asks once how you like things explained, and keeps your answer as a pinned preference.**
- **⌘K has Start a loop, so every top-level page is one search away, and a link to an address the app has retired, such as an artifact's link from before artifacts had their own page, opens the new page straight away instead of passing through the old one.**
- **Helpers, goal loops and workflow runs say what they are doing in the same phases a chat's turn does, on the `work_phase` frame: waiting to start, the step they are on, waiting for your OK or your answer, and how they ended. An app hears a helper's only for a chat it started, and no app hears a loop's or a run's.**
- **A model app on a wire of its own can ask whether a model takes adaptive thinking, by the rule PersonalClaw's built-in Anthropic-compatible client uses: `personalclaw.sdk.model.thinks_adaptively` and the `adaptive-thinking` core feature (an SDK addition no app has to change for; `bedrock-models` can use it in place of its own copy of the rule).**

### Changed

- **Agents, skills, tools, prompts, apps and Learning are tabs of one Capabilities page, with the Store a tab of its own: one sidebar row in place of six, under Platform between Terminal and Workflows, and each tab at the address it had, so a bookmark, a reload or a `personalclaw://` link opens the tab it did, ⌘K goes to each tab and to Add a tool server, and `personalclaw://capabilities` opens the page. Every tab but Learning, which keeps its page, lists its items in name order, tool servers included, with a sort control that names the order it shows, beside the selected item's detail, where Permissions says what the item may do, or shows the detail in place of the list, with Back, when the page has under 840 px beside the sidebar, and collapsing or expanding the sidebar switches the layout at once. A tab's header holds only its Add (Install on the Store): syncing and exporting agents, Re-probe MCP servers and Manage Sources are in the list's More menu, and Proposals is a view of Skills.**
- **Knowledge, Memory, Files and Artifacts are tabs of one Library: one sidebar row in place of three, and Memory leaves Settings for its tab at `#/memory`, where an old Settings → Memory link still lands on the view and the record it named. ⌘K and a `personalclaw://library` or `personalclaw://memory` link open them, and Knowledge's item list is All items, whose shelf row starts with No shelf.**
- **Notifications are a filter of the Inbox: Show › Notifications lists the feed, with its unread and per-kind narrowing, and the bell, ⌘K's Notifications and an old `#/notifications` link open it there.**
- **The gateway connection sits in a thin status line at the bottom of the window instead of the top-right corner: a still dot while connected, and while not, the state in words with when the gateway was last reached. A banner over the page follows once the connection has stayed lost for 2 seconds, System status opens from the line, and focus mode hides it while the gateway answers.**
- **One Execution Boundary control beside the composer shows where the next turn may act before it runs: the permission mode, the working folder, whether its commands run in this computer's sandbox, the network it reaches and the memory mode; the permission mode, the folder and a new chat's memory mode are changed there, a mode the gateway refuses stays as it was with its reason, and the task mode sits beside it, so the chat header keeps Share, the Session map, Activity and its `…`.**
- **The composer has one pill for the agent and the model, with a reasoning effort under the chosen model only for a model that declares its levels, Xhigh named Extra high; a switch to a model without the chat's level sets it back to Default and says so.**
- **A model's reasoning levels are the ones its provider app lists for it, and where the app says nothing of the model, the ones PersonalClaw's built-in Anthropic- or OpenAI-compatible client sends it (`personalclaw.sdk.model.wire_efforts`, the `model-efforts` core feature): `bedrock-models` from 0.1.20, and `anthropic-models` and `openrouter-models` from 0.1.7, list each model's levels, and an older copy lists none, so the composer offers no effort for its models until you update it.**
- **A chat's turns read in one centred column 768 px wide, whatever content width you picked; the content width still sets the other pages and the composer.**
- **Navigation and sending are instant; motion is kept for panels and moves, and the orb at the head of a reply paints at most 30 frames a second, as the buddy's dots do: the same drawing for less CPU.**
- **A finished turn's folded steps say how long the turn worked, "Worked for 1m 19s · 12 steps", by the time the gateway measured, after a reload too, where they said only how many steps there were, and they no longer list the tools the turn used.**
- **The terminal drawer's Open full opens the session the drawer shows on the Terminal page, rather than the page's first session.**
- **CI: `make gate` reuses a job's earlier clean pass on the same tree, inputs and machine, for the jobs whose class allows it, and says which job it reused and from which commit; `--no-reuse` runs every job.**

### Fixed

- **A native chat runs at its stored reasoning effort only when its model declares that level, read as the composer reads it, also for a turn sent through the API or another channel with no composer open; on Auto, or on a model that declares no levels, it runs at Default and the composer says it set Default, and setting a level the model doesn't declare is refused, naming the model and the levels it declares.**
- **A model on an OpenAI-compatible provider whose id has `o1`, `o3` or `o4` only inside another word is no longer sent a reasoning effort, and Xhigh reaches an OpenAI reasoning model as High, as Max does.**
- **Filled icon buttons such as the composer's send and stop, a page header's primary and danger actions, and an app's primary header action show their keyboard focus ring in the page's ink colour, like the primary and danger buttons, where the coral ring matched the button's own colour and could barely be seen.**
- **Workflow run and step times, on the workflow pages and the chat's workflow card, round to the whole second before they split off the minutes, so 119.6 seconds reads "2m 0s" where it read "1m 60s" and 59.6 seconds "1m 0s" where it read "60s"; a time under half a second reads "under 1s" where it read "0s".**
- **The gateway and web images build their dashboard once, on the build machine, instead of under emulation for arm64.**
- **The README, the security policy, the security model and the threat model say what the audit log's integrity check catches, an entry edited in place, and what it does not, an entry deleted from the file; they called the log HMAC-chained and tamper-evident.**

## [0.2.3] — 2026-10-19

A patch release on 0.2.2. ⌘Enter approves only the approval that has keyboard focus, and a delete,
a change outside the chat's folder, a send to other people, spending, or a call to a tool that
doesn't say what it does asks once more first, on every surface. Each reply shows a small orb for
what its agent is doing, focus mode (⌘\) and reading mode (⌘⇧.) clear the screen, and a chat or an
agent can take a terse or a conversational reply style. `personalclaw://` links open the desktop app
on a page and never act. The dashboard API is version 2, so a client built for version 1 is refused.
It installs over 0.2.2.

### Added

- **Focus mode (⌘\) hides the sidebar and side pane; reading mode (⌘⇧.) folds the composer.**
- **A small orb at the head of each reply shows what the agent is doing, and goes still when it needs you.**
- **The chat history's peek shows what a chat's turn is doing with the same orb, a new chat opens on a still orb, and Settings › Design shows every state of the orb in your colours.**
- **A test that holds a population down can list its sites, one per line with a reason, instead of comparing a count with a fixed number, so two pull requests that each fix one site and add another no longer turn it red in whichever order they merge; a line a pull request adds needs a date and a reason.**
- **`personalclaw://` links open the desktop app on one of its pages, from a browser, another app or Terminal; a link only opens a page and never sends, approves or runs anything.**
- **A link that opens a new thread with a prompt puts the prompt in the composer, unsent, also when the app is already showing a new thread, and a link can open a thread's Activity pane or a new thread's Chat history; a link that names an artifact by key is refused, because an artifact opens on its own page.**
- **Pick a terse or a conversational reply style for a chat from the composer, or for an agent on its form.**
- **Settings → Agent defaults → Reply style sets the style every agent uses unless the agent or the chat chooses its own, and the composer's style picker says what the next reply carries, with Show what is sent for the exact text.**
- **⌘Enter approves the approval that has keyboard focus, and a delete, a change outside the chat's folder, a send to other people, spending, or a call to a tool that doesn't say what it does asks once more first; new keys open the palette, sidebar, terminal drawer, chats and what needs you, and the palette lists every key.**
- **A messaging channel's approval prompt no longer answers a call that asks once more first: the channel says the call is waiting, with the link to answer it where it asks.**
- **A tool can declare that it sends to other people or spends money (`ToolDefinition.consequences`); until they declare, the tools of `code-review`, `companion`, `design-critique`, `docs-slides`, `issue-radar`, `notes`, `openai-tools`, `ops`, `research-lab`, `spec-builder` and `web-tools` ask the second confirmation on every call that isn't a read.**

### Fixed

- **A new chat's Chat history button tells a screen reader whether the Chat history pane is showing, where it said the button was pressed.**
- **A chat's Activity button tells a screen reader whether the Activity pane is showing, where it said the button was pressed.**
- **A loop page's Details button tells a screen reader whether the Details rail is showing, where it said the button was pressed.**
- **A chat's row in the chat history follows the chat: it stops saying "running" and shows the new message count when the turn ends, and a chat started elsewhere appears, where the row kept what it said when the page opened.**
- **The code cockpit's Terminal button tells a screen reader whether the terminal is showing, where it said the button was pressed.**
- **`python -m tools.ci rails check` reads every test module of a checkout that sits inside a hidden folder, where it found none and passed, and a tree with no test modules fails the check instead of passing it.**
- **Form fields announce their errors, and the busiest pages use the shared controls.**
- **A shell command that runs a read command or an interpreter many times, such as a long pipeline or a generated script, is checked for credential files in a fraction of a second, where 40 KB took about 13 seconds.**
- **A focused primary or danger button shows its keyboard focus ring in the page's ink colour, where the coral ring matched the button's own colour and could barely be seen.**
- **A shell command that repeats the same steps many times, such as a long pipeline written out again and again, is checked for the files it names in a fraction of the time, with the same answer: a repeated step is read again only when a glob in it lists a folder, where every repeat was read again.**
- **When the notifications can't be read, the bell says so, with a muted mark and Retry in its shade, where it showed no badge, as if nothing were unread, and its shade said "Loading…" for good.**
- **A view switcher that folded into a menu while its header was settling unfolds again once there is room, where it could stay folded for the rest of the visit; and a week view hour with fires is a 44 px tall target on a phone, where it was 24 px.**

### Changed

- **CI's jobs set up uv, Python and Node with one shared step, so the uv release and the setup actions' pins change in one place instead of in every job.**
- **Schemes recolour the code editor and the terminal, where each had fixed light and dark colours of its own; each scheme is one override sheet.**
- **The chat says what its agent is doing as the gateway measures it: waiting to start, thinking, searching your knowledge, the tool it runs, writing, or waiting on your OK or your answer, and a first message on a new chat shows at once.**
- **The dashboard API is version 2, and a client built for version 1 is refused: chat sessions, a chat's detail and a project's chats report the chat's `run_state` in place of their running, stopping, approval and outcome flags, the `work_phase` frame replaces `chat_status` and `turn_steerable`, and a chat's reply style replaces its natural voice (`/reply-style` and `reply_style_*` in place of `/natural-voice` and `natural_voice_*`).**
- **Only approvals, questions and errors interrupt you; a loop's progress after each cycle waits for the daily digest, and every other notification waits in the bell.**
- **`python -m tools.ci verify-check-run` says whether a pull request's posted merge verdict counts: only the merge controller's App's newest run, green, for the exact head and tree it records, so a job of a pull request's own that names itself `merge-verdict` counts for nothing.**
- **The desktop app's icon, menu-bar image and loading mark are the PersonalClaw gradient mark.**
- **CI runs once per pull request push instead of twice: a push to a branch other than main no longer starts its own CI run, so a branch is checked once it has a pull request.**
- **A burst of merges runs the suite once, on its newest commit, instead of once per commit; a commit whose suite was replaced by a newer one stays red, marked "superseded by" that commit.**
- **`make check` and `make gate` run the change and merge tiers' CI jobs on this machine, as CI runs them, and `python -m tools.ci run-job <id>` runs one of them.**

### Security

- **A browse run blanks a frame from a site it may not reach, such as one your egress settings deny, on its own and says so, where it blanked the whole page; in a browser that gives each site its own process, that frame was not blanked at all and stayed in the run's screenshots and took its clicks.**

## [0.2.2] — 2026-10-18

A patch release on 0.2.1. A long shell command, such as one that writes a file from a here-document,
is checked in a fraction of a second instead of holding up every chat while it is checked; an
agent's command that only mentions "push" is no longer refused as one; a message sent while a turn
runs is no longer stopped after 10 minutes; and an answered approval or a Stop takes effect at once.
The default look no longer animates its backdrop, Home shows only what waits on you, and the
machine's telemetry moves to Settings › System. It installs over 0.2.1; a git clone that uv
installed needs uv 0.13.1 or newer to update, which `uv self update` gets.

### Fixed

- **An agent's shell command is no longer refused as a push when it only reads text that says "push", such as a search of your workflow files, or when the word is in a commit, tag, merge, note or stash message given with `-m` or `--message`. A message given in a here-document, and any other git argument or word containing "push", are still refused, and so is a real push unless you allow pushes in Settings → Security.**
- **A long shell command, such as one that writes a file from a here-document, is checked against the shell denylist in a fraction of a second, where a few kilobytes took several seconds and held up every chat while it was checked.**
- **The check of a shell command for credential files takes a fraction of a second on a long command, where 100 KB took about 40 seconds and held up every chat while it ran.**
- **A message you send while a turn runs is no longer stopped after 10 minutes when its turn comes: it runs until it is done, as one sent to an idle chat does, and a turn nobody is watching, such as a subagent's report or a loop's cycle, is stopped only once it has made no progress for its whole limit, saying how far it got.**
- **An answered approval, a Stop or an edit takes effect immediately.**
- **A reasoning effort on a current Claude model over the Anthropic API no longer fails every turn with an error.**
- **With the default look, picking a colour scheme in Settings → Design keeps the UI density, dot shape, arrangement, bounciness and expressiveness you set, where it put them back to their defaults.**
- **The gateway image runs its bundled agent CLIs on Node 24, where it shipped Debian's Node 20, which no longer gets security fixes.**
- **Best-of-n on Claude Haiku 5.5 gets an answer from every candidate, where each one asked for a temperature other than 1 failed: the model refuses a custom temperature, top_p or top_k, so none is sent and best-of-n says so.**
- **The context ring measures Claude Haiku 5.5 against its 1M-token window, where it said no window was declared for the model.**
- **The Nix flake installs 0.2.1, where it was still on 0.1.3, and under it the agent's own tools, app installs and `personalclaw doctor` find PersonalClaw's packages; it no longer offers Intel Macs, where it could not build.**
- **Settings → Updates' release notes and changelog scroll from the keyboard, and a screen reader names each box instead of reading all of it out as its name.**
- **A service from `personalclaw service install` finds `git`, `python3` and every other program where the shell that installed it does, instead of the system's copies first, once it is installed again.**
- **A gateway installed as a service passes Claude Code and Gemini CLI the provider, region and model your shell chose for them, so Claude Code on Amazon Bedrock or Google Vertex AI keeps that provider under the service once `personalclaw service install` runs again.**
- **On a macOS service, `personalclaw logs` also shows what the gateway printed, such as where the dashboard is, as the Linux service's journal does, where a healthy service showed nothing.**
- **A chat open in the dashboard shows its notices as they happen while another client, such as one on the OpenAI-compatible endpoint, streams its turn, not only after a reload.**
- **`personalclaw-client` signs in with the token it is given: it sends it as `Authorization: Bearer`, where it sent a cookie the gateway never reads, so every call was refused.**
- **Knowledge consolidation's background check no longer sends your items to the embedding model: it groups them by the vectors they already have, runs at most once per the minimum hours you set (your own consolidation is never held back by it), and the call log names knowledge maintenance as the caller of the embeddings it makes.**
- **A workflow step inside a fan-out reads the steps of its own item, where it could be handed another item's answer, and a branch in each item takes the case its own item's answer selects.**
- **A step after a fan-out reads every item's result as `{{nodes.<fan-out>.output}}`, and audit-sweep checks each finding with its own verifier shown the target, keeps a finding whose verifier gave no verdict, and hands its fix stage only the findings no verifier refuted, where one verifier judged them all and refuted ones were fixed too.**
- **A browse run whose start page fails to load says so instead of blaming your egress settings, a blocked redirect torn down cleanly no longer ends a healthy run, and a watched source whose browse step could not run says why instead of telling you to change its URL.**

### Security

- **The built-in push rule judges a `git stash push` as the command it is, where a text exception could let a command through that was not a stash push.**
- **An agent can no longer change a security setting by running `personalclaw config` in its shell; your own terminal still can.**
- **A folder holding a `personalclaw` package no longer runs its own code in place of PersonalClaw's when an agent runs a command there, or when PersonalClaw starts an app, the computer-use driver, an evaluation, an upload scan or a restart: that code ran before the sandbox did.**
- **A browse run whose page redirects itself to a site your egress settings deny can no longer read or act on that page when the browser refuses to tear it down, and a refusal that lasts only a moment after the redirect no longer ends the run.**

### Changed

- **The animated backdrop is off by default, so an idle chat no longer repaints every frame: Claw Arcade brings the wave field with its glow, the composer's glowing focus ring and the button sheen, and Retro Terminal brings a still field; if you already use one of them, pick its backdrop under Background in Settings → Design.**
- **Home shows only what waits on you: the header counts approvals, tasks ready and inbox, and only when they are above zero; a "YOLO active" warning stays beside them while every tool call is approved without asking; the shortcut row is gone (its pages are in the sidebar, under "Everything", and in ⌘K); the machine's health moved to Settings › System; and what is holding memory is in Settings › Models.**
- **Updating a git clone that uv installed needs uv 0.13.1 or newer, which `uv self update` gets.**
- **`personalclaw setup` ends by naming `personalclaw service install`, which keeps the gateway running in the background and through reboots, on a Mac or on Linux with systemd.**
- **Every CI job stops at its own time limit, sized from how long it has taken, so a hung job no longer holds a runner for hours.**
- **Closing or merging a pull request cancels its CI runs that are still queued or running, so they no longer hold runners other pull requests are waiting for.**
- **A bare `pytest` in core runs in one process without coverage; `make test` stays parallel, and coverage is `--cov=personalclaw`.**
- **Core's test extra no longer installs pytest-split: the suite's CI shards are whole test files planned from recorded durations, and `pytest tests --shard-list FILE` runs the files one names.**
- **CI builds the dashboard once and runs every browser check in one run, so one failing check no longer hides the others, and a build that does not match the code fails before any check runs.**
- **Every pull request's commits and title are checked for a sign-off that matches each author, no co-author or tool marks on a maintainer's commit, and no marker that would skip CI, and every push to `main` is checked the same way, its committers included.**

### Added

- **Settings → Security can let agents push a branch, each push still asking you.**
- **The app quality check can judge each app's `tested` claim from test results a CI run already recorded (`--results DIR`), instead of running every app's tests again.**

## [0.2.1] — 2026-10-15

A patch release on 0.2.0. On Linux an agent on an agent CLI can save your automations,
callbacks and overview tiles, math is drawn as written again, and a few labels and counts say
what they mean. The release attaches its Linux AppImage, its deb and an SBOM of the wheel, and
its wheel and sdist get GitHub's build-provenance attestation, none of which 0.2.0 had. The
dependencies are up to date, and the updates that close published advisories are listed under
Security. It installs over 0.2.0 with nothing to do first.

### Fixed

- **A release attaches its Linux AppImage and deb: the release's check of the deb no longer fails a good package, which in 0.2.0 stopped the GitHub Release from being created.**
- **A release attaches an SBOM of the wheel, `personalclaw-wheel.spdx.json`, that lists the wheel and every package it installs with, where 0.2.0's listed nothing and was not attached.**
- **A release's wheel and sdist get GitHub's build-provenance attestation even when the GitHub Release cannot be created; 0.2.0's have none.**
- **On Linux, an agent on an agent CLI can make, change and delete your automations, and its callbacks, overview tiles, proposals and model spend are kept, instead of each save ending its PersonalClaw tools with "Read-only file system".**
- **Math in replies and documents is drawn as written again: overlines, underlines, boxed and numbered equations, the ruled lines of an array, accents, a root's index and size changes were missing or out of place, because the math and its stylesheet came from different KaTeX releases.**
- **Filtering Settings → Memory down to one record announces "1 memory", not "1 memorie".**
- **An app's install review counts what its scanner found: "2 findings the app cannot run", and "1 finding" for one.**
- **Settings → External access shows `config.json` as code, not between literal backticks.**
- **`personalclaw doctor` names the credential store "OS keychain", the name Settings → Security gives it.**
- **The API route reference gives each method of a route its own summary, where two methods used to share one line.**
- **A deleted artifact leaves Knowledge's search even when Knowledge is being written at that moment, instead of staying searchable.**

### Changed

- **`personalclaw.sdk.channel.__version__` is part of the SDK as a string, the version of the PersonalClaw an app runs on, and no longer as one release's value, so a new release is not an SDK change (no app has to change for it; `slack-channel` shows it on its Home tab).**

### Security

- **urllib3 moves to 2.8.0, and PersonalClaw now requires at least that release (`urllib3>=2.8.0`), so an update brings an existing install up to it.**
- **PyJWT moves to 2.15.1.**
- **DOMPurify moves to 3.4.17.**
- **Every copy of KaTeX moves to 0.19.0.**
- **source-map-js moves to 1.2.2.**
- **The three copies of undici move to 6.29.0, 7.30.0 and 8.11.2.**

## [0.2.0] — 2026-10-07

The first release since 0.1.3, and its theme is **work that answers to you**. Controls do what
their labels say, and a number nobody measured says so instead of showing `0`. Work nobody watches
(an automation, a loop, an agent CLI, an app) runs only on the approvals, budgets and workflow
versions you gave it, and an app is refused what only you may decide. What someone else brings in,
from a shared thread, a correspondent's mail or a program, can neither use your trust nor become
your memory, and an Incognito or Temporary chat's words are kept nowhere but its transcript. It is
a pre-1.0 clean break with no automatic migration: run `personalclaw snapshot` and read
[Updating](https://github.com/PersonalClaw/PersonalClaw/blob/v0.2.0/docs/guides/getting-started.md#updating) before you upgrade.

### Highlights

- **Updates track releases, not `main` — and the update you get is the one you chose.**
- **Unattended work is read-only by default, and bounded by a ceiling you control.**
- **An approval is a brief, not a name and four buttons.**
- **Cost and context stop lying to you.**
- **Your library is searchable by what is inside documents.**
- **Scheduled automations fire when you meant.**
- **Chat craft: Stop stops, and you can branch, plan and rewind.**
- **A fresh install boots with a working chat provider.**
- **Backups you can step through.**
- **Secrets stay secret.**
- **Apps are honest about what they can reach.**
- **The dashboard stops showing an old number and quietly changing it.**
- **Phone, devices and the desktop shell on Linux and macOS.**

### ⚠️ Breaking changes — read before upgrading

- **Updates.**
- **Timed triggers change the hour they fire.**
- **Existing automations now honour the action denylist**
- **Hooks, cron scripts and app backends no longer inherit PersonalClaw's environment.**
- **Python 3.14 is refused at install time**
- **Config fields removed**
- **`inbound` is renamed `external_access`**
- **API breaks.**
- **State shapes changed with no migration.**
- **SDK breaks for app authors.**
- **Chat's Activity → Index tab is gone**
- **An agent no chat started asks before it acts, unless its automation or loop was allowed to run on its own.**
- **The first start re-embeds your library once.**
- **A webhook takes a token of at least 32 characters, and only from this machine.**
- **An app says what its agent work may use, and its agents approve nothing.**
- **Slack asks you to pair once more.**

### Added

- **A webhook post or callback whose sender names it with an `Idempotency-Key` header fires once: the same name sent again within a week, after a restart too, answers as already received and runs nothing.**
- **`personalclaw.sdk.channel.screen_tool_call` takes what the call is (`tool_kind`, `declared`), so an approval it answers is decided on the command a shell call runs (an SDK addition no app has to change for; `slack-channel` screens with it).**
- **A channel that keeps only the owner its pairing named can say so: `paired_owner`, `forget_owner` and `CANNED_OWNER_PAIRED_REPLY` in `personalclaw.sdk.channel`, and the `paired-owner` core feature. Once PersonalClaw has paired or forgotten a channel's owner, the shared `PERSONALCLAW_OWNER_ID` no longer answers for that channel (SDK additions, used by `slack-channel`).**
- **A model app that reads its provider's own wire reads it through `personalclaw.sdk.model.until_terminal` and declares the `cut-off-answers` core feature, so a stream cut before its answer ended raises instead of reading as complete (an SDK addition, used by `bedrock-models` and the bundled `ollama-models`).**
- **`ActionProvider.hands_config_to_a_run` declares an action that starts a workflow run with its config, and `ActionContext.secret_references` names the secret references its dispatch hands on to that run (SDK additions no app has to change for).**
- **When an agent needs your decision to go on, it asks you a question with options and waits: the question shows as a card in its chat, where you choose, write your own answer or skip it, and as a Needs you item in the Inbox and Mission Control's Your turn. PersonalClaw's own agent asks with its new `ask_user` tool, and Claude Code asks its own questions there too; your Stop withdraws a question still waiting.**
- **An app that reads a model's stream with `personalclaw.sdk.model.closing_stream` declares the `closing-streams` core feature, and a PersonalClaw without it refuses the app instead of failing to load it (an SDK addition, used by `slack-channel`, `code-review` and `issue-radar`).**
- **`personalclaw.sdk.net.open_url` streams a download too large to buffer, every request and each redirect hop asked of the egress guard first, and the `guarded-download` core feature names it (an SDK addition, used by `diarization-onnx`).**
- **An app built for a newer PersonalClaw is refused when you review, install, update or switch it on, and the refusal names what this one lacks: an app lists the core features it relies on in `requiresCoreFeatures`, and `personalclaw.sdk.features` says which this core offers (SDK addition, used by `discord-channel`, `email-channel`, `slack-channel` and `telegram-channel`).**
- **Your agent can search what your earlier chats said (`chat_search`), and a handoff, a standup or a weekly review now looks there too. It never returns the chat you are in, an Incognito chat or a Temporary chat, and from a Temporary chat it searches nothing.**
- **An answer longer than the word limit its agent's own instructions set is followed by a note giving its word count and quoting the instruction. The answer itself is never cut.**
- **The agent reads the calendars in the folders you share: each turn names them, and `calendar_events` lists what is on a day, with repeating events expanded in your time zone and an all-day event through its last day.**
- **A chat channel's approval offers what the chat's approval card offers: Allow once, Allow for this chat and Deny, from the answers core hands over in the approval brief (channel contract change, used by `*-channel`).**
- **`SubagentInfo.held_back` and `SubagentManager.spawn(held_back=…)` say why an agent may do less than the step that started it asks (an SDK addition no app has to change for).**
- **A working folder that holds an automation back can be trusted from that automation's panel, and from the request it raised in the Inbox, which asked you to trust the folder and offered no way to.**
- **`SubagentInfo.refused` lists the calls an agent's own limits refused (an SDK addition no app has to change for).**
- **A model is priced in the unit it is billed in: per 1M tokens, per image (by size and quality), per second of video, per minute of audio or per 1M characters of speech. Settings → Usage → Model prices takes a price in any of them, and says whose list price a shipped price is and the day it was recorded.**
- **Image, video, transcription and speech calls are counted in Usage by their images, seconds, minutes or characters, and an automation's are held to the daily dollar cap like its model calls.**
- **Set your own price for any model from any provider, a known price included. Your prices are part of your configuration (`config.json` → `model_prices`), Model prices shows where each price comes from and its date and the default under yours, and resets yours to it. Prices set before in `model_rates.json` are carried over when the gateway starts, and the file is removed.**
- **A message that runs a saved prompt shows the prompt's text under it, folded and labelled as the prompt's, as the prompt runs and after a reload.**
- **A loop can run on an agent CLI you have set up: the loop composer's Runs on picks PersonalClaw or one of the agents a ready CLI offers, Plan Review and the page of a loop that hasn't started change it, a CLI that isn't ready is shown with why, and a loop on a CLI that isn't set up or isn't ready is refused with that reason instead of failing on its first turn. Settings → Agent defaults' Default agent now says it is a chat's default, which loops don't use.**
- **A room member can be an agent CLI's agent: Add a member lists the agents each ready CLI offers (a CLI that isn't ready is listed with why), and the member's turns run on that CLI as that agent rather than asking it for a mode named after the binding.**
- **A chat channel app can say whether it carries groups, and how someone it pairs sends their code: `ChannelCapabilities.groups` and `ChannelTransportProvider.sender_pairing_hint()` (SDK additions, used by `*-channel`).**
- **Settings → Speech & Transcription shows which ffmpeg PersonalClaw runs, or where it looked when there is none; a long recording sent whole and a video whose sound could not be read say so too.**
- **A channel can ask whether a session keeps no memory before it ends one: `personalclaw.sdk.channel.HistoryConsolidator.keeps_nothing_from` and `ConversationLog.recorded_memory_mode` (an SDK addition no app has to change for; `slack-channel` can use it).**
- **A chat channel can let go of the conversation a session's runtime holds, so that session's next turn starts one of its own: `personalclaw.sdk.channel.SessionManager.forget_conversation` (an SDK addition no app has to change for; `slack-channel` can use it).**
- **An agent can read what is waiting in your Inbox (`inbox_list`), so a Morning briefing that asks about your Inbox can answer.**
- **An automation made in chat can send its result to the chat channel you name, and run when a workflow run you name finishes; the Triggers page makes one as "Run finishes"**
- **Once a chat model is ready, onboarding's model lane still offers the Ollama on this machine or your network: "Also add a local model" adds it as one more provider and leaves the chat model as it is, and the recap lists every model provider set up.**
- **An email's attachments are listed in the Inbox by name, type and size, each with a download, and an agent reading the message is given each one's text inside a fence: `IncomingMessage.files` and `ChannelMessage.files` carry `personalclaw.sdk.inbox.Attachment` (`personalclaw.sdk.channel.Attachment`), used by `mail-inbox` and `email-channel`.**
- **An automation that starts an agent can name the files its job changes (Files it may change): its agent may write those and nothing else, and its Allow says what its agent may do.**
- **"Make me a button that runs …" makes an automation that runs when you run it, and the chat shows it with its Run now.**
- **A trigger's run is told what started it (the file that arrived, the message, the page's new items, the webhook's body), and its agent may read that file: `ActionContext.fire_facts` and `fire_files`, and `SubagentManager.spawn(may_read=…, may_change=…)` (SDK additions no app has to change for).**
- **`read_file` reads the text of a PDF, Word or PowerPoint document.**
- **A search app's refusal names the network setting that lifts it, in the words a model provider's Test uses: `personalclaw.sdk.net.egress_refusal` (an SDK addition, used by `brave-search`, `duckduckgo-search`, `exa-search`, `perplexity-search`, `searxng-search`, `tavily-search`, `wikipedia-search` and `skills-sh`).**
- **Settings → Backups → Sync asks for the sync passphrase when the chosen transport encrypts, before the first sync, and saves it to the credential store without showing it again.**
- **An artifact's page pins it to Home, or unpins it, from its header: Pin to Home.**
- **The Inbox reply panel asks what the reply should say, and Generate draft and Regenerate write the draft to it.**
- **Files, a chat's file panel and the Code cockpit save an image or a PDF as a versioned artifact: a copy of the file, checked by its contents, which gains its next version each time it is saved again after the file changes.**
- **A model server app can declare that it runs the models it serves where it is, `ProviderCapability.hosts_model` (an SDK addition, set by the bundled Ollama app and `vllm-models`): only an instance of such a type on this machine is a local model.**
- **An answer drawn from a learned lesson can cite it as [Lesson N], which opens that lesson in Memory (`ContextBuilder.build_session_context` and `MemoryService.lessons_context` take an optional `citations_out`: an SDK addition no app has to change for).**
- **A watched-source provider can be handed the number of items one poll keeps and stop there, instead of moving its cursor past what the engine leaves out: `max_items` in `personalclaw.sdk.knowledge.ENGINE_POLL_KWARGS` (an SDK addition no app has to change for; `git-repo` can use it).**
- **A diarization app can say why it could not tell the speakers apart: `personalclaw.sdk.diarization.DiarizationError`, used by `diarization-onnx` and `diarization-pyannote`.**
- **Memory Studio edits a fact where it is shown: Edit changes its value under the same key, and the Audit tab can undo it.**
- **An app's test suite can load model libraries the way PersonalClaw does, reporting nothing and writing nothing outside its home: `personalclaw.sdk.testing.library_env()`, used by the apps repository's test harness.**
- **Settings → Usage → Model prices sets the price a model's calls are counted at, and lists each model you use with its price and where that comes from.**
- **A provider type can say where an instance that names no endpoint sends, and that it runs inside the gateway: `ProviderCapability.default_endpoint` and `in_process` (SDK additions no app has to change for; every branded app declares its default through `register_branded_app`, and `ollama-models` and `bundled-chat` declare theirs).**
- **An app can sign git in with a token it keeps in the credential store, never on a command line, in the clone or in a keychain: `personalclaw.sdk.git.git_argv(…, token=True)` with `git_env(token=…)`, used by `git-sync`.**
- **An app can say why its media features fail: `personalclaw.sdk.stt.SttError`, `unavailable_reason()` on speech-to-text and embedding providers, and `personalclaw.sdk.net.sentence_with_detail` (SDK additions no app has to change for; `bedrock-models` uses all three, and `openrouter-models`, `google-models`, `alibaba-models`, `git-sync`, `dir-sync`, `rsync-sync`, `s3-sync` and `vector-store-qdrant` use `sentence_with_detail`).**
- **The channel conformance kit checks how each approval ends and what a press after it is told, and every task status a stream is given: `assert_channel_contract(press=…)`, used by `telegram-channel`, `discord-channel`, `slack-channel` and `email-channel`.**
- **A channel app can say it sends as you, not as a bot, and then answers no stranger: `ChannelCapabilities.speaks_as_owner`, used by `email-channel`.**
- **A channel app waits for an approval as long as PersonalClaw does: `personalclaw.sdk.channel.approval_window_secs()`, used by `slack-channel`.**
- **A channel app can say the agent compacted the conversation on its own: `personalclaw.sdk.channel.COMPACTION_AUTOMATIC`, used by `slack-channel`.**
- **An app's provider runs git the way core runs its own through `personalclaw.sdk.git`, masks what a program it starts printed with `personalclaw.sdk.security.mask_child_output`, and passes only the SSH agent to a program that signs in over ssh with `child_process_env(ssh_agent=True)` (`git-repo`, `git-sync`, `notes`, `spec-builder`, `skills-sh` and `rsync-sync` use them).**
- **An image or video provider can say why it can't generate: `unavailable_reason()` on `ImageGenProvider` and `VideoGenProvider` (an SDK addition no app has to change for; `google-models`, `bedrock-models`, `openrouter-models`, `alibaba-models`, `fal-image` and `local-image-gen` say why).**
- **An app can say that git is too old to run: `personalclaw.sdk.git.git_argv` refuses a git older than 2.12 with `GitTooOld`, and `git_problem()` says so before anything runs (`git-repo`, `git-sync`, `notes` and `spec-builder` use them).**
- **An app's test suite can keep the OS keychain out: `personalclaw.sdk.testing.keychain_off()`.**
- **An app's test suite can refuse its tests a real local model server, and with `loopback=True` any server on the machine its tests did not start: `personalclaw.sdk.testing.refuse_ports()` (an SDK addition no app has to change for).**
- **An app's test suite can keep its tests' git off the machine's credential helpers, as core's own suite now does: `personalclaw.sdk.testing.neutral_git_env` and `refuse_git_helpers`, used by the apps repository's test harness.**
- **A sync transport can refuse a key that leads out of its folder, and the sync report names it: `personalclaw.sdk.sync.KeysRefused`, with `is_path_in_store` and `is_safe_relative_path`, the rule the sync holds another machine's paths to, used by `dir-sync` and `git-sync`.**
- **The sign-in key can be replaced, from Settings → Security or `personalclaw auth rotate-key`: every device is signed out and told why.**
- **Settings → Security sets the sign-in lockout: how many wrong attempts, and how long it lasts.**
- **Settings → Security sets how long a sign-in lasts.**
- **A sidecar app's engine installs from the dashboard: Install engine, on its card in Settings → Providers and on its Configure page.**
- **Install consent and the Store card say what an app needs that PersonalClaw doesn't install.**
- **You choose which chat channel asks your approvals: Settings → Notifications → Send approvals to.**
- **Codex's compressed sessions come over too.**
- **A task's due date now reminds you the day before, once, and you can turn that off per task.**
- **A workflow can be edited in the dashboard.**
- **A remote MCP server that signs in with OAuth connects: Sign in on its Tools page card, and it stays signed in.**
- **⌘K searches what is inside the app, not only its pages.**
- **An SDK change is a reviewed diff, and CI runs the first-party apps' contract on it.**
- **Bringing your setup over lists what comes across, with a count and a checkbox per group, and lets you pick item by item.**
- **A fresh install can hold a conversation without an account, an API key or a provider — after one download it tells you about first.**
- **A workflow step whose output ignored its declared `schema` now says so on its own row.**
- **Each room member now reads only what it has not seen.**
- **Validation warns about words on a gate that its kind never shows anyone.**
- **Agents → Export to Claude Code writes your agents into Claude Code's agents folder, after you confirm it, and never over a file PersonalClaw did not write.**
- **An Invoke Agent automation can work in a folder you allowed in Settings → Agent defaults, so its agent reads the files there; the automation's save refuses any other folder, as a Run prompt automation's now does too.**
- **Settings → Models → Background sets how long a background task may run (five minutes unless you change it), the most text it may write in one answer (4,096 tokens) and how long a reply waits for a busy local model before asking the next one (15 seconds); a change applies to the next call, and a task the time limit stopped says where to raise it (`AppConfig.background`, an SDK addition no app has to change for).**
- **The gateway keeps answering while a recording's speakers are told apart: an app can run one call of an engine that holds Python's interpreter lock in a process of its own, `personalclaw.sdk.sidecar.run_once` (an SDK addition, used by `diarization-onnx`, whose diarization stopped every request for as long as it ran, and by `diarization-pyannote`, whose clustering stopped them for a second or more at a time on a long recording).**
- **A client of the OpenAI-compatible endpoint can keep its conversation, one per `user` value: you choose it when you register the client (`persistent_sessions`) and change it on the client's row in Settings → External Access, where a client could only ever keep none; a change starts its conversations over.**
- **`personalclaw.sdk.channel.to_schedule_row` takes `last_run_source`, what started the automation's newest run, and the row it returns says it (an SDK addition no app has to change for).**
- **A first-time contributor's three dead ends are closed: a compose service that runs a command the CLI does not have, a Discussions category that does not exist, and a dev setup that fails on the `python3` most machines have.**
- **The `WF_*` workflow error codes now have a registry and a both-directions rail: `workflows/error_codes.py` (`WF_ERROR_CODES`), 162 codes with a meaning each.**
- **"When PersonalClaw is not the right tool (yet)" gains an eleventh scenario: there is no spend cap on a fresh install, and the ceilings that exist never cover the chat window.**
- **Browse can now click a `<canvas>`: an opt-in vision-grounding fallback, using a vision model you pull yourself.**
- **"When PersonalClaw is not the right tool (yet)" — ten situations where a new reader should walk away today, and the two README claims that contradicted the code.**
- **Agent Rooms are now something you can see and use: a Rooms tab, an attributed transcript, the pause card and per-member status.**
- **Agent Rooms take turns deterministically, and a round budget pauses the room to you rather than running on.**
- **Deep research is now a judged, bounded research loop, and a template can say which input carries a loop's task.**
- **A loop kind can now be started as a workflow run: `general` is the first.**
- **Agent Rooms: a shared transcript several bound agents deliberate in.**
- **Agent Rooms: every member now carries its own tool reach, and the human is the only one who can approve a tool call.**
- **The tool-loop breaker's abort ceiling is now tunable: `guardrails.loop_breaker.circuit_threshold`.**
- **A fresh install now ships a working model provider: `ollama-models` is bundled.**
- **`StructuredOutput` is exported from `personalclaw.sdk.model`.**
- **A skill now says HOW it came to exist, not only which tier it lives in.**
- **CSV is a generated document format, and it stores as text rather than as a binary body.**
- **A pack's staged roster could be deployed only by `curl`. `POST /api/packs/{name}/roster/deploy` shipped complete — route, handler, `deploy_roster`, and the `roster` rows already on the `/api/packs/installed` wire — with no control anywhere in the dashboard**
- **Nine config sections were PATCH-editable, backend-read and reachable from NO control in the dashboard. They have controls now — two new Settings panels and five new sections on existing ones.**
- **`knowledge.synthesis_window` and `knowledge.max_mentions_per_claim` now do what they say.**
- **The contradiction judge's typed relations are now stored instead of discarded.**
- **A notification can now say WHO it is for, and one addressed to somebody else is visible here but fired nowhere here.**
- **`sharing_policy: shared` knowledge now actually goes somewhere: the provider contract gains its outbound half.**
- **One install of a knowledge connector can now watch MANY sources: the engine hands `poll` the source row's validated `spec`.**
- **Bring your own vector store: knowledge vector search can run against your own Qdrant (or pgvector, or Chroma) instead of the built-in `sqlite-vec` index.**
- **A Session Map mark now says what the turn DID, and you can tell the map to show fewer of them.**
- **A scanned PDF stops ingesting EMPTY: `ocr` is a new provider type, and a PDF with no text layer is rasterized and read.**
- **A clean run down one branch of an either/or no longer reports as `partial`.**
- **A relevance reranker arm for knowledge retrieval, OFF by default.**
- **The Session Map is reachable: chat now carries an in-session index rail, and on a phone it becomes a tappable drawer.**
- **A mark jump now lands on the turn you clicked.**
- **`personalclaw footprint` reports where your disk went, and the gateway now actually gives it back.**
- **A chat session now has a durable index: `GET /api/chat/sessions/{session}/map`.**
- **The first-run essentials step now offers a zero-key on-ramp for a local Ollama — on this machine and, opt-in, on your network.**
- `personalclaw gateway --seed …` gains **`--seed-local-model`**, which binds a local Ollama provider into the seeded `$PERSONALCLAW_HOME` so a demo home can actually run a turn.
- The dashboard gains a **Desktop live view** widget: the computer-use action feed straight off the audit log (every attempt, allowed or refused), an optional picture-in-picture mirror of the screenshots the model already read, and an optional cursor-motion overlay that draws where a click will land.
- The desktop app now ships for **Linux x86-64**: every release attaches an AppImage and a `.deb`, built and smoke-tested by CI from the release tag.
- The desktop app now ships for **macOS (Apple silicon)**: every release attaches `PersonalClaw-<version>-arm64.dmg`, built and smoke-tested by CI on a macOS runner from the release tag (the smoke executes the dmg's bundled backend, so a bundle that packages but cannot start fails the release).
- **The macOS build is now deterministically ad-hoc signed, and that fact is verified rather than assumed**
- Durable tmux-backed run workers gain their **spawn** half.
- **An MCP server can now ask *you* a question mid-tool-call, through the approval card PersonalClaw already had**
- The Learning page gains a **Lab vs field** panel: one row per subject (bundled template or registered action type) showing its pinned lab score beside its live field record — 👍/👎 rate, edit-before-approve rate, and approval/rejection/undo rates derived from the feedback and earned-autonomy ledgers, computed by query and stored nowhere new.
- **The published HTTP route reference is now generated, and its count is measured rather than asserted**
- **Homebrew and Nix are now real install paths, and a fresh-install validator proves it on a machine that does not already have them.**
- **Proposals can now show whether they would have helped on YOUR work.**
- **Automations can now read a web page.**
- **"Open at login" is now a working switch in Settings, and it agrees with the menu bar.**
- **You can put your own note in your inbox.**
- **Notification rules can now deliver as real OS notifications.**
- **Your phone can wake you when a run is blocked on your approval — and the notification carries nothing but two ids.**
- **A reviewer's findings now get triaged by you before anything touches your code.**
- **Your watched sources now write you a morning digest, without you scheduling anything.**
- **App cards now tell you whether an app is tested, styled like the rest of PersonalClaw, and accessible — and for our own apps, a card that claims it and isn't fails the build.**
- **"Is this template edit actually better?" is now a question you can answer, not settle by taste.**
- **A resumed session no longer redoes yesterday's finished work.**
- **A big skill can no longer take the conversation.**
- **A stale browser tab now says it is stale instead of going blank.**
- **The app stops showing you an old number and then quietly changing it.**
- **Your knowledge library can live as plain markdown files you own, and you can edit them.**
- **A loop now tells you what it cost.**
- **A turn that will not fit says so before it runs, and says what to do about it.**
- **Ask your library a question about structure and get a traversal, not a guess.**
- **Independent lookups in one turn now run at the same time.**
- **Long lists stay fast however long they get.**
- **Pair a phone or a second browser with your gateway over your home network.**
- **Ask for plainer prose without editing a prompt.**
- **Stop actually stops.**
- **Know whether a model will actually run on your machine before you download it.**
- **Put back one file, not your whole configuration.**
- **See every device paired with your gateway, and cut one off.**
- **Plan a task before anything runs, from the chat you are already in.**
- **See everything your agents are doing at a glance.**
- **The desktop app has a live menu-bar item, and quitting it no longer risks the gateway.**
- **Undo a bad edit instead of restoring a backup.**
- **Apps can subscribe to platform events they declare.**
- **Pair a phone or tablet as its own device.**
- **Nudge an artifact's look without spending a message on it.**
- **Point at what is wrong instead of describing it.**
- **A pinned dashboard tile can now keep its own numbers up to date, for free.**
- **Sync through storage you don't trust, and it still can't read your data.**
- **Mistyping your sync passphrase is now a mistake you can take back.**
- **Saved the same article twice? Knowledge will now tell you, and fold the two together.**
- **Hold a thought, press a key, keep your hands where they are.**
- **The design-system tool can list what it has, instead of making the assistant guess.**
- **PersonalClaw can now notice what a project is and suggest a pack for it — and it only ever suggests.**
- **Branch a conversation from any message, and see where a branch came from.**
- **A bad edit is no longer permanent.**
- **Your phone can find this machine on its own now, if you ask it to.**
- **Two ready-made setups you can install in one go — Personal CFO and Health OS.**
- **A pack can bring a team, and only the people you actually hired show up.**
- **Paste a prompt card and turn it into something you can actually use.**
- **Share a setup as one link.**
- **Take your data out — all of it, or just the part you asked for.**
- **You can now edit the memory registers the assistant reads every session, and see who your memories are about.**
- **See what a run actually built, in a browser.**

### Changed

- **A chat working in a folder of its own runs on Settings → Models → Code & tools: its turns and the side questions asked beside it go to that chain (your Chat chain while it binds no model), where every chat turn went to Chat; each turn names the model that answered it and where that model was chosen from, the model pill's Auto says it, and Settings → Models says which work each use case serves, loop judges, library processing, workflow steps and the audio and video rows nothing reads yet included**
- **Every upload, Knowledge write and artifact save waits about 0.8 s less for its content scan: the scan's child process imports the scanner and nothing else, where it loaded the whole command line first.**
- **The code map's grammars are fetched once for every PersonalClaw process on a home, and a language the language pack has no grammar for is answered without a fetch; core's test suite keeps its two downloads, the grammars and the default chat model, in pytest's cache or in the folder `PERSONALCLAW_TEST_DOWNLOADS` names, and fetches each once.**
- **The security log says which refusal an agent's refused document write was: one that named no base, or one whose base another write had replaced**
- **Docs, code comments and the shared-store kit's failure messages give the engineering reason for a behaviour instead of naming another product**
- **Code comments, docs, help text and test messages say the reason behind a behaviour instead of citing planning identifiers a reader cannot resolve**
- **PersonalClaw's own background chores (a chat's title and tags, its follow-ups, the suggestions) and its judges run on a model and never start an agent CLI; with no model chosen nothing is asked, and the new-chat page, the dashboard, the place under a reply and an untitled chat's header each say so and lead to Settings → Models; and a helper call refuses every tool request unless its caller passes a policy of its own.**
- **`SubagentInfo.priced` says whether a subagent's turn had a price, and `Trigger` no longer carries a `retry` nothing read (SDK changes no app has to change for: `companion` and `shared-automations` keep `Trigger` rows and never set or read their `retry`).**
- **`personalclaw doctor` reads the agent config and changes nothing in it: a missing or stale entry for PersonalClaw's own server is an issue it reports, repaired by the Fix in Settings → Doctor → Tools, which asks first, and neither doctor nor any Fix adds a tool to the ones the agent runs without asking.**
- **A second gateway on a home that one already serves refuses to start and names the one serving it, before it seeds, binds or writes anything in the home; `--seed-replace` never empties a served home.**
- **`personalclaw chat` chats through your running gateway: a call that asks for approval waits for your answer in PersonalClaw or on your paired chat channel, each turn has your assistant's name and memory, Ctrl+C stops the turn, and with no gateway running it says how to start one.**
- **`personalclaw.sdk.channel.MemoryService` embeds a recall's question once for all its arms: `embed_query()` answers a `QueryVector` (exported beside it), each recall arm takes it as `query_vector` (`None` ranks by words alone), and `search_episodic`'s `query_embedding` is now `query_vector`, so a caller still passing the old name fails at once (`slack-channel` imports `MemoryService` and calls none of them).**
- **An automation whose agent runs on an agent CLI can't be given files to change: PersonalClaw can't limit a CLI's own file edits to them, so saving them is refused, its Allow says it only reads, and a run that reaches a CLI anyway changes none of them and says why.**
- **`personalclaw.sdk.channel.run_chore` and `chore_usage` (with the `Attribution` it returns) ask a model for a chore in a call of its own, and refuse one for a thread or chat that keeps nothing outside its own turn; `compress_thread_history` and `HistoryConsolidator` take no session manager, and `BACKGROUND_KEY` is off the channel SDK (an SDK change; `slack-channel` moves to them).**
- **An automation's Allow names every message its agent may send: a reading agent may message you in PersonalClaw or on a chat channel you connected and no one else, and an agent with write access, like an app's background agent at install, may also send messages.**
- **`personalclaw.sdk.stt` and `personalclaw.sdk.diarization` replace `ensure_ffmpeg_in_path` with `find_ffmpeg` and `ffmpeg_not_found`: an app is handed the ffmpeg's path, and the gateway's `PATH` is never changed to find it (`faster-whisper`, `diarization-onnx` and `diarization-pyannote` move to them).**
- **The agent's file tools read the folders you added as knowledge sources, read only and with no approval, and read and change files in Settings › Agent defaults › Allowed working directories as they do in the workspace; `glob` and `grep` take a `path`, and every other folder stays out of reach.**
- **An Attended Code loop merges a finished task's work into your branch only when you approve it, after showing you its commits and diff; every commit a loop or a workflow run makes carries your own git name and email, a Code loop in a repository where git has none does not start (and a running one stops) until you set them, work committed under another name is never merged, and the loop's page lists what it merged.**
- **An Attended loop's model spend is yours, like a chat's: the daily cap for unattended work no longer counts it.**
- **A model instance's address is its `endpoint`, the one option every provider reads: an address saved as `base_url` is refused with the field to use, and `ProviderEntry.endpoint` replaces `ProviderEntry.endpoints` (an SDK change; `alibaba-models`, `anthropic-models`, `claude-subscription`, `meta-muse-spark`, `openai-models`, `openrouter-models` and `vllm-models` read only `endpoint`).**
- **`ChannelMessage.attachments`, a list of names, is replaced by `ChannelMessage.files`, the files themselves (`email-channel` passes them).**
- **`personalclaw.sdk.search.search_with_fallback` returns the result alone, `SearchResult.fallback` (a `SearchFallback`) names the provider that failed when another answered, and when both fail its error says what each said; `web-tools` uses it.**
- **`personalclaw.sdk.channel.transcribe_audio` raises `SttError` with the reason when there is no transcript, instead of answering `None` (`slack-channel` already catches it).**
- **The snapshot is the backup: Settings → Backups and `personalclaw backup` say so, and that the hourly export and sync carry your records only, not your skills, scripts or uploads.**
- **The hourly export and each sync no longer copy your skills, uploads, workspace and installed apps as files nothing could restore.**
- **`EmbeddingProvider.embed_batch` answers `None` for a text it did not embed, never an empty vector (`bedrock-models` and `sentence-transformers` implement it).**
- **MCP Tool Servers ships with PersonalClaw: an MCP server you add or import is one every agent can call, with nothing to install from the Store.**
- **Checking a workflow spec, previewing an edit to a running workflow, a workflow's drift report and an automation's dry run are tools of their own that only read (`workflow_check`, `workflow_edit_preview`, `workflow_audit`, `automation_dry_run`), so none of them asks; `workflow_repair` repairs, and `workflow_author`, `workflow_edit` and `automation_run` refuse the old preview arguments.**
- **A `ToolDefinition` that declares `RiskLevel.SAFE` asks nobody, whatever its `requires_approval` says (SDK: a change no app has to make, and MCP Tool Servers now says so itself).**
- **Trusting an MCP server's read-only labels lets its reads run without asking in every approval mode, as the Tools page now says.**
- **An approval's `is_read_only` is true or false: whether the call is established as a read.**
- **The agent lists the triage rules with `triage_rules_list`; `triage_rules` adds and revokes them.**
- **A subagent works in the workspace unless you add another folder: `agent.subagent_cwd_allowed_roots` is empty by default.**
- **The git PersonalClaw runs refuses a remote at a local path; reach it over ssh or https.**
- **Settings → Agent defaults → Runners runs a runner's `--version` only when you press its Check, and only for a runner an installed agent app set up.**
- **PersonalClaw needs git 2.12 or newer, and refuses an older one with the version it needs: an older git ignores the settings that stop a repository's own configuration from running a program.**
- **`note_unknown_sender` loses its unused `silent` argument.**
- **`make build` is the one distribution build, and it proves what it built.**
- **`credentials.json` is gone: the gateway moves what it held into the credential store at its first start.**
- **The Session Map is a map of your messages: one marker for each message you sent, all one length, with colour showing which are on screen.**
- **Settings → Updates lists each change as one plain line, shows what an available update brings, and links the upgrade notes.**
- **`GET /api/notifications` lists the notification log newest first, the order the bell, the Notifications page and the phone show it in.**
- **The backdrop's default dot shape is PersonalClaw's own claw mark, and a saved appearance choice that is no longer offered falls back to its default.**
- **The app SDK now exports every type its own published surface names — 25 of them were unimportable, so apps had to derive or re-declare them.**
- **The SDK surface is now closed under its published *functions* too, not only fields and methods — 22 more types an app could not name, and one collision resolved.**
- **The published docs stop sending readers after internal plan identifiers they cannot resolve.**
- **The Session Map rail is redesigned after Codex's, and LENGTH is now the channel that carries it.**
- **The five Settings switches that relax a security or safety default now confirm before they take effect.**
- **`workflow_start` now validates inputs against the same tree-derived parameter contract shown by `workflow_plan`.**
- **Loop end-state labels now come from the structured `stop_reason`, not free-text `error_message` prose.**
- **66 more spacing values now obey the Density slider (Appearance → Density), in 29 whole files.**
- **A tool's risk level now gates the control that runs it, and "Always for this agent" only promises a saved grant when it will actually save one ([#506](https://github.com/PersonalClaw/PersonalClaw/issues/506), [#541](https://github.com/PersonalClaw/PersonalClaw/issues/541), [#683](https://github.com/PersonalClaw/PersonalClaw/issues/683)).**
- **⚠️ PERSONALCLAW NOW TRACKS RELEASES, NOT `main` — AND THE UPDATE IT APPLIES IS THE ONE YOU CHOSE.**
- **Inbox maintenance no longer runs on its own 6h loop — the remediation engine owns it, like every other store-tidying pass.**
- **A release candidate no longer moves `:latest`, a `-beta` tag is no longer published as a stable release, and the moving `:X.Y` / `:beta` image tags the updater pulls now actually exist.**
- **A container install's update commands now carry the image tag your `updates` channel/pin resolves to, not a bare `latest`.**
- **A pip / pipx / uv wheel install now upgrades to the release your `updates` channel/pin selects, not a blind `releases/latest`.**
- **Unattended auto-update is now OPT-IN and STAGED, and the always-on `auto_update` bool is retired.**
- **The in-app updater no longer tracks raw `main` — a git checkout rides release TAGS by channel, and the destructive `git reset --hard origin/main` is gone from every unattended and dashboard apply path.**
- **The install scanner's terminal tier is no longer shell-only: destruction written in Python is refused, and a bundle that deletes your home directory can no longer install with a clean bill of health.**
- **`run_chat` is no longer exported from `personalclaw.sdk.channel`.**
- **Workflow runs gain a sparse `policy_overrides` overlay: the five per-instance supervisor knobs (`attended`, `autopilot`, `max_cycles`, `idle_secs`, `success_criteria`) can now be persisted per run, composed on top of the template/kind defaults at resolution time.**
- **The install one-liner now verifies something, and stops claiming to verify what it does not ([#2582](https://github.com/PersonalClaw/PersonalClaw/issues/2582)).**
- **The inbox has one definition of "open" and publishes one count.**
- **The `runs` table no longer declares a `task_list_id` column and `WorkflowRun` no longer carries the field.**
- **⚠️ TIMED TRIGGERS WITH NO EXPLICIT TIMEZONE NOW FIRE AT THEIR LOCAL WALL-CLOCK TIME, NOT AT UTC.**
- **The eval report can now tell "not recorded" from "recorded as zero/none"**
- **PersonalClaw no longer writes anything into your coding CLI's own config, and an ACP agent app can no longer ask it to.**
- **The agent can no longer edit a file it has not read.**
- **Rewinding a conversation no longer throws the old ending away — and that history is now stored inside your chats.**
- **Finding something in a long conversation now works properly with a keyboard and a screen reader.**
- **The Optimize button now knows who said what, and leaves an already-good prompt alone.**
- **The assistant now needs to see a habit work three times, not twice, before it offers to make it a standing principle.**
- **A step that reads another step's output no longer needs a hand-written ordering — and steps in different branches of a workflow can now feed each other.**
- **Autonomous loops now learn the way workflows do.**
- **A fan-out step that shares a limited resource now waits its turn instead of racing.**
- **A workflow that reads another step's output now refuses to save unless that step is guaranteed to run first.**
- **A workflow step that declares what its output will contain is now checked against the steps that read it.**
- **A loop that keeps working but stops getting anywhere now stalls, even when it insists it is making progress.**
- **A loop's judge no longer runs on the same model as the worker it grades.**
- **The approval prompt now tells you what a tool call can touch, and how far your answer reaches.**
- **Knowledge search now finds the passage, not just the document — and tells you which passage.**
- **Semantic search on a large library got about twenty times faster.**
- **The library you already have becomes searchable by content, without you doing anything.**
- **Anthropic models now reuse the stable head of a conversation instead of re-reading it every turn.**
- **The Retro Terminal and Claw Arcade personalities now skin the error surfaces too.**
- **The Retro Terminal personality now lays a CRT raster over the whole shell.**
- **A goal loop's judge verdict now shows you what the supervisor checked for itself.**
- **"Reduce motion" now actually stops the springs — and the Bounciness slider reaches everything it claimed to.**
- **Housekeeping now runs when your machine actually needs it, instead of on a fixed clock — and one system does it, not two.**
- **A workflow judge now has to show its work, and a PASS it cannot justify is refused.**
- **A workflow plan now tells you which of its stops survive an unattended run.**
- **A `foreach` with `on_item_error: collect` now has defined behaviour, and it collects.**
- **Security docs now describe what the sandbox actually does — credential-hiding, not confinement.**
- **The desktop app can now tell the dashboard what it is actually allowed to do.**
- **First run now sets you up with a working model instead of pointing at Settings.**
- **Prompt caching is now a switch you can find, in Settings → Models.**
- **You can approve what PersonalClaw is waiting on from your phone.**
- **PersonalClaw can now earn autonomy one action at a time, and lose it instantly.**
- **The autonomy ladder now actually decides whether an automated action runs.**
- **You can now see, grant and take back what each automation may do on its own.**
- **You can share a chat as a read-only artifact — inside your own instance, never on the internet.**
- **A Routing & Efficiency panel in Settings shows which model is efficient for which kind of work.**
- **A Usage panel in Settings shows what you're spending.**
- **The chat header shows what the whole conversation has cost.**
- **The "Turn complete" line now shows what the turn cost.**
- **`personalclaw doctor` now reports your SQLite driver and its capabilities.**
- **Memory-backed answers cite their sources, and say so when memory is empty.**
- **A muted agent can be un-muted from its detail page.**
- **Local models now carry a capability matrix and a runtime/license contract from a declarative catalog.**
- **Mid-run steering now takes effect, and the judge leaves a paper trail.**

### Removed

- **Slack Channel's Configure form no longer offers Open Channels or Allowed Enterprise IDs, which never let anyone in or kept anyone out: who may talk to the bot is its owner and Allowed Users, in the one workspace its bot token belongs to.**
- **A watched folder's item type, which nothing read since its files are kept as their own kinds: a folder source states none, and one created with one is refused.**
- **`POST /api/models/local/{provider}/selftest`, `GET /api/models/local/{provider}/health` and `POST /api/model-providers/{name}/selftest`: a model's Test is `POST /api/models/test`.**
- **The app manifest's `loggerRoots` (`AppManifest.loggerRoots`), since an app's log lines are recognised by the code that logs them: `bedrock-models`, `code-review`, `companion`, `design-critique`, `docs-slides`, `inbox-github-notifications`, `issue-radar`, `mail-inbox`, `notes`, `ops`, `research-lab`, `spec-builder`, `watched-source-github`, `discord-channel`, `email-channel`, `slack-channel` and `telegram-channel` drop it.**
- **`personalclaw.sdk.channel.generate_token` is off the channel SDK.**
- **The `api_key` and `oauth2` auth modes are gone.**
- **The per-site browse "profile key", which nothing used; a key an earlier release stored is deleted at start.**
- **The README's coverage badge, so the job that measures coverage no longer holds a token that can write the repository.**
- **⚠️ Four Settings controls that wrote config keys nobody read are gone, and so are the keys: Ambient surfaces → **Surface layers** (`ambient.surfaces_max_layer`) and **Menu-bar companion** (`ambient.tray_enabled`), Watched sources → **Daily request budget per source** (`sources.daily_request_budget`), and Packs → **Connector catalog URL** (`packs.connector_catalog_url`).**
- **⚠️ The app permission `memory: "app-scoped"` is gone; `memory` is now a boolean grant.**
- **⚠️ Four remaining runtime-editable config paths that governed nothing are gone: `workflows.max_active_runs`, `knowledge.conflict_model_pass`, `knowledge.lint_every_n_persists`, and `learning.min_session_score`.**
- **⚠️ Two earlier runtime-editable config fields that governed nothing are gone: `knowledge.idempotent_persist` and `workflows.max_concurrent_nodes`.**
- **Chat's Activity → **Index** tab is gone; the Session Map is the session's index.**

### Fixed

- **What a chat in the workspace kept stays in the shared memory every chat reads when its home moves: restored from a snapshot or an export archive into a home at another path, the chat works in the new home's workspace, and upgraded from a release whose workspace was `~/workplace/personalclaw-workspace`, it keeps working there; the start no longer moves its episodes and summaries into a folder memory named for the old workspace, and gives back what an earlier start moved there; a chat in the workspace records no folder of its own; and each move of records at the start is one line in both memories' history on Settings → Memory → Audit**
- **A slash command typed as the first message of a new session (a new chat, the first message after a model switch, a chat the idle sweep let go, a chat after a restart) no longer leaves that session without its opening: the first message its model is sent carries the agent's instructions, the safety rules, your standing rules and memory and the chat's history, once, whatever ran before it; a slash word the agent does not run itself is sent as a message with all of it, `/compact` on a session that holds none of the chat yet says so instead of "already short enough", the session line says "restored from history" only on the turn that restores it, and a command an agent CLI rejects is not re-sent as that session's first message (SDK: `SessionManager.hand_back_opening`, an addition no app has to change for)**
- **The tool server an agent CLI starts no longer opens the gateway's own log: it runs in the CLI's sandbox, where on Linux nothing can be added at the top of the home, so in a home with no `gateway.log` yet it ended before its first call, and in any other it was a second writer that could rotate the log out from under the gateway; it logs to its stderr, masked, which the CLI keeps; the skills folder its skill tools save in is made before an agent CLI starts, so a home whose start seeded no skills takes drafts and skills too; and a draft it cannot write says the write failed instead of calling the draft empty or the session's limit reached**
- **Deactivate, Uninstall and Force uninstall switch off every app whatever a library has loaded in the gateway, the app that loaded it included, and an app whose package holds a folder with no `__init__.py`: an app's code is taken out by reading each loaded module without running any of its code, where torch's made every app answer "The request was malformed or carried an unusable parameter." and stay on, and what the unload cannot get past is a restart reason, not a failed control; a fault inside PersonalClaw's own code or an app's answers a 500 that says PersonalClaw failed, its traceback in the gateway log, instead of blaming the request, and the MCP surface answers a tool that fails inside as failed, not unknown (SDK: `missing_modules` and `modules_installed` answer a module already loaded from `sys.modules` alone, a change no app has to make anything for)**
- **A Code loop's stage gate judges what the stage did, as it observed it: every file the loop changed (the diff, and each file as it is now), every file the deliverable names, and the checks it ran with what they printed, each test named, so a stage that adds a fix and its test passes when both are in; a stage whose work is done but whose gate still cannot tell a criterion, or finds one held by something that was there before the loop, pauses at once saying which and what it looked at, your steer settles it, and a worker held that way asks instead of re-checking finished work**
- **The Store installs Notes and Spec Builder again: a destructive string in an app's own test (the one proving a revision like `x; rm -rf /` is refused) is a warning to consent to when nothing the app runs loads that test file and the file cannot run a string itself, where it refused the app with no way past; and the same string in any file the app loads is refused, a package module its provider imports by a dotted name included, where that one was offered to install anyway as inert text**
- **A chat whose working directory you change works in the new folder from its next turn: its shell starts there and a relative path is read and written there, between two folders too (its tools stayed in the old folder until its runtime was rebuilt for another reason); a turn running when you change it ends and your message is answered again in the new folder, as for a change of agent or model, and the toast says so; the prompt opens on the chat's folder and an empty path puts the chat back in the workspace; and an agent CLI follows its chat's task mode into and out of its own planning mode, where a chat switched back to Agent still only planned**
- **An answer its model stopped at its output cap is no longer read as an answer: a chore, a one-shot call and a knowledge synthesis ask the chain's next model instead, so a memory consolidation cut at the Background output limit no longer marks its chat consolidated with nothing kept; a consolidation keeps only an answer holding a key it asked for, one no model could finish is tried again later and said in a notice that names the limit to raise, and a heartbeat task's result cut at the cap says so.**
- **A helper whose start you declined, or that never started, no longer starts a turn of its own in your chat, where the agent took the work up again by itself: the agent is told with your next message, or at once while it waits, and the chat's Subagents list shows the helper as declined or not started; a helper you stop yourself is told the same way, and one the run budget stops says so rather than "Cancelled by user" (SDK: `SubagentInfo.never_ran`, `SubagentInfo.stopped_by_you` and `by_you` on `SubagentManager.cancel` and `cancel_fanout`, additions no app has to change for).**
- **A reminder, a day's nudge or a watched folder an app adds while PersonalClaw runs is armed and fires at its time with no restart, an app's file watch is polled like your own, and one whose time had passed before PersonalClaw saw it waits on the missed-run review, saying so; the Triggers page runs, rehearses, switches and deletes an app's automation and its history and review card stay, an edit of one says which app it is changed in, and one someone else wrote says it is read-only and offers nothing it would refuse (SDK: `personalclaw.sdk.triggers` docs a store's rows are armed by core and kept until it deletes them; `companion`, `shared-automations`)**
- **A file watch with nothing to watch is refused when it is made or edited and says why, and one already saved shows on the Triggers page as needing attention instead of as watching**
- **A Stop ends the turn and nothing more runs for it: a helper the turn started no longer starts the chat's next turn with its report (which set the agent to work again), a call an agent CLI still makes of PersonalClaw's tools after the Stop is answered as not made and a `wait` under way ends, an approval the Stop ends is never read as your Deny, a Stop pressed while the turn is being put together ends it before its prompt goes out, and each Stop's record says how it ended (SDK: `SessionManager.turn_stopped` and `SubagentInfo.starter_ended`, additions no app has to change for).**
- **A loop whose judge passes the work ends passed: a judge's pass is set aside only for a forbidden success mode the judge itself names, where words in its reasoning such as "workspace", "claims" or its own report that a forbidden pass did not happen set nearly every pass aside and the run read "Stopped at its budget"**
- **An optimize-harness search on Linux files its winner, raises it in your Inbox and pre-registers its study: the filing is a step the gateway runs itself (`optimize-file`), where it was a command in the sandbox, which on Linux can neither add a folder at the top of PersonalClaw's home nor replace a file there, so a home with no `learning` folder yet filed nothing and every home lost the Inbox row and the study.**
- **On Linux an Incognito or Temporary chat's commands run in a home that has no workspace folder yet, where each stopped with "could not fence memory": the sandbox makes the memory folders before it fences the home, and holds them read-only as before.**
- **Editing or deleting a chat starter while the file that keeps them cannot be read is refused and says why, as saving one is, where it answered that the starter was not found; nothing is written over the file.**
- **A prompt you gave a mail address reaches the automation that mail starts as your instruction: its run is handed your prompt first, outside any fence, then the mail fenced once by PersonalClaw as data, with where it came from, and only a prompt your settings for the app hold is taken as yours (`personalclaw.sdk.inbox.IncomingMessage.instruction`, a setting declared `x-meta.instruction`, the `message-instructions` core feature; used by `mail-inbox`)**
- **Investigating a past automation run says the cadence and action it shows are the automation's current ones, which may have changed since that run**
- **`.env.example` names only variables PersonalClaw reads or sets: it no longer offers `OLLAMA_HOST` (the Ollama address is the provider's Endpoint setting in Settings → Providers) or four gateway variables nothing sets**
- **What you paste into a message goes with it whichever way it leaves the composer: a message you steer into a running answer or queue for when it ends, one you bring back with ↑ or edit back out of the queue, and an edit or a rewind each send the pasted text (they sent its `[Paste #N]` marker, so the agent never saw it), your message shows it as its chip live and after a reload, Copy copies it, and editing a queued message while you are writing another keeps both.**
- **Nothing PersonalClaw learns replaces a lesson you taught: where a lesson learned from a chat, a correction or an app would replace one of yours, yours stays as it is and the Inbox and the Learning page ask which to keep, and Accept saves the learned one as yours in its place. Two lessons are one rule said again only when they share at least two words and half of all their words, so a short rule is no longer retired by a lesson that shares one word with it, and two corrections about different things stay two lessons.**
- **A subagent that has not started when PersonalClaw restarts, waiting for a free slot or for your Allow, is kept: it waits for its slot again in the order it was asked for, or asks you again with the same card, and the restart approves nothing for it; one that can no longer run (its agent, its chat or its app is gone, or the turn that asked for it ended) is ended, and the chat that asked for it, when that chat is still there, is told why; the notice after the restart names each one, one you cancelled stays cancelled, and the restart's confirm no longer counts a subagent the restart keeps.**
- **A message you steer into a running answer is your message in the chat, where the answer took it, marked as steered: it stays after a reload, what PersonalClaw learns from the chat reads it as yours, and a steer the answer did not take runs next and shows once.**
- **`personalclaw run` stops its turn in the gateway when it stops waiting for it (its `--timeout` passes, Ctrl+C, SIGTERM, its terminal closing, its connection closing) and says so, its JSON report says how the turn ended (`outcome`), and the Trust `--allow` gives the run's chat ends with the run's turn, so nothing after it (a helper's report the run did not wait for, the next run of the same session) is approved on it.**
- **Deleting a chat removes what memory drew from it alone (its summary, its episodes, and the facts and lessons that came only from it) from every memory, the daily history and the day's digest, and other chats stop recalling it; what also came from elsewhere stays, such as a lesson you taught in another chat too or a fact you edited in Memory, and the Delete dialog says so. The Delete button and both history routes delete one way, and each says so when a chat's history could not be removed from disk instead of answering as if it were gone.**
- **An MCP tool call is never sent after its caller stopped waiting: one still waiting its turn at its two-minute deadline, or when its turn stops, is dropped and says it was not sent, and one the server was given and did not answer in time, or whose connection ended first, says it may have gone through instead of that it failed; a server started with a command that ends is started again by its next call.**
- **A workflow run's dollar budget pauses it, as its token budget does: a run starts with the budget its definition declares (`defaults.budget`), pauses once its steps have spent it, and its page shows each budget beside what it has spent; Resume asks for the budget it reached, and only you can raise it.**
- **A run with a dollar budget pauses at a step whose spend no price covers, a subagent's included, instead of counting it as $0.00; your Resume goes on past that step, and the run's dollar figure says it leaves it out.**
- **A budget nested inside a run stays inside what that run has left and never replaces it, in tokens and dollars: a run that another run or an automation starts, a learning replay, a room member's turn and the doctor's model-judged jobs. Max tokens / run in Settings → Guardrails holds beside each.**
- **A loop's time limit and dollar limit stop it while a cycle is still running, a General loop's dollar limit is its run's budget (its time limit is refused, since a run has none), a loop's declared cycle budget bounds its run, and raising a run's cycle cap past the one its loop stops at asks you first.**
- **An automation's per-run dollar limit holds when you press Run now too, an idle automation keeps to its fire limit, the doctor's dollar limit is per run rather than for as long as the gateway runs, and the per-window cost cap, which nothing metered, is no longer a gate: an automation that still sets it is told it holds nothing.**
- **A file of yours PersonalClaw cannot read is never written over: every write to it is refused while it cannot be read, a copy of it is kept beside it, and the Triggers page and the Doctor say which file, what that stops and what to do. An automations file that did not parse used to read as empty, and the next edit, fired run or start replaced every automation with one.**
- **A subagent's report is no longer cut to its first 3,000 characters: a long one reaches its chat as a part with a way to read all of it, `subagent_status` reads the whole report after it is delivered and after a restart, a workflow step a subagent runs keeps its whole answer, and the report reaches the chat's agent as text from outside, screened and fenced, and withheld when the injection screen refuses it.**
- **A model's answer whose stream ends before its provider says it is finished is cut off, never complete: the turn ends in the error that says so, with Retry; what arrived stays, marked Partial; no tool call from it runs; and the error row and the gateway log name the model's stream and what never came.**
- **Every version check reads versions one way, the packaging standard's: an app that needs a newer PersonalClaw is refused on a release candidate or a dev build too (`0.3.0rc1` is older than `0.3.0`), a `minPersonalClawVersion` or a core version that cannot be read refuses the app instead of being skipped, and so does an app version the Store cannot order; the Store offers an app's release over its own candidate, the stable channel keeps a candidate out however its tag is spelled, a pin may name a candidate as `personalclaw --version` prints it, and an update's change list starts at the running candidate's tag.**
- **An update of PersonalClaw replaces a bundled skill only while your copy is still the one it installed, judged by its files and never their times: a copy you edited or added files to is kept, the Skills page offers you the newer version to take or decline, and no skill of yours is removed for its name.**
- **A skill you edit, on the Skills page or in its files, reads as edited, with what changed, and never as tampered: only an install record that is damaged reads as one, and only that lowers the health score or makes `personalclaw skills verify` exit 1.**
- **The Skills page lists, opens, saves, checks and deletes the copy of each skill that agents get, so an agent's own copy is edited there instead of the library's skill of that name, and installing a skill again leaves exactly the new version's files.**
- **`/rewind-to-turn` puts back an agent CLI's file edit PersonalClaw allowed, and its preview lists every file in the chat's folder that a shell command or an agent CLI's unasked edit changed with no backup, which the rewind leaves as it is; a file it puts back keeps the permissions it had, where it used to come back readable by everyone and a script lost the right to run; the help and Settings say exactly that, and recording a turn's folder no longer stops the gateway while it walks.**
- **An agent CLI that compacts its own conversation keeps its session at the Auto-compact threshold, with the results of its earlier tool calls, and a session restarted there says it was restarted and why instead of "Auto-compacted" (SDK: `register_acp_cli_entry(compacts_itself=...)`, used by `claude-code-agent` and `codex-agent`; `SessionManager.set_compact_callback` is now `set_restart_callback`, which no first-party app calls).**
- **The OpenAI-compatible endpoint's speech and transcriptions are held to the spend caps its chat turns are: counted in Usage under the client and against the day's dollar cap, and refused past it before anything is spoken or transcribed.**
- **A channel message runs one turn however many times its channel delivers it: a delivery made again, while its turn runs, after it finished or failed, or after a restart, is answered as already received and changes nothing; a message is told apart by its own id in its own chat, so another chat's message with the same id is judged on its own; a message with no id is refused; and a channel that acts on a message before the door claims it first (`claim_message`, core feature `messages-run-once`: SDK addition used by `slack-channel` and `email-channel`).**
- **Memory learns your correction or preference when your queued message runs as one turn beside someone else's, and never learns what a turn did for someone else, in that turn or in your next one.**
- **A long turn keeps what you asked when the conversation is compacted: your request, a steer you sent mid-turn and the turn's tool catalog stay word for word however many rounds have passed, the summary lists your earlier requests in your own words (the newest word for word, older ones by their first line, and a count of the rest) rather than the first ten at 200 characters, a later compaction carries an earlier summary forward, and a room member's fold keeps your latest message.**
- **The agent never writes over an edit you made to an artifact behind your back: `artifact_get` gives it the text of every kind (a Word document, deck, spreadsheet and PDF included) with its version and its base, a write over an existing artifact with no base or with one older than the version you saved is refused and changes nothing, an edit of yours that no version holds is kept as a version of its own before the agent, an app or a workflow's refresh writes over it, and an app's edit is recorded as the app's.**
- **A chat the dashboard saves keeps where each turn came from: a channel's message keeps its thread and sender, a program's message through the OpenAI-compatible door keeps that program, and only what you type in the dashboard reads as typed there (the inbound door hands a chat a message with its `source`, and the conformance kit's `CapturedSession.queue_append` takes it: an SDK addition no app's code has to change for, though a stand-in chat that a channel's tests hand the door takes `source` too).**
- **Retry on a turn that ended without its answer asks first when the turn finished steps that may have changed something, and names them: running it again may repeat them, so it runs only once you confirm.**
- **Regenerate, Rewind to here and Edit & resend with your message unchanged ask first, as Retry does, when the turn they run again finished steps that may have changed something; and a chat moved to another agent while it answered is not sent to the new one on its own after such a step, but says so, with Retry.**
- **The Learning page's skill-impact benchmark command names the home it must run in: on a gateway running from a home other than the default one, it showed the bare command, which wrote the report into the default home, where the page never reads it. The command now starts with that home's `PERSONALCLAW_HOME`, quoted for a shell.**
- **Reconnect on an MCP server's card also starts agents' connections to it again, so they are offered the tools its card shows rather than the ones the server listed before it changed them.**
- **Dev scripts, docs captures and harness tools act only on a scratch home you name: the task seeder, the memory and tool validators, the classify smoke, the screenshot and demo captures, the motion driver and the render smoke's gateway mode take `--home` (or `PERSONALCLAW_HOME`), find that home's gateway from the record it keeps there, and refuse no home or the default one, where they aimed at port 10000 and the default home, the install's own.**
- **A run a workflow step starts keeps what the run that started it keeps: a `run-workflow` step's run now records its parent run and the step, and a run an Incognito or Temporary chat started can no longer start one that keeps everything, on any model, and outlives the chat. A step whose run cannot be read starts nothing.**
- **An Incognito or Temporary chat saves nothing your other chats read later: its agent keeps no skill it is taught, files no proposal for review, makes or changes no task, task list or project, posts nothing to the Inbox and changes no loop's task or plan, and says why; a workflow run it starts puts none of its steps on the Tasks page, and a Temporary chat's workflow runs are stopped and deleted once the chat ends, as its notice now says.**
- **An Incognito or Temporary chat sets up no work that outlasts it: its agent creates, starts or steers no loop or project, creates or changes no automation or scheduled task, and registers no callback, and says why, since each would keep the chat's words and run on a model of its own; set them up from an ordinary chat.**
- **A CSV artifact downloads from Artifacts as a `.csv` file a spreadsheet program opens, where it downloaded as `.txt`.**
- **A spreadsheet `sheet_create` makes from CSV text has the cells the text has: a quoted field holding a comma, a line break or a quote is one cell, read the way Knowledge reads a `.csv` file, and in both a quoted field after a comma and a space is one cell too.**
- **A workflow step after a branch reads what the case the branch took produced, as `{{nodes.<branch>.output.produced}}` beside the `case` it took, so deep-research sweeps with the angles, breadth and depth its triage chose and produce-and-audit produces from what its gather step found, where both were handed only the case's name; a read of a field a branch, or a case it can take, never produces is refused when the workflow is saved.**
- **A branch's `on`, a fan-out's `items` and a condition's operand that hold two references read them as the text they spell, where each looked up one path running from the first reference to the last; a branch that cannot read the value it routes on says so, where it said it matched no case and had no default.**
- **A workflow step's `on_error` is refused when the workflow is saved unless it is `null_continue` or `fail_run`, where any other value behaved as `null_continue`, and an action that declares `on_error`, `retry` or another of the engine's own step keys without arguments is no longer told to move it into `config.with`.**
- **A notification or a chat-channel message an automation sends shows a value from outside in its own words, without the markers that fence it for a model, as a lifecycle trigger's Test does.**
- **Work that needs tools is no longer run on a model that can't use them: a loop on such a model is refused when it is created, planned, started or resumed, naming the model and where to choose another; Settings → Models won't bind one for Loops; a workflow run whose steps work with tools is refused at its start; and an agent started to read or change things ends saying why before it runs. A loop whose model stops using tools mid-run pauses, saying so on its page and in the Inbox, and each Ollama model says whether it calls tools as its server reports.**
- **A Morning triage proposal you have not answered comes back in the next digest, marked as carried over with how long it has waited, for up to a week, and is answered there on the card or on your channel; one you dealt with elsewhere drops out, one a week old is named as no longer offered, and a message that arrived while the last digest ran, or a run that ended after it, is in the next one.**
- **Each event in a run's journal has an id of its own, whoever writes it and whenever: an answer to a digest after its run ended, a step's provider writing beside the engine and a run picked up again after a restart reused ids the run already had, so closing one outcome question could close another and the routing feedback could count two verdicts as one.**
- **A snapshot, an export and an app's update carry every database in your home whole, an installed app's own included and each declared store once, and a snapshot keeps your own files named like PersonalClaw's databases and is still taken with a damaged memory store; no restore or sync puts a database beside a write-ahead log it was not written with, a replace sets your workspace aside as it was, links included, and the restore drill reads only the databases a snapshot holds.**
- **A program can fire a webhook automation: the automation's page shows the address it posts to and makes the sender token it sends (as `personalclaw inbound webhook create` does), and `hook_register` says exactly what a callback's sender posts. Both addresses take requests only from programs on this machine and only their own token, never PersonalClaw's internal credential; the webhook token must be at least 32 characters, and webhook automations no longer carry the `token_ref` nothing read.**
- **A call to an inbound surface from another machine, refused before the surface reads it, is in the inbound audit and the Security log, as every refusal the surface makes itself is.**
- **Your next message to an agent CLI is sent the moment its last turn ends, on every supported Python, where it could wait unsent until its time limit while the turn before still held the session; whatever stops reading a turn's stream now closes it (`personalclaw.sdk.model.closing_stream`, an SDK addition no app has to change for).**
- **Your answer to a Morning triage proposal is yours, wherever you give it: it runs under an operator ceiling of `ask` and in incident mode, which hold only what the digest does on its own, and `3 yes` from you on the chat channel the digest reached answers it there through the card's own path, its text naming the card and its DM saying how to answer (`GatewayServices.answer_channel_reply` and the `digest-replies` core feature: an SDK addition, used by `slack-channel`).**
- **An artifact an agent on an agent CLI saves, edits or deletes reaches Knowledge and every open page as one saved in the gateway does: a search in Knowledge finds its text, an edit replaces it there, a delete takes it out, and an open Artifacts page shows it without a reload, where none of it reached either until something in the gateway wrote that artifact again.**
- **A workflow step after a loop reads what the loop produced, so the optimize-harness, design-project and goal-pursuit-open-ended templates run past their loop, where the step after it failed "unresolved reference"; a workflow that reads a sequence, parallel or foreach, which produce nothing of their own, is refused when it is saved instead of failing at that step on every run.**
- **A workflow step that refuses stops its run there and says why in its own words: a step's failure is the reason its command gave, where it read "action failed", and the run's way forward says to change what that reason names, the step or what the run was started with; a step that declares its failure ends the run (`on_error: fail_run`) ends it with that reason, and so does a step a safety control refused, whatever it declares; optimize-harness started with no budget stops at its preflight saying so, and a loop whose cycle ended in skipped steps goes on, where both ended "run deadlocked".**
- **optimize-harness's model steps are handed what they are told to read, the candidates the search already tried with their raw diffs, and the winner is filed with its ops; a search that reaches its iteration limit files its winner instead of stopping for you.**
- **optimize-harness holds its `budget_usd`: it measures what the run's model calls cost and stops before its next cycle or scoring would pass the budget, saying so and what it kept. A candidate's score is measured against the target's own finished runs and never read from the proposer's answer, a candidate is kept only when it beats the best score so far, the search tries as many candidates as `max_iterations` says (up to 50), and a target with fewer than three finished runs is refused before the search starts.**
- **A workflow value that begins and ends with a reference resolves each reference in it, so market-monitor's alert no longer fails on its title.**
- **After a restart, a loop's workers and planner, a client of the OpenAI-compatible endpoint that keeps its conversation and a schedule's chat continue the conversation they kept, and their model is given its earlier turns, where the stop's save used to replace it with the turns since the restart; a chat opened from the list or resumed keeps all it was saved with (its colour theme, voice choice, tags, project and task mode), which its next save used to drop; and a chat opened while its saved conversation cannot be read never writes over it.**
- **`personalclaw gateway --headless` serves your channels: it starts your installed apps, answers on Telegram, Slack, Discord or email, asks its approvals there and runs your automations as the full gateway does, behind the same sign-in, with none of the dashboard's pages.**
- **Saving a skill on the Skills page, or the curator aging it, no longer writes its accepted refinements into its SKILL.md: each refinement is added once, after the skill's own text, when it loads, and reverting it removes it completely. The editor edits the skill's own text and lists the refinements applied on top, each with Revert, as the skill's details do, and a skill an earlier save doubled is put back to its own text the first time it loads.**
- **An agent's skill list now decides which skills it is given: on PersonalClaw's own agent its turns are offered only the skills the list names, and its `skill_search`, `skill_invoke` and `skill_resource` reach no other, where a custom agent was offered none whatever its list said and the default agent every skill. A loop's own skills, which you confirm when you review its plan, stay usable on its turns whatever its agent's list holds, and the built-in loop worker carries no list (the one it was seeded with, which repeated its own instructions, is cleared from `config.json`). The Agents page says the list does not apply to an agent that runs on an agent CLI, and the Skills page no longer says such an agent uses a skill.**
- **A chat you continue on another channel answers there: a chat from Telegram continued in a Slack thread answers in that thread, and your Telegram DM is told once where it went, where its answers kept going to Telegram and nothing reached the thread. A channel link now names the channel it is on (`link_channel(…, provider=…)`, `SessionManager.get_channel_provider`, the `links-name-their-channel` core feature; a channel contract change used by `slack-channel`, and a stand-in for the gateway that a channel's tests hand the door takes `provider` too).**
- **A new chat is never given the name of a chat already kept, so a chat opened in the second the gateway restarted, or after the clock was set back, no longer replaces that chat's saved conversation; a save never writes over another chat's conversation, a document's Send to a new chat opens a new chat each time, and `personalclaw run --session` continues the conversation it names.**
- **A memory consolidation no longer undoes what you change in your preferences or projects while it runs: it applies its rewrite to the files as they are when its model answers, and where you changed the same lines, or the lines beside them, it leaves them as you wrote them and the gateway log says so.**
- **Saving History on the Memory page changes only the day you edited: the History editor lists the days and holds one day's file (`/api/memory/history/{day}`), where its Save wrote the recent days into today's file and stored every other day's entries a second time there; the save is a memory write like the others, so keyword search finds what you wrote and a Temporary or Incognito chat's work cannot make it.**
- **A name you give a chat while its title is being generated, a title or note you type on a bookmark while its page is fetched, and an edit you save to an auto-created skill while a consolidation refines it are kept, where the generated title, page title, page text or refinement replaced them.**
- **A secret saved in Settings → Secrets for one project is read by that project's work — its workflow runs and the agents their steps start, its loops and its chats — ahead of a global secret of the same name, and by nothing outside the project: Secrets picks the project by name and says who reads its secrets, and a run's step inspector says which secret each step used and where it came from.**
- **Yes on a Morning triage proposal does what it says: a reply is drafted by the Inbox's own drafting and never sent, a task is filed under the title the card shows, and a Yes admits only its own kind of action. The digest no longer offers a Yes it cannot carry out: a reminder, an Inbox action on a run or a chat, a reply to a message that takes none, or a second proposal for one item.**
- **A proposal to refine an imported skill, or any skill kept in a folder, shows in Skills → Proposals, and it opens, accepts and rejects there and from its Inbox row; one filed before is moved into the queue the first time the queue is read, its Inbox row with it.**
- **Accepting a refinement of a skill in a folder that was removed since adds it as a new skill, as its review says, instead of failing.**
- **A merge restore, a folder sync and an archive import bring in every row of the other home's learning log (its captures, capture passes, budget samples, ablation sweeps, curator changes and surfacing events) once each, where rows whose number this home had used were dropped and an imported archive's log was left out, and a proposal still names the captures it was compiled from after it moves.**
- **An archive imported in merge mode brings its knowledge library, vocabulary and project memories into yours row by row, each item under its own tags and its documents opening here, and the summary says what became of each store (merged, copied, or left unchanged and why) instead of reading "workspace (merged)"; a merge restore or a folder sync no longer files the other library's items under this one's tags or leaves Knowledge with a second Artifacts source.**
- **After the gateway restarts, a message on a Telegram, Slack, Discord or email thread continues the chat that thread is linked to, with everything said before, and its answer goes back to the thread, where it used to start a new chat with none of the conversation; a Slack thread imported with Link to dashboard is answered in Slack too.**
- **Editing an automation changes only what you changed: moving an Invoke Agent automation's time on the Triggers page no longer drops the files it may change, its capability and its turn cap, which its editor now shows; an edit from the Triggers page, the chat or `personalclaw cron update` keeps every setting it does not send, and removes one only when it is cleared.**
- **The optimize-harness workflow template runs in a `uv tool` install and the desktop app: its steps run this install's own `personalclaw`, and in any bash step, hook or schedule `personalclaw` is now this install's own CLI rather than whatever `PATH` holds.**
- **A Knowledge item whose text the content safety scan withheld shows each step after the one that read the text as not run, saying why, where those steps read as done though nothing they made was kept.**
- **A drafted reply that names a note with no text says why: a note Knowledge refused, or whose text the scan withheld, says so in the item's own words, and one read with nothing found says no text was read from it, where each was said to hold no text yet.**
- **In the desktop app, the agent has its memory, automation, prompt and subagent tools, agent CLIs get PersonalClaw's tools, documents, sheets, decks and PDFs can be written, and the workflow templates and the bundled skills are there, where the app left out every part of PersonalClaw that is loaded by its name.**
- **In the desktop app, what needs a Python program of its own is refused before it starts, saying the desktop app can't run it and the version installed with uv can, where it failed with a usage error or said nothing: an app with its own Python server, a worker, an engine, parse scripts or packages the desktop app does not carry (its Store card, Library card, install and Activate say so, and one already installed is never started), Install engine, an app's own tests, and on Linux a command in the sandbox, which never runs outside it.**
- **Model and channel apps whose SDK the desktop app carries (OpenAI and the OpenAI-compatible ones, Anthropic, Slack) install in the desktop app, where their install asked for a pip it does not have; and `personalclaw doctor` there no longer reports its packages missing and its pip broken.**
- **The desktop app leaves alone the Python packages the version installed with uv installs for its apps in the PersonalClaw folder they share, where it deleted them each time it started.**
- **When the desktop app's gateway cannot start, the app says so at once, with how it exited and its last message, and Start Again starts it again, where Retry waited two more minutes for a gateway nothing had started.**
- **A model your Ollama answers from Ollama's cloud (its tag says `cloud`, or the server says it answers it elsewhere) is no longer taken for a model on this machine: it is unpriced until you price it, so a daily dollar cap refuses it, it is not tried first as local, its prompts get the outbound scan your settings ask for, and Settings shows it running off this machine (`ProviderRegistry.register_type(passes_on=…)` is an SDK addition, used by `ollama-models`).**
- **A snapshot or export that fails reads as failed on Settings → Backups, with the reason in plain words, beside when it last worked and the newest snapshot a restore can still bring back; a note says when it starts failing and when it works again, the Doctor and `personalclaw doctor` report it, and an export that failed part way is tried again in full instead of reading as done.**
- **An automation whose action's app is gone, whose secret is not stored, or that has no action is a refused run that says which, shown as its last run on the Triggers page and told to you once, instead of being skipped without a word at every fire; Run now fills a `{{secret:…}}` as a scheduled run does, and a run due while the apps are still starting waits for them.**
- **The chat the dashboard opens for a conversation a chat channel runs itself shows the turns the channel writes after it opened, where a gateway stop saved the copy it opened with over them, and the name the channel gives the conversation, which its saves keep.**
- **A heartbeat pass no longer deletes a task you save in HEARTBEAT.md while it runs, or undoes an edit made meanwhile: it takes out only the tasks it finished, from the file as it is when its turns end, and leaves every other line exactly as written.**
- **Signing in to a remote tool server works in the desktop app: its sign-in page opens in your browser, and the Tools page says it opened there and when you are signed in; a sign-in page that did not open, in the app or in a browser that blocked its tab, is said, with its link.**
- **Restart brings the desktop app's gateway back, where the restarted gateway used to exit at once and leave the app with no gateway until it was quit and opened again; and when its gateway stops on its own, the app says what happened and offers to start it again.**
- **In the desktop app, MCP servers, agent CLI sessions, the commands an agent runs and computer use start instead of exiting at once with a usage error, and on a Mac the commands PersonalClaw sandboxes run inside the macOS sandbox, whose check always failed in the app.**
- **A lesson update memory refuses leaves the lesson it would have replaced as it was, recalled and in every prompt, and is answered as not saved, saying why: on the Memory page, to the agent's `memory_remember` and to `personalclaw learn add` (`MemoryService.lesson_refusal` is an SDK addition no app has to change for).**
- **A lesson an earlier version left replaced by a lesson that was never kept comes back when its memory opens, and a lesson taught again after what replaced it was removed is no longer deleted by the Health sweep.**
- **A Temporary chat's work, or an app's not given your memory, no longer raises the confidence of a lesson it repeats.**
- **An accepted self-model principle that memory refuses no longer displaces one of yours, and its accept says it was not written; a fact consolidation replaces points at the fact that replaced it, never at a key that holds nothing.**
- **A code or config file attached in chat or to an Inbox message (`.py`, `.json`, `.yaml`, `.sh`, `.ts` and every other kind the library keeps as code) reaches the agent as its text, scanned and fenced like any text attachment, rather than as "no extractable text content"; the sent message's preview shows that text masked as the agent got it.**
- **An automation set to Silent posts no note when the agent it started finishes well, so an app's scheduled job no longer leaves one in the bell every time it runs; a failure still goes where its "If it fails" setting says.**
- **A gateway started on a port the system picks (`--port auto`, as the desktop app starts one) names its sign-in cookie for that port, so a password sign-in or a pairing on it stays signed in.**
- **Cancel on the update screen stops the update: it stops the installer, puts a git clone back on the commit it was on, and the screen says what that left, where it used to close and say "Update cancelled by user" while the update went on and the gateway restarted into the new release. Once the new release is installed the update can no longer be cancelled, and the screen says it will finish; a Ctrl-C of `personalclaw update` stops it the same way and says so.**
- **Each folder's own memory can be seen and removed, and the work done for a folder chat reads it. Settings → Memory lists every memory you have under "Memory of", each named by its folder or said to be gone with it, and shows, forgets, exports and removes a folder's memory as it does the one every chat shares; `memory_list` and `memory_forget` reach every folder's lessons, so do `personalclaw learn` and `personalclaw memory` (`personalclaw memory partitions`, then `--partition`), and the memory vault mirrors each folder's memory under `folders/`. A subagent's first prompt and its `memory_recall`, and a workflow step's, read the memory of the chat the work is for: that chat's folder's first, then the shared memory, labeled, searched by the task. A project keeps one memory, its bound folder's: its runs and its routed context (`get_context`) read what its chats keep, and what an earlier version's runs kept in the project's context folder moves there at the next start. `ContextBuilder.build_message(memory_folder=…, recall_query=…)` and `ContextBuilder.build_session_context(memory_folder=…)` are SDK additions no app has to change for.**
- **An agent on an agent CLI works with your workflows as an agent in a PersonalClaw chat does: it finds the ones you have, a run it starts runs to the end in PersonalClaw and its chat's Stop ends it, and a pause it lifts lets the run carry on. It was told "no workflow definition named …" for a workflow you have, and a pause it lifted stayed on. A Temporary or Incognito chat's batch starts, and so does a workflow its agent on an agent CLI starts, each keeping the chat's setting and staying on its model: both were refused.**
- **An agent your chat started can save a lesson: its `memory_remember` was refused as an unknown session and told to start a new tab. The lesson is saved where the chat it works for keeps memory, filed under that chat, and work for an Incognito or Temporary chat is told why nothing was saved.**
- **A memory data-event trigger fires only for a write that is stored: one refused in a Temporary chat's work or in an app's not given your memory fired it before it was refused, and so did a write the memory turned away (an automatic one that could not replace a fact you set, or one too unsure to keep).**
- **A workflow a Temporary or Incognito chat starts on its first turn keeps the chat's setting, and work for a chat whose setting cannot be read reads and keeps none of your memory and says why: both used to run as normal work.**
- **In Settings → Memory a focused explorer row and the graph's Records and Entities switch show their whole focus ring: a row the list showed only in part lost the bottom of its ring when Tab reached it, and the switch lost its top and left edge.**
- **The captions under each device in Settings → Devices, and under each sender and group in Settings → Sender trust, are readable in the dark theme: dimmed, they fell below the contrast text needs.**
- **Subagents, batches and workflow steps run in Temporary and Incognito chats, on the chat's own model and no other: they were refused every model, the chat's own included, and an Incognito chat's workflow step resumed after a restart started unmarked and on another model.**
- **An automation whose agent or workflow run fails every time pauses itself and says why ("paused after 5 failed runs: …"), its history and last run say how that work ended, a run you stopped reads as stopped rather than failed, and switching a paused automation back on makes it run again.**
- **A workflow your agent starts from a chat runs to the end, as one you start does, and keeps that chat's Incognito or Temporary setting; a pause your agent lifts lets the run carry on; and a run left with nothing driving it is picked up again instead of reading "running" on its first step for good.**
- **Stopping a loop or a chat's turn ends the processes its commands left running in the background, a server that detached itself included (a test fixture's database ran on for hours after its loop was stopped), and so does the turn's own end, a loop's ending, an automation's command exiting, a workflow's workspace teardown and an agent CLI's process ending.**
- **A chat working in a folder keeps what consolidation and its own turns learn in that folder's memory, with or without an embedding model set up: the folder's chats recall it and chats elsewhere no longer do. The lessons consolidation draws from it apply in that folder, a chat in a folder also follows the lessons taught for every chat, and `memory_recall` reads the asking chat's folder first. The episodes and session summaries an earlier version filed in the global memory for such a chat move to its folder at the next start; the facts, lessons and daily history entries stay where they are, since no record ties them to one chat. `ContextBuilder.get_memory_for(writes=…)` and `MemoryService.lessons_context(beside=…)` are SDK additions no app has to change for.**
- **The gateway and web container images build again: the stage that builds the dashboard copies every file outside `web/` the dashboard imports, the voice phrases included.**
- **The development Compose overlay's gateway starts instead of exiting on a flag the CLI does not have.**
- **An app's Python packages and its engine install on a Debian or Ubuntu system Python: pip is one of PersonalClaw's own dependencies instead of something the interpreter's `ensurepip` had to provide, and `personalclaw doctor` shows it on a `pip:` row.**
- **Updating a git clone installs it with the tool that made its environment: `uv sync --locked` for one uv made, which can have no pip at all, and `pip install -e .` for one pip made. When that tool is not on PATH the update changes nothing and says what to run, where it used to check the new release out and then fail to install it. The dashboard's Update and the staged auto-update are one update now, and a wheel upgrades with the tool that made it as well.**
- **A git clone's update whose install fails puts the clone back on the commit it was on and says nothing changed, where it used to leave the new release's code over the old release's packages; when git cannot put it back, it says where the clone is and the one command that does. `personalclaw update` runs the dashboard's update now, so it installs before it builds the dashboard, and a gateway that stops mid-install puts the clone back first.**
- **Core's test suite builds images, runs containers and starts the Compose stack only where `PERSONALCLAW_TEST_CONTAINER_RUNTIME=1` is set (CI sets it), and names a test that would otherwise; the programs a test starts keep their caches, logs and shell history in its own folder, and every test loads libraries the way every `personalclaw` command does.**
- **Each deep-research run keeps its RESEARCH.md in its own folder, and its rounds, its judge and its Document panel all read that one file: a new run starts empty instead of from the last run's report, and continues an earlier run only when its `continue_from` input names it.**
- **With several tool servers set up, the agent still sees every one of PersonalClaw's own tools: a turn's catalog names each of its groups, what it is for and all its tools first, your servers and apps share the room left, the tools your request is about first, and a last line says what was left out and that `tool_search` finds it. The catalog no longer runs past its size, and `tool_search` cuts its answer after leaving out what the run is not shown.**
- **Cancelling a file you are adding to Knowledge stops it: while it uploads the form says so and offers Cancel upload, and its Cancel, Back and leaving the page stop it too, so nothing is added or processed. A cancelled upload in Knowledge, a chat or Files is removed from the gateway at once, and an upload that has all been sent no longer offers a cancel that could not stop it.**
- **The gateway keeps answering while a large file lands: assembling, moving, hashing and writing an upload, the content check of a large text file, a Files move to another disk, a Self-QA evidence seal and the first document a gateway reads no longer stop every other request, chat and approval for as long as they take.**
- **A call that did not run says why on its card, live and after a reload: the chat's mode, the shell denylist, a hook (one that blocked it after you allowed it too), or an unattended run with nobody to approve it. A call an agent CLI keeps failing the same way says so on its card, and a turn's footer says what fed it, what it learned and its telemetry the same live as after a reload.**
- **An exit criterion an agent sends as `"met": "false"` stays unmet, so its task, and a loop waiting on that task, no longer close before the work is done. A plan step's `completed`, a task list's `repeatable` and a project run's `attended` sent as text are read as the word they spell too.**
- **A boolean an agent sends as text is read as the word it spells in every tool, not only in tasks: `"replace_all": "false"` no longer replaces every match, a workflow step configured `"redo_effects": "false"` does not fire its effect again, `"require_hitl": "true"` asks you, an automation an agent switches off with `"enabled": "false"` stops, and a loop whose judge answers `"done": "true"` finishes.**
- **A criterion or plan step that is neither text nor an object is refused, saying which one it is, instead of being saved as an empty criterion that kept its task open; and the agent is told to complete a task's criteria only when that is why its update was refused.**
- **A Goal, Code, Design or Research loop no longer asks its worker to redo a step you declined: the cycle ends there, saying what you declined, and the loop waits for you, on its page and in the Inbox, until you steer, resume or stop it. Its planner does not retry a draft you declined, and Resume carries a waiting loop on instead of stopping it again on the question it waited on.**
- **An MCP server whose first start is still installing what it runs (an `npx` package, say) is left to finish instead of being stopped part-way, which left the package cache half-written and the server failing on every start after; its card says it is still starting and reads its true state once it has, with no leftover error from an earlier probe.**
- **A note about background agent work is named by the run, its title or the first line of its task, not "Subagent `<id>` failed", and says what happened or why it failed; the same failure again within the hour is not told again, and an automation set to collapse repeat failures no longer tells each repeat in the bell anyway.**
- **A memory search index that cannot be built never deletes the memories beside it: a working folder's facts and episodes, kept in the same database, stay where they are, a damaged database is moved aside with a notice instead of deleted, and the Doctor and Settings → Memory → Health say when keyword search is degraded and why.**
- **A General loop no longer asks you again for a step you declined: the cycle ends there, saying what you declined, and the loop waits for you on its run page and in the Inbox until you tell it what to do instead, resume it or stop it. The step's row and the run page's “Declined by you” say what you declined, and a steer sent to a running loop now reaches its next cycle.**
- **An automation run that a restart or a stop cuts off, an agent its Run now started included, reads "interrupted by a restart" in its history instead of "failed · cancelled", waits on the Triggers page with Run now and Dismiss, and the next start says once in the bell which runs were interrupted; a run the 30-minute deadline reaps now has its row in the history.**
- **The phone's companion page stays current while it is left open: a loop that ends leaves Running, a task finished at your desk, by the agent or by a loop leaves Tasks, an approval answered elsewhere leaves Approvals and the Inbox, a new notification shows in Recent, and every lane reads again when the page is shown again or reconnects. A running loop there reads the status and cycle its cockpit shows, and Home's ready tasks follow a task change at once.**
- **Exit criteria an agent sends as the text of a list are read as that list, so its task can be marked done once they are met: they were saved as one criterion holding that text, and the task stayed open. A task's plan, labels and prerequisites, task search filters, and a project run's plan and goals are read the same way, and a run goal sent as one sentence is one goal, not one per letter.**
- **A room member's call that needs your approval asks you the way a chat's does: it is listed in the room, on Home, in the Inbox and on your phone, named by the room and the member, and runs only on your Allow; a Deny, an ask nobody answered and an ask with nowhere to go are each refused, and the room says which.**
- **A call a room member's agent CLI runs without asking is said in the room and audited as one that never asked, under the member's name, and a read-only member's turn stops when such a call may have changed something. The heartbeat's and a subagent's result turns on an agent CLI audit theirs the same way.**
- **A room member is told what its tools may do: a read-only member's instructions say its tools are read-only and that it may not write, edit or run a command, so it no longer offers a change it cannot make.**
- **A sender you revoke in Settings → Sender trust is a stranger again at once: their next message gets the pairing note and you are told, where it got no reply and you heard nothing within a day of their first message. Sender trust also lists the people who messaged your agent and aren't paired, with how many messages and the last one's time, so someone who keeps writing after the one reply and the one notice is never lost.**
- **What an app's backend, background worker and engine print reaches the gateway's log, masked and tagged with the app, instead of being thrown away, and an app's panel under Apps and the Doctor say how a process that is not running last ended, with the last lines it printed.**
- **Ask the agent about your automations and it reads them: `automation_list` says whether each one runs now, when it last ran and how that went, and when it runs next, marks the ones that need you, and every turn says how many need attention and which tool reads them.**
- **A Code loop's task worktrees take the memory their workers kept with them: a worktree's memory partition goes with the worktree, one an earlier version left behind goes at the next start, a memory partition's lesson evidence is in every snapshot, and Doctor no longer reads “Durability degraded” over them.**
- **A named agent is handed its own instructions and voice wherever it runs: a spawn, a workflow step, an automation or an app run that names it ran on the Background prompt, a webhook on an agent saved in Agents was handed the safety rules alone, a room member had its role line alone, the heartbeat and `personalclaw chat` left out the default agent's own instructions, an agent made from a marketplace definition had none, and a chat or loop on an agent kept only as a file under `agents/` could be handed the default agent's instructions and voice in place of its own.**
- **A new snapshot no longer replaces the only verified one: the newest snapshot a restore drill passed on stays until a newer one passes a drill, a snapshot run names each snapshot it removed and why (Settings → Backups, its audit row and `personalclaw snapshot`), and the drill line says when the file it checked is gone.**
- **"Loosen a security setting?" names what it changes, from and to ($33.50 → $10,033.50, the sync transport by name), and a raise of ten times or more asks for a second look; Cancel or a refused save leaves the stored value in the field, and the daily dollar cap takes cents.**
- **A skill you installed or imported can use the files it ships, such as the template its instructions name: the agent's file tools read a skill's own folder with no approval and never change it, and `skill_invoke` names that folder.**
- **Hands-free voice hears its phrases however speech-to-text spells them, so “Send it. Nevermind.” throws the dictation away instead of sending it.**
- **“Speak replies aloud” and the hands-free settings apply at once to a chat that is already open, and switching “Speak replies aloud” off stops a reply being read out.**
- **A reply is read out in one tab only, the one that sent the message or where Speak was pressed, and Stop also silences the sentences still on their way.**
- **Opening System status on a busy machine no longer blanks the app: a reading the gateway could not take shows “—”, and a header control, popover section or Home band that fails to render shows “Couldn't show …” with Retry in its place while the rest of the app keeps working.**
- **System status reads the machine once however many pages ask at the same moment, and a CPU reading that timed out shows “—” instead of 0%.**
- **A Code loop task whose finished work conflicts with your branch keeps that work on its own branch and asks you: redo it on top of your branch, resolve the conflict yourself and Resume, or drop it. It was reset and run again, twice at most, with nobody asked, work you had approved included.**
- **A Code project that finished or was stopped has nothing queued: its Tasks rail reads the tasks it left unfinished as not done, never queued or waiting for a stage.**
- **An automation's run history says when each run started and finished and how long it took, every fire moves its run count and last-fired time whatever started it, and a run that did its work without a model it needed, such as a digest with no summary, is recorded as degraded rather than as a success.**
- **Compacting a conversation keeps every tool call with its results, so an agent no longer disowns a fact it read from a result the compaction dropped, and the record of what was folded no longer says a call that answered never finished.**
- **An image gets its next version on an image model that makes new images and edits none: `image_generate` saves a new image as an existing one's next version (`slug`, which replaces `edit_artifact`), sends an image to be edited (`edit`) only to a model that edits, and refuses an edit the model cannot make before you are asked to approve it; Iterate with agent offers the way the model in use can take.**
- **Regenerate on a chat image whose artifact was deleted makes it again from the prompt it was made with, not from its caption.**
- **A Verifiable loop runs its check in the folder its worker writes to, so a check that passes finishes the loop with one notification; every cycle's check, and its judge's answer, is shown on the loop's page, and a check or judge that cannot run says why.**
- **The dashboard no longer stalls while the background model is busy: a chat's organize suggestion, the prompt suggestions and an attachment's reading answer at once and arrive when the model has answered, each chat keeps one such read open at a time, and a read that ran out of time no longer says the server did not respond.**
- **A loop's ending says why it stopped — the judge's own reason when it could not decide, how long an ask had really waited when a step's time limit ran out, or the budget it was given — and what to do about it; "Change the workflow" is offered only when a step is the cause, and the Loops list's status, stop reason and error agree.**
- **A workflow step whose answer ignored its declared schema fails, saying what was asked for and what came, instead of reading Done; a loop whose steps keep failing is no longer read as finished.**
- **Onboarding's first loop saves its note in your workspace, where its tools reach on a fresh install, and the run's page shows the note as its document.**
- **A workflow step can be inspected while its run is live: Inspect shows what it has been given so far, and its output once it finishes.**
- **A reply names a file in your home from `~` (`~/Notes/…`) and the chat opens it as written, so an answer no longer cites a folder that isn't yours: the agent is told what `~` is once, and the file tools, the places note and the request show every path in your home from `~`.**
- **A skills marketplace an app adds leaves with the app: once the app is switched off or uninstalled, Skills > Browse no longer lists it, and a search, preview or install that names it is refused instead of running the removed app's code.**
- **Settings → Memory → Health shows the search index's size beside the embedded episodes it holds, and the Doctor's index check reads "N of M embedded episodes indexed": the Embedded count also counts the facts and lessons recall compares by their own vectors, so it is no longer compared with the index.**
- **A web watch whose checks are refused or find nothing on the page to track says it cannot fire, on its panel, in the list and to the agent, shows its last check, and reports the problem once to where its failures go, the Inbox by default.**
- **A chained automation its depth cap or a loop refuses leaves the reason in its history.**
- **The agent's file search finds a word whatever its case: `grep` and `glob` ignore case unless the pattern has a capital letter, and take `ignore_case` to choose either way, so "dentist" finds "Dentist" and "pick up" finds "Pick up".**
- **Consolidation reads every memory the bound embedding model embedded, with or without faiss: the width a model writes is its newest vector's, never a 384 default, and the memory search index takes its width from its vectors. Without faiss the memory stats count no index, and Settings → Memory → Health shows the Doctor's search index check with its Fix.**
- **A record deleted on one machine stays deleted when the other machine's older copy arrives, and the delete reaches the other machine, for every kind of record a sync carries; a change the other machine made after the delete waits in Settings → Backups → Conflicts to review, to keep it deleted or bring it back.**
- **A sync keeps this machine's newest copy of your records in the shared store, not a copy per sync: it sends one only when your records changed, reads only the newest copy of each machine, and removes a copy a newer one replaced; Settings → Backups → Sync says which copies the store keeps (an SDK addition, `SyncTransportProvider.remove` and `removes_old_copies`, used by `dir-sync` and `s3-sync`).**
- **A sync whose copy the store did not take, or whose registry never named it, reads as failed on Settings → Backups → Sync, instead of as a sync that went through.**
- **A Deny on an agent CLI's call that it can refuse only by ending its turn says so on the approval card before you press it, and the turn goes on: the agent is told which step was refused and asked to carry on without it, the chat says so, and the audit row of every decision on an agent CLI's call names the answers it offered.**
- **A turn whose agent CLI connection closes after it made calls is no longer sent again on its own, since that could repeat them: the chat says so, and Retry sends it again.**
- **A queued, retried or reported turn that runs past its time limit ends saying so instead of as a reply cut short, its clock stops while one of its calls waits on your answer, and a loop's turn says it once.**
- **An agent CLI is called by its app's name in the Store everywhere: a loop's Runs on, a room's member picker, the Agents page and the agents it lists name it as the chat already did, never by its id.**
- **Changing where an automation's results go from chat or the CLI is checked when it is saved: a chat channel named by its name is that channel, anything that is not a route is refused with the ones there are, and the reply says where results and failures go and whether the automation runs now; a task made in chat without a channel now sends you its result.**
- **A model that runs out of output room before it answers is asked once more, briefly and without extended reasoning, and a chat turn, subagent or workflow step it still can't answer ends failed saying so, never "completed" with no response; the model-call log records such a call as `output_cap`, every provider the native loop drives says when it stopped at its cap, and a subagent's live status names its runtime, model and calls (SDK additions `LLMEvent.output_cap` and `FailureMode.OUTPUT_CAP`; `bedrock-models` reports its stop reason).**
- **The Morning triage reads proposals a model wrapped in a markdown fence or a sentence instead of refusing them and ending Degraded: every check and parser of a model's JSON answer (triage, prompt-card import, workflow infer nodes and judges, knowledge extraction, loop planning) reads it the one way the call that asked for it did.**
- **A knowledge step's time limit counts only its own work: a video's frame extraction is no longer failed as out of time while another step held up the gateway, a step stopped for its time stops the ffmpeg or model process it started and its item offers Run again, and a step whose own request timed out says so instead.**
- **A video's frames are taken across its whole length, not its first 70 seconds, the steps that read them take frames from all of it, and the video's page says how many frames were taken, across how long, and when.**
- **The gateway keeps answering while an item's vectors are written: each ingest waits for the embedding model beside the gateway's requests, as a re-index does, instead of stopping every request for as long as the model took to answer.**
- **Memory recall no longer stops the gateway and answers in time: it embeds the question once instead of every saved fact and lesson again, runs off the event loop, searches by keyword (and says so) when the embedding model is slow, stops when nobody waits for it any more, and a re-index never makes a search wait; a recall or tool call that runs out of time says what timed out.**
- **The gateway keeps answering while a chat turn, a webhook, a heartbeat or a subagent puts its message together, while a send's agent suggestion is worked out and while a re-index starts: the embedding model is waited for off the event loop, and skill descriptions and agent specialties are embedded in the background, once per model.**
- **Each background chore of a chat (its title and tags, its organize suggestion, its follow-up suggestions, its memory consolidation) is sent only its own prompt: the chores of every chat shared one conversation that grew all day, so a consolidation could store what another chat said as yours, and the chores slowed to minutes.**
- **The Inbox sorts each new message on the background model, a few per call, and shows one it has not sorted as "Not sorted yet" (one it could not sort says why, with Sort again); a notice, a note or an agent's post carries no made-up verdict, Mark accurate / Mark wrong appear only on a verdict or draft a prompt produced, and a verdict is credited to the prompt that made it. Settings → Inbox → Sort new messages turns it off.**
- **A merge restore no longer deletes your newest notifications: every bounded log keeps its newest entries by when each happened, a merge puts an archive's older entries where they belong in time (notifications, run history, feedback, the model-call audit, the security log), and the bell lists what a merge brought in without a restart.**
- **A replace restore refused while the gateway runs names that gateway's pid and port.**
- **A scheduled report says what it reads — your knowledge, over which window, and never the web — on its card and in the form that makes it; a report with no tags reads what is new anywhere in your knowledge, and a run that finds nothing new says so on the card and in Run now's answer, which says what the run found rather than that it started.**
- **A scheduled report's time is one schedule: changing or switching its automation on the Triggers page changes the report, changing the report keeps what the Triggers page set on its automation, every fire of that automation runs the report, and a run that does nothing is recorded as such rather than as a success. A report can be edited from its card, and the Triggers page says which automation is a report's schedule.**
- **Stopping a chat turn stops what it started: a batch of tasks it handed to `subagent_run`, a subagent it started and the approvals they were waiting on, each saying its chat turn was stopped, while what an earlier turn started goes on (an SDK change: `SubagentManager.stop_children_of` is now `stop_agents`, which `slack-channel` does not call).**
- **A workflow run that is stopped, fails or is deleted ends a batch one of its steps started, saying how the run ended.**
- **An approval's Inbox row says how it ended (approved, denied, expired, cancelled) instead of still reading "is waiting for your decision".**
- **An automation's Allow no longer says its agent may change files in a working folder you haven't trusted: it says the agent only reads there until you trust the folder, and a run held back that way, or by a folder you stopped trusting since, says why in its history, on its trigger and in the note it sends when it ends.**
- **A working folder written from `~` is the folder you trust: its trust was looked up under a folder named `~` inside wherever the gateway was started, so trusting the folder never reached it.**
- **An automation that only reads no longer asks you to trust its working folder: the request said it wanted to run project scripts.**
- **A batch of subagent tasks where one may change things can start: it asks you once, in the chat that started it, the Inbox, your phone and your channel, naming each task and what it may change, and starts on your Allow; Deny ends it declined, and a run with nobody to ask is refused saying why.**
- **A batch of subagent tasks tells the chat that started it how each task ended, in one turn its agent reads next, instead of leaving it to poll; its run is recorded as that chat's batch, so the Work board folds it away like other work an agent started.**
- **An approval a chat's subagent or batch asks for can be answered from its card in that chat, with Allow or Deny.**
- **Starting subagents asks you at most once: a batch whose tasks only read starts where the chat's own subagents would, or asks once for the whole batch, instead of every task asking for itself. The chat shows one card per batch, which says it waits for you and then follows its run, naming a step that waits and what for (the agent is told too); its tasks are listed in the chat's Activity panel; its ask names the batch, stays in sight in the chat until it is answered, and no longer says a batch that only reads writes files; and an ask still waiting when PersonalClaw restarts is asked again, or the chat is told the batch never started (SDK: `LLMEvent.work_asks`, an addition no app has to change for).**
- **A read-only subagent on an agent CLI is offered only its read-only tools, and a call to any other is refused in the same words a native subagent's is.**
- **A read-only run told it may not call a tool says so in plain words, and is told which MCP servers' reads it was not shown and where you trust their read-only labels.**
- **An automation allowed to change a file can change it: its edit of the very file its Allow named was refused, and only that file can be changed.**
- **An automation run whose own limits refused calls it made is recorded as refused, naming the calls, instead of as a success.**
- **A reading automation refused a tool of an MCP server whose read-only labels you have not trusted is told so, and where you trust them, and that its file tools read the folders you shared.**
- **Learning reads only what you typed: a saved prompt's text, an attached file, a pasted block, a theme's persona or an automation's message no longer becomes a lesson, preference or glossary entry of yours, and what was learned from such text before is retracted (Memory → History can undo it) or offered for review under Learning → Proposals.**
- **A proposal under Learning → Proposals shows the text it rests on as written, a line each, without the markers meant for the model.**
- **A replace restore brings each automation that runs on its own back paused and says how many and why, so a copy restored onto another machine no longer repeats every brief and digest the original still sends; Resume all on the Triggers page, or each one's own Resume, switches them back on (`Trigger.restore_hold`: an SDK addition no app has to change for).**
- **Every approval card shows what it would run and where it came from: the workflow run page, Mission Control, Home's To triage and the Inbox show the tool, its risk, what it can touch, the whole command or path behind Show all, and the loop, workflow step, trigger or chat that asked; a channel's prompt names that source too, where a loop's call read "[chat]".**
- **A loop a spend cap refuses is paused, not failed: its planning or its cockpit says which cap, what was spent and what the call needed, links Settings → Guardrails, raises one Inbox item and one notification, and tries nothing again until you resume it; a chat, a workflow step and a subagent say the same words, and a workflow run a cap stopped links the cap, says when it resets on your clock, and offers Retry once it has room instead of telling you to change the workflow.**
- **Every time the gateway stores or serves carries its offset, so a browser or phone in another timezone reads it right: a watched folder polled a moment ago says "next in 5m", not "next in 3h", and the library, chat transcripts and rooms read the times they already hold as the instants they were.**
- **Claude Sonnet 5.5, Opus 5.5 and the other current Claude models have their list price under every id a service calls them by, a Bedrock inference profile (`global.`, `us.`, `eu.`, `apac.` …) priced as its base model, so a daily dollar cap no longer refuses them; Opus 4.5 to 4.8 are priced at their list price, not three times it.**
- **A speech, embedding or image engine that runs on this machine is free, as Ollama there is, and one at an address elsewhere is not: `ImageGenProvider.hosts_model` declares a backend whose model server runs the model where it is (an SDK addition, used by `local-image-gen`).**
- **A call refused for having no price says how to lift the refusal: price the model ($0 if it costs nothing), or set Max dollars / day to 0. A chat or planning turn a dollar cap stops says which cap and how to lift it, not "an error PersonalClaw doesn't recognize".**
- **Usage, the daily budget meter and the model-call log show one figure for each model call: a turn a dollar cap stops part way is in Usage for the calls it made, a call to the model an agent names is charged as that model, and a turn's cost is the sum of its calls' own prices.**
- **The agent's `web_fetch` opens a link you typed or pasted into your message, or the source link of a library item you attached, instead of refusing it as one "not surfaced in the conversation"; a link that appeared only in a fetched page or a tool's output is still refused, now in words that name the rule and ask you for the link, and Network egress still bounds every fetch.**
- **`personalclaw restart` starts the service installed for this home after `personalclaw stop`, instead of a gateway with no restart on a crash and no start at login; `stop` says what starts the service again, `status` names it, and none of the three touches a service installed for another home.**
- **The agent's `grep` leaves out binary files, as `grep -I` does, rather than returning lines of a database's or an image's bytes.**
- **An MCP server that lists a tool with no description, or a tool whose name a model provider does not accept, no longer fails every chat turn: the tool is offered with a description written from its name and inputs (shown on the Tools page too) and under a name every provider accepts, and one that still cannot be offered is left out and logged.**
- **An MCP server's card says how its start really ended: it exited, with its exit code and the line that says why, or it did not answer in time; what it wrote to its error output is behind Details (`McpServerInfo.detail`: an SDK addition no app has to change for), and the card updates as soon as the gateway knows, without a reload.**
- **An MCP server that fails to start three times in a row is stopped, with Retry on its card, instead of being started again by every chat turn and every look at the Tools page.**
- **A scheduled time missed while the computer slept is put up for review, the same as one missed while PersonalClaw was stopped, instead of run late on its own; a schedule's Advanced "If a time is missed" chooses between waiting for you and running it once, late, and the agent's automation tools take the same choice (`catch_up`).**
- **Changing a chat's agent, agent CLI, model or reasoning effort while it answers (Route on the routing chip included) stops that turn, ends a permission it was waiting on as not run, and answers your message with what you picked, saying so in the chat; the composer offers Steer only while the running turn can take a message in, and Queue otherwise.**
- **A call an agent CLI ran without asking you says so on its own card, live, after a reload and in the chat's export, and a reloaded chat shows the same steps it showed live, with no extra rows for a denied or unasked call.**
- **A note the agent cites in a chat opens from the chat, by its path or its file name alone, and so does a file in a folder the agent may read.**
- **A workflow step, a batch's review leaf included, reads the folder its batch was started in and its project's folder, read only, instead of finding only its empty working folder.**
- **The agent no longer reads the knowledge library's own database as a file or from the shell; it is pointed to `knowledge_search` and `knowledge_get` instead.**
- **A chat channel's Owner names you as the channel knows you, with its id for you under it ("Telegram id …" when it knows no name), and says "Paired." once.**
- **Deny on an agent CLI's request declines that call and lets the agent go on, and the step names the answer sent; an agent that still ends its turn after a Deny is said to have stopped after it.**
- **Stop on an agent CLI's turn ends it as stopped, never as a timeout or an unrecognized error, keeps the agent's process for the next turn, and starts no replacement after a hard stop.**
- **An agent CLI's Test that fails says why: the agent's refusal in its own words, how its program ended (its exit code and last output), and what to check.**
- **An agent CLI's turn waits for its answer however long it thinks after its last step, instead of ending after 90 seconds of silence, and an answer that arrives after its turn ended is never shown in the next one.**
- **Each step a knowledge item skipped says why and what fixes it (a video with no Image · Modality model names it for its classifier, OCR and Vision), a step that does not apply says so, and the item offers to run again once the missing model or OCR app is there.**
- **A reply or a step you are waiting for (a chat's answer, its schedule, a page's task analysis) goes ahead of background work on a local model, moves on to your next model after a short wait, and says why while it waits.**
- **A model that answers with nothing, or not in the shape asked for, hands the call to the next model of its chain.**
- **When the skill reviewer could not run, the Proposals page says so and why (which model failed, and how), never that it found nothing.**
- **Background chores (a chat's title, its memory consolidation, the suggestions) move on to the next model of their chain when the first is paused after repeated failures, and a title or consolidation no model could answer is done once one answers again.**
- **A background call is cut after five minutes and capped in what it may write, so a local model is never held for twenty minutes by one chore that answers nothing.**
- **Every model in Settings → Models has a Test for the use case it is listed under, hosted or on this machine, and one that can't be tested says why: `untestable_reason()` on the speech, voice, diarization, embedding and image provider classes (an SDK addition no app has to change for).**
- **An app's log lines reach `gateway.log`, `personalclaw logs` and Settings → Diagnostics → Live logs from the moment its code loads, an app installed after the gateway started and a module logging under its own name included, and those three and the console show the same lines.**
- **`personalclaw logs` on a macOS service shows the gateway's log lines (launchd's `gateway.err`), not only what the gateway printed.**
- **A read-only subagent is offered only the tools it may use, including the shell for commands that only read; a call to anything else is refused as outside its read-only tools, and a subagent whose every call was refused ends as not done, saying why.**
- **Two or more tasks given to `subagent_run` are read as the contract the tool now shows: one path in `writes` is a path, not its letters, a wrong type or an unknown capability is refused by name, a boundary that names the folder a task works in no longer contradicts it (`off_limits` lists what it must not write), and the batch shows as a live run card in the chat, naming any task that failed and why.**
- **A workflow run the watchdog ends without its controller, because its spec cannot be read or its steps all ended while nothing drove it, tells the trigger that started it how it ended.**
- **Stopping a loop ends what it started: its batch runs and background subagents stop, saying the loop was stopped, an approval they were waiting on expires and can no longer be allowed, and a run whose loop has stopped, failed, finished or been deleted is closed, at the next start too, instead of starting again.**
- **An approval nobody answered (out of time, its work stopped first, or the gateway stopping or restarting) reads Expired in the Inbox and says why, never Handled.**
- **Your Deny of a subagent's start reads as your decision: the step is denied by you, the run ends declined naming it, and no "Workflow run failed" comes back to your Inbox; a start nobody approved no longer points at a transcript that does not exist.**
- **A batch's steps are named by each task's title, or by what the task is for, never by a slug of the folder its text names.**
- **A Code loop's planner and workers, background work and workflows on Amazon Bedrock and Anthropic models read their repeated prompt from the cache, instead of paying for all of it on every call.**
- **The agent no longer answers its own tool list in your chat ("The catalog notice doesn't ask for anything…"): the per-turn tool note is marked as the runtime's, and on Anthropic and Amazon Bedrock models it rides the last turn instead of arriving as a message from you: `personalclaw.sdk.model.VOLATILE_KEY` (an SDK addition, used by `bedrock-models`; `anthropic-models`, `anthropic-compatible` and `claude-subscription` get it through core).**
- **A Code loop no longer starts a task before the work it builds on is merged, and a task whose change is already in your workspace merges nothing, so a change two workers made lands once, with no empty merge commit.**
- **A Code loop's stage gate judges each exit criterion on the stage's task outputs and findings, and its page shows which are met, which are not and which the record cannot show, with the reason; a Blocked loop names the criterion it is stuck on, re-checks of finished tasks no longer count as a stuck stage, and a loop whose every stage is done ends complete.**
- **A Code loop's task worker that wrote its finding, or finished its task, is no longer asked three more times to write it, a re-prompt names the file the worker owes, and each one shows on the loop's page with how many asks are left.**
- **A Code loop that ends with work not merged, a task still at work or finished work waiting for your merge, whether its budget ran out, it failed or you stopped it, keeps that work on its own branch, and the project's page shows its commits and diff, as a waiting merge's review does, to merge at exactly what you reviewed or discard; a failed loop's workers stop taking turns.**
- **A Code loop's task worker in the middle of a long model call is no longer failed as stalled, a failed loop keeps its task workers' worktrees and the edits you approved in them, and Resume (or a steer) gives the task worker a turn instead of answering "ran out of cycles" again.**
- **A planning step whose planner wrote a file that is not valid JSON says where it breaks, to the planner on its retry and to you beside Retry; a pass that ran out of time says so, and a planner turn cut at its time limit ends cleanly with a line in its session saying why.**
- **"Cancel and edit the task" stops the planning and opens the composer with your task, project, codebase and Mode; a loop still planning can be stopped from its walkthrough, the Code list and its project's Work board, a stopped or cancelled planner is not started again after a restart, and the Loops list links to the code loops at work.**
- **Inbox › Generate draft reads the notes you name in what the reply should say, keeps your word limit and shows its count, and when a note you name can't be read, or a reply needs your word, it says so and writes nothing rather than promising something for you; the button now sits right under its field.**
- **A drafted reply no longer answers the sender's questions for you: what neither you nor your notes say is left as [your answer: …] for you to fill in, each draft is checked for answers you never gave, the reply panel lists what is left for you, and a reply that still has one isn't sent.**
- **A follow-up chip no longer says anything for you that the conversation doesn't: when a reply asks you for something, the chips leave the answer to you, and one stating a time, number, name or file nobody gave isn't shown. New-chat suggestions are checked the same way, Optimize won't use a rewrite that adds a detail you left open, and a click on a chip puts the caret in the composer and leaves the chips in place, so a double-click no longer lands on the reply's own buttons.**
- **The model pickers offer only models that can do their job: the shared model listing hands each vendor's model record to its app (`register_branded_app(capabilities_of=…)`, used by `mistral-models` and `together-models`), rerankers, moderation, safety, completion-only, realtime-only and Responses-only models are offered for nothing, the Ollama app reads all of Ollama's own record of a model, and binding a model its provider lists for another job is refused.**
- **An approval for an MCP server's tool shows what the server labels it ("Server says it only reads") and reads its name word by word, so `list_commits` is no longer "Writes files": `ToolDefinition.annotations` and `LLMEvent.annotations` (SDK additions no app has to change for).**
- **An approval says what a shell command does, on the card, the phone and every channel: "Reads only", "Writes files" for a redirect into a file, and the risk "Not checked" for a command PersonalClaw could not vouch for, where plain reads said "Destructive"; `2>/dev/null`, `2>&1` and a leading `cd` keep a read a read.**
- **An agent is told the limits PersonalClaw's own tools check, such as how long an image prompt may be, which values a field takes and a number's bounds, and a call over one is refused with the reason before you are asked.**
- **An array, object or true/false an agent writes as text for an MCP tool reaches the server as that value where the tool's schema wants exactly that, and an argument of another type is refused with the reason before you are asked: `personalclaw.sdk.mcp.argument_refusal` (an SDK addition no app has to change for).**
- **A tool call its tool would refuse whatever you answer (a file outside the places its tools reach, an edit of a file not read first, an argument it does not take, a message to someone it may not reach, a batch of subagents that does not compile) is refused with its reason before you are asked, on any surface: a tool declares it with `ToolProvider.preflight` (an SDK addition no app has to change for).**
- **A tool call refused before anyone was asked (by a hook, a blocked command, the chat's mode or an unattended run), or whose approval ended with no answer, tells the agent why instead of telling it you declined.**
- **The phone's Recent list shows your newest notifications first.**
- **The Morning triage card shows every item it counts: the runs that ended and what else is waiting. Its digest collects what reached your Inbox since the gateway started, looks back to the last digest, and no longer lists its own run as something your machine did or an item it acted on as still waiting.**
- **The Morning triage digest, in its notification and on its card, says an action it tried on its own and could not do is not done, with why and what you can do next, and says once when incident mode, your approval ceiling or the spend ceiling stopped it; a failure is no longer listed or counted as something your machine did, a proposal reads as a request rather than as done, and a run's line counts each effect that landed once.**
- **Yes on a Morning triage proposal acts on the item it names, and a yes that did not happen says why instead of "Noted.".**
- **A permission card in a chat or the Code cockpit cuts what it runs at a word, and Show all opens the whole of it.**
- **The Code cockpit's "worker needs your input" toast stays out of the way of the Tasks panel it points to, says what the worker is waiting on, and its Respond opens the panel.**
- **A chat open in a second tab shows a new turn as soon as it starts: the question, "Thinking…" and Stop**
- **A read-only room member is offered only the tools that read, says so when one is refused, and reaches the folders you allowed agents to work in**
- **The one-line installer and every documented uv and pipx install put PersonalClaw on Python 3.13 (uv ignores the top of a package's Python range, so a bare `uv tool install` landed on 3.14), re-running the installer moves an install off 3.14, and `personalclaw doctor` fails an install running outside the release's supported range with the command that moves it.**
- **Every shared form field carries an id and says how the browser may fill it: setup and Settings → Account offer your saved name, the sign-in fields your username and a new password, and configuration fields and secrets ask the browser not to fill them.**
- **Onboarding's bar of Back, Skip and Continue runs the full width of the window, and Plan Review's step bar the full width of its pane, with their buttons still in line with the content above.**
- **An app update, or an edit of a provider instance in Settings → Providers, reaches the embeddings an app serves (Amazon Bedrock's) without a restart, and a removed instance or uninstalled app leaves no embedding adapter behind.**
- **The local model onboarding proposes for chat is one its server says calls tools, not the newest model pulled, so a vision model no longer wins over a chat model; and setting up a second local server while "Local Ollama" points at another says so and writes nothing.**
- **Saving a file as an artifact again while its artifact is being deleted answers that the artifact is not found (404 `not_found`) instead of an empty success.**
- **Audio transcribes in the container image again: the image and the desktop app install exactly the dependency versions the tests ran (`uv.lock`) instead of the newest each range allows, and `personalclaw[stt]` keeps PyAV below 19, whose `av.open` faster-whisper cannot call.**
- **Settings › Sender trust words each channel by what it does: a channel that sends as you, like Email, shows no group rule and no bot, says a stranger is sent nothing and waits in your Inbox, and says where someone mails their code; the consent to open it to anyone says your agent answers them as you.**
- **Files › Go to path opens a file given its path, on the folder that holds it, reads a relative path against the folder it shows, and offers files as well as folders.**
- **A loop that stops at the budget it was given says "Stopped at its budget" on its run page, the Workflows list and the chat card, ends with its budget sentence instead of naming its template's loop as escalated, and is never told its workflow fails the same way until a step changes.**
- **A subagent's start asks as `subagent_run` with what allowing it does, its whole task and a risk, and the Inbox shows the task whole where it is answered, with no line cut mid-word.**
- **A native agent's tool call missing an argument its tool requires is answered with what is missing and the tool's input schema before anyone is asked to approve it, in the web chat and on every channel; an identical retry is answered the same way and never asks.**
- **Run now of a trigger that reports to a chat channel sends its result there, as a scheduled run does; so do the restart review's Run now, an answered question, a webhook fire and a view refresh.**
- **A chat message is not sent while a file it carries is still uploading: Send is off and says why, Enter is refused with the same sentence, and once the file is in the message goes with it (it went without it, and on a new chat the file was then attached to nothing).**
- **Memory Studio lists each lesson once, as a lesson, never again as a raw `lesson.<hash>` fact, and lists every lesson (past 50 it left out the newest); the memory graph and ⌘K do the same.**
- **A chat that came in on a chat channel is listed under Chat history › Channels, and its row there and its Jump back in link on Home say which channel it came from.**
- **Settings › Sender trust no longer calls a sender's pairing code outstanding once its time is up, and the line goes when it does.**
- **Settings › Sender trust names Slack's people and channels as you named them, and a channel's group choices say what they do: a repeat `allow_sender` or `track` by the same route keeps its date, writes no second audit row and takes the name it is given (used by `slack-channel`).**
- **An app setting that is an object gets form controls, not a JSON box: a control per named field, a switch for one that may be off, or a row per keyed entry (Slack's Reactions and Per-channel Config).**
- **Stop, Pause and an incident hold end a native turn at once: the model request in flight is closed instead of waited for, on Ollama and on every OpenAI- and Anthropic-compatible app (`personalclaw.sdk.model.InFlightRequests`, an SDK addition used by the bundled `ollama-models`).**
- **A chat sent with no model set up says what is missing and what to do, instead of an error PersonalClaw doesn't recognize (`AgentError.sentence()`, an SDK addition no app has to change for).**
- **A new chat on a model this machine runs is no longer compacted before its first reply: until usage is reported, its history is sized against the window the runtime says it serves.**
- **A native chat sends one tool-catalog note per turn, not every earlier turn's as well.**
- **Incident mode holds a workflow run, a general loop's included, instead of failing its stages: the stage in flight is stopped and waits, nothing starts while the switch is on, the run page says it is held, and the run carries on by itself once the switch is off.**
- **An app's proposal notification says what it is in the words the app declared, and the rule set for that app's proposals in Settings → Notifications decides how it reaches you; two apps' proposals of one name are two kinds, a paused Agent Room's rule applies too, and the phone's Recent list names each notification.**
- **Home's recent runs name a run by its trigger after the trigger has left the list: a one-shot that ran, or one that was deleted.**
- **Settings → Usage's "ran locally at $0" counts the turns that ran on this machine when they ran, whatever prices and instances are configured since.**
- **A schedule's time changed in chat fires at its new time, not the old one, and an automation the chat switches on is armed to run, as one switched on from the Triggers page is: every edit and switch moves the next fire by one rule.**
- **The Morning triage card says what your notification rule does with its digest (it notifies you, shows as a badge, waits for the notification digest, or is not announced, inside quiet hours and out), where it said "held back from your notifications" for every digest in quiet hours.**
- **Investigate on a run of a schedule opens that run: it found nothing for any schedule whose id holds a colon, which is every schedule the Triggers page or the chat makes.**
- **A workflow run incident mode holds reads Held, not Running, on its page, in the run list and on the chat's run card, and Mission Control no longer lists it as working.**
- **Home's To triage, Mission Control and the phone name a row an app or a run raised by the app's name or the work it is for, not by its notification source (`app:demo-proposer`, `loop`).**
- **A merge restore brings a snapshot's knowledge library back, from `personalclaw restore`, the Backups page and a folder sync, and one that leaves a part unchanged names it and does not say it completed (`personalclaw restore` exits 1).**
- **Settings → Usage, the daily spend caps and the monthly usage recap count the day in your timezone, the one your schedules run in, where Usage's Today, totals, chart and Settings tile counted the UTC day and the caps the gateway clock's.**
- **The agent is told what `~` means, so a path you write as `~/Notes` reaches your home's Notes folder, not one under the working directory.**
- **A mail's attachment is no longer read into its message: the Inbox showed a PDF quote's font data as the message and listed no attachment.**
- **A PDF's text is read from its pages, not from the font and image data inside it.**
- **The Reports page says when a report runs in words, with its time zone and its next run, as the Triggers page does, instead of its cron expression.**
- **The Providers page follows a channel while it is open: a receiver that stops reads Error without a reload, and an earlier Test's answer is no longer shown as the channel's status.**
- **A one-shot's time can be changed: Triggers › Edit opens on the time it runs at, and a new time is saved and its next run moves with it, for a one-shot made on the page or in chat; a time that has already passed is refused.**
- **Quiet hours never lose a notice your own rule sends quietly: one your rule sends to the digest waits for the digest, one it shows as a badge lands in the bell without a sound or a push, and only a notice that would ping is held back.**
- **What a project's sessions remember is in every snapshot and export and comes back from a restore, so Doctor and Home no longer report durability as degraded over a project's memory.**
- **Mission Control's Your turn names each skill proposal and accepts or rejects it on its card, as Home's To triage does.**
- **A Temporary chat is forgotten when its session ends, as its notice says: when PersonalClaw stops or restarts, however it stops, the chat's messages, its working files and the files attached to it are deleted, its page no longer opens, a message sent to it starts nothing, and no snapshot or export taken while it ran carries it.**
- **Turning the MCP surface on in Settings → External access serves `/mcp` at once, as `/v1`, `/a2a` and `/capture` are, and turning it off refuses the next call, with no restart.**
- **`memory_recall` finds what you taught it: the lessons that match what was asked come first, then the facts, then only the past conversations that share a word with the question (`MemoryService.recall_lessons` and `recall_facts`: SDK additions no app has to change for).**
- **A program on another machine that calls `/mcp`, `/v1`, `/a2a` or `/capture` is told why it was refused and how to reach the surface, and `personalclaw inbound` no longer says `allow_remote` opens one to other machines.**
- **Scanning an import source again shows an MCP server you signed in to as unchanged.**
- **Archiving, pinning or filing an imported chat keeps where it came from.**
- **Settings → Security says how long a sign-in from a token link lasts, beside how long a browser sign-in lasts.**
- **Where there is no keychain, the keychain switch in Settings → Security is unavailable and says why.**
- **Settings → External access says when the control bridge is switched on but not listening yet, and that it starts listening the next time PersonalClaw starts.**
- **A one-shot made on the Triggers page, or a decision's review, runs at its time and is in its history before it leaves the list, a late run says it ran late, and a schedule an app serves runs its action.**
- **A sync that fails reads as failed on Settings → Backups → Sync, with the reason in plain words; the Doctor reports it for as long as it lasts, and a note says when it starts failing and when it works again.**
- **Settings → Backups shows an Export or Snapshot it has just run, and the archive it made, without a reload.**
- **Routing hints of one or two words raise the "route to this agent?" chip when a message says them, and only the words you type are matched, not what you paste.**
- **A chat paints the lines the gateway adds to it as they happen: /compact's outcome, a turn's own compaction and the notice of a restart at the context threshold no longer wait for a reload.**
- **The context ring says why it shows no reading: not measured yet, with the window the model is served with, or no window declared, and a chat opened later draws the ring it was last told.**
- **⌘K finds a command by the words its row shows, in any order: "Go to Discover" opens Discover.**
- **Incident mode holds a running goal, research, code or design loop: it starts no new cycle and makes no model calls while the switch is on, its page says Held and why, and it carries on by itself once the switch is off. Memory consolidation and background compression skip while it is on.**
- **The incident banner appears and clears within seconds of the switch, from the dashboard or `personalclaw incident`, on a tab nobody is using.**
- **After a restart that missed a scheduled run, the "Missed scheduled runs" notice reaches the bell even inside quiet hours, where it is kept without a toast; it and a stop's "was interrupted" notice have their own row in Settings → Notifications, Runs to review after a restart.**
- **An item saved before an embedding model was bound stops saying no model is bound: one the re-index already embedded is no longer listed as unsearchable, and one still waiting says it waits to be embedded and that Maintenance embeds it.**
- **`personalclaw doctor` reports the running gateway's own Maintenance score and each model provider as its connection test found it, so it agrees with the Doctor page, and a provider that cannot be used says why instead of reading ✅; with no gateway running it says it measured without one.**
- **A Deny, or an approval nobody answered in time, refuses the call it is about and the calls sent with it, and the next call the agent makes asks again, as the approval card says.**
- **A finished turn's folded steps say how many of them failed, so a failed step shows under a reply that says it worked, without opening the fold.**
- **A tool result shows its text without the markers that tell the model it is data: web search hits, fetched pages and every other fenced result, on the chat's tool card, in the full-result view and on the Tools page.**
- **A turn sent again after an empty answer or a lost connection is the same message: no second bubble holding the chat's context blocks, and the retry is given the context the first attempt had.**
- **A message reaches its model a second or more sooner: the bundled prompts are seeded into the store once, not again at each of the prompt lookups a turn makes.**
- **A model instance that stops answering says so on its Settings → Providers card, on each Settings → Models chain entry that uses it, and in the Doctor, by name and in words.**
- **A chain entry whose model is gone from its instance reads "unavailable", and the Doctor offers to prune it; pruning removes the model from the chain.**
- **A loop that is stopped, fails or finishes leaves none of its tasks "in progress", and a task its worker left unfinished can be taken again when the loop resumes.**
- **Mission Control lists each loop once, by its name, however many of its workers are running, and never names a chat by its internal key.**
- **The Inbox's "Needs reply" lists only messages that need a reply, not app-update notices, notes you wrote or requests from your agents.**
- **The Inbox's Dismiss all dialog names the Done filter by the name the page shows.**
- **An image or document artifact never takes text as its next version, so its file, the bytes it serves and its details always agree; the agent is told the tool that does make one (for an image, `image_generate` with its slug), and the Iterate panel names that tool from the start.**
- **An open artifact shows each new version as soon as it is written, whoever wrote it: the Iterate panel's chat, another chat, a workflow step or another tab. An image's page and its library card draw the new picture, not the first one they loaded.**
- **A declined or retried tool call proposes a refinement only of a skill whose procedure asked for that call, never of one that joined the turn on a matching word.**
- **A workflow run that fails or stops before it finished says so in the Inbox and the bell, and the row opens that run.**
- **The daily dollar cap holds when calls run at the same time: a call that costs money sets aside what it may cost and starts only when that fits beside what is spent and what the calls already running have set aside.**
- **Past a spent daily dollar cap, calls to a model that costs nothing keep running, so automations, loops, subagents and app workers on local models no longer stop until midnight; only the token cap stops work before it starts.**
- **A model reached through an OpenAI-compatible instance on this machine is no longer counted as free: it is priced by its model's id or has no price, a daily dollar cap refuses a model with no price, and Settings → Usage → Model prices lists it, and every model spent on in the last 30 days, to price ($0 declares it free).**
- **An agent's memory recall, project context, triage rules, prompt render, batched subagents and self-nudge stop work on every install, not only on the development server, and a call the gateway refuses says why instead of asking to sign in.**
- **A list setting takes the list you paste, as JSON, separated by commas or one per line, and a settings form whose JSON does not parse refuses to save, naming the field, instead of saving the value from before.**
- **A search app's key is tested: Settings → Search and the app's card in Settings → Providers say what its last search found (working, or failed with the reason) or that nothing has tried it yet, with a Test, instead of "ready" for a key that is merely saved.**
- **A web search that falls back to the keyless engine says so, to the agent and on its card, and one that fails on both says why each failed.**
- **A tool installed, removed or switched off while a chat is open reaches that chat's next turn, and a call to a tool whose app left during a turn is refused instead of run.**
- **An installed app's panel says what it runs on this machine, as the Store did before the install.**
- **After an app is reinstalled, a setting whose saved credential was deleted reads as not set, so its form asks for it again.**
- **A loop's model call on an instance with a Request Timeout waits as long as that timeout says, not a fixed 300 seconds, and a call that runs out of time says which model on which instance stopped, after how long, and where to bind a faster one.**
- **A code loop has one writer at a time: a task worker starts only from a tree with no uncommitted changes while the stage worker is between cycles, the stage worker stands down while task workers run, and a loop on a model on this machine runs one task worker at a time.**
- **A loop's planner writes its walkthrough files into the loop's own folder, never into your repository, and a file of the same name you keep there is never read or removed.**
- **A loop's workers are told where the loop's status file and brief are, and a read repeated with its output thrown away (`2>/dev/null`) counts as a repeat.**
- **A request about one piece of work, such as “a shorter version of those notes”, is no longer saved as a standing preference; a preference that is saved is said on its turn, still after a reload, can be forgotten from there, and reads in words in Memory rather than as stored data.**
- **A room's Export transcript downloads the file instead of replacing the app with it, and names the member who said each line; every time in a chat or room export carries its UTC offset.**
- **The “text-to-speech is switched off” line under a chat goes away once Speak works.**
- **Voices says what a clone voice needs where it is chosen, and refuses one its engine cannot speak with.**
- **Regenerating an answer that made an image saves the new image as that image's next version, not as a second image.**
- **Stopping or restarting the gateway waits a few seconds for the app package repair its start began, so an app it has just repaired stops with the rest instead of starting again after them.**
- **A scheduled automation's notification and chat message say what it produced, or why it failed, instead of its name alone; an automation that had nothing to do says nothing.**
- **A failed automation whose failures go to the Inbox is an item in the Inbox, not only a notification.**
- **A task a workflow run files for one of its steps is the run's: it starts with its step's state, names no author, is not counted as yours or as ready work, and links to its run; the morning triage files none.**
- **The agent's file tools read a path that starts with `~/` as your home, within the folders they may reach.**
- **Tasks → Filter & sort → Mine leaves out the tasks that are not yours; choosing it used to leave the list as it was.**
- **The first message after a restart no longer holds every page up for half a minute while the agent's tools are indexed: the index is kept across restarts, filled in batches, and never on the path that answers requests.**
- **A reply a restart cuts off says so in the chat, after the restart too, and offers Retry; it no longer reads as a Stop you pressed.**
- **A workflow step you allowed is not asked again when a restart resumes it, while every other start still asks (SDK: `SubagentInfo.request_key` and `approved_at`, and the same two on `SubagentManager.spawn`, additions `slack-channel` does not have to change for).**
- **A page open across a restart or a dropped connection reads again what it may have missed, approvals first: a run's page shows the approval its resumed step asked for, the approval nudge still comes, and the Inbox, notifications, lists, artifacts and chat history catch up.**
- **A restart no longer waits ten seconds on a page left open, or on a model's answer nobody will read, and its log names what a stop could not finish and whether the gateway restarts or exits.**
- **A chat turn that ran its steps and wrote no answer asks its model once for the reply, and if none comes says the turn has no answer, with Retry, instead of "Response complete."**
- **Regenerating a reply an automation, a subagent's report or an auto-nudge started runs that turn again, instead of deleting it and asking the question before it.**
- **A phone that pairs opens on its companion, and on a phone the menu's Companion row leads back to it.**
- **The Morning triage card's link to the item opens that run, and a knowledge result's link opens the item.**
- **Opening a terminal past the limit says how many run at once and to close one, and New session waits until you do.**
- **Start from template opens the chosen template's form with what you typed already in it.**
- **A trigger that cannot be created yet says why beside Create trigger, naming a required setting by its label.**
- **A Run workflow trigger's panel shows the workflow it starts and the inputs it starts it with.**
- **Knowledge a workflow saves goes through the same enrichment as anything you add, so semantic search can find it.**
- **`personalclaw --version` and `--help`, building the web app, and reading a setting, a credential, your apps or memory no longer create a PersonalClaw home; the first thing written into it creates it, readable only by you.**
- **A chat you leave while it is still loading no longer reads the conversation again, or plays its speech and sounds, seconds after you have left it; and a new chat's first message reads its conversation once.**
- **An automation that starts an agent starts it on the Allow you gave the automation, without asking again; its run's history says how the agent's run went instead of "launched", and a start you decline reads "declined", with no note calling it a failure (SDK: `ActionResult.work_id` and `SubagentInfo.declined`, additions no app has to change for).**
- **A schedule keeps its time across a change of the clocks: a cron whose next run falls after daylight saving time ends or begins runs, and is described, at the hour it names instead of an hour off, and a time the clocks skip runs as they jump.**
- **Moving a task to another project from its editor saves it in that project, and a task in no project opens on "(none)".**
- **`automation_create` tells the agent which automations wait for your Allow: one that sends your own words is active at once.**
- **A pairing code says the time it stops working, with one full stop, on a channel's Owner and on Sender trust.**
- **The quiet-hours window's two times and the speaking-speed slider have names a screen reader reads.**
- **A folder you watch brings in the notes already in it, newest first up to 1,000 files or 100 MB: the add form says so, the folder's row says what is still to come and what the bound left for later, and later checks bring in only what changed.**
- **A folder you watch is checked as often as you set it, down to once a minute, and every source's row states how often it is really checked.**
- **What you add to the library yourself is read before a watched source's backlog, and a queued item says how many items are ahead of it and how long recent ones took.**
- **A feed or page with more new entries than one check takes brings the rest in on the next checks instead of never.**
- **Library enrichment, history consolidation and thread compression move to the next model in their chain when one is too slow, and a slow model is reported as timing out, not as no model being available.**
- **A feed's or page's entries are stored as their words, not their HTML, so they preview and read as text.**
- **An item that has been embedded no longer says no embedding model is bound.**
- **A title you give an upload, the file's own name included, is kept after enrichment; the suggested title stays on the item.**
- **Labels that name a type read as English: "Choose an audio file", "New PDF", "an 8-cycle budget".**
- **A video or voice memo whose speech could not be transcribed no longer reads "Transcription done": the step fails with the reason, and a recording with no speech says "No speech found".**
- **The microphone and the OpenAI-compatible transcription endpoint answer a transcription that could not run with its reason, instead of an empty transcript.**
- **Speaker diarization that cannot tell the speakers apart fails its step with the reason, instead of finishing with no speakers, and long recordings get the time transcription gets.**
- **A recording's text keeps who said what and the corrections the Vocabulary made, and a video's text and description include its narration alongside its slides' text.**
- **The Vocabulary builds itself from your knowledge graph, people first, so transcriptions are biased toward the names in your notes without pressing Rebuild; a word that only sounds like a term is proposed, never rewritten, and a graph term is turned off rather than deleted.**
- **A skill joins a message only when it is clearly the one the message asks for, and every turn names the skills that joined it, a turn that only calls tools or is stopped included.**
- **A request to set up an automation or a reminder carries the automation tool's inputs, a path in a request no longer crowds out the tools it needs, and a refused tool argument names the ones the tool takes.**
- **Reads that reach one store at the same moment — Memory Studio's reload after a save, the knowledge library, the lexicon, the code index — no longer fail or return wrong rows.**
- **A page whose read fails says whether the server answered with an error or did not answer at all.**
- **`personalclaw doctor` passes in the one-container install: signing in needs no channel (`personalclaw token`), the token check asks the container's own address, and the Runtime block shows no warning without words.**
- **A second tab opened during first-run setup joins the setup where it is, with the name already entered, instead of starting over at step 1.**
- **A model provider whose Save and test fails in first-run setup is no longer a dead end: every step of it offers Pick a different provider, which brings back the local model, the network scan and the provider list.**
- **Only a source checkout offers to install updates on its own: first-run setup and Settings → Updates tell a pip, uv, container or desktop install how its updates arrive, and Staged no longer hides the update notice there.**
- **A refused model endpoint names the control that allows it, Allowed hosts in Settings → Security → Network egress, instead of config keys, and so do a web fetch's and a net-fetch action's refusals.**
- **The instructions you bring over from Claude Code or Codex reach every chat whole, not as 220-character summaries a small model's window cut again, and the notes they were remembering become memories recall finds and the re-index embeds.**
- **The embedding re-index embeds every memory with an Ollama embedding model, where it used to fail on every other one and leave half of them read by keyword.**
- **Settings → Secrets no longer lists a switch PersonalClaw sets for itself as a credential inherited from the host, and Settings → Security no longer says the credential store is always in `~/.personalclaw`.**
- **A tool server's card says what the server does after every add, edit, Allow, removal or switch-on, reading "checking" until its probe lands, and never shows a removed server's state.**
- **Sign in is offered only on a tool server that has a sign-in; one that takes a token instead says what it wants, on its card.**
- **A tool server whose host cannot be looked up says so, instead of reading as a timeout.**
- **MCP Tool Servers names every transport it connects over (a command, Streamable HTTP and SSE), and its card in Settings → Providers can save a Streamable HTTP server.**
- **A message from Telegram, Discord, email or a Slack thread linked to a chat is answered however long its turn runs: the session sweep no longer ends a runtime a turn is using, and it knows every chat that exists however the chat was made (SDK: `SessionManager.register_dashboard_sessions` replaces `set_active_dashboard_sessions`, a change no app has to make).**
- **A turn that ends without an answer says why on the channel its conversation is linked to: the error the chat shows, that it was stopped from the dashboard, or that it stopped before it finished, which the chat now says too.**
- **The install scanner no longer reports a comment or a docstring as something an app does, and a finding's evidence is the code it matched rather than a comment above it.**
- **A settings list whose schema describes its entries is edited as a list in Apps › Configure and Settings › Providers, chips for texts and a row per entry for records, instead of typed as JSON (`slack-channel` describes its lists).**
- **A local model that takes minutes to read a long conversation is given the time: an Ollama instance waits up to 600 seconds for its first word (10 for the server to answer at all), and a model that still has not started is stopped once, not retried, with a sentence naming the setting to raise (`personalclaw.sdk.model.FirstTokenTimeout`, used by `ollama-models`).**
- **A turn sends the tool schemas its request needs, and no more than an eighth of a small window: tools are chosen by what you asked rather than by the prompt's own wording, and every other tool is still listed by name (`personalclaw.sdk.prompt.user_request`, used by `bundled-chat`).**
- **Text typed after an @prompt fills the prompt's arguments: `@standup ~/src/app` renders it for that path, and single words fill `{{arg1}}` to `{{arg9}}`.**
- **A tool loop that keeps getting the same answers is stopped: a read that returned the same result three times in a turn is refused, and a turn with more than eight repeats ends with a sentence in the chat saying why, a CLI agent's turn too.**
- **A model's reasoning markers no longer show in its reply, and a local model's thinking shows as thinking, not as its answer (`StreamingTagSplitter(channel=…, inside=…)`, `make_think_splitter(inside=…)`, `CHANNEL_OPEN` and `CHANNEL_CLOSE`, used by `ollama-models`).**
- **`memory_remember` takes the `scope` and `workspace` the system prompt teaches and saves a lesson's `negative`, and every worked example in the tool reference is one its tool accepts.**
- **A model that did not answer is logged as one warning naming the model and the cause, not a traceback, for a chat turn and for an auto-title.**
- **An approval is answered where it is announced: its Inbox row and its notification offer Approve and Deny, and once it has ended they say so instead.**
- **The trigger presets are on the form New trigger opens, so Morning briefing and the others can be picked on a home that already has triggers.**
- **PersonalClaw's own triggers no longer ask you to confirm their cadence: the cadence floor warns only about one someone set, not the heartbeat pass's designed every 60s.**
- **A subagent waiting for you to approve its start is not stopped by its time limit, which counts from when it starts running, so the loop or trigger that asked is not reported as failed while it waits; one that does end while waiting on you says so.**
- **Memory consolidation no longer turns PersonalClaw's own records (procedures, lessons, the self-model) into facts with no value, so Memory Studio no longer lists them as "null", and a fact with no value reads "No value".**
- **A lesson learned from "never do X" reads as you said it, not "Never: never do X".**
- **The Incognito chat notice says what happens: the chat stays out of your history and search, and PersonalClaw still keeps its transcript.**
- **The import step says why an item starts unticked: a skill the security scan warned about is named as that, not as something the other tool does not use.**
- **`personalclaw setup` and `personalclaw doctor` run each app's step with that app's own modules: a second app's `from provider import …` no longer runs the first app's `provider.py`.**
- **PersonalClaw's git reads the configuration files your own git reads: the ones `GIT_CONFIG_GLOBAL` and `GIT_CONFIG_SYSTEM` name, and none of the system ones with `GIT_CONFIG_NOSYSTEM` set (`personalclaw.sdk.git.git_env`, used by `git-repo`, `git-sync`, `notes` and `spec-builder`).**
- **The Routing tab shows a model nothing prices as unpriced, never free, and such a model no longer knocks a priced one off the frontier or reads as cheaper in a proposal.**
- **An evaluation gate's spend and the Usage page's "Not included" figure say how many calls they could not price, and the gate's dollar bound counts them as calls it could not count.**
- **The judge bench and the model bake-off read a model's cost as unknown when any of its calls had no price, and a model on this machine as free.**
- **The bundled offline model, and a provider instance that names no endpoint and relies on its app's default on this machine, are priced at a known $0 and tried first by local-first routing: pricing, routing and the spend guard's outbound scan decide what runs here by one rule.**
- **On Linux x86_64, the hourly export, the daily reclaim and every other job that reads a store open it through the same SQLite as the store, so the store's next writes no longer fail or vanish after them.**
- **The spend caps, the Usage page and every turn's cost price a call at the rate you set in `model_rates.json`, and a cap says how many calls it could not price rather than counting them as free.**
- **An open-weight model is free only on this machine: `mistral-large` and a `llama3.1` served elsewhere are no longer priced at $0 by their names.**
- **A rate a provider app declares prices that app's instances whatever you named them, and never another provider's.**
- **Routing orders a model first as local only when its provider's endpoint is on this machine, whatever the provider is called.**
- **The monthly usage recap no longer calls its total a floor for turns that ran on this machine.**
- **Stopping PersonalClaw, a workflow run, a loop or a channel no longer waits forever on a task that will not stop: it waits a few seconds, logs what did not finish, and goes on.**
- **A generated image or video larger than 10 MB is saved whole instead of cut off, and one that can't be saved says why.**
- **An encrypted sync that can't read its store is reported as a failed read, as an unencrypted one is.**
- **A sync whose first registry write lost to another machine's write that never landed writes it on the next try, instead of losing every try.**
- **Settings → Speech & Transcription shows speech-to-text on until you turn it off, as voice input behaves.**
- **Settings → Models keeps an image or video provider that can't generate in its row, with the reason it gives.**
- **Voice input shows the reason speech-to-text can't run instead of setup advice for a model already chosen, and the loop composer says why a recording did not become text.**
- **The Models page's Test shows a failure's whole sentence, next step included.**
- **The OpenAI-compatible transcription endpoint no longer puts "Transcription failed:" in front of a provider's own sentence.**
- **`personalclaw app new` writes a `.gitignore`, so an app's first commit no longer publishes its compiled bytecode and the path it was built on.**
- **First run's Web search lane is ready only once the agent can search: after a search provider, it offers Web Tools, the app that gives the agent its `web_search` tool.**
- **A tool that only reads asks nobody over an agent CLI either: in a Normal chat, in a background agent's run and in a room.**
- **`personalclaw run --allow` runs the writes it grants: the run's chat approves its own calls, within the operator's approval ceiling.**
- **The Normal and Trust reads approval modes say what they do.**
- **The notification that someone you haven't paired messaged you offers Allow and Deny, and Allow asks you first.**
- **An automation's agent can message you (SDK: `ToolDefinition.tells_owner` and `LLMEvent.tells_owner`, additions no app has to change for).**
- **An automation that runs an agent or a workflow says it finished when it has, not when it started.**
- **A conversation held on Telegram, Discord, email or Slack is told there when it is compacted, as its dashboard chat is: a `/compact`'s result, the agent compacting on its own, and a restart at the context threshold.**
- **A chat linked to a channel thread (`POST /api/chat/sessions/{session}/channel-link`) continues there, as a handed-off chat does: its answers and notices go to the thread, a reply there continues it, and the thread opens on the channel that issued its id.**
- **A message to a chat or user id with no channel named goes out on the channel that id belongs to, and an id two channels could take is refused with both (`email-channel` takes only an address).**
- **The Triggers page checks a send-message action's chat channel when you save it.**
- **A chat or room turn that fails with an error PersonalClaw doesn't recognize says what to do next, with the error's own words after it.**
- **The container update commands are the ones you installed with: the README's `docker run`, or Compose's.**
- **`personalclaw update` in a container says you're on the newest release when nothing newer is published, and no update offers or installs an older release; release candidates compare in order.**
- **On the beta channel, a container's update commands pull an image that exists: `:beta` only while a release candidate is the newest release.**
- **With update checks off, a container's Settings → Updates makes no call to GitHub.**
- **The update check picks the release every update installs, the highest version on your channel, so a back-patch of an older line can't hide a newer one.**
- **Settings → Updates says when a pin names an older release than the one running, and shows the rollback it sets up.**
- **The rollback confirm in Settings → Updates shows `personalclaw snapshot` as a command instead of printing the backticks around it.**
- **A release candidate's release no longer fails its own checks: the image smoke, the wheel gate and the release notes compare versions, not their spelling.**
- **In a container, `personalclaw service`, `stop` and `restart` say the container runtime runs the gateway, print the host command, and change nothing.**
- **`personalclaw` is found in the dashboard's terminal on the container image.**
- **`personalclaw stop` needs neither `lsof` nor `ps`, stops only this home's gateway and waits for it to exit, and `restart` never starts a second gateway beside one it could not stop.**
- **On a host without `ps`, the container image included, an app update names the processes still running its previous version.**
- **Sync brings another machine's automations and hooks into a home that has its own, and a run on either machine is not a conflict.**
- **Keeping this machine's version of a sync conflict leaves it as it is.**
- **Sync leaves each machine's own counters, model spend, scheduler state and runner health on it: two machines' copies no longer turn every pull into a conflict to review.**
- **The hourly export and sync carry saved prompts, prompt snippets and every other file in a store's folder, and name any file they cannot carry.**
- **A sync pull writes only what it changed, and never over a file this machine wrote while it merged.**
- **A workflow run or a loop stays on the machine that ran it: another machine's, synced or merged in, used to run again here.**
- **Sync no longer writes chat sessions, scheduled-run history or channel history into a file named for the year: those folders stay on each machine.**
- **A replace restore holds every workflow run, loop and agent its snapshot had working, until you resume it, instead of running again what each did after the snapshot.**
- **A replace restore keeps this machine's workflow run history in its pre-restore copy, which the snapshot's used to overwrite.**
- **A merge restore and an import leave this machine's spend, tool and savings counters, backup schedule and due-date notices as they are: another machine's spend no longer counts against your budget caps.**
- **`personalclaw backup export` into a folder that holds anything but an earlier export refuses, instead of deleting the folder.**
- **An import in Settings → Import / Export merges; a replace, which rewrites what the running gateway holds open, runs from `personalclaw restore <archive> --mode replace` with the gateway stopped.**
- **Merging a snapshot in Settings → Backups runs, where the gateway it runs in used to refuse it.**
- **`personalclaw restore` takes an export archive as well as a snapshot.**
- **Searching your chats as you type reads a bounded amount per keystroke, and a chat found by reading it shows why it matched.**
- **Every change of the embedding model re-embeds what it has not: its provider removed, a local model bound in setup, a binding another process wrote, and a model not ready yet, once it is.**
- **A re-embed that stops partway keeps what it did, and leaves no search index holding the previous model's vectors.**
- **A tool that only reads no longer asks for approval: a chat stops asking about recalling memory or a workflow's status, and a run with nobody to ask uses them.**
- **A message you ask for on one chat channel goes out there and on no other: "message me on Telegram" no longer lands on Discord.**
- **A workflow run's steps work in the folder the run owns instead of being refused: its scratch workspace (every batch has one), its own worktree, its project's folder when it works in place, or its project's context folder.**
- **A workflow run that works in place runs its steps in the folder its project is bound to, instead of in the project's context folder.**
- **A workflow run whose worktree or container could not be made works in the scratch folder it falls back to, and its record says so.**
- **Git over ssh signs in through your SSH agent, and the service install keeps git's own certificate settings.**
- **The Agents page says why an agent runtime's agents couldn't be listed, instead of "No agents discovered."**
- **An agent runtime on the Agents page that isn't ready says why, instead of a count of 0.**
- **A reminder a trigger starts arrives named for its trigger, not as a subagent's completion (`SubagentManager.spawn` takes an optional `title`, which `SubagentInfo` carries; `slack-channel`, the one app that spawns, needs no change).**
- **A run's Document panel shows what its steps wrote, also on a run with no project, and only what they wrote.**
- **A stop or a Restart records the run it cut off as interrupted, names which, and puts it on the review; Run now counts as running while it runs.**
- **The chat says when it compacted a conversation on its own, and how much, in the words `/compact` answers with.**
- **An automation's Run now spins only for its own run and says what the run recorded; a question's Deny waits while an answer is being sent.**
- **You are told which background agents a restart stopped.**
- **The workflow editor and the chat's progress card name steps by their labels.**
- **Settings hints show commands and paths as code, not wrapped in backticks.**
- **Something you type into a setting just as its panel opens is kept.**
- **The last lines the gateway prints as it stops reach its log.**
- **An agent runtime whose ACP adapter isn't installed offers Retry on its card even when no install of it failed.**
- **Every model call PersonalClaw makes is on the Usage page, chat titles, tags, judges and digests included.**
- **The Usage page's daily budget sets the spend the cap counts beside the cap, not every chat turn.**
- **`personalclaw setup --provider` takes an agent runtime (`native`, `acp`, `acp:<cli>`) and refuses anything else instead of saving it.**
- **`personalclaw setup` shows the workspace `PERSONALCLAW_WORKSPACE` sets, instead of asking for a folder it would not use.**
- **An agent's tool is told why the gateway refused it, not only the HTTP status.**
- **A run the chat's `automation_run` could not start is reported as not run.**
- **The gateway's missing-dependency errors go to stderr.**
- **A masked secret no longer takes the backslash of an escaped quote with it, so masked JSON still parses.**
- **A text-to-speech model that is chosen but cannot speak yet says so, instead of answering with no audio.**
- **A loop's cost counts the turns its workers ran, so its cost cap stops it.**
- **The daily spend cap counts a subagent given its own model, a loop's planning, a webhook's agent turn and a scheduled job's reading of its subagent's result.**
- **The daily spend cap counts each subagent once, including one on an agent CLI.**
- **A session stopped the hard way comes back as the agent it was, where it was.**
- **A webhook stopped by the spend cap says so, not "internal failure".**
- **A model selftest fails on an empty reply, and a voice selftest on an engine that wrote no audio.**
- **A library's model steps run on the model itself and count against the daily spend cap, so a video's description is written by the model instead of left as its raw transcript.**
- **A loop's judge bound to Chat or Code is the model itself, with no tools, and counts against the daily spend cap.**
- **The daily spend cap counts a loop, a subagent or a webhook's turn on an agent CLI, and refuses its next turn once the day is spent.**
- **A subagent's report back to a webhook's or an app's turn counts against the daily spend cap.**
- **A provider's selftest tests that provider and says a failure whole, and one for a name no provider has is not found.**
- **A model server on another machine is no longer priced as free: only one on this machine is, and any other is priced by a rate set or declared for it, or reads as unpriced.**
- **Routing & Efficiency says what it measures: every call on Reasoning, and on Chat or Code & tools only the calls automation makes, not the turns you type.**
- **The re-index that re-embeds your library shows wherever it runs, and a stop no longer leaves passages behind.**
- **Knowledge compares two embeddings only when one model wrote both, as memory does.**
- **Voice input and a refused re-index say why speech-to-text or the embedding model can't work, in its provider's words, and a transcription that failed no longer reads as a recording with no speech.**
- **An error above the chat composer stays until you dismiss it or send again; only an update clears on its own.**
- **Sync, a merge restore and an import bring another machine's inbox items, document comments, research reports, tags, tag boards, folders and dashboard views into a home that has its own.**
- **An automation, hook, inbox item, tag or other record written while a sync, a merge restore or an import runs is no longer lost.**
- **`personalclaw restore` merges while the gateway runs, and refuses a replace in the words the dashboard uses.**
- **Memories and knowledge another machine's model embedded are re-embedded when a sync, a merge restore or an import brings them in.**
- **An edit made on one machine reaches the other by sync, whichever machine made it and whatever either clock says; an edit made on both is a conflict to review.**
- **The image and video tools say where to choose a model, and name no vendor.**
- **Clearing Chat posts one notice, not ten.**
- **A memory no model embedded is counted everywhere search is described, as one number.**
- **A step you open from a chat's workflow card shows its result once it finishes, and a loop or fan-out of more than ten items shows its real last one.**
- **A chat found by a search is named as the chat list names it, not by its internal key.**
- **Searching your chats as you type finds what was said late in a long chat.**
- **Searching your chats lists each chat once, with its latest words, instead of sometimes twice.**
- **A replace restore keeps the engine each returning app has here, instead of moving it into `pre-restore-<ts>/` and asking for Install engine again, and says which engines it kept or set aside.**
- **A gate's Wake it now, Approve and Submit, and a trigger's Allow, show they are working while their own answer is out, and a screen reader hears it.**
- **`personalclaw setup` never says "Done!" after a step that failed: it names each failed step with the command that runs it again, and exits 1.**
- **Settings → Usage counts a room's summaries and a chat's history compression, and its "Not included" figure no longer counts a call a usage row already holds (SDK: `LLMEvent` gains `audit_ids`, an addition no app has to change for).**
- **"Remind me at 5 pm" makes a task that runs once, at 5 pm, where you are.**
- **An automation made in chat runs what it says.**
- **The banner `personalclaw` and `personalclaw chat` print draws PersonalClaw.**
- **`personalclaw` or a command group run with none of its commands (`personalclaw cron`) is a usage error, exit 2 with the usage on stderr, and a refusal prints on stderr, never on stdout.**
- **An automation set to run every 0 seconds or fewer is refused where it is made, instead of saved as one that never runs.**
- **Each cycle of a gate inside a loop asks its own question.**
- **A goal monitor run no longer promises a log it never writes.**
- **OpenAI-compatible clients, A2A agents and capture imports reach `/v1`, `/a2a` and `/capture/import` with their own token.**
- **The status card says how long this browser's sign-in has left.**
- **A Restart saves what a stop saves, time travel's pending history included.**
- **Time travel's memory history follows your memory, and resolving it no longer creates a folder.**
- **Installing or updating an app with a `source` that is not a string is a `400` naming the field.**
- **After a reload, Settings → Models finds a Repair still running and shows its progress under its model, and how it ended.**
- **A chat that started on a chat channel is asked its approvals in that chat, with nothing to set up.**
- **A channel's approval prompt is told how its approval ended.**
- **A chat's progress lines on its channel say how each call ended.**
- **A goal monitor wakes on the trigger it armed, and finishes when its goal is met.**
- **`personalclaw cron trigger` runs the jobs `cron add` makes and `cron list` shows, and the chat can run a job whose name has a space.**
- **An app's request whose body is not a JSON object is refused before it reaches the route.**
- **Stopping the gateway saves the settings history it was still holding.**
- **A run that went on past a failed step says so, a Run button says what its run recorded, no gate carries words nobody sees, a run's history row is a sentence for every action that prints JSON, and a snapshot merge leaves another home's trigger stamps behind.**
- **An agent's or a trigger's call to an app route reaches the app.**
- **Allowing something no longer shows a failed request in the browser's console.**
- **A chat that started on a channel can be continued on another one.**
- **A check gate that fails ends what follows it, a revise closes the question it answered, every queued edit applies, and four surfaces say what happened.**
- **A workflow's approval gate waits your approval window, a retry a grant ran settles its note, and a lifecycle hook's agent knows its trigger.**
- **A chat channel's approval prompt shows what will run: the tool, its arguments and why, as the dashboard's approval card shows them.**
- **Two mails sent in the same second are two Inbox rows.**
- **Slack's inbox source reads the channels you choose, in Settings → Inbox.**
- **After Send, the Inbox's open item shows your reply as sent.**
- **A channel's dashboard link signs in its owner, and nobody else.**
- **Email's owner is paired from its Configure page, like every channel's.**
- **An Embedding rebind or clear reaches every memory store at its next use, and memory never compares one embedding model's vectors with another's.**
- **The status chip says "Choose a model" when no model is chosen, not "12 degraded".**
- **A media call names its model, like chat, and so does every binding.**
- **A memory no model embedded joins semantic search once one is bound, a keyword hit ranks by its score, and the knowledge re-index re-embeds only what the model has not.**
- **A notice about a surface going down says what is wrong, in the chip's words.**
- **The chat list answers at once on a 12,005-chat history, the search index catches up in two minutes instead of five hours, and a search says when it has not looked in every chat.**
- **A file-backed artifact never writes its file unless the request carries the text to write.**
- **Only an approval lets what follows an approval gate run, a trigger that stops for you asks you, and every question a run asks is its own.**
- **Signing in on one more device no longer signs another one out without a word; a device that is signed out is told why; and Settings → Devices lists every sign-in.**
- **Nothing signs in for longer than 90 days, and asking for longer says so; and every refusal of a sign-in says why and how to sign in, in the desktop app too.**
- **Installing an app's packages, speaking a reply, the Doctor's speech probe and uninstalling the service no longer leave anything outside PersonalClaw's home.**
- **A first loop from onboarding stops after one cycle, each home has a tmux server of its own, and the last files PersonalClaw left outside its home are gone.**
- **A loop that finishes on its last allowed cycle ends complete, so onboarding's first loop no longer ends asking for a decision nobody can give.**
- **The Terminal page no longer lists a workflow run's durable workers as detached terminals, and a durable worker is live only while its command runs.**
- **An agent CLI, MCP server, app backend, app worker or the artifact bundler run through Node keeps its compile cache in the home.**
- **A CLI command that refuses exits 1 and says why on stderr, so a script can tell it did nothing.**
- **A Repair on Settings → Models shows its download where you pressed it, and is checked for free space first.**
- **Backups leave an app's engine behind, and a restore says which apps need theirs installed again.**
- **An installed inbox app is polled: Mail Inbox and Slack's inbox source did nothing at all.**
- **A model provider you add without choosing a model says so, and never answers on a model nobody chose; its Default Model is the model it answers with.**
- **A room's turns count in Settings → Usage, and every usage row names the provider that answered.**
- **Mission Control follows a workflow run as it changes, an approval nobody answered no longer reads "(rejected)", and its Inbox note runs the call again where it was asked and resolves once it is answered.**
- **Bringing your setup over answers in seconds on a months-long history, and imports all of it with progress you can stop.**
- **An app update keeps the engine installed in the app's folder, as it keeps the app's data.**
- **A chat turn is priced by the model that answered it, and a room member's turn falls back down its chain too.**
- **The install scanner reads a language's rule only in that language.**
- **Opening a chat you brought over from another tool no longer logs a 404.**
- **A pasted image the model is shown is not also read into text, and what you see names it as you attached it.**
- **Someone you haven't paired gets "I don't recognize you yet…" once a day, not once per message, on every channel.**
- **A chat channel's card shows its whole status sentence.**
- **A rewind confirmed while a run waits at a gate applies, a cancel closes the run's gates, and a step that parks on a sign-in page asks you.**
- **An app's own page can save over the copy it read, and a refused save says what it refused.**
- **A trigger refused away from the dashboard says where it is allowed, not who may allow it.**
- **Rebinding a model in Settings → Models reaches everything already running, not only new chats.**
- **A model bound in Settings → Models is the model that answers, even when its id has a slash in it.**
- **A first model download checks free space before it starts.**
- **A download refused for disk space says why in a sentence, a download that could not check the disk says so while it runs, and model sizes read in one unit.**
- **Reading an image names the model that reads it, or says no image model is set up.**
- **Tapping a due-task reminder's desktop notification opens Tasks.**
- **The terminal draws its letters in its own font, and every bundled font draws the weights `fonts.css` says it has.**
- **A failed download of the bundled chat model says what to do about it.**
- **A chat turn whose model fails before it replies is answered by the next model in its chain, and says so; a provider's refusal names the real fix.**
- **Every chat channel's trust is set on the Sender trust page, the Channel DM target sends, and a schedule's results reach the channel it names.**
- **A screen reader hears how a chat turn ended: complete, stopped, or with an error.**
- **Two programs saving settings at the same moment no longer undo each other.**
- **Mission Control's Working lane lists every running workflow run, and a call denied without an answer is in the Inbox the next morning.**
- **The chat and an app's Configure page see a failed channel read.**
- **An app installed from the Store shows its update, and Update starts from where it came from.**
- **The dashboard's bundled fonts ship with their licences, and every font, image, binary and fixture in the tree has a recorded source.**
- **On the project pages, Resume resumes, Plan a project plans, and an exported project can be imported again from the Projects page.**
- **The npm packages bundled into the dashboard ship with their licence notices, and Settings → Updates links them.**
- **A trigger's Run workflow action names its workflow, a restart's missed and interrupted runs wait on the Triggers page for your decision, and the HEARTBEAT.md queue is an automation you can see and switch off.**
- **A channel set up in the dashboard knows its owner, and a chat can continue on it.**
- **The answer to a message from a chat channel goes back to that channel.**
- **A failed chat action says so, and leaves the page as it was.**
- **A turn's details keep their telemetry line after a reload, and the gateway's messages say things in words.**
- **The credential guard protects `~/.aws`, `~/.ssh` and the other credential locations when they are symlinks.**
- **The Backups panel names a replace-restore command that works, and so does every other command PersonalClaw tells you to run.**
- **Settings › Security says when Max memory and Max processes don't contain a child.**
- **A model you chose is the model that answers, or PersonalClaw says it is not: an agent's missing model is no longer swapped in silence.**
- **A browse task that stops at a sign-in page says why on its needs-input card.**
- **A default install can call MCP tools, and a server reads "ready" only when an agent can call it.**
- **`personalclaw footprint --reclaim` and the daily reclaim say when compacting made your stores bigger, instead of calling it space freed.**
- **Onboarding's app step says what you can do when it has nothing to list, instead of describing PersonalClaw's source tree.**
- **Bringing your setup over from Claude Code reads the files Claude Code writes, and says what stays behind.**
- **Bringing your setup over from Codex reads the files Codex writes, and keeps what its settings mean.**
- **A skill whose security scan has warnings can be brought over, and you decide with the warnings in front of you.**
- **`personalclaw setup` accepts a named timezone on minimal Linux, and a missing timezone database is reported as a broken install, not as your typo.**
- **A service starts the gateway with the environment you install it from, and never with a secret.**
- **The install kind comes from where the running package lives, never from the directory PersonalClaw was started in.**
- **"Speak replies aloud" reads each finished reply out, and Speak says what is actually missing.**
- **An image reaches a model that takes images as the image itself, and a pasted screenshot attaches.**
- **An app update runs the new version at once, or says a restart is needed, and why.**
- **Gateway startup, the Settings → Providers switch and agent sessions go through the one app load path too.**
- **A proposal's second opinion no longer stops the gateway, and no decision stays hidden in Filtered.**
- **An event trigger fires: a memory write, an inbox message or an app event runs its action once, and the run shows in the trigger's history.**
- **A save from a page that is out of date is refused instead of overwriting a change made elsewhere.**
- **A workflow step whose model is still generating is no longer stopped as stalled, and every step records what its model calls used, the failed ones included.**
- **The chat header fits at every width, and a chat an app started says so under its title.**
- **A secret saved in Settings → Secrets reaches everything that names it, and `personalclaw setup --credential` saves where Settings → Secrets lists it.**
- **"Try it" runs a tool from an external MCP server, stdio or remote, and so does an agent.**
- **An app update installs exactly the Python package versions its new manifest pins, older or newer.**
- **A feature that is switched off says so, with the way to turn it on, and a page that could not load says that instead of waiting forever.**
- **A channel starts and stops receiving the moment you enable, change or remove it.**
- **A failed workflow step says whether a Retry can help, and the run page offers Retry only when it can.**
- **Every model call carries the model it is bound to, the sampling its model accepts, and its output budget.**
- **Settings forms and controls do what they show.**
- **Typing fast in the chat composer no longer trips React's "Maximum update depth exceeded" (#185), and five search boxes with the same defect are fixed with it.**
- **A snapshot carries every file PersonalClaw writes, and the Doctor's health score counts the checks it shows as failed.**
- **A notification for you goes to the first channel that can actually reach you, and to the Inbox when none can.**
- **An app's setup and doctor steps load, a step that cannot run fails the command, a saved app setting takes effect without a restart, each channel keeps its own owner, and "a channel is configured" is the channel's own answer.**
- **The `rich-ingest` template persists what its lenses extract, and a workflow can no longer save a pipe call the engine cannot evaluate.**
- **An unattended loop runs unattended, every loop is listed wherever you look, and Pause stops the worker.**
- **The chat page has no drifting shadow shapes any more, and the glow around the composer fades out smoothly in every state instead of ending in a hard line.**
- **A chat model that validates tool schemas strictly (Gemini, directly or through a router) can chat again, and one tool with a sloppy schema can no longer fail every turn.**
- **If PersonalClaw can't read your name when it opens, it shows a retry instead of first-run setup, so "Skip setup for now" can no longer overwrite your name.**
- **A room keeps showing replies after everyone has spoken, a restart no longer loses a round without a word, and a member whose turn fails says so.**
- **Settings → Providers never freezes the gateway, and every model instance — Ollama included — can be tested, edited and removed.**
- **An approval ends with the work that asked for it, and an approval whose work is gone can no longer run anything.**
- **Mission Control can decide.**
- **An idle tab no longer floods the gateway and the security log.**
- **The attention surfaces agree with each other.**
- **The container image can offer and fetch its default chat model, keeps your workspace on its volume, and says when a project's folder is gone.**
- **In a container, a refused `localhost` names the address your container runtime gives your computer, such as `192.168.5.2` for Finch and Lima, instead of a host name that may not resolve there.**
- **Apps with Python dependencies install on the published Docker image, and keep working after `docker rm` + `docker run`.**
- **Generated chat titles no longer keep the model's label.**
- **A room at its member ceiling no longer offers another agent.**
- **Boot no longer logs three chained tracebacks for a correctly configured embedding model.**
- **`personalclaw chat` can use app-provided models, the bundled default model included.**
- **The network-egress census says `huggingface.co` is fetched, and it now checks what it says.**
- **A warm page load no longer prints a console warning every 8 seconds.**
- **A long answer no longer deletes your question, and a restart keeps everything you saw in a chat.**
- **Background compression no longer rewrites your chats. It shortens what the model reads, and the chat keeps every message.**
- **A tool approval a chat is waiting on now shows up everywhere you would look for it, and can be answered from any of them.**
- **A long message no longer takes the gateway down, and every part of a turn uses the same answer for how big the model's window is.**
- **Updates → Check gives a pip, container or desktop install a result, and the Settings home never says "Up to date" for an install nothing compared.**
- **A version pin must be a release version, and a pin that matches no release says so.**
- **The Settings home's Search tile says what is actually installed.**
- **The Settings home's Chat tile names widget density for what it is.**
- **A failed workflow is blamed on the step that failed, a transient failure offers a Retry that works, and best-of-n's temperatures reach the model.**
- **What a chat turn sends the model now matches your settings: the assistant's name and yours arrive, the prompt bound in Settings → Prompts is the one used, each message is sent once, and no other conversation's messages are included.**
- **A streamed answer renders once and whole: a new chat's first answer is no longer painted twice, and reloading in the middle of an answer no longer cuts off its start.**
- **First-run setup offers the small offline model up front, notices when its download finishes, and says a chat model is ready only when one exists.**
- **"Run setup again" keeps your name and handle when you skip it.**
- **"Escalate on name mention" now escalates a notification that mentions *you*, not one that mentions the assistant.**
- **Knowledge says what actually failed when no model is set up.**
- **A refused task save now appears next to Save, and ticking the missing criterion in the same form fixes it.**
- **The task panel's Status choices fit inside the panel.**
- **A cancelled task no longer shows as done on a project's Work board.**
- **An artifact saved from a project's workspace now appears on that project.**
- **Your default project is now the same on every device.**
- **Triggers: Dry run shows its result, a trigger's notification opens the trigger, one fire makes one notification, and the 900s floor only warns about model calls.**
- **A judged loop now works past its first iteration: a loop body is handed its previous iteration, a stage's output arrives in its declared shape, and each iteration takes its own execution claim.**
- **An escalation no longer blames the iteration ceiling for iterations that never ran, and a tripped breaker is visible.**
- **First-run setup's "All set" recap no longer calls the model-provider app your chat model after a reload.**
- **The loop cockpit names the whole model, so `ollama:qwen2.5vl:7b` no longer reads `7b`.**
- **A reload on first-run setup's "All set" recap no longer says `Chat model — set up later in Settings` for a model that is bound.**
- **An assistant name with an accent, an apostrophe or a non-Latin script is saved as typed, and "Saved" no longer sits beside a name the server did not store.**
- **The workspace picker could create your project folder at the root of the disk.**
- **The Files page no longer goes blank the first time you open a file of a new type.**
- **An empty folder in Files now shows how to fill it.**
- **The README and the guides describe the small default model, and say plainly what it can't do.**
- **New skill works on the first try, and a skill you create there says so.**
- **Your prompts are no longer buried under PersonalClaw's own.**
- **The Learning page no longer logs six errors on every visit when evals are off.**
- **A failed chat turn says what failed and lands where you can see it, and editing an earlier message no longer deletes the turns after it without a trace.**
- **Signing a device out ends its push notifications.**
- **A terminal opened in a sandbox tier opens in that tier every time, or not at all: it never falls back to a shell on this computer.**
- **A durable setup step's arguments stay arguments.**
- **An installed app's panel says what it needs that PersonalClaw doesn't install.**
- **Device sync brings another machine's automations in switched off, without its runs, fire times or alerts.**
- **The run page names each step by its label, as the run's own error line does.**
- **A stopped run's panel offers Retry or the workflow's editor, and no longer says it needs a decision.**
- **What a run recorded shows under the schedule panel's Run button at full strength.**
- **A lookup that fails says so instead of showing an empty list: the Tools page's MCP servers and import list, the network scan for a local model, the routing, learning and pack suggestions, and the skill search.**
- **Another tool's config file that can't be read is named on the onboarding step and in the Tools page's import list, and no longer shows as nothing to import.**
- **The onboarding step names a Claude Code conversation, a prompt history or a Codex session index it can't read, instead of dropping it, and importing that conversation says why it can't come over.**
- **The Routing tab says when your routing table can't be read, and a reorder or an accepted proposal no longer writes over it.**
- **Pack suggestions say when project fingerprinting is off, and name each project whose folder is missing or protected.**
- **The skill search answers every refusal in the shared error shape, and an unusable `limit` is refused instead of failing.**
- **Settings → Search no longer shows a search binding whose provider app was uninstalled as the active provider — and no longer makes it unremovable.**
- **A chat whose finishing frame went missing no longer strands: it now recovers the finished turn from the server instead of claiming "Assistant is responding…" forever.**
- **A small-window chat model refused the FIRST message of a new chat, because the context assembler and the headroom contract disagreed about that model's window by 97.7x.**
- **A context refusal no longer prescribes `/compact` to a chat with no history, and it names the model.**
- **A chat turn that fails FAST no longer puts the composer on Stop at all, and the message you send next is no longer swallowed.**
- **`personalclaw doctor` said `(Python Python 3.13.14)` on a pipx or system install — and the rail that forbids exactly that could not see the branch it happened in.**
- **App installs that declare Python dependencies were refused on every clean install: `packaging` was never a declared dependency of core.**
- **The install-consent dialog no longer freezes on "Install anyway" when a confirmed install fails for a reason the scanner never anticipated.**
- **A failed workflow stage can be retried immediately, instead of being refused by its own no-double-execution claim for fifteen minutes.**
- **A loop body's `{{last.output.summary | default("…")}}` can finally use its own default, and its failure no longer reads "user error".**
- **Every field in an app's Configure form now has an accessible name: 16 of 16 were unnamed.**
- **The published tree no longer cites an internal authority a reader cannot resolve, and six user-facing claims that the code contradicts are now true.**
- **Emptying a stored provider credential field now actually clears it, instead of silently surviving under the new-looking blank form.**
- **The app install-consent dialog now says that installing an app `pip install`s into the interpreter your gateway is running out of, and names the packages.**
- **A workflow run of `stage` nodes now reports what it spent, and its token cap can actually fire.**
- **An app uninstall, a force uninstall, an activate/deactivate and a highlight delete now say when they fail, instead of stopping the spinner and leaving you to guess.**
- **An empty code fence no longer paints the literal word `undefined` into a chat answer.**
- **A `<widget>` shown inside a code fence is now shown, not run — and the fence keeps the line it was about.**
- **A `javascript:` URL with a tab in its scheme no longer survives the HTML sanitizer, and a URL it cannot classify is now rejected instead of kept.**
- **A room's member picker no longer says "Loading…" forever when the agent list cannot be read, and no longer tells a user with no agents that they are all already in the room.**
- **The learning panel's "out of scope" day drew its pass count in a border token at 3.18:1, and the rail that should have caught it only looked at one file.**
- **The default accent was under AA as chip text on every light surface — 3.52:1 on a page every user visits — so `--color-primary`'s light value is retuned across all 12 schemes.**
- **The `neutral` status pill is readable: its text was drawn in a border token at 1.63:1, and the contrast rail that should have caught it measured four of the six tones.**
- **The shell no longer corrects away the two routes it renders itself: `#/companion` — the PWA's own `start_url` — is reachable again, and every deep-link out of first-run setup lands where its button says.**
- **A local-model download now shows real progress from the moment you start it, instead of freezing at `0 MiB` through completion.**
- **Five surfaces now say a load failed instead of spinning forever or showing an empty picker, and the ratchet that guards the contract learned the third way it was being defeated.**
- **Three Settings switches that governed nothing now govern what they promise: Ambient surfaces → **Composable home**, Ambient surfaces → **Generative UI**, and Agent defaults → **Propose fix branches**.**
- **A handled tool failure now reaches the wire AND the audit log as a failure, so a refused destructive operation is no longer recorded as one that ran.**
- **Doctor is clean on a fresh install: the last two "in NO snapshot" paths are now recorded as deliberately not state, with the reasoning beside them.**
- **A misspelled permission in `app.json` is now refused at install by name, instead of vanishing silently from both the manifest and the consent screen.**
- **Adding a model-provider instance now shows on screen that it landed, instead of leaving the section you acted in saying "No remote model providers yet."**
- **`personalclaw doctor` no longer fails a fresh install over ffmpeg, and no longer tells a Linux user to run `brew`.**
- **An unreadable spend ceiling no longer reads as an unlimited one, and the four unattended seams now refuse rather than spend against an unknown.**
- **First run no longer tells you your name is saved before it has been saved.**
- **The audit-outcome rail now sees the outcome words a subsystem names as CONSTANTS, and its raisable ceiling is replaced by a named ledger — so the better practice is no longer the one that evades the rail.**
- **The Doctor no longer tells every pip-installed instance that its dashboard “serves a stale SPA”.**
- **A workflow run that called no model at all is no longer told a free local model ran.**
- **Launching a loop with no model bound now tells you where to fix it, instead of asking you whether you fixed it.**
- **Four labelled cells on a workflow run page rendered a label with nothing after it, on any run that finished in under a second.**
- **"Needs you" now names one set, so the dashboard can no longer say "All clear" while a project shows work waiting on you.**
- **A screen reader no longer says "tab 2 of 6" for the task form's Status field — every single-choice field is now announced as the radio group it is.**
- **The Inbox no longer tells a fresh install its inbox “is not connected yet” while its own banner says the native source is active.**
- **Prompt-cache counts now survive the native runtime, which is why every ledger row read a structural zero.**
- **The home screen’s “Needs you” card now opens the inbox item it names, instead of dropping you on the inbox list.**
- **Two security controls that resolved an unreadable config to their most permissive value now refuse instead.**
- **A first chat no longer shows the assistant's finalized reply twice until reload.**
- **A `config.json` that cannot be parsed no longer re-widens a deliberately narrowed security posture — it now fails CLOSED.**
- **The composer no longer reports itself idle while the previous run is still live, so a message sent in that window is not silently absorbed.**
- **First-run setup no longer tells you no model provider exists when it simply could not read its app sources — and it names a missing `git` instead of blaming the network.**
- **A browse run that got stuck or was refused by the egress policy now explains itself in a sentence instead of printing a reason code.**
- **First-run setup no longer tells you a chat model is ready when chat cannot use it, and when it cannot, it names the actual reason.**
- **First-run setup is navigable: you can see where you are, go back without losing anything, refresh without starting over, and come back later without wiping your name.**
- **A credential typed into a project name no longer reaches the download filename, and download filenames now carry non-ASCII names instead of dropping them.**
- **`personalclaw config --help` no longer advertises a key the command refuses, and a rail now holds every key it advertises to that standard.**
- **`personalclaw config set --file` no longer reports `✅` for a deletion it did not apply, and `config unset` gives removal a path at all.**
- **The packaged desktop app carries its data files, its `sdk.*` submodules and its own `personalclaw-core` MCP server.**
- **"Check for updates" no longer runs `git fetch` inside an app bundle.**
- **The config is validated once per file content instead of once per request, and three retired keys are consumed instead of reported.**
- **Inbox, Apps and Settings reach a terminal state on a first run instead of spinning forever; the onboarding page scrolls; and a structured tool argument no longer kills a subagent from inside the approval path.**
- **Prompt-cache savings are now reported on OpenAI-family models, which had silently reported a flat zero on every cached turn.**
- **A loop template's first iteration no longer dies on its own `{{last.… | default(…)}}` guard.**
- **A binding failure no longer tells you to add the `| default(...)` pipe your expression already has.**
- **A fan-out's `[i/total]` marker reports the item count on both surfaces that render it.**
- **Your local models no longer disappear when you delete one of two endpoints of the same model provider, and a healthy endpoint no longer reports itself as "not available on this machine".**
- **`ERR_MODEL_UNRESOLVED` now states the cause that actually fired instead of asserting one cause for all of them.**
- **A scheduled script can finally read a tool refusal instead of crashing on it.**
- **A content search that hits its deadline inside the worker thread now answers 504 with guidance and records the audit row, instead of letting the exception escape the handler.**
- **A room's export reports when the room was created, not when someone first spoke in it — and a room nobody has spoken in exports a real date instead of an empty one.**
- **A failed model-catalog or file-roots read no longer renders as "you have none".**
- **`LedgerRailsPanel` no longer renders a token FLOOR as a plain number on the same run page where `IntrospectPanel` discloses it.**
- **A never-fired store trigger no longer reads `never run` in the list and ok-green "Firing on its own" one click later.**
- **The context gauge is monotone, in range, and honest about a window nobody declared.**
- **The macOS sandbox wrap no longer resolves its own enforcement binaries through the PATH of the child it is about to confine.**
- **An unreadable `entity_settings/inbox.json` no longer ENABLES retention cleanup and deletes the items you told it to keep.**
- **A workflow loop whose body is an agent step now runs more than one round.**
- **A workflow loop's round cap written as `{{inputs.…}}` was not a cap at all.**
- **`personalclaw doctor` no longer loads `torch` to answer a yes/no question, which is what aborted macOS verification runs inside `faiss`.**
- **The desktop app's dashboard window runs inside the Chromium process sandbox again, and a test can now see whether its bridge actually loaded.**
- **Uninstalling an app while keeping its data, or updating an app, no longer refuses because the app's own background process touched a file.**
- **Citing an issue number inside a block comment no longer fails token-lint as a "raw color hex."**
- **A stray `/*` in code no longer blanks out the lines under it and takes a raw colour hex with it.**
- **A chat on a local model now reports a real context percentage and compacts before it overflows, instead of reading a confident 0% forever.**
- **The paired evals now score against a model that actually resolved, and refuse to score when none does.**
- **A watched page that builds itself with JavaScript now reports content instead of nothing, forever.**
- **Re-ingesting a document now re-embeds only the sections that changed.**
- **A bundled app's CODE now reaches an already-installed home, not just its `app.json`.**
- **`POST /api/tools/invoke` can now run the nine filesystem and shell tools it always listed.**
- **Workflow `rewind` and `run-from` now stop at the same committed-effect boundary as edits, and tool-bearing stages are inside that boundary.**
- **Notification settings no longer advertise production-unowned rows.**
- **Pre-first-pass days no longer render as silent capture failures.**
- **Projects now expose both sides of their archived lifecycle.**
- **Creating or editing a skill now rejects an invalid `SKILL.md` before touching disk.**
- **The Automations week grid now defines both request bounds as explicit instants before comparing or projecting them.**
- **Current macOS releases now use the sandbox capability they actually provide instead of being rejected by version number.**
- **`personalclaw agent list` measures its columns instead of hardcoding them, so the table is aligned on a fresh install.**
- **A credential in a chat title no longer reaches the export download's filename.**
- **Code-loop runnability now distinguishes a missing command binary from a project that has not been scaffolded yet.**
- **A run ledger whose completed steps never recorded token counts no longer reports `tokens: 0`.**
- **The token total a user actually reads now carries the same disclosure as the ledger's own aggregate.**
- **The persistence toggle no longer lights up for a setting the host cannot honour, the durable-workers hint now answers the requirement it names, and "sessions survive a restart" has exactly one owner.**
- **An automation can no longer be EDITED into a state it could never run from, and the doctor names the rows already on disk that are.**
- **`pip install personalclaw` on Python 3.14 is now refused at install time instead of succeeding and handing you a connector-pack parser that refuses every import.**
- **A trigger set to fire faster than the 900s LLM-invoking floor now says so — in the form, on the list, and in the doctor — and a cosmetic edit no longer re-phases its cadence.**
- **Four defects in the workflows engine, each one a documented promise the code did not keep.**
- **Settings → Notifications is a promise the app now keeps, in the five places it was breaking it.**
- **An IPv4 address or a date in your prompt reaches the model as itself, not as `[REDACTED_PHONE]`.**
- **`personalclaw doctor` now reports only what its checks actually established.**
- **The kiro-cli runner id the product advertised could not be bound, and now it can.**
- A memory **entity** can be deleted, and the deletion sticks.
- **The documented `config get > f.json` → edit → `config set --file f.json` loop no longer deletes every provider you have configured.**
- **`personalclaw config get` no longer prints your provider API keys and Slack tokens, and the fix does not delete them instead.**
- **Launching a loop from Plan Review no longer wipes every `kind_config` field that screen doesn't render.**
- **The durability census stopped counting decisions that had already been made as debt.**
- **`personalclaw config set` no longer deletes every configured model provider.**
- **A tool call's input has one owner, so a persisted chat renders the same as a live one.**
- **The health strip no longer goes coral just because you set a login password.**
- **A scanned document read only as far as the page cap now SAYS so, and the OCR true-type gate covers both OCR backends instead of one.**
- **Settings → Agent defaults no longer shows a "Sandbox" switch that makes no sandbox decision.**
- **A loop's first cycle is credited again: a fast first cycle no longer leaves its SDLC stage un-advanced.**
- **One unreachable git source no longer makes the Store take two minutes to open, or re-pay that cost on every load.**
- **A parallel loop phase no longer loses a task's worktree to a race inside `git worktree add`.**
- **Trigger "Silent" is a switch again, not a one-way latch you can turn on and never off.**
- **A read-only session GET no longer WRITES a session workspace for any id the caller invents.**
- **A brand-new conversation's title, pin, colour, folder, tags and `never_archive` now survive a restart instead of being accepted `200 {"ok": true}` and lost.**
- **An ABSENT field on a session-metadata PATCH is no longer read as a request to CLEAR it.**
- **`{"confirm": "false"}` no longer reads as a YES on a destructive door — one strict predicate replaced two incompatible ones across 24 gates (issue 3000).**
- **`security.egress` no longer accepts a host entry the matcher can never match, so a denylist that reads as blocking a domain family can no longer block nothing (issue 2956).**
- **`GET /api/security/audit?token=…` no longer 400s as an unknown filter, so a query-token client can read the audit trail at all (issue 2927).**
- **`doctor` now names the one bypass-behind-a-proxy combination that silently hands the internet a token-free dashboard.**
- **The forwarded-header contract is true: `trusted_proxies` and `docs/guides/remote-access.md` now name the header the code actually reads.**
- **An app that declares `permissions.api: ["/api/ws"]` no longer gets an owner shell with it (#2964).**
- **A 56 KB `.docx` no longer costs 153 seconds of gateway CPU, and the office parsers finally inherit the zip-bomb posture the rest of the codebase has shipped for years (#2747).**
- **Swapping to a different embedding model of the SAME dimension no longer leaves semantic search silently scoring the old model's vectors, and the re-index can no longer report success over a half-converted library.**
- **`deploy/compose/compose.yaml` is finally true to its own header, and the guide no longer describes the failure backwards.**
- **An app-scoped WebSocket no longer receives events its manifest never declared.**
- **Workflow tools now pass through the shared MCP boundary: their 19 argument schemas are actually enforced (they were defined but never consulted), calls are SEL-logged, and a compiled batch leaf can no longer call workflow_start past the orchestration denial.**
- **A subprocess whose deadline expires is now killed AND reaped, with its process group, at twelve more spawn sites.**
- **A `PERSONALCLAW_AUTH_MODE` the runtime cannot honor is now NAMED at startup and by `doctor`, instead of being downgraded in silence.**
- **The task API's doors now validate what they accept, so a wrong-but-plausible request is refused instead of answered with a quietly wrong result.**
- **Discover's engagement probes now measure the user, not the system: four of the ten auto-hide checks counted machine-produced signals, so tips vanished before they could teach — the automation tip was unreachable on every install (boot registers the notification-digest trigger before the first interaction), the skills tip hid after one plain chat message (passive turn-time injection of bundled skills), the inbox tip hid on the first system-generated proposal (presence, not interaction, on a surface built to receive system items), and the memory tip hid on auto-consolidation rows a user never reviewed.**
- **Content-hashed `/assets/*` Vite bundles no longer defeat the browser cache.**
- **An ingest that leaves nothing you can find no longer reports success.**
- **`personalclaw --help` no longer prints argparse's internal `==SUPPRESS==` sentinel, and the internal command it was meant to hide is now genuinely hidden.**
- **Accepting a learning proposal installs it, or says it cannot.**
- **Creating a loop on a fresh install with no model bound now says so, instead of silently building a bare-defaults plan.**
- **The unattended auto-update no longer silently discards a user's uncommitted tracked-file edits.**
- **A native-Windows gateway no longer `ImportError`s at boot on the POSIX-only `resource` module.**
- **The desktop app now tells the gateway it IS the desktop app, so a packaged install stops offering to `pip install -U` its own frozen backend.**
- **The three surfaces that tell a desktop user how to update stopped promising an updater the shell does not ship.**
- **Every channel's outbound reply now goes to that channel, so a multi-provider install stops losing answers.**
- **⚠️ THREE DESTRUCTIVE ROUTES NOW REQUIRE `confirm: true`, AND TWO UI CONTROLS ASK BEFORE THEY DESTROY.**
- **A chat session's on-disk identity has one owner, so a send can no longer destroy a transcript or resurrect a deleted conversation.**
- **A path containing a NUL byte is refused instead of crashing the request — and the credential guard now fails closed on it.**
- **Five MCP paths ignored `PERSONALCLAW_HOME` and reached into the real home instead — one of them wrote there.**
- The **Tools page no longer badges an installed community bundle `built-in`** — the same word core's own first-party providers get.
- A successful local-source add now **shows up in the Manage Sources panel**.
- **`--port` now reaches the tool subprocesses too.**
- Every listing in the community app registry now carries a real **scan verdict** before you install it.
- **The files surface now derives its credential blocklist from one declaration instead of a hand-copied list, and the PersonalClaw home's `auth/` directory is refused along with it.**
- A provider's **sensitive settings are write-only again on the route the dashboard actually uses**.
- **A keep-data uninstall (`Uninstall`, the middle removal rung) no longer destroys or silently overwrites an earlier copy of the app's `data/` that is still on disk.**
- **The ledger's run totals now say whether a dollar figure was actually measured.**
- A local model downloaded from a `catalog.json` now reports its **on-disk** state, so the truncated-model **Repair** button can finally appear — and finally repairs.
- **A model id that escapes its cache root is refused instead of followed.**
- **The diff view's committed-side read (`GET /api/file-git-original`) no longer leaks a process per timed-out read, no longer answers `HTTP 500` when git cannot be executed, and no longer serves a directory listing as a file's committed content.**
- **An agent write now validates the SHAPE of every field before storing it.**
- **An OpenAI-compatible provider now discovers the models its endpoint actually lists, and says why when it cannot.**
- **Knowledge search no longer hands back the whole library for a term the library happens to talk about — and no longer collapses to a single result when one title happens to match.**
- **Removed**
- **A loop deleted while its cockpit is open now says so instead of rendering the loop forever.**
- A knowledge **intent is now editable and pausable**, which turns three dead controls back on.
- The inbox no longer offers **Approve / Deny** on a workflow run that already ended.
- **A widget's Submit button can no longer fail in silence.**
- Entity **aliases** are now written, so the knowledge graph's deterministic alias pre-pass can actually match one.
- The **Tasks** page now loads every task instead of the server's default first 50, and says so when it cannot.
- A project or task-list **name** is now validated the same way on create and update, and is length-capped.
- The project hub's task-list **count badge** now renders.
- The inbox header and its own filters no longer describe different sets, and **glancing at an item no longer decrements the count**.
- **An app's `icon` can no longer crash the dashboard, and it is now validated at install rather than only at paint.**
- **The Doctor's health score now says what it is excluding, and so does `personalclaw doctor`.**
- A routing mute can now be undone from **Settings → Chat → Agent routing → Muted agents**, and the panel stops promising a control it did not have.
- The **skill-proposal queue can now be emptied, and it stops refilling itself.** The 409-forever half of this cycle was fixed earlier; two links survived and kept proposals at 89% of the open inbox.
- **Set default**
- A lifecycle trigger's **Test** button is now a rehearsal, not a fire: it no longer writes into the trigger's real `run_count`/`last run`/`last status` (“Ran 2× · ok” could previously describe a trigger that had never actually fired — both runs were Test clicks), and the action's payload is tagged the way the event-trigger test path already tags it, so a provider can tell a rehearsal from the real thing.
- The **YOLO mode** toggle (Settings → Agent defaults) now applies immediately instead of at the next gateway start: the config field's only reader was the startup seed, so flipping it changed the file while the running instance kept its previous posture — worst in the OFF direction, where revoking the approval bypass silently did nothing and the UI read `false` while approvals stayed bypassed until restart.
- **A refused inbox-settings write now rolls back instead of keeping the rejected value on screen: Retention accepted `-5`/`0`/`99999`, and even once the failure notification landed, the optimistic merge stood — the field showed the refused value as saved until a reload silently restored the stored one.**
- The app **Configure** dialog now reads its schema's `required` array.
- Config validation now enforces the constraint keywords a manifest declares, through **one** validator instead of two that had drifted.
- **Manually reclassifying an inbox item now marks the verdict as the user's own ("Set by you") instead of keeping the AI's confidence in the overridden verdict, and the classification feedback thumbs hide once no machine judgment is on display — Mark wrong can no longer file training feedback against a classification the model never produced.**
- One-line previews are plain text: inbox rows strip markdown marks from both the painted preview and the announced name (a digest's ** and ## no longer render literally or get read aloud), and the artifact card's clipped excerpt is aria-hidden — a decorative thumbnail no longer walks 600 chars of raw markdown into the accessible tree.
- **The week grid and the server now agree on one projection window: the grid sends its exact local-week end (7 local calendar days = 167h/169h across a DST transition, not a fixed 168h), so a real fire is no longer dropped on spring-forward weeks and no phantom hour is drawn on fall-back weeks; any out-of-window occurrence is disclosed in the caption instead of vanishing.**
- **The Files page keeps unsaved edits across a rename: it now owns the draft cache FileViewer documents, the cache entry moves with the file (no more "Rename and discard" consent — nothing is discarded), a confirmed close purges the draft so a discarded edit cannot resurrect on reopen, and the Code cockpit's two programmatic close paths (workspace switch, worker delete) purge theirs too.**
- The **Speaking speed** slider (Settings → Speech & Transcription) no longer tells every provider the same story: its Fast/Slow ends and "lower is faster" hint were Piper's `--length-scale` semantics, which are exactly backwards for OpenAI-compatible remote voices (the same raw number is the API's multiplier, where higher is faster) — so dragging toward "Fast" made remote speech slower.
- **Editing a prompt or snippet whose body contains a credential-shaped string no longer destroys it.**
- **Acking one notification can no longer permanently delete up to 200 older ones.**
- **A retired built-in app no longer lingers as an undeletable broken card.**
- **An upgraded home no longer ends up with two of a system-owned scheduled job.**
- **Resetting a Repeatable task list now actually returns it to a not-yet-run state.**
- **The tool inspector no longer walks a user into a dead end on a disabled tool: Try it kept offering the full Run → Confirm flow and only failed after arguments were filled in, via the server's 403 refusal.**
- **Artifact tags are now editable where they display: the details rail's static pills become the house chip editor (add on Enter, named remove buttons), giving `PATCH /api/artifacts/{slug}`'s long-accepted `tags` field its first UI writer — previously whatever an agent set was what you had, while the sibling `collection` field got an editor and the list endpoint's tag filter stayed load-bearing for loop cockpits.**
- **Reordering an action plan no longer deletes the completed steps: a locked row is deliberately rendered outside the reorder group so it cannot be dragged, which means Motion's `onReorder` can only describe the DRAGGABLE rows — and the write-back treated that partial array as the whole list, so one drag destroyed every ticked step (six of ten on a half-finished plan) and Save persisted it, under a tooltip promising "A completed step keeps its place".**
- **Picking a personality now actually changes the assistant's voice: the chat send path attaches the active personality's persona theme, wiring the frontend half of a persona-injection path whose backend was fully built but read a field no client ever sent.**
- **An unsaved edit to a markdown memory doc (Preferences / Projects / History) now survives clicking another Studio item.**
- **Install consent now distinguishes "this app asked for nothing" from "nobody has read its manifest yet", on both surfaces that ask you to consent.**
- **Code cockpit findings now attribute to tasks: the finding ingest canonicalizes model-authored stage labels ('1 — Write bell_times.py', 'Stage 2/2 — Verify & QA') against the loop's plan at the one write into the ledger, and the cockpit's matcher gains a normalized fallback for already-recorded labels — a 12-cycle blocked loop's entire reasoning trail (including the cycle that diagnosed the blockage) was invisible behind 'No activity yet' on every task.**
- **The Vocabulary section's promises are now kept on both ends: the composer's mic dictation route was calling the flat transcriber — a function with no bias parameter at all — so the personal lexicon and learned corrections biased only knowledge audio/video ingestion while four copy sites claimed "mic input" too.**
- **The app enable/disable toggle now reads Activate/Deactivate on every surface (card, menus, detail panel) — the detail panel's old "Install" implied a re-download that never happens, since a deactivated app's files stay on disk; "Install" is reserved for real store downloads.**
- **Deleting a single notification now confirms first: the per-row Delete removed the entry from disk on one unconfirmed click with no undo, while Clear all on the same page confirms and every sibling per-row delete in the app gates on the shared confirm dialog.**
- **The Settings → Apps tile now counts what its caption says: it read "0 installed apps" on an instance with 33 installed, because the stat deliberately filters to non-provider apps (providers configure under Settings › Providers) but captioned the filtered count with the unqualified noun.**
- **The agent detail panel now names its trigger bindings instead of printing raw hex ids: bound triggers resolve through the same endpoint the picker built its options from and render as "name · event", matching Skills/Tools (whose stored values are already labels).**
- **The trigger list's lifecycle badge now reads each event's real fire path: globally-fired events (like MemoryWrite) no longer wear "dormant" while actually firing, agent-scoped events with no referencing agent say "no agent references this", "dormant" is reserved for events nothing fires, and the create form discloses agent scoping at the point of choice.**
- **The artifact viewer tells the truth about a version that failed to load — a danger banner with Back to current instead of showing CURRENT content under a "historical vN (read-only)" claim with Revert armed for a nonexistent version — and closing version-compare (or the cockpit's diff) no longer throws Monaco's TextModel-disposed error: both DiffEditor sites detach their models through one shared teardown hook.**
- **An exited terminal pane now retires itself from the run-in-terminal bridge: hasActiveTerminal() no longer reports a dead pane as live, so a queued "Run in terminal" command is no longer claimed and burned against a shell that already showed "Process exited" — it opens a fresh pane instead.**
- **Prompt authoring now reads the same variable grammar the engine renders: inline typed declarations ({{ name::type }}, {{ name::select::[a, b] }}) appear in the undeclared-placeholders strip with their declared type and options, and the add-chip creates exactly the variable row the declaration asks for.**
- A project's linked **Artifacts** row now actually lists its loops' deliverables: `/api/projects/{id}/linked` filtered artifacts on `project_id`, which the loop-deliverable convention never wrote — those artifacts carry a `loop:<id>` tag instead, so the row was permanently empty on exactly the artifact class a project is guaranteed to produce.
- **Dismiss all now records the same per-item dismiss engagement signal for every item it sweeps, so the strongest topic-rejection gesture trains inbox ranking instead of being discarded (one store write per sweep).**
- **Generate draft no longer runs on inbox items that can never be replied to: `can_reply` gated only the Send button, so on a read-only item the model ran, a full reply persisted, the row gained a `draft` badge — and Send stayed disabled.**
- **Quiet hours no longer accepts a zero-length window: `08:00 → 08:00` saved with a Saved ✓ while the delivery gate documents start == end as never matching — quiet hours read as enabled and suppressed nothing (the opposite of the all-day quiet a user plausibly meant).**
- Project guard refusals now speak the UI's own vocabulary: deleting or renaming a protected project says "the built-in project 'Personal' cannot be deleted" instead of "the **default** project…" — a singular article that was returned for two different projects and clashed with the Built-in badge those rows already carry.
- **Artifact list responses no longer serve a fabricated `live_dirty`: the flag is computed per read by the detail path while list rows come off persisted metadata that never stores it — so the same artifact reported `False` in the list and `True` in the detail, and every consumer had learned to distrust the list copy.**
- **The Agents page's group headers now count what the group shows: every group filters its rows through the search box, and the no-match empty states already say so, but each header's `count` read the unfiltered catalog — so searching for something absent rendered `Native | 8` directly above "No matching agents".**
- **Creating an artifact with an unrecognized `kind` is now a 400 naming the allowed set instead of a silent success that stored the artifact as `widget` — the sandboxed-*execution* kind, so a typo like `"markdwon"` or a plausible `"md"` had its content treated as executable widget payload rather than prose, and lost the comment layer without explanation (sandboxed kinds are not commentable).**
- **A reaped trigger run reads as a failure everywhere it renders: the reaper writes `health_status: degraded` plus the reap reason while the run-store row still says `success`, and both the detail panel's Last-run badge and the list's schedule-row dot read the two fields through a bare `last_run_status || last_status` chain — so the one record where the fields disagree rendered a green "ok · 1d ago" two lines above the red "Reaped after 1818s" banner.**
- **Reset everything to defaults**
- **`GET /api/artifacts/{slug}/versions/{n}` now self-describes as the version it carries: `native.get()` read the head metadata and swapped only the content, so v1 and v5 both reported `version: 5` next to different bytes — any caller labeling a version from its own payload mislabeled every historical fetch.**
- Prompt render and preview now accept the same variable-value payload: preview took the map under `values` while render/launch/snippet-render demanded `variables`, and each silently ignored the other's key — so render returned a false `missing required variable` for a variable that **was** supplied (pointing the caller at the template instead of the request), and preview returned `ok: true` with unsubstituted braces.
- **The Week grid's empty state no longer blames cron for an empty week: the hint still said "Only enabled interval schedules are plotted.**
- **Discarding a session skill draft or rejecting a skill proposal that no longer exists now returns 404 — matching the sibling skill-delete in the same module — instead of `200 {ok: false}`.**
- **Routing notes can be cleared again: emptying the field and saving PUT an empty `content` that the backend rejected with 400 `content required` — yet an agent with no note is a supported state everywhere else (a missing metadata file reads as `""`), so a note, once set, could never be removed from the UI. An empty (or whitespace-only) PUT now clears the stored note — the file is removed so the canonical empty representation stays "absent" — and clearing an agent that has no note is an idempotent 200.**
- An existing tool-output projection rule can be edited normally again: the rule editor saved the whole list on **every keystroke** and the follow-up refresh re-seeded the input from server state, so keystrokes typed during the round-trip were silently discarded (measured: one of five survived) — a regex could not be corrected at all except by delete-and-re-add.
- The prompt **Tags** field in the edit form can hold more than one tag again: it was a raw input whose value was re-parsed on every keystroke (`split(',')` → trim → `filter(Boolean)` → `join`), so the comma was eaten the moment it was typed and `red,green` became the single tag `redgreen` — while the placeholder instructed "comma-separated".
- Signing in with a **correct** password from a LAN/tunnel address no longer reports "Wrong username or password." Three layers independently converted a CSRF origin rejection into a credentials error: the origin branch in the auth routes returned `auth_invalid_credentials`, the server-level CSRF middleware answered in plain text (which the login page parsed as `{}`), and the page JS defaulted every unmodelled error to the credentials message.
- The agent edit form's **Name** field no longer silently swallows typing: the lock was enforced by discarding writes inside `onChange`, so the field looked pixel-identical to the editable Description below it — focusable, no disabled/readOnly/aria cue — and threw keystrokes away.
- **The dashboard's Action Center and the HeroPulse "inbox" pill no longer double-count skill proposals: most pending inbox items are proposal *mirrors* (`item_kind: proposal`, `refs.skill_proposal`) of the same proposals the triage queue lists directly with Accept/Reject, so every open proposal rendered twice, "+N more to triage" over-reported ~2×, and the pill badged "31 inbox" for one real message.**
- **`POST /api/artifacts` no longer reports a larger body than it saved: the store persists a text body sliced to `MAX_CONTENT_BYTES` (1 MiB) but `create()` echoed the full un-sliced input in its 201 response, so a >1 MiB save looked successful at full size while a subsequent `GET` returned only the first MiB. `create()` now returns the persisted (capped) body — matching what `update()`/`get()` already return by re-reading from disk — so the create response and the next read agree ([#781](https://github.com/PersonalClaw/PersonalClaw/issues/781)).**
- Setting the backend log level from **Settings → Agent defaults** now takes effect immediately instead of only at the next restart.
- **Artifact history now records exactly the real changes.**
- **Context compaction no longer silently disables itself on providers that report no token usage — the normal local-model configuration, where an OpenAI-compatible endpoint rejects `stream_options` and the usage chunk never arrives.**
- **Task lists now reject a duplicate name within one project, matching how projects reject duplicate project names: `create_task_list` had no uniqueness check, so a project could hold two lists of the same name — including two "General" lists, which made a `project_id`-only task attach to whichever id sorted first, arbitrarily.**
- **The backend `skipped` task status now has a frontend representation: `TaskStatus` and the `STATUSES` vocabulary omitted it, so a skipped task matched no Kanban column (invisible on the board), rendered with the not-started glyph in the list, and sorted among active work.**
- **Saving a session template with `reasoning_effort: "max"` is no longer rejected: the template validator's `_VALID_EFFORTS` allowlist omitted `max`, while the composer offers it, the native runtime accepts it, and the OpenAI adapter maps it to `high` — so the one value that could not be stored as a template default was one every other layer honours.**
- **A tagged local-model id (`family:tag`, the normal Ollama form — `llama3.1:8b`, `qwen2.5:0.5b-instruct-q4_0`) now resolves to its FAMILY's context window instead of the 200k default: `model_context_window` split the id and kept the tail (right for a `Provider:` qualifier, wrong for `family:tag` where the family is the head), so the adaptive memory-injection budget scaled a local model's prompt to a window 1.5–6x larger than it actually has.**
- **A schedule the trigger store kept despite a malformed field (lenient load) now flags "needs attention" on Settings → Triggers instead of listing as a healthy-looking row: the backend already carried the parse errors as `broken`, but the `ScheduleJob` type omitted the field, `scheduleToTrigger` dropped it, and the indicator was gated to `kind === 'store'` — so a schedule that silently could not fire gave the user no signal.**
- **The chat approval wait no longer raises `UnboundLocalError` in its `finally` when the wait is cancelled (gateway shutdown, client disconnect, navigation away, or a CI timeout): `outcome` is now bound before the try, so the cancellation propagates unmasked and the mirrored inbox approval item is resolved instead of left asking for a decision the turn is already tearing down ([#1536](https://github.com/PersonalClaw/PersonalClaw/issues/1536)).**
- **Dashboard failure feedback: Action Center approve/reject/accept/dismiss now report a failed action with the server's own message instead of an empty catch that made a 409 look like a dead button ([#324](https://github.com/PersonalClaw/PersonalClaw/issues/324)); bulk task Complete/Delete reads the per-item outcomes from the 200 body and names refused items instead of reporting success ([#478](https://github.com/PersonalClaw/PersonalClaw/issues/478)); the chat workflow progress card only collapses on a real 404 — transient fetch failures keep the card and offer Try again instead of silently erasing it ([#549](https://github.com/PersonalClaw/PersonalClaw/issues/549)).**
- **Task/project integrity: completing a task now refuses while a BLOCKS prerequisite is still open (the DONE write enforced only the task's own exit criteria, so a kanban drag could complete a task with an unfinished prerequisite, strand a `blocked_reason_kind="auto"` stamp on the done row, and inflate graph completion — [#475](https://github.com/PersonalClaw/PersonalClaw/issues/475)); and deleting a project now cascades its tasks instead of orphaning them pointing at dead task-list ids, unreachable from every scoped view ([#457](https://github.com/PersonalClaw/PersonalClaw/issues/457)).**
- **Task/project integrity, create path: `create_task(status="done", …)` now runs the same completion gates as the update path instead of persisting a done row straight from a caller-supplied status — a task born with `status=done` while an exit criterion is unfinished or a BLOCKS prerequisite is non-terminal is refused (400), closing the create-side backdoor to the `can_mark_complete()==False` DONE row that [#475](https://github.com/PersonalClaw/PersonalClaw/issues/475)'s gate refuses only on update.**
- **Trigger specs are now validated at the door: `POST /api/triggers` and the chat/agent create tool refuse invalid cron expressions, 6/7-field (seconds-cadence) expressions, malformed skip dates, and unregistered action providers instead of persisting enabled rows that can never fire or dispatch; sub-900s cron cadences and skip dates the schedule never fires on are warned about at creation and reported by the trigger doctor ([#483](https://github.com/PersonalClaw/PersonalClaw/issues/483), [#687](https://github.com/PersonalClaw/PersonalClaw/issues/687), [#612](https://github.com/PersonalClaw/PersonalClaw/issues/612), [#560](https://github.com/PersonalClaw/PersonalClaw/issues/560), [#270](https://github.com/PersonalClaw/PersonalClaw/issues/270), [#779](https://github.com/PersonalClaw/PersonalClaw/issues/779)).**
- **The native agent loop now retries ONE pre-stream inference transient per turn (provider 5xx class, timeout) with the taxonomy's correction note and guard-shaped audit rows — a single provider blip no longer kills the chat turn ([#2287](https://github.com/PersonalClaw/PersonalClaw/issues/2287), [#252](https://github.com/PersonalClaw/PersonalClaw/issues/252)).**
- **Regenerate on a failed chat turn now works as a clean Retry of that turn's own user message instead of returning HTTP 400 (first-turn failure) or silently truncating the failed turn's message and replaying the previous question (later failures).**
- **Chat:**
- **Dashboard:**
- **Security (skills marketplace):**
- **Prompts:**
- **Loops:**
- **Security (egress guard):**
- **Three views that show less than they were given now say so, and the numbers they state are the numbers they honour.**
- **The API reference no longer claims to be complete when it is not.**
- **Advancing an onboarding step no longer drops focus on the floor, the step you are on is a real heading, and the step body stops spending a fifth of a phone screen on alignment.**
- **A release can no longer publish a gateway image whose dashboard does not work.**
- **Searching the skill store said "No results" when there was nothing to search.**
- **Selecting many conversations at once could file them under a tag or folder that doesn't exist.**
- **Two knowledge shelves could have the same name, with nothing to tell them apart.**
- **The dashboard file explorer's "Uploads" and "PersonalClaw" roots now follow the active home instead of a hardcoded `~/.personalclaw`.**
- **The audit log's "Rotate" control described a key rotation it never performed.**
- **Regenerating a project's agent-instruction files could destroy your own notes, or write them to the wrong place entirely.**
- **Choosing a project while editing a task now moves the task.**
- **A crash no longer explains itself to you as "Server got itself in trouble."**
- **A list-typed action setting is no longer thrown away without a word.**
- **"Speak replies aloud" did nothing: replies were spoken whether it was on or off.**
- **The "Streaming transcription" toggle is gone, because there is nothing behind it.**
- **Editing an artifact and navigating away lost the edit.**
- **`personalclaw snapshot` left your custom themes behind.**
- **When a model's answer is cut off mid-tool-call, it is now told that, instead of being told it forgot something.**
- **Renaming a file you were editing asked permission after the fact, then stranded the tab.**
- **Workflow controls no longer answer confidently about a run that is not there.**
- **A trigger's skip dates could be set once and never changed.**
- **Starring an inbox item now shows you something.**
- **The Doctor's "backfill missing knowledge embeddings" repair could not repair anything, and said it had.**
- **Two settings saved at the same moment could lose one of them.**
- **Renaming an automation replaced what it does.**
- **A too-long file or folder name reported a server error instead of telling you the name was too long.**
- **When the model was unavailable, knowledge enrichment told you it had found nothing.**
- **Anything named like a path was treated as a credential — which broke a bundled template and stripped native libraries out of a workflow's leaves.**
- **Saying "approve it" stopped working for good once a run had answered its first gate.**
- **Creating a knowledge intent could silently delete one you already had.**
- **Merging a knowledge tag into one nested underneath it made the tag disappear from the tree.**
- **Knowledge search's keyword fallback never returned anything, in any install.**
- **A loop interrupted by a restart could stay stuck "running" forever, with nothing working on it.**
- **Turning a tool off on the Tools page now turns it off everywhere.**
- **The skill-proposal queue could fill up and never empty.**
- **Editing a task can no longer corrupt it.**
- **Scheduled automations now actually run.**
- **Four places where sending the wrong kind of value did something worse than refuse it.**
- **Switching an automation off now survives a restart.**
- **Asking for an automation to be created switched off now creates it switched off.**
- **Restarting PersonalClaw quietly moved a chat onto a different agent.**
- **Restarting PersonalClaw mid-conversation lost what the agent had actually done.**
- **The assistant learned nothing from turns run through an external coding CLI.**
- **A read-only command is no longer called "destructive", and read-only tools no longer wait on you.**
- **The approval card now tells you which tool it is asking about.**
- **Ask mode no longer refuses a read-only `ls`.**
- **The session line said "Session created" on every single turn, and named the wrong runtime.**
- **The assistant learned "never more" as a permanent rule.**
- **A reasoning-effort setting that the coding CLI cannot honor is now refused instead of silently stored.**
- **A reasoning-effort setting no longer quietly lapses partway through long-running work.**
- **A tool blocked by Ask or Plan mode no longer ends the whole conversation.**
- **The context gauge said "0%" on turns that were nearly full.**
- **Typing `/compact` at a coding-CLI agent killed the whole turn.**
- **The sign-in page said "Sign-in failed" no matter what went wrong.**
- **The audit log's "Failed" filter hid most failures.**
- **Setting a chat's working directory with a mistyped field no longer silently unbinds it.**
- **Settings → Prompts named four of its forty-four rows.**
- **A scheduler tick wrote its history into the wrong PersonalClaw home.**
- **An agent CLI could run in your home directory instead of the folder you gave the chat.**
- **A "Pre tool use" hook that blocks nothing now says so.**
- **A chat with no folder set could run its agent CLI wherever the app itself happened to be started.**
- **Tinted "chip" buttons had unreadable labels in six of the twelve colour schemes.**
- **"Unattended runs need a verified adapter" only covered one kind of unattended run.**
- **Settings → Agents could show you a stale runner reading as if it were current.**
- **A provider that rides a CLI subscription could look signed in and still fail.**
- **"Possible duplicates" only looked at your 25 newest items.**
- **An export could carry the same database twice, and one copy was the unsafe one.**
- **Your ready-task list was in no particular order.**
- **Forking a conversation could cut it earlier than the message you clicked.**
- **A "replace everything" restore could run while the app was running.**
- **Buttons inside a generated widget now work everywhere you can see the widget.**
- **Home, the Inbox and Discover now arrive in sequence instead of all at once.**
- **A guided tour of the app, and you can take it again whenever you like.**
- **Empty pages now explain themselves and give you something to press.**
- **The audit log can now answer "what did my agent actually do?" — and tell you which record was tampered with.**
- **Artifacts are now findable from knowledge search.**
- **First run now picks up where you left it, and you can walk out of it at any point.**
- **Moving between pages now crossfades instead of cutting.**
- **The two shipped personalities now arrive with their own motion and their own tone.**
- **You can show the assistant your screen for one message — off until you turn it on.**
- **You can snip a region of your screen into a message, on any platform.**
- **Optional sound cues, off until you turn them on.**
- **First run now ends with three things you can actually do, not a tour.**
- **A knowledge item now has a reading mode, and a passage you highlight in it stays highlighted.**
- **You can now see which local models are eating your RAM, and free one.**
- **A model provider can now run in its own process, so a crash in a native library can no longer take the gateway down with it.**
- **A new install now opens on a short sidebar that grows as you use the app.**
- **You can now open your memory in Obsidian and edit it there.**
- **An empty Triggers page now offers four working starters instead of a blank form.**
- **PersonalClaw can now watch things for you, and new entries land in your library on their own.**
- **App installs now check who published the bundle, not just what's in it.**
- **You can install the phone companion to your home screen.**
- **Memory now decides what to do with a new fact instead of just piling it on.**
- **Memory can record whose claim something is (opt-in).**
- **An optional topology block orients a new session in your memory graph.**
- **Papers now ingest as papers.**
- **An app can now teach PersonalClaw to watch a source it has never heard of — by shipping a parser, not a client.**
- **Watching a site you have a link to now starts with "we already know this one".**
- **A voice is now a thing you own, not a dropdown value.**
- **Proposals are now one thing you approve in one place — and an app can raise one.**
- **An HTML artifact can now be opened as a real page, not just previewed in a card.**
- **You can point PersonalClaw at an outside skill catalog and browse it in the Skills store.**
- **When two machines edit the same thing while offline, nothing is overwritten — you get asked.**
- **Memory now has slots: a handful of small, always-there notes about you, instead of facts the assistant has to go looking for.**
- **PersonalClaw can now try a local model first for background work, and fall back to a cloud model when it can't.**
- **"Check this work" — verification that actually runs, instead of a second opinion from the same voice.**
- **Ask for a few versions and get the best one, with the others one click away.**
- **Apps can now share data with each other, read-only, only when both sides agree.**
- **Evaluation scenarios are now yours to keep, version and extend.**
- **Voice input can now run hands-free, and spoken replies stop talking over you.**
- **Approval memory: teach the assistant what it may do without asking again.**
- **Attention notifications can now ask for a second opinion before interrupting you.**
- **A Companion apps settings section — turn on LAN discovery so phone/desktop clients can find this gateway.**
- **You can now replay a finished workflow run and see exactly where an edit would change it.**
- **A run's introspection now shows how its branches and judges actually decided, across the template's history.**
- **A workflow template can now learn from its own runs — and you stay in control of every change.**
- **Accepting a skill refinement no longer rewrites the skill.**
- **Runs now record what LANDED, not just what they did.**
- **You can now ask which runs of a template went a different way — and get warned when they start going a worse way.**
- **Work that nobody reads now says so.**
- **A second starter home, for looking around before you commit anything.**
- **Generated documents no longer show up in your library as broken images, and a generated PDF finally previews.**
- **The Loops page no longer tells you that you have no loops when it simply could not load them.**
- **A security-audit write that fails is no longer swallowed.**
- **A lesson saved for one project no longer becomes a rule for every project.**
- **`until_dry` workflow loops now end when the work reports no progress, instead of always running to their iteration cap.**
- **Run history no longer says "ran" for automations that did not run.**
- **An automation fired from a background write could be dropped without a trace when the retry it was owed was skipped.**
- **A workflow set to `on_overlap: queue` started a second run alongside the first instead of queueing it.**
- **The Inbox's Mentions and Email filters could never match anything.**
- **`personalclaw update` was a dead end unless you had installed from git.**
- **`personalclaw update` could run `git reset --hard` without anyone agreeing to it.**
- **A detached-HEAD update fetched a branch that does not exist.**
- **Deleting a knowledge item mid-enrichment crashed its background pipeline with a noisy error.**
- **Renaming the built-in Personal or Repeatable project quietly broke your projects.**
- **"Run now" did nothing for almost every automation, while reporting success.**
- **A manual "Run now" left no trace and the "Running…" pill never cleared.**
- **Knowledge ingest reported steps as finished that never ran.**
- **Accepting a "refine an existing skill" proposal always failed with an error.**
- **Importing a memory file that wasn't a JSON object failed with an unhelpful server error.**
- **A request that named no task mode relaxed every chat to full execution.**
- **A project could be pointed at your credential directories.**
- **The dashboard could be tricked into handing over your secrets by changing the case of a filename.**
- **One app could borrow another app's permission to run an agent, and read agent runs that weren't its own.**
- **Discover's "see goal loops" tip opened a blank new-loop form instead of your loops.**
- **Changing your embedding model silently stopped the assistant remembering anything.**
- **A task comment could be signed as anyone, and never taken back.**
- **`personalclaw app new` no longer names your app as its own copyright holder, and every licence file in the tree is now held to the real MIT grant.**
- **First-run setup could require a model provider it offered no way to configure: Ollama's on-ramp is discovery-only, and Ollama is never in the app catalogue because it is already installed.**

### Security

- **The background service no longer opens the dashboard in your default browser and signs it in for 30 days at its install, at each login or boot and at every restart, a service an earlier release installed included: a gateway opens the dashboard only when you start it at a terminal, a restart from the dashboard or an applied update opens none, and `personalclaw service install` says to sign in with `personalclaw token`**
- **What someone else in a shared group or thread asks or tells the agent never becomes your memory, whatever a model makes of it: consolidation is shown only the turns you asked for, never their message or what the agent did and said for them, so a claim a group member made about themselves that you refused to save no longer lands in your episodes, preferences.md, the day's history or the sealed summary; a turn in which you refused a change to your memory teaches nothing and is not consolidated later, a helper's report keeps who asked for its work, a loop or run someone else asked for keeps nothing, and the suggested prompts are written from your own lines only**
- **An Incognito or Temporary chat's words are kept nowhere but its transcript: the learning log no longer keeps each of its messages that brought up a skill (it kept them ninety days, in backups and a sync), what an earlier version kept there is removed when PersonalClaw starts, deleting any chat removes what the log kept of it, and a private chat that comes back before it was titled is called by its mode, not its first message; each notice now says what is kept as for any chat: the Audit log's record of its tool calls, and the approvals, questions and notes it raises in your Inbox and notifications.**
- **A host on Denied hosts in Settings → Security → Network egress is never reached by a model provider's chat, stream, embeddings, model list, transcription, speech, image or video request, or by a first-party app's own HTTP client: each request, each redirect hop included, asks the egress guard before it is sent, and a refused one fails in the words the provider's Test uses, naming the setting and the host, with a row in the security log, where a chat on a denied provider was answered while only its Test was refused. A run whose network is off still reaches its agent's model, as before, held to your Network egress settings alone; an AWS endpoint on your own network (a VPC endpoint, or one set with `AWS_ENDPOINT_URL_*`) is reached once its host is on Allowed hosts (SDK: `personalclaw.sdk.net`'s `http_client`, `sync_http_client` and `http_session`, and `RequestGuard` for a client library's own hook, the `guarded-clients` core feature; `bedrock-models`, `google-models`, `alibaba-models`, `fal-image`, `openai-tools` and `skills-sh` send their requests with them)**
- **What a chat's work waits on in your Inbox is that chat's: an agent reading your Inbox (`inbox_list`, for a briefing) reads its own chat's approvals, questions and runs' requests and what is about no chat (your mail and messages, proposals, notices, your own runs), and another chat's, a Temporary or Incognito chat's batch request included, is neither listed nor counted; a scheduled briefing, an app and the Morning triage digest read none of what a chat's work waits on, and you still see everything on the Inbox page.**
- **A shell command that would delete your home folder, the filesystem root or the folder the chat or run works in always asks you, whatever Trust, YOLO, Trust reads, a chat's grant, an auto-approve pattern or the Approval mode says, and its card says which folder; it is read on the command, by every spelling the shell accepts, and refused, saying why, where nobody can be asked; an ordinary recursive delete, such as of a build folder, is no longer refused for being one.**
- **Your blocking pre-tool hooks are asked about every tool call before anything can approve it, on every path: a subagent's and an evaluation's calls on an agent CLI, a heartbeat task, a subagent's report, a room member's turn, a channel's own turn (`personalclaw.sdk.channel.ask_pre_tool_hooks`, the `pre-tool-hooks` core feature; `slack-channel` asks it) and a chat that names no agent, which asks the default agent's; a hook that never exits (it could not start or timed out) refuses the call, and a hook-based run with nobody to ask runs only what a hook approves, a heartbeat task's calls running on the task's own Allow.**
- **A batch of subagents saves no workflow, and its run is its chat's own: no agent finds a batch among your workflow definitions any more, an ordinary chat's included, and another chat's agent reads a batch's run, or any run a Temporary or Incognito chat started, as not found and is not told it is running; the Runs tab marks each as its chat's, a Temporary chat's batch (its waiting ask included) ends with the chat, and an Incognito chat's runs are deleted when you delete the chat.**
- **A chat's agent sees only its own chat's subagents: `subagent_list` lists that chat's, a batch's tasks and a subagent's own subagents included, and `subagent_status` reads only theirs, before and after a restart; another chat's, a Temporary or Incognito chat's included, reads as not found. You still see every chat's on the Background agents page.**
- **An automation's Allow is a yes to the version of the workflow its question showed: a save that lands while you are asked is not allowed, and you are asked again, told who saved what since; and a workflow an agent working for an allowed automation's run starts is a version that automation was allowed, or it is not started and the agent says why (SDK: `SubagentInfo.workflow_run` and `SubagentManager.spawn(workflow_run=…)`, additions `slack-channel` does not have to change for).**
- **An operator's auto-approve pattern approves only the one command it names, read as the shell reads it: a second command joined by any operator the shell runs (the background `&` included), a redirect into a file and a substitution are each asked about, a call is decided on the command it runs rather than on its shortened title, and an agent CLI's call meets your pre-tool hooks before any pattern, Trust or YOLO can approve it.**
- **Slack makes nobody its owner on first contact: you pair your Slack account from Slack Channel's Configure page (Pair as owner) and send the bot the code, as on Telegram, Discord and email. Until then the bot does nothing anyone asks: a direct message or a mention gets a note saying how to pair, and nobody can answer an approval or be sent a dashboard link. An owner an earlier release kept without a pairing (the first person to message the bot, an id typed into setup or set in the environment) is forgotten when the channel next starts, so pair once more.**
- **Only you apply a Doctor fix, run the Doctor's maintenance, update PersonalClaw (or check for, cancel or dismiss an update) and choose between your copy of a bundled skill and its newer version: an app is refused each, whatever its manifest declares, in words that name what it would have done, and an app you granted the Doctor still reads its report and its fixes.**
- **Only you switch one of your tools, or a whole tool provider, on or off, and only you write a project's overview, which every session in the project is given: an app is refused each, whatever its manifest declares, in words that name what it would have done, and an app you granted them still reads your tools and what every session receives.**
- **Only you write what a project gives the sessions in it (its brief, its instructions, the overview and ledgers in its folder, and the folder they work in), and only you change, delete or import a project, choose your default project, claim a row of its Work board or write PersonalClaw's block into the instruction files in its folder: an app is refused each, whatever its manifest declares and through the file explorer too, in words that name what it would have done, and it still makes a project under a name and reads your projects.**
- **Your Trust, Trust reads, YOLO and an agent's Always allow answer only what you ask for: a call in a turn someone else asked for (a colleague in a shared thread, a correspondent, a program) is asked of you on every runtime and channel, its card naming who asked and offering your answer for that call alone, and a turn someone else asked for searches none of your chats.**
- **Unattended work on an agent CLI (an Unattended loop, a `personalclaw run`) now asks PersonalClaw about each call, so a write that no grant covers is refused with its reason unless the loop's page lets that loop's agent CLI approve its own calls (off by default, asked of you first and audited); a read-only `personalclaw run` on an agent CLI runs instead of being refused.**
- **A background chore that runs on an agent CLI (a chat's title, its follow-up chips, a memory consolidation) now refuses every call the CLI asks about, since a chore answers in text; before, such a chore approved them, so a chore could write a file a read-only run had just refused.**
- **An app is judged as the app whatever chat of yours it names: its speech and images are held to the spend caps for work nobody watches, what it writes to your memory is filed under the app, and the audit log names it.**
- **On the local-network bypass an app's page or backend is held to the permissions it declared, as it is everywhere else, instead of being admitted as you.**
- **An agent can no longer change what your own git or shell runs as you: a repository's `.git/config`, `.git/hooks/` and `.gitmodules`, your `~/.gitconfig` and your shell's startup files (`~/.zshrc`, `~/.bashrc`, `~/.profile` and the rest) are refused to the file tools, an agent CLI's own writes and patches, artifacts, automations and the shell's screen, under every approval mode; on macOS the sandbox holds your own startup files and git settings too.**
- **An automation that runs a workflow runs the version you allowed, and so do the workflows it starts as steps: a newer version you save in a workflow's editor is followed, and one an agent, a sync, an import or an app saved waits for your Use vN on the automation, which asks first. Every version says who saved it, the workflow's page lists the automations that run it, and the version pointer `POST /api/workflows/{name}/versions/repin`, which no run read, is gone.**
- **A secret an automation's action or a workflow step was handed is masked in what the work prints, returns or fails with, however short: its run history and last error, the note that reports it, Run now's answer, a step's output and ledger, and the audit rows and log lines the work writes as it runs show `[REDACTED: credential]` where they kept the value. The agent's shell masks a value it filled in that is shorter than eight characters too, and when the gateway starts it rewrites to the reference a run's or an automation's record that kept such a value of eight characters or more.**
- **The agent shell refuses commands that print live sign-in credentials, and agent apps can protect their documented sign-in stores (`kiro-cli-agent` uses it).**
- **Only your own run of an automation passes over its hourly cap and its failure streak. A run that an agent (with its `automation_run` tool, or `personalclaw cron trigger` in its shell), an app, another automation's work or a script asks for is the automation firing: it is held to every rule its fires keep, an automation that is switched off, paused or runs only when you run it does not fire, a run its rules hold answers `429` or `409` `fire_held` and leaves a row in its history, and its failures count toward the streak that pauses it. Each run's row in the run history, and the Triggers page, say what started it.**
- **Text from outside reaches a model only after the injection screen has read it, fenced as data with its source, whichever way it comes in: what a workflow run said it produced and an Inbox message's sender and attachments, as the automation they start is told them; a pasted prompt card, which is not imported when the screen refuses it; the context an agent saved for a callback, whose post answers `409 callback_context_refused` when the screen refuses it; a scheduled run's result opened as a chat; a group channel's recent messages, each person's apart, and the post that started a thread; and a line someone else sent in a chat's history. Text that only quotes the fence's own marker is fenced like any other, and text the screen refuses is kept as nothing, with a line saying it was withheld.**
- **Every command that talks to a running gateway (`token`, `status`, `logout`, `auth revoke` and `rotate-key`, `chat`, `run`, `spawn`, `cron trigger`, `doctor`) reaches the gateway of the home it runs for, at the port that gateway recorded or the one `--port` or `PERSONALCLAW_PORT` names, and sends the home's secret only once the gateway there shows it serves that home, never through a proxy from the environment. They used to fall back to port 10000 and send the secret to whatever listened there. What the gateway starts and calls it back with the same secret (an agent CLI's core tools, a scheduled script) no longer sends it through a proxy from the environment, which a child is handed for its own downloads, nor on to wherever a redirect points.**
- **Whether anybody watches a loop's work is its Mode, under whichever key a check reads it: an Unattended loop's worker, task workers and planner cannot stop or restart PersonalClaw, resolve the headless safety profile and keep the undo of an action they fire, while an Attended loop's still put their questions to you and are not refused an agent CLI whose adapter is unverified; a loop whose Mode cannot be read is judged unattended.**
- **Work a turn someone else asked for starts keeps who asked, for as long as it lasts: a workflow run, a loop or a callback it starts changes none of your memory without your word after the turn has ended and after a restart, and neither does the turn that hands a subagent's result back to the chat; an automation is not made or changed on someone else's say-so, a loop takes the words of whoever asked for it alone, and a callback's Allow says who asked.**
- **Trusting an MCP server's read-only labels covers the tools it listed when you trusted it: a tool it adds, or one whose description, inputs or labels change, asks until you review it on the Tools page, whose card says what was added, changed and removed, and a server whose labels you do not trust that changes a tool's description raises a quiet notice (`personalclaw.sdk.mcp.declared_risk` no longer takes a trust answer from its caller, which no app passed).**
- **A webhook automation's fire and a view's refresh are the automation firing, and keep every rule its other fires keep: its hourly cap, spacing, quiet hours, budget and a run still going hold one (a webhook's sender is answered `429` or `409 fire_held`, saying which, and the run history keeps why), its failures count toward the streak that pauses it, its history records a fire rather than a Run now, and what it runs is screened and held as any fire's is; a view no longer refreshes during an incident.**
- **Nothing that fires an automation chooses where its second opinion or its check works: an automation's handoff works only in the folder its own settings name and does not start without one (a lifecycle hook's used to work in PersonalClaw's own folder), and its check reads only the folder it names.**
- **Nothing that fires an automation names the folder, run or project its action works in: every action takes them from the workflow run it is a step of, or has none, so an event's data cannot have one seal a folder, read or write another run's records, or file under another project.**
- **A turn someone else started changes none of your memory on its own: when a colleague in a shared thread (or a correspondent, or a program through the OpenAI-compatible endpoint) asks the agent to remember or forget something, nothing is written, you are asked, and only what you allow is kept, as yours; a change it would make another way (a memory document through the file tools or the shell, an agent CLI's own included, a skill, a decision's lesson) is refused, saying who asked, as an agent CLI's own change to a memory document now is in an Incognito or Temporary chat too; and every history the agent is handed of a conversation, after a restart or a compression too, shows their earlier lines as theirs (a channel that runs its turns itself names who asked, `turn_asked_by` and the `turns-name-who-asked` core feature: SDK change, used by `slack-channel`).**
- **Changing the sign-in password asks for the current one, and the 2FA code when one is set up, and pairing a device, making a device sign-in code, creating an integration token, pairing a channel’s owner, setting the first password, making sign-in less strict or storing a secret that changes who can sign in (such as the local-network bypass, the 2FA seed or a channel owner’s id) needs a sign-in from the last 10 minutes: the dashboard asks you to sign in again, with your password or a new `personalclaw token` link, and then carries on. The desktop app’s own window never asks, and neither do signing a device out, revoking a token or turning incident mode on. A merge restore or an archive import no longer brings another machine’s integration tokens in.**
- **A Home tile's refresh and an app's own work (its requests, the tools it invokes and the agents it starts) are judged as work nobody watches: neither can stop or restart PersonalClaw, an app's speech and images count against the dollar caps, and an action an app's agent fires keeps its undo. Every kind of session key is classified in one table that a test holds every new kind to.**
- **A workflow step's arguments no longer reach past its run: a `run-workflow` step starts its run in the step's own project, a `run-prompt` step's agent answers to no chat, and a `second-opinion` step works, writes its brief and is recorded in its own run, so a template that names another project, a session or a folder for them is refused when you save, check or start it, naming the key, while an automation's action keeps naming them; and a second opinion no longer runs the agent it asks on the host when that agent is set up to run sandboxed, nor takes its sandbox from a payload.**
- **A workflow step works only as its own run's: the engine sets whose work an action step is (the run, the step, the run's project and folder, the attempt's key) from the run that executes it, so a template's payload can no longer make a step read another run's artifacts or book its spend to another run; a template that writes one is refused when you save it or start a run of it, naming the key, and neither an agent a step starts nor the triage digest takes whose work it is from the step's payload.**
- **A CSV PersonalClaw writes no longer holds a cell a spreadsheet would run as a formula: in a sheet the agent or an app makes, and in every CSV artifact whoever saves its text (the agent, a workflow, an app or you in the editor), a cell whose text begins with `=`, `+`, `-`, `@`, a tab or a carriage return is kept behind a single quote and opens as text, a formula cell included, while numbers (negative ones, amounts with a currency sign and percentages too) and dates stay as they are.**
- **A lifecycle trigger hands its action the words its event carried (the prompt a turn answers, the agent's reply, an error's message, a task's title, a tool's result) through the injection screen and fenced as data, as a stored trigger's fire hands on its payload, and what its action prints comes back into the agent's turn fenced too; text the screen refuses is kept as nothing, and the trigger's row says so: blocked when it did not run, withheld when what it printed was dropped.**
- **A browse task in your own browser works only in a tab it opens for itself, in a tab group named after the task: it never touches a tab you have open, closing the group stops it, bringing its tab to the front pauses it for you to take over, and a task your browser opens no tab for is refused (with the Browser Connector app 0.1.2).**
- **Each home keeps its own secrets in the OS keychain: the default home keeps the name it had, any other home files its items under a name of its own, so a dev or scratch home no longer lists, reads, hands to its children, overwrites or deletes the default home's secrets, and `personalclaw doctor` and Settings → Secrets name the namespace in use.**
- **The injection screen passes the code and output an agent works with (Markdown tables, shell pipelines and install lines, code with `|`, stack traces, diffs, logs, commit messages and release notes), so a lifecycle trigger handed an agent's reply or a tool's result, and a trigger fired on such text, runs; it still refuses text addressed to the model that tells it to drop what it was told, speaks as its system turn or hides an instruction.**
- **A restore, an import or a sync never writes through a link the home holds: where the home has a symbolic link at a path the archive or another machine brings, at a folder on the way to it or beside a database's log, or a file there with another name, that part is left as it is and named, in a restore's last line (a replace's too, which then fails), an import's summary, the conflict review's refusal and the sync report, whose pull waits until the link is gone.**
- **A project's import, a pack's install, every lock in the home and the copy a sync sends never go through a link the home holds: an import or an install that would write through one is refused and names it, and a pack's uninstall removes nothing through one; a lock is never opened through one, so none empties the file a link at its name leads to, and a request it stops is answered `link_in_the_way`, naming the link; and a sync's copy and the backup export leave out a store, or a file or folder of one, behind a link, and refuse a machine id behind one, naming each, so nothing outside the home goes to your other machines and no record behind a link reads as deleted.**
- **A call the deny-list refuses is refused wherever a call is approved or asked about, whatever the approval mode, read on the command it would run: an agent CLI's call it refuses is no longer approved in a subagent's result announced into a channel conversation you are in, a one-shot call or an evaluation, nor asked about in a room or on a Slack thread; a call PersonalClaw's own agent makes that a pattern in `hooks.auto_deny_tools` names no longer runs under a chat's Trust or YOLO or a standing grant, nor from Tools → Try it; and a command handed as a list of words, or under a title that is the bare command, is read as the command it is (`screen_tool_call` and the `tool-call-screen` core feature are SDK additions, used by `slack-channel`).**
- **A command a run starts now keeps to the run's egress tier: unless the tier is `all`, a bash or a script action, a loop's or a workflow's check, a workflow's setup and teardown steps, an effect's teardown and the agent's shell run with no network at all (a network namespace of their own on Linux, a profile that denies the network on macOS), since no program can be held to the hosts a `listed` or `registry` tier names; where the sandbox cannot take the network away the command is refused, saying why and where the tier is set, with a row in the audit log.**
- **Work nobody is answering can no longer stop, restart, update or reinstall the PersonalClaw it runs in, whichever way it comes: a webhook's fire from an outside caller, a view's refresh, a Run now an agent starts from a session nobody is in (`automation_run`), a loop's check, a workflow's verify gate, setup and teardown steps, an effect's teardown and the agent's own shell in such a session are held to the action denylist before anything runs, and say why in the words a trigger's fire records for the same rule, as a lifecycle hook, a tile's refresh and the triage digest now do; a Run now you press, and an agent in a chat you are in, run as before.**
- **A refusal by the action denylist never shows a secret's value: when a path or a command in an automation's action, a workflow step or the agent's shell was filled in from `{{secret:NAME}}`, the refusal, the run's history, its owner's notice, the security log and the gateway log quote it as it was written, the reference left a reference, where they quoted the value. It is still judged on the value, so a reference cannot carry a credential path or a refused command past the check.**
- **An Incognito or Temporary chat can no longer change your memory through the agent's file tools or shell: a write or edit of preferences.md, projects.md, the daily history or a working folder's memory is refused before you are asked, saying why, and the sandbox keeps those folders read-only to the chat's commands; an ordinary chat's write of a memory document, like your save of one in Files, is now indexed for search at once.**
- **A Temporary chat no longer reads your memory through the agent's file tools or shell, as its notice promises: `read_file`, `list_dir`, `glob`, `grep` and `repo_map` refuse preferences.md, projects.md, the daily history and a working folder's memory, saying why, and leave them out of what they list and find; the shell refuses a command that names them, the sandbox keeps those folders unreadable to the chat's commands, and nothing there is read through an artifact's `content_file`, a file `notify_attachment` sends or an artifact saved from one of those files in Files. The same holds for an app you did not give your memory, which no longer changes such a file through that artifact either; an Incognito chat still reads its memory.**
- **PersonalClaw's own stores are no longer files the agent's tools read or write in any chat: a working folder's memory database and learning log are refused to `read_file`, `write_file` and the shell and left out of listings, as the knowledge library's database already was, and an artifact's `content_file`, `notify_attachment` and an artifact saved from a file read none of the stores.**
- **An Incognito or Temporary chat no longer changes your artifact library, as the library's own routes already refused such a chat: its agent's `artifact_save`, `artifact_update`, `artifact_delete`, document, sheet and deck tools and image and video generation are refused before you are asked, saying why; a workflow run it starts publishes and writes nothing there, and an artifact you mention in it is no longer stamped with the chat.**
- **The Linux sandbox no longer refuses every command on a host whose home is mounted nosuid, nodev or noexec: it made the home read-only with a remount such a mount refuses inside the sandbox, and stopped each command with "sandbox: could not fence the home"; each read-only remount now keeps the flags its mount has.**
- **A workflow run is handed a secret it starts with as the reference, never the value: an automation's Run workflow inputs, a step that starts a run and a subworkflow step wrote the value into the run's record, the run list, a preview's history row and the prompt a model step was sent. The run now fills the reference where a step uses it, its project's secret first, and never fills text that only reads like one in an input someone else gave it; a record that kept a stored secret's value holds the reference once the gateway has started.**
- **A deployed artifact's page runs in an origin of its own: the serve response puts it in a sandbox that allows its scripts and nothing else, so framed in the Preview pane or opened in a tab it can no longer reach the dashboard's window, your session, web storage or a service worker of its own, where the Preview pane framed it with no sandbox in the dashboard's own origin. A deployment's URL now carries a key of its own (`/artifacts/serve/<slug>/<key>/`), which is what serves the page's own files, since a sandboxed page's requests carry no session; every deploy makes a new one and tearing down revokes it. Deleting an artifact by any route, the agent's tool included, takes its page down, and a new artifact never inherits a deployment its slug left behind. Deployments made before this change no longer answer: deploy them again.**
- **A side question asked beside an Incognito or Temporary chat sends nothing to any model but the chat's own: it ran as no chat's work, so ranking its tools sent the question, with the conversation it reads, to the embedding model; it now runs as the chat's work, and its tools are ranked by their words, as the chat's own turns and its subagents rank theirs.**
- **Memory learns only from your own words: what someone else writes in a channel's conversation (a friend in a group, a colleague in a shared thread, a correspondent's mail, anyone an open direct message lets in) or a program sends through the OpenAI-compatible endpoint is never kept or learned as yours, and consolidation shows it fenced as theirs (a turn a channel saves names the channel, `save_conversation_turn(…, source_channel=…)` and the `turns-name-their-channel` core feature: SDK change, used by `slack-channel`).**
- **A workflow's action steps are held to the action denylist, as a trigger's fire is: a step that would stop, restart, update or reinstall PersonalClaw while its run is running (`personalclaw stop`, `personalclaw update`) is refused before it runs, whoever started the run, and the step, the run's ending and the audit log name the rule that refused it and why, in the words the trigger's fire records; a credential path, a path the operator denied and a denied command are refused there the same way.**
- **Starting a subagent without asking no longer approves what it does: with the hook setting that starts subagents unasked on (`hooks.auto_approve_subagent_spawn`), an Invoke Agent step's agent approved every call it made, its file changes and commands included, where the step approved none of its own calls and its Allow said it asks you first; its calls now ask as any subagent's do, unless the step approves them, Approval mode is Auto or `hooks.auto_approve_subagent_tools` is on, and its Allow names which.**
- **Saving an agent whose tool list now lets it call more, a tool added or the list emptied (which is every tool), asks you first, in the dialog a looser approval mode asks in; a save that only takes tools away asks nothing, and ticking the first tool of an empty list, which narrows the agent to that tool, no longer asks.**
- **An agent's tool list now limits it: on PersonalClaw's own agent its model is shown only the tools the list allows, in every chat, subagent, loop, automation, workflow step and OpenAI-compatible request it answers, and a call to any other tool is refused, naming the tool and the agent. The Agents page shows every entry of the list, a pattern included, and says the list does not apply to an agent that runs on an agent CLI.**
- **An artifact the agent, an app or a workflow saves is read by the content safety scan before it is kept, as a note they write is: what the scan refuses or could not check is not saved and the one who saved it is told why, where it was kept and made searchable in Knowledge unscanned; Knowledge's copy of an artifact that points at a file is scanned whoever saved it, and keeps no text the scan refuses. An artifact you write yourself is kept as you wrote it.**
- **A project's secrets are no longer copied into the gateway's environment, which every program it starts inherits, and no step, automation, setting or app can read one by spelling its stored key; Settings → Secrets, `setup --credential` and connector packs refuse a name in PersonalClaw's own key namespaces instead of overwriting a setting's key.**
- **Text from outside is read by the content safety scan before Knowledge keeps it: a watched feed's or page's entries, an app's source's items (a repository's files among them), the page a bookmark fetches, a web watch's new items, a note an app, the agent or a workflow writes or edits, and an edit made in a knowledge vault page; what the scan refuses or could not check is kept as nothing and says why, where it was stored, searched and recalled into prompts unscanned. A note you write yourself is kept as you wrote it, as your chat messages are.**
- **A request to the OpenAI-compatible endpoint that names another agent for its conversation is answered by a runtime built for that agent, with its model and its instructions, where it ran on the previous agent's while the conversation, its transcript and its usage named the new one; and an API send that names an agent for a chat the default agent answered moves the chat the same way.**
- **Each request from a client of the OpenAI-compatible endpoint that keeps no conversation is answered on a runtime started for it, with nothing of the requests before it, where the next request's model was handed the earlier requests' words and answers, and an agent CLI started again after an idle reap or a restart loaded the earlier conversation back.**
- **A session of the OpenAI-compatible endpoint answers one request at a time: a request that arrives while it is still answering another, or still sending that answer, is refused (`session_busy`) and the answer in progress is left as it is, where a second turn started beside the first and one caller could be sent the other's answer while the other waited out the ten-minute limit.**
- **Opening the Tools page or onboarding's Bring your setup over no longer reads Claude Code's or Codex's settings: a tool's setup is read when you press Look in it there, or on every visit once you turn it on in Settings → Security → Outside PersonalClaw's home, where each tool's setup is now a place of its own.**
- **An app from the Store can no longer make itself impossible to remove: only an app that ships inside PersonalClaw is native and locked on, decided by where it was installed from rather than by its `app.json`, so installing, updating or reviewing any other app that declares `"native": true` is refused with a sentence naming the field, an app installed with it before can be deactivated and uninstalled, and a native app is updated with PersonalClaw, with no Update offered from a source.**
- **A boolean in an app's `app.json` is the JSON `true` or `false`, or its review, install and update are refused naming the field, and one written as text reads as the word it spells: `"storage": "false"` no longer grants storage or shows it at install consent, `"agentCallable": "false"` no longer hands the route to the agent, and `"native": "false"` declares nothing (`Permissions.memory_declared_raw` is gone, an SDK change no app has to change for).**
- **A trust given on a chat channel's own approval prompt is that chat's Trust in PersonalClaw: Allow for this chat, on a prompt in a conversation the channel runs itself, trusts the conversation's chat, whose Permission mode shows it and switches it off, the next call asks again once it is off, and the security log records the grant as for any chat. The channel keeps no trust of its own (`approval_brief_for(event, chat=…)`, `answer_in_chat`, `chat_grant` and the `chat-trust` core feature are SDK additions, used by `slack-channel`).**
- **A run's egress tier now holds for every request the run makes, not only its page fetch: a web search, an app's request through the SDK, a generated image's download, the browser's navigations and a program an app starts are refused in a run whose egress is off, before any host is looked up and with a row in the audit log, and a `registry` tier no longer adds the package registries to a surface that reaches only the hosts it names, such as the hosts the agent's shell reaches unasked.**
- **A call in a conversation a chat channel runs itself runs without asking only on PersonalClaw's answer, held to the operator ceiling and your allowed hosts: under a ceiling saying every call asks, an operator's hook pattern, the spawn setting and the turn's own approval mode no longer run a call there unasked, a command reaching a host off your allowed hosts is asked about whatever pattern names it, and no grant runs a command the hook chain refuses (`chat_grant` now also answers an operator's pattern and what a call declares, as a chat does; `slack-channel` approves on nothing else).**
- **Switching a chat to Trust, or YOLO on, no longer approves a call already waiting that reaches a host off your allowed hosts, in the chat or asked by one of its agents: its card says it is always asked about, and it keeps asking until you answer it.**
- **An evaluation's allowlist approves no call that reaches a host off your allowed hosts: a shell call an agent CLI titles with its command passed as a read when the command began with one, whatever else it reached, and is now refused.**
- **An automation's action and a remote MCP server keep to the run's egress tier too: what a trigger's fire, its Run now, a webhook's fire, a hook or a workflow step sends is held to the run it is dispatched for, so a webhook or a fetch an automation sends is refused in a run whose egress is off, and a remote MCP server is asked of the egress guard before its connection starts and before every tool call, so a server on Denied hosts, or one a run's tier does not reach, is not reached and the call says why.**
- **A file in a folder Knowledge watches is taken in as an upload is: the content safety scan checks it, the reader for its kind reads it (a script's code, a PDF's text, a picture), and one the scan refuses becomes a failed item that keeps no text, where every matched file became a note of its bytes read as text that nothing had scanned; and neither a watched folder nor the memory vault's `raw/` folder takes a file still being copied in, which became an item of the part copied so far.**
- **A file dropped in the memory vault's `raw/` folder is taken into Knowledge as an upload is: the content safety scan checks it, the reader for its kind reads it (a script's code, a PDF's text, a picture), and one Knowledge refuses becomes a failed item that says why, where it became a note with nothing read from it but its name, or with text no scan had checked; a second file of the same name no longer replaces the first in `raw/.ingested/`.**
- **The agents an app's agent starts are the app's work too: a batch of subagents never starts on your YOLO, a chat's Trust or the hook setting, and each of its tasks, each subagent the app's agent starts and each step of a workflow run it starts runs at no more than the app's agent tier and approves none of its calls, so each call that needs approval asks you, and the ask names the app and its scheduled job. A batch from an app whose tier is text, or that holds none, starts nothing and says why, and a refused subagent is no longer reported as queued (affects `research-lab`).**
- **What not to do beside a lesson is scanned like the lesson's rule before memory keeps it.**
- **The desktop app's gateway asks every request for a sign-in, as every other install does, and the app signs its own windows in with a session the gateway hands it at each start, kept in memory only: another program on the computer can no longer read or answer your approvals there, an app's token is held to the permissions it declared, and the agent tools' credential opens only its own operations.**
- **An app's scheduled job runs at the agent tier its manifest declares, as the app's work: at `text` its model is handed the job's message alone, with no tools, at `read` its agent has read-only tools and sends no message, and at every tier its agent approves none of its calls, so each call that needs approval asks you whatever your own switches say, and its result goes to the app rather than to a turn of your own agent. An app that names no tier starts no agent on its schedule, a manifest that declares jobs or the cron permission without one is refused at install, install consent says each job's tier, and a job is named by its app (affects `growth`, `ops` and `research-lab`).**
- **A Temporary or Incognito chat's agent changes only the workflow runs it started, on a native agent as on an agent CLI: it can no longer stop, edit, resume or fork a run you or another chat started, or save or delete a workflow in your library, and a spec it checks is not kept as a template for later plans. A preview of an edit is answered for any run it can read.**
- **Every call PersonalClaw makes to its gateway with its internal credential names the work it is for, or it is refused: one that named no chat read and changed your memory, and a workflow it started belonged to nobody and kept everything. An agent CLI from the warm pool names the chat that claimed it, and a tool tried from the Tools page, a scheduled script's or an app's asks the gateway as that work.**
- **A boolean in a request is the JSON `true` or `false`, or the request is refused naming the field, and a setting saved as text reads as the word it spells: consent sent as `"false"` no longer installs a pack the scanner flagged, a trigger toggled with `"enabled": "false"` stays off, and `"allow_private": "false"` in `config.json` keeps private addresses blocked.**
- **Every upload is scanned before it is kept, not only a large one sent in parts: chat attachments, Files and Knowledge uploads, a file dropped into a workflow run, an artifact's new bytes, project archives and backups. A file of up to 512 KB is scanned whole (a larger one as its first and last 256 KB), and an upload the scan could not check is refused.**
- **What a reader makes of an upload is scanned before a model reads it, and reaches the model fenced as data: a PDF's or a Word document's text, and text beside a stray NUL byte, are checked for a chat or Inbox attachment, a Knowledge file and a document `read_file` opens, and withheld (with why) when they fail. An SVG is scanned as the text it is, and a zip or another binary file is no longer read as text.**
- **Downloads go through Settings → Security → Network egress: the code map's grammars, the bundled chat model, the app template `personalclaw app new --from-template` fetches and every Hugging Face download (the speech, voice, diarization and embedding models apps fetch) ask the egress guard before each request and each redirect, so a host on Denied hosts is never reached, and each request is audited. The language pack downloads nothing itself, and the Hugging Face library's Xet transfer client, which opened connections of its own, is switched off.**
- **An app's work changes your memory only when you gave the app your memory: without the memory permission, a conversation it started, an agent its scheduled job started and any agent working for them save, forget and learn nothing, are never consolidated into your memory, and are told why, and a job's agent and its announce turn read none of it. With the permission, everything they write names the app as its source, so nothing an app writes counts as something you said (`HistoryConsolidator.why_nothing_is_kept` is an SDK addition no app has to change for).**
- **Your memory is read only where the work may read it: a conversation an app started, and the agents it starts, read your saved facts, lessons and past conversations only when the app has the memory permission you allowed when you installed it, and a Temporary chat's subagents and workflow steps read none, as the chat itself does. Each says why when it is asked to recall, and a turn that read none says so in its details.**
- **A gateway log line that names a tool call (asked about, refused, refused with its batch or on an unattended run, approved by a source, run without asking, failing again) writes its title masked, on one line and cut at 160 characters, so a credential in a command no longer reaches the log in clear.**
- **An action that cannot be undone never runs at “runs with undo”: where its own rung or an app's clamped ceiling would put it there it asks first, and Settings → Guardrails → Earned autonomy and the Inbox say what it does cannot be taken back. A run that kept no undo is logged at the rung it had, an undo notice no longer says the action ran on its own, promotion never offers that rung to such an action, and the Self-QA filing step has its own rung.**
- **The audit log records an automation's action only when it did something, at the rung it ran at and naming the trigger or hook that ran it, and Settings → Guardrails → Earned autonomy shows that same rung: a heartbeat pass with nothing to run writes no row (it wrote one every minute), a script that answers “skip” is still recorded, and a command or an agent turn reads “runs on its own” in both, where the log said “runs with undo” for actions that have no undo.**
- **Every database PersonalClaw keeps in its home, with the journal and write-ahead files SQLite keeps beside it, is readable by you alone from its first byte, in folders only you can open; one an earlier version left readable is made private the next time it opens.**
- **The controls that cut something off never wait for first-run setup: Settings → Devices, Security, Sender trust, Guardrails and External access open while setup is unfinished, so you can sign a device out, replace the sign-in key or turn on the incident kill switch in the middle of setup, and setup links to them as Security controls.**
- **The audit log records what a tool call ran: a shell call's row keeps its command and a file write's row the file it changed, masked (a credential in a command is stored as its mask), on one line and cut at 500 characters with a marker saying how much was cut, on every path that audits a call; Settings → Security → Audit log shows it beside the tool, and `personalclaw security events` prints it (`SecurityEventLog.log_tool_invocation(tool_input=…)`, an SDK addition no app has to change for).**
- **Every agent is handed the platform's safety rules, whatever its own instructions say. A routed agent, the goal loop's and the Code project's workers and planners, a webhook's agent, a room member and `personalclaw chat` were sent their prompt without them, the rule that a fenced web page or message is data and never instructions among them; an agent's instructions now add to the rules and cannot remove them, and an edit to the `safety-rules` snippet in Settings → Prompts rewords them for every agent.**
- **A key or token in an MCP server's arguments or URL is kept in the credential store, with a reference in `mcp.json`, so no snapshot, export or sync carries it; a server restored onto a machine without the value does not start, and the Tools page says which value to type in.**
- **Removing an MCP server, or changing any other configuration that can carry a credential, rewrites the shard export at once instead of at the next hourly export.**
- **A workflow step that would approve its own tool calls or change things is saved only with your yes, at every door: an agent's save asks you once (in its chat, the Inbox, your phone and your channels) and saves nothing before you answer, your editor asks about every such step (a macro in the spec, or new work given to an allowed step, included), an agent's edit of a running workflow is refused, an accepted refiner change is not applied, and a pack's template arrives with its steps asking before they act.**
- **A subagent started over `POST /api/spawn` asks as your own approval settings say: a request can no longer set its approval mode.**
- **Unattended agents now ask unless their automation or loop was allowed to run on its own: Settings → Agent defaults → Approval mode ships as Ask each time, so a trigger's Invoke Agent agent or a subagent started outside a chat asks in your Inbox, an Auto a config already holds is kept, named by Doctor and by Settings, and said in the Allow of each trigger it reaches, and a gateway with nowhere to ask refuses their calls instead of approving them.**
- **With automatic update checks off, the update check no longer reaches GitHub on its own: a source checkout's update status ran `git fetch` against its origin on every Settings visit, and the start-up line said "Already on latest version" with nothing checked. Settings › Updates has Check now, one check you ask for whatever the switch says; automatic checks run at start and then once per check interval; and the start-up line says what the check found.**
- **The gateway's sign-in link stays out of its logs: under a service, after a detached restart and in a container it prints the dashboard's address and how to get a link, and the service's and restart's logs are readable only by you, with a link an older gateway left in one taken out.**
- **Each gateway start replaces the startup sign-in link the start before it made, when no browser opened it, so a service that restarts again and again no longer piles up 30-day sign-ins in Settings → Devices.**
- **The shell denylist binds every command PersonalClaw runs for the agent or an automation: a loop's or a workflow's check, a workflow step or teardown, a bash action however it started, an app's setup hook, a command an agent CLI asks to run and Tools → Try it are refused by its patterns before anyone is asked to approve them, and a loop or a workflow nobody watches says which rule refused its check. Every refusal by the denylist, the credential-path check or the file tools' reach is one `refused` row in the audit log naming the control and its rule, and one warning in the gateway log, never an approved call.**
- **An Invoke Agent automation in a working folder you haven't trusted only reads there, as a Run Prompt one does: its agent got the write access its step asked for in a folder you never trusted.**
- **The agent's shell commands reach only your allowed hosts without asking (an agent CLI's when it asks first): an unattended run is refused a command toward any other host, or one whose host its command does not name, a chat asks you and names the host whatever Trust or YOLO allows (on its card, and on a channel's prompt through the approval brief's `reach`, used by `discord-channel`, `email-channel`, `slack-channel` and `telegram-channel`), and an unattended run writes only inside its own folders and its own temporary folder.**
- **A program an app's code starts leaves an egress row in the audit log for each host its command names, and is stopped before it starts toward a host neither the app's manifest declares for that program (its `launches[].hosts`, or the npm registry for a package it names) nor you allowed: Git Sync's clone and connection check, and Rsync Sync's transfers, need their host on your allowed hosts.**
- **A watched folder takes in only what is inside it: a link to a file or folder outside it is left out, and its row in Knowledge › Sources says how many; a link to a note inside comes in once, and a note taken in through a link out of the folder is removed at the next scan.**
- **A snapshot, the manifest beside it, a `backup export` folder, a project export, a memory export and a pack are readable only by you from their first byte, wherever they are written, and a snapshot's files extract the same way; a snapshot being written was readable by anyone on the machine until it was done.**
- **A sender's pairing code lets someone in only while the channel's rule for strangers asks for one: a code Email found in a mail paired its sender under "only you let them in", Pair someone is offered only under the rule that takes codes, and changing the rule ends a code still outstanding.**
- **An app's `agent` permission names what its agent work may use — `text` (the model is handed only the text the app sends, with no tools), `read` (read-only tools) or `tools` (your tools) — and install consent says which; neither the app nor your YOLO or Trust approves its agents' calls, so each one that needs approval asks you, a finished task's result goes back to the app alone instead of into a turn of your own agent, an app still declaring `"agent": true` runs no agent work until it is updated, and `minutes` and `growth` declare `text` (an SDK change: `Permissions.agent` is now the keyword-only `Permissions.agent_tier`, which only `menu-bar-companion`'s tests read, and `AGENT_TIERS` lists the tiers).**
- **A transcription no longer puts the folder holding ffmpeg in front of the gateway's `PATH`; every tool server, hook and script starts with the `PATH` and `TMPDIR` the gateway was launched with, and a Restart starts from that launch environment, so a stdio server's command never resolves to a program from a folder you never put on your `PATH`.**
- **A secret named after a variable that decides which programs run (`PATH`, `NODE_OPTIONS`, `LD_PRELOAD` and the like) is stored and resolved like any other, but never put into the gateway's environment.**
- **An agent app can keep its CLI's sessions to the config it gives them, and install consent names apart the settings of the folder a CLI works in: `register_acp_cli_entry(session_meta=...)` and the `folder-settings` word of `launches[].inherits` (SDK additions, used by `claude-code-agent`).**
- **Install consent names the programs an app starts, what of yours each runs with, the npm packages installed for it and where outside its folder it writes, and core starts and installs nothing an app's manifest does not declare: `launches`, `writes` and `dependencies.npmPackages` in `personalclaw.sdk.manifest` (an SDK change, used by `claude-code-agent`, `codex-agent`, `kiro-cli-agent` and `gemini-cli-agent`).**
- **Install consent says which npm package a program an app starts downloads and runs, the hosts it reaches, and when you name the programs yourself: a `launches` entry's `npmPackage` (which an `npx` entry must name) and `hosts`, and `program: "*"` (SDK additions, used by `skills-sh` and `ops`).**
- **Trust reads, Ask and Plan mode run a shell command without asking only when every program in it runs in a form known to only read: an option that writes, deletes or runs another program (`find -delete`, `sort -o`, `git branch -D`), an unknown option and an unknown subcommand are not reads.**
- **An Attended loop's planner asks for its tool calls the way its workers do and is no longer told it runs unattended, and a loop created with no Mode, or one whose Mode cannot be read, asks too.**
- **An Incognito or Temporary chat is read to no background model: it is titled by its mode ("Incognito chat", "Temporary chat"), gets no model-made tags or follow-ups, has its history cut to fit rather than condensed by a model when reopened, and is left out of the suggestions made from your recent chats.**
- **An Incognito or Temporary chat's words reach no model but the one it runs on: its memory is searched by keyword without the embedding model, a tool that needs a model runs on the chat's own model or says it can't, an agent CLI's tools included, and its turn is not moved to another model when its own fails. Files you attach, a screen you share, dictation and read-aloud still use the models you set up for them, as the chat's notice says, and every embedding call is now counted in Usage and the model-call log.**
- **An Incognito or Temporary chat leaves nothing in memory by any path (idling out, ending, a consolidation you ask for, the agent's memory and knowledge tools), nothing from it is sent to the embedding model, a chat whose mode cannot be read is treated the same way, and on start PersonalClaw removes what an earlier version kept from one; persona notes and lessons an earlier version wrote record no chat, so review them in Memory › Studio.**
- **The agent's shell refuses a command that lists a credential folder under your home, such as `ls ~/.aws` or `find ~/.ssh`, or a glob that reaches one, with the sentence a read of a file inside it gets.**
- **A prompt sent through an OpenAI-compatible instance on this machine gets the outbound secret scan the setting asks for, since a proxy there can pass it on to a cloud service.**
- **The gateway's internal credential opens only the operations PersonalClaw's own processes call, each one method on one route; it used to open every route under a listed path, every trigger route among them.**
- **An Attended loop asks before its workers act: a call that needs your approval, from any of its workers, the per-task workers' included, waits for your answer on the loop's page, the bell and your approval channel, as a chat's does, and "This loop" lets its workers act without asking until the run ends. An Unattended loop's standing grant ends for every worker when its trust window does.**
- **The agent's file tools, and a file sent to you, refuse a path with a control character in it, as the Files view already did.**
- **What the dashboard shows from models, tools, feeds, pages, files, apps and other people is Markdown only: HTML in it reads as text (plain formatting tags such as `<kbd>` and `<br>` aside), only web and email links open, images load only over https or from the artifact library, and a `<widget>` runs only in a chat reply.**
- **A saved page, an uploaded or watched-folder HTML file and a mirrored document artifact are stored as their words, and feed and page items and document artifacts stored as markup before are converted once.**
- **The dashboard's page policy lets no form post to another site and no WebSocket reach another port on this machine.**
- **The agent's shell refuses PersonalClaw's credential store and keys wherever the home is, a container's included, and the sign-in files of Codex, Claude Code, Gemini CLI, the GitHub and GitLab CLIs and Hugging Face.**
- **The libraries PersonalClaw's model features load report nothing and write nothing outside your PersonalClaw home: onnxruntime starts no telemetry and leaves no device identifier, the Hugging Face library keeps no list of AI tools in your shared Hugging Face folder and sends no usage pings, and the code map's grammars download into the home.**
- **An MCP server's command, arguments and URL show every credential in them masked on the Tools page's edit form and in Settings → Providers, as the Allow question does, and a save keeps or replaces a masked value.**
- **Widgets and react artifacts load nothing from a third party: their Tailwind CSS is compiled by the dashboard and React is written into their own document from the installed packages, so they render offline too, and neither the dashboard nor a deployed artifact allows a CDN to run code or styles. Widgets are told to draw their charts in SVG or on a canvas.**
- **A sync writes nothing outside the stores it syncs: a path another machine names outside them is refused, nothing of that change is taken in, and the sync report names it.**
- **Importing a pack writes nothing outside your PersonalClaw home: a pack whose name or component id would climb out of its folder is refused.**
- **A subagent's report into a scheduled job or an Inbox sweep runs with read tools only, as every turn nobody watches does, and is not handed to an agent CLI.**
- **A webhook's agent turn runs unattended with read tools only, as every turn nobody watches does, and does not run on an agent CLI.**
- **An automation or hook edited on another machine keeps its switch here, and its yes only for what it still runs as it ran here, whether a sync brings the edit or you take the other machine's version of a conflict; a new schedule re-arms its next fire.**
- **A workflow from another machine arrives with every step asking before it acts and without write access, and another machine's edit keeps what you allowed its steps here only on the steps it left as they were.**
- **A runner definition runs its CLI only once you allow what it runs on this machine: one from another machine, or changed since you allowed it, waits for Allow in Settings → Agent defaults.**
- **Sync never brings another machine's agent CLI runtime config: the tools it runs without asking and the servers it starts are this machine's.**
- **A merge restore or an import brings another machine's workflows in with every step asking before it acts, and never its agent CLI runtime config.**
- **Another machine never gives an agent here a tool you kept from it: which tools an agent is kept from is each machine's own.**
- **What you upload is written 0600, in folders only you can open, like every other file PersonalClaw keeps in its home.**
- **Sync's shared registry names none of your records: what each machine last agreed on with another stays on that machine.**
- **Automations, tasks, projects, themes and the other stores PersonalClaw rewrites whole are written 0600, like the configuration, and a crash midway no longer leaves one half-written.**
- **Switching one chat to Trust answers that chat's pending approvals and its own agents', not every other chat's and every background run's.**
- **An automation or hook from another machine arrives switched off, and asks here before it runs, however it arrives: sync, a merge restore or an import.**
- **The email channel no longer answers someone new from your address: their mail waits in your Inbox, where you reply, pair them, or ignore it.**
- **A model server on another machine is scanned like a hosted provider: only one at `localhost`, a loopback address or `0.0.0.0` counts as local.**
- **What a hook or another program PersonalClaw starts prints reaches the gateway log masked, and a hook's output is logged by its length only.**
- **The git PersonalClaw runs gets no gateway secret, and runs no program a repository's own configuration names: no hook, file-system monitor, ssh command, external diff, credential helper or `ext::` remote.**
- **PersonalClaw never starts an agent CLI on its own: a gateway start, the Providers page and `personalclaw doctor` only check that it is installed, and the Test on its card is what starts it.**
- **A Hugging Face download sends only the token PersonalClaw resolved: the library no longer reads `huggingface-cli login`'s token from outside the home by itself.**
- **An agent app's ACP adapter installs from npm only when you install or enable the app, never at a gateway start; a failed install says why on its card, with Retry.**
- **Hugging Face's transfer cache stays in the PersonalClaw home, for the gateway and every process it starts.**
- **A research report from another machine arrives switched off, and sync never brings in another machine's project trust, autonomy grants or integration clients.**
- **The keys that are not sign-ins have a lifetime: an app's proxy secret is new each time its backend starts, the 2FA secret is deleted when 2FA is turned off, and a trigger's question can be answered for a week.**
- **The `embeddings` extra needs sentence-transformers 5.6 or newer, the oldest release checked for a model card that stays local.**
- **The gateway log, the console a service manager keeps and the Logs page mask what they write, and an evaluation keeps what its step printed masked in its artifacts.**
- **`personalclaw service install`, `service status` and `update` show what sudo, systemctl, launchctl or git said masked, and a failure keeps its end, where the reason is.**
- **A text PersonalClaw cannot mask is withheld instead of shown, sent or stored as it came: the local-model health message, run notifications, send-message hooks, the run ledger, crash records, the doctor, the trigger history, skill drafts and proposals, and every log sink.**
- **Markup a web source's sanitizer fails on is withheld instead of stored as the page sent it, and every text PersonalClaw withholds because it could not mask it says so in the same words.**
- **An install that cannot load its HTML sanitizer refuses a page's markup and says why, instead of cleaning it with a weaker pass that kept event handlers and `javascript:` links.**
- **Without the HTML sanitizer, `web_fetch`, `web_extract` and `document_create` fail like any other call, in the refusal's words, instead of raising (an SDK change web-tools and design-critique see through `personalclaw.sdk.net`).**
- **A password that holds an `@`, a `:` or a `/` is masked whole in every detail and log line instead of leaving its tail behind, and the login of an scp-style `user:password@host:path` address is masked too.**
- **The repository publishes no list of names to keep out, in any form, and its publication check reads none.**
- **The agent's commands, its loops and workflows, and the git that fetches an app get no gateway secret, and an app's own children can have the same allowlist through `personalclaw.sdk.util.child_process_env` (an SDK addition piper-tts and skills-sh use).**
- **A workflow step on the native runtime is held to a step's limits, as on an agent CLI.**
- **A tool runs as a read only when it says it only reads, never because of its name.**
- **What an agent's model is handed is masked, and a credential it needs is named, not shown.**
- **The sandbox fences the names of what runs as you, not whichever files are there when the agent's shell starts.**
- **Only you answer an approval, and never the party that asked for it.**
- **"Is YOLO permanent from the config?" is answered from the config.**
- **The chat's approval card and the phone's approval queue no longer show an autonomy rung for a tool call.**
- **An MCP server runs only once you allow what it runs, and an agent cannot add one.**
- **An ACP agent CLI no longer gets the gateway's secrets.**
- **An ACP agent CLI keeps the provider you picked for it: each ACP app passes the variables its CLI reads to choose a provider, a region and a model, and never a credential.**
- **A background chore runs with no tools.**
- **Every file tool stays inside the places the Files view reaches.**
- **A trigger that drives an app route needs your grant unless the route only reads, and a plan asks about each step by what it declares.**
- **The operator ceiling bounds every approval grant: under `"approval": "ask"` nothing runs without a person, whatever an automation, an agent or a switch says.**
- **A read-only run's write tools stay refused while a grant approves its calls.**
- **An approval follows your setting as it is now: a change in Settings reaches the next call, even in a run already going, with no restart.**
- **A tool call's audit row says what was decided, and by whom, in every runtime.**
- **A channel is never handed a key: core masks every text it gives Slack, Telegram, Discord or email, once, before the app sends it.**
- **The tokens your integrations reach PersonalClaw with stop working within 90 days, are listed in Settings → Devices with a revoke, and say why when they stop.**
- **The hourly backup exports your prompt override alone, not every file in your home with it.**
- **What an agent writes no longer runs as you until you allow it: its webhook callbacks, its heartbeat tasks and the agent CLI's hooks.**
- **What PersonalClaw runs for an app no longer gets your credentials.**
- **A file-backed artifact points only at a file PersonalClaw's own surfaces reach, so saving one can no longer overwrite a file anywhere on disk.**
- **Saving something that shows a hidden credential no longer writes `[REDACTED: credential]` over the real value.**
- **An automation's prompt and command are masked on every read, and so is everything else one read showed while another masked it.**
- **A masked tag, memory fact key or lesson names the real one, so removing or editing it acts on it.**
- **A goal loop's source file opens in Files, and a loop's deliverable is read only from inside its folders.**
- **Allowing a trigger allows what it runs now, and only you allow one.**
- **A trigger runs only what it was allowed to run, and a restart never allows anything.**
- **A trigger file from an older version is read once, and what its triggers would run waits for you to allow it.**
- **An app can no longer read your first-run setup or run its network scan.**
- **An app can no longer change your models.**
- **An app can no longer reconfigure another app's provider, and editing a disabled app's instance leaves it off.**
- **Bringing your setup over no longer puts a credential in memory or in a file nothing reads, and both ways in store a server's keys the same way.**
- **The owner token travels in an `Authorization: Bearer` header, so it no longer has to ride a URL.**
- **An app can no longer switch another app on or off through the Settings → Providers routes.**
- **PersonalClaw reads and writes inside its home, and reads anywhere else only where you allow it.**
- **A provider cannot take over another provider's tool.**
- **A registry listing can no longer point the gateway at this computer, a private network or the cloud metadata service.**
- **An app reads only the notifications it raised, and its socket no longer says whether your tool calls run without asking.**
- **An app can no longer read another owner's key by naming it.**
- **Every part of PersonalClaw asks one resolver where your home is, so a rail that refuses your real home refuses it however it is named, and importing PersonalClaw creates and opens nothing.**
- **No model's verdict can hide or hold up a pending approval, or any other decision you owe.**
- **An app can no longer change what you dictate, and packs are uninstalled only by you.**
- **A tool you switch off is off for every agent, and a tool call that failed no longer shows a green check.**
- **A secret reference resolves only against its own owner's credentials.**
- **An installed app can no longer read your conversations, and its socket carries only its own.**
- **An installed app can no longer post into your chats, rooms or runs, or steer them, and a conversation of its own runs under its own grant.**
- **An installed app can no longer rewrite your agents or install skills, and install consent says its code runs as you.**
- **Installing an app never copies files from outside its bundle.**
- **An app installs exactly what was scanned.**
- **An installed app can no longer run a command through the gateway, set up an automation that approves itself, or take your access away.**
- **An installed app can no longer change your security settings, and every write that loosens one asks you first.**
- **The Settings home's YOLO switch now asks before turning auto-approve-everything on, and the server refuses to turn it on without that consent.**
- **API keys and channel tokens are no longer stored in plaintext, world-readable, or copied into backups.**
- **MCP server secrets and the webhook token live in the credential store too, so an export truly carries no credential.**
- **Importing an MCP server from Claude Code keeps it, its values never reach the browser, and a server can be edited and fully removed.**
- **A remote MCP server works: it imports, can be added and edited on the Tools page, and connects with its headers, and the import list shows no credential.**
- **Every app install now shows what the app gets and waits for you — a clean security scan no longer installs in one click.**
- **A gateway running as root can now use its own home directory as a workspace — and its credentials under it stay refused.**
- **The owner token no longer stays in the address bar after it is used.**
- **A "read-only" background task could write to your memory, open a webhook, and schedule itself.**
- **Uninstalling or disabling an app did not stop it, and uninstalling briefly gave it more access than it had.**
- **PersonalClaw's own keys were protected in the files area and nowhere else.**
- **A password inside a URL was invisible to every place PersonalClaw redacts secrets.**
- **Adding an app source no longer accepts anything you type.**
- **Three more ways a path could leave the folders PersonalClaw is allowed to touch.**
- **A record id can no longer address a file outside its own store.**
- **An argument a tool call carries can no longer lower that call's risk.**
- **Ways *in* now share one gate instead of each inventing their own.**
- **Inbound settings and tokens moved, and old ones stop working.**
- **A `.env` reached a file checkpoint through a symlink.**
- **A rewind now refuses to write outside the workspace it belongs to.**
- **An app can no longer change the version of a library PersonalClaw itself depends on.**
- **Credentials can now live in your OS keychain, and Doctor tells you where they actually are.**
- **Unattended automations now run read-only by default, and you're asked before one runs scripts in a project folder.**
- **The built-in command denylist now repairs itself.**
- **Settings → Security now shows which denylist is actually protecting you.**
- **Installed apps' backends no longer inherit PersonalClaw's environment.**
- **A scheduled Python script can no longer exhaust PersonalClaw's file descriptors.**
- **The Store now tells you which other apps an app may message.**
- **The Store no longer implies PersonalClaw confines an app's network access.**
- **Your hooks and cron scripts no longer inherit PersonalClaw's environment.**
- **Scheduled, file-watch, webhook and chained automations now honour the action denylist — they never did.**
- **A governance ceiling an operator writes once now bounds every unattended run — and the safety profile it bounds is finally read at all.**
- **An egress "allow-list" now actually restricts.**
- **A watched-source poll now honours your denied hosts on the headless-browser tier too.**
- **An auto-approval grant for a spawned subagent can be refused by the ceiling.**
- **Path rules are matched correctly.**
- **App backends now authenticate inbound requests, closing a direct-to-port bypass.**
- **Seven known vulnerabilities were shipping in the dashboard's bundled dependencies, and the usual way of checking said there were none.**

## [0.1.3] — 2026-07-30

The **attention-and-access** release. Two themes:

**One place for everything waiting on you.** The inbox stops being a message list and becomes
the single attention surface — a goal loop that needs a decision, a proposed skill, and a tool
approval you walked away from all land there as items you can answer in place, instead of a
toast that scrolls past while the work stays stalled. Delivery becomes a choice per kind of
notification (notify / badge / digest / never) rather than one global severity floor, with a
daily digest for the noisy kinds.

**Reach your own assistant from anywhere.** Sessions now survive a restart (they didn't — every
restart logged you out, and away from home that meant locked out), and an optional password
sign-in with 2FA and device pairing lets a browser anywhere get in. It is off by default and
purely additive: the local token link keeps working and remains the way back in, so a login you
misconfigure cannot lock you out of your own box.

Plus: artifacts get a real library, knowledge gets shelves and a proper tag taxonomy, the agent
navigates code by symbol instead of grepping blind, backups run and verify themselves, and
👍/👎 on AI judgments starts actually teaching.

> **Note (0.x clean break):** model bindings in `active_models.json` now carry
> ordered fallback-chain semantics. Old stores read cleanly (a single binding is a
> one-entry chain); consider `personalclaw snapshot` before upgrading, per the
> pre-1.0 banner.
>
> **Note (0.x clean break):** true rewind adds a `rewound` field to persisted chat
> messages (the retained discarded tail). Old sessions read cleanly (missing field =
> today's behavior — no migration); consider `personalclaw snapshot` before upgrading.
>
> **Note (0.x clean break):** knowledge-item tags move from a JSON column into their own
> tables, and the old column is dropped. Opening your library migrates it in place — the
> upgrade is verified against duplicates, blanks, non-ASCII and malformed values, and
> refuses to drop the column if any tag would be lost. Consider `personalclaw snapshot`
> before upgrading, per the pre-1.0 banner.
>
> **Note (0.x clean break):** the unread badge now counts unresolved **inbox** items instead
> of unacknowledged notifications, so **it resets once on upgrade** — any old unacked toasts
> stop contributing to it. Nothing is lost: the notification list keeps its full history and
> becomes a delivery audit. The badge is more honest afterwards (dismissing a toast no longer
> hides work that is still outstanding, and handling something in the inbox actually clears
> it). Your inbox alert keywords move to notification rules automatically. Consider
> `personalclaw snapshot` before upgrading, per the pre-1.0 banner.

### Added

- **Sign in from outside your home network.**
- **Pair a phone without typing your password into it.**
- **Sessions survive a restart.**
- **Hardening for an internet-exposed instance.**

- **One place for everything waiting on you.**
- **Per-notification-kind delivery rules.**
- **A daily digest.**

- **Memory records who contributed them.**

- **Memory can now offer itself, not just answer when asked.**

- **Take a conversation with you, and stop rebuilding the same chat setup.**

- **Hand an artifact to the agent, or point at one mid-conversation.**
- **Shelves for your knowledge library — including ones that fill themselves.**
- **Clean up a long chat list in one action, and let old chats retire themselves.**
- **On a shared task board, your assistant only works on *your* tasks.**
- **Decks and PDFs too — and anything already saved can become a document.**

- **It can make you a Word document or a spreadsheet you can actually send.**

- **Tags are a real taxonomy now — nest them, rename them, merge them.**

- **Your reading state and favorites are now visible, and filterable.**

- **Curate a whole shelf of saved items in one action.**
- **See what changed between two versions of an artifact.**
- **Backups now happen on their own, and they get checked.**
- **Find any chat by what was said in it.**
- **The agent navigates your code by symbol instead of grepping blind.**
- **Memory now knows what it's *about*.**
- **Your IDE can now actually ask your assistant things.**
- **Point your IDE at your assistant: a read-only MCP endpoint.**
- **Tool groups: the agent loads the tools it needs, not all of them.**
- **The artifacts library: live previews, search, and collections.**
- **Artifacts get their own page.**
- **Artifacts: collections + save-time dedup.**
- **Agent routing: suggest the right specialist, never route silently.**
- **Chat craft: seven chat-surface mechanics.**
- **Background compression keeps long chats fast.**
- **Feedback that actually teaches: 👍/👎 on AI judgments.**
- **Investigate anywhere: chat about any entity with its context pre-loaded.**
- **Model use-cases v2: routing sub-categories + fallback chains.**
- **Every model binding is an ordered fallback chain.**
- **Type-routed tool-output compressors.**
- **Projection rules: three layers + line operations.**
- **Background prose summarizer.**

- **"Investigate in chat" is now on everything worth asking about.**
- **Tool groups are now visible, and they hide what can't work.**

- **Personalities: themes that carry an identity, not just a palette.**

- **A username, so your contributions stay attributable.**

- **Backups you can actually read and verify: `personalclaw backup`.**

### Fixed

- **`personalclaw logout` never actually revoked anything.**

- **Auto-archive skipped the very chats it existed to tidy — and you couldn't see or change the rule.**

- **The "Steer" button never steered.**
- **Knowledge and memory could never embed with a config-defined provider.**
- **Binding a model can no longer fail silently.**
- **Settings and the Store no longer blink to a loading skeleton when you touch anything.**
- **Installing an app and updating PersonalClaw both failed on a `uv` virtualenv.**
- **`personalclaw snapshot` was not backing up everything — and could copy a live database unsafely.**
- **Snapshots of a non-default home no longer land in your real home.**

### Changed

- **Breaking-change policy is now written down, and it distinguishes maintainer from contributor.**

## [0.1.2] — 2026-07-26

The **safety-and-resilience** release: the autonomy guardrails program (kill switch,
spend budgets, denylist, outbound scanning, named safety profiles), the full Platform
Resilience program (Doctor health probes, no-model degraded mode, mid-turn message
policy, confirm-gated fixes + trust simulators + crash capture, and a health-scored
self-maintenance engine), first-party apps in the Store on a plain install, the
legibility surfaces (self-documenting UI kit, Discover, routed project context, offline
agent reference), and a render-smoke gate that closes the v0.1.0 blank-dashboard hole.

### Added

- **One health-scored maintenance engine replaces scattered upkeep.**
- **The Doctor can now fix what it finds, explain what it surfaces, and remember what crashed.**
- **Mid-turn message policy: queue (default) or cancel-and-replace.**
- **No-model degraded mode: the assistant stays useful, and honest, with no model bound.**
- **A Doctor tab now diagnoses every subsystem from one read-only view.**
- **First-party apps now appear in the Store on a plain install.**
- **Every non-interactive model call now passes through one guarded seam.**
- **Unattended spend now has budgets, and outbound prompts are scanned for secrets.**
- **A kill switch, a path/action denylist, and a live-write guard for unattended work.**
- **A Guardrails settings surface, a provider-health view, and named safety profiles.**
- **The animated dot-wave backdrop is now a choosable background style.**
- **PersonalClaw describes its own UI kit, guides you to the parts of itself you haven't tried, and hands external agents a routed project context.**
- **Apps surface their skills and backend routes to the agent (declared, not discovered).**
- **Offline agent reference + `pclaw-api` skill**

### Changed

- **The dashboard's system indicators are now a docked bottom rail.**

## [0.1.1] — 2026-07-22

### Fixed

- **Blank dashboard in v0.1.0 (critical).**
- **`monaco-editor` was never declared as a dependency**

## [0.1.0] — 2026-07-19

### Added

- **App-contributed CLI seams**
- **CI & release engineering**

### Changed

- **Provider-boundary completion (Slack residue retired from core):**
- **LLM SDKs demoted out of core dependencies (`openai`, `anthropic`):**
- **Self-update is now install-kind aware (git · pip · container · desktop):**

### Removed

- **`personalclaw gateway --slack-only`**

### Fixed

- **Release wheel now bundles the SPA when built via `python -m build`.**

### Added

- **Agentic chat**
- **Goal loops**
- **Memory**
- **Knowledge base**
- **Skills**
- **Automation**
- **App platform**
- **Agent runtimes**
- **Model layer**
- **Security**
- **Delivery surfaces**

### Notes

- **Single-user, self-hosted, MIT-licensed.**
- **Requires Python 3.12+; a model-provider API key (or a local Ollama) to start chatting.**
