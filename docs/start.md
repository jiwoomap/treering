---
title: Get started
description: Install TreeRing and attach it to Claude Code, Codex, Grok Build and opencode in one command, then turn on sealing and protection yourself.
---

# Get started

TreeRing runs on macOS, Linux and Windows. On Windows, attach with `treering init` (the hook line it writes runs in PowerShell and Git Bash alike); the marketplace plugins run a shell script (`treering-hook.sh`), which needs Git Bash on the PATH.

## 1. Install and attach

```sh
uv tool install treering
treering init
```

Or install the [sidebar extension](https://marketplace.visualstudio.com/items?itemName=jiwoomap.treering) and press **Set Up** when it asks: it runs both commands for you, and installs `uv` first if you do not have it.

`treering init` finds the agents on this machine and attaches to each. It only records: nothing is blocked unless you ask for it. It also reads the sessions the agents already kept (the last 30 days) so that `treering suggest` has habits to find on day one; they stay in a file of their own, apart from the log.

=== "Claude Code"

    Hooks are written to `~/.claude/settings.json`. Restart Claude Code.

    Or install it as a plugin from inside Claude Code:

    ```
    /plugin marketplace add jiwoomap/treering
    /plugin install treering@jiwoomap-treering
    ```

    Attaching both ways is harmless: an event that arrives twice is recorded once.

=== "Codex"

    Hooks are written to `~/.codex/hooks.json` (or `$CODEX_HOME`). Codex does not run a new hook until you trust it, and `codex exec` skips an untrusted one without saying so:

    1. Open Codex and type `/hooks`, or open **Settings > Hooks** in the desktop app.
    2. Trust the TreeRing hooks. Codex asks again whenever their command changes, such as after `treering init --enforce`.

=== "Grok Build"

    Hooks are written to `~/.cursor/hooks.json`, and the TreeRing sidebar extension is installed for you. No marketplace and no Node are needed.

    1. Open the Command Palette and run **Developer: Reload Window**.
    2. Click the ring icon in the activity bar on the left. If it is not there, it is folded under the `…` at the end of the bar.
    3. Ask Grok Build's agent to do something. Rows appear as it works.

    If `init` prints `sidebar   skipped`, install Grok Build's shell command from the Command Palette (search for "Shell Command") and run `treering init` again.

=== "opencode"

    A plugin is written to `~/.config/opencode/plugins/treering.ts`. Restart opencode.

Useful options:

| Command | What it does |
|---|---|
| `treering init --agent grok-build` | attach to one agent only |
| `treering init --scope project` | this repository only |
| `treering init --enforce` | let the rules deny and ask instead of only logging |
| `treering init --no-sidebar` | skip the Grok Build sidebar |
| `treering init --no-history` | do not read the agents' earlier sessions |
| `treering init --remove` | detach again, and uninstall the sidebar |
| `treering sidebar` | install the sidebar into VS Code as well (and `--remove` to take it out) |

### Sidebar from a marketplace

[Install in Grok Build](https://jiwoomap.github.io/treering/install/cursor.html){ .md-button .md-button--primary }
[Install in VS Code](https://jiwoomap.github.io/treering/install/vscode.html){ .md-button .md-button--primary }
[Install from Open VSX](https://open-vsx.org/extension/jiwoomap/treering){ .md-button }

One click opens the store page with an **Install** button. Or search "TreeRing" in the Extensions view of Grok Build, VS Code, VSCodium or any editor that uses either registry, or run:

```sh
code --install-extension jiwoomap.treering
```

A marketplace install updates itself. It reads the log through the `treering` CLI, so keep the CLI installed (step 1).

## 2. Look at what it recorded

```sh
treering report      # the week: outside reads, flagged calls, hosts, spend, waste
treering summary     # per request: read, edited, ran, flagged, wasted, cost
treering graph       # each session as a git-style tree
treering insights    # per request: phase breakdown bars and friction diagnosis
treering suggest     # fixes for your skills' costly repeats, a check hook, new skills
treering history     # read the agents' earlier sessions again (init does it once)
treering ui          # live dashboard in the terminal (1-5 views)
```

More on each in [What you can look at](views.md).

## 3. Turn on the protections, yourself

Two steps are for a person only. Run them in a terminal window **you** opened, not through the agent.

```sh
treering seal        # asks for a passphrase, typed hidden; prints no key
treering protect     # the log can grow but not be deleted, renamed or rewritten
```

- A seal is only worth something if the agent never held the key, so `treering init` never creates or prints one, and both commands refuse to run from a script.
- If an agent tries to run them through its shell, the hook denies the call and tells it to ask you.
- To check the record later, run `treering verify` yourself. It asks for the passphrase.

Details and limits are in [The record and its limits](record.md).

## Where the log lives

`~/.treering/rings.jsonl`, wherever you run the command from. Set `TREERING_LOG` to an absolute path to move it.
