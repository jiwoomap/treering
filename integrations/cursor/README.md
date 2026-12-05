# TreeRing for Cursor

Reverse-engineer what your coding agent did. This plugin adds `preToolUse` and
`postToolUse` hooks that record every tool call to a tamper-evident log at
`~/.treering/rings.jsonl`. Nothing is blocked by default — it only records.

Read the record back with the [`treering`](https://github.com/jiwoomap/treering) CLI:

```sh
uv tool install treering      # or: pipx install treering
treering report               # what the agent did: outside reads, flagged calls, hosts, MCP
treering ui                   # live dashboard, updates as the agent works
treering watch                # the same feed as plain lines
```

## Requirements

The hook runs `treering` from your `PATH`, falling back to `uvx treering` if it
is not installed. Install one of them so the hook can run.

## What it records

Per tool call: the session id, tool name, a short summary (command, file path or
URL), a SHA-256 of the full input, and the decision. Full inputs and outputs are
**not** stored — only their hashes — so the log never becomes a copy of your code
or secrets.

## Make the log tamper-evident

```sh
treering seal      # once, in a terminal you opened yourself: asks for a passphrase, prints no key
treering verify    # later, also yourself: asks for the passphrase and checks every seal
```

## Enforce instead of only recording

To let the rule pack deny or ask (`treering rules` lists it), attach through the
CLI instead: `treering init --agent cursor --enforce`. Cursor does not enforce
`ask` from hooks, so a rule that wants a human blocks the call there.

License: Apache-2.0.
