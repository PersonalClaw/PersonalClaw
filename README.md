<div align="center">

<img src="docs/brand/personalclaw-mark.png" alt="PersonalClaw" width="88" />

# PersonalClaw

**Your self-hosted personal AI agent — an agentic operating system for one person.**

Chat, autonomous goal loops, long-term memory, a knowledge base, skills, scheduled
automation, and channel integrations — all behind one gateway process and one web
dashboard you own. Local-first, provider-agnostic, no analytics, MIT.

[![CI on main](https://github.com/PersonalClaw/PersonalClaw/actions/workflows/merge.yml/badge.svg?branch=main&event=push)](https://github.com/PersonalClaw/PersonalClaw/actions/workflows/merge.yml?query=branch%3Amain+event%3Apush)
[![Breadth nightly](https://github.com/PersonalClaw/PersonalClaw/actions/workflows/breadth.yml/badge.svg?branch=main&event=schedule)](https://github.com/PersonalClaw/PersonalClaw/actions/workflows/breadth.yml?query=branch%3Amain+event%3Aschedule)
[![License: MIT](https://img.shields.io/badge/License-MIT-informational.svg)](LICENSE)
[![Python 3.12 – 3.13](https://img.shields.io/badge/python-3.12%20%7C%203.13-blue.svg)](pyproject.toml)
[![No analytics](https://img.shields.io/badge/analytics-none-brightgreen.svg)](#privacy)
[![Self-hosted](https://img.shields.io/badge/self--hosted-local--first-ff6b5b.svg)](#what-is-personalclaw)
[![Pre-1.0](https://img.shields.io/badge/status-pre--1.0%20%C2%B7%20breaking%20changes%20expected-orange.svg)](#-pre-10-heads-up)

<img src="docs/screenshots/dark/01-dashboard.png" alt="PersonalClaw dashboard" width="80%" />

<sub><em>The dashboard — tasks, active work, and context-aware suggestions at a glance. Dark theme shown; PersonalClaw ships light and dark.</em></sub>

<table>
<tr>
<td width="50%"><img src="docs/screenshots/light/02-chat.png" alt="Agentic chat, grounded in your knowledge — light theme" /></td>
<td width="50%"><img src="docs/screenshots/dark/03-knowledge.png" alt="Library, everything you keep in one list beside a preview — dark theme" /></td>
</tr>
</table>

<p><strong>📸 <a href="SHOWCASE.md">See the full visual showcase »</a></strong> — dashboard, chat, goal loops, knowledge, memory, tasks, skills, automation, agents, and settings, in light and dark.</p>

</div>

---

## <a name="-pre-10-heads-up"></a>⚠️ Pre-1.0 — breaking changes expected

PersonalClaw is at **v0.4.5** and moving fast toward a deeper architecture (see the
roadmap). It follows a **clean-break** engineering doctrine:
when a design is replaced, the old path is removed in the same change rather than carried
along behind compatibility shims. The upshot for you as an early user:

- **The next few minor (0.x) releases may introduce breaking changes with no automatic
  migration of your existing data** — sessions, memory, knowledge, config, and app state
  under `~/.personalclaw` may need to be recreated after an update.
- **Back up before every update.** Run `personalclaw snapshot` to create a portable state
  archive first (restore with `personalclaw restore`), and keep the archive somewhere safe.
- **Don't make this your only system of record yet.** Treat anything you put in
  PersonalClaw as reproducible or backed up elsewhere until backward compatibility becomes
  the default posture — the point at which gated, migration-backed changes replace
  clean breaks (the lifecycle mental model in
  [CONTRIBUTING.md](CONTRIBUTING.md#breaking-changes)). Until then, run it as a power-user's
  second machine, not your primary driver.
- **This is expected to last a while.** Migration-backed change discipline is scheduled
  deliberately *late* — it lands once the architecture has stopped moving, near the end of
  the current roadmap, because freezing compatibility around a
  half-built architecture is worse than breaking it honestly now. Plan for breaking 0.x
  updates as the norm, not the exception, for the foreseeable future.

This warning is relaxed only when that discipline lands — not on a date. We'd rather tell
you plainly now than surprise you on an update.

**Contributing?** None of this asks *you* to break compatibility: contributor changes stay
additive, and breaking changes are the maintainer's call. See
[CONTRIBUTING.md → Breaking changes](CONTRIBUTING.md#breaking-changes).

---

## What is PersonalClaw?

PersonalClaw runs AI agents that accomplish *your* work with a rich, user-assembled set
of capabilities. Every vendor — model providers, search, speech, channels, agent
runtimes — is a **removable app**, so nothing ties you to a single LLM vendor or service.
All state lives under one `~/.personalclaw` home on your machine; the system degrades
gracefully to local-only and never requires the network for core operation.

```mermaid
flowchart TB
    subgraph you[" "]
        U["👤 You — dashboard · CLI · channels"]
    end
    U --> GW["🦞 Gateway (one process)"]
    subgraph core["Provider-agnostic core"]
        GW --> CHAT["Agentic Chat"]
        GW --> LOOP["Goal Loops"]
        GW --> AUTO["Automation · Triggers · Inbox"]
        CHAT & LOOP & AUTO --> ENG["Context Engine · Approvals · Guardrails"]
        ENG --> MEM["Memory"]
        ENG --> KN["Knowledge"]
        ENG --> SK["Skills"]
    end
    ENG --> APPS["App Platform (permission-gated, scanner-gated)"]
    APPS --> P1["Model providers"]
    APPS --> P2["Search · Speech · Local models"]
    APPS --> P3["Channels · Agent runtimes (ACP)"]
    APPS -. "removable, sandboxed" .-> EXT[("Your vendors\n& tools")]
```

## Highlights

### 🗣️ Agentic chat
Multi-session chat with tool use and approval controls, session forking/undo, answer
variants, folders/tags/kanban, side conversations, per-session model overrides, and
temporary/incognito memory modes.

### 🎯 Goal loops
Give the agent a target and let it work autonomously — it classifies the goal, plans it,
then loops cycle by cycle under a **deterministic supervisor** you can pause, nudge, or stop.

### 🧠 Memory that learns
Layered semantic + episodic + procedural memory with active recall, after-turn learning
from your corrections, automatic promotion of repeated facts, and an optional
Obsidian-compatible markdown vault.

### 📚 Knowledge base
Ingest documents (PDF/DOCX/PPTX/HTML/…), web pages, and media; AI enrichment, entity
extraction, a knowledge graph, and semantic search wired into chat context.

### 🧩 Skills & 🔌 App platform
Reusable SKILL.md procedures with a marketplace and supply-chain scanning; a permission-gated
**Store** where model providers, search, speech, local models, channels, agent runtimes, and
full backend+UI apps install through a quarantine → scan → consent lifecycle.

### ⏰ Automation
Cron/interval/webhook triggers, background subagents, an inbox that watches channels and
drafts replies, and workflow SOPs surfaced automatically when they match.
Built to be left alone: **a run that fails reaches your inbox even when the automation is set to
deliver nothing**, a run that was gated is labelled inert rather than green, and a run whose process
died is terminalized instead of reading as running forever — with a recipe that
[falsifies all three](docs/guides/automations.md).

### 🛡️ Security-first
Tool approval modes, a shell-command denylist, an egress guard with allow/deny host policy,
a security event log whose entries each carry an HMAC (an edited entry is caught, a deleted one
is not), app-scoped tokens, and honest labeling of the one permission it can't technically
enforce. Controls are enforced at the point of execution,
not merely requested in a prompt — the [threat model](docs/security/threat-model.md) maps each
to the OWASP Agentic Top-10 with code citations and states the limitations plainly. Found a
security issue? Report it privately via [our security policy](SECURITY.md). See also the
[security model](docs/architecture/security.md).

## Does it do…?

Scanning for one specific word? Here it is, with what actually ships behind it today. The
caveat is part of the answer — where a capability needs an app installed or a provider
bound, the row says so rather than letting you find out after installing.

| Looking for | What ships today | Details |
|---|---|---|
| **RAG · retrieval · vector search** | A knowledge base over your own documents: keyword search (SQLite FTS5) is always available, and on top of it semantic **vector** retrieval, entity extraction, and a knowledge graph feed chat context with citations. **Caveat:** the vector half needs an embedding-provider app bound — with none bound, embeddings are off and retrieval stays keyword-only. | [Knowledge & memory](docs/architecture/knowledge-memory.md) |
| **Ollama · local models** | Run chat against a local Ollama with no API key: setup probes `localhost:11434`, and an opt-in, time-bounded sweep can find one elsewhere on your own private network. Downloading and managing local models is a first-class provider axis. **Caveat:** you supply Ollama itself — core ships the detection and the binding, not the inference server. The `ollama-models` bundle that owns that binding is one of two model providers packaged in the wheel, both seeded into your home at first boot and, like every native app, locked against disable and uninstall. The other is `bundled-chat`, the small default model in the next row. Every *other* model provider is an app you install from the Store. | [App platform](docs/architecture/app-platform.md) |
| **No API key · offline chat** | A small default model, `SmolLM2-135M-Instruct` (Apache-2.0), that first-run setup offers to download once (138 MiB). After that it runs on your CPU inside the gateway with no key and no network, and it answers only when nothing else is set up. **Caveat:** it exists so a new install can chat, and it is not an assistant: it has no tools, doesn't see your memory or skills, and is unreliable past simple questions. The weight is not in the wheel, so the first chat with it needs network. | [Getting started](docs/guides/getting-started.md#the-small-default-model) · [What it can't do](docs/security/limitations.md#5-the-bundled-default-model-is-a-floor-not-an-assistant) |
| **web search** | `web_search` and `web_fetch` tools, plus the research flows built on them, served by a search-**provider app** you bind. **Caveat:** no search provider ships bundled, so nothing is bound out of the box — this is a provider seam you fill, not a batteries-included search feature. | [App platform](docs/architecture/app-platform.md) |
| **MCP — both directions** | PersonalClaw **connects out to any MCP server** you configure in `~/.personalclaw/mcp.json` — stdio or remote SSE/HTTP — and calls its tools inside the native agent loop. It also works the other way: it **exposes** six read-only tools of its own to your editor's assistant. **Caveat:** a server's tools reach an agent through **MCP Tool Servers**, a built-in app that ships with PersonalClaw; if it is switched off or fails to load, the Tools page marks each server "agents can't call it". | [Use it from your editor](docs/guides/use-from-your-ide.md) · [API](docs/reference/api-routes.md) |
| **SSO · SAML · OIDC login** | **Not shipped, by design** — PersonalClaw is single-user and self-hosted, so there is no directory to federate with. The gateway's auth is a local token, or none when bound to loopback only. Reaching it from outside is a tunnel plus password and TOTP 2FA instead. | [Remote access](docs/guides/remote-access.md) · [Security model](docs/architecture/security.md) |
| **Document upload** | Resumable chunked **upload** of large files — size-policed before the first byte and, like every upload, content-scanned before it is kept — routed to a chat attachment, knowledge ingest, or your workspace. Documents ingest as PDF/DOCX/PPTX/HTML, web pages, and media. **Caveat:** PDFs/DOCX/PPTX/HTML/web pages parse with no model needed, but media (image OCR/vision, audio/video transcription) is model-gated — with none bound, the file still ingests, extraction just gracefully skips. | [Getting started](docs/guides/getting-started.md) |

## When PersonalClaw is *not* the right tool (yet)

The table above is what ships. This is the other half — eleven situations where you should
close this tab today rather than find the limit after an evening of setup. **"Never"
means a design boundary we expect to still hold at 1.0**, not a backlog item:

| If you… | Today | Because |
|---|---|---|
| need your data to survive upgrades | **no** | pre-1.0 clean breaks, and there is no migration machinery |
| have no model of your own to connect | **no** | the one model it can fetch for you is a 135M-parameter floor (one 138 MiB download, then offline) with no tools; real work needs your own Ollama or a provider app |
| need accounts for more than one person | **never** | single-user by construction — *"no hub in core, ever"* |
| want a native phone app | **Android only, outside the stores** | a release can carry an Android APK of the companion shell, installed from its GitHub page ([below](#the-android-app)); on iOS the phone is the dashboard installed as a PWA |
| need a native Windows install | **no** | WSL2 or Docker Desktop only; a native port was audited and found no-go |
| want a signed, auto-updating desktop app | **no** | each release's macOS dmgs (Apple silicon and Intel) and x86-64 Linux AppImage/deb carry no publisher's signature (the dmgs are ad-hoc signed, not notarized), and the app updates itself only when you press for it, checking a download against the digest its release publishes rather than a publisher's key |
| want it to live in a chat app other than Slack, Telegram, Discord or email | **no** | those four are channel apps in the Store; any other is a channel app you would build |
| expect web search to work out of the box | **no** | no search provider ships bundled — it is a seam you fill |
| plan to install apps you do not trust | **no** | the platform *vets* what you install; it does not confine it after |
| want a spend cap that works out of the box | **no** | the three ceilings are real but default to *unlimited*, and today meter unattended runs only — not the chat window |
| want a hosted service | **never** | you run the process — there is no SaaS and none is planned |

**[Read the full version, with the code citations »](docs/guides/when-not-to-use-personalclaw.md)**
Each item there names the file or the recorded decision that makes it true, so you can
check it rather than take our word for it.

## Quickstart

Install with one command — every path installs the **same release artifact** (no
per-channel special builds), and you don't need to install Python or Node yourself:

```bash
uv tool install --python 3.13 personalclaw && personalclaw setup   # recommended — uv downloads Python 3.13 if it's missing
```

Or use the bootstrap one-liner (installs `uv` if it's missing, then the above):

```bash
curl -fsSL https://personalclaw.dev/install | sh
```

Rather check the bytes before executing them? The script's digest is committed in
this repo, so you can verify it from a second origin first — see
[Verify the one-liner](docs/guides/getting-started.md#verify-the-one-liner).

Then start the gateway:

```bash
personalclaw gateway
```

### Install matrix

| Path | Command | Best for |
|---|---|---|
| **uv tool** *(recommended)* | `uv tool install --python 3.13 personalclaw` | anyone — `uv` downloads Python 3.13 if it's missing |
| **Bootstrap** | `curl -fsSL https://personalclaw.dev/install \| sh` | the fastest start |
| pipx | `pipx install --python python3.13 personalclaw` | isolated Python tools (needs `python3.13` on your PATH) |
| pip | `pip install personalclaw` | inside an existing Python 3.12 or 3.13 venv |
| Homebrew | `brew install personalclaw/tap/personalclaw` | macOS · `brew upgrade` tracks releases |
| Nix | `nix profile install github:PersonalClaw/PersonalClaw#personalclaw` | a fully pinned, reproducible closure |
| **Docker** | see below | one container, no checkout, no `.env` |
| **Docker Compose** | see below | self-hosters · Windows · TLS proxy |
| Git checkout | [CONTRIBUTING](CONTRIBUTING.md#development-setup) | contributors / development |

Two caveats worth reading before you pick one of the bottom two, because both trade
something away and the row above cannot say what:

- **Homebrew** lives in a separate tap, [`PersonalClaw/homebrew-tap`](https://github.com/PersonalClaw/homebrew-tap).
  Its formula resolves the Python dependency closure from PyPI during `brew install`, so that
  install needs network and is **not** reproducible — the same guarantee `pip install` gives.
  Vendoring checksummed `resource` stanzas instead is not merely expensive here, it does not
  work: the closure requires `pypdfium2`, whose source build is a prebuilt PDFium with no
  Homebrew formula to link against. The tap's README states the whole trade-off, and its CI
  runs the real `brew install` on a clean GitHub-hosted macOS runner every push.
- **Nix** is the opposite trade: `flake.nix` pins every dependency through `flake.lock`, so it
  is the most reproducible path here — but it packages the **published wheel**, not your
  checkout. `nix run .#personalclaw` from a clone runs the release named in
  `nix/personalclaw.nix`, not your working tree; for that, use the development install in
  [CONTRIBUTING](CONTRIBUTING.md#development-setup). The few dependencies nixpkgs cannot
  supply at a version the release accepts are the exact wheels the release's `uv.lock` pins
  (`nix/pins.toml` names them and says why), so they move with the lock at each release. The
  flake is offered for Linux (x86_64 and ARM) and Apple Silicon Macs.

These are exercised on a genuinely clean machine rather than a dev box, and no single harness
covers them all, so here is which one covers what: `scripts/fresh_install_validate.sh` drives
**pip, Homebrew and Nix** in a throwaway container; the `install-smoke` job in
`.github/workflows/breadth.yml` drives the **bootstrap one-liner** on a bare current Ubuntu
(`ubuntu:26.04`) with neither curl nor CA roots preinstalled; the catalogue's `image` job, which
`.github/workflows/merge.yml` runs on every pull request that changes what the image ships, builds
the image and drives the **Docker** one-liner all the way to a *rendered dashboard*, not just a
`200` from `/api/healthz`; `.github/workflows/nix.yml` builds the **Nix** flake, boots its
gateway and reads its dashboard on every change to the flake, `pyproject.toml` or `uv.lock`, and
weekly; and the per-release checklist in the
[release runbook](docs/maintainers/release-runbook.md#convenience-channel-smoke-homebrew--nix)
walks Homebrew and Nix by hand. **pipx has no leg of its own** — it installs the same wheel
every other Python path installs, which is what "the same release artifact" above buys.

### Docker

One container, nothing to check out and no `.env` — the gateway image bundles the
dashboard:

```bash
docker run -d --name personalclaw --restart unless-stopped -p 127.0.0.1:10000:10000 -e PERSONALCLAW_BIND_HOST=0.0.0.0 -v personalclaw_home:/data ghcr.io/personalclaw/personalclaw-gateway:latest
```

Then print the dashboard URL (it carries a one-time token — the default auth mode):

```bash
docker exec personalclaw personalclaw token
```

The URL carries the container's own port, 10000. If you published a different host port,
open that one instead; `personalclaw token --explain` says so too.

State lives in the named volume `personalclaw_home`, mounted at `/data`, so it survives
`docker rm`/`docker run`. That includes your work: the image puts the workspace at
`/data/workspace`, where the default chat workspace lives and where the folder picker opens
to create a project folder. A folder you bind outside `/data` exists only inside that
container and is gone when it is recreated; the project page then says so.
`--restart unless-stopped` brings the gateway back by itself after a crash, an out-of-memory
kill or a Docker restart. `-p 127.0.0.1:…` keeps the port on the host's loopback;
`PERSONALCLAW_BIND_HOST=0.0.0.0` is what lets that published port reach the gateway
*inside* the container (its own default is loopback, which a container cannot publish).
Swap `:latest` for a release tag to pin one.

### Docker Compose

```bash
cp .env.example .env && docker compose -f deploy/compose/compose.yaml up -d
```

Brings up the gateway + a TLS web proxy with a persistent volume — details, backups,
and updates in the [container guide](docs/guides/containers.md).

The dashboard opens at `http://localhost:10000`. Install a model-provider app from the
Store, add your API key under **Settings → Models & Providers → Providers**, and bind a chat model under
**Settings → Models & Providers → Models** — full walkthrough in [Getting started](docs/guides/getting-started.md).
No account yet? First-run setup can download a
[small default model](docs/guides/getting-started.md#the-small-default-model) instead
(138 MiB, once). It is enough to try PersonalClaw and not enough to rely on.

### The Android app

A release can carry `PersonalClaw-<version>.apk`: the companion shell, which opens your own
gateway's companion page on your phone. It is not on Google Play. It is signed with the project's
release key, so each later release installs over it in place.

1. On the phone, open the release's page on GitHub and download `PersonalClaw-<version>.apk`. Its
   SHA-256 is in `PersonalClaw-<version>.apk.sha256` beside it.
2. Open the file. Android asks you to allow installs from the app that downloaded it (your
   browser, or Files). Allow it for that app, then install.
3. If Android says the app is not installed, an older copy signed with another key is in the way:
   the 0.1.0 build, a test build from before 0.4.5, or one you built yourself before 0.4.6.
   Uninstall the older copy once, then install this one. The app's settings on the phone go with
   the older copy. A build you make from a checkout is named PersonalClaw Dev and has an app id of
   its own, so it installs beside the release app and is never in the way of its update.

The release APK has no push notifications: push needs a Firebase project, and the release build
carries none. Everything else in the companion works while the app is open. A release made before
the key was set up has no APK ([mobile release](docs/maintainers/mobile-release.md#a-releases-apk)).

### Updating

`personalclaw update` advances the install you actually have — the wheel, the checkout's
release tag, or the container's image tag. It tracks **releases**, not `main`: a git clone
checks out the resolved tag rather than fast-forwarding a branch.

```bash
personalclaw snapshot                        # pre-1.0: no automatic data migration
personalclaw update                          # → the newest release on your channel
personalclaw config set updates.pin 0.2.0    # …or stay on exactly 0.2.0
personalclaw update --to 0.1.3               # roll back: pins that release and installs it
```

A pin must name a release that actually exists: one that names no published release is
refused rather than quietly upgrading you (`select_target`, `src/personalclaw/self_update.py`).

Everything is in **Settings → Updates** too: the **channel** (`stable` · `beta` ·
`nightly` for contributors), a **version pin**, **automatic applies** on a source checkout
(`updates.auto=staged`, opt-in, held while work is in flight), the **check cadence**, and
one-click **rollback**. The release check is the one outbound call this project makes on
its own, and it can be switched off — see [Privacy](#privacy). Per-platform details:
[Updating](docs/guides/getting-started.md#updating) ·
[containers](docs/guides/containers.md#updates) ·
[desktop](docs/guides/desktop.md#updating).

> **Tech stack:** Python 3.12–3.13 · aiohttp gateway · React + Vite SPA · SQLite · MIT.
> **Run modes:** local process · Docker Compose · systemd/launchd service. (An Electron
> desktop shell is experimental: every release attaches a macOS dmg for Apple silicon and one
> for Intel, ad-hoc signed and not notarized, and an x86-64 Linux AppImage and deb, unsigned,
> built by CI. It updates itself when you ask it to, never on its own: see
> [Updating](docs/guides/desktop.md#updating).)

**Platform support.** Every row names what proves it — `CI:<job>` is a workflow job,
`checklist:<section>` is a documented manual walkthrough, `community` is user-reported
and not verified by us. Details and the `[models]`-extra per-arch reality:
[Platforms](docs/guides/platforms.md).

| Platform | Support | Proof |
|---|---|---|
| Linux x86-64 | first-class | `CI:merge/python-suite (ubuntu-24.04)` + `CI:breadth/ubuntu (ubuntu-24.04)` + release smoke |
| Linux arm64 | first-class | `CI:breadth/arm (ubuntu-24.04-arm)` + release smoke |
| macOS Apple silicon | first-class | `CI:merge/python-suite-macos (macos-26)` + `CI:breadth/macos (macos-26)` |
| macOS Intel | best-effort | `CI:release/desktop-mac smoke (x64)` boots the bundled backend on `macos-26-intel`; the test suite runs on Apple silicon only |
| Windows via WSL2 | supported | `checklist:Windows via WSL2` — [Platforms](docs/guides/platforms.md) |
| Windows via Docker Desktop | supported | `checklist:Windows via Docker Desktop` — [Platforms](docs/guides/platforms.md) |
| Windows native | not supported | — |

## <a name="privacy"></a>Privacy

**No analytics, no crash reporting, no usage tracking.** PersonalClaw collects nothing about
how you use it and sends no usage data anywhere. It's single-user and self-hosted; your
conversations, memory, and knowledge never leave your machine unless *you* wire up a remote
provider app. Exports exclude credentials by design.

**The libraries it runs models on are held to the same.** Some report on their use by default:
onnxruntime (speech-to-text, voices, text recognition) starts its maker's telemetry as it loads,
and the Hugging Face library pings the Hub. Every process PersonalClaw starts switches that off
with each library's own setting, and keeps their caches in PersonalClaw's home.

**One outbound call you should know about.** PersonalClaw asks GitHub whether a newer release
exists, on its own: when it starts, then every 12 hours by default while the dashboard is open
(`updates.check_interval_hours`, `config/loader.py`), identifying itself with a
`personalclaw-update-check` User-Agent. The desktop app asks the same for itself, a minute after
it starts and then once a day, with the same User-Agent, and downloads a new version only when you
press for it. On a source checkout the same check also runs `git fetch`
against the checkout's own `origin`. It sends no usage data, but it is a network request, so
GitHub sees your IP, as it would for any HTTP call.

**You can turn that check off.** Set `updates.check_enabled` to `false` in your config (or turn
off **Automatic update checks** in Settings → Updates) and the update check makes **zero**
calls to GitHub on its own: no check at start, none on the schedule, none when a page shows the update
status, no staged install, and none from the desktop app. **Check now**, **Check for Updates…**,
**Update** and `personalclaw update` still reach GitHub, each only when you start it. While the check is on, `updates.check_interval_hours`
(1–168) tunes how often it runs. `updates.auto` is a separate, orthogonal control — it gates
whether an available update is *applied*, not whether the check happens: `off` (the default)
only notifies, while
`staged` applies at the next safe point (held while a session or subagent is running, and only
ever the resolved release tag, never raw `main`). Only a source checkout applies on its own; a
pip or uv install, the container and the desktop app are always notify-only.

**The small default model is a download you start.** It is fetched once, only when you ask for
it, from a pinned revision on Hugging Face, and checked against a recorded sha256 before it is
installed. Like the code map's grammars and the models an app fetches, it goes through the
network egress guard, redirects included, so a host you put on Denied hosts in Settings →
Security → Network egress is never reached.

## Supply chain

The release pipeline practices the install-time gating the product itself preaches:
builds run in CI from a committed lockfile (`uv.lock`, installed with `uv sync
--locked`), and the gateway image and the desktop app install the same pinned, hash-checked
versions; PyPI publishing uses **Trusted Publishing** (OIDC — no long-lived tokens
stored anywhere) behind a manual owner-approval gate; every release attaches **syft
SPDX-JSON SBOMs** for the wheel and both architectures of each image, plus
**build-provenance attestations** for the wheel and images; and Dependabot watches the
pip, npm, and GitHub-Actions ecosystems weekly. A dependency audit of what ships (`pip-audit`
on the locked Python graphs, `npm audit` on the npm lock) runs on every pull request and every
night, and fails on a new high or critical finding that no live waiver covers.

## Documentation

- [Getting started](docs/guides/getting-started.md) — install → first chat.
- [When PersonalClaw is not the right tool (yet)](docs/guides/when-not-to-use-personalclaw.md) — eleven situations where you should walk away today, each with the file or recorded decision that makes it true, and which limits are permanent design boundaries rather than unfinished work.
- [Keyboard shortcuts](docs/guides/keyboard.md) — every key, and the rules ⌘Enter follows to approve only the request in focus, with a second confirmation for a delete, a change outside the chat's folder, a send to other people, spending, and a tool that says nothing about what it does.
- [Working inside a chat](docs/guides/chat-surface.md) — the nine things the chat surface does beyond a send button: rewind to any earlier message, branch a conversation two ways, have a plan approved before anything runs, let a queued message cut in, find and quote, follow-up suggestions, the streaming reveal, and putting part of your screen into the conversation.
- [Automations you can leave alone](docs/guides/automations.md) — the three guarantees about unattended runs (a failure reaches your inbox even when delivery is off; a gated run is labelled inert, not green; a run whose host died is terminalized), each with the surface it is checked on, plus a recipe that falsifies all three in one automation.
- [Remote access](docs/guides/remote-access.md) — reaching your dashboard from outside your home network (tunnel + password + 2FA), and what it does *not* protect you from.
- [Companion apps](docs/guides/companion-apps.md) — a phone or a second machine on your own network: pairing, the optional LAN discovery (off by default), and exactly what it announces.
- [Build a channel app](docs/guides/build-a-channel-app.md) — bringing a new chat app or mailbox to PersonalClaw: the transport/delivery obligations, trust and pairing, and the conformance kit.
- [The desktop app](docs/guides/desktop.md) — the native capabilities a browser tab cannot offer: global push-to-talk (what it captures, when, and how you can always tell), and why system audio is microphone-only.
- [Use it from your editor](docs/guides/use-from-your-ide.md) — exposing six read-only MCP tools to your editor's assistant: minting the surface token, the client config, why it is same-machine-only, and the kill switch.
- [Writing skills](docs/guides/skills.md) — turning a procedure you keep restating into a skill: when it is the right container, the four tiers and which two are install sources rather than search paths, and how trigger phrases and semantic surfacing decide what the model actually sees.
- [Architecture overview](docs/architecture/overview.md) — the system map (with diagrams).
- [Configuration reference](docs/reference/configuration.md) · [CLI](docs/reference/cli.md) · [API](docs/reference/api-overview.md) · [HTTP routes](docs/reference/api-routes.md)
- Roadmap — maintainer-owned and deliberately not in this repo; the written way in is the
  [contribution intake path](CONTRIBUTING.md#the-model). Each page cites the code that
  actually decides, and the code is the authority.
- [Visual showcase](SHOWCASE.md) — every screen, light and dark.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for the engineering doctrine (clean-break-within-class,
provider-agnostic core, validate-as-a-user) and dev setup. First-party apps live in the
[PersonalClawApps](https://github.com/PersonalClaw/PersonalClawApps) repo — the community front door.

Looking for somewhere to start? The
[good-first-issue](https://github.com/PersonalClaw/PersonalClaw/issues?q=is%3Aopen+label%3Agood-first-issue)
label marks well-scoped work that needs little context.

**Questions, ideas, showing off what you built:**
[Discussions](https://github.com/PersonalClaw/PersonalClaw/discussions) — Q&A for help,
Show and tell for what you've made, Ideas for feature thinking. Bugs go to
[Issues](https://github.com/PersonalClaw/PersonalClaw/issues) instead, so they can be tracked
and closed.

The roadmap is maintainer-owned, but not opaque: propose changes in
[Discussions → Ideas](https://github.com/PersonalClaw/PersonalClaw/discussions/categories/ideas)
rather than by PR'ing the owner's internal roadmap (not in this repo). See
[the intake path](CONTRIBUTING.md#the-model).

## License

[MIT](LICENSE) — and, as of **2026-09-18**, four commitments about keeping it that way:

- **MIT only.** PersonalClaw has been MIT since its first commit and has never been under any
  other licence. No dual licensing, no "open core" tier, no source-available or
  sustainable-use variant.
- **No CLA.** There is no contributor licence agreement and none is planned. Contributions
  come in under the [DCO sign-off](CONTRIBUTING.md) and stay MIT — nobody is asked to assign
  copyright, which means nobody here holds the paperwork it would take to relicense your work.
- **No telemetry.** No analytics, no crash reporting, no usage pings. See
  [Privacy](#privacy) for the single outbound call the product makes and how to switch it off.
- **No relicensing of already-published releases.** Every version already on PyPI, GHCR and
  the GitHub releases page is MIT permanently. A hypothetical future licence change could
  only ever apply to *new* releases; it could not reach back to the one you installed.

These are commitments, not a legal instrument — but they are **enforced against the tree**,
which is the part a promise usually lacks. `tests/rails/test_licence_governance_tree.py` reds
CI on a licence identifier that stops saying MIT anywhere in the repo, on a rewrite of
`LICENSE`'s grant text, and on a `CLA`/`CONTRIBUTOR_LICENSE_AGREEMENT` file appearing;
`tests/rails/test_network_egress_hosts_tree.py` reds it on a new outbound host. So changing any of the
four takes a deliberate, reviewable edit to committed artifacts — never a quiet one.

Why say this at all: several self-hosted AI projects have relicensed, added a CLA, reserved
stricter future terms, or been acquired without a licence commitment, and their users left
over it. PersonalClaw wins that comparison by having done none of it — which is invisible
unless it is written down.
