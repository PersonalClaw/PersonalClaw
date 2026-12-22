# CLI reference

The `personalclaw` command is the single entry point (installed by
`pip install -e .` via the `personalclaw` console script; source:
`src/personalclaw/cli.py`). Run `personalclaw <command> --help` for the live help
text — this page mirrors it.

## Global options

| Flag | Effect |
|---|---|
| `--version` | Print the version and exit. |
| `-v` / `--verbose` | Increase log verbosity (`-v` INFO, `-vv` DEBUG). Overrides the persisted `agent.log_level`. |

Commands that talk to a running gateway (`chat`, `run`, `status`, `token`, `logout`, `spawn`,
`auth revoke`, `auth rotate-key`, `cron trigger`, `doctor`) reach the gateway of the home they
run for: the one at the port that home's gateway recorded in its home once it listened, or at the
port `--port` or `PERSONALCLAW_PORT` names (`--port` first). No other port is assumed. Before
anything that carries a credential is sent, the gateway there is asked which home it serves
(`GET /api/healthz`, whose `home_id` is a fingerprint of the gateway's home), and another home's
gateway, or a program that is not a gateway, is refused with a sentence that says so: the home's
local secret goes to its own gateway and nowhere else. None of these requests goes through a proxy
from the environment. With no gateway of the home running, a command says so and names the command
that starts one; `run` starts its own for the turn, `auth revoke` and `auth rotate-key` change the
home directly, and `doctor` measures in its own process. `stop` and `restart` find the gateway from
the same record, and their `--port` only checks it.

## Exit codes and output streams

| Exit | Meaning |
|---|---|
| `0` | The command did what you asked. |
| `1` | It ran and refused or failed: no gateway is running, the job id is not there, a check found a problem, or it did not do what it was asked because another run holds its lock. |
| `2` | The command line is wrong, and the usage is on stderr: `personalclaw` alone, a group with none of its commands (`personalclaw cron`), a required argument that is missing or empty, two options that exclude each other (`cron add --every 60 --cron "0 9 * * *"`). |

`--help` prints on stdout and exits `0`. `auth`, `incident` and `push` alone show their status
and `skills` alone lists the installed skills; every other group needs one of its commands.
A command whose section below lists its own codes (`gateway`, `chat`, `run`) follows that list.

A check exits with its verdict. Each of these prints its report on stdout and exits `1` when it
finds what it checks for: `status` when no gateway of this home is running, `doctor`, `security
audit` and `memory audit` when the scan finds something or could not open memory to scan, `security
verify` over a broken chain, `backup validate` over a damaged export, `eval` when a scenario fails
and `eval-gate` when the proposal regresses. `backup export` and `footprint --reclaim` exit `1` when
another run holds the lock, so nothing was exported or reclaimed, and `project import` and `restore`
when they left something unchanged. A report of a state keeps `0`: `incident status` while incident
mode is on, and `ablation` when nothing is due.

stdout carries only what a command makes, the same at a terminal and in a pipe. A command that
makes something prints it alone, one value per line (`token`'s link, `pair`'s code, `inbound token
create`'s token), so `personalclaw token | pbcopy` copies the link and `url=$(personalclaw token)`
captures it. `--explain`, where a command has it, says on stderr what that is, how long it lasts
and what to do next, after the value and never repeating it. A warning that the value will not
work as printed, and every warning an action prints, is on stderr. `--json`, where offered, prints
one document: every key always there, `null` where the command could not learn the value, `[]`
for none; its keys are what scripts read, and text for a person can change between releases. A
refusal, failure or usage message goes to stderr and stdout stays empty; a check whose report is
its answer (`status`, `doctor`, `security audit`, `memory audit`, `security verify`, `backup
validate`, `eval`, `eval-gate`, `inbound token show`, `skills verify`, `automation
verify-migration`, `service status`, `push test`, `capture import`) prints the report
on stdout either way, and its exit status says whether it passed; `project import` and `restore`
keep their summary on stdout when they left something unchanged.

## `personalclaw gateway`

Start the PersonalClaw server (dashboard + channels). This is the long-running
process everything else talks to.

Started at a terminal, it prints a sign-in link for the dashboard, and opens it in the
default browser unless `--no-open` (or `dashboard.auto_open_browser: false`) says not to.
When its output goes to a file instead (a service's log, the `gateway-restart.log` a
detached `personalclaw restart` writes, a container's logs, a pipe), it prints the
dashboard's address without a sign-in link and says to run `personalclaw token` for one;
a link it opens in the browser goes to the browser only. A gateway that nobody started at a
terminal opens no browser, whatever its command line says, so it makes no link at all: the
service (at its install, at each login or boot, and at every restart), a detached
`personalclaw restart`, a container started in the background. Nor does a restart of a
gateway started at one (the dashboard's Restart, an applied update) open one: the restarted
gateway starts with `--no-open`. Each start ends the startup link of the start before it,
when no browser opened that link.

**One gateway serves a home.** Before it does anything else, a gateway takes its home's claim, a
lock on `gateway.lock` in the home, and it holds it until it exits; the system lets go of it
however the gateway ends, a crash included. A start on a home that another gateway already serves,
whether from a terminal, the desktop app, a service, `personalclaw run` or a script, ends there:
before it seeds, binds a port, records where it listens or writes the home's local secret. It
writes nothing into the home, and its last line on stderr says which gateway serves it:

```
PersonalClaw did not start: another gateway already serves /home/user/.personalclaw-dev (pid 4711, http://127.0.0.1:20417). Use that one, or stop it first: PERSONALCLAW_HOME=/home/user/.personalclaw-dev personalclaw stop
```

Until the gateway serving the home has recorded where it listens, and shown at that address that it
is the home's, the parenthesis reads `(it is still starting)`. The record a stopped or crashed
gateway left stops no start. A home whose lock cannot be taken (a link at `gateway.lock`, something
there that is not a file, a disk that cannot lock files) is not served: the start says why.

**An older PersonalClaw is refused a home a newer one used.** The claim also keeps the newest
version that has served the home, in `gateway.version.json` (raised by each newer start, left alone
by an equal one), since an older version could lose what the newer one saved: it reads the newer
one's files and writes them back in its own older shapes. A start of an older version ends at the
claim as a served home's does, writing nothing, and says so:

```
PersonalClaw 0.3.6 did not start: this home was last used by PersonalClaw 0.3.7, and an older version could lose what the newer one saved. Update to 0.3.7 or newer here. To roll back on purpose, take a snapshot first (`personalclaw snapshot`), then start once with `PERSONALCLAW_ROLL_BACK_FROM=0.3.7`.
```

`PERSONALCLAW_ROLL_BACK_FROM` is that one start's word that the rollback is meant. It must name
exactly the version the home last had, so one left set from an earlier rollback allows no other;
the start then lowers the stamp to its own version and takes the variable out of its environment,
so nothing it starts and no restart of it carries it on. Settings → Updates' **Roll back** sets it
for the restart it makes, `personalclaw update` says it when it installs an older release, and
`personalclaw restart` applies it itself for a home a service serves, since the service manager
starts the gateway with an environment of its own. A home whose stamp cannot be read, or has a
link in its place, is not served either: the start names the file and says to move it aside if no
newer PersonalClaw has used the home. Versions are ordered as they ship, so `0.3.7.dev1` and
`0.3.7rc1` are older than `0.3.7`. The Linux service's unit does not restart a start its home
refused (`RestartPreventExitStatus=3 4`); macOS's launchd has no such setting, and retries it.

| Exit | Meaning |
|---|---|
| `0` | It stopped because it was asked to. |
| `1` | It could not start, or stopped on an error: its port was taken, its home's lock could not be taken, governance could not be established, a restart could not start its new image. |
| `2` | The command line is wrong or names what it may not use: `--port abc`, `--approval yolo` on the default home, a `--seed` fixture that does not exist or a target that is not empty. |
| `3` | Another gateway already serves this home. Nothing in the home was changed. |
| `4` | A newer PersonalClaw has used this home. Nothing in the home was changed. |

| Flag | Effect |
|---|---|
| `--headless` | Run without the dashboard: none of its pages are served (the dashboard itself, its sign-in and device-pairing pages), and no dashboard address, sign-in link or SSH tunnel instructions are printed. Everything else runs as it does with it: the installed apps, channels, automations, and the API that the CLI and the agent's tools use, behind the same sign-in. |
| `--no-crons` | Skip the cron scheduler — use when another instance handles cron execution. |
| `--no-open` | Do not auto-open the dashboard URL in the browser on startup. |
| `--port PORT` | Override the dashboard port — an integer, or `auto` for an OS-assigned ephemeral port. Falls back to config when omitted. |
| `--json-ready` | Print one `PERSONALCLAW_READY:{...}` line (port, token, token_expires_in, token_expires_at, pid, home, window_door) once bound — for test harnesses. The token is an owner sign-in: send it as `Authorization: Bearer`, or open `/?token=` with it in a browser. It lasts as long as a browser sign-in (`auth.session_ttl`, 30 days by default); treat captured stdout as sensitive. |
| `--approval {reads,yolo,interactive}` | How the agents PersonalClaw runs in the background (a subagent, and the agent an automation or a workflow step starts) have their tool calls approved. `reads` approves a tool that declares it only reads and a read-only shell command, and asks for the rest; `yolo` approves every call (refused unless `PERSONALCLAW_HOME` is explicitly non-default); `interactive` asks, as omitting the flag does. A chat keeps its own approval mode. |
| `--test-mode` | Convenience bundle: `--port auto --no-open --json-ready --approval reads` (explicit `--port`/`--approval` win). |
| `--seed FIXTURE` | Dev tool: populate `$PERSONALCLAW_HOME` from a named fixture (under `tests_fixtures/`) before starting. Refuses the main gateway home (`~/.personalclaw`) and non-empty targets. It seeds once: a restart of that gateway (the dashboard's Restart, an update) serves the home as it is, and seeds nothing again. |
| `--seed-replace` | With `--seed`, stop the home's tmux server and empty `$PERSONALCLAW_HOME` before copying; the lock this start holds on the home stays. Never overrides the main-home rail, and never touches a home another gateway serves: that start is refused before anything in the home is touched. |
| `--seed-local-model` | Bind a local Ollama provider into `$PERSONALCLAW_HOME` after seeding, so the home can run a real chat turn. Conditional and never fatal — see below. |
| `--local-model-endpoint URL` | Endpoint for `--seed-local-model` (default `http://localhost:11434`, or `$PERSONALCLAW_LOCAL_MODEL_ENDPOINT`). |
| `--local-model MODEL_ID` | Model to bind (default: the endpoint's most recently modified chat-capable model, or `$PERSONALCLAW_LOCAL_MODEL`). |
| `--local-model-apps-dir DIR` | Local checkout of the apps repo to install the `ollama-models` provider app from, when it is not already installed in the home (or `$PERSONALCLAW_LOCAL_MODEL_APPS_DIR`). |

Three fixtures ship:

| Fixture | Contents |
|---|---|
| `empty` | A bare home — just the `fixture.yaml` marker. Everything else is created on first boot. |
| `demo-home` | A home that looks used, for screenshots and demos: two projects with briefs, three task lists, ten tasks spanning every status (one blocked on a real dependency), markdown memory (preferences, project context, two days of history), five knowledge docs, and one completed loop with a three-phase plan. Onboarding is pre-completed, so it boots straight to the dashboard. Semantic/episodic memory *records* are still not included — that store is SQLite-only with no text tier, unlike the markdown memory the fixture does carry. **No model provider** — the fixture is a byte-identical copy on every machine, so it cannot carry any one machine's endpoint; `--seed-local-model` is the step that binds one. |
| `six-month-home` | A home an earlier release (0.1.3) wrote across six months of use, through that release's own writers: `config.json`, run history for two scheduled jobs, Inbox and notification settings, a loop, the memory database, markdown memory and a knowledge database. Seed it to check that a home an older release left behind still loads; `six-month-home.manifest.json` beside it records what each store holds, and `tests/test_state_survival.py` holds a fresh build to that record. No model provider, for the same reason as `demo-home`. |

### Binding a model into a seeded home

A seeded home carries no model provider, so the three surfaces that exist only as the
product of a turn are empty: `/api/sessions` is `0`, `/api/approvals` is `[]` (an
approval is written by the tool-permission gate on a real turn), and `/api/artifacts` is
`[]` (artifacts are agent-produced). `--seed-local-model` closes that in the same
command:

```
PERSONALCLAW_HOME=~/.personalclaw-demo \
  personalclaw gateway --seed demo-home --seed-replace --seed-local-model
```

It probes Ollama's `/api/tags` and, only when a server answers with a usable model, does
three things: confirms or installs the `ollama-models` provider app, writes the
`providers[]` entry into `config.json`, and binds the `chat` use case (plus `embedding`,
when the endpoint has an embedding model) in `active_models.json`. No credential is
involved — a local Ollama needs none, which is why it is the provider on this path.

It degrades rather than half-populates. If nothing is listening, if the endpoint has no
chat model pulled, or if the provider app is neither installed nor reachable from a
local app source, **nothing is written**: the home is exactly what the fixture copied,
the gateway starts normally, and one `seed-local-model: skipped_…` line names which
precondition failed and how to satisfy it. The exit status is unaffected, so a machine
with no Ollama seeds exactly as it did before the flag existed.

To bind a home that already exists — an evals cell home, a research-lab home — without
re-seeding it or booting a gateway:

```
PERSONALCLAW_HOME=… python -m personalclaw.seed_local_model
```

## `personalclaw chat`

Chat with your assistant from the terminal. The chat runs in your running gateway: it is a
chat like one you start in the dashboard, with your assistant's name, its memory and its
tools, and it stays in the dashboard's chat list, where you can go on with it.

| Flag | Effect |
|---|---|
| *(no flags)* | Chat until you type `exit` (or `quit`) or press Ctrl+D. Your first message opens the chat. |
| `-m, --message TEXT` | Send one message, print its reply, and exit. An empty or whitespace-only message is refused (exit 2). |
| `--model NAME` | Model for this chat (default: the chat model bound in Settings → Models & Providers → Models). |
| `--agent NAME` | Agent to chat with, an agent CLI's included (default: your default agent). |
| `--project PROJECT` | Project to open the chat in, by its name or its id. A name two projects share is refused with both ids (exit 1). |
| `--session NAME` | Go on with the chat named `NAME`, or open it under that name the first time. It is an attended chat like any other, never one of `run`'s. A name holds letters, digits, `-`, `_` and `.` (anything else: exit 2). |
| `--cwd DIR` | Folder the chat works in, set as the chat opens and before your first message (`--cwd .` for the shell's folder). A folder the gateway refuses (not a folder, or a sensitive path) ends the command with its reason and no message sent (exit 1). Without it the chat works where a New chat does. |
| `--port PORT` | Port of this home's gateway (default: the port it recorded when it started; `PERSONALCLAW_PORT` names one too). A gateway there that is not this home's is refused. |

The reply streams to stdout. A call that asks for approval waits for your answer as it does
in any chat: it is listed in the dashboard (Home, the Inbox and the chat itself) and on your
phone, and asked on the chat channel your approvals go to. The terminal says on stderr what
is waiting and how it ended (Approved, Denied, Expired or Cancelled). Notices and errors go
to stderr too, so `personalclaw chat -m '…' > reply.txt` keeps the reply alone.

Ctrl+C during a reply stops that turn in the gateway, as Stop does in the dashboard: a call
still waiting for approval is cancelled and never runs. Ctrl+C at the `you>` prompt leaves
the chat.

`chat` needs the gateway. With none running on the port it says so, with the command that
starts one (`personalclaw gateway`, or `personalclaw restart` when a service is installed for
this home), and exits 1. Like `run`, it must share that gateway's `PERSONALCLAW_HOME`: it
signs in with the home's local secret.

Exit code is `0` when the message's turn completed (or you left the interactive chat), `1`
when no gateway is running, the chat could not be opened as its flags asked (a project no name
or id finds, a folder refused), the turn did not complete (it failed or was stopped) or the
connection to the gateway failed, and `2` for an empty `-m` or a `--session` name it can't take.

## `personalclaw run`

Run ONE headless turn against the local gateway and exit — the scripting/CI entry
point. Like `chat`, `run` drives the same `POST /api/chat` + `/api/ws` pair the dashboard
uses, so a scripted turn is gated exactly like an interactive one. Unlike `chat`, its turn is
unattended (see the safety posture below): nobody is there to answer an approval.

| Flag | Effect |
|---|---|
| `-p, --prompt TEXT` | **Required.** The prompt for this turn. An empty or whitespace-only value is refused (exit 2). |
| `--format {plain,json,streaming-json}` | `plain` (default) = the reply's text only, pipes cleanly; `json` = the run's [result](#the-result), printed on every path, a refused setup included; `streaming-json` = NDJSON: a `run_started` record first, then the `chat_chunk`/`tool_call`/`chat_done` WS frames the dashboard consumes, and last a `run_result` record, the same result `json` prints. |
| `--agent NAME` | Agent to run the turn as (default: the configured default agent). |
| `--model NAME` | Model override for this turn. |
| `--session KEY` | Continue a **named persistent** session (`inbound:cli:<key>`). Omitted = a fresh stateless one-shot per invocation. |
| `--cwd DIR` | Working directory for the turn's tools. A folder of its own (not the workspace) also runs the turn on Settings → Models & Providers → Models → Code & tools, while that binds a model, as a chat working in a folder does. |
| `--allow` | Grant write/execute tools, and approve the run's calls without asking. **Default is read-only.** |
| `--timeout SECS` | Ceiling on the turn (default 600). When it passes, `run` stops the turn in the gateway before it exits. |
| `--port PORT` | Port of this home's gateway (default: the port it recorded when it started; `PERSONALCLAW_PORT` names one too). A gateway there that is not this home's is refused. |

The exit code follows the result's `ending`: `0` for `answered`, `1` for any other ending (the
turn stopped or failed, ran past its `--timeout`, lost its connection, or never started: a
refused setup, or `--allow` the operator's approval ceiling refuses), `2` on a refused
invocation (a blank prompt), and `3` when no gateway of this home could be reached or started.
A run that Ctrl+C, SIGTERM or a closed terminal ended exits as that signal ends a program (130
for Ctrl+C, 143 for SIGTERM), so a script running it stops too. The code follows how the gateway
says the turn ended, not the error rows along the way: a transient failure the gateway retried
and then finished exits `0`.

### The result

`--format json` prints one `RunResult` (`run_result.py`, shared contracts §3.9), read from the
turn's own record (`GET /api/chat/sessions/{session}/turns/{message_id}`, by the id the run
names its message with). Every field is always there:

| Field | What it holds |
|---|---|
| `format_version` | `1`. |
| `session`, `message_id` | The run's chat, and the id of the message its turn started with. |
| `outcome` | How the turn ended in the gateway: `complete`, `stopped`, `error` or `interrupted`; `null` when it never started, or the gateway could not be asked. |
| `ending` | How the run ended, as one closed word (below). |
| `steps` | The inferences the runtime says it made; `null` when it does not say. |
| `duration_ms` | How long the run took. |
| `usage`, `usage_with_helpers` | The turn's tokens and cost (`input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_creation_tokens`, `cost_usd`, `priced`, …), and with the helpers it started added; `null` when the runtime reported none. |
| `refused` | Each call a gate refused before it ran: `tool_call_id`, `tool`, `refused_by` (the gate: `task_mode`, `deny_list`, `hook`, `run_bounds`, `no_one_to_ask`, …) and `refused_rule`. A call that ran is never listed, whatever its output says. |
| `errors` | Each error the turn, or the run, ended with: `code`, `message`, `retryable`. |
| `text` | The shown reply's text. |
| `structured` | `null`; a turn with a result schema fills it. |
| `helpers` | Each helper the turn started: `work`, `agent`, `state`, `ended_at`. |

`ending` is one of:

| Ending | When |
|---|---|
| `answered` | The turn finished its answer. |
| `stopped` | A Stop, or a stop signal to the run, ended it. |
| `time_limit` | The run's `--timeout` passed, and the run stopped the turn (`errors`: `turn_timeout`). |
| `connection_lost` | The run's connection to the gateway closed (`errors`: `turn_connection_lost`). |
| `gateway_interrupted` | The gateway restarted or shut down before the turn finished. The run does not send it again, and says on stderr whether its work is left for you to review (a call that may have changed something) or nothing it did would repeat. |
| `refused_to_start` | The run's chat, its task mode or its grant was refused before the turn, or no gateway could be reached (`errors`: the gateway's code, or `gateway_unreachable`). |
| `needs_approval` | The door answered while the turn waits on an approval (the chat-completions door; a `run` turn has nobody to ask). |
| `error` | Any other failure; `errors` says which. |

`run_started`, the first line of `--format streaming-json`, says who answers the run, under
what posture: `format_version`, `gateway` (`version`, `api_version`), `session`, `agent`,
`runtime` (`native`, or `acp:<cli>`), `model_ref`, `task_mode`, `memory_mode`, `grants`
(`["trust"]` with `--allow`), and `tools`, `mcp` and `apps`, which are `null` until the gateway
reports their readiness. A field the gateway was not asked (it could not be reached) is `null`.

### Safety posture

A `run` turn uses an `inbound:cli:` session key, which classifies as **unattended**, so
it resolves through the `HEADLESS` safety profile by construction.

* **Read-only by default.** The session's *task mode* is set to `ask`, so every
  non-read-only tool call is denied before the approval gate — the same gate the native
  runtime enforces, which Trust/YOLO cannot bypass. A tool the classifier cannot read
  (an opaque shell command, an unlabelled external MCP tool) is **denied**, not allowed.
* **A tool that only reads runs**, in both modes: it declares it only reads, and a read asks
  nobody. Any other call that asks for approval is declined in read-only mode, since nobody is
  there to answer it.
* **`--allow` is the explicit write grant**, in two parts: task mode `agent` admits the calls
  that change things, and Trust on the run's own chat approves them, because a headless turn
  has nobody to ask. Trust for one chat answers that chat's approvals only. The operator's
  approval ceiling bounds it like any grant: under `approval: ask` the run stops before its
  turn, saying why. The Trust is the run's, for its turn: the gateway ends it when that turn
  ends or is stopped, so a helper's report the run did not wait for, or the next run of the same
  `--session`, gets none of it, and a call it asks about is declined.
* **The posture is always announced on stderr**, for both modes, so stdout stays
  pipeable and a script is self-documenting about what it asked for.
* **An agent CLI is held the same way, for the calls it asks about.** The turn tells the
  CLI the mode in which it asks PersonalClaw first, so in read-only mode each change it asks
  about is denied before anything could approve it, and a call nothing approves is declined
  at once, with its reason, since nobody is there to answer it. A call the CLI's own settings
  let it run without asking is outside that: the run reports it, and stops the turn if it may
  have changed something, which the posture line says
  ([limitations §1](../security/limitations.md#1-an-agent-cli-is-held-to-the-rails-only-for-the-calls-it-asks-about)).
* Spend is attributed to the SpendMeter run scope `cli`, under the `HEADLESS` profile's
  budget (your configured per-day ceiling).

### When a run ends before its turn

The turn runs in the gateway, not in the command, so a run that stops waiting for it stops it
there first, as Stop does in the dashboard: when its `--timeout` passes, on Ctrl+C, SIGTERM (a CI
job cancelled, a `timeout` wrapper) or its terminal closing, and when its connection to the
gateway closes. The gateway ends the run's Trust before it asks the turn to stop, so no call is
approved on it while the turn winds down, and the run follows the turn until the gateway says it
has ended. stderr says what ended the run and what the gateway did; the result's `ending` is
`time_limit`, `stopped` or `connection_lost`, and its `text` is what the turn said before it
stopped. A second Ctrl+C stops the waiting at once.

When the gateway cannot be told (it has gone away), `run` says so, with the command that starts
it again. A turn still running in a gateway nothing reaches keeps going to its end, and the
run's Trust ends with it.

### Gateway lifecycle

`run` probes `/api/healthz` on the resolved port. If a gateway is already running it
**reuses** it (minting a token via `.local_secret`, so `run` must share that gateway's
`PERSONALCLAW_HOME`) and leaves it running. If none is running, `run` starts a
**transient** gateway on an ephemeral port, uses its `--json-ready` handshake, and kills
it by pid on exit.

### CI smoke test

```bash
# One turn, machine-readable, fails the job on a turn that did not answer.
personalclaw run -p 'Reply with exactly: OK' --format json | jq -er 'select(.ending == "answered") | .text'
```

A ready-made script and GitHub Action live at `scripts/ci_smoke_run.sh` and
`.github/workflows/headless-run-smoke.yml`.

## `personalclaw setup`

Install agent config and configure credentials (interactive wizard).

| Flag | Effect |
|---|---|
| `--agent-only` | Only install agent config; skip credential prompts. |
| `--clean` | Fresh install — don't merge MCP servers/tools from existing config. |
| `--mode {docker,service,none}` | Deployment mode: print the README's one-container `docker run`, the system service (systemd/launchd) install, or nothing. |
| `--provider RUNTIME` | Set the runtime an agent runs on when it names none: `native` (the built-in loop, on the models bound in Settings → Models & Providers → Models), `acp`, or `acp:<cli>` for a connected agent CLI. Any other value is refused. The chat model itself is chosen in Settings → Models & Providers → Models. |
| `--credential NAME[=VALUE]` | Save a secret under `NAME` in the credential store Settings → Secrets lists, where `{{secret:NAME}}` and a provider's `credential` read it. The value comes after `=`, else from the environment variable `NAME`. A value under 8 characters or over 16,384 bytes is refused on stderr, with exit 1, and nothing is stored. |
| `--app NAME` | Run only the named installed app's setup step. |

With `--mode`, `--provider` or `--credential`, `setup` applies those flags and runs none of its
other steps, so it asks nothing; add `--agent-only` to install the agent config as well.

A step that fails never ends on "Done!". It says why on stderr and `setup` goes on to the
next step, then ends on a summary naming each failed step with the command that runs it
again (`personalclaw setup`, `personalclaw setup --agent-only`, or
`personalclaw setup --app NAME` for an app's step), and exits 1. What the other steps did
stays saved, and running `setup` again is safe: Enter at a prompt keeps its answer.

While `PERSONALCLAW_WORKSPACE` is set, the workspace step shows that folder and asks
nothing: the variable wins over a folder saved here.

## `personalclaw doctor`

Verify the PersonalClaw setup (credentials, model bindings, channel tokens,
directories, and each agent CLI an installed agent app set up).
Its `git:` row shows the git on `PATH` and its version, and fails for a git older than
2.12, which PersonalClaw's git refuses.

Doctor starts no agent CLI unless you ask it to. For each one it reports whether the CLI
is installed and what its last Test found (the Test on its card in Settings → Models & Providers → Providers);
one nobody has tested reads as installed and not started, which is not an issue.

The check changes none of your configuration. Its **MCP Tools** rows read the agent runtime config,
`agents/personalclaw.json` in the home: whether the entry for PersonalClaw's own server starts a
program that is on this machine, and whether `@personalclaw-core` is in `tools` (the tools the
agent is offered) and in `allowedTools` (the tools it runs without asking). A missing server
entry, or a command that is not a program here, is an issue; its repair is the Fix on the same
check in Settings → Health → Doctor → Tools, which shows what it writes and asks first, and a gateway start
sets the entry up again too. The two lists are yours: doctor says where the server stands in them,
and neither doctor nor any Fix adds a tool to either.

Its **Backups** row is the Doctor page's check of the scheduled backups: whether the last
snapshot and the last export worked, a failure in the words Settings → Backups & Data → Backups uses, how many
runs in a row it has lasted, what to do about it, and the newest snapshot a restore can still
bring back. It reads the backup record of this home, which the gateway writes, so it needs no
gateway running. A failure is reported there and does not fail the setup check.

With a gateway of this home running, the **Maintenance** score and deficits and each model
provider's row under **Provider Health** are the gateway's own: the score its Doctor page shows,
and each instance as its connection test found it (one that cannot be used says why, in its own
words). Doctor asks it with a token that lasts two minutes, minted with the home's local secret as
a sign-in link is, and listed under Settings → Devices & Access → Devices while it lasts. With none running,
the `measured:` row says the score was measured here, where no channel receives, and each provider
reads as registered and not tested.

| Flag | What it does |
|---|---|
| `--start-agent-clis` | Also start each of those agent CLIs once — its ACP handshake and one empty session, what its Test does — to check it runs and is signed in, and record the answer for its card. |
| `--paths` | Print the resolved install paths (reference docs, config, skills, install dir) as `key<TAB>path` lines, and exit. |
| `--crypto` | Check the cryptography library this install carries: a Fernet round trip and an X.509 certificate made and parsed back, after its version and its OpenSSL's, as `key<TAB>value` lines. Exits 1 if either check fails, or, naming why on stderr, if cryptography cannot load. |
| `--rebuild-routing-stats` | Refold `routing_stats.json` from the model-call audit log, and exit. |

## Gateway lifecycle

| Command | What it does |
|---|---|
| `personalclaw status [--port] [--json]` | Show runtime stats from this home's running gateway, or say that none is running and how to start it (and exit `1`), and the service installed for this home, if there is one, with whether it is running. `--json` prints `running`, `port`, `stats` (`uptime`, `sessions`, `subagents`, `cron_jobs`, `turns`, `lessons`, each `null` when the gateway did not say), `stats_unavailable` (`auth_required`, `http_<code>`, `unexpected_response`, `timeout` or `gone`, else `null`) and `service` (`name`, `path`, `running`, or `null`). |
| `personalclaw stop [--port]` | Stop this home's gateway, and return once it has exited. It finds the gateway from the record the gateway keeps in its home (its port and pid), so it needs no other program. `--port` stops it only if it listens on that port. With a service installed for this home and running, it stops the service and leaves it installed: it starts again at your next login (macOS) or the next boot (Linux), or with `personalclaw restart`. In a container it changes nothing and prints the host command that stops the container. |
| `personalclaw restart [--port]` | Restart the gateway: the service installed for this home, whether or not it is running (a gateway started outside it is stopped first), else stop this home's gateway and start a fresh one on the port it had. A home has one gateway, so a fresh one starts only once the old one has exited. A service installed for another home is left alone. In a container it changes nothing and prints the host command that restarts the container. |
| `personalclaw logs [-f] [-n LINES]` | Show gateway logs (`-f` live tail; `-n` line count, default 100). Reads the systemd journal (Linux service), the launchd service's two files (macOS), `~/Library/Logs/PersonalClaw/gateway.log` (what the gateway printed) and `gateway.err` (its log lines), each under its name, or `gateway.log` in the home (a gateway that is not a service). The log lines are the same as Settings → Health → Diagnostics → Live logs: the gateway's own, every loaded app's from the moment it loads, what each app's backend, background worker and engine print (masked, tagged with the app), and any library's warnings. |
| `personalclaw token [--port] [--ttl 20h] [--remote \| --bearer \| --json] [--explain]` | Print one line, this computer's sign-in link from this home's gateway: `http://127.0.0.1:<port>?token=…`. Open it in a browser to sign that browser in, or send the token after `?token=` as an `Authorization: Bearer` header from a script. `--remote` prints the link at `dashboard.url`'s address instead, for another device, and is refused while `dashboard.url` names none; `--bearer` prints the token alone; `--json` prints `url`, `remote_url`, `token`, `expires_in`, `expires_at` and `open_within` (`remote_url` `null` without a usable `dashboard.url`). It lasts 20 hours unless `--ttl` says otherwise (`30m`, `20h`, `7d`; at most `90d`, the limit for a long-lived credential — longer is refused, with a sentence saying why). `--explain` says on stderr what the link is and when it stops working. Every sign-in is listed under Settings → Devices & Access → Devices, where it can be signed out. Each run is a new sign-in, and at most 20 that no browser has opened are kept, so a script mints one and reuses it. |
| `personalclaw logout [--port]` | Sign every device and token out, everywhere. Each one's next request is told when and from where, and how to sign back in. |
| `personalclaw update [--to VERSION]` | Move this install to the newest release on its `updates` channel, or to its pinned release: it upgrades the wheel, checks out the release tag in a git clone, or prints the host's commands that replace a container's image. It installs with the tool that made the environment (uv or pip); when that tool is not on PATH it changes nothing and says what to run, and when the install fails it puts the git clone back on the commit it was on and exits 1 saying why. A Ctrl-C while it installs stops it the same way, says what that left and exits 130; once the install has finished, it says the update will finish. When that release is not newer than the one running (or is the pinned one, already running), it says so and changes nothing. A gateway that is running keeps its code until it restarts (`personalclaw restart`). `--to` pins that release first, which is also how you roll back. |

## `personalclaw service`

Manage the gateway as a system service — systemd unit on Linux
(`/etc/systemd/system/`, requires sudo) or launchd LaunchAgent on macOS
(`~/Library/LaunchAgents/`, no sudo). Survives SSH disconnect, auto-restarts on
crash, auto-starts on boot.

In a container there is no service: the container runtime keeps the gateway running
(the README's `docker run --restart unless-stopped`, or Compose's `restart:
unless-stopped`). Each subcommand there says so and changes nothing; `service status`
also says whether the gateway is running.

| Subcommand | What it does |
|---|---|
| `service install [--env NAME]… [--no-env NAME]…` | Install and start the gateway service, carrying the variables below from this shell. `--env NAME` carries one more, `--no-env NAME` leaves one out. |
| `service uninstall` | Stop and remove the gateway service, and stop the tmux server its home's persistent terminals and durable workers run in. |
| `service status` | Show service status (systemctl/launchctl) and the environment the installed service starts the gateway in. |

No start of the service opens a browser or makes a sign-in link, the one `service install`
makes included: the unit and the plist start the gateway with `--no-open`, and a gateway that
no person started at a terminal opens none anyway, so a unit an earlier release installed
opens none either. `personalclaw token` prints a link that signs a browser in.

On macOS, launchd writes the service's output to `~/Library/Logs/PersonalClaw/gateway.log`
and `gateway.err`. Both, and their folder, are readable only by you, and neither holds a
sign-in link: run `personalclaw token` for one. On Linux the output goes to the systemd
journal.

### The service's environment

A service is not started from your shell, so it does not see what your shell
exports. `service install` writes each of these into the unit or plist when the
shell running it sets it, and prints what it carried:

| For | Variables |
|---|---|
| PersonalClaw | `PERSONALCLAW_HOME`, `PERSONALCLAW_WORKSPACE`, `PERSONALCLAW_PORT`, `PERSONALCLAW_CREDENTIAL_BACKEND`, `PERSONALCLAW_FIRST_PARTY_APPS_DIR` |
| AWS: the Amazon Bedrock app and any AWS tool | `AWS_PROFILE`, `AWS_DEFAULT_PROFILE`, `AWS_REGION`, `AWS_DEFAULT_REGION`, `AWS_CONFIG_FILE`, `AWS_SHARED_CREDENTIALS_FILE`, `AWS_SDK_LOAD_CONFIG`, `AWS_CA_BUNDLE`, `AWS_ROLE_ARN`, `AWS_ROLE_SESSION_NAME`, `AWS_WEB_IDENTITY_TOKEN_FILE`, `AWS_STS_REGIONAL_ENDPOINTS`, `AWS_ENDPOINT_URL` |
| Where agent CLIs and model tools keep their files | `CLAUDE_CONFIG_DIR`, `CODEX_HOME`, `HF_HOME`, `HF_HUB_CACHE`, `HF_TOKEN_PATH`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_CACHE_HOME`, `XDG_STATE_HOME` |
| Which provider, region and model an agent CLI runs on (Claude Code, Gemini CLI) | `CLAUDE_CODE_USE_BEDROCK`, `CLAUDE_CODE_USE_VERTEX`, `ANTHROPIC_MODEL`, `ANTHROPIC_SMALL_FAST_MODEL`, `ANTHROPIC_SMALL_FAST_MODEL_AWS_REGION`, `ANTHROPIC_DEFAULT_OPUS_MODEL`, `ANTHROPIC_DEFAULT_SONNET_MODEL`, `ANTHROPIC_DEFAULT_HAIKU_MODEL`, `CLOUD_ML_REGION`, `ANTHROPIC_VERTEX_PROJECT_ID`, `GOOGLE_GENAI_USE_VERTEXAI`, `GOOGLE_GENAI_USE_GCA`, `GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION`, `GEMINI_MODEL` |
| Proxies and TLS trust | `HTTPS_PROXY`, `HTTP_PROXY`, `ALL_PROXY`, `NO_PROXY`, `https_proxy`, `http_proxy`, `all_proxy`, `no_proxy`, `SSL_CERT_FILE`, `SSL_CERT_DIR`, `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE`, `NODE_EXTRA_CA_CERTS`, `GIT_SSL_CAINFO`, `GIT_SSL_CAPATH` |

The service file sets `HOME` and `PATH` itself (and `USER` on Linux). Its `PATH` is
the `PATH` of the shell that ran `service install`, in the same order, with `~/.local/bin`,
`/usr/local/bin`, `/usr/bin` and `/bin` added at the end when it lacks them. Anything
that widens who can reach the gateway, such as `PERSONALCLAW_BIND_HOST`, is carried
only when you ask for it with `--env`.

**A secret is never written into a service file.** The systemd unit is readable
by every user on the machine, and the plist by any program running as you. A
variable whose name is a secret (`AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN`,
`GITHUB_TOKEN`, …) or whose value holds one (a proxy URL with a password in it)
is left out, even when asked for with `--env`, and `service install` prints a
sentence saying why. Save secrets in Settings → Secrets or with
`personalclaw setup --credential NAME=…` instead: the gateway puts every secret
saved there into its own environment when it starts, so the service and the
tools it runs see them.

To change what the service carries, set or unset the variable in your shell and
run `personalclaw service install` again.

## `personalclaw cron`

Manage scheduled jobs.

| Subcommand | What it does |
|---|---|
| `cron list [--json]` | List cron jobs. `--json` prints each as `id`, `name`, `enabled`, `ok`, `schedule`, `message` and `error` (a row that failed to parse has `ok` false and its first error), `[]` for none. |
| `cron add NAME MESSAGE (--every SECS \| --cron EXPR) [--channel NAME[:ID]] [--approval-mode auto] [--yes] [--json]` | Add a job with one cadence: an interval of more than 0 seconds (`--every`) or a cron expression (`--cron "0 9 * * MON-FRI"`); optionally send results on a chat channel: `--channel telegram` for your DMs there, `--channel telegram:-100123` for a chat. The channel checks the id; `--approval-mode auto` auto-approves the job's tools. A job runs an agent with its tools while you are away, so the command asks what the Automations page's create dialog asks: without `--yes` it prints the question and creates nothing (exit 1). |
| `cron update JOB_ID [--name] [--message] [--every SECS \| --cron EXPR] [--channel NAME[:ID]] [--approval-mode auto\|default] [--yes]` | Update a job (`default` resets approval mode); give at least one change, and at most one new cadence. The rest of its action stays as it is: its agent, its model, the files it may change and its other settings. A new `--message` changes what the job's agent is told to do, and `--approval-mode auto` lets it approve its own tool calls, so each asks what the Automations page's editor asks: without `--yes` the command prints the question and changes nothing (exit 1). |
| `cron remove JOB_ID` | Remove a job. |
| `cron pause JOB_ID` / `cron resume JOB_ID` | Pause / resume a job. |
| `cron trigger JOB_ID` | Fire a job immediately, through the running gateway. `JOB_ID` is an id `cron list` shows, such as `clock:nightly-report` for a job `cron add` made; one that is not there is refused with `Job not found` (exit 1) and nothing is sent. |

## `personalclaw spawn`

Manage background subagents.

| Subcommand | What it does |
|---|---|
| `spawn run TASK [--async]` | Spawn a subagent; waits for the result unless `--async` (fire-and-forget), which prints the subagent's id alone. |
| `spawn list [--json]` | List active subagents. `--json` prints each with `id`, `title`, `task`, `done`, `agent`, `parent`, `started`, `ended`, `elapsed`, `turns`, `last_tool`, `waiting_for`, `result` and `error`, `null` where the gateway has none. |

## `personalclaw learn`

Save or manage learned corrections.

| Subcommand | What it does |
|---|---|
| `learn add RULE [--negative TEXT]` | Save a lesson (`--negative` records what NOT to do). |
| `learn list` | List all lessons. |
| `learn remove QUERY` | Remove lessons whose rule matches a substring. |

## `personalclaw memory`

Manage the vector memory system.

| Subcommand | What it does |
|---|---|
| `memory list` | Show semantic memory entries. |
| `memory search QUERY` | Search episodic memories. |
| `memory stats` | Show memory statistics. |
| `memory audit` | Scan memory for suspicious content; exits `1` when it finds some, or cannot open memory to scan. |
| `memory partitions [--json]` | List every memory: the one every chat shares, then each folder's, with what it holds and the id `--partition` takes. `--json` prints each as `id` (`""` for the shared one), `folder`, `gone`, `facts` and `episodes`. |
| `memory export [-o FILE]` | Export all memory to JSON (default: stdout), one document even for a memory with no records. A file it writes is readable only by you. |
| `memory import FILE` | Import memory from a JSON export; a file that is not JSON is refused, exit `1`. |
| `memory migrate` | Migrate legacy markdown memory to the vector store. |

## `personalclaw agent`

Manage agent definitions.

| Subcommand | What it does |
|---|---|
| `agent list` | List agents. |
| `agent create --name NAME [--provider-agent NAME] [--default-dir PATH] [--memory-store NAME]` | Create an agent. |
| `agent update NAME [--provider-agent] [--default-dir] [--memory-store]` | Update an agent. |
| `agent delete NAME` | Delete an agent. |

## `personalclaw app`

Scaffold a third-party app.

| Subcommand | What it does |
|---|---|
| `app new --list-types` | Print the provider types this build accepts, derived at runtime from the provider registry — plus the SDK contract each type's stub implements and how many providers of that type are registered. A type added upstream shows up here without a scaffold change. |
| `app new NAME --type TYPE [--dir DIR] [--display-name] [--description] [--author] [--force]` | Generate an installable app: `app.json` (validated against core's own manifest parser, with the `cli.*` setup and doctor seams), a provider stub implementing that type's SDK ABC, a passing `test_provider.py`, `README.md`, an MIT `LICENSE`, and a `.gitignore` that keeps bytecode, test caches, virtualenvs and UI build residue out of git (compiled bytecode records the absolute path it was built from). Declares no permissions — add only what the provider uses. |
| `app new --from-template [--dir DIR] [--template-url URL] [--template-archive FILE] [--force]` | Fork-and-go: fetch the [`PersonalClaw/app-template`](https://github.com/PersonalClaw/app-template) repo into `DIR/app-template` instead of generating. Same `--type tool` output, plus CI and a clone-to-installed README. Takes no NAME — renaming is a documented four-edit step in the template's README; use `--type` to generate a named app. |

Names are kebab-case. `pytest <dir>` passes on the generated bundle as-generated, and
installing it from that local path registers the provider.

`--from-template` is the only part of `app new` that uses the network, and it fails closed:
`https` only, to an allowlisted host (`codeload.github.com`), no redirects followed at all, a
non-200 refused, and a per-member/whole-archive byte cap. Archive members must be regular
files or directories with relative in-tree paths — a symlink, hardlink, device or `../`
member is refused, and every write path is re-checked for containment after
canonicalisation. An existing non-empty target is refused unless `--force`.
`--template-archive` reads a `.tar.gz` already on disk and touches no network.

## `personalclaw config`

Get or set configuration values (see the [configuration reference](configuration.md)).

A security setting is yours to change, here or in Settings → Security, and never an agent's. The
shell denylist's baseline therefore refuses any command PersonalClaw runs for an agent or an
automation that would change one this way: `config set` or `config unset` on a security setting
(the `auth`, `security`, `sandbox`, `guardrails`, `external_access` and `hooks` sections, and each
security setting kept in another section, such as `agent.yolo`), on a section that holds one, a
whole file applied with `config set --file`, and `config edit`. The command you type in your own
terminal runs no screen and is not affected.

| Subcommand | What it does |
|---|---|
| `config get [KEY]` | Get a value by dot-separated key, or the whole config with no key. A scalar prints as JSON writes it (`true`, `false`, `null`, `3`, `0.5`), a string as it is, a section as one JSON document. **Credentials are withheld**: in a document or a section, any field whose name marks it as a secret (`api_key`, `bot_token`, `client_secret`, …) prints as `••••••••`, and a note on stderr names what was withheld; a `KEY` that is itself a credential is refused (exit 1, nothing on stdout) with a sentence naming `--reveal`. |
| `config get [KEY] --reveal` | The same, with credentials in the clear: a value kept in the credential store is printed itself, not its `{{secret:…}}` reference (one whose value the store no longer holds is printed as the reference, and named on stderr). Use this — not the masked form — as the source of a file you intend to `config set --file` back; that write stores every revealed value again. |
| `config set KEY VALUE` | Set one value (validated through the loader), merged into the existing `config.json` so keys the loader does not model — `providers`, `use_cases`, `slack`, `meta` — are preserved. Refuses (exit 1) if the existing file cannot be read or parsed, rather than overwriting content it could not see. |
| `config set --file FILE` | Apply a whole JSON document to `config.json` — the write side of the `config get --reveal > f.json` round-trip. A top-level block that is in `config.json` but missing from `FILE` **refuses the write (exit 1)** and is named, because this path preserves blocks it is not shown rather than deleting them, so omission cannot mean removal: use `config unset` to remove one. A field arriving as the `••••••••` placeholder means "keep what is on disk"; a placeholder that cannot be matched to a stored value refuses the write (exit 1) rather than overwriting the credential with bullets. |
| `config unset KEY` | Remove a dot-separated key or a whole top-level block from `config.json` — the only way to delete one. A modelled key returns to its default; an unmodeled block (`providers`, `slack`, …) is gone. Refuses (exit 1) if `KEY` is not in the file, so a typo cannot report success, and if the existing file cannot be read. |
| `config edit` | Open a copy of `config.json` in `$EDITOR`. When the editor exits 0 and leaves a JSON object, what you changed is written back, and a setting another process changed while the editor was open is kept unless you changed the same key. An editor that fails, or leaves anything that is not a JSON object, changes nothing (exit 1). A `config.json` that cannot be read opens as it is, and the fixed copy replaces it. |

## `personalclaw skills`

Manage skills from the skills marketplace.

| Subcommand | What it does |
|---|---|
| `skills list [--json]` | List locally installed skills. `--json` prints each as `name`, `description`, `path` and `source`, `[]` for none. |
| `skills search QUERY [--marketplace skills.sh] [--json]` | Search a marketplace. `--json` prints each result as `id`, `name`, `description`, `source`, `url`, `installs` and `installed`. |
| `skills install ID [--marketplace] [--target DIR] [--force]` | Install a skill (e.g. `vercel-labs/agent-skills/next-js`). Installs are supply-chain scanned; `--force` overrides a WARNING verdict — a DANGEROUS verdict is never overridable. |
| `skills remove NAME` | Remove a locally installed skill. |
| `skills curate [--dry-run]` | Groom the `auto/` skill library (age active→stale→archived by last use). |
| `skills verify` | Check installed skills' file hashes against their install baseline (detects post-install tampering). |

## `personalclaw security`

Security audit and deny list.

| Subcommand | What it does |
|---|---|
| `security audit` | Scan conversation history and memory for suspicious tool usage and content; exits `1` when it finds some, or cannot open memory to scan. |
| `security deny-list` | Show active deny patterns; an empty `config.json` adds none, and one it cannot read as a JSON object is refused, exit `1`. |
| `security events [-n LIMIT]` | Show recent security event log entries (default 20), masked, each with what it ran or touched: a shell call's command, the file a write changed. |
| `security verify` | Verify security event log HMAC integrity. |

## `personalclaw auth`

The owner login: the password, 2FA, and pairing another device. `personalclaw auth` alone shows
the status.

| Subcommand | What it does |
|---|---|
| `auth status [--json]` | Whether login and 2FA are configured. `--json` prints `login_enabled`, `credential_set`, `username`, `totp_enrolled`, `require_totp`, `session_ttl`, `lockout_threshold` and `lockout_window`: what `config get auth` cannot, since the credential and the 2FA secret are not settings. |
| `auth set-password [--user NAME]` | Set the owner login password, typed at a terminal (a piped password is refused). |
| `auth enable` | Offer the login form (needs a password first). |
| `auth disable` | Stop offering the login form; the stored credential is kept. |
| `auth totp [setup] [--rotate] [--json] [--explain]` | Enroll 2FA and print the new secret's `otpauth://` link alone, once: scan it as a QR code, or type the secret after `secret=` in it. `--json` prints `secret` and `uri`; `--explain` says on stderr what to do with it. While 2FA is enrolled it is refused unless `--rotate`, which replaces the secret, and codes from the old authenticator entry stop working. |
| `auth totp disable` | Turn 2FA off and delete its secret (refused while `auth.require_totp` is on). |
| `auth enroll [--label NAME] [--explain] \| --clear` | Print a single-use code alone (`7K4M-QP93`) to pair another device; `--explain` says on stderr how long it works and where it is entered. `--clear` invalidates every outstanding code. |
| `auth revoke --all [--port]` | End every dashboard session, through this home's gateway. |
| `auth rotate-key [--port]` | Replace the sign-in key, signing every device and token out. |

## Backup & restore

| Command | What it does |
|---|---|
| `personalclaw snapshot [OUTPUT_DIR] [--keep N] [--list \| --json]` | Create a portable backup of PersonalClaw state (keeps the N most recent, default 7, and the newest one a restore drill verified while the newer ones are unverified; it names each snapshot it removes and why; `--list` prints one path per line, newest first, and nothing when there are none; `--json` prints the one it made as `path` and `bytes`, and what it did on stderr). Its warnings are on stderr. A snapshot is the backup a restore reads: it holds every store whole, your skills, scripts, uploads and the other folders of files included, with every file at its path. Each database in it, wherever it is in the home and an installed app's own included, is one consistent copy taken through SQLite's backup API, never the bytes of a file being written, and a file of yours named like one of PersonalClaw's databases is kept like any other file. It is written to `<home>/snapshots` unless `snapshot_dir` says otherwise, so it is on this machine until you point it somewhere else, and it is readable only by you from its first byte, as is every file extracted from it. It carries no credential value — keys and tokens stay in the credential store, and settings hold references to them. It leaves out each app's engine (the app's own Python environment, `apps/<app>/venv`), which is built for the machine it runs on. |
| `personalclaw restore [SNAPSHOT] [--mode replace\|merge] [--dry-run] [--components LIST] [--list-components] [--force]` | Restore state from a snapshot `.tar.gz`, or from an export `.zip` (Settings → Backups & Data → Import / Export), which is restored whole, so `--components` does not apply to it. With the gateway running, a merge of either kind runs, here or from the dashboard, and a replace is refused by both in the same words, naming this command. A merge brings each log's entries in where they belong in time — notifications, run history, feedback, the model-call audit and the security log — so a log's newest entries stay its newest, and its bound lets the oldest go. A merge that leaves a part unchanged (a store it could not read, a table it had to skip, a log that kept changing while it was merged, or a part the home holds behind a link) names each one on stderr instead of `✅ Merge complete.` and exits 1, an export archive's as a snapshot's; the dashboard's merge and import name them too. A restore that refuses (a file that is not a snapshot, a replace while the gateway runs) prints nothing on stdout, and its warnings, its restart reminder and the question whether to resume held automations are on stderr. No restore writes through a link the home holds: where the home has a symbolic link at a path the snapshot or archive brings, at a folder on the way to it, or beside a database where SQLite keeps its log, or a file there with another name (a hard link), that part is left exactly as it is. A merge reads nothing through the link and writes nothing there; a replace neither moves it aside nor puts the snapshot's copy in its place, says `Replace finished, but … left unchanged` with the link's path, and exits 1. Remove the link and restore again to bring that part in. An export archive's merge says what became of each store it holds: merged (the knowledge library, the vocabulary, the learning log and each project's memories and learning log row by row, tags by name), copied into a home without it, or left unchanged and why (this home's settings, feedback and any other single-file store it already has stay its own). A merge of either kind brings in every row of the other home's learning log once, matched by an identity each row keeps in every home, so merging the same archive again adds nothing. A merge takes an installed app's database as it takes the rest of the app's data: one this home lacks comes in whole, and one it has stays as it is. No restore puts a database's write-ahead log (`-wal`, `-shm`) into the home: a merge puts a database in on its own, removing first a log this home kept at its path with no database there (which SQLite discards when it next opens that database), and a replace moves this home's database aside with its log, so a restored database never opens with pages another copy of it wrote. A refused replace names the running gateway's pid and port. A replace (of a snapshot or an export archive) brings each automation that runs on its own back paused, and says how many and why (`--dry-run` says how many it would): a snapshot names the PersonalClaw home that took it, and one from another home may still be running there, so resume them with **Resume all** on the Automations page once that home is retired. Restoring this home's own snapshot at a terminal asks whether to resume them now; a snapshot that names no home is treated as another's. A merge brings automations in switched off already. Either mode has each chat that worked in the workspace of the home the snapshot or archive came from work in this home's workspace, so what it kept stays in the shared memory, wherever either home is. `--force` replaces even while the gateway runs. It names each restored app whose engine is not installed here; Install engine, on the app's card in Settings → Models & Providers → Providers, puts it back. `--mode replace` moves the current state into `pre-restore-<timestamp>/`, as it is (never a copy of it), except each app's engine: an app the snapshot brings back keeps the engine it has here, since an engine is built for this machine and a snapshot never carries one, and the restore names those apps. An app the snapshot does not have is set aside in that folder with its engine, whose size the restore names, and deleting the folder reclaims it. |
| `personalclaw backup export [OUT_DIR] [--incremental]` | Export your records as **deterministic shards** — canonical JSONL per store plus a SHA-256 manifest, byte-identical for identical state (so it diffs cleanly), in the format sync carries between machines. It is not a backup: it holds no folder of files (skills, scripts, uploads, the workspace, installed apps), each database is rows, and nothing restores from it. The backup is `personalclaw snapshot`. Defaults to `<home>/shards`; `OUT_DIR` must be empty or hold an earlier export, of which only what the export wrote is replaced. It names each file it could not carry, and exits non-zero when there is one, or when another export is running, so it exported nothing. It reads nothing through a link the home holds: a store behind a symbolic link (at its folder, at a folder on the way to it, or beside a database), or a file of a store that is a symbolic link or has another name (a hard link), is one it could not carry, named with why, and a link at the home's `machine_id` refuses the export. `--incremental` re-exports only the stores whose content changed. Secrets are never exported. Every shard and the manifest are readable only by you. |
| `personalclaw backup validate [SHARD_DIR]` | Verify an export end to end: the manifest parses, every declared shard exists, and each one's byte length, row count, and SHA-256 re-derive — plus every row re-parses. **Exits non-zero on any problem**, so it works as a cron/CI check. A snapshot is verified by the restore drill (Settings → Backups & Data → Backups → Verify a restore). |

**Scheduled backups say when they fail.** While automatic backups are on
(`durability.auto_backup`), the gateway takes a snapshot every night, into `<home>/snapshots` or
`snapshot_dir`, exports your records every hour into `<home>/shards`, and runs a restore drill
once a month (`durability.restore_drills`). Each run is recorded with what it did, whether it was
a scheduled one or Run now on Settings → Backups & Data → Backups. When a snapshot or an export fails, for example
because its folder may not be written or its disk is full, its line on Settings → Backups & Data → Backups reads as
failed, with the reason in plain words, what to do and how many runs in a row it has failed. When
that job last worked stays beside the failure, and for the snapshot so does the newest snapshot a
restore can still bring back. A note says so when a job starts failing, again when it fails for a
new reason, and once when it works again. The Doctor page and `personalclaw doctor` report it for
as long as it lasts. A scheduled snapshot or export that fails stays due, so it is tried again at
the next check, every five minutes. An export that could not carry a file keeps its hour instead:
it names the file, and each hourly export reads that store again until the file can be carried.
The restore drill reads each database the snapshot holds, and only those: a file of yours named `.db` that is not a database is not read as one. It notes every verdict, passed or failed.

**Restoring a home by hand.** To put a home back from a copy of its files rather than with
`personalclaw restore`, stop the gateway first. Then copy each file in under a temporary name in
the same folder and rename it into place. Copy a database only from a home whose gateway was
stopped, and bring it in with the `-wal` and `-shm` files from the same copy, or on its own once
this home's `-wal` and `-shm` beside it are moved aside. `personalclaw restore` from a snapshot
does this for you.

## Disk footprint

| Command | What it does |
|---|---|
| `personalclaw footprint [--json] [--reclaim]` | Per-store **bytes on disk** for every store in the state manifest, plus a **growth rate** and the store that is growing fastest. `--reclaim` compacts every database now (FTS5 merge → `PRAGMA optimize` → `VACUUM`) and reports the measured change: the bytes freed, or how much the stores grew when compacting left them larger (a database the running gateway holds open can keep the rewritten pages in its `-wal` file). Another reclaim holding the lock is said on stderr and exits `1`. With `--json`, `reclaim` is always there, `null` when no reclaim ran (another one held the lock), `reclaim.net_change_bytes` is signed and `freed_bytes`/`growth_bytes` are never negative. |

Each run records one sample, so **a rate appears from the second run onward** — a
single reading cannot tell "not growing" from "measured once", and the report says
`not yet measurable` rather than printing a fabricated `0 B/day`.

You do not have to run this for the space to come back. The gateway's durability loop
prunes runs past `workflows.retention_per_def` and reclaims the freed pages **daily**,
independently of `durability.auto_backup` — turning off scheduled backups does not stop
reclaiming disk. `--reclaim` is for wanting the space now rather than at the next
cadence; it shares a lock with the scheduled pass, so the two cannot collide.

Deleting rows from a SQLite store does **not** shrink the file on its own — the pages
are marked free and reused later. That is why pruning and reclaiming are one job.

## Inbound surfaces

PersonalClaw can expose a **read-only MCP endpoint** at `POST /mcp` so a local MCP
client (your IDE, an MCP inspector) can ask it questions. It is off by default and
stays off until you both mint a token and flip the flags — and it only answers
loopback callers.

There are **five** inbound surfaces in the config schema — `openai`, `mcp`, `a2a`,
`capture`, `bridge` — each with its own token and its own `enabled` flag. On the
gateway's own port, `mcp` answers at `/mcp`; `openai` at `/v1/chat/completions`,
`/v1/models` and `/v1/audio/{speech,transcriptions,voices}`; `a2a` at
`/a2a/agent-card`, `/a2a/tasks` and `/a2a/tasks/{task_id}`; and `capture` at
`/capture/v1/chat/completions`, `/capture/v1/messages` and `/capture/import`. `bridge`
listens on a loopback port of its own. Each route checks its surface's own token, so
the dashboard's sign-in check steps aside for exactly those routes, and any other path
under those prefixes still needs a dashboard sign-in.

On the `openai` surface, `model` names one of your **agents** (`personalclaw/<agent>` or the
bare name), and `GET /v1/models` lists the ones a client may ask for. A client's requests share
a session: one per `user` field (or `X-PersonalClaw-Session` header) when the client is
registered to keep its conversation, otherwise one for the client. A client that keeps no
conversation is answered as if each request were its first: each runs on a runtime started for
it (an agent CLI opens a new session for it), and nothing an earlier request said, or was
answered, reaches the next one's model. A request that names another agent than its session runs
hands the session to that agent first, the way the dashboard's agent picker hands a chat over, so
its turn runs on a runtime built for that agent, with its model and its instructions, and what
the conversation records names it.

A chat completion says `finish_reason: "stop"` only for a turn that answered: how its turn ended
is read from the turn's record, as `personalclaw run` reads it ([the result](#the-result)). A
reply cut off part way keeps the text that arrived and ends `"length"`, in a whole answer and a
streamed one alike. A turn that waits on an approval is answered at once, `409 needs_approval`
("The turn is waiting for an approval in PersonalClaw; answer it there, then read the turn.").
Any other ending is a `502` with its code: `turn_stopped`, `turn_interrupted` (the gateway
restarted or shut down) or `turn_failed`, with the error's words; a streamed answer ends with
that error in place of its final chunk.
Each error is in OpenAI's error shape (`{"error": {"message", "type", "param", "code"}}`), so
an OpenAI client raises it with its code in `code` (`APIStatusError`, or `APIError` in a stream).
The 409 and the 502 say `x-should-retry: false`: the turn ran, and a client that sent the request
again, as an OpenAI client does with a 409 or a 5xx unless told not to, would run the prompt as
another turn.

Whether a registered client keeps its conversation is your choice, and it keeps none until you
make it. Register the client with `"persistent_sessions": true` (`POST
/api/external-access/clients`), or change it at any time: on the client's row under **Settings →
External Access** (*Conversation*: **One per user** or **Each request alone**), or with `POST
/api/external-access/clients/{client_id}/persistent-sessions` and `{"persistent_sessions": true}`
or `false`. Only a client bound to the `openai` surface has a conversation to keep, so the choice
is refused for any other; a caller signing in with the surface's own token is no registered
client and keeps none. A change starts the client's conversations over, whichever way it goes: a
turn running when you make it finishes and is answered as it began, and no request after it
continues a conversation from before it, neither one the client kept nor the last request it had
answered alone. Those conversations stay in your chat history as they were. Each change is a row
in the security event log.

A session answers one request at a time. A request that arrives while its session is still
answering another, or while that answer is still being sent, is refused with `409` and the code
`session_busy`, and the answer in progress is left as it is. Ask again once it has finished; a
client that keeps its conversation can also send it in another session.

What a client asks for on the `openai` surface is work nobody watches, so the spend caps for such
work (**Settings → Security → Guardrails**) hold all of it: its chat turns, its speech (`/v1/audio/speech`)
and its transcriptions (`/v1/audio/transcriptions`). Each is counted against the day's dollar cap
and in **Settings → Usage**, under the client, and each is held to the run ceiling an inbound
caller is given. A request past a cap is refused before anything is spoken or transcribed, in the
cap's own words: speech answers `503` with the code `tts_spend_refused`, a transcription `502`
with `transcription_failed`. A session a client names in a header (`X-Session-Key`) changes none
of this: the route signs its clients in itself, and a request is the work of the client its token
proves.

| Command | What it does |
|---|---|
| `personalclaw inbound token create <surface> [--rotate] [--ttl 90d] [--json] [--explain]` | Mint that surface's bearer token, stored in the **credential store** (keychain, else `.env` at `0600`) as `PERSONALCLAW_INBOUND_<SURFACE>_TOKEN`. **Printed once, alone** — copy it into your client immediately; send it as an `Authorization: Bearer` header. It works for `--ttl` (`30m`, `20h`, `7d`; default and limit 90 days — longer is refused, never shortened). `--json` prints `surface`, `token`, `credential_key`, `expires_in` and `expires_at`; `--explain` says on stderr where it is stored, until when it works and who can reach the surface. While a switch the surface needs is off, a line on stderr names each one, every time. `--rotate` replaces a working token, which immediately invalidates the old one; a token that expired or was revoked is replaced without it. |
| `personalclaw inbound token show <surface>` | Report whether a usable token is configured, when it was created and when it stops working — or why it is not usable. Deliberately never prints the value: a credential the CLI can re-read is one an unattended process can exfiltrate. Lost it? Rotate. |
| `personalclaw inbound token revoke <surface>` | Revoke that surface's token at once: whatever still presents it is refused and told it was revoked. The surface stays on, so a registered client's own token keeps working, and the revoked value stays refused for as long as it is configured — even when the environment sets it again at the next start. `create` then makes a new one. |
| `personalclaw inbound webhook create <automation-id> [--label NAME] [--ttl 90d] [--json] [--explain]` | Make a **sender token** for a webhook automation, named by its id as `personalclaw cron list` or its page shows it (`webhook:<name>` or `store:webhook:<name>`). **Printed once, alone**, so `TOKEN=$(…)` captures it. `--json` prints `client_id`, `automation`, `label`, `token`, `url`, `header`, `curl` and `expires_at` (`url` and `curl` `null` while PersonalClaw is not running, said on stderr); `--explain` says on stderr the address a program posts to and a `curl` command that fires the automation from this machine with the token in `$TOKEN`. It is bound to the webhook alone, pinned to that automation and kept only as a hash; it works for `--ttl` (default and limit 90 days). Settings → Devices & Access → External Access and Settings → Devices & Access → Devices list it. |
| `personalclaw inbound webhook list [<automation-id>]` | The sender tokens made here, or one automation's: when each stops working, and when it was last used. Never a token. |
| `personalclaw inbound webhook revoke <client id>` | Revoke a sender token at once: a program still sending it is refused, and told it was revoked. |
| `personalclaw capture import FILE [--format jsonl\|json\|sse] [--source LABEL] [--json]` | Normalise an exported agent log and stage it in the capture store: counts first, then every reason a record was skipped (`--json`: one document). A file it cannot read is refused on stderr before anything is staged; importing nothing from a file it read is the report, on stdout, with exit 1. |

The webhook is not one of the five: it is always served, and what admits a call is a token made
for it — a sender token for a webhook automation (`POST /api/triggers/<id>/fire`), or your webhook
token (`hooks.webhook_token`) for an agent's callback (`POST /api/hooks/agent`). Both take
requests only from programs on this machine; see
[security](../architecture/security.md#webhooks) and
[automations](../guides/automations.md#when-a-program-starts-one-webhooks).

A token is refused if it is shorter than 32 bytes, equal to the dashboard token or
internal secret, or equal to **another surface's** token — five surfaces sharing one
bearer would collapse five independently revocable credentials into one.

Every integration token lasts at most 90 days — a surface token for its `--ttl`, a registered
client's for the `ttl` it was registered with. A token from before lifetimes existed, or one set
outside the CLI (Settings → Secrets, an environment variable), lasts 90 days from the first time
the gateway sees it; a client registered before then, 90 days from its registration. Past its
lifetime a token is refused with the same `unauthorized` code as any other refusal, and a
sentence saying it stopped working, when, and how to get a new one. **Settings → Devices & Access → Devices** lists
every integration token with when it stops working, and revokes any of them.

Minting a token is not enough on its own — enable the surface too, and the master
switch above it:

```bash
personalclaw inbound token create mcp                     # prints the bearer token alone: copy it into your client
personalclaw config set external_access.enabled true      # master gate, all surfaces
personalclaw config set external_access.mcp.enabled true  # this surface
```

Every condition is checked on every request, so setting either flag to `false` is an
immediate kill switch — no restart needed, and `external_access.enabled false` takes
all five down at once. A third layer is per-client (Settings → Devices & Access → External Access can
disable one integration without touching the surface), and a fourth is the guardrails
incident flag: while an incident is active every inbound request gets `503`. All four
parse **fail-closed** — an unreadable flag reads as *off*, which is the inverse of a
guard flag, because for an inbound surface OFF is the safe state.

A surface that is off, or has no working token, answers `404` on its next request, and the
audit trail names the switch that refused it: every request (allowed or refused) is recorded in
`<home>/inbound_audit.jsonl`, and refusals also land in the security event log. A caller refused
before any token admits it (a surface that's off, another machine, no token or a wrong one) writes
at most 10 rows a minute to each, and all such callers of one surface 100 between them; one more
row says how many it was refused besides, when and why. The caller is the connection's address,
an IPv6 one by its /64, so every caller behind a relay or tunnel on this machine counts as one,
and a gateway that is killed rather than stopped loses the last minute's counts. Nothing needs a
restart — except the control bridge, whose own loopback listener starts with the gateway.

Remote access (`external_access.<surface>.allow_remote` + `external_access.public_url`)
lets a program on another machine call the MCP, OpenAI-compatible or A2A surface, when its
`Host` is the public URL's and it carries the surface's token. It's **discouraged**: an SSH
tunnel to loopback puts nothing new on the network. See
[Use from your IDE](../guides/use-from-your-ide.md#remote-access). Capture and the control bridge
ignore it, and the webhook has no such setting. Neither knob is editable from the dashboard;
they are config-file-only on purpose, and the PATCH endpoint refuses them rather than ignoring
them.

## Other commands

| Command | What it does |
|---|---|
| `personalclaw automation verify-migration [--json]` | Diff the legacy `crons.json` against `triggers.json`: the report on stdout, and exit 1 when the migration needs attention (`--json`: one document). |
| `personalclaw consolidate KEY \| --all` | Run skill/memory extraction over a session transcript now (the same path the idle poll and session-end triggers use). |
| `personalclaw discover [--timeout SECS] [--json]` | Find PersonalClaw gateways advertising themselves on the local network (mDNS/DNS-SD `_personalclaw._tcp`). Prints each one's name and base URL. Finding nothing is a normal result and exits 0 — discovery is opt-in, is a no-op on a loopback-only gateway, and many networks filter multicast. See [Companion apps](../guides/companion-apps.md). |
| `personalclaw eval [SCENARIOS...] [--all] [--judge]` | Run multi-session evaluation scenarios (default: a ~30s smoke test; `--judge` enables LLM scoring). Exits `1` when a scenario failed. |
| `personalclaw incident [on [--reason TEXT] \| off \| status [--json]]` | The kill switch: `on` suspends every unattended run, `off` lets unattended work run again (a recurring automation runs at its next time, a one-shot whose time passed waits to be run by hand, and a hook or event fire that came meanwhile is not run), and `status`, the default, says which. `--json` prints `active`, `started_at` and `reason` (`null` while off). |
| `personalclaw mcp-core` | The internal MCP server entry point spawned by ACP agents — not user-facing, and genuinely hidden from `--help` (`cli.HIDDEN_COMMANDS`). Still dispatchable; it just is not advertised. It runs wherever the agent CLI that starts it runs, in that CLI's sandbox, so it logs to its own stderr, masked, which the CLI keeps, and never opens the gateway's `gateway.log`; a call whose work writes one of the stores at the top of the home (an automation, a callback, a tile, a proposal, a model call's spend) is made by the gateway through `POST /api/tools/invoke`; and a security-log row it can no longer append once the gateway rotates the log is said in that stderr. (`personalclaw mcp-schedule` was retired with the `schedule_*` tool aliases in #328 and no longer exists.) |
| `personalclaw pair PROVIDER [--explain]` | Print a one-time pairing code alone (8 digits, 10 minutes) for a new sender on a channel (`telegram`, `discord`, `email`…). `--explain` says on stderr who it is for and how it is used; under a channel rule for strangers that takes no code, a line on stderr says so, every time. |
| `personalclaw pair --scope SCOPES [--days N] [--label NAME] [--json] [--port PORT] [--explain]` | Print a one-time pairing code alone for an automation client (a script or a runner): signed in with it, the client reaches only `SCOPES` (comma-separated: `status`, `loops`) for `N` days (1 to 90, 30 unless given). Asked of this home's running gateway with its local secret, which is the owner's presence the code needs. `--json` prints the code, its link and what it holds. A scope the gateway can't hold (authentication off, or the local-network bypass on) is refused, on stderr, exit 1. |
| `personalclaw optimize-harness STEP` | One step (`preflight`, `experience`, `scope-check`, `adjudicate`) of the bundled `optimize-harness` workflow template, which its bash steps run with the step's inputs in `PC_OPT_*` variables; each reads and writes only the search's own sandbox, and answers in JSON on stdout, a refusal included (its `error` is the step's failure). Its scoring and filing steps are not among them: scoring calls models and filing writes the proposal queue, the Inbox and the study registry in the home, so both run in the gateway, as the `optimize-score` and `optimize-file` actions. Not user-facing, and hidden from `--help` the same way. |
| `personalclaw workflow replay RUN_ID [--json]` | Re-drive a completed run's decision path and report the first node that diverges (`--json`: the trajectory diff as one document). |

---

See also: [Configuration reference](configuration.md) ·
[API overview](api-overview.md) · [Getting started](../guides/getting-started.md)
