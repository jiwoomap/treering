---
title: Suggestions — fix skills, add check hooks, draft new skills from the ring log
description: Design of `treering suggest`. TreeRing reads the ring log (reads, shell commands, failures, tokens), points out the costly repeats in runs of the skills you already have and drafts the lines that fix them, suggests a Stop hook when the agent keeps running tests itself, and drafts new skills from command sequences that repeat. A person accepts or ignores each one.
---

# Suggestions (design)

**Status:** shipped in 0.2.0: skill fixes, check hooks and new skills from repeated commands, in `treering suggest` and in the sidebar's **Suggestions** view, which shows new ones on its own when a session ends. Rules and skills from instructions you keep typing were added next. Context, permissions and model suggestions are planned.

## Why

The ring log already holds what an agent did in every session: which files it read and edited, which shell commands it ran and whether they failed, which model it used and how many bytes came back. `summary` and `insights` show this one session at a time. What they do not show is the habit across sessions.

The habit that costs most is the one inside a skill you already have. A skill says what to do; it rarely says what not to do again. So every run of the `release` skill reads the 50 KB changelog three times, or runs the tests, sees the same failure, and runs them again. Each repeat puts the same output in front of the model once more, and each run of the skill pays for it again.

**The main job of `treering suggest` is to fix the skills you have**: find the repeats that cost tokens in the runs of a skill, say what they cost, and draft the lines that tell the agent to avoid them, as a diff to the skill. Two smaller jobs follow the same pattern: a Stop hook when the agent keeps running tests and linters itself and reads every result, and a new skill when the same command sequence keeps coming back. A person reads each draft and keeps it or not.

## Principles

1. **Evidence and cost first.** Every suggestion names the sessions it came from and how many times the pattern ran. A fix also says what the repeats cost: extra calls, the bytes they returned, the tokens and dollars that comes to. Counts a person can check in `treering summary --run <id>`.
2. **Nothing changes until a person accepts, and a person's file is never overwritten.** `suggest` only reads the log. A skill a person wrote or edited gets a diff to apply (`git apply`); only a file TreeRing wrote and nobody touched since is rewritten by `--accept`. `CLAUDE.md` and the shared `.claude/settings.json` are never written: their changes are shown. A rule you accept goes in a file of its own under `.claude/rules/`, which TreeRing writes once and never overwrites. The one settings file TreeRing does write is a project's `.claude/settings.local.json`, which is only the person's own (not committed), and only to turn on a check hook the person accepted: what is in it stays, the entry is added once, and the file is backed up first.
3. **Few and good beats many.** Thresholds are set so that a suggestion is a habit, not chance; overlapping findings are merged, and the default shows the top five of each kind.
4. **Local only.** Suggestions are computed from the local log. No model call, no network.
5. **The log stays the record.** Accepting a suggestion is a person's action. It is not written to the ring log by `suggest`; the hook records the agent's later use of the skill as usual, and the skill's next version shows up in `insights`.

## Scope

| In scope | Out of scope (for now) |
|---|---|
| Patterns across sessions in one ring log | Patterns across machines or people |
| Diffs to `SKILL.md`, new `SKILL.md`, a hook script turned on in `.claude/settings.local.json`, a `CLAUDE.md` rule, a new file in `.claude/rules/` | Editing the shared `.claude/settings.json` or `CLAUDE.md` |
| Claude Code layout (`.claude/skills`, `.claude/settings.json`, `CLAUDE.md`); opencode and Grok Build where they share it | Agent-specific formats that TreeRing does not record yet |
| The sidebar (VS Code, Grok Build), Claude Code in a terminal (a line under the answer, the status line, an opt-in system notification) and the CLI (`treering suggest`) | A separate background daemon |

## Kinds of suggestion

| Kind | Pattern in the log | What it produces | Status |
|---|---|---|---|
| `fix` | Runs of a skill read the same file again, run the same step again, or rerun a step after it failed | Lines in the skill's "Avoid repeats" section, as a diff, each with its cost | shipped |
| `poll` (wait) | The agent runs the same look (`gh pr checks 12`, `curl …/health`, `tail` of a log) again and again while it waits, with nothing edited in between | A wait skill with `poll.sh`, a script that does the looking and sleeping and prints only the end | shipped |
| `poll` (recheck) | A person asks "check it again" in three or more requests of a session, and the agent writes out the same commands each time | A check skill with `check.sh`, the saved commands, run in one call | shipped |
| `hook` | The agent runs the same test or lint command itself again and again in a project | A Stop hook script, turned on in `.claude/settings.local.json`, and a `CLAUDE.md` rule | shipped |
| `skill` | The same ordered shell steps in several sessions | A new `SKILL.md`, or an update of one TreeRing wrote | shipped |
| `rule` | The same instruction in your requests in several sessions ("answer in Korean", "use pnpm, not npm") | A file in `.claude/rules/`, or a `CLAUDE.md` line shown as a diff | shipped |
| `skill` (from requests) | The same steps explained in your requests in several sessions ("before a PR, run lint and fix the CHANGELOG") | A new `SKILL.md` with those steps | shipped |
| `context` | The same set of files read at the start of requests in several sessions | `CLAUDE.md` section, or a context skill | planned |
| `rule` (from rework) | A file edited and edited back; the same failure outside any skill | `CLAUDE.md` rule | planned |
| `permission` | A command approved by hand many times; a risky command run or denied | `permissions.allow` / `permissions.deny` snippet | planned |
| `model` | Read-only or very short requests on an expensive model | A cheaper model for that kind of work, with the estimated saving | planned |

The output lists fixes first, then waits and rechecks, then hooks, then rules, then new skills (from commands, then from requests).

## Skill fixes

### When a request uses a skill

A request uses a skill when its prompt names it (`/release`), the agent calls the Skill tool for it, or the agent reads its `SKILL.md`. From that call to the end of the request is one **run** of the skill. The skill's file comes from the context snapshot the hook already takes (`.claude/skills/*/SKILL.md`, `~/.claude/skills/*/SKILL.md` and the other skill folders `insights` versions), so skills a person wrote count the same as skills TreeRing wrote.

### Repeats in a run

| Repeat | In one run of the skill | Why it costs |
|---|---|---|
| `reread` | The same file read more than once (the skill's own `SKILL.md` aside) | The file's content goes into the context again each time |
| `rerun` | The same shell step (normalized as below) run more than once, with no failure in between | The same output read again, often to check what was already checked |
| `retry` | A shell step that failed and was run again | The failure output, then the retry's output; usually a step the skill could have done first |

Each repeat counts its **extra calls** (calls past the first) and the **bytes those extra calls returned** (`output_bytes` in the result ring). Tokens are bytes ÷ 4, the same rule `summary` uses; dollars are those tokens at the input price of the run's model. That is a floor: output that stays in the context is read again on every later turn, which the estimate leaves out.

### Thresholds

| Threshold | Default | Why |
|---|---|---|
| Runs of the skill that had the repeat | 2 (or `--min-sessions` if lower) | Once can be one bad run; twice is the skill. Two requests in the same chat count, so a person trying it out sees it without opening a new chat |
| Calls for a repeat in one run | 2 or more | One call is not a repeat |
| Look-back window | 30 days (`--days`) | Older runs may predate the current skill |

Findings are grouped per skill, ranked by the bytes the repeats cost, and one suggestion per skill holds all of them.

### The fix

Each finding becomes one line in a section the skill gets at its end:

```markdown
## Avoid repeats

TreeRing saw runs of this skill repeat these calls; each line says what it cost.

<!-- treering fixes -->
- Read `CHANGELOG.md` once and keep what you need from it; runs of this skill read it 3.0 times each (3 sessions, 6 extra calls, ~72.0k tokens, ~$0.22).
- `uv run pytest -q` failed with "FAILED tests/test_version.py::test_bump - AssertionError: '1.4.0' != '1.4.1'" and was run again (3 sessions, 6 extra calls, ~13.5k tokens, ~$0.04). Before running it, do what avoids that failure (TreeRing cannot tell what that is: write it here).
<!-- /treering fixes -->
```

| Repeat | Line |
|---|---|
| `reread` | Read the file once and keep what you need from it |
| `rerun` | Run the step once, after all the edits it should check |
| `retry` | The step failed with this error and was run again; write here what avoids it. TreeRing quotes the first error line that is more than an exit code, but it cannot know the cause, so the person finishes the line |

New lines go inside the `<!-- treering fixes -->` block; the block is made if the skill has none. A finding whose target already has a line in the block is not suggested again, so a fix is pointed out once.

### Applying it

```text
$ treering suggest
[fix-7c28c665] fix skill 'release'  2 repeats in 3 runs (~85.5k tokens, ~$0.26 spent on them)
  read again         CHANGELOG.md  3.0x per run, 3 sessions, +6 calls, ~72.0k tokens
  failed, run again  uv run pytest -q  3.0x per run, 3 sessions, +6 calls, ~13.5k tokens
                     error: FAILED tests/test_version.py::test_bump - AssertionError: '1.4.0' != '1.4.1'
  changes: /home/u/app/.claude/skills/release/SKILL.md (adds lines to its 'Avoid repeats' section)
  see it:  treering suggest --show fix-7c28c665   apply it: cd /home/u/app && treering suggest --show fix-7c28c665 | git apply
```

`--show <id>` prints a unified diff with `a/` and `b/` paths relative to the project (or the home folder for a user skill), so `git apply` applies it from there, in a git repository or not. The person can edit the diff first, or copy the lines in by hand.

`--accept <id>` writes the fix itself only when TreeRing wrote the skill and nobody has changed it since (its marker hash matches, see [Kept skills](#kept-skills-versions-and-updates)); the marker is refreshed so the file still counts as untouched. For any other skill it prints the diff, says so, and exits 1. Either way the skill's content changes, so the next session records it as the next version (`v2`), and `insights` compares cost and friction before and after.

## Check hooks

### When to suggest one

Only in a project where the agent ran tests or linters itself, again and again, and read every result:

| Threshold | Default |
|---|---|
| A session counts when it ran **the same** check command at least | 2 times |
| Sessions like that in the same working directory | 3 (`--min-sessions`) |

A **check** is a normalized shell step whose tool is a test runner (`pytest`, `jest`, `vitest`, `go test`, `cargo test`, `npm test`, `make test`, ...) or a linter or type checker (`ruff`, `eslint`, `mypy`, `tsc`, `cargo clippy`, `go vet`, `make lint`, ...). A step that changes files is not a check: formatters (`ruff format`, `black`, `prettier --write`) and fixers (`--fix`) are left out unless they run with `--check`. Runs aimed at one test (`::`, `-k`, `--lf`) count toward the cost but are not what the hook runs: the hook runs the full-suite form the agent used most, one per tool, linters first.

A sequence made only of checks is not suggested as a new skill: the hook does that job better.

The hook runs each check the way the project runs it, not the way one machine did:

- **No machine paths.** A tool called by an absolute path (`/Users/me/app/.venv/bin/ruff`, a pyenv shim, `C:\app\.venv\Scripts\pytest.exe`, `/c/app/...` from Git Bash) becomes the tool by name under the project's runner: `uv run ruff` with a `uv.lock`, `poetry run` with a `poetry.lock`, `pipenv run` with a `Pipfile.lock`, `npx` for `node_modules/.bin`. Without a lockfile it is the path relative to the project (`.venv/bin/ruff`), or the bare name for a tool outside it.
- **The Makefile's target.** When a Makefile target's recipe is one command that runs the same tool (`test:` → `uv run pytest tests`), the hook runs `make test`.
- **Not what pre-commit runs.** A check that `.pre-commit-config.yaml` already runs at commit (by hook id, such as `ruff`, or a local hook's `entry`) is left out of the hook and listed as left out.

### What it produces

1. **A Stop hook script**, `.claude/hooks/treering-checks.sh`, which `--accept` writes (never over an existing file) and makes executable:
    - it runs once when the agent stops, not after every edit;
    - when every check passes it prints nothing, so nothing reaches the model;
    - when one fails it prints `check failed: <command>` and the last 20 lines of its output to stderr and exits 2, which hands them to the agent to fix before it stops;
    - it skips the run when the working tree is the same as at its last run (no edits, nothing new to check), which also ends a fix-and-stop loop; outside git it stops when `stop_hook_active` is true.
2. **The hook turned on.** `--accept` adds this entry to the project's `.claude/settings.local.json`, the settings file that is only yours (Claude Code reads it; it is not committed). Everything already in the file stays, the entry is added only once, and the file is copied to `settings.local.json.treering-bak` the first time. If the hook is already in `.claude/settings.local.json` or `.claude/settings.json`, nothing changes. If the file is not valid JSON, nothing is written at all, the script included:

    ```json
    {
      "hooks": {
        "Stop": [
          {"hooks": [{"type": "command", "command": "\"$CLAUDE_PROJECT_DIR\"/.claude/hooks/treering-checks.sh", "timeout": 600}]}
        ]
      }
    }
    ```

3. **A `CLAUDE.md` rule**, shown as a diff, so the agent does not run the same checks itself and pay for the output twice:

    ```markdown
    ## Checks

    A Stop hook runs `uv run ruff check .`, `uv run pytest -q` once when you finish and tells you only if something fails. Do not run them yourself to check your work: that reads the same output twice. To debug one failing test, run only that test.
    ```

What it saves is the output the agent read: the evidence line says how many check runs and how many tokens of output that was. Projects with short test output save little; the threshold keeps the suggestion to projects where the agent keeps reading it. Once the script exists, `suggest` counts the project as having the hook and stops suggesting it.

## Waits and rechecks in a script

Every look an agent takes is a whole model turn, and every turn reads the whole conversation again. A one-line answer such as "checks still pending" costs the same as any other turn: on a long session that is often more than ten cents a look. Ten looks at a CI run, or a person typing "check again" six times in an afternoon, pay for the context ten or six times over for a few lines of news. A script can do the repeating instead: the agent calls it once and reads only the end.

### Waits: the agent polls

A **streak** is the same call, in one session, run `POLL_MIN_RUNS` (3) times or more with:

- nothing edited in between (an edit makes the next run a check of the edit, which the check hook covers),
- at most 3 other calls between two runs, and at most 20 minutes,
- signs of waiting: the result changed along the way, the agent slept (`sleep 30 && …`), or the runs were spaced 15 s or more apart. A file read three times with the same result is a reread for `fix`, not a wait.

The call is a shell command, or a read of a log-like file (`.log`, `.out`, `.txt`, `.jsonl`, under `/tmp/` or `logs/`). Tests and linters are left to the check hook. Leading `sleep N &&` is dropped. Commands are matched across sessions with numbers and ids as placeholders (`gh pr checks <n>`); a command the hook cut at 200 characters is matched by the hash of its whole input, so two long commands that start alike stay apart.

A command becomes a suggestion when it was polled in 2 streaks, or 5 times in one. **Cost**: the first look is needed; each later look cost the model turns from the moment the previous result came back to the moment the agent asked for the next look. For Claude Code (transcript) and opencode (its DB) those are the real turns; for Grok Build, which reports cost per request, each extra look gets its share of the request's cost (marked "estimated").

The skill, `wait-<tool>` (for example `wait-gh-pr-checks`), holds `poll.sh` and tells the agent to run it once:

```bash
bash .claude/skills/wait-gh-pr-checks/poll.sh --while 'pending|queued|in_progress|waiting' -- gh pr checks 12
```

`poll.sh` runs the command every 15 s (`--every`), quietly, and stops `--until-change` (the output or exit status differs from the first run; the default), `--until-ok` (exit 0; chosen when the polls failed until the last one worked), `--until REGEX` or `--while REGEX` (chosen for commands with known "not done" words: `gh pr checks`, `gh run view`, `kubectl get`). It prints the last 40 lines and one status line, and exits with the command's status, or 124 after `--timeout` (540 s, under Claude Code's 10-minute limit for one shell call).

### Rechecks: a person asks again

When the same call runs in 3 or more requests of one session, in requests that edit nothing, it is a check a person keeps asking for ("status again?"). The calls that come back together in those requests form one check. The suggestion is a skill, `check-<tools>`, with `check.sh` holding those commands, so "check again" becomes one call to a script instead of the agent writing the same long commands out and running them one by one. Its cost is what the repeated requests cost (estimated: it includes the answer, which the person still gets).

The hook keeps only the first 200 characters of a command. When a command was cut, `check.sh` starts as a stub that lists how each command began, and the skill tells the agent to write the whole commands into it the first time it uses it (it has them in its context then).

Both kinds are written by `--accept` (or **Add skill** in the sidebar) as the skill and its script, never over a file that is there. Once the skill exists, `suggest` stops suggesting it. In Claude Code the skill is also a slash command: `/wait-gh-pr-checks`, `/check-kubectl-sqs`.

## From day one: earlier sessions

A new install has an empty log, so nothing repeats yet. The agents keep their own history on disk, and `treering init` reads it once (skip it with `--no-history`); `treering history` reads it again later.

| Agent | Where its history is | What TreeRing takes from it |
|---|---|---|
| Claude Code | `~/.claude/projects/*/*.jsonl` (and the `subagents/` transcripts beside them) | prompts, tool calls with their input, results with size and error, model, `cwd`, times |
| opencode | `opencode.db` (the `session`, `message` and `part` tables) | prompts, finished tool calls with input, output size, error, model; subagent sessions join the session that started them |
| Grok Build | `~/.cursor/projects/<project>/agent-transcripts/<id>/<id>.jsonl` | prompts and tool calls; the transcript has no times, so calls are spaced a millisecond apart up to the file's last change, and the project folder is guessed from the folder name |

Each one becomes the payload the hook would have written for it (`summary`, `tool_use_id`, `output_bytes`, `ok`, …), so the rules on this page apply to it unchanged.

- **Kept apart from the log.** They go to `<log>.history.jsonl`, next to the ring log: no hash chain, no seal, every line marked `imported`. Only `suggest`, and the notice and sidebar built on it, read that file; `report`, `summary`, `verify` and the rest see only what the hook recorded.
- **Not counted twice.** A session the hook already recorded is not imported, and when a session goes on after the install, the imported part stops where the hook's part starts.
- **Same window.** The last 30 days by default (`--days`, `0` for everything), the same as `suggest`.
- **Refreshing.** `treering history` writes the file again from scratch; `--agent claude|opencode|grok-build` limits it, `--clear` removes it. The header of `treering suggest` says how many sessions came from it.
- **Local only.** It reads files the agents wrote on this machine. Nothing is sent anywhere and no model is called.

Grok Build's `state.vscdb` holds more (read ranges, read results), but it is large and its format is not documented; the transcripts are enough for command habits.

## In the sidebar, on its own

Nobody has to type `treering suggest`. The sidebar (VS Code and Grok Build) has a **Suggestions** view:

<div class="tr-shot"><img src="../media/suggestions-sidebar.gif" alt="A suggestion arrives in the sidebar with a notification; Diff shows the skill now and as suggested; Apply asks first; the skill gains its Avoid repeats lines"></div>

- **When it looks.** When the editor starts and every time an agent stops (a new `event:Stop` ring in the log), the extension runs `treering suggest --json` in the background. That is all local: nothing is sent to the agent, nothing goes into its context, and it costs no tokens.
- **How it tells you.** A suggestion it has not shown before gets a notification (`TreeRing suggests: Fix skill 'release': 2 costly repeats, ~$0.26 spent on them`, with **Show** and **Dismiss**), a `new` mark on its card, and a count badge on the view. The badge clears a few seconds after the view has been open. Each suggestion is announced once.
- **Diff** opens the editor's diff view: the file as it is on the left, the suggestion on the right (an empty file on the left for a new skill or the hook script). For a hook it also opens the settings entry Apply will add and the `CLAUDE.md` rule to paste.
- **Apply** asks first, in a modal dialog that says exactly what will be written, and does nothing unless the person confirms:
    - a fix: `treering suggest --apply <id>` adds the lines to the skill's "Avoid repeats" section, as `git apply` would; nothing else in the file changes. If the skill changed since the suggestion was made, it refuses and the next look makes a new one from the file as it is;
    - a hook: writes the script and turns it on in `.claude/settings.local.json` (`--accept`), then opens the `CLAUDE.md` rule, which stays for the person to add;
    - a new skill or an update of an untouched one: `--accept`. An update of a skill edited by hand has no Apply button, only Diff.
- **Dismiss** (`treering suggest --dismiss <id>`) stops showing it, in the sidebar and in the CLI. Dismissed ids are kept in `<log>.suggest.json` next to the log.
- **On or off.** The bell in the view's title bar turns suggestions off (and, crossed out, on again). Off means no notification, no badge, no cards, no line under the answer in a terminal and no count in the status line. `treering suggest --off` and `--on` do the same; the switch is kept in `<log>.suggest.json`, so the sidebar, the terminal notice and the status line all follow it. `treering suggest` still lists them when you ask.

## In a terminal, on its own

Claude Code in a plain terminal has no sidebar, so `treering init` sets up two things there, and a third if you ask:

<div class="tr-shot"><img src="../media/terminal-notice.png" alt="Claude Code in a terminal: after the agent's answer a yellow line says TreeRing has a fix for the release skill, the status line ends with 2 TreeRing suggestions, and a macOS notification says the same"></div>

- **A line under the answer.** A Stop hook, `treering notice`, looks for suggestions every time the agent stops, in the last 30 days of the log and at most its latest 50,000 rings. When there is one you have not been told about, Claude Code shows one line under the answer: ``💡 TreeRing: Fix skill 'release': 2 costly repeats, ~$0.26 spent on them (+1 more). Run `treering suggest` to see both.`` The hook answers with `{"systemMessage": ...}`, which Claude Code shows to the person and does not give to the model, so it costs no tokens and the agent never reads it. It never blocks the stop, prints nothing when there is nothing new, and exits 0 even if something goes wrong. Each suggestion is announced once; the ids already announced are kept in `<log>.suggest.json` next to the dismissed ones.
- **A count in the status line.** `treering statusline` adds `💡 2 TreeRing suggestions` to Claude Code's status line while suggestions are open. It reads only what the last notice left in `<log>.suggest.json`, so it stays fast. If you already had a status line, `init` keeps it: your command still runs with the same input and its output comes first (`treering statusline --wrap '<your command>'`). `treering init --remove` puts your own command back as it was.
- **A system notification, if you ask.** `treering init --os-notify` adds `--os` to the notice, which also shows the line as a macOS notification (`osascript`) or with `notify-send` on Linux. It is off by default.

`--no-notice` and `--no-statusline` leave either one out. Applying is the same as everywhere else: `treering suggest --show <id>`, then `--apply` or `--accept` when you decide to; nothing in the terminal changes a file by itself.

## New skills from repeated commands

The smaller job: a sequence of shell commands that the agent runs in the same order in several sessions becomes a draft `SKILL.md`.

### Steps: what one shell call contributes

Each `tool:Bash` (and other shell tools) ring is turned into zero or more **steps**:

1. **Skip scripts.** A command with a newline or a heredoc (`<<`), or one that uses `for`, `while`, `if` or `case`, is a one-off script. It contributes no steps.
2. **Split chains** on `&&` and `;` outside quotes. `||` stays inside its step.
3. **Drop a cut-off tail.** The hook stores at most 200 characters of a command. When a command reaches that length, its last part is not whole and is dropped.
4. **Normalize** each part so runs that differ only in incidental ways match:
    - collapse whitespace;
    - drop trailing pipe stages that only filter output (`| head`, `| tail`, `| grep`, `| cut`, `| sort`, `| jq`, ...) and redirections like `2>&1` and `> /dev/null`;
    - replace commit and PR messages (`-m "..."`, `-am "..."`, `--message`, `--title`, `--body`) with `<msg>`;
    - replace hex ids of 12 or more characters (commit hashes, run ids) with `<id>`.
5. **Drop noise**: steps that only look around or set up the shell (`ls`, `cat`, `grep`, `cd`, `echo`, `export`, `mkdir`, `git status`, `git diff`, `git log`, bare `VAR=value`, ...).
6. **Collapse retries.** The same step twice in a row is one step; the later outcome wins. `npm test` failing, then passing, counts as one `npm test` that passed.

A step **failed** if the hook denied the call or its result says `ok: false`.

### Sequences: what counts as a habit

Within each session the steps form a list in time order. Every contiguous window of **2 to 8 steps** with at least two different steps is a candidate sequence. For each candidate TreeRing counts:

- **sessions**: distinct sessions that contain it;
- **occurrences**: how many times it ran in total;
- **succeeded**: occurrences in which no step failed.

| Threshold | Default | Flag | Why |
|---|---|---|---|
| Sessions containing the sequence | 3 | `--min-sessions` | Twice can be chance; three times is a habit |
| Steps in the sequence | 2 to 8 | — | One step is a command, not a workflow; past eight it is a script |
| Occurrences that succeeded | at least 1 | — | A sequence that always fails is a problem, not a skill |
| Look-back window | 30 days | `--days` (0: whole log) | Old habits may have changed |
| Suggestions shown | 5 | `--limit` (0: all) | Few and good |

### Ranking and merging

Candidates are ranked by `sessions × steps`, then by occurrences. Going down the ranked list, a candidate is dropped if a kept one was seen in all of its sessions and either contains all of its steps, or was seen in exactly as many sessions and shares a step with it. This removes the shorter and shifted windows of the same habit, so a six-step release routine yields one suggestion, not twelve. A longer sequence seen in fewer sessions than a shorter one it contains is a habit that grew, and it stays.

### Naming and where the file goes

The skill name comes from the tools in the steps, without runners such as `uv run`, `npx` or `python -m`: `uv run pytest -q`, `ruff check`, `git commit -am <msg>` becomes `pytest-ruff-git-commit`; `git add -A`, `git commit -m <msg>` becomes `git-add-commit`. Two suggestions with the same name get a number.

- Seen in one working directory: a **project** skill, `<cwd>/.claude/skills/<name>/SKILL.md`.
- Seen in several: a **user** skill, `~/.claude/skills/<name>/SKILL.md`.
- `--accept <id> --to <dir>` writes to `<dir>/<name>/SKILL.md` instead.

The suggestion id is `skill-` plus the first 8 hex characters of the SHA-1 of its steps, so it stays the same from one run to the next while the habit does.

### Output

#### CLI

```text
$ treering suggest
treering suggest: 1 suggestion from 14 sessions (last 30 days)

[skill-3f2a9c1e] skill 'pytest-ruff-git-commit'  4 sessions, 6 runs, 5 ok
  1. uv run pytest -q
  2. ruff check
  3. git commit -am <msg>
  seen in: 7da985c5 (2026-12-03), 9e6a5efa (2026-12-05), 2e15ceb6 (2026-12-08), d48e4eec (2026-12-09)
  asked:   release the patch version
  writes:  /home/u/app/.claude/skills/pytest-ruff-git-commit/SKILL.md
  see it:  treering suggest --show skill-3f2a9c1e   keep it: treering suggest --accept skill-3f2a9c1e
```

| Command | What it does |
|---|---|
| `treering suggest [log]` | List suggestions with their evidence |
| `treering suggest --json` | The same as JSON (below) |
| `treering suggest --show <id>` | A new skill: the draft. An update or a fix: the diff against the file as it is. A hook: the script, the settings snippet and the `CLAUDE.md` diff |
| `treering suggest --apply <id>` | A fix: add its lines to the skill as shown (what the sidebar's Apply does), only if the skill is as it was when the suggestion was made |
| `treering suggest --dismiss <id>` | Stop showing it here and in the sidebar |
| `treering suggest --accept <id> [--to <dir>]` | A new skill or hook script: write it, never over an existing file. An update or a fix: rewrite the file only if TreeRing wrote it and nobody edited it since; otherwise print the diff and exit 1 |

An id prefix is enough as long as it matches one suggestion.

#### JSON

```json
{
  "days": 30,
  "min_sessions": 3,
  "already_kept": 0,
  "hooks_kept": 0,
  "sessions": 14,
  "suggestions": [
    {
      "id": "skill-3f2a9c1e",
      "kind": "skill",
      "status": "new",
      "name": "pytest-ruff-git-commit",
      "steps": ["uv run pytest -q", "ruff check", "git commit -am <msg>"],
      "scope": "project",
      "target": "/home/u/app/.claude/skills/pytest-ruff-git-commit/SKILL.md",
      "evidence": {
        "session_count": 4,
        "occurrences": 6,
        "succeeded": 5,
        "first": "2026-12-03",
        "last": "2026-12-09",
        "cwds": ["/home/u/app"],
        "sessions": [{"run": "7da985c5...", "agent": "claude-code", "start": "...", "cwd": "/home/u/app", "prompt": "..."}],
        "prompts": ["release the patch version"]
      },
      "draft": "---\nname: pytest-ruff-git-commit\n..."
    }
  ]
}
```

An update (`"status": "update"`) also has `existing` (`path`, `steps`, `edited`, `version`, `next_version`) and `diff`.

A fix (`"kind": "fix"`) has `name` (the skill), `target` (its file), `runs`, `tokens`, `usd`, `findings` (each with `kind`, `target`, `sessions`, `session_ids`, `runs`, `calls`, `extra`, `extra_bytes`, `tokens`, `usd`, `errors`, `first`, `last`, `line`), and, when the file was found, `draft`, `diff` and `root` (where to run `git apply`).

A hook (`"kind": "hook"`) has `target` (the script), `root`, `evidence` (`cwd`, `steps`, `pre_commit` (checks left out because pre-commit runs them), `sessions`, `session_ids`, `runs`, `runs_per_session`, `tokens`, `usd`), `draft` (the script), `settings` and `rule_diff`.

Every kind shares `id`, `kind`, `name` and `target`. The sidebar will read this JSON.

#### The draft

```markdown
---
name: pytest-ruff-git-commit
description: Run `uv run pytest -q`, then `ruff check`, then `git commit -am <msg>`. TreeRing saw this sequence in 4 sessions; edit this line to say when to use it.
---

# pytest-ruff-git-commit

An agent ran these steps in this order in 4 sessions between 2026-12-03 and 2026-12-09.

1. `uv run pytest -q`
2. `ruff check`
3. `git commit -am <msg>`

Run them in order from the project root. Stop at the first step that fails and report its output instead of going on.

Replace `<msg>` with the values for this run.

Asked for when the request was like:

- release the patch version

<!-- treering suggest skill-3f2a9c1e: 4 sessions, 6 runs, 5 without a failed step; meta eyJpZCI6... -->
```

The `description` is what makes an agent pick a skill, and only a person knows when this one applies, so the draft asks for it to be rewritten. The prompts of the requests where the sequence ran are there to help.

## Instructions you repeat

A person who opens a new session often starts by saying the same things again: "answer in Korean", "commit messages in English", "use pnpm, not npm", "run the tests with `pytest -q`", "before you open a PR, run lint and fix the CHANGELOG". Each time costs typing, and the agent reads it as new. The prompts are in the ring log (and in the agents' own history, see [From day one](#from-day-one-earlier-sessions)), so TreeRing finds the ones that come back.

### What counts as one instruction

1. **Sentences.** Each request is cut into sentences at `.`, `!`, `?`, and, for Korean typed without punctuation, after a request ending such as `해줘` or `해요`. A numbered or bulleted list of two or more items is one instruction with those items as its steps, also when the log keeps the request on one line (`1. … 2. …`).
2. **Not the request itself.** A request that is one short sentence ("ship it", "run the tests") is the task, not an instruction added to one, and is left out. So are replies that only move the conversation on (`ok`, `continue`, `응 좋아`), slash commands, and sentences under 6 or over 160 characters or with fewer than two words.
3. **The same instruction, worded a little differently.** Two sentences match when they are the same apart from case, quotes, spacing, end punctuation and polite filler ("please"), or when they are at least 85% alike character by character. Numbers must be the same: "fix issue 12" and "fix issue 13" are two requests.
4. **A habit.** An instruction counts once per session; it is suggested when it appears in at least 3 sessions (`--min-sessions`) in the window (`--days`). The card says how many of those times it was in the session's first request.
5. **Two requests known by meaning.** "Commit and push" (`커밋 푸시 해줘`, `커밋하고 푸시해줘`, "commit it and push") and "answer simply" (`쉽게 알려줘`, `간단하게 설명해줘`, "explain it in simple terms") are worded differently each time, so all their wordings count as one, also when they are the whole request. "Don't commit and push" and "did you commit and push?" do not count. Commit and push always becomes a skill to call, never a rule, so the agent does not push without being asked.
6. **Only what a person wrote.** A note another agent sent into a session (a project's Claude, a subagent) and a harness notification are prompts too, but not yours, so they do not count. The hook records who a prompt came from (`prompt_from`: `person`, `relay` or `notification`). For older rings TreeRing looks the prompt up by its hash in Claude Code's transcript; if the transcript is gone, the prompt counts as yours.
7. **A cut prompt.** Requests are stored cut to 200 characters; the last sentence of a cut one is not used.

### Rule or skill

An instruction that names steps in order becomes a **skill**: a list, or a sentence with `then`, `before`, `after`, `->`, `전에`, `다음에`, `후에`, `고 나서`. "Before X, do Y" and "X 전에 Y" put Y first. The steps are split in the order the request gives them, and the draft says to check that order. Everything else becomes a **rule**.

- **Rule:** `--accept` writes `.claude/rules/<name>.md` in the project when every session was in one folder, else `~/.claude/rules/<name>.md`. Claude Code reads every file there in each session. The file holds the instruction, other wordings seen, and a marker line; delete the file to undo. `--show` also prints a `CLAUDE.md` diff (under a `## Standing instructions` heading, made if missing) for those who keep everything in one file. That diff only adds lines; pipe it to `git apply` from the folder, or copy the line.
- **Skill:** a new `SKILL.md` under `.claude/skills/<name>/` (or `~/.claude/skills/`), with the steps, the request as you wrote it, and the same marker other skills from `suggest` carry.

### Already covered

An instruction is not suggested when it is already written down: in the folder's `CLAUDE.md`, `CLAUDE.local.md`, `.claude/CLAUDE.md` or `.claude/rules/`, in `~/.claude/CLAUDE.md` or `~/.claude/rules/`, or in a skill `suggest` wrote. A line there that matches it the same way two wordings match counts. The output's first line says how many were covered.

```text
[rule-3f1c9a20] rule  4 sessions, 4 in the first request
  you wrote: 한국어로 답해줘
  you wrote: 한국어로 대답해줘
  seen in: 6b1e2c3d (2026-12-12), 9a0f4e11 (2026-12-15), ...
  writes:  /home/me/app/.claude/rules/instruction-3f1c.md
  or:      a line in /home/me/app/CLAUDE.md (`--show` prints the diff)
  see it:  treering suggest --show rule-3f1c9a20   keep it: treering suggest --accept rule-3f1c9a20
```

In the sidebar a rule is a `rule` card: **Diff** shows the rules file and, beside it, the `CLAUDE.md` line; **Add rule** writes the rules file after you confirm.

## Kept skills: versions and updates

A skill that `suggest` wrote is an ordinary `SKILL.md` in a folder TreeRing already versions (`.claude/skills/*/SKILL.md`, `~/.claude/skills/*/SKILL.md`). From the next session on, `insights` shows it as `v1`, and every change to its content, by a person or by an update, is the next version (`v2`, `v3`, ...), the same content-hash versions every other skill gets. `suggest` does not keep a version counter of its own.

What `suggest` adds is a way to recognize its own skills and keep them in step with the habit.

### The marker

The last line of every draft is an HTML comment:

```text
<!-- treering suggest skill-3f2a9c1e: 4 sessions, 6 runs, 5 without a failed step; meta eyJpZCI6... -->
```

`meta` is base64 JSON: the suggestion id, the steps the skill was written from, and a SHA-256 (12 hex characters) of the file without the marker line. Agents ignore the comment; `suggest` reads it.

### Matching on every run

Before listing anything, `suggest` reads the skills folders of the working directories in the evidence and `~/.claude/skills`, and keeps the files that carry a marker. Then, for each sequence it found:

| The sequence compared with a kept skill | What `suggest` does |
|---|---|
| Same steps as a kept skill | Leaves it out and counts it: `1 skill you kept still matches` |
| Shares at least half of its steps (Jaccard ≥ 0.5) with a kept skill | An **update** of that file, under the same name, so its version line goes on |
| Neither | A new skill. If a file with its name exists that `suggest` did not write, the new one gets a number (`make-test-lint-2`) |

Each kept skill is updated by at most one suggestion: the one with the most steps in common. A habit that grew (`npm run build`, `npm run deploy`, then also `npm run smoke`) is kept as its own sequence even though the shorter one was seen in more sessions, so that it can update the skill.

### Updates

```text
[skill-9c41d2aa] update skill 'build-deploy' v1 -> v2  3 sessions, 3 runs, 3 ok
    npm run build
    npm run deploy
  + npm run smoke
  seen in: ...
```

`v1 -> v2` comes from the same version registry `insights` uses; it is left out when no session has seen the current file yet. `--show <id>` prints a unified diff from the file as it is now to the new draft. `--accept <id>`:

- **File unchanged since TreeRing wrote it** (its hash matches the marker): rewrites it with the new draft and a new marker. The next session records the new content, and the skill becomes `v2`.
- **File edited by a person**: does not touch it. Prints the diff, says the file was edited by hand, exits 1. The person applies what they want from the diff. Their edit already made a new version; applying the diff makes the next.

A person can always edit or delete a kept skill. Deleting the marker line makes `suggest` treat the file as the person's own: it is never updated, and the habit can be suggested again under another name.

## Later

### Context from files read again and again

- **Pattern:** a set of 2 to 10 files read within the first 10 calls of a request, in at least 3 sessions of the same working directory, with the set overlapping by at least 70% (Jaccard) across those sessions, outside any skill.
- **Draft:** a `CLAUDE.md` section listing the files and what the requests were about, or a context skill that reads them. Files over 2,000 lines or outside the working directory are left out.

### Rules from rework and repeated failures outside skills

- **Rework:** a file edited, then edited back to an earlier state within a session, in at least 2 sessions. Draft: a `CLAUDE.md` line naming the file and the change that kept being undone. This needs the hook to record a hash of the file after each edit, which it does not do today; until then it falls back on the `rework` signal `insights` already computes.
- **Same failure:** the same normalized command failing with the same first error line in at least 3 sessions, outside a skill (inside one, it is a skill fix). Draft: a rule with the error line quoted; the person writes how to avoid it.

### Permissions

- **Allow:** a command prefix approved by a person at least 10 times and never denied. Draft: `permissions.allow` entry for that prefix.
- **Deny:** a command matched one of TreeRing's default policy rules, or was denied by a person, at least twice. Draft: `permissions.deny` entry.

### Model and cost

- **Pattern:** requests with no edits, mostly reads, and under 20 calls, run on the most expensive model in the log, at least 10 times.
- **Draft:** the cheaper model for that kind of request (a subagent definition or a note in `CLAUDE.md`), with the saving estimated from the token counts and prices TreeRing already uses in `summary`.

## Limits

- **Only what the hook saw, and the agents' own history.** Commands an agent ran outside its shell tool are not in the log. Before `treering init`, only what the agent kept itself counts (see [From day one](#from-day-one-earlier-sessions)); skill fixes need the skill's file, which an earlier session's history does not snapshot, so they find it on disk by name.
- **Commands are stored cut to 200 characters.** Long commands lose their tail; phase 1 drops the cut part rather than guess.
- **Normalization is a heuristic.** Two runs that differ in a path or a flag count as different steps. That makes TreeRing miss some habits rather than invent them.
- **Order, not purpose.** TreeRing sees that steps ran together, not why. The draft's description is for a person to write.
- **Costs are estimates.** Tokens come from returned bytes (÷ 4; for a Grok Build read, the size of the file or of the lines read, since Grok Build does not hand the hook the text) and dollars from the model's input price; output read again on later turns is not counted. They rank repeats; they are not a bill.
- **A retry's cause is unknown.** TreeRing quotes the error and leaves the "how to avoid it" for a person to write.

## Code

- `src/treering/skillfix.py`: runs of a skill, repeats in a run, costs, the "Avoid repeats" block and its diff.
- `src/treering/checkhook.py`: which steps are checks, the habit, the Stop hook script, the settings snippet and the `CLAUDE.md` rule.
- `src/treering/instructions.py`: sentences in requests, matching wordings, rule or skill, what is already covered, the rules file and the `CLAUDE.md` diff.
- `src/treering/suggest.py`: steps, sequences, ranking, drafts, the marker, matching kept skills, putting every kind together, `accept`.
- `src/treering/notice.py`: the Stop notice, the status line count, the system notification and the state they share.
- `src/treering/init.py`: the Stop hook entry and the status line wrap, and putting your own status line back on `--remove`.
- `src/treering/history.py`: earlier sessions from Claude Code transcripts, opencode's database and Grok Build transcripts, `<log>.history.jsonl`, and what `suggest` reads.
- `src/treering/cli.py`: the `suggest`, `history`, `notice` and `statusline` subcommands.
- `tests/test_history.py`: each agent's history read into payloads, the 30-day window, a session the hook recorded not counted twice, `init` and `treering history`, and a skill suggested from three imported sessions.
- `tests/test_notice.py`: the notice shown once and only as `systemMessage`, silent without a log or on errors, the system notification only when asked, the status line after your own, `init` wrapping and restoring a status line.
- `tests/test_suggest.py`: normalization, thresholds, failures, scopes, the CLI, the no-overwrite rule, kept skills, updates with `v1 -> v2`, hand-edited files, skill fixes applied with `git apply`, the check hook's evidence and the hook script run for real (silent pass, short failure, skipped when nothing changed).
- `tests/test_instructions.py`: sentences and lists, replies and one-line requests left out, steps from `before`/`전에`, matching wordings, three sessions, project or user scope, a rule already in `CLAUDE.md`, the rules file written once, the `CLAUDE.md` diff applied with `git apply`, a skill from steps typed again.
- `integrations/vscode/suggestions.js` and `extension.js`: the Suggestions view, its buttons, the diff documents and the notification on a new suggestion.
- `tests/test_sidebar_suggestions.py`: the view run in node with a stand-in editor: cards, badge, notification text, Diff, Apply only after the person confirms, Dismiss shared with the CLI, a changed skill refused.
- `docs/media/suggest_feed.py`, `suggest.tape`, `suggestions_gif.py` and `terminal_png.py`: the demo log, the recording, the sidebar animation and the terminal picture on this page. In the animation the sidebar is the real Suggestions view and the last frame is the file `--apply` really wrote; the editor around it is drawn. In the terminal picture the frame is drawn and the words come from `treering notice` and `treering statusline` run on the demo log.
