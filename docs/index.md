---
title: TreeRing — see what your coding agent actually did
description: TreeRing records every tool call and request your coding agent makes in a tamper-evident log and reads it back as a summary, a git-style graph and a sidebar, with waste and cost per request. For Claude Code, Codex, Grok Build and opencode.
hide:
  - navigation
  - toc
---

<script>document.body.classList.add("tr-home")</script>

<div class="tr-hero" markdown>
<div markdown>

<div class="tr-hero__brand"><img src="assets/logo.svg" alt="TreeRing logo"> TreeRing</div>

# Reverse-engineer <em>your agent</em>

<p class="tr-hero__lead">You know what you asked your coding agent to do. Do you know what it did? TreeRing records every tool call and request in a tamper-evident log and reads it back to you: what it read, changed and ran, what tripped a rule, what was wasted, and what it cost.</p>

<div class="tr-hero__actions" markdown>
[Get started](start.md){ .md-button .md-button--primary }
[View on GitHub](https://github.com/jiwoomap/treering){ .md-button }
[Sidebar on Open VSX](https://open-vsx.org/extension/jiwoomap/treering){ .md-button }
</div>

<pre class="tr-hero__install"><code>uv tool install treering &amp;&amp; treering init</code></pre>

Works with **Claude Code**, **Codex**, **Grok Build** and **opencode** on macOS, Linux and Windows. The sidebar extension is on [Open VSX](https://open-vsx.org/extension/jiwoomap/treering) and the [VS Code Marketplace](https://marketplace.visualstudio.com/items?itemName=jiwoomap.treering).

</div>
<div class="tr-hero__shot"><img src="media/graph.gif" alt="newest request on top, cost chips, a subagent branch whose external curl|bash is flagged and marked as 220 KB of waste, then hover cards explaining each"></div>
</div>

## What it gives you, and where it stops

<div class="tr-note" markdown>
TreeRing is an audit tool, not a sandbox. It makes tampering, false reports and waste **visible**; it does not make them impossible.
</div>

<div class="grid cards" markdown>

-   :material-lock-check:{ .lg .middle } **A record the agent cannot quietly change**

    ---

    Every call becomes a ring in a hash chain. Seal the log with your own passphrase and each ring is signed with a key that is destroyed right afterwards; `treering protect` stops the file being deleted.

    *Stops at:* sealing and protection are off until you turn them on, and the agent runs under your account.

-   :material-scale-balance:{ .lg .middle } **What it said against what it did**

    ---

    "I ran the tests and they pass" becomes checkable: the record shows whether the command ran, in what order, and whether it succeeded, next to the request that caused it.

    *Stops at:* TreeRing does not judge the agent's replies. You do the comparing, and "succeeded" means the exit status.

-   :material-cash-remove:{ .lg .middle } **Where the money leaks**

    ---

    Per request: repeated reads and commands, failure loops, large outputs, a context re-read on every turn, with a dollar figure beside it.

    *Stops at:* the figure is exact for opencode, and for Codex and Claude Code sessions whose total they report; elsewhere it is an estimate. It reports the leak, it does not stop the spending.

</div>

## Three ways to read the record

<div class="tr-split" markdown>
<div markdown>

### In the terminal

```
$ treering summary
3. "refactor the auth module"  (6 min, 3 calls, $6.40)
   waste    every turn re-reads 640k tokens of context

1. "fix the login bug"  (7 min, 8 calls, $0.82)
   read     5 files: src/auth.py, …   ↯ src/auth.py ×4
   ran      pytest -q ×2 (failed, ok)
   ran      npm ls --all   ↯ 180 KB output
   flagged  dotenv (would ask): .env
```

`treering report` for the week, `treering summary` per request, `treering graph` as a git-style tree, `treering insights` for phase bars and friction diagnosis.

</div>
<div class="tr-shot"><img src="media/ui.png" alt="treering ui: live Graph, Summary, Flagged, Live and Insights tabs with subagent branches, cost chips, model switches and a row inspector"></div>
</div>

<div class="tr-split" markdown>
<div class="tr-shot tr-shot--narrow"><img src="media/insights-sidebar.gif" alt="TreeRing Grok Build sidebar Insights view: per-request phase breakdown bars, friction diagnosis badges and hover cards with hints"></div>
<div markdown>

### Insights & skill version tracking

See *why* a request stalled — and whether editing a skill or harness actually lowered cost and friction:

- **Harness & skill versioning (`v1`, `v2`, …)**: automatic content-hash revisions for `CLAUDE.md`, `AGENTS.md`, `.cursor/rules/*.mdc`, `*/SKILL.md`, and MCP configs, with **`↻ skill v1→v2`** mid-session update badges, cost/request deltas (`↓62%`), and **clickable file links**
- **Phase breakdown bars** per request (`read`, `edit`, `run`, `fail`, `other`)
- **Friction tags** (`heavy search`, `rework`, `quick follow-up`, `no verification`, `failure loop`, `switched after friction`) with actionable hints

Run `treering insights`, press `5` in `treering ui`, or open **Insights** in the Grok Build sidebar.

<div class="tr-shot"><img src="media/insights.png" alt="treering ui Insights tab: per-request stacked phase bars, friction tags and Inspector hints"></div>

</div>
</div>

<div class="grid cards" markdown>

-   :material-file-tree: **Graph**

    ---

    Each session as a tree, newest request on top. Flagged calls in yellow, blocked in red, wasteful calls marked `↯`, a side branch per subagent.

-   :material-chart-bar-stacked: **Insights**

    ---

    Per-request phase breakdown bars (`read` / `edit` / `run` / `fail`) and deterministic friction tags (`heavy search`, `rework`, `failure loop`, `quick follow-up`) with hints.

-   :material-dock-left: **Sidebar for Grok Build and VS Code**

    ---

    Five live views (`Graph`, `Insights`, `Files`, `Flagged`, `Live`) in the activity bar. Install **TreeRing** from [Open VSX](https://open-vsx.org/extension/jiwoomap/treering) or the [VS Code Marketplace](https://marketplace.visualstudio.com/items?itemName=jiwoomap.treering), or let `treering init` put it into Grok Build for you.

-   :material-monitor-dashboard: **Live dashboard**

    ---

    `treering ui` in a second terminal: the same five views (`1`-`5`) with foldable sessions, subagent branches and a live inspector pane.

</div>

[See every view :material-arrow-right:](views.md){ .md-button }

## Start in a minute

```sh
uv tool install treering
treering init          # attaches to the agents it finds; logs only, blocks nothing
treering report        # after a few sessions
```

For the sidebar, one click:

[Install in Grok Build](https://jiwoomap.github.io/treering/install/cursor.html){ .md-button .md-button--primary }
[Install in VS Code](https://jiwoomap.github.io/treering/install/vscode.html){ .md-button .md-button--primary }
[Install from Open VSX](https://open-vsx.org/extension/jiwoomap/treering){ .md-button }

Or search "TreeRing" in your editor's Extensions view, or run `code --install-extension jiwoomap.treering`.

Then, in a terminal **you** opened, turn on the two protections only a person may turn on:

```sh
treering seal          # asks for a passphrase; nothing secret is printed
treering protect       # the log can grow but not be deleted or rewritten
```

[Get started :material-arrow-right:](start.md){ .md-button .md-button--primary }
[What is recorded, and the limits :material-arrow-right:](record.md){ .md-button }

## Why "TreeRing"

A tree does not grow in order to keep records. Growing *is* the record: each ring freezes the conditions of that year, it cannot be erased without destroying the tree, and it is read later by someone other than the tree. That is what an agent's history should be.

The project began as a least-knowledge runtime that keeps untrusted data away from the module that decides what to do. That design is still here and documented under [Background](concepts.md); the hook, the record and the views above are the part you can attach to an agent today.

Early prototype, Apache-2.0. Current release on [PyPI](https://pypi.org/project/treering/).
