# TreeRing for Grok Build

Reverse-engineer what your coding agent did. This plugin adds `preToolUse`,
`postToolUse`, `postToolUseFailure`, `beforeSubmitPrompt`, `subagentStart`,
`subagentStop`, and `stop` hooks that record every request, subagent, and tool call to a
tamper-evident log at `~/.treering/rings.jsonl`. Nothing is blocked by default —
it only records.

`treering init` adds Claude Code, Codex and opencode to the same log.

Read the record back with the [`treering`](https://github.com/jiwoomap/treering) CLI:

```sh
uv tool install treering      # or: pipx install treering
treering report               # what the agent did: outside reads, flagged calls, hosts, MCP
treering summary              # per request: read, edited, ran, flagged, waste, cost
treering graph                # each session as a git-style tree with subagent branches
treering insights             # per request: phase breakdown bars and friction diagnosis
treering ui                   # live dashboard (Graph, Summary, Flagged, Live, Insights)
treering watch                # the same feed as plain lines
```

## Commands

- `/treering-report` — run `treering report` and highlight flagged calls to review
- `/treering-flagged` — list only the calls that tripped a TreeRing rule
- `/treering-insights` — run `treering insights` and summarize phase mix and friction causes

## Requirements

The hook runs `treering` from your `PATH`, falling back to `uvx treering` if it
is not installed. Install one of them so the hook can run.

## What it records

Per request and tool call: the session id, model, prompt summary (first 200
chars + hash), tool name, subagent lineage, a short summary (command, file path
or URL), a SHA-256 of the full input, output size, duration, success status, and
the rule decision. Full inputs and outputs are **not** stored — only their
hashes — so the log never becomes a copy of your code or secrets.

## Make the log tamper-evident

```sh
treering seal      # once, in a terminal you opened yourself: asks for a passphrase, prints no key
treering protect   # optional: OS append-only attribute so the log cannot be deleted or rewritten
treering verify    # later, also yourself: asks for the passphrase and checks every seal
```

## Enforce instead of only recording

To let the rule pack deny or ask (`treering rules` lists it) and install the
TreeRing activity-bar sidebar (**Graph**, **Insights**, **Summary**, **Flagged**,
**Live**), attach through the CLI: `treering init --agent grok-build --enforce`.
Grok Build does not enforce `ask` from hooks, so a rule that wants a human blocks
the call there.

License: Apache-2.0.
