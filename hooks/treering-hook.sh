#!/bin/sh
# Prefer an installed `treering`; fall back to uvx so the plugin works without a separate install.
if command -v treering >/dev/null 2>&1; then
  exec treering hook "$@"
elif command -v uvx >/dev/null 2>&1; then
  exec uvx --from "git+https://github.com/jiwoomap/treering" treering hook "$@"
fi
echo "treering plugin: neither treering nor uvx is on PATH; see https://github.com/jiwoomap/treering" >&2
exit 1
