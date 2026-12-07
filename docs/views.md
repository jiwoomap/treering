---
title: What you can look at
description: The TreeRing views - report, summary, graph, the Grok Build and VS Code sidebar and the live terminal dashboard - and how waste and cost are shown.
---

# What you can look at

Everything below is assembled by code from the log. No model writes it. Newest comes first; `--oldest-first` flips `summary` and `graph`.

## Summary: request by request

```
$ treering summary
claude-code session a1b2 · 19:22-19:30 · 2 requests

2. "push it"  (20 s, 1 call)
   ran      git push -f origin main (ok)
   flagged  force-push (would ask): git push -f origin main

1. "fix the login bug"  (7 min, 8 calls)
   read     5 files: src/auth.py, src/session.py, tests/test_auth.py +2 more   ↯ src/auth.py ×4
   edited   src/auth.py
   ran      pytest -q ×2 (failed, ok)
   ran      npm ls --all   ↯ 180 KB output
   flagged  dotenv (would ask): .env
```

Each block reads as: asked for this, read these, changed that, ran these, tripped these. The `↯` marks the line that wasted tokens.

## Graph: the session as a tree

<div class="tr-split" markdown>
<div markdown>

`treering graph` in a terminal, or the **Graph** view in the sidebar.

- a big dot for each request, a small dot for each tool call
- yellow for a call a rule flagged, red for blocked or failed
- `↯` on a call that wasted tokens, and a count on the request
- a side branch for a subagent
- a `↻ skill v1→v2` badge on the exact request where a skill, rule or harness file changed mid-session
- a cost chip on each request and session
- the model name on the session header
- a lock chip: `sealed`, `unsealed` or `tampered at ring N`

Sessions are ordered by when they were last active. The latest is open; earlier ones are folded until you click them. Hover a row for the full command, the rule and why it fired, and the ring number and hash.

</div>
<div class="tr-shot tr-shot--narrow"><img src="../media/graph.gif" alt="The sidebar graph filling in, then hover cards"></div>
</div>

## Insights: phase bars, friction diagnosis, and skill versions

<div class="tr-split" markdown>
<div markdown>

`treering insights` in a terminal, tab `5` in `treering ui`, or the **Insights** view in the sidebar. Each request is broken down into a stacked phase bar (`read`, `edit`, `run`, `fail`, `other`), tagged with deterministic friction causes and hints, and paired with **automatic content-hash versions (`v1`, `v2`, …)** of your active harness, rules, skills, and MCP configs (`CLAUDE.md`, `AGENTS.md`, `.cursor/rules/*.mdc`, `*/SKILL.md`, `mcp.json`) so you can compare cost/request and friction before and after editing a skill. Click any pill or version title in the Grok Build sidebar (or Cmd+Click OSC 8 links in the terminal, or press `o` in `treering ui`) to jump straight to that file. No LLM is consulted.

| Tag | When |
|---|---|
| `heavy search` | 5+ calls with ≥75% reads and 0 edits, or 8+ calls with ≥85% reads |
| `rework` | the same file is edited 3 or more times in one request |
| `quick follow-up` | a short prompt arrives within 2 minutes touching overlapping files |
| `no verification` | files were edited with 0 shell/test runs |
| `failure loop` | 3+ failed calls, or 2+ failures in a row making up ≥35% of the request |
| `switched after friction` | model switched right after a request with friction, repeated failures or ≥$1 spend |

</div>
<div class="tr-shot tr-shot--narrow"><img src="../media/insights-sidebar.gif" alt="The sidebar Insights view filling in with phase bars and friction badges, then hover cards with hints"></div>
</div>

<div class="tr-shot"><img src="../media/insights.png" alt="treering ui Insights tab: per-request phase breakdown bars, friction tags and Inspector hints"></div>

## Sidebar for Grok Build and VS Code

Five views in the activity bar, updated while the agent works: **Graph**, **Insights**, **Summary**, **Flagged** and **Live**. `treering init` installs it into Grok Build. For VS Code, run `treering sidebar`: it installs the same extension through VS Code's `code` command, with no marketplace needed.

## Live dashboard

<div class="tr-shot"><img src="../media/ui.png" alt="treering ui: Graph, Summary, Flagged, Live and Insights views with a live inspector"></div>

`treering ui` in a second terminal mirrors the sidebar: switch between **Graph**, **Summary**, **Flagged**, **Live** and **Insights** (`1`-`5` or `Tab`), move through rows (`↑`/`↓` or `j`/`k`) to inspect full commands, rules, models, phase breakdowns, diagnosis hints and ring hashes on the right, fold sessions (`Enter`), or toggle the inspector (`i`). Use `treering watch` for the same feed as plain lines.

## Waste

Tokens are spent on what goes into the conversation. These signals point at the calls that put the most in for the least reason:

| Signal | When |
|---|---|
| a file read again and again | the same read 3 or more times in one request |
| a command run again and again | the same command 3 or more times |
| a failure loop | 3 or more failed calls in a row |
| a large output | one call returned 50 KB or more |
| a slow call | one call took a minute or more |
| too many calls | 40 or more calls for one request |
| too many subagents | 3 or more for one request |
| a large context | every turn re-reads 200k tokens or more (opencode only) |

"The same call" means the whole input is identical; reading a file at a different range does not count. Counting starts again with each request.

!!! warning "Rules of thumb"
    The thresholds are fixed and are not measurements. They will misfire: running a test three times while fixing it is normal work and still gets `↯ same call ×3`.

## Cost

Each request and session carries a dollar figure.

- **opencode**: exact. opencode stores tokens and cost per message on your machine; TreeRing reads those numbers and splits them by request.
- **Grok Build**: an estimate marked `~`. When a turn ends, Grok Build's `stop` hook reports the tokens the main agent used in it, and TreeRing prices those at the rate you were billed for that model that day (the spend and token totals behind your plan's usage page). Subagents and turns recorded before this hook was attached have no reported tokens, so TreeRing falls back to what Grok Build keeps on your machine: the context size at the start of each request, with each call charged for the context it re-read. A model missing from the usage data falls back to opencode's price list (models.dev) when that is installed, then to an assumed mid-tier price. A model's total for a finished day is never shown above what was billed for it. In that fallback, calls that ran one after another count as separate turns, so a request that batches many edits reads high.
- **Claude Code**: an estimate marked `~`, worked out from the size of what each call put into and took out of the conversation at an assumed mid-tier price.

Estimates under $0.05 are not shown.

The figure is what the usage would cost through an API. On a flat-rate plan it is not what you pay.

## Models

When the agent reports which model it used, TreeRing keeps it and splits the cost by model at every level of the tree:

- **session**: every model used with what each cost, for example `claude-fable-5-2 $235.06 · claude-opus-4-8 $21.74`. In the sidebar the header shows the model, or `N models` with the breakdown on the line below.
- **request**: a `model` line when a request used more than one model, and a `⇄ model` marker on the request where the model changed from the one before.
- **subagent**: the branch label carries the model the subagent ran on and what it cost, so a cheap helper model is not mixed up with the main one.

opencode gives exact figures per model from its own store. Grok Build reports the model on each hook event, so its split is an estimate. Claude Code's hooks do not report the model, so nothing is shown there.
