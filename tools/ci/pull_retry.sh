#!/bin/sh
# Run a command that pulls from a container registry, and run it again only when the registry
# refused it.
#
#   (from the repository root) sh tools/ci/pull_retry.sh [--stdin] <command> [<argument>...]
#
# A registry that answers 429 (Docker Hub's pull limit, mirror.gcr.io's per-minute quota) or a 5xx
# fails a job that changed nothing near it, so the command runs again, at most PULL_RETRY_ATTEMPTS
# times in all (4 unless set), after waiting 30, then 60, then 120 seconds (PULL_RETRY_WAIT sets the
# first wait; each next one doubles it). Any other failure, and
# the last attempt's, exits at once with the command's own status: a build that breaks, a digest
# that does not match, a missing image are never retried. The command is one that pulls and nothing
# else, `docker pull`, `docker build`, `docker buildx build`, or `skopeo inspect|copy` from a
# registry; a test step is never run through this (tools/ci/supply_chain.py's `pull-retry` rule
# holds which commands it may run, and that every workflow pull runs through it).
#
# --stdin reads standard input once and gives it to each attempt, for a build that reads its
# Dockerfile from a heredoc.
set -u

kept=""
trap 'rm -f $kept' EXIT
if [ "${1:-}" = --stdin ]; then
  shift
  input=$(mktemp) || exit 1
  kept="$input"
  cat > "$input" || exit 1
else
  input=/dev/null
fi
if [ "$#" -eq 0 ]; then
  echo "pull_retry: no command to run" >&2
  exit 2
fi
attempts=${PULL_RETRY_ATTEMPTS:-4}
case $attempts in
  '' | *[!0-9]*) echo "pull_retry: PULL_RETRY_ATTEMPTS must be a whole number, not '$attempts'" >&2; exit 2 ;;
esac
log=$(mktemp) || exit 1
status_file=$(mktemp) || exit 1
kept="$kept $log $status_file"

# What a registry's refusal reads as in docker's, BuildKit's and skopeo's errors (standard error): a
# rate limit or quota (429, toomanyrequests), or a server error (5xx) on a request to the registry.
refused='toomanyrequests|429 Too Many Requests|unexpected status( code)?( from (GET|HEAD) request to [^ ]+)?: (429|5[0-9][0-9])|received unexpected HTTP status: (429|5[0-9][0-9])|(502 Bad Gateway|503 Service Unavailable|504 Gateway Time-?out)'

attempt=1
wait=${PULL_RETRY_WAIT:-30}
case $wait in
  '' | *[!0-9]*) echo "pull_retry: PULL_RETRY_WAIT must be a whole number of seconds, not '$wait'" >&2; exit 2 ;;
esac
while :; do
  # The command's standard output goes out as it is (`skopeo inspect --raw` is read as data), and
  # its standard error out too, through the log the refusal is read from.
  { { "$@" < "$input"; echo "$?" > "$status_file"; } 2>&1 1>&3 3>&- | tee "$log" >&2 3>&-; } 3>&1
  status=$(cat "$status_file")
  if [ "$status" -eq 0 ]; then
    exit 0
  fi
  if [ "$attempt" -ge "$attempts" ] || ! grep -E -i -q -- "$refused" "$log"; then
    exit "$status"
  fi
  echo "::warning::pull_retry: the registry refused '$1 ${2:-}' (attempt $attempt of $attempts, exit $status); trying again in ${wait}s" >&2
  sleep "$wait"
  attempt=$((attempt + 1))
  wait=$((wait * 2))
done
