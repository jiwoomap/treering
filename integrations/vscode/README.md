# TreeRing

**What was your coding agent actually doing?**

You leave an agent running for twenty minutes. The task is done—or it isn't—but you still do not
know which files it read, which commands it ran, or why this session cost three times more than
yesterday's on a similar prompt. Switch models and the gap gets worse: was the expensive model
doing better work, or just more work (extra reads, bigger dumps into context, more tool calls)?

TreeRing answers that by recording **every tool call** from **Claude Code**, **Grok Build**, and
**opencode** on your machine. This extension is the viewer: **Graph**, **Insights**, **Files**,
**Flagged**, and **Live** update as the agent works—what was read, edited, and run; what looked
risky; what looked wasteful; and what it cost per request and per model.

> **After installing, seal the log yourself in your own terminal: `treering seal`.**
> The agent must not do it. Why, and how to check, is in "Seal the log yourself" below.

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

## Suggestions: fixes for what keeps costing you

When a session ends, the **Suggestions** view looks at what the agent kept repeating and offers a
fix, with the tokens and dollars the repeats cost: a few lines for a skill that made the agent
reread a file or rerun a failing command, a Stop hook that runs your checks once instead of the
agent running them again and again, or a new skill for a command sequence you keep typing.

![A suggestion arrives in the sidebar with a notification; Diff shows the skill now and as suggested; Apply asks first; the skill gains its Avoid repeats lines](https://raw.githubusercontent.com/jiwoomap/treering/main/docs/media/suggestions-sidebar.gif)

- A notification and a badge tell you when one arrives. None of it enters the agent's context, so it costs no tokens.
- **Diff** opens the file as it is against the suggestion. **Apply** asks first, and a file you wrote yourself is never overwritten. **Dismiss** hides it.
- The bell in the view's title bar turns suggestions off and on. `treering suggest --off` / `--on` does the same from a shell.
- In a terminal, Claude Code gets one line under the answer and a count in the status line.

[How suggestions are found](https://jiwoomap.github.io/treering/suggest/)

## Views

| View | What you get |
|------|----------------|
| **Graph** | Session as a tree (subagents, cost, model) |
| **Insights** | Where effort went; waste tags on the offending calls |
| **Files** | Per session: files read and edited, most read first, counted across requests |
| **Flagged** | Risky calls only |
| **Live** | Every tool call as it happens |
| **Suggestions** | Fixes for repeats, with what they cost; Diff, Apply, Dismiss |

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

## ⚠️ Seal the log yourself. Do not ask the agent.

Until you seal it, the log is only hash-chained: anything that can write the file, the agent
included, can rewrite a ring and recompute every hash after it. **Sealing** signs each ring with a
key derived from your passphrase and then destroys that key, so a later edit shows up in
`treering verify`. It is off until you turn it on.

**A person has to do this, in a terminal window you opened yourself** (not the agent's chat and
not the agent's terminal). If the agent ran it, the agent would have held the key, and the seal
would prove nothing. The hook blocks an agent that tries.

```sh
treering seal       # type a long passphrase twice; nothing secret is printed
treering protect    # optional: the log can grow but cannot be deleted or rewritten
```

**Check it**

- The sidebar chip next to each session reads **`sealed`**. `unsealed` means sealing is still
  off; `tampered at ring N` means a ring was changed.
- Run `treering verify` yourself any time. It asks for the passphrase and should print
  `chain    intact` and `seals    intact`.

Keep the passphrase: it cannot be recovered, and without it the seals cannot be checked.

## Limits

Early prototype; macOS, Linux and Windows. An audit tool, not a sandbox—it runs as your user. Cost is
exact for opencode and estimated for Claude Code / Grok Build. VS Code's built-in chat does not
expose tool-call hooks; use Claude Code, Grok Build, or opencode in the integrated terminal.

[Docs](https://jiwoomap.github.io/treering/) · [Source](https://github.com/jiwoomap/treering) (Apache-2.0)