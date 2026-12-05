# TreeRing for VS Code and Cursor

A sidebar for the [TreeRing](https://github.com/jiwoomap/treering) ring log: see what your
coding agent did, as it does it.

- **Flagged**: tool calls a rule flagged (reading `.env`, `curl | bash`, `git push -f`, …),
  newest first, with a count badge on the activity-bar icon.
- **Live**: every tool call from Claude Code, Cursor and opencode, newest first.

The extension only reads the log. Recording is done by the TreeRing hook:

```sh
uv tool install treering
treering init          # attaches to the agents found on this machine; logs only, blocks nothing
```

Settings: `treering.logPath` (default `$TREERING_LOG`, then `~/.treering/rings.jsonl`).

The terminal button in the view title opens `treering ui`, the full-screen dashboard.
