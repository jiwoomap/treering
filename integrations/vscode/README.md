# TreeRing

**What was your coding agent actually doing?**

Long agent sessions are a black box. The task is done (or not), but you don't know which files
the agent read, which commands it ran, or why this session cost three times more than
yesterday's.

TreeRing records every tool call from Claude Code, Grok Build and opencode on your machine, and
this sidebar shows it live: what was read, changed and run, what was risky, what was wasted, and
what it cost.

![The TreeRing sidebar filling in as an agent works](https://raw.githubusercontent.com/jiwoomap/treering/main/docs/media/graph.gif)

## Where the tokens go

Most waste comes from a few patterns, marked on the call that caused them:

- **Failure loops**: 3+ failed calls in a row
- **Repeated calls**: the same read or command 3+ times
- **Large outputs**: 50 KB+ dumped into the context
- **Slow calls** (1 min+) and requests with 40+ tool calls

Each request shows its cost and model, so you can tell whether the expensive model did better
work or just more work. The author's write-up:
[why a cheaper model was often enough](https://dev.to/jiwoomap/what-was-my-coding-agent-actually-doing-and-why-a-cheaper-model-was-often-enough-249o).

![Insights view](https://raw.githubusercontent.com/jiwoomap/treering/main/docs/media/insights-sidebar.gif)

## Views

**Graph** (the session as a tree, with subagents, cost and model) · **Insights** (where the
effort went) · **Summary** (read, edited, run and flagged, per request) · **Flagged** (risky
calls only) · **Live** (every call)

## How it works

- **Hooks, not a proxy.** Nothing is intercepted and nothing leaves your machine.
- **A tamper-evident log.** Entries are hash-chained, and sealing is run by you, not the agent.
- **No LLM in the decision.** Deterministic rules flag risky actions. Log-only by default.

## Get started

```sh
uv tool install treering     # or: pipx install treering
treering init                # attaches to the agents it finds; logs only, blocks nothing
```

The extension is the viewer; the `treering` command does the recording. Work with your agent,
then click the ring icon in the activity bar.

## Limits

Early prototype, macOS and Linux. An audit tool, not a sandbox. Cost is exact for opencode and
an estimate elsewhere. VS Code's built-in chat exposes no tool-call hooks, so run Claude Code or
opencode in the integrated terminal.

[Docs](https://jiwoomap.github.io/treering/) · [Source](https://github.com/jiwoomap/treering) (Apache-2.0)
