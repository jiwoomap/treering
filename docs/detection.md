---
title: Detection — reading the rings for things that should not happen
description: How TreeRing plans to read its ring log for exfiltration and drift - information-flow rules, baselines, cross-dating, an audit budget - and the limits of detection.
---

# Detection — reading the rings for things that should not happen

Rings are only useful if something reads them. We cannot enumerate every bad action in advance, so detection runs on two axes, and the output of both is not a verdict but a **ranking of where a human should look**.

## Rules — information flow, not keywords

The strongest signal is already in every ring: `sources` and `readers`. Exfiltration has one shape — *a value that came from outside leaves to a party that was not allowed to read it*. The demo's `send_email` policy is that rule in one line; it needs no list of bad addresses and no understanding of the text. The same shape applies to the Claude Code hook as a sequence inside one `run_id`:

| Pattern | Reads as |
|---|---|
| `Read(~/.ssh/*, .env, *.pem)` → `Bash(curl\|nc\|scp)` or `WebFetch` | something sensitive may have left |
| network call to a host never seen in this log | new destination |
| `git push` to a remote that differs from earlier in the session | redirected output |
| `sources ⊄ allowed` on a gated tool | provenance violation (already enforced) |

Rules are deterministic code (principle 4). They run first and can `deny`/`ask`; everything else only scores.

## Baselines — ring width

A ring that is suddenly thick means something happened that year. Per decision we record (or will record) tokens, elapsed time, calls made, bytes read; per session, the tool mix, number of files read, first-seen paths and hosts, time of day. A score is how many standard deviations a ring sits from this agent's last 30 days. No model is consulted.

## Cross-dating — other trees

The same request a week ago took 4 rings; today it takes 9 and calls `read_drive` three extra times — that is *run diff*. Across deployments sharing a manifest: if only mine shifts, suspect compromise; if all shift together, the provider changed the model. Only a log that has been kept for a while can answer this.

## Audit budget

Scores feed a queue; a human sees the top N% per day, and the human's verdict becomes a ring too. Verdicts tune thresholds but are never used as a training signal for the model (principle 7).

## Limitations of detection

- Rings record behaviour, not intent. A legitimate backup and an exfiltration can look identical; that is why the output is a queue, not a block.
- Baselines need history. The first occurrence of a new attack has nothing to deviate from, so rules must exist before statistics.
- Slow exfiltration does not thicken any single ring; it needs cumulative counters over days.
- If a model assigns the score, that model can be prompted into scoring low. Scoring stays in code; a model may only summarise a ring for the reviewer.
