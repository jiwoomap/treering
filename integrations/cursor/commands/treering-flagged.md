---
name: treering-flagged
description: List only the tool calls that a TreeRing rule flagged in this session's log.
---

Run `treering log --last 200` in the terminal and list only the rings that have a `rule=` field, one per line: time, tool, rule, and the summary.

If there are none, say so in one sentence. Do not read `~/.treering/rings.jsonl` or its `.key` file directly; use only the `treering` command.
