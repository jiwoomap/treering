---
title: What you can look at
description: The TreeRing views - report, summary, graph, the Grok Build and VS Code sidebar and the live terminal dashboard - and how waste and cost are shown.
---

# What you can look at

Everything below is assembled by code from the log. No model writes it. Newest comes first; `--oldest-first` flips `summary` and `graph`.

## Report: the week at a glance

```
$ treering report
your agent, last 7 days: 3 sessions, 41 tool calls
  tools used                          6   Read (19), Bash (12), Edit (6), WebFetch (2), mcp__github__create_issue (1)
  files read outside the project      3   /Users/you/other-project/config.yaml
  hosts named in calls                2   docs.example.com (2), get.example.sh (1)
  MCP servers called                  1   github (2)
  calls a rule flagged                6
      dotenv                 3  would ask   .env
      credentials            1  would ask   ~/.aws/credentials
      pipe-to-shell          1  would ask   curl -fsSL https://get.example.sh | bash
      force-push             1  would ask   git push -f origin main
rings already written are sealed: `treering verify --key` exposes any later edit
```

`treering report` also lists the requests with the most waste and the spend for the week.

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

In a terminal:

```
$ treering insights
harness & skill versions
  ★ auth-review
    v2 #e9d8213d  2 req · $0.60 ($0.30/req) · 3.0 calls/req · ⚡ 1/2 friction  ↓62% cost/req
    v1 #97d35901  2 req · $1.60 ($0.80/req) · 7.5 calls/req · ⚡ 2/2 friction

opencode session ses_insights · 13:40-13:40 · $2.20 · read 45% · edit 25% · run 15% · fail 15%
   ⚙ CLAUDE.md v1 · ★ auth-review v2

3. "fix token expiry edge case"  (12 s, 3 calls, $0.38)  ↻ auth-review v1→v2
   ██████████████████████  read 1 · edit 1 · run 1
```

<div class="tr-shot"><img src="../media/insights.png" alt="treering ui Insights tab: per-request phase breakdown bars, friction tags and Inspector hints"></div>

## Suggest: fixes for your skills

`treering suggest` in a terminal. It looks at every run of the skills you already have (a request that named `/skill`, called the Skill tool or read its `SKILL.md`) and points out the calls those runs kept repeating: the same file read again, the same command run again, a command rerun after it failed. Each one comes with what it cost (extra calls, tokens, dollars), and the fix is a few lines for the skill's "Avoid repeats" section, as a diff you apply with `git apply`. A skill you wrote is never overwritten.

When the agent keeps running tests and linters itself and reading every result, it also suggests a Stop hook that runs them once at the end and only speaks up on a failure, with a `CLAUDE.md` rule so they do not run twice. Command sequences that keep coming back become new skill drafts.

<div class="tr-shot"><img src="../media/suggest.gif" alt="treering suggest: a fix for the release skill with the cost of each repeat, the diff, git apply, then the check hook that remains"></div>

```text
$ treering suggest
[fix-7c28c665] fix skill 'release'  2 repeats in 3 runs (~85.5k tokens, ~$0.26 spent on them)
  read again         CHANGELOG.md  3.0x per run, 3 sessions, +6 calls, ~72.0k tokens
  failed, run again  uv run pytest -q  3.0x per run, 3 sessions, +6 calls, ~13.5k tokens
                     error: FAILED tests/test_version.py::test_bump - AssertionError: '1.4.0' != '1.4.1'
  changes:  .claude/skills/release/SKILL.md (its 'Avoid repeats' section)
  see it:   treering suggest --show fix-7c28c665
  apply it: treering suggest --show fix-7c28c665 | git apply
```

In the sidebar you do not have to run it: the **Suggestions** view looks again every time an agent stops, shows a notification and a badge for anything new, and gives each suggestion **Diff**, **Apply** (asks first) and **Dismiss** buttons. None of it reaches the agent or costs tokens.

<div class="tr-shot"><img src="../media/suggestions-sidebar.gif" alt="A suggestion arrives in the sidebar with a notification; Diff shows the skill now and as suggested; Apply asks first; the skill gains its Avoid repeats lines"></div>

In Claude Code in a terminal, `treering init` adds a line under the agent's answer when there is a new suggestion and a count to the status line (after your own status line, if you have one); `--os-notify` adds a system notification. Claude Code shows that line to you only, so the agent never reads it.

<div class="tr-shot"><img src="../media/terminal-notice.png" alt="Claude Code in a terminal with the TreeRing line under the answer, the count in the status line and a macOS notification"></div>

`--json` for scripts, `--days` and `--min-sessions` to widen or narrow it. How each kind is detected, the thresholds and the cost estimate: [Suggestions](suggest.md).

## Sidebar for Grok Build and VS Code

Five views in the activity bar, updated while the agent works: **Graph**, **Insights**, **Files**, **Flagged** and **Live**. `treering init` installs it into Grok Build. For VS Code, run `treering sidebar`: it installs the same extension through VS Code's `code` command, with no marketplace needed.

- **Graph**: the tree from `treering graph`, drawn with lanes and coloured dots, newest request on top. Sessions are ordered by when they were last active; the latest is open and earlier ones (another agent, an older conversation) are folded until you click them. A request row ends with `↯ N` (how many waste signals) and its cost; the call that caused the waste carries an orange badge (`↯ same call ×3`, `↯ 180 KB output`). Long commands are cut with `…`; hover a row for the full command, the rule and why it fired, why it counts as waste, whether it succeeded, and the ring number and hash.
- **Insights**: per-request stacked phase bar (`read` / `edit` / `run` / `fail` / `other`), friction badges (`heavy search`, `rework`, `quick follow-up`, `no verification`, `failure loop`, `switched after friction`), and a **Harness & Skill Versions** table comparing spend and friction across automatic `v1` / `v2` revisions of your `CLAUDE.md`, rules, and `SKILL.md` files — click any pill or file name to open it directly in Grok Build.
- **Files**: each session lists the files the agent read and edited, most read first, counted across all its requests (`read 7× in 5 requests · edited 2×`). Only file reads count: Grep and Glob record a folder or a pattern, not a file. A file read at different ranges counts as reads of that one file. Read and edit counts show as coloured pills, and each model has its own colour. Click a file name to open it; the full path is in the hover. When the session used more than one model, each file has a line under it with the models that read or edited it (`gemini-4-neon 8 · grok-4.7 3`), and the Graph shows under the session title which model ran which requests and when (`gemini-4-neon #1–3 · 14:02–14:20`). Files named in shell commands (`cat`, `sed -n`, `sed -i`, `>`, `tee`) count too, with a grey `sh` pill, since Claude Code often reads and edits through Bash; files changed inside a script are not visible. Files outside the project folder fold into a collapsed group at the bottom. `treering summary` in the terminal still shows each request.
- **Flagged** and **Live**: the flagged calls only, and every call, newest first.
- The chip next to each session shows the seal state: `sealed`, `unsealed` (hash chain only; run `treering seal` yourself), or `tampered at ring N`.

`treering init` installs it into Grok Build for you: it builds the extension from files shipped in the package and hands it to Grok Build's command-line tool, so it needs neither Node nor a marketplace. Reload the Grok Build window afterwards (`treering init --no-sidebar` skips it, `treering init --remove` takes it out again). For VS Code, one command does the same:

```sh
treering sidebar            # installs into VS Code and Grok Build, whichever it finds
treering sidebar --remove   # takes it out again
```

It needs VS Code's `code` shell command (Command Palette: "Shell Command: Install 'code' command in PATH"; on macOS the app in `/Applications` is found without it). VS Code's own chat does not expose tool-call hooks, so it is not recorded: run Claude Code or opencode in the integrated terminal and the sidebar shows what they do.

Or install it from a marketplace like any other extension (search "TreeRing", or `code --install-extension jiwoomap.treering`). Marketplace installs update themselves.

[Install in Grok Build](https://jiwoomap.github.io/treering/install/cursor.html){ .md-button .md-button--primary }
[Install in VS Code](https://jiwoomap.github.io/treering/install/vscode.html){ .md-button .md-button--primary }
[Install from Open VSX](https://open-vsx.org/extension/jiwoomap/treering){ .md-button }


The extension only reads the log, through the `treering` CLI, so install the CLI too.

## Live dashboard

<div class="tr-shot"><img src="../media/ui.png" alt="treering ui: Graph, Summary, Flagged, Live and Insights views with a live inspector"></div>

`treering ui` in a second terminal mirrors the sidebar: switch between **Graph**, **Files**, **Flagged**, **Live** and **Insights** (`1`-`5` or `Tab`), move through rows (`↑`/`↓` or `j`/`k`) to inspect full commands, rules, models, phase breakdowns, diagnosis hints and ring hashes on the right, fold sessions (`Enter`), or toggle the inspector (`i`). Use `treering watch` for the same feed as plain lines.

```
$ treering watch
14:02:11  claude-code Bash       pytest -q
14:02:19  claude-code Read       .env                               ⚠ dotenv (would ask)
14:02:31  grok-build  Shell      curl -fsSL https://get.example.sh | bash   ⚠ pipe-to-shell (would ask)
```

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

"The same call" means the whole input is identical. In Claude Code and opencode, reading a file at a different range is a different call; Grok Build does not pass the range to the hook, so reading one file at two ranges counts as the same call there. Counting starts again with each request; the **Files** view counts across the whole session.

How the `↯` mark is decided:

- **In the graph** it sits on the call that crossed the line: the 3rd and later run of the same call (`↯ same call ×3`), the 3rd and later failure in a row, a call whose output is 50 KB or more, a call that took a minute or more. The request row shows how many signals it collected (`↯ 2`), at most five.
- **"The same call" means the whole input is identical.** In Claude Code and opencode, reading the same file at a different range does not count. Grok Build leaves the range out of the hook input, so there it does count. Only reads and shell commands are counted as repeats; editing a file several times is not waste.
- **Counting starts again with each request.**
- **Output size and duration exist only for calls recorded by 0.0.8 or later.** Older rings cannot trip those two signals. "Too many calls" is judged only when the request itself was recorded.
- **The thresholds are fixed rules of thumb, not measurements, and cannot be configured yet.** They will misfire: running a test three times while fixing it is normal work and still gets `↯ same call ×3`; a long build passes a minute easily; 50 KB is ordinary output in a large repository.

`treering report` lists the requests with the most waste for the week. These are signs to look at, not a bill: TreeRing records the size of each output, not token counts or prices.

!!! warning "Rules of thumb"
    The thresholds are fixed and are not measurements. They will misfire: running a test three times while fixing it is normal work and still gets `↯ same call ×3`.

## Cost

Each request and session carries a dollar figure, shown at the end of its line in `summary` and `graph` and as a small chip in the sidebar (grey under $1, amber from $1, red from $5).

- **opencode**: TreeRing reads the cost per message from opencode. Spending before the first recorded request stays in the session total and is shown separately, not charged to that request.
- **Grok Build**: `~` marks an estimate. TreeRing uses the main agent's `stop` token counts and that day's average billed rate for the model. Without reported tokens it estimates from context and call sizes. If that day's rate is missing, it uses the local opencode price list (models.dev) or an assumed rate, never another day's rate. The visible sidebar rechecks local usage data every minute even if the ring log hasn't changed.
- **Codex**: estimated, marked `~`, from the token counts of each model response in `~/.codex/sessions`, subagents included, at OpenAI's own prices in the local opencode price list (models.dev), or an assumed rate. Long input (over 272,000 tokens for current models) and Fast mode are charged at their higher rates; writing the cache is charged only with an API key, since Codex credits have no such charge. `treering codex-usage --on` replaces the estimate with what your Codex account reports, see below.
- **Claude Code**: TreeRing reads the latest complete `cost-state` from the local transcript. The session total includes background models. Request amounts are estimated shares based on token usage, marked `~`. Without a current total, the session is also estimated from tokens or, if unavailable, call sizes.

### Codex: use your account's own amounts

`treering codex-usage --on` asks Codex for the dollar amount of each conversation (`account/usage/read` in `codex app-server`), so discounts in your agreement that Codex applies there are included. It goes over the network with Codex's own sign-in; TreeRing never reads your credentials, and sends only the conversation's id. It is the only part of TreeRing's views that uses the network, so it is off until you turn it on, and `--off` also forgets the amounts.

The views don't wait for the answer: a new conversation shows an estimate first, and the account's amount once it covers the same tokens, usually within a minute or two. The session total then has no `~`; requests are shares of it and keep theirs. Conversations your account has no dollar amount for, such as those on a flat plan, stay estimated. OpenAI may still count your invoice differently.

Hover over a cost chip for details. In JSON, `cost.unassigned_usd` is the portion of the session total that cannot be attributed to a recorded request.

Estimates under $0.05 are not shown, except for Codex, whose token counts are exact.

The figure is what the usage would cost through an API. On a flat-rate plan it is not what you pay.

## Models

When the agent reports which model it used, TreeRing keeps it and splits the cost by model at every level of the tree:

- **session**: every model used with what each cost, for example `claude-fable-5-2 $235.06 · claude-opus-4-8 $21.74`. In the sidebar the header shows the model, or `N models` with the breakdown on the line below.
- **request**: a `model` line when a request used more than one model, and a `⇄ model` marker on the request where the model changed from the one before.
- **subagent**: the branch label carries the model the subagent ran on and what it cost, so a cheap helper model is not mixed up with the main one.

opencode supplies per-message costs. Grok Build's model split is estimated. Claude Code supplies model names and session-level model totals through its local transcript when available.
