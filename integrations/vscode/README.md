# TreeRing

**What was your coding agent actually doing?**

You leave an agent running for twenty minutes. The task is done—or it isn't—but you still do not
know which files it read, which commands it ran, or why this session cost three times more than
yesterday's on a similar prompt. Switch models and the gap gets worse: was the expensive model
doing better work, or just more work (extra reads, bigger dumps into context, more tool calls)?

TreeRing answers that by recording **every tool call** from **Claude Code**, **Codex**,
**Grok Build**, and **opencode** on your machine. This extension is the viewer: **Graph**, **Insights**, **Files**,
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

**What happens, and what you get.** Three examples:

| When this happens | You see | Diff shows | Apply does |
|---|---|---|---|
| Your `/release` skill reads `CHANGELOG.md` three times in a run, and does it again in the next run | **Fix skill 'release': 1 costly repeat, ~$0.22 spent on them** | Lines added to the skill's `SKILL.md`, under "Avoid repeats": read `CHANGELOG.md` once and reuse it | Adds those lines (if you edited the skill yourself, you get a diff to apply instead) |
| The agent runs `pytest` two or more times itself in each of 3 sessions in a project | **Run checks once at Stop: the agent ran them 24 times itself** | A Stop hook script that runs your checks once when the agent finishes, the settings entry that turns it on, and a `CLAUDE.md` rule | Writes the script and turns it on in `.claude/settings.local.json` (only yours, not committed; what's there stays, backed up first). The `CLAUDE.md` rule you add yourself |
| You type the same commands in the same order (`uv run pytest`, `ruff check`, `git commit`) in 3 sessions | **New skill 'pytest-ruff-git-commit': 3 steps seen in 3 sessions** | A new `SKILL.md` with those steps | Writes the skill |

*What's a hook?* A command your agent runs on its own at a set moment. The check hook runs at Stop, each time the agent finishes an answer: it runs your tests and linters once, says nothing if they pass, and hands the agent only the failure if one fails, so it fixes it right away. You no longer ask for the tests, and the agent no longer pays to run them over and over.

A suggestion shows up when the editor starts and each time the agent finishes. Apply always asks first; Dismiss hides it for good.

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
  network; traffic does not leave your machine for auditing. The one request TreeRing makes is for
  Codex costs: it asks your own Codex account, and `treering codex-usage --off` stops it.
- **Tamper-evident log.** Entries are hash-chained; optional seals and anchors.
  `treering verify` detects edits or truncation. **You** run sealing—not the agent.
- **No LLM in the decision.** Risky actions (e.g. `.env`, credentials, `curl | bash`,
  force-push) are flagged by **deterministic rules**, not a second model that prompt injection
  could argue with. Log-only by default; `--enforce` can block.

## Get started

Install the extension and press **Set Up** when it asks. It installs the `treering` program (with
[uv](https://docs.astral.sh/uv/), which it also installs if you do not have it) and runs
`treering init`. Then reload the window and restart your agents. Nothing is installed before you
press it; the command **TreeRing: Set Up** does the same later. By hand:

```sh
uv tool install treering     # or: pipx install treering
treering init                # attaches to the agents it finds; logs only, blocks nothing
```

In **Codex**, trust the new hooks once, or they do not run: type `/hooks`, or open **Settings >
Hooks** in the desktop app.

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
exact for opencode, the session total your account or agent reports for Codex and Claude Code where
there is one, and estimated otherwise (`~`). VS Code's built-in chat does not
expose tool-call hooks; use Claude Code, Codex, Grok Build, or opencode in the integrated terminal.

[Docs](https://jiwoomap.github.io/treering/) · [Source](https://github.com/jiwoomap/treering) (Apache-2.0)