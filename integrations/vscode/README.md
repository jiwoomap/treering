# TreeRing

See what your coding agent actually did, as it does it. A sidebar for the
[TreeRing](https://github.com/jiwoomap/treering) ring log: every tool call and request from
Claude Code, Grok Build and opencode, as a git-style graph with cost, waste and rule flags.

![The TreeRing sidebar filling in as an agent works](https://raw.githubusercontent.com/jiwoomap/treering/main/docs/media/graph.gif)

## What you get

- **Graph**: each session as a tree, newest request on top. A big dot per request, a small dot
  per tool call, a side branch per subagent. Calls a rule flagged are yellow, blocked or failed
  ones red, wasteful ones carry `↯`. Each request and session shows its cost and model, and a
  marker where the model changed. Hover a row for the full command and why it was flagged.
- **Insights**: per-request phase bars (`read` / `edit` / `run` / `fail` / `other`) and
  deterministic friction tags (`heavy search`, `rework`, `no verification`, `failure loop`, …).
- **Summary**: sessions, then requests, then what was read, edited, run, wasted and flagged.
- **Flagged**: only the calls a rule flagged (reading `.env`, `curl | bash`, `git push -f`, …),
  with a count badge on the activity-bar icon.
- **Live**: every tool call, newest first.

![Insights view](https://raw.githubusercontent.com/jiwoomap/treering/main/docs/media/insights-sidebar.gif)

## Requirements

This extension is a viewer. It reads the log through the `treering` command, and the log is
written by the TreeRing hook attached to your agent. Install both once:

```sh
uv tool install treering     # or: pipx install treering
treering init                # attaches to Claude Code, Grok Build and opencode; logs only
```

Then work with your agent and click the ring icon in the activity bar. macOS and Linux.

VS Code's built-in chat does not expose tool-call hooks, so it is not recorded. Run Claude Code
or opencode in the integrated terminal and this sidebar shows what they do.

## Settings

- `treering.logPath`: the ring log to read. Empty uses `$TREERING_LOG`, then
  `~/.treering/rings.jsonl`.

The terminal button in the view title opens `treering ui`, the full-screen dashboard.

## Privacy

Everything stays on your machine. The extension makes no network requests. The log holds a
short summary of each call (the command, file path or URL) and hashes of inputs and outputs,
not their contents.

## What it is not

An audit tool, not a sandbox. It makes tampering, false reports and waste visible; it does not
make them impossible. See
[what it gives you and where it stops](https://github.com/jiwoomap/treering#what-it-gives-you-and-where-it-stops).
