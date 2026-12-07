# TreeRing

**What was your coding agent actually doing?**

You leave an agent running for twenty minutes. The task is done—or it isn't—but you still do not
know which files it read, which commands it ran, or why this session cost three times more than
yesterday's on a similar prompt. Switch models and the gap gets worse: was the expensive model
doing better work, or just more work (extra reads, bigger dumps into context, more tool calls)?

TreeRing answers that by recording **every tool call** from **Claude Code**, **Grok Build**, and
**opencode** on your machine. This extension is the viewer: **Graph**, **Insights**, **Summary**,
**Flagged**, and **Live** update as the agent works—what was read, edited, and run; what looked
risky; what looked wasteful; and what it cost per request and per model.

Full story and lessons from real sessions:
[What was my coding agent actually doing? (And why a cheaper model was often enough)](https://dev.to/jiwoomap/what-was-my-coding-agent-actually-doing-and-why-a-cheaper-model-was-often-enough-249o).

![The TreeRing sidebar filling in as an agent works](https://raw.githubusercontent.com/jiwoomap/treering/main/docs/media/graph.gif)

## Where the tokens go

Once you can see the log, a lot of “mystery” spend turns into a few repeat patterns. TreeRing
marks the call that caused them:

- **Failure loops** — three or more failed calls in a row
- **Repeated calls** — the same read or command three or more times
- **Large outputs** — 50 KB or more dumped into context
- **Slow calls** (1 min+) and requests with 40+ tool calls

Insights and per-request cost chips help separate **real reasoning** from **mechanical**
read/edit/run work—the split that matters when you choose a default model or tune skills and
context for a task.

![Insights view](https://raw.githubusercontent.com/jiwoomap/treering/main/docs/media/insights-sidebar.gif)

## Views

| View | What you get |
|------|----------------|
| **Graph** | Session as a tree (subagents, cost, model) |
| **Insights** | Where effort went; waste tags on the offending calls |
| **Summary** | Per request: read, edited, run, flagged |
| **Flagged** | Risky calls only |
| **Live** | Every tool call as it happens |

## How it works

- **Hooks, not a proxy.** TreeRing attaches to agent hooks. Nothing is intercepted on the
  network; traffic does not leave your machine for auditing.
- **Tamper-evident log.** Entries are hash-chained; optional seals and anchors.
  `treering verify` detects edits or truncation. **You** run sealing—not the agent.
- **No LLM in the decision.** Risky actions (e.g. `.env`, credentials, `curl | bash`,
  force-push) are flagged by **deterministic rules**, not a second model that prompt injection
  could argue with. Log-only by default; `--enforce` can block.

## Get started

```sh
uv tool install treering     # or: pipx install treering
treering init                # attaches to the agents it finds; logs only, blocks nothing
```

The extension is the sidebar; the `treering` CLI does the recording. Work with your agent in the
terminal, then open the **TreeRing** icon in the activity bar.

## Limits

Early prototype; macOS, Linux and Windows. An audit tool, not a sandbox—it runs as your user. Cost is
exact for opencode and estimated for Claude Code / Grok Build. VS Code's built-in chat does not
expose tool-call hooks; use Claude Code, Grok Build, or opencode in the integrated terminal.

[Docs](https://jiwoomap.github.io/treering/) · [Source](https://github.com/jiwoomap/treering) (Apache-2.0)