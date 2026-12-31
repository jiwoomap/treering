# Changelog

The extension is versioned together with the `treering` package.

## 0.6.1

- **`treering ui` is full screen on Windows with Python 3.15.** `windows-curses` has no build for 3.15, so it showed the plain live feed there. TreeRing now draws the dashboard on the Windows console itself where curses is missing, with the same colors, keys and mouse. **Set Up** no longer needs an older Python.

## 0.6.0

- **Set up from the sidebar.** The extension only shows the log; the `treering` program records it. When the program or its hook is missing, the extension now says so and offers **Set Up**: one press installs `treering` (and `uv` if needed) and attaches it to your agents. Before, the views only said "No sessions yet".
- `treering init` works on Windows when started by its full path, before its folder is on the PATH.
- On Windows with Python 3.15, installing `treering` gave version 0.1.1, because `windows-curses` has no build for 3.15. It is now left out there, and `treering ui` shows the plain live feed.

## 0.5.2

- **The hook stays fast as the log grows.** Each call used to read the whole log; it now reads only the end of it, and takes the same time at 300,000 rings as at 1,000. The log's format, its hash chain and its seals are unchanged. A line damaged or removed in the middle of the log no longer stops recording; `treering verify` still reports it.
- **The suggestion line under Claude Code's answer no longer gets lost in a big log.** `treering notice` read and analysed everything and could run past its 10-second limit. It now reads only the last 30 days, at most the latest 50,000 rings, and does not repeat work. `treering suggest` and the sidebar still look at every ring of the 30 days, and are faster too.

## 0.5.1

- **A damaged log no longer stops the hook.** A last line cut short by an interrupted write is marked and skipped, and recording goes on; `treering verify` reports it. A sealed log also recovers when the hook was stopped between writing a ring and its key. With `--enforce`, a deny or ask now stands even when the log cannot be written.
- **`--deny` and `--ask` see the whole command**, not only its first 200 characters.
- **Suggestions refresh when Claude Code stops.** Its hooks now record the end of a turn, as the other agents' do. Run `treering init` again to add the new hook; the plugin has it already.
- Claude Code cost estimates include subagents, whose usage is in transcripts of their own.
- `treering init` keeps a `settings.json` that is a symbolic link a link.
- The default rules also stop `rm -rf "$HOME"/` and `rm -rf build /`. `treering verify` says when there is no log at the path you gave. Rings with a cleaned-up summary show their own hash, and accepting a check skill names `check.sh`.

## 0.5.0

- **Codex sessions.** `treering init` now attaches to OpenAI Codex, CLI and desktop app, through `~/.codex/hooks.json`. Prompts, commands with their results, patches (listed by file) and subagents land in the same log. Codex does not run a new hook until you trust it: type `/hooks` in Codex, or open **Settings > Hooks** in the desktop app.
- **Codex costs from your own account.** The session total is the dollar amount your Codex account reports for the conversation, asked through Codex's own sign-in. This goes over the network and sends only the conversation's id; `treering codex-usage --off` stops it. Where the account has no amount, the cost is estimated (`~`) from tokens at OpenAI's prices, with the higher rates for long input and Fast mode.
- With `--enforce`, a rule that asks denies the call in Codex, because Codex runs a call its hook only asks about. The rules also cover Codex's sign-in file, hooks and config.
- opencode: an `apply_patch` call is listed by the files it changes.

## 0.4.0

- **Scripts for checks you keep asking for.** When you ask "check it again" in three or more requests of a session and the agent runs the same commands each time, `treering suggest` drafts a check skill with a `check.sh` that runs them in one call. When an agent looks at the same thing again and again while it waits (`gh pr checks`, a health URL, a log), it drafts a wait skill with a `poll.sh` that does the looking and prints only the end. Long commands are stored cut to 200 characters; for those the script starts as a stub the agent fills in once.
- **Rules and skills from instructions you keep typing.** An instruction you write in three or more sessions ("answer in Korean", "use pnpm, not npm") becomes a rule file in `.claude/rules/`; one that lists steps becomes a skill. `CLAUDE.md` is only shown as a diff, never written, and what is already written down there is not suggested.
- "Commit and push" and "explain it simply" are recognized in any wording, English or Korean. Commit and push only ever becomes a skill to call, never a rule, so nothing is pushed without being asked.
- **Only what you wrote counts.** The hook now records who a prompt came from (`prompt_from`), so notes from another agent and harness notifications are not taken for your requests. Older prompts are looked up in Claude Code's transcripts.
- The Suggestions view has cards for the new kinds: `check`, `wait` and `rule`.

## 0.3.1

- **Claude Code session costs match Claude Code.** The session total is read from the latest complete `cost-state` in the local transcript, background models included. Each request shows its estimated share of that total, marked `~`, and spend before the first recorded request stays in the session total and is shown separately (`cost.unassigned_usd` in JSON).
- **Grok Build uses only that day's billed rate.** A model's billed rate from another day is no longer borrowed, and a billing line counts once, for the closest model name. When the day's rate is missing, the hover says whether the list price (models.dev) or an assumed rate was used.
- opencode: spending before the first recorded request is now called out in the session total instead of going unexplained.
- Hover a cost chip for how it was worked out. The visible sidebar and `treering ui` recheck costs every minute even when the ring log has not changed.

## 0.3.0

- **Suggestions from day one.** `treering init` (and `treering history`) reads the agents' own earlier sessions (Claude Code transcripts, opencode's database, Grok Build agent transcripts) from the last 30 days, so the Suggestions view has something to find on a new install. The imported sessions sit next to the ring log, are used only for suggestions, and never enter reports, summaries or `verify`. No model call, no network.
- **Check hooks work on any machine.** A suggested check hook runs the project's own runner (`uv run`, `npx`, `make` targets) instead of a path from one machine, and skips checks a pre-commit hook already runs.
- No skill is suggested for a run of everyday git commands (`git add`, `git commit`, `git push`, ...) alone, and a skill draft names only the placeholders its steps have.
- **Apply on a check hook turns it on.** It writes the hook script and adds it to the project's `.claude/settings.local.json` (your own settings, not committed): what is in the file stays, the entry is added once, the file is backed up first, and a file that is not valid JSON is left alone with nothing written. `CLAUDE.md` and `.claude/settings.json` are still only shown.
- Suggestions docs: three examples of what happens, the card you see, what Diff shows and what Apply does, and what a hook is.

## 0.2.1

- The Marketplace and Open VSX pages now describe the Suggestions view, with its animation. No code changes.

## 0.2.0

- **New Suggestions view in the sidebar, and it comes to you.** When the editor starts and every time an agent stops, the sidebar looks for suggestions in the background and shows anything new: a notification (with Show and Dismiss), a `new` mark on the card and a badge on the view. Nobody has to run a command. It all runs in the editor, so nothing reaches the agent's context and it costs no tokens.
- Each suggestion has **Diff** (the editor's diff view: the file as it is against the suggestion; for a hook also the settings and `CLAUDE.md` snippets), **Apply** and **Dismiss**. Apply always asks first in a dialog that says what will be written; nothing changes unless you confirm. A fix only adds its lines to the skill's "Avoid repeats" section and refuses if the skill changed since the suggestion was made.
- **Claude Code in a terminal gets them too.** `treering init` adds a Stop hook (`treering notice`) that shows one line under the agent's answer when there is a new suggestion, each one once. It is a `systemMessage`: Claude Code shows it to you and does not give it to the model, so it costs no tokens. The status line gains `💡 2 TreeRing suggestions` while any are open; a status line you already had keeps running first, and `init --remove` puts it back. `init --os-notify` adds a macOS (or `notify-send`) notification; it is off by default. `--no-notice` and `--no-statusline` skip either one.
- **Grok Build reads now count what they cost.** Grok Build hands the hook a short note instead of the text a read returned, so a repeated read of a 10 KB file looked like ~112 tokens. The hook now measures the file (or the lines read) when the read happens; older Grok Build reads are measured on the file as it is now.
- A skill fix needs the repeat in 2 runs of the skill, in one chat or several (it used to need 2 separate sessions). A fix to a project's skill is applied from that project's folder even when the agent did not say which folder it worked in (Grok Build).
- After Apply the card goes away at once. A suggestion notification nobody had clicked yet kept the view from refreshing, so an applied card stayed until the next stop; the status line count drops at once too.
- **An on/off switch for suggestions.** The bell in the Suggestions title bar turns them off: no notification, badge, cards, terminal notice or status line count. `treering suggest --off` / `--on` do the same from a shell; the sidebar and the terminal share the switch.
- CLI: `treering suggest --apply <id>` applies a fix as shown (what the sidebar's Apply does), and `--dismiss <id>` hides a suggestion in the CLI and the sidebar alike (kept next to the log in `rings.jsonl.suggest.json`).
- **Windows.** `treering init` writes hook lines that PowerShell and Git Bash read the same way (exec form or PowerShell's call operator when a path needs quoting), the hook and the sidebar read and write UTF-8, the sidebar finds `treering.exe` and the VS Code / Cursor command-line tools in their Windows folders, and CI runs the tests and the installed hook lines on Windows.
- This is a minor release (0.2.0), not a patch: `treering suggest` and the Suggestions view below are new features. 0.1.3 was never published; its notes are folded in here.
- **New: `treering suggest` fixes the skills you already have.** It looks at every run of a skill (a request that named `/skill`, called the Skill tool or read its `SKILL.md`) and points out the calls those runs kept repeating: the same file read again, the same command run again, and a command rerun after it failed (with its first real error line). Each repeat comes with its cost: extra calls, tokens (from returned bytes) and an estimate in dollars at the model's input price. The fix is a few lines for the skill's "Avoid repeats" section, shown as a diff that `git apply` takes as is. A skill you wrote or edited is never overwritten; `--accept` only rewrites a skill TreeRing wrote and nobody touched since. A repeat is pointed out once: after its line is in the skill, it is not suggested again.
- **Check hook suggestion.** When the agent keeps running the same tests or linters itself in a project (twice or more in a session, in 3 sessions), `suggest` drafts a Stop hook that runs them once when the agent stops, prints nothing when they pass, and prints only the failing command and its last 20 lines when one fails. It skips the run when nothing changed since its last one. `--accept` writes `.claude/hooks/treering-checks.sh`; the `settings.json` snippet and a `CLAUDE.md` rule ("do not run them yourself") are shown, never written. Formatters and `--fix` runs are not treated as checks.
- **New skills from repeated commands.** A shell command sequence run in the same order in 3 or more sessions becomes a `SKILL.md` draft, with the sessions, runs and prompts it came from. Skills `suggest` wrote are recognized later: unchanged ones are not suggested again, and a habit that changed comes back as an update of the same file (`v1 -> v2` in `insights`). Sequences made only of tests and linters are left to the check hook.
- `treering suggest --show <id>` prints the diff (coloured on a terminal, plain when piped) or the draft; `--json` for scripts. Design, thresholds and cost estimate: [Suggestions](https://jiwoomap.github.io/treering/suggest/).

## 0.1.2

- **Session times show the date when it isn't today.** Sessions from another day read `12/9 14:02–14:20`, and a session that runs past midnight shows both dates (`12/9 23:40–12/10 00:20`), so yesterday's late sessions no longer look like today's. Today's sessions still show only the time.
- Applies to the Graph, Insights and Files headers, the model-run hover, `treering ui`, and the `summary`, `graph` and `insights` CLI output.

## 0.1.1

- **Files now shows Claude Code sessions.** Claude Code often reads and edits through Bash (`cat`, `sed -n`, `sed -i`, `>`, `tee`) instead of the Read and Edit tools, so those sessions showed "no files". Files plainly named in shell commands are now counted and marked with a grey `sh` pill; the hover says they are a best guess.
- Files changed inside a script (a heredoc Python script, `git apply`) still can't be seen from the command. A session with no files but with shell commands now says so instead of a bare "no files".
- Shell commands the hook stored cut at 200 characters drop their last, possibly cut word, and paths containing shell variables (`$r`) are skipped, so half paths no longer show up.
- Files outside the project folder (temp scripts, tool output) are folded into a collapsed "outside the project" group at the bottom of each session. `treering ui` marks them the same way, and `summary --json` adds `shell`, `outside` per file and `shell_calls` per session.

## 0.1.0

- **Files view redrawn for readability.** Read and edit counts are soft pastel pills (blue for reads, green for edits), and the models line under each file uses one pastel colour per model with a dot, so the small text is easy to tell apart at a glance. Colours switch to deeper tones in light themes.
- Each file sits in its own faint card with a thin border, and sessions are split by a light divider, so rows are easy to tell apart.
- The session header lists the models used in their colours; hover it to see which model ran which requests and when.
- Graph: the model line under a session title uses the same per-model colours.
- Versioning moves to 0.1.x now that the sidebar's views have changed shape; 0.0.x releases stay as they were.

## 0.0.26

- **New Files view** replaces Summary in the sidebar. For each session it lists the files the agent read and edited, most read first, counted across all requests, so a file read again in five different requests now stands out. Only real file reads count (Grep and Glob are left out), and reading one file in parts counts as reads of that one file. Click a file to open it.
- Files rows show the file name with its counts (`read 7 (5 req) · edit 2`) and keep the full path in the hover, so rows no longer run off the right edge of the sidebar.
- When a session used more than one model, each file in the Files view gets a small line under it with the models that touched it (`└ gemini-4-neon 8 · grok-4.7 3`), and the Graph view shows which model ran which requests and when (`gemini-4-neon #1–3 · 14:02–14:20`), instead of only "2 models".
- `treering ui`: tab 2 is now Files, with the same per-file model line. `treering summary` in the terminal is unchanged; `--json` adds `files` and `model_runs` per session.
- Docs: Grok Build does not pass the read range to the hook, so reading one file at two ranges counts as the same call there; the waste docs now say so.

## 0.0.25

- Rename marketplace listing to "TreeRing: AI Agent Cost Monitor" so it shows up in searches for agent monitoring and cost tracking.

## 0.0.24

- Record and display reasoning effort per request (`effort` / `reasoning_effort` / `variant`) in Insights sidebar next to the phase bar, in hover tooltips, and in `treering insights` CLI output.

## 0.0.23

- Insights: show the model used on every request (aligned next to the phase breakdown bar in the sidebar, in the hover tooltip, and in `treering insights` CLI output), not only on model-switch requests.

## 0.0.22

- Fix sidebar Insights showing "No sessions yet." when `treering insights --json` output exceeds Node.js's 1 MB `execFile` buffer limit (raised to 32 MB).

## 0.0.21

- Claude Code: unwrap `<wake>`, `<relay>`, and `<task-notification>` prompt envelopes, preserve non-ASCII tool summaries (no `\uXXXX` escapes), and read exact model and cost from Claude Code transcripts.

## 0.0.20

- Shorter marketplace name: "TreeRing: What Did Your Agent Do?".

## 0.0.19

- Marketplace listing: the name now reads "TreeRing: Reverse-Engineer Your AI Coding Agent", with a clearer description, the AI category and more search keywords, so the extension shows up when people search for what it does.

## 0.0.18

- The marketplace page now says plainly that sealing is off until you run `treering seal` yourself, in your own terminal and never through the agent, and how to check it (`treering verify`, the `sealed` chip).

## 0.0.17

- Windows support: proper Windows hook command quoting, `.exe` hook detection for reinstall/removal, `msvcrt` non-blocking file locking for parallel hooks, `file://` OSC 8 links on Windows paths, and bundled demo manifest.

## 0.0.16

- Grok Build cost is now priced from the real tokens its `stop` hook reports (main agent), with the context-based estimate kept as a fallback. Re-run `treering init` so the `stop` hook gets registered.

## 0.0.15

- Re-release after restoring `uv.lock` so PyPI and marketplace versions stay in sync.

## 0.0.14

- Richer marketplace short description and README (aligned with the dev.to write-up).

## 0.0.13

- Republish to Open VSX with the marketplace icon in the VSIX.

## 0.0.12

- Updated marketplace README and description.

## 0.0.11

- First release prepared for the Visual Studio Marketplace and Open VSX: icon, listing page.
- `treering sidebar` installs the extension into VS Code and Grok Build without a marketplace.

## 0.0.10

- Cost split by model for sessions, requests and subagents; a marker where the model changed.
- Subagent branches for Grok Build and opencode.
- Insights view: phase bars and friction tags per request.

## 0.0.9

- Waste badges on the calls that caused them; newest first; foldable sessions.

## 0.0.8

- Cost chips on requests and sessions.

## 0.0.5

- First sidebar: Graph, Summary, Flagged and Live views with a seal indicator.
