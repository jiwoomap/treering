"""Instructions a person keeps typing again: rules for CLAUDE.md or `.claude/rules`, or skills.

A person who opens a new session and writes "answer in Korean", "use pnpm, not npm" or
"before you open a PR, run lint and fix the CHANGELOG" each time pays for it in typing and in
tokens. The prompts are in the ring log, so TreeRing can see the same sentence come back in
several sessions. A short instruction becomes a rule file in `.claude/rules/` (or a line in
`CLAUDE.md`, shown, never written). An instruction that lists steps becomes a skill.
See docs/suggest.md, "Instructions you repeat".
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from treering.ringlog import Ring
from treering.summary import agent_of

SIMILAR = 0.85  # SequenceMatcher ratio for two wordings of one instruction
MIN_CHARS = 6
MAX_CHARS = 160
PROMPT_LIMIT = 200  # hook.SUMMARY_LIMIT: prompts are stored cut to this length
RULE_MARKER = "<!-- treering suggest "

# Replies that move a conversation on: they repeat, but they are no instruction.
ACK = frozenset(
    {
        "ok", "okay", "yes", "yep", "yeah", "no", "nope", "sure", "thanks", "thank", "you",
        "please", "go", "on", "ahead", "continue", "keep", "going", "do", "it", "that", "this",
        "sounds", "good", "great", "nice", "lgtm", "looks", "fine", "done", "next", "again",
        "응", "ㅇㅇ", "네", "예", "좋아", "좋아요", "그래", "계속", "계속해", "계속해줘", "고마워",
        "감사", "감사합니다", "진행", "진행해", "진행해줘", "해줘", "해", "부탁해", "다음", "ㄱㄱ",
    }
)  # fmt: skip
_LIST_ITEM = re.compile(r"^\s*(?:\d+[.)]|[-*•])\s+(.*\S)\s*$")
# A sentence ends at its punctuation, or, in Korean typed without it, after a request
# ending such as 해줘 or 해요.
_SENTENCE = re.compile(r"(?<=[.!?。！？])\s+|(?<=[가-힣][줘요])\s+")
_INLINE_ITEM = re.compile(r"(?:^|(?<=\s))(\d+)[.)]\s+")
_WORD = re.compile(r"\w+")
_TAG = re.compile(r"<[^>]+>")
# Words that say one step comes after another. Without one, a sentence is a rule.
_SEQUENCE = re.compile(
    r"(?:\bthen\b|\bafter that\b|\bafterwards\b|\bbefore\b|\bafter\b|->|→|=>|"
    r"한\s?다음|한\s?뒤|고\s?나서|그\s?다음|다음에|후에|전에)",
    re.I,
)
_BEFORE = re.compile(r"^(?:before\s+(?P<a>.+?),\s*(?P<b>.+)|(?P<c>.+?)\s*전에\s+(?P<d>.+))$", re.I)
_STEP_SPLIT = re.compile(
    r"\s*(?:,\s*)?(?:\band then\b|\bthen\b|\bafter that\b|\bafterwards\b|\band\b|->|→|=>|;)\s*"
    r"|(?<=한)\s?(?:다음에?|뒤에?)\s+|(?<=고)\s?나서\s+|\s*그\s?다음에?\s+"
    r"|(?<=[가-힣]고)\s+(?=\S)|(?<=,)\s+",
    re.I,
)
_SLUG_BAD = re.compile(r"[^a-z0-9-]+")

# Requests whose wording changes each time but whose meaning does not. They count even when
# they are the whole request, so each pattern takes only the request itself, not talk about it.
_KO_ASK = r"(?:\s?(?:줘|주세요|줄래|주라|달라|봐|라)|(?=\s*(?:$|[.!~])))"
INTENTS: tuple[dict[str, Any], ...] = (
    {
        "key": "plain-answers",
        "name": "plain-answers",
        "pattern": re.compile(
            r"(?:쉽게|쉬운\s?말로|간단하게|간단히|간략하게|간략히|짧게)(?:\s+\S+){0,2}?\s*"
            r"(?:알려|(?:설명|말|답|대답|얘기|이야기|요약)\s?해)" + _KO_ASK + r"|"
            r"(?:알기|이해하기|읽기)\s?쉽게\s*(?:좀\s*)?써" + _KO_ASK + r"|"
            r"(?:간단하게|간단히|짧게)\s*몇\s?줄(?:만|로)|"
            r"\b(?:explain|answer|tell me|describe)\b(?:\s+\S+){0,4}?\s+"
            r"(?:simply|briefly|in (?:simple|plain) (?:terms|words|english|language))\b|"
            r"\bkeep (?:it|your answers?|the answers?|answers) (?:short|simple|brief)\b",
            re.I,
        ),
    },
    {
        # Always a skill, never a rule: a rule would have the agent push without being asked.
        "key": "commit-push",
        "name": "commit-push",
        "pattern": re.compile(
            r"커밋\s*(?:을|를)?\s*(?:하고|이랑|과|및|후에?|한\s?(?:다음|뒤)에?|[,/&+])?\s*"
            r"푸[시쉬]\s*(?:를|까지|도)?\s*(?:좀\s*)?"
            r"(?:해"
            + _KO_ASK
            + r"|하자|하고(?!\s*있)|부탁(?:해요?|드려요)?|ㄱ+|(?=\s*(?:$|[.!~])))|"
            r"\bcommit\b(?:\s+(?:it|this|that|them|all|everything|(?:the|your|my) changes))?"
            r"\s*(?:,?\s*(?:and|then|and then)\s|[,&+/]|\s)\s*push\b",
            re.I,
        ),
        "steps": {"ko": ["커밋", "푸시"], "en": ["commit", "push"]},
        "note": "Use it only when the person asks to commit and push. "
        "Commit only the files this work changed.",
    },
)
_NEGATED = re.compile(
    r"지\s?(?:마|말|않)|말고|금지|안\s?(?:돼|되|했)|"
    r"\b(?:don['’]?t|do not|didn['’]?t|never|without|not|avoid|skip)\b|"
    r"\bno\s+(?=commit|push|git\b)",
    re.I,
)
_ASKING = re.compile(r"줄래|주세요|\b(?:can|could|would|will) you\b", re.I)
# How older rings, without `prompt_from`, show a prompt that a harness or another agent sent.
_NOT_TYPED = (
    "<relay",
    "<task-notification",
    "<agent-message",
    "[task",
    "[monitor]",
    "[coordinator",
)
_HANGUL = re.compile(r"[가-힣]")


def normalize(text: str) -> str:
    """One wording as it is compared: case, quotes, spacing and end punctuation left out."""
    text = text.replace("`", "").replace('"', "").replace("'", "")
    text = " ".join(text.casefold().split())
    return text.strip(" .,!?;:。！？~")


def _is_instruction(text: str) -> bool:
    norm = normalize(text)
    if not MIN_CHARS <= len(norm) <= MAX_CHARS:
        return False
    words = _WORD.findall(norm)
    if len(words) < 2:
        return False
    return not all(w in ACK for w in words)


def _lines(prompt: str) -> list[str]:
    text = _inline_lists(_TAG.sub(" ", prompt))
    if text.lstrip().startswith("/"):
        return []  # a slash command: the skill or command already exists
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(prompt) >= PROMPT_LIMIT and lines:
        # The stored prompt was cut: its last sentence is not whole.
        last = _SENTENCE.split(lines[-1].strip())
        lines[-1] = " ".join(last[:-1])
    return lines


def _intent_in(sentence: str) -> tuple[dict[str, Any], str] | None:
    """The known request a sentence makes, and the words that make it."""
    if len(sentence) > MAX_CHARS or _NEGATED.search(sentence):
        return None
    if sentence.rstrip().endswith("?") and not _ASKING.search(sentence):
        return None  # "커밋 푸시 했어?" asks about it, it does not ask for it
    for intent in INTENTS:
        m = intent["pattern"].search(sentence)
        if m:
            return intent, " ".join(m.group(0).split()).strip(" ,.!~")
    return None


def intents(prompt: str) -> list[dict[str, Any]]:
    """The known requests in a prompt, also when one is the whole prompt."""
    out = []
    for line in _lines(prompt):
        for sentence in _SENTENCE.split(line.strip()):
            hit = _intent_in(sentence)
            if hit is None:
                continue
            intent, words = hit
            steps = intent.get("steps", {}).get("ko" if _HANGUL.search(words) else "en")
            out.append({"text": words, "steps": steps or [words], "intent": intent})
    return out


def _is_intent(unit: dict[str, Any]) -> bool:
    """A sentence that says little more than a known request is counted as that request."""
    hit = _intent_in(unit["text"])
    if hit is None or len(unit["steps"]) > 2:
        return False
    return len(normalize(hit[1])) >= 0.6 * len(normalize(unit["text"]))


def units(prompt: str) -> list[dict[str, Any]]:
    """The instructions one prompt holds: each sentence, and each list of 2+ items as one."""
    lines = _lines(prompt)
    out: list[dict[str, Any]] = []
    items: list[str] = []

    def flush() -> None:
        if len(items) >= 2:
            joined = "; ".join(items)
            if MIN_CHARS <= len(normalize(joined)) <= MAX_CHARS * 2:
                out.append({"text": joined, "steps": list(items)})
        elif items and _is_instruction(items[0]):
            out.append({"text": items[0], "steps": steps_in(items[0])})
        items.clear()

    for line in lines:
        m = _LIST_ITEM.match(line)
        if m:
            items.append(m.group(1).strip())
            continue
        flush()
        for sentence in _SENTENCE.split(line.strip()):
            sentence = sentence.strip().rstrip(".。")
            if sentence and _is_instruction(sentence):
                out.append({"text": sentence, "steps": steps_in(sentence)})
    flush()
    if len(out) == 1 and len(out[0]["steps"]) < 2:
        # A prompt that is one short sentence is the request itself ("ship it", "run the
        # tests"), not an instruction added to one.
        return []
    return out


def _inline_lists(text: str) -> str:
    """The log keeps a prompt on one line: "1. a 2. b 3. c" back on lines of their own."""
    if "\n" in text.strip():
        return text
    marks = list(_INLINE_ITEM.finditer(text))
    numbers = [int(m.group(1)) for m in marks]
    if len(marks) < 2 or numbers != list(range(1, len(marks) + 1)):
        return text
    out, last = [], 0
    for m in marks:
        out.append(text[last : m.start()].rstrip())
        last = m.start()
    out.append(text[last:])
    return "\n".join(p for p in out if p.strip())


def steps_in(sentence: str) -> list[str]:
    """The steps a sentence names in order, or one item when it names no sequence."""
    body = sentence.strip().rstrip(".!?。")
    if not _SEQUENCE.search(body):
        return [body]
    m = _BEFORE.match(body)
    if m:
        # "Before X, do Y" and "X 전에 Y": Y comes first.
        first, then = (m.group("b"), m.group("a")) if m.group("a") else (m.group("d"), m.group("c"))
        parts = _split_steps(first) + _split_steps(then)
    else:
        parts = _split_steps(body)
    parts = [p for p in parts if len(normalize(p)) >= 2]
    return parts if len(parts) >= 2 else [body]


def _split_steps(text: str) -> list[str]:
    parts = _STEP_SPLIT.split(text)
    return [p.strip(" ,;") for p in parts if p and p.strip(" ,;")]


def _typed(ring: Ring) -> bool:
    """A prompt a person wrote, as far as its ring tells."""
    if ring.action != "prompt":
        return False
    if ring.payload.get("prompt_from"):
        return ring.payload["prompt_from"] == "person"
    return not str(ring.payload.get("summary") or "").lstrip().startswith(_NOT_TYPED)


def _session_units(rings: list[Ring]) -> list[dict[str, Any]]:
    sessions: dict[str | None, dict[str, Any]] = {}
    for ring in rings:
        if not _typed(ring):
            continue
        prompt = str(ring.payload.get("summary") or "")
        session = sessions.setdefault(
            ring.run_id,
            {"run": ring.run_id, "agent": agent_of(ring), "prompts": 0, "units": []},
        )
        for unit in [u for u in units(prompt) if not _is_intent(u)] + intents(prompt):
            unit.update(
                ts=ring.ts,
                cwd=str(ring.payload.get("cwd") or ""),
                first=session["prompts"] == 0,
            )
            session["units"].append(unit)
        session["prompts"] += 1
    return list(sessions.values())


def _bigrams(text: str) -> set[str]:
    return {text[i : i + 2] for i in range(len(text) - 1)} or {text}


_DIGITS = re.compile(r"\d+")


def _core(text: str) -> str:
    """The wording without polite filler: "answer in korean, please" -> "answer in korean"."""
    return " ".join(w for w in _WORD.findall(text) if w not in ACK) or text


def similar(a: str, b: str) -> bool:
    """Two wordings of one instruction. Numbers must match: "fix issue 12" and "fix issue 13"
    are two requests, not one instruction."""
    if a == b:
        return True
    if _DIGITS.findall(a) != _DIGITS.findall(b):
        return False
    a, b = _core(a), _core(b)
    if a == b:
        return True
    if min(len(a), len(b)) / max(len(a), len(b)) < 0.6:
        return False
    ba, bb = _bigrams(a), _bigrams(b)
    if len(ba & bb) / len(ba | bb) < 0.35:
        return False
    return SequenceMatcher(None, a, b, autojunk=False).ratio() >= SIMILAR


def find_repeats(rings: list[Ring], min_sessions: int) -> list[dict[str, Any]]:
    """Instructions a person wrote in `min_sessions` or more sessions, most sessions first.

    Older rings do not say who wrote a prompt; Claude Code's transcripts do. They are read
    only for the sessions of an instruction that would be suggested."""
    from treering.history import sent_by_agents

    rings = [r for r in rings if _typed(r)]
    unsure = {
        r.run_id for r in rings if not r.payload.get("prompt_from") and agent_of(r) == "claude-code"
    }
    while True:
        found = _repeats(rings, min_sessions)
        look = unsure & {s["run"] for f in found for s in f["sessions"]}
        if not look:
            return found
        unsure -= look
        sent = {run: sent_by_agents(run) for run in look}
        rings = [
            r
            for r in rings
            if r.payload.get("prompt_from")
            or r.payload.get("input_hash") not in sent.get(r.run_id, ())
        ]


def _repeats(rings: list[Ring], min_sessions: int) -> list[dict[str, Any]]:
    clusters: list[dict[str, Any]] = []
    for session in _session_units(rings):
        for unit in session["units"]:
            norm = normalize(unit["text"])
            intent = unit.get("intent")
            cluster = next(
                (
                    c
                    for c in clusters
                    if c["intent"] is intent and (intent or similar(c["norm"], norm))
                ),
                None,
            )
            if cluster is None:
                cluster = {
                    "norm": norm,
                    "intent": intent,
                    "wordings": Counter(),
                    "steps": {},
                    "sessions": {},
                }
                clusters.append(cluster)
            cluster["wordings"][unit["text"]] += 1
            cluster["steps"].setdefault(unit["text"], unit["steps"])
            seen = cluster["sessions"].get(session["run"])
            if seen is None:
                cluster["sessions"][session["run"]] = {
                    "run": session["run"],
                    "agent": session["agent"],
                    "start": unit["ts"],
                    "cwd": unit["cwd"],
                    "first": unit["first"],
                    "times": 1,
                }
            else:
                seen["times"] += 1
                seen["first"] = seen["first"] or unit["first"]
    found = []
    for c in clusters:
        if len(c["sessions"]) < min_sessions:
            continue
        text = c["wordings"].most_common(1)[0][0]
        runs = sorted(c["sessions"].values(), key=lambda s: s["start"])
        found.append(
            {
                "text": text,
                "norm": normalize(text),
                "steps": c["steps"][text],
                "intent": c["intent"],
                "wordings": [w for w, _ in c["wordings"].most_common(3)],
                "sessions": runs,
                "times": sum(s["times"] for s in runs),
                "at_start": sum(1 for s in runs if s["first"]),
            }
        )
    found.sort(key=lambda f: (len(f["sessions"]), f["at_start"], f["times"]), reverse=True)
    return found


def slug(text: str, fallback: str) -> str:
    words = [w for w in re.findall(r"[a-z0-9]+", text.casefold()) if w not in ACK]
    name = _SLUG_BAD.sub("-", "-".join(words[:4])).strip("-")
    return name[:48].rstrip("-") or fallback


def memory_files(cwd: str) -> list[Path]:
    """The files Claude Code reads as standing instructions for a session in this folder."""
    roots = [Path(cwd)] if cwd else []
    files: list[Path] = []
    for root in roots:
        files += [root / "CLAUDE.md", root / "CLAUDE.local.md", root / ".claude" / "CLAUDE.md"]
        files += sorted((root / ".claude" / "rules").glob("**/*.md"))
    home = Path("~/.claude").expanduser()
    files += [home / "CLAUDE.md", *sorted((home / "rules").glob("**/*.md"))]
    return [f for f in files if f.is_file()]


def _covered(
    norm: str, suggestion_id: str, files: list[Path], intent: dict[str, Any] | None = None
) -> bool:
    for path in files:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if f"{RULE_MARKER}{suggestion_id}" in text:
            return True
        flat = normalize(text)
        if norm in flat:
            return True
        for line in text.splitlines():
            line = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", line)
            if line.strip() and similar(norm, normalize(line)):
                return True
            hit = _intent_in(line) if intent else None
            if hit and hit[0] is intent:
                return True
    return False


def _scope(cwds: list[str]) -> tuple[str, Path]:
    """Where a rule or skill goes: the project when every session was in one folder."""
    if len(cwds) == 1 and cwds[0]:
        return "project", Path(cwds[0])
    return "user", Path("~")


def render_rule(s: dict[str, Any]) -> str:
    ev = s["evidence"]
    lines = [f"# {s['heading']}", "", f"- {s['text']}", ""]
    if len(ev["wordings"]) > 1:
        lines += ["Also written as:", ""]
        lines += [f"- {w}" for w in ev["wordings"][1:]]
        lines.append("")
    lines.append(
        f"{RULE_MARKER}{s['id']}: you wrote this in {ev['session_count']} sessions "
        f"({ev['at_start']} in the first request) between {ev['first']} and {ev['last']} -->"
    )
    return "\n".join(lines) + "\n"


HEADING = "## Standing instructions"


def with_rule(old: str, text: str) -> str:
    """CLAUDE.md with the line added under its "Standing instructions" heading, made if
    missing. Only adds lines, so the diff applies with `git apply`."""
    lines = old.splitlines()
    if HEADING in lines:
        head = lines.index(HEADING)
        at = head + 1
        while at < len(lines) and not lines[at].strip():
            at += 1
        bullets = at
        while at < len(lines) and lines[at].lstrip().startswith(("- ", "* ")):
            at += 1
        if at > bullets:
            lines[at:at] = [f"- {text}"]  # after the list already there
        else:
            lines[head + 1 : head + 1] = ["", f"- {text}"]
        return "\n".join(lines) + "\n"
    return old.rstrip("\n") + ("\n\n" if old.strip() else "") + f"{HEADING}\n\n- {text}\n"


def render_procedure(s: dict[str, Any]) -> str:
    from treering.suggest import MARKER_PREFIX, _body_sha

    ev = s["evidence"]
    name = s["name"]
    note = f"{s['note']} " if s.get("note") else ""
    lines = [
        "---",
        f"name: {name}",
        f"description: {s['text']}. {note}You wrote this in {ev['session_count']} sessions; "
        "edit this line to say when to use it.",
        "---",
        "",
        f"# {name}",
        "",
        f"You asked for these steps in {ev['session_count']} sessions between "
        f"{ev['first']} and {ev['last']}. They are in the order your request gave them; "
        "check it before you keep this skill.",
        "",
    ]
    lines += [f"{i}. {step}" for i, step in enumerate(s["steps"], 1)]
    lines += [
        "",
        "Stop at the first step that fails and report its output instead of going on.",
        "",
        "As you wrote it:",
        "",
    ]
    lines += [f"- {w}" for w in ev["wordings"]]
    lines.append("")
    body = "\n".join(lines) + "\n"
    meta = {"id": s["id"], "steps": s["steps"], "sha": _body_sha(body)}
    packed = base64.urlsafe_b64encode(json.dumps(meta).encode()).decode()
    marker = (
        f"{MARKER_PREFIX}{s['id']}: from your requests in {ev['session_count']} sessions; "
        f"meta {packed} -->"
    )
    return body + marker + "\n"


def instruction_suggestions(
    rings: list[Ring],
    min_sessions: int,
    limit: int = 0,
    skill_dirs: list[Path] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    """Rules, skills from instructions with steps, and how many repeats are already covered
    by a CLAUDE.md, a rules file or a skill."""
    from treering.skillfix import unified
    from treering.suggest import _day, kept_skills

    rules: list[dict[str, Any]] = []
    skills: list[dict[str, Any]] = []
    covered = 0
    for rep in find_repeats(rings, min_sessions):
        runs = rep["sessions"]
        cwds = sorted({s["cwd"] for s in runs})
        scope, root = _scope(cwds)
        procedure = len(rep["steps"]) >= 2
        intent = rep["intent"]
        # A known request keeps its id when another wording becomes the most common one.
        digest = hashlib.sha1((intent["key"] if intent else rep["norm"]).encode()).hexdigest()[:8]
        evidence = {
            "session_count": len(runs),
            "times": rep["times"],
            "at_start": rep["at_start"],
            "first": _day(runs[0]["start"]),
            "last": _day(runs[-1]["start"]),
            "cwds": cwds,
            "sessions": runs,
            "wordings": rep["wordings"],
        }
        if procedure:
            sid = "skill-" + (
                digest if intent else hashlib.sha1("\n".join(rep["steps"]).encode()).hexdigest()[:8]
            )
            dirs = skill_dirs or [root.expanduser() / ".claude" / "skills"]
            kept = kept_skills([*dirs, Path("~/.claude/skills")])
            if any(k["steps"] == rep["steps"] or k.get("id") == sid for k in kept):
                covered += 1
                continue
            if _covered(rep["norm"], sid, memory_files(cwds[0] if scope == "project" else "")):
                covered += 1
                continue
            if limit and len(skills) >= limit:
                continue
            name = intent["name"] if intent else slug(" ".join(rep["steps"]), f"steps-{digest[:4]}")
            base = dirs[0] if skill_dirs else (root / ".claude" / "skills")
            target = base / name / "SKILL.md"
            if intent and target.expanduser().exists():
                covered += 1  # a skill for this request is already there, whoever wrote it
                continue
            if target.expanduser().exists():
                name = f"{name}-2"
                target = base / name / "SKILL.md"
            s = {
                "id": sid,
                "kind": "skill",
                "source": "prompts",
                "status": "new",
                "name": name,
                "text": rep["text"],
                "steps": rep["steps"],
                "note": (intent or {}).get("note", ""),
                "scope": scope,
                "target": target.as_posix(),
                "evidence": {**evidence, "prompts": rep["wordings"]},
            }
            s["draft"] = render_procedure(s)
            skills.append(s)
            continue
        sid = f"rule-{digest}"
        files = memory_files(cwds[0] if scope == "project" else "")
        if _covered(rep["norm"], sid, files, intent):
            covered += 1
            continue
        if limit and len(rules) >= limit:
            continue
        name = intent["name"] if intent else slug(rep["text"], f"instruction-{digest[:4]}")
        rules_dir = root / ".claude" / "rules"
        target = rules_dir / f"{name}.md"
        if target.expanduser().exists():
            target = rules_dir / f"{name}-{digest[:4]}.md"
        claude_md = (root / "CLAUDE.md") if scope == "project" else Path("~/.claude/CLAUDE.md")
        md_path = claude_md.expanduser()
        old = md_path.read_text(encoding="utf-8") if md_path.is_file() else ""
        new = with_rule(old, rep["text"])
        s = {
            "id": sid,
            "kind": "rule",
            "name": name,
            "heading": "Standing instruction",
            "text": rep["text"],
            "scope": scope,
            "target": target.as_posix(),
            "root": root.as_posix(),
            "evidence": evidence,
            "claude_md": claude_md.as_posix(),
            "rule_diff": unified(old, new, md_path, md_path.parent),
        }
        s["draft"] = render_rule(s)
        rules.append(s)
    return rules, skills, covered
