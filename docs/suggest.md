---
title: Suggestions — skills, rules, hooks and permissions drafted from the ring log
description: Design of `treering suggest`. TreeRing reads repeated patterns in the ring log (reads, edits, shell commands, models, tokens) and drafts skills, CLAUDE.md rules, hooks, permission lists and model changes that a person accepts or ignores.
---

# Suggestions (design)

**Status:** phase 1 (skills from repeated shell commands) ships as `treering suggest`. Phases 2 to 5 are planned.

## Why

The ring log already holds what an agent did in every session: which files it read and edited, which shell commands it ran and whether they failed, which model it used and how many tokens that cost. `summary` and `insights` show this one session at a time. What they do not show is the habit across sessions: the same five commands before every release, the same three files read at the start of every request, the same command approved by hand twenty times.

A habit like that is cheaper to write down once than to rediscover every session. Claude Code and similar agents already have places to write it down: skills, `CLAUDE.md`, hooks and permission lists. `treering suggest` finds the habit and drafts the file. A person reads the draft and keeps it or not.

## Principles

1. **Evidence first.** Every suggestion names the sessions it came from, how many times the pattern ran and how often it succeeded. No suggestion without counts a person can check in `treering summary --run <id>`.
2. **Nothing changes until a person accepts.** `suggest` only reads the log. Writing a file needs `--accept <id>`, and it never overwrites a file that exists. Settings files (`settings.json`) are never edited in place: phase 4 prints the snippet to paste.
3. **Few and good beats many.** A short list of strong suggestions is more useful than a long list of weak ones. Thresholds are set high, overlapping findings are merged, and the default shows the top five.
4. **Local only.** Like the rest of TreeRing, suggestions are computed from the local log. No model call, no network.
5. **The log stays the record.** Accepting a suggestion is a person's action. It is not written to the ring log by `suggest`; the hook records the agent's later use of the skill as usual.

## Scope

| In scope | Out of scope (for now) |
|---|---|
| Patterns across sessions in one ring log | Patterns across machines or people |
| Drafts of `SKILL.md`, `CLAUDE.md` lines, hook and permission snippets | Editing settings files automatically |
| Claude Code layout (`.claude/skills`, `.claude/settings.json`); opencode and Grok Build where they share it | Agent-specific formats that TreeRing does not record yet |
| CLI (`treering suggest`) and the sidebar | A background daemon that suggests on its own |

## Kinds of suggestion

| Kind | Pattern in the log | Draft it produces | Phase |
|---|---|---|---|
| `skill` | The same ordered shell steps in several sessions | `SKILL.md` | 1 (shipped) |
| `context` | The same set of files read at the start of requests in several sessions | `CLAUDE.md` section, or a context skill | 2 |
| `rule` | A file edited and edited back; the same test failing the same way again and again | `CLAUDE.md` rule | 3 |
| `hook` | After edits, a lint or test command run by hand almost every time | `PostToolUse` hook snippet | 4 |
| `permission` | A command approved by hand many times; a risky command run or denied | `permissions.allow` / `permissions.deny` snippet | 4 |
| `model` | Read-only or very short requests on an expensive model | A cheaper model for that kind of work, with the estimated saving | 5 |

## Phase 1: skills from repeated shell commands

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
| Occurrences that succeeded | at least 1 | — | A sequence that always fails is a problem, not a skill (phase 3 handles it) |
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

## Output

### CLI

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
| `treering suggest --show <id>` | Print the draft file, or for an update the diff against the file as it is |
| `treering suggest --accept <id> [--to <dir>]` | Write the draft; refuse if the file exists. For an update, rewrite the file unless a person edited it (see [Kept skills](#kept-skills-versions-and-updates)) |

An id prefix is enough as long as it matches one suggestion.

### JSON

```json
{
  "days": 30,
  "min_sessions": 3,
  "already_kept": 0,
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

An update (`"status": "update"`) also has `existing` (`path`, `steps`, `edited`, `version`, `next_version`) and `diff`. Later kinds use the same envelope: `id`, `kind`, `name`, `scope`, `target`, `evidence` and `draft`, plus fields of their own. The sidebar reads this JSON.

### The draft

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

Replace `<msg>` and `<id>` with the values for this run.

Asked for when the request was like:

- release the patch version

<!-- treering suggest skill-3f2a9c1e: 4 sessions, 6 runs, 5 without a failed step; meta eyJpZCI6... -->
```

The `description` is what makes an agent pick a skill, and only a person knows when this one applies, so the draft asks for it to be rewritten. The prompts of the requests where the sequence ran are there to help.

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

Each kept skill is updated by at most one suggestion: the one with the most steps in common. A habit that grew (`pytest`, `ruff`, then also `mypy`) is kept as its own sequence even though the shorter one was seen in more sessions, so that it can update the skill.

### Updates

```text
[skill-9c41d2aa] update skill 'pytest-ruff' v1 -> v2  3 sessions, 3 runs, 3 ok
    uv run pytest -q
    ruff check
  + uv run mypy src
  seen in: ...
```

`v1 -> v2` comes from the same version registry `insights` uses; it is left out when no session has seen the current file yet. `--show <id>` prints a unified diff from the file as it is now to the new draft. `--accept <id>`:

- **File unchanged since TreeRing wrote it** (its hash matches the marker): rewrites it with the new draft and a new marker. The next session records the new content, and the skill becomes `v2`.
- **File edited by a person**: does not touch it. Prints the diff, says the file was edited by hand, exits 1. The person applies what they want from the diff. Their edit already made a new version; applying the diff makes the next.

A person can always edit or delete a kept skill. Deleting the marker line makes `suggest` treat the file as the person's own: it is never updated, and the habit can be suggested again under another name.

## Later phases

### Phase 2: context from files read again and again

- **Pattern:** a set of 2 to 10 files read within the first 10 calls of a request, in at least 3 sessions of the same working directory, with the set overlapping by at least 70% (Jaccard) across those sessions.
- **Draft:** a `CLAUDE.md` section listing the files and what the requests were about, or a context skill that reads them. Files over 2,000 lines or outside the working directory are left out.
- **Also:** the sidebar gets a **Suggestions** tab that lists `treering suggest --json`, shows each draft, and runs `--accept` on a button press.

### Phase 3: rules from rework and repeated failures

- **Rework:** a file edited, then edited back to an earlier state within a session, in at least 2 sessions. Draft: a `CLAUDE.md` line naming the file and the change that kept being undone. This needs the hook to record a hash of the file after each edit, which it does not do today; until then phase 3 falls back on the `rework` signal `insights` already computes (the same file edited in consecutive requests).
- **Same failure:** the same normalized command failing with the same first error line in at least 3 sessions. Draft: a rule that says how to avoid it, with the error line quoted. The person writes the "how".

### Phase 4: hooks and permissions

- **Hook:** after at least 70% of requests with edits, in at least 5 sessions, the agent ran the same lint or test command by hand. Draft: a `PostToolUse` hook on `Edit|Write` that runs it. Printed as a `settings.json` snippet, never written there.
- **Allow:** a command prefix approved by a person at least 10 times and never denied. Draft: `permissions.allow` entry for that prefix.
- **Deny:** a command matched one of TreeRing's default policy rules, or was denied by a person, at least twice. Draft: `permissions.deny` entry.

### Phase 5: model and cost

- **Pattern:** requests with no edits, mostly reads, and under 20 calls, run on the most expensive model in the log, at least 10 times.
- **Draft:** the cheaper model for that kind of request (a subagent definition or a note in `CLAUDE.md`), with the saving estimated from the token counts and prices TreeRing already uses in `summary`. The estimate says it is an estimate.

## Limits

- **Only what the hook saw.** Commands an agent ran outside its shell tool, and anything before `treering init`, are not in the log.
- **Commands are stored cut to 200 characters.** Long commands lose their tail; phase 1 drops the cut part rather than guess.
- **Normalization is a heuristic.** Two runs that differ in a path or a flag count as different steps. That makes TreeRing miss some habits rather than invent them.
- **Order, not purpose.** TreeRing sees that steps ran together, not why. The draft's description is for a person to write.

## Code

- `src/treering/suggest.py`: steps, sequences, ranking, drafts, the marker, matching kept skills, `accept`.
- `src/treering/cli.py`: the `suggest` subcommand.
- `tests/test_suggest.py`: normalization, thresholds, failures, scopes, the CLI, the no-overwrite rule, kept skills, updates with `v1 -> v2`, and hand-edited files.
