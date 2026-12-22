#!/bin/sh
# Execute the PACKAGED backend hard enough to catch an incomplete bundle. Release-blocking.
#
# `release.yml`'s desktop jobs already mounted the artefact, asserted `app.asar` and the
# backend binary existed, and ran `"$BACKEND" --version`. That last line is the only one
# that executed real code, and `--version` is argparse: it prints and exits BEFORE the
# runner catalogue is read, before any `personalclaw.sdk.*` submodule is imported, and
# before an MCP server command is resolved. So the 2026-09-23 dmg passed this smoke while
# being, in the packaged form the owner installed, unable to enable a single extension
# and running its agent with no core tools.
#
# This boots the packaged gateway on a THROWAWAY home, drives the API surfaces that force
# the reads, and then fails on any signature of an incomplete bundle. Every signature below
# was observed in a real `gateway.log`, so none of them is invented.
#
# It lives in `scripts/` rather than inline in the workflow because `desktop-mac` and
# `desktop-linux` need the identical assertion, and two inline copies of a growing list is
# the exact rot that produced these findings — `personalclaw-backend.spec` had
# hand-transcribed the wheel's package-data globs and drifted eleven of thirty.
#
#   usage: sh scripts/smoke_backend_bundle.sh <path to personalclaw-backend>
#
# POSIX sh, so it runs as `sh <path>` (the one way CI's supply-chain check reads a script a step
# runs) under ubuntu-24.04's dash, which has no `pipefail`, as well as macOS's sh. So no pipe's
# status hides in it: each command whose failure matters writes a file or a variable first, and
# the pipe that reads it ends in the command that decides.
#
# MEASURED both directions on 2026-09-23, two bundles built from one tree with only the
# spec differing: RED on the pre-fix bundle (`ModuleNotFoundError: No module named
# 'personalclaw.sdk.tool'` + `Failed to enable extension personalclaw-ui-docs`), GREEN on
# the post-fix bundle. An assertion added after the fix, never seen failing, is not a test.

set -eu

BACKEND="${1:?usage: scripts/smoke_backend_bundle.sh <path to personalclaw-backend>}"
test -x "$BACKEND" || { echo "smoke: $BACKEND is not executable"; exit 1; }

# The cheap check, kept: a bundle that cannot even print its version is broken outright.
"$BACKEND" --version

# An isolated home. NEVER the real one: this boots a gateway and seeds bundled apps, and a
# release smoke must not write to whatever default home happens to be on the runner.
SMOKE_HOME="$(mktemp -d)/fresh"
mkdir -p "$SMOKE_HOME"
BOOT_OUT="$(mktemp)"
echo "smoke: home=$SMOKE_HOME"

# Spawn the gateway the way the SHELL does, minus the shell. `startGateway` in `desktop/main.js` passes
# `projectDir: path.resolve(__dirname, "..")` — i.e. `…/Contents/Resources` — and without
# it the `git fetch` defect is UNREACHABLE: `_do_update_check` returns at its
# "no project dir" guard, so that arm of this smoke would pass vacuously. With
# this line the pre-fix bundle logs `not a git repository`; without it, it does not.
#
# `PERSONALCLAW_INSTALL_KIND` is deliberately NOT set. The shell does set it, but the
# taxonomy must also answer correctly from the artefact alone — with the env unset a frozen
# bundle used to classify itself as a `pip` install — so leaving it out tests the harder
# path and the shell's own declaration is covered by `desktop/test/gatewayEnv.test.js`.
PROJECT_DIR="$(cd "$(dirname "$BACKEND")/../.." && pwd)"
echo "smoke: project dir=$PROJECT_DIR (what the Electron shell passes)"

# AUTH_MODE=none forces a loopback-only bind, so the probes below need no token and the
# surface is not exposed off-host for the duration of the smoke.
PERSONALCLAW_HOME="$SMOKE_HOME" PERSONALCLAW_AUTH_MODE=none \
PERSONALCLAW_PROJECT_DIR="$PROJECT_DIR" \
  "$BACKEND" gateway --port auto --no-open --json-ready >"$BOOT_OUT" 2>&1 &
GATEWAY_PID=$!
cleanup() {
  kill "$GATEWAY_PID" 2>/dev/null || true
  sleep 2
  kill -9 "$GATEWAY_PID" 2>/dev/null || true
}
trap cleanup EXIT

PORT=""
for _ in $(seq 1 120); do
  PORT="$(grep -o '"port"[[:space:]]*:[[:space:]]*[0-9]*' "$BOOT_OUT" 2>/dev/null \
          | head -1 | grep -o '[0-9]*$' || true)"
  [ -n "$PORT" ] && break
  # A dead child will never print a port; stop waiting the full two minutes for it.
  kill -0 "$GATEWAY_PID" 2>/dev/null || break
  sleep 1
done

if [ -z "$PORT" ]; then
  echo "smoke: FAIL — the packaged gateway never became ready"
  echo "--- stdout/stderr ---"; cat "$BOOT_OUT"
  echo "--- gateway.log ---"; cat "$SMOKE_HOME/gateway.log" 2>/dev/null || echo "(none)"
  exit 1
fi
echo "smoke: gateway ready on port $PORT"

# Drive the surfaces that force the reads a bare `--version` never reaches. Each is
# asserted on its HTTP status as well, because an unreachable gateway produces a CLEAN log
# and a clean log is what this script treats as success — a probe that silently failed to
# connect would turn the whole smoke vacuous.
#
#   /api/agent-runners      -> agents/runner_catalog.json (the shipped BYO-runner catalogue)
#   /api/apps               -> the installed-app set, i.e. every enabled extension's
#                              `personalclaw.sdk.*` import and its provider module
#   /api/config/personalclaw-> the config load + validation pass
#   /api/update/check       -> the install-kind decision and the update probe
for route in /api/agent-runners /api/apps /api/config/personalclaw /api/update/check; do
  code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 60 \
          "http://127.0.0.1:$PORT$route" || echo 000)"
  echo "smoke: GET $route -> $code"
  case "$code" in
    2*) ;;
    *) echo "smoke: FAIL — $route answered $code; the probe proved nothing"; exit 1 ;;
  esac
done

# What core loads by its NAME, read where each one shows. A module the analysis cannot see and
# the bundle lacks logs a warning at most, often nothing, while what it backs is gone: a bundle
# that passed every check above had no memory, automation, prompt or subagent tools, a tool server
# that exited at its first tool listing, no document writer, an empty template library, no bundled
# skill and a route reference that named no folder. So each is read on the surface it serves, and
# must be there. `python3` only parses the JSON; nothing of PersonalClaw runs in it.
#
#   /api/tools          -> every tool provider's module (memory, automation, prompts, subagents …)
#   /api/workflows      -> the bundled template library (`personalclaw.workflows.bundled`)
#   /api/skills         -> the bundled skills (`personalclaw.skills.bundled`)
#   document_formats    -> the document writers (`personalclaw.documents.writers.*`)
#   mcp-core            -> the tool server agent CLIs run, which lists every category's tools
#   doctor --paths      -> the route reference (`personalclaw.reference`)
#
# MEASURED both directions on 2026-10-03, on bundles built from the tree before and after the
# manifest derived these modules: every check RED before, GREEN after. Before, the signatures below
# caught only the tool server's missing module, through the gateway's probe of it at start.
expect() {
  # $1 = what is checked, $2 = a Python expression over `d`, the JSON read from stdin
  python3 -c "import json, sys; d = json.load(sys.stdin); sys.exit(0 if ($2) else 1)" \
    || { echo "smoke: FAIL — $1"; exit 1; }
  echo "smoke: $1 -> ok"
}
api() { curl -sf --max-time 120 "http://127.0.0.1:$PORT$1"; }

api /api/tools | expect "every tool provider lists its tools" \
  'not d["load_failures"] and {"memory_remember", "automation_list", "prompt_render",
   "subagent_run"} <= {t["name"] for t in d["tools"]}'
api /api/workflows | expect "the workflow template library is there" 'd["total"] > 0'
api /api/skills | expect "the bundled skills are there" \
  'any(s.get("source") == "bundled" for s in d)'
curl -sf --max-time 120 -X POST -H 'Content-Type: application/json' \
  -d '{"tool": "document_formats", "arguments": {}}' "http://127.0.0.1:$PORT/api/tools/invoke" \
  | expect "a document writer is there" 'd["ok"] and not d["output"].endswith(": none")'

# On macOS the gateway itself starts an automation's command in the sandbox: through this bundle's
# `_launch_lock`, under PersonalClaw's own profile. One is made and run here, and what it prints
# shows that the launch was named, that the command could write and read in its own scratch folder,
# and that the profile refused it `/usr/bin/open`, which starts programs outside the sandbox.
#
# It only reports until a release has shown it green: it runs in a subshell, so a failure prints its
# reason and the answer it got, and the smoke goes on.
if [ "$(uname -s)" = Darwin ]; then
  (
    RUN_OUT="$(mktemp)"
    RUN_TRACE="$(mktemp)"
    run_fail() { echo "smoke: FAIL — $1"; cat "$RUN_OUT"; exit 1; }
    # $1 = a route, $2 = the JSON body. The answer is kept whatever its status, for `run_fail`.
    post() {
      curl -s --max-time 120 -X POST -H 'Content-Type: application/json' -d "$2" \
        "http://127.0.0.1:$PORT$1"
    }
    # $1 = a Python expression over `d`, the JSON read from stdin; printed as part of an address.
    field() {
      python3 -c "import json, sys, urllib.parse; d = json.load(sys.stdin); print(urllib.parse.quote(str($1), safe=''))"
    }
    post /api/triggers '{"trigger_type": "schedule", "name": "smoke sandbox", "every": 86400,
      "confirm": true, "action": {"provider": "bash", "config": {"timeout": 60, "command":
      "test -n \"$PERSONALCLAW_SEL_SPOOL\" && echo lock-ok; echo hello >\"$TMPDIR/a\" && cat \"$TMPDIR/a\"; /usr/bin/open 2>&1; echo \"open=$?\""}}}' \
      >"$RUN_OUT" || run_fail "the gateway did not answer when an automation was made"
    AUTOMATION="$(field 'd["trigger"]["id"]' <"$RUN_OUT")" || run_fail "the automation was not made"
    post "/api/triggers/$AUTOMATION/run" '{}' >"$RUN_OUT" \
      || run_fail "the gateway did not answer when the automation was run"
    RUN_ID=""
    for _ in $(seq 1 10); do
      api "/api/triggers/$AUTOMATION/history" >"$RUN_OUT" \
        || run_fail "the automation's runs could not be listed"
      RUN_ID="$(field 'd["runs"][0]["run_id"] if d["runs"] else ""' <"$RUN_OUT")" \
        || run_fail "the automation's runs could not be read"
      [ -n "$RUN_ID" ] && break
      sleep 1
    done
    [ -n "$RUN_ID" ] || run_fail "the automation's run was not recorded"
    api "/api/triggers/$AUTOMATION/history/$RUN_ID" >"$RUN_OUT" \
      || run_fail "the automation's run could not be opened"
    python3 -c 'import json, sys; print(json.load(sys.stdin)["run"]["trace"])' \
      <"$RUN_OUT" >"$RUN_TRACE" || run_fail "the automation's run holds no output"
    grep -qx 'lock-ok' "$RUN_TRACE" \
      || run_fail "the gateway did not start an automation's command through the launch lock"
    grep -qx 'hello' "$RUN_TRACE" \
      || run_fail "an automation's command could not use its own scratch folder"
    grep -q 'Operation not permitted' "$RUN_TRACE" \
      || run_fail "the sandbox did not refuse an automation's command /usr/bin/open"
    grep -qx 'open=[1-9][0-9]*' "$RUN_TRACE" \
      || run_fail "an automation's command could start /usr/bin/open"
    echo "smoke: the gateway runs an automation's command in its own sandbox -> ok"
  ) || echo "smoke: NOTE - an automation's command was not shown to run in its sandbox; this step only reports"
fi

# The tool server's answers go to a file, so its own exit status is the pipe's and fails here.
MCP_OUT="$(mktemp)"
printf '%s\n' \
  '{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "smoke", "version": "0"}}}' \
  '{"jsonrpc": "2.0", "method": "notifications/initialized"}' \
  '{"jsonrpc": "2.0", "id": 2, "method": "tools/list"}' \
  | PERSONALCLAW_HOME="$SMOKE_HOME" "$BACKEND" mcp-core >"$MCP_OUT" 2>/dev/null \
  || { echo "smoke: FAIL — the tool server agent CLIs run exited nonzero"; exit 1; }
tail -1 "$MCP_OUT" | expect "the tool server agent CLIs run lists its tools" \
  'd.get("id") == 2 and len(d["result"]["tools"]) > 0'
# The same for doctor: its listing is read whole first, so a failed doctor fails here.
DOCTOR_PATHS="$(PERSONALCLAW_HOME="$SMOKE_HOME" "$BACKEND" doctor --paths)" \
  || { echo "smoke: FAIL — doctor --paths exited nonzero"; exit 1; }
REFERENCE="$(printf '%s\n' "$DOCTOR_PATHS" | awk -F'\t' '$1 == "reference" {print $2}')"
test -d "$REFERENCE" || { echo "smoke: FAIL — the route reference is no folder: $REFERENCE"; exit 1; }
echo "smoke: the route reference is a folder -> ok"

# On macOS every sandboxed command (a tool's, a hook's, an agent session's) starts as this bundle
# running `_launch_lock`, which takes the launch's lock and becomes the command. One is run here, so
# the app as it ships is shown to start them. Where there is no `sandbox-exec`, the module runs alone.
LAUNCH_LOCK="$(mktemp)"
LAUNCH_OUT="$(mktemp)"
set -- /usr/bin/env
if [ "$(uname -s)" = Darwin ]; then
  set -- /usr/bin/sandbox-exec -p '(version 1)(allow default)' /usr/bin/env
fi
env -i PATH="$PATH" HOME="$SMOKE_HOME" PERSONALCLAW_HOME="$SMOKE_HOME" \
  "$BACKEND" -m personalclaw._launch_lock "$LAUNCH_LOCK" launch-7 -- "$@" >"$LAUNCH_OUT" 2>&1 \
  || { echo "smoke: FAIL — the bundle did not start a sandboxed command"; cat "$LAUNCH_OUT"; exit 1; }
grep -qxF 'PERSONALCLAW_SEL_SPOOL=launch-7' "$LAUNCH_OUT" \
  || { echo "smoke: FAIL — a sandboxed command was not given its launch's name"; exit 1; }
if grep -q '^_PYI_' "$LAUNCH_OUT"; then
  echo "smoke: FAIL — a sandboxed command was given the bundle's own variables"
  exit 1
fi
echo "smoke: a sandboxed command starts through the bundle -> ok"

cleanup
trap - EXIT
sleep 1

LOG="$SMOKE_HOME/gateway.log"
test -f "$LOG" || { echo "smoke: FAIL — no gateway.log was written"; exit 1; }
echo "smoke: gateway.log is $(wc -l <"$LOG") lines"

# Every one of these was in the owner's 2026-09-23 log. A packaged bundle that produces
# any of them is broken in a way no source-tree test can see, because in a checkout the
# files these name are simply on disk.
failed=0
signatures=0
signature() {
  # $1 = a line an incomplete bundle logs
  signatures=$((signatures + 1))
  if grep -qF "$1" "$LOG"; then
    echo "smoke: FAIL — packaged gateway logged: $1"
    grep -nF "$1" "$LOG" | head -5
    failed=1
  fi
}
signature "ModuleNotFoundError"                        # an sdk.* (or any) submodule missing
signature "Failed to enable extension"                 # the consequence: a dead app platform
signature "FileNotFoundError"                          # a package data file missing
signature "Dropping MCP server"                        # the agent lost a tool surface
signature "Could not resolve personalclaw binary"      # ...because the bundle has no console script
signature "runner catalog: shipped"                    # the catalogue read failed
signature "projection rule pack unreadable"            # the builtin rule pack read failed
signature "not a git repository"                       # git shelled out inside a bundle
signature "unrecognized top-level keys"                # a config key nothing recognizes

if [ "$failed" -ne 0 ]; then
  echo "--- full gateway.log ---"
  cat "$LOG"
  exit 1
fi

echo "smoke: PASS — the packaged backend booted and logged none of the $signatures incomplete-bundle signatures"
