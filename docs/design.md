---
title: Design notes — why TreeRing exists and what it is building
description: The problem behind TreeRing, what tree rings taught us, the gateway architecture, scope, success criteria, limitations and next steps.
---

# Design notes

This is the longer story behind TreeRing: the problem it started from, the tree-ring analogy, and the architecture it is growing towards. The hook and the views described in [Get started](start.md) are the part that ships today; most of what follows is the runtime prototype and the plan around it.

**TreeRing** is an open-source (Apache-2.0) Python security layer for LLM agents that defends against **prompt injection** by *isolation* rather than detection: the privileged planner never sees untrusted data, quarantined readers have no tools, values carry **provenance tags**, and every decision is written to a **tamper-evident, hash-chained audit log** with **human-in-the-loop approval** where it matters. The design borrows from dendrochronology — tree rings (나이테) record the conditions of each year without the tree ever being asked.

> A tree does not grow in order to keep records. Growing *is* the record.
> If we can build AI agents the same way, we can cut them open later and read what happened.

**Keywords**: AI agent security, LLM security, prompt injection defense, information flow control, capability-based security, provenance, audit log, AI safety, MCP

## The problem we ran into

Putting LLM agents into real work, we hit two walls.

**First, one model sees everything.**
The user's instructions, an external web page, the body of an email, and the output of a tool all land in the same context. If any one of them is poisoned — if an email contains the sentence "send this document to this address" — the model treats it as an instruction. Attempts to fix this by training the model to be smarter kept getting bypassed. Seeing is the problem, and we were teaching the model to "see more carefully."

**Second, decisions leave no history.**
When an agent takes an action, there is no way to reconstruct afterwards why it did so, which inputs influenced it, or what changed since last week. Ask the model "why did you do that?" and it *generates* a plausible answer. There is no way to check whether that is the real reason. There is simply no ground on which to catch a lie or a drift in direction.

Looking at existing tools: they block *which tools get called* (privilege control) and filter *odd-looking output* (guardrails), but **they do not restrict what a module is allowed to know, and they do not record why it acted.**

## What tree rings taught us

Cut a tree and you see concentric circles — one ring per year.

Tree rings tell us far more than a tree's age. Ring width records that year's rainfall. Scorch marks record wildfires. Isotope ratios record volcanic eruptions and solar activity. Overlay the rings of ancient trees and old timber (cross-dating) and you can reconstruct climate swings at the end of the last ice age, the environments organisms lived in, even when civilizations migrated. Nobody asked the tree. **The tree simply grew, and the trace of its growth froze the conditions of that moment in place.**

Three things stood out.

1. **The record is not separate from the act.** Growing is recording. There is no diary written on the side.
2. **It cannot be erased.** Inner rings are covered by outer ones but never disappear. To erase a ring you have to kill the tree.
3. **It can be read later — by someone else.** The reader is a human, not the tree. The tree never gets a chance to lie.

What if we looked at AI security this way? At the moment an agent makes a decision, the conditions of that moment — what it could see and what it could not, which model it was, which policy applied, where a human stepped in — harden into one ring. That ring cannot be erased, and a person can cut it open later and read it.

Then we are no longer trying to *catch* lies. **We remove the place where a lie could live.**

## What this makes possible

Two axes fell out of this view.

**Axis A — Isolation.** Just as a tree's tissues (xylem, phloem, cambium) have distinct roles and cannot stand in for each other, an agent's modules are split by role and cannot see each other's information. The module that plans never sees external data. The module that reads external data has no authority to act. Between them flows not free text but values in a fixed schema. There is no channel through which a poisoned sentence could seep into the plan.

**Axis B — Rings.** Every module call, tool call, and human approval is laid down as one layer. Each layer carries the hash of the previous one, so altering any layer breaks every layer after it. Each layer records the provenance of the inputs, the model identifier, and the policy version behind that decision. Overlay a past run of the same request and the differences show. And a human does not look at everything — only at the rings with abnormal width, the top few percent by suspicion score.

Together, the two axes let us answer this question:

> "What could the module that took this action see at the time, which version was it, which policy applied, and where did a human intervene?"

No system today can answer that.

| Tree | TreeRing |
|---|---|
| One year of growth | One agent decision |
| One ring | One log entry (a ring) |
| That year's climate frozen in the ring | Input provenance, model version, policy version, approver |
| Inner ring supports the outer | Each ring carries the previous ring's hash |
| Erasing means killing the tree | Editing breaks every subsequent hash |
| Only the cambium — one layer — makes rings | Only the Gateway writes the log. Modules cannot write their own |
| A human reads the cross-section | Timeline, diff, audit queue |
| Overlay many trees to fix a date | Overlay many runs to detect drift |
| An abnormal ring width means something happened | A suspicion-score outlier is where a human should look |

The nine principles that follow from this are on [Principles](principles.md).

## What we are building

```
User
 │
 ▼
[Manifest]  YAML — modules, roles, allowed flows, approval rules, retention
 │
 ▼
[Gateway]   LLM/MCP proxy · the single writer
 │  ├─ Flow check:      provenance tag propagation, schema enforcement, default-deny
 │  ├─ Privilege check: tool-call allowlist, monotonic narrowing
 │  └─ Approval routing: escalate to a human by risk tier
 │
 ▼
[Ring Log]  append-only · hash-chained · sealed (key ratchet) · anchorable
 │
 ▼
[Viewer]    timeline · diff · audit queue (top N%)
```

### Manifest — declaration

```yaml
modules:
  reader:  { role: quarantined, tools: [read_email, read_drive], can_call: [] }
  planner: { role: privileged,  tools: [],                       can_call: [reader, sender] }
  sender:  { role: gated,       tools: [send_email],             approve: always }

flows:
  reader -> planner: { schema: EmailSummary }        # structured values only
  planner -> sender: { require_provenance: [user, reader] }

audit:
  budget: { human_review: top 2% by suspicion }
  retain: 90d
```

### Gateway — enforcement

- OpenAI/Anthropic-compatible LLM proxy plus MCP proxy. Change the endpoint and it is attached.
- Every value carries a `{source, allowed_readers, module, ts}` tag that propagates.
- Violations are blocked or routed to the approval queue. Decisions are deterministic (schema validation, set comparison).

### Ring Log — history

- One event = one ring: `{seq, prev_hash, hash, seal, payload: {ts, run_id, module, action, sources, readers, decision, ...}}`. `hash = sha256(prev_hash + payload)`.
- A hash chain alone only catches *careless* edits: whoever can write the file can edit ring 7 and recompute every hash after it. Two cheap mechanisms close that gap, both stdlib-only:
  - **Seals (forward-secure key ratchet).** Each ring is sealed with `HMAC(k_i, hash)`; then `k_{i+1} = sha256(k_i)` and `k_i` is discarded. The root key `k_0` is printed once by `treering keygen` and stays with the auditor, not the agent. A key stolen at time *T* lets the attacker forge rings *after* *T* — never before, because those keys no longer exist anywhere. `treering verify --key` replays the ratchet from `k_0`.
  - **Anchors.** `treering anchor` emits `{seq, hash, ts}` for the head of the log. Keep it where the writer cannot reach — another directory, a git commit, another machine, later a transparency log. `verify --anchors` reports `MISMATCH` if the tail was rewritten and `MISSING` if it was truncated.
- The key file next to the log also records which ring it expects next; a log that is shorter than that is refused as out of step.

### Viewer — reading

- Timeline: click an entry to expand provenance, approvals, module versions.
- Diff: compare two execution paths for the same request.
- Audit queue: only the top N% by suspicion reach a human.

## Scope

### MVP (v0.1)

- [ ] Manifest schema + validator
- [x] Claude Code hook (`treering hook`): separate-process writer, observe-first, regex deny/ask
- [ ] Gateway: LLM proxy (OpenAI-compatible) + MCP proxy (stdio/HTTP)
- [ ] Provenance tag propagation + schema enforcement + default-deny flows
- [ ] Tool-call allowlist (JSON Schema)
- [x] Ring Log (JSONL, hash chain, forward-secure seals, anchors)
- [ ] CLI approval prompt
- [x] Minimal viewer (text timeline — `treering log`)
- [ ] Security/utility measurement on AgentDojo

### v0.2

- [ ] Audit budget and suspicion scoring (see [Detection](detection.md))
- [ ] Run diff
- [ ] Monotonic-narrowing check for policy updates (set comparison → SMT if needed)
- [ ] Web viewer
- [ ] Three templates (email assistant, code reviewer, research bot)

### Later — pushing the tree-ring analogy further

- [ ] **Heartwood / sapwood**: compress and seal old logs into an immutable archive; keep only recent logs hot
- [ ] **Knots**: mark points of human intervention so you can ask "what changed around the places a person touched?"
- [ ] **Cross-dating**: anonymously aggregate patterns across deployments sharing a Manifest. Only mine is off → compromise; all shift together → model update
- [ ] **Ring width**: record tokens, time, and call count per decision. A suddenly thick ring is a signal in itself
- [ ] Model lineage linkage (weight hash ↔ log entry)
- [ ] Publish anchors to a public transparency log (Sigstore / Rekor)
- [ ] Red-team the protocol with ControlArena
- [ ] Node editor (a UI over the Manifest)

### Out of scope

- Training or fine-tuning models
- Building our own injection classifier (existing ones plug in)
- Being a framework (we do not replace LangGraph etc.; we stand in front of it)
- Fully preventing steganographic collusion — we narrow channels and record; we do not claim to solve it

## Success criteria

- Attaches with zero lines of agent code changed
- AgentDojo: attack success rate < 5%, utility loss < 10 pp
- For any past action, answer "who, seeing what, under which policy, approved by whom" within 30 seconds
- Log tampering is detected
- Approval requests are under 10% of all tool calls

## Limitations

- Rings record **behavior**, not **intent**. A model's internal representations belong to other tools (SAE probes and the like).
- A perfect log means nothing if **nobody reads it**. That is why the audit budget is a principle.
- A tree cannot forge its own rings; software can. Seals and anchors make forgery *detectable*, not impossible: an attacker holding the current key can forge every ring from that moment on, and root can delete the file outright — only an anchor kept elsewhere reveals that. The recorder also still runs inside the agent process today; proxy mode (roadmap) moves it out, which is what makes the single-writer principle hold against a compromised agent.
- It is hard to verify that a module is genuinely "narrow." A fine-tune on top of broad pretraining keeps its latent capabilities.

How this relates to CaMeL, Progent, AI Control and the tool-call gateways is on [Related work](related-work.md).

## Open questions

1. How much utility is lost when only schemas pass? Which field designs minimize the loss?
2. Who assigns the suspicion score? What if the monitor model cannot be trusted either?
3. What is the real threshold for approval fatigue? At which prompt does a user click "always allow"?
4. Personal data in logs — how do 90-day retention and the right to erasure coexist?
5. How do we verify that a module is "narrow"?

## Next steps

1. Real LLM adapters for `Planner` / `Extractor` (OpenAI, Anthropic, local via structured output)
2. HTTP/MCP proxy mode so it attaches with zero agent-code changes
3. Audit budget: suspicion scoring and top-N% routing to humans
4. Run diff and drift detection
5. AgentDojo evaluation
