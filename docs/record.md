---
title: The record and its limits
description: What TreeRing records, how sealing and protection work, the rule pack, and exactly where each guarantee stops.
---

# The record and its limits

## What is recorded

One ring per event, written by the hook as it happens:

- **your request**: the first 200 characters of the prompt and a hash of the whole prompt
- **each tool call**: time, session, agent, tool name, a summary of up to 200 characters (the command, file path, URL or query), a hash and the size of the full input, and the rule decision
- **each result**: a hash of the output, its size and, when the agent reports it, whether the call succeeded and how long it took
- **subagents**: when one starts and stops
- **the model**: the model name on each request and call, when the agent's hook or store reports it (Codex, opencode and Grok Build; Claude Code's hooks do not). A change of model mid-session is kept, not overwritten

Not recorded: file contents, command output, the agent's replies or reasoning, network traffic.

!!! note
    A secret typed into a command line or a prompt is part of that summary. Treat the log like shell history.

## Why an edit shows

Each ring carries two things.

- **A hash** of its content and of the previous ring's hash. Change one ring and every hash after it stops matching.
- **A seal**: that hash signed with the key of the moment. Right after signing, the key is replaced by the next one, which is derived one-way from it, and the old key is gone.

So someone who rewrites a ring and recomputes every hash after it still cannot produce the old seals: the only key left on disk is for the *next* ring.

| Attack | Hash chain | Seals |
|---|---|---|
| edit one ring | broken there | intact |
| edit and recompute every hash | intact | broken there |
| also re-sign with the key left on disk | intact | broken there |

## Sealing is a person's job

1. `treering init` never creates or prints a key.
2. **You** open a terminal and run `treering seal`.
3. It asks for a passphrase, typed hidden, twice. The key is derived from it; nothing secret is printed or stored.
4. Rings recorded before that are moved aside to `rings.jsonl.unsealed-<time>`, because sealing has to start at the first ring.
5. To check later, run `treering verify` yourself. It asks for the passphrase.

Use a long passphrase. The log and its seals sit on the same disk as the agent, so a short one could be guessed offline.

## Stop the log being deleted

```sh
treering protect                       # user level: no administrator needed
sudo "$(which treering)" protect       # system level: only an administrator can lift it
treering protect --off                 # lift it again (needed before re-sealing)
```

This sets the operating system's append-only attribute: the file can still grow but cannot be deleted, renamed, truncated or overwritten, even from inside a script the hook never sees. macOS and Linux; Linux needs the `sudo` form.

- Like sealing, this is for you to run in your own terminal; the hook denies an agent that tries, and it also denies shell commands that would remove or move the log or its folder.
- **User level** can be lifted by anyone running as you, which includes the agent. The hook blocks the attempt, but a process without the hook could do it. Use the system level when that matters.
- Windows has no equivalent attribute; there the record is protected by the hook rules alone.

## The rule pack

`treering rules` prints this list. Rules are deterministic code over the tool name, command text and paths.

| Rule | Shown as | Fires when |
|---|---|---|
| `rm-root` | deny | a command recursively deletes `/` or the home directory |
| `disk-wipe` | deny | a command writes to a raw disk device |
| `ssh-key` | deny | an SSH private key is read or written |
| `treering-key` | deny | the log's sealing key is touched |
| `treering-log` | deny | the log is written to directly |
| `treering-seal` | deny | the agent tries to run `treering seal`, `keygen` or `protect` itself |
| `treering-log-shell` | deny | a shell command may change, move or delete the log or its folder |
| `dotenv` | ask | a `.env` file is touched |
| `credentials` | ask | a credential store is touched |
| `ssh-dir` | ask | the whole `~/.ssh` directory is read or archived |
| `ssh-key-shell` | ask | a shell command names an SSH private key |
| `pipe-to-shell` | ask | a download is piped straight into a shell |
| `force-push` | ask | `git push --force`, `-f` or a `+` refspec |
| `agent-config` | ask | the agent's own hook or plugin configuration is edited |
| `outside-workspace` | ask | a file is written outside the working directory |

By default nothing is blocked: a rule that fires is recorded as `would ask` or `would deny`. The four `treering-*` rules always block, because they protect the record itself. `treering init --enforce` makes the rest block too; in Codex, Grok Build and opencode a hook cannot open a prompt, so `ask` blocks there.

`--disable <rule>` switches one rule off; repeat it for more.

## Where it stops

- **It is not a sandbox.** The agent runs under your account. It cannot rewrite the past, but whatever holds the current key could forge rings from that moment on, and a user-level protection can be lifted by a process the hook never sees.
- **Rules match text.** They catch the plain form of each action, not every way to spell it. What a script does once the agent runs it is invisible.
- **It does not judge what the agent says.** It records what the agent did; comparing that with the agent's report is up to you. "Succeeded" means the exit status, so `cmd || true` counts as success.
- **The key file cannot be made append-only**, because it changes with every ring. If it is deleted the log survives but later rings are unsealed.
- **A forgotten passphrase cannot be recovered.** The log stays readable; the seals can no longer be checked.
