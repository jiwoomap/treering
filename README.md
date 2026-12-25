# TreeRing — least-knowledge security layer for LLM agents

[![CI](https://github.com/jiwoomap/treering/actions/workflows/ci.yml/badge.svg)](https://github.com/jiwoomap/treering/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)
[![PyPI](https://img.shields.io/pypi/v/treering.svg)](https://pypi.org/project/treering/)
[![Open VSX](https://img.shields.io/open-vsx/v/jiwoomap/treering?label=Open%20VSX&logo=vscodium&color=A60EE5)](https://open-vsx.org/extension/jiwoomap/treering)
[![Open VSX downloads](https://img.shields.io/open-vsx/dt/jiwoomap/treering?label=downloads&logo=vscodium&color=A60EE5)](https://open-vsx.org/extension/jiwoomap/treering)
[![VS Code Marketplace](https://vsmarketplacebadges.dev/version-short/jiwoomap.treering.svg?label=VS%20Code%20Marketplace&color=007ACC)](https://marketplace.visualstudio.com/items?itemName=jiwoomap.treering)

**TreeRing** records what your coding agent actually did. Attach it to **Claude Code**, **Codex**, **opencode** or **Grok Build** and every request and tool call becomes a ring in a tamper-evident log on your machine, which you read back as a report, a graph, a terminal dashboard or an editor sidebar.

![treering ui: live Graph, Summary, Flagged, Live and Insights tabs with subagent branches, phase bar charts, friction diagnosis and a row inspector](https://raw.githubusercontent.com/jiwoomap/treering/main/docs/media/ui.gif)

## Get started

```sh
uv tool install treering
treering init              # log only, nothing is blocked; `treering init --remove` detaches it
treering report            # after a few sessions
```

Works on macOS, Linux and Windows. On Windows, attach with `treering init` (the hook line it writes runs in PowerShell and Git Bash alike); the marketplace plugins run a shell script (`treering-hook.sh`), which needs Git Bash on the PATH.

Restart your agent (in Grok Build: **Developer: Reload Window**; in Codex: type `/hooks`, or open Settings > Hooks in the app, and trust the TreeRing hooks, which do not run until you do), use it as usual, then run `treering report`, `treering graph` or `treering ui`. Options for each agent: [Get started](https://jiwoomap.github.io/treering/start/).

**Editor sidebar**: one click, no setup. It reads the log through the CLI above.

[![Install in Grok Build](https://img.shields.io/badge/Grok%20Build-Install-10B981?style=for-the-badge)](https://jiwoomap.github.io/treering/install/cursor.html)
[![Install in VS Code](https://img.shields.io/badge/VS%20Code-Install-007ACC?style=for-the-badge)](https://jiwoomap.github.io/treering/install/vscode.html)
[![Install from Open VSX](https://img.shields.io/badge/Open%20VSX-Install-A60EE5?style=for-the-badge)](https://open-vsx.org/extension/jiwoomap/treering)

In Grok Build, `treering init` has already installed it.

> [!IMPORTANT]
> **Seal the log yourself.** Until you do, the log is only hash-chained and the agent could rewrite it. Open a terminal **yourself** (not through the agent) and run `treering seal`; then `treering verify` should print `seals    intact` and the sidebar shows `sealed`. Never ask the agent to do this: if it held the key, the seal would prove nothing. [Details](https://jiwoomap.github.io/treering/record/#sealing-is-a-persons-job)

## What you get

- **A record the agent cannot quietly change**: hash-chained rings, sealed with your own passphrase.
- **What it said against what it did**: which commands ran, in what order, and whether they succeeded.
- **Where the money leaks**: repeated reads, failure loops and large outputs, with cost per request and model.
- **Friction and skill versions**: phase bars, friction tags, and before/after for edits to `CLAUDE.md` and skills.
- **New: suggestions that save tokens**: fixes for your skills and a check hook for your tests, each with what it costs you today. They come to you; nothing changes until you accept one. [See below](#suggestions).
- **Risky calls flagged**: `.env` reads, `curl | bash`, force-pushes. Log-only by default, `--enforce` to block.

It is an audit tool, not a sandbox: it makes problems visible, not impossible ([where it stops](https://jiwoomap.github.io/treering/record/)).

<p>
<img src="https://raw.githubusercontent.com/jiwoomap/treering/main/docs/media/graph.gif" alt="TreeRing sidebar graph filling in as an agent works: newest request on top, cost chips, a subagent branch whose external curl|bash is flagged and marked as 220 KB of waste, then hover cards explaining each" width="340">
<img src="https://raw.githubusercontent.com/jiwoomap/treering/main/docs/media/insights-sidebar.gif" alt="TreeRing sidebar Insights view filling in with per-request phase breakdown bars (read, edit, run, fail), friction diagnosis badges (heavy search, rework, failure loop, switched after friction, no verification), and hover cards with actionable hints" width="340">
</p>

## Suggestions

TreeRing reads the log and suggests changes that would have saved tokens. It only suggests: nothing is written until you accept, and a file you wrote is never overwritten.

- **Fix a skill.** Every run of a skill (`/release`, say) is checked for calls it keeps repeating: the same file read three times, the same test rerun after it failed. You get the cost of each (calls, tokens, dollars) and a few lines for the skill's "Avoid repeats" section, as a diff.
- **Run checks once, at the end.** When the agent keeps running your tests and linters itself and reading every result, TreeRing suggests letting your machine do it instead. For example, in this repo:

    ```
    Run checks once at Stop: the agent ran them 24 times itself
    24 runs in 3 sessions · ~16.0k tokens of output; silent on pass, short on failure
    ```

    Accepting it writes `.claude/hooks/treering-checks.sh`, a Stop hook that runs `ruff` and `pytest` once when the agent finishes. If they pass, the agent hears nothing (0 tokens). If one fails, it gets only the failing command and its last 20 lines, so it can fix it. Accepting also turns it on in the project's `.claude/settings.local.json`, your own settings file that is not committed (what is in it stays; it is backed up first). You also get a `CLAUDE.md` rule ("don't run these yourself") to paste yourself.
- **Waits and rechecks in a script.** Each "is CI done yet?" look and each "check it again" costs a whole model turn, which reads the whole conversation again. When the agent keeps polling the same command, or you keep asking for the same check, TreeRing shows what the repeats cost and drafts a skill with a script that does the repeating, so the agent calls it once and reads only the result.
- **New skills.** A sequence of shell commands you keep repeating in the same order becomes a `SKILL.md` draft.
- **Rules from what you keep typing.** An instruction you write again in new sessions ("answer in Korean", "use pnpm, not npm") becomes a file in `.claude/rules/` (or a `CLAUDE.md` line); steps you keep explaining become a skill.

**What happens, and what you get.** Some examples:

| When this happens | You see | Diff shows | Apply does |
|---|---|---|---|
| Your `/release` skill reads `CHANGELOG.md` three times in a run, and does it again in the next run | **Fix skill 'release': 1 costly repeat, ~$0.22 spent on them** | Lines added to the skill's `SKILL.md`, under "Avoid repeats": read `CHANGELOG.md` once and reuse it | Adds those lines (if you edited the skill yourself, you get a diff to apply instead) |
| The agent runs `pytest` two or more times itself in each of 3 sessions in a project | **Run checks once at Stop: the agent ran them 24 times itself** | A Stop hook script that runs your checks once when the agent finishes, the settings entry that turns it on, and a `CLAUDE.md` rule | Writes the script and turns it on in `.claude/settings.local.json` (only yours, not committed; what's there stays, backed up first). The `CLAUDE.md` rule you add yourself |
| The agent runs `gh pr checks 12` five times while CI runs | **Wait in one call: `gh pr checks <n>` was checked 5 times (4 extra turns, ~$0.48)** | A `wait-gh-pr-checks` skill and its `poll.sh` | Writes both; the agent runs the script once and it waits |
| You ask "check the status again" in 6 requests and the agent writes the same `kubectl` and `aws` commands each time | **Save a check you keep asking for: run 6 times in one session, ~$2.25** | A `check-kubectl-aws` skill and its `check.sh` | Writes both; "check again" becomes one script call |
| You type the same commands in the same order (`uv run pytest`, `ruff check`, `git commit`) in 3 sessions | **New skill 'pytest-ruff-git-commit': 3 steps seen in 3 sessions** | A new `SKILL.md` with those steps | Writes the skill |
| You start 3 sessions with "answer in Korean" | **Make it a rule: you wrote "answer in Korean" in 3 sessions** | A new `.claude/rules/` file with that line, and the `CLAUDE.md` line if you prefer it there | Writes the rules file (`CLAUDE.md` you edit yourself) |

*What's a hook?* A command your agent runs on its own at a set moment. The check hook runs at Stop, each time the agent finishes an answer: it runs your tests and linters once, says nothing if they pass, and hands the agent only the failure if one fails, so it fixes it right away. You no longer ask for the tests, and the agent no longer pays to run them over and over.

A suggestion shows up when the editor starts and each time the agent finishes. Apply always asks first; Dismiss hides it for good.

![A suggestion arrives in the sidebar with a notification; Diff shows the skill now and as suggested; Apply asks first; the skill gains its Avoid repeats lines](https://raw.githubusercontent.com/jiwoomap/treering/main/docs/media/suggestions-sidebar.gif)

**Where they show up, at no token cost.** None of this goes into the agent's context.

| Where | How |
|---|---|
| VS Code and Grok Build sidebar | A notification and a badge when a session ends; each suggestion has **Diff**, **Apply** (asks first) and **Dismiss** |
| Claude Code in a terminal | One line under the agent's answer, shown to you and not to the agent; a count at the end of your status line |
| macOS notification | Only if you turn it on: `treering init --os-notify` |
| Any shell | `treering suggest`, then `--show <id>`, `--apply <id>` or `--dismiss <id>` |

Don't want them? The bell in the Suggestions title bar, or `treering suggest --off`, turns them all off; `--on` brings them back.

<img src="https://raw.githubusercontent.com/jiwoomap/treering/main/docs/media/terminal-notice.png" alt="Claude Code in a terminal: a TreeRing line under the answer, the suggestion count in the status line, and a macOS notification" width="600">

![treering suggest: a fix for the release skill with the cost of each repeat, the diff, git apply, and the check hook that remains](https://raw.githubusercontent.com/jiwoomap/treering/main/docs/media/suggest.gif)

How each kind is found, the thresholds and the cost estimate: [Suggestions](https://jiwoomap.github.io/treering/suggest/).

## Documentation

**[jiwoomap.github.io/treering](https://jiwoomap.github.io/treering/)**: [Get started](https://jiwoomap.github.io/treering/start/) · [What you can look at](https://jiwoomap.github.io/treering/views/) · [The record and its limits](https://jiwoomap.github.io/treering/record/) · [Suggestions](https://jiwoomap.github.io/treering/suggest/) · [How it works](https://jiwoomap.github.io/treering/design/) · [FAQ](https://jiwoomap.github.io/treering/faq/) · [한국어](https://jiwoomap.github.io/treering/ko/)

Early prototype (v0.5.0). [Apache-2.0](LICENSE). To cite it, use [`CITATION.cff`](CITATION.cff).
