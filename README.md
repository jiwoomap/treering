# TreeRing — least-knowledge security layer for LLM agents

[![CI](https://github.com/jiwoomap/treering/actions/workflows/ci.yml/badge.svg)](https://github.com/jiwoomap/treering/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)
[![PyPI](https://img.shields.io/pypi/v/treering.svg)](https://pypi.org/project/treering/)
[![Open VSX](https://img.shields.io/open-vsx/v/jiwoomap/treering?label=Open%20VSX&logo=vscodium&color=A60EE5)](https://open-vsx.org/extension/jiwoomap/treering)
[![Open VSX downloads](https://img.shields.io/open-vsx/dt/jiwoomap/treering?label=downloads&logo=vscodium&color=A60EE5)](https://open-vsx.org/extension/jiwoomap/treering)
[![VS Code Marketplace](https://vsmarketplacebadges.dev/version-short/jiwoomap.treering.svg?label=VS%20Code%20Marketplace&color=007ACC)](https://marketplace.visualstudio.com/items?itemName=jiwoomap.treering)

**TreeRing** records what your coding agent actually did. Attach it to **Claude Code**, **opencode** or **Grok Build** and every request and tool call becomes a ring in a tamper-evident log on your machine, which you read back as a report, a graph, a terminal dashboard or an editor sidebar.

![treering ui: live Graph, Summary, Flagged, Live and Insights tabs with subagent branches, phase bar charts, friction diagnosis and a row inspector](https://raw.githubusercontent.com/jiwoomap/treering/main/docs/media/ui.gif)

## Get started

```sh
uv tool install treering
treering init              # log only, nothing is blocked; `treering init --remove` detaches it
treering report            # after a few sessions
```

Works on macOS, Linux and Windows.

Restart your agent (in Grok Build: **Developer: Reload Window**), use it as usual, then run `treering report`, `treering graph` or `treering ui`. Options for each agent: [Get started](https://jiwoomap.github.io/treering/start/).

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
- **New: fixes for the skills you have**: `treering suggest` finds the calls your skills keep repeating (the same file read again, the same test rerun after it failed), says what they cost, and hands you the fix as a diff to `git apply`. It also suggests a Stop hook when the agent keeps running tests itself. In the sidebar they show up on their own when a session ends, with Diff, Apply and Dismiss buttons; in a terminal Claude Code you get one line under the answer and a count in the status line; nothing changes until you press Apply, and none of it costs tokens.
- **Risky calls flagged**: `.env` reads, `curl | bash`, force-pushes. Log-only by default, `--enforce` to block.

It is an audit tool, not a sandbox: it makes problems visible, not impossible ([where it stops](https://jiwoomap.github.io/treering/record/)).

![treering suggest: a fix for the release skill with the cost of each repeat, the diff, git apply, and the check hook that remains](https://raw.githubusercontent.com/jiwoomap/treering/main/docs/media/suggest.gif)

<p>
<img src="https://raw.githubusercontent.com/jiwoomap/treering/main/docs/media/graph.gif" alt="TreeRing sidebar graph filling in as an agent works: newest request on top, cost chips, a subagent branch whose external curl|bash is flagged and marked as 220 KB of waste, then hover cards explaining each" width="340">
<img src="https://raw.githubusercontent.com/jiwoomap/treering/main/docs/media/insights-sidebar.gif" alt="TreeRing sidebar Insights view filling in with per-request phase breakdown bars (read, edit, run, fail), friction diagnosis badges (heavy search, rework, failure loop, switched after friction, no verification), and hover cards with actionable hints" width="340">
</p>

## Documentation

**[jiwoomap.github.io/treering](https://jiwoomap.github.io/treering/)**: [Get started](https://jiwoomap.github.io/treering/start/) · [What you can look at](https://jiwoomap.github.io/treering/views/) · [The record and its limits](https://jiwoomap.github.io/treering/record/) · [Suggestions](https://jiwoomap.github.io/treering/suggest/) · [How it works](https://jiwoomap.github.io/treering/design/) · [FAQ](https://jiwoomap.github.io/treering/faq/) · [한국어](https://jiwoomap.github.io/treering/ko/)

Early prototype (v0.2.0). [Apache-2.0](LICENSE). To cite it, use [`CITATION.cff`](CITATION.cff).
