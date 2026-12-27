---
title: Attach the hook by hand — Claude Code, Codex, opencode and the Grok Build plugin
description: Wire treering hook into Claude Code settings, Codex hooks or an opencode plugin by hand, read and anchor the rings, and what the hook records and never blocks on.
---

# Attach the hook by hand

`treering init` does everything on this page for you ([Get started](start.md)). Read on if you want to see or write the wiring yourself.

![treering init attaches the hook; four tool calls are allowed, denied or sent to a human; editing a ring makes verify fail](media/hook.gif)

No agent at hand? Replay the second half of that recording against a throwaway log:

```sh
uvx treering demo --hook
```

## Claude Code: one hook, zero agent code

The fastest way to see real rings: let Claude Code call `treering hook` on every tool use. The hook runs as a **separate process** from the agent — which is exactly what the single-writer principle needs — reads the tool call as JSON on stdin, appends one sealed ring, and (optionally) denies or asks.

```sh
uv tool install .                                   # puts `treering` on PATH
treering seal                                       # once, typed by you: asks for a passphrase, prints no key
```

**Shortcut:** `treering init` does all of this in one step. It writes the hooks below into Claude Code's settings and a plugin into opencode's, and loads the default rule pack in log-only mode (`treering rules` lists it; `treering init --enforce` lets it deny and ask), `--scope project` limits it to this repository, and `treering init --remove` detaches it. In opencode a rule that wants to ask a human blocks the call instead, because a plugin cannot open a prompt.

To wire it by hand: `~/.claude/settings.json` (all projects) or `.claude/settings.json` (this project):

```json
{
  "hooks": {
    "PreToolUse":  [{ "matcher": ".*", "hooks": [{ "type": "command", "command": "treering hook --deny 'rm -rf' --ask 'git push'", "timeout": 10 }] }],
    "PostToolUse": [{ "matcher": ".*", "hooks": [{ "type": "command", "command": "treering hook", "timeout": 10 }] }],
    "Stop":        [{ "hooks": [{ "type": "command", "command": "treering hook", "timeout": 10 }] }]
  }
}
```

Then work as usual and look at the rings:

```sh
treering log ~/.treering/rings.jsonl --runs          # one line per Claude Code session
treering log ~/.treering/rings.jsonl --run <id>      # every tool call in that session
treering anchor ~/.treering/rings.jsonl --to ~/Dropbox/anchors.jsonl   # somewhere the agent can't write
treering verify ~/.treering/rings.jsonl --key <root> --anchors ~/Dropbox/anchors.jsonl
```

What each ring records: the session id (as `run_id`), tool name, a short summary (the command, file path, URL…), a SHA-256 of the full input, the decision, and for `PostToolUse` a hash of the output. Full inputs and outputs are **not** stored — the hash is enough to prove later what was passed, without leaking it into the log. `--deny` / `--ask` are plain regexes over the whole command (or file path, URL…), not only the part the ring keeps; without them the hook is observe-only, which is the recommended first week. Parallel tool calls are serialised with a file lock so the seal ratchet never skips. To add a ring the hook reads the log from its end, only as far back as it needs, so a call takes the same time however long the log is. Damage further up is for `treering verify` to find.

The hook is deterministic and never consults a model (principle 4). It also never blocks the agent on its own failure: if it cannot write the log it prints to stderr and exits 1, which Claude Code treats as a warning, not a denial. A rule's own deny or ask still stands when the log cannot be written. A last line cut short by an interrupted write is marked, skipped and reported by `treering verify`; recording goes on after it.

## Codex

`treering init --agent codex` writes this for you. By hand, in `~/.codex/hooks.json` (all projects) or `.codex/hooks.json` (this project, once Codex trusts it):

```json
{
  "hooks": {
    "PreToolUse":       [{ "matcher": "*", "hooks": [{ "type": "command", "command": "treering hook --policy default --observe --module codex", "timeout": 10 }] }],
    "PostToolUse":      [{ "matcher": "*", "hooks": [{ "type": "command", "command": "treering hook --module codex", "timeout": 10 }] }],
    "UserPromptSubmit": [{ "hooks": [{ "type": "command", "command": "treering hook --module codex", "timeout": 10 }] }],
    "SubagentStart":    [{ "hooks": [{ "type": "command", "command": "treering hook --module codex", "timeout": 10 }] }],
    "SubagentStop":     [{ "hooks": [{ "type": "command", "command": "treering hook --module codex", "timeout": 10 }] }],
    "Stop":             [{ "hooks": [{ "type": "command", "command": "treering hook --module codex", "timeout": 10 }] }]
  }
}
```

Then type `/hooks` in Codex (**Settings > Hooks** in the desktop app) and trust them; until then they do not run. What differs from Claude Code:

- **`ask` blocks.** Codex does not support `ask` from a hook: it runs the call anyway. So under `--enforce` a rule that wants a human denies the call.
- **Results come from the transcript.** The hook input has no exit code, so TreeRing looks it up in the session's file under `~/.codex/sessions`. When it is not there, the ring leaves the result out.
- **Hosted tools are not seen.** Codex runs no hook for its own web search. A call that Codex itself rejects, such as a patch that does not apply, has no result ring.

## opencode

Same hook, called from a plugin. `treering init --agent opencode` writes it for you; to do it by hand, copy [`integrations/opencode/treering.ts`](https://github.com/jiwoomap/treering/blob/main/integrations/opencode/treering.ts) to `~/.config/opencode/plugins/treering.ts` (all projects) or `.opencode/plugins/treering.ts` (this project). It forwards `tool.execute.before` / `tool.execute.after`, `chat.message`, and subagent lifecycle events (`session.created` / `session.idle` / `session.status`) to `treering hook` and throws when the hook says `deny` or `ask`. Configure through the environment:

```sh
export TREERING_LOG=~/.treering/rings.jsonl        # same log as Claude Code, or a separate one
export TREERING_DENY='rm -rf,git push --force'     # comma-separated regexes; unset = observe only
```

Rings from opencode carry `module=opencode`, so one log can hold both agents and `treering log --runs` still separates sessions.

## Grok Build Marketplace plugin

A Grok Build Marketplace plugin ([`integrations/cursor`](https://github.com/jiwoomap/treering/tree/main/integrations/cursor)) is under review; until it is listed, `treering init` is the way in, and having both later is fine. Grok Build does not enforce `ask` from hooks, so under `--enforce` a rule that wants a human blocks the call there, as it does in opencode.

The plugin logs to `~/.treering/rings.jsonl` and needs `treering` or `uvx` on PATH. Rings are hash-chained but unsealed until you run `treering seal` yourself ([why it must be you](record.md#sealing-is-a-persons-job)).

Installing a skill, plugin or MCP server you did not write? Run it once with the hook attached and read what it made the agent do. When you want the rules to stop things instead of only flagging them, run `treering init --enforce` (`treering rules` lists them).

Rings already written cannot be quietly rewritten: each is sealed with a key that is then destroyed, so `treering verify` exposes the edit (it asks you for the passphrase you sealed with). (The writer still runs as your user: an agent that reads the current key file can forge rings from that point on. Log-only mode always blocks direct reads of that file and stops the agent from sealing on your behalf, and a separate-account writer is on the roadmap.)
