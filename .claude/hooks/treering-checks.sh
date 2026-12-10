#!/usr/bin/env bash
# Written by `treering suggest` (hook-e295e642).
# Runs this project's checks once when the agent stops. Prints nothing when they pass.
# When one fails, prints its last 20 lines to stderr and exits 2, which hands
# them to the agent so it can fix the failure before it stops.
set -u
input=$(cat)
cd "${CLAUDE_PROJECT_DIR:-$PWD}" || exit 0

# Skip when nothing changed since the last run: no edits means nothing new to check,
# and it ends a fix-and-stop loop once the tree is as it was.
if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  state="${TMPDIR:-/tmp}/treering-checks-$(printf '%s' "$PWD" | cksum | cut -d' ' -f1)"
  now=$({ git diff HEAD; git ls-files --others --exclude-standard -z | xargs -0 cat; } \
    2>/dev/null | cksum)
  [ -f "$state" ] && [ "$(cat "$state")" = "$now" ] && exit 0
  printf '%s' "$now" >"$state"
else
  case "$input" in *'"stop_hook_active":true'* | *'"stop_hook_active": true'*) exit 0 ;; esac
fi

failed=0
run() {
  out=$(sh -c "$1" 2>&1) && return 0
  failed=1
  { echo "check failed: $1"; printf '%s\n' "$out" | tail -n 20; } >&2
}
run 'uv run ruff check .'
run 'uv run ruff format --check src tests'
run 'uv run pytest -q'
[ "$failed" = 0 ] && exit 0
exit 2
