#!/bin/sh
# CI smoke test for the headless CLI turn (`personalclaw run`).
#
# Proves the scripted entry point a user types actually completes a turn and that its
# machine-readable output is consumable. Exits nonzero on any failure, so it can be
# dropped into a pipeline step unchanged.
#
# Usage:
#   sh scripts/ci_smoke_run.sh                 # uses a temp PERSONALCLAW_HOME
#   PERSONALCLAW_HOME=/path sh scripts/ci_smoke_run.sh
#
# POSIX sh, so a workflow step runs it as `sh <path>`, the one way CI's supply-chain check
# reads a script a step runs, under any runner's sh (ubuntu-24.04's dash has no `pipefail`, and
# no pipe here needs it: each ends in the command whose status decides).
#
# Requires: a configured model binding in $PERSONALCLAW_HOME. Without one the turn
# fails with a WHAT/WHY/FIX message and this script exits 1 — which is the correct
# result, not a flake: a smoke test that passes without a model tests nothing.

set -eu

PROMPT="${PROMPT:-Reply with exactly the word: OK}"
EXPECT="${EXPECT:-OK}"

# Never run against the operator's real home by default. A smoke test that writes into
# the default home would leave sessions, ledger rows and a rewritten .local_secret behind.
if [ -z "${PERSONALCLAW_HOME:-}" ]; then
  PERSONALCLAW_HOME="$(mktemp -d)/pclaw-home"
  export PERSONALCLAW_HOME
  echo "smoke: using a throwaway PERSONALCLAW_HOME=$PERSONALCLAW_HOME" >&2
fi

fail() { echo "smoke: FAIL — $1" >&2; exit 1; }

# ── 1. plain: stdout is the final text and nothing else ─────────────────────────
echo "smoke: [1/4] --format plain" >&2
out="$(personalclaw run -p "$PROMPT" --format plain)" || fail "plain run exited nonzero"
case "$out" in
  *"$EXPECT"*) ;;
  *) fail "plain output did not contain '$EXPECT' (got: $out)" ;;
esac

# ── 2. json: one typed result, answered, with the reply's text ──────────────────
echo "smoke: [2/4] --format json" >&2
doc="$(personalclaw run -p "$PROMPT" --format json)" || fail "json run exited nonzero"
printf '%s' "$doc" | jq -e '.ending == "answered"' >/dev/null || fail ".ending was not answered"
text="$(printf '%s' "$doc" | jq -er '.text')" || fail "json output has no .text"
[ -n "$text" ] || fail ".text was empty"
printf '%s' "$doc" | jq -e '.format_version == 1 and has("message_id") and has("usage") and has("refused") and has("errors") and has("duration_ms")' >/dev/null \
  || fail "json document is missing a required key"
# The session must carry the inbound-CLI prefix — that prefix is what makes the turn
# resolve through the HEADLESS safety profile, so its absence is a posture regression.
printf '%s' "$doc" | jq -er '.session | startswith("inbound:cli:")' >/dev/null \
  || fail "session key is not an inbound:cli: key — the headless posture did not apply"

# ── 3. streaming-json: every line is valid JSON and the stream terminates ───────
echo "smoke: [3/4] --format streaming-json" >&2
nd="$(personalclaw run -p "$PROMPT" --format streaming-json)" || fail "streaming run exited nonzero"
[ -n "$nd" ] || fail "streaming-json produced no frames"
printf '%s\n' "$nd" | while IFS= read -r line; do
  [ -z "$line" ] && continue
  printf '%s' "$line" | jq -e . >/dev/null || { echo "smoke: bad NDJSON line: $line" >&2; exit 1; }
done
printf '%s\n' "$nd" | jq -es 'map(.type) | index("chat_done") != null' >/dev/null \
  || fail "streaming-json never emitted chat_done"
printf '%s\n' "$nd" | jq -es '(first | .type == "run_started") and (last | .type == "run_result")' >/dev/null \
  || fail "streaming-json did not start with run_started and end with run_result"

# ── 4. the blank-prompt guard is real (a required flag still accepts "") ────────
echo "smoke: [4/4] blank prompt is refused" >&2
if personalclaw run -p "" >/dev/null 2>&1; then
  fail "an empty prompt was accepted — the guard is inert"
fi

echo "smoke: PASS" >&2
