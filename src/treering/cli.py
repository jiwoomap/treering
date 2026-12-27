from __future__ import annotations

import argparse
import getpass
import json
import sys
from dataclasses import asdict
from pathlib import Path

from treering.hook import DEFAULT_LOG
from treering.manifest import ManifestError, load_manifest
from treering.ringlog import (
    RingLog,
    append_anchor,
    generate_root_key,
    init_key_file,
    key_file_for,
    load_anchors,
)
from treering.sealing import root_from_passphrase, seal_file_for
from treering.timeline import render_jsonl, render_runs, render_timeline

KEYGEN_HINT = "keep it somewhere the agent cannot read; you need it for 'treering verify --key'"


LOG_READERS = ("log", "verify", "anchor", "report", "summary", "graph", "insights", "suggest")


def _keygen(log_path: str) -> int:
    try:
        init_key_file(log_path, root := generate_root_key())
    except ValueError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1
    print(f"root key: {root.hex()}")
    print(KEYGEN_HINT)
    return 0


def _verify(args: argparse.Namespace) -> int:
    if not Path(args.path).exists():
        print(f"treering verify: no ring log at {args.path}", file=sys.stderr)
        return 1
    log = RingLog(args.path)
    bad = False

    ok, at = log.verify()
    bad |= not ok
    print(f"chain    {f'intact ({len(log)} rings)' if ok else f'TAMPERED at ring {at}'}")
    if log.torn:
        lines = "line" if log.torn == 1 else "lines"
        print(f"torn     {log.torn} {lines} cut short by an interrupted write, not counted")

    root = None
    if args.key:
        root = bytes.fromhex(args.key)
    elif args.key_file:
        root = bytes.fromhex(open(args.key_file, encoding="utf-8").read().strip())
    from_passphrase = False
    if root is None and seal_file_for(args.path).exists():
        if _is_person():
            root = root_from_passphrase(Path(args.path), getpass.getpass)
            from_passphrase = True
        else:
            print(
                "seals    not checked: run `treering verify` yourself; it asks for your passphrase"
            )
    elif root is None:
        print("seals    not checked (no --key): the chain alone misses a rewrite with new hashes")
    if root is not None:
        ok, at = log.verify_seals(root)
        bad |= not ok
        hint = " (or the passphrase is wrong)" if from_passphrase and at == 0 else ""
        print(f"seals    {'intact' if ok else f'BROKEN at ring {at}{hint}'}")

    if not args.anchors:
        print("anchors  not checked")
    else:
        results = log.check_anchors(load_anchors(args.anchors))
        problems = [(a, s) for a, s in results if s != "ok"]
        bad |= bool(problems)
        if not results:
            print("anchors  none found")
        elif not problems:
            print(f"anchors  {len(results)} checked, all match")
        else:
            a, s = problems[0]
            suffix = " (log truncated)" if s == "MISSING" else ""
            print(f"anchors  {s} at seq {a.seq}{suffix}")
    return 1 if bad else 0


def use_utf8_streams(windows: bool | None = None) -> None:
    """Read and write UTF-8 on Windows, whatever the console code page says.

    Agents and the sidebar talk to treering through pipes, and on Windows a pipe defaults
    to the ANSI code page (cp949 on Korean Windows, cp1252 elsewhere). The hook events
    and the JSON the sidebar reads are UTF-8, and the reports print symbols such as ⚠.
    """
    if not (sys.platform == "win32" if windows is None else windows):
        return
    for stream, encoding, errors in (
        (sys.stdin, "utf-8-sig", "strict"),
        (sys.stdout, "utf-8", "replace"),
        (sys.stderr, "utf-8", "replace"),
    ):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding=encoding, errors=errors)
            except (ValueError, OSError):
                continue


def main(argv: list[str] | None = None) -> int:
    use_utf8_streams()
    parser = argparse.ArgumentParser(prog="treering")
    sub = parser.add_subparsers(dest="cmd", required=True)

    v = sub.add_parser("validate", help="validate a manifest")
    v.add_argument("path")

    k = sub.add_parser("keygen", help="create a sealing key for a new ring log")
    k.add_argument("path", help="ring log path; the key file goes next to it")

    a = sub.add_parser("anchor", help="print the head of the log as an anchor")
    a.add_argument("path", nargs="?", help="ring log (default: the hook's log)")
    a.add_argument("--to", help="also append the anchor to this file")

    r = sub.add_parser("verify", help="verify chain, seals and anchors of a ring log")
    r.add_argument("path", nargs="?", help="ring log (default: the hook's log)")
    r.add_argument("--key", help="root key (hex) from 'treering keygen'")
    r.add_argument("--key-file", help="file containing the root key (hex)")
    r.add_argument("--anchors", help="anchors file written by 'treering anchor --to'")

    lg = sub.add_parser("log", help="show the ring log as a timeline")
    lg.add_argument("path", nargs="?", help="ring log (default: the hook's log)")
    lg.add_argument("-n", "--last", type=int, default=20, help="rings to show (0 = all)")
    lg.add_argument("--run", help="only rings of this run (prefix match)")
    lg.add_argument("--runs", action="store_true", help="list runs instead of rings")
    lg.add_argument("--json", action="store_true", help="emit rings as JSON lines")

    h = sub.add_parser("hook", help="Claude Code PreToolUse/PostToolUse hook: reads JSON on stdin")
    h.add_argument("--log", default=None, help=f"ring log path (default: {DEFAULT_LOG})")
    h.add_argument("--deny", action="append", default=[], help="regex; matching calls are denied")
    h.add_argument("--ask", action="append", default=[], help="regex; matching calls ask a human")
    h.add_argument("--module", default="claude-code", help="writer name recorded in each ring")
    h.add_argument("--policy", choices=["none", "default"], default="none", help="rule pack")
    h.add_argument("--disable", action="append", default=[], help="rule id to switch off")
    h.add_argument("--observe", action="store_true", help="log what rules would do; block nothing")

    i = sub.add_parser(
        "init", help="attach the hook to Claude Code, Codex, Grok Build and opencode"
    )
    i.add_argument(
        "--agent",
        choices=["auto", "claude", "codex", "opencode", "grok-build", "cursor", "all"],
        default="auto",
        help="which agent to attach to (default: every one found on this machine)",
    )
    i.add_argument(
        "--scope",
        choices=["user", "project"],
        default="user",
        help="user: all projects; project: only the current directory",
    )
    i.add_argument("--log", default=None, help="ring log path (default: ~/.treering/rings.jsonl)")
    i.add_argument(
        "--enforce", action="store_true", help="let rules deny and ask (default: log only)"
    )
    i.add_argument("--observe", action="store_true", help=argparse.SUPPRESS)
    i.add_argument("--disable", action="append", default=[], help="rule id to switch off")
    i.add_argument("--remove", action="store_true", help="detach the hook again")
    i.add_argument(
        "--no-sidebar", action="store_true", help="skip the Grok Build sidebar extension"
    )
    i.add_argument(
        "--no-notice",
        action="store_true",
        help="Claude Code: no line under the answer when there are new suggestions",
    )
    i.add_argument(
        "--no-statusline", action="store_true", help="Claude Code: leave the status line alone"
    )
    i.add_argument(
        "--no-history",
        action="store_true",
        help="do not read the agents' earlier sessions for `treering suggest`",
    )
    i.add_argument(
        "--os-notify",
        action="store_true",
        help="Claude Code: also show new suggestions as a system notification",
    )

    cu = sub.add_parser(
        "codex-usage", help="price Codex by what your own Codex account reports, or not"
    )
    switch = cu.add_mutually_exclusive_group()
    switch.add_argument("--on", action="store_true", help="ask Codex, over the network (default)")
    switch.add_argument("--off", action="store_true", help="stop, and forget what was fetched")

    sub.add_parser("rules", help="list the default policy pack")

    hi = sub.add_parser(
        "history", help="read the agents' earlier sessions so `suggest` works from day one"
    )
    hi.add_argument("--log", default=None, help="ring log (default: the hook's log)")
    hi.add_argument(
        "--agent",
        choices=["claude", "opencode", "grok-build", "all"],
        action="append",
        help="only this agent (repeatable; default: all)",
    )
    hi.add_argument("--days", type=int, default=30, help="look back this far (0: everything)")
    hi.add_argument("--clear", action="store_true", help="forget the imported sessions")

    rp = sub.add_parser("report", help="what the agent did: outside reads, rule hits, hosts, MCP")
    rp.add_argument("path", nargs="?", help="ring log (default: the hook's log)")
    rp.add_argument("--days", type=int, default=7, help="look back this far (0: the whole log)")
    rp.add_argument("--run", help="only this session id")

    sm = sub.add_parser(
        "summary", help="per request: what the agent read, changed, ran and tripped"
    )
    sm.add_argument("path", nargs="?", help="ring log (default: the hook's log)")
    sm.add_argument("--days", type=int, default=7, help="look back this far (0: the whole log)")
    sm.add_argument("--run", help="only this session id")
    sm.add_argument("--last", type=int, default=3, help="most recent sessions to show (0: all)")
    sm.add_argument("--json", action="store_true", help="machine-readable output")
    sm.add_argument("--oldest-first", action="store_true", help="oldest at the top")

    g = sub.add_parser("graph", help="each session as a git-style tree; trouble spots stand out")
    g.add_argument("path", nargs="?", help="ring log (default: the hook's log)")
    g.add_argument("--days", type=int, default=7, help="look back this far (0: the whole log)")
    g.add_argument("--run", help="only this session id")
    g.add_argument("--last", type=int, default=2, help="most recent sessions to show (0: all)")
    g.add_argument("--json", action="store_true", help="machine-readable output")
    g.add_argument("--oldest-first", action="store_true", help="oldest at the top")

    ins = sub.add_parser("insights", help="per-request call phase breakdown and friction diagnosis")
    ins.add_argument("path", nargs="?", help="ring log (default: the hook's log)")
    ins.add_argument("--days", type=int, default=7, help="look back this far (0: the whole log)")
    ins.add_argument("--run", help="only this session id")
    ins.add_argument("--last", type=int, default=3, help="most recent sessions to show (0: all)")
    ins.add_argument("--json", action="store_true", help="machine-readable output")
    ins.add_argument(
        "--with-versions",
        action="store_true",
        help="include harness and skill version rollup in JSON output",
    )
    ins.add_argument("--oldest-first", action="store_true", help="oldest at the top")

    sg = sub.add_parser("suggest", help="skills drafted from command sequences that repeat")
    sg.add_argument("path", nargs="?", help="ring log (default: the hook's log)")
    sg.add_argument("--days", type=int, default=30, help="look back this far (0: the whole log)")
    sg.add_argument("--min-sessions", type=int, default=3, help="sessions a sequence must be in")
    sg.add_argument("--limit", type=int, default=5, help="suggestions to show (0: all)")
    sg.add_argument("--json", action="store_true", help="machine-readable output")
    sg.add_argument("--show", metavar="ID", help="print the draft file of one suggestion")
    sg.add_argument("--accept", metavar="ID", help="write the draft of one suggestion")
    sg.add_argument("--to", help="with --accept: skills folder to write into")
    sg.add_argument(
        "--apply",
        metavar="ID",
        help="apply a skill fix's diff as shown (only adds lines), like `git apply`",
    )
    sg.add_argument("--dismiss", metavar="ID", help="stop showing a suggestion")
    onoff = sg.add_mutually_exclusive_group()
    onoff.add_argument(
        "--off", action="store_true", help="stop telling me: no notification, badge or notice"
    )
    onoff.add_argument("--on", action="store_true", help="tell me about suggestions again")

    nt = sub.add_parser(
        "notice", help="Stop hook: a line for the person (not the agent) on new suggestions"
    )
    nt.add_argument("--log", default=None, help="ring log (default: the hook's log)")
    nt.add_argument("--os", action="store_true", help="also show a system notification")

    st = sub.add_parser("statusline", help="Claude Code status line: open suggestion count")
    st.add_argument("--log", default=None, help="ring log (default: the hook's log)")
    st.add_argument("--wrap", help="your own status line command; its output comes first")
    st.add_argument("--plain", action="store_true", help="no colour")

    sl = sub.add_parser("seal", help="turn sealing on with a passphrase; a person must run it")
    sl.add_argument("path", nargs="?", help="ring log (default: the hook's log)")

    pr = sub.add_parser("protect", help="make the log append-only so it cannot be deleted")
    pr.add_argument("path", nargs="?", help="ring log (default: the hook's log)")
    pr.add_argument("--off", action="store_true", help="lift the protection again")

    sb = sub.add_parser("sidebar", help="install the sidebar into VS Code and Grok Build")
    sb.add_argument("--remove", action="store_true", help="uninstall it again")

    u = sub.add_parser("ui", help="full-screen dashboard: live calls, flagged calls, totals")
    u.add_argument("path", nargs="?", help="ring log (default: the hook's log)")

    w = sub.add_parser("watch", help="follow the log live; flagged calls stand out")
    w.add_argument("path", nargs="?", help="ring log (default: the hook's log)")
    w.add_argument("--flagged", action="store_true", help="only calls a rule flagged")
    w.add_argument("--last", type=int, default=10, help="show this many earlier calls first")

    d = sub.add_parser("demo", help="run the meeting-notes demo")
    d.add_argument("--log", help="persist rings here (.jsonl); creates a sealing key if missing")
    d.add_argument("--hook", action="store_true", help="show the coding-agent hook instead")
    d.add_argument("--pace", type=float, default=0.0, help="seconds between steps of --hook")

    args = parser.parse_args(argv)
    if args.cmd in LOG_READERS and args.path is None:
        from treering.history import history_file

        earlier = args.cmd == "suggest" and history_file(DEFAULT_LOG).exists()
        if not DEFAULT_LOG.exists() and not earlier:
            print(
                f"treering {args.cmd}: no ring log at {DEFAULT_LOG}; run `treering init` first",
                file=sys.stderr,
            )
            return 1
        args.path = str(DEFAULT_LOG)
    if args.cmd == "demo" and args.hook:
        if args.log:
            parser.error("demo --hook uses a throwaway log; drop --log")
        from treering.hookdemo import main as hook_demo

        return hook_demo(pace=args.pace)

    if args.cmd == "validate":
        try:
            m = load_manifest(args.path)
        except ManifestError as e:
            print(f"INVALID\n{e}", file=sys.stderr)
            return 1
        print(f"OK  {len(m.modules)} modules, {len(m.flows)} flows, privileged={m.privileged()}")
        return 0

    if args.cmd == "keygen":
        if not _is_person():
            from treering.sealing import HUMAN_ONLY

            print(HUMAN_ONLY, file=sys.stderr)
            return 2
        return _keygen(args.path)
    if args.cmd == "hook":
        return _hook(args)
    if args.cmd in ("notice", "statusline"):
        from treering import notice

        log = Path(args.log).expanduser() if args.log else DEFAULT_LOG
        if args.cmd == "notice":
            return notice.run_notice(log, args.os)
        return notice.run_statusline(log, args.wrap, args.plain)
    if args.cmd == "init":
        return _init(args)
    if args.cmd == "history":
        return _history(args)
    if args.cmd == "watch":
        return _watch(args)
    if args.cmd == "seal":
        return _seal(args)
    if args.cmd == "protect":
        return _protect(args)
    if args.cmd == "sidebar":
        return _sidebar(args)
    if args.cmd == "ui":
        return _ui(args)
    if args.cmd == "codex-usage":
        return _codex_usage(args)
    if args.cmd == "rules":
        from treering.policy import DEFAULT_RULES

        for rule in DEFAULT_RULES:
            print(f"{rule.id:<18} {rule.decision:<5} {rule.why}")
        return 0

    try:
        if args.cmd == "verify":
            return _verify(args)
        if args.cmd == "anchor":
            anchor = RingLog(args.path).anchor()
            if args.to:
                append_anchor(args.to, anchor)
            print(json.dumps(asdict(anchor), sort_keys=True))
            return 0
        if args.cmd == "log":
            return _show_log(args)
        if args.cmd == "graph":
            from treering.graph import graph_data, render_graph

            log = RingLog(args.path)
            ok, at = log.verify()
            integrity = {"chain_ok": ok, "tampered_at": at, "rings": len(log)}
            scope = (log.rings(), args.days, args.run, args.last)
            if args.json:
                print(json.dumps(graph_data(*scope, integrity, not args.oldest_first)))
            else:
                colour = sys.stdout.isatty()
                print(render_graph(*scope, colour, integrity, not args.oldest_first))
            return 0
        if args.cmd == "summary":
            from treering.summary import render_summary, summarize

            scope = (RingLog(args.path).rings(), args.days, args.run, args.last)
            sessions = summarize(*scope, not args.oldest_first)
            print(json.dumps(sessions, indent=2) if args.json else render_summary(sessions))
            return 0
        if args.cmd == "insights":
            from treering.context import version_stats
            from treering.insights import insights_data, render_insights

            scope = (RingLog(args.path).rings(), args.days, args.run, args.last)
            if args.json:
                sessions = insights_data(*scope, not args.oldest_first)
                if args.with_versions:
                    out = {"sessions": sessions, "versions": version_stats(sessions)}
                else:
                    out = sessions
                print(json.dumps(out, indent=2))
            else:
                colour = sys.stdout.isatty()
                print(render_insights(*scope, colour, not args.oldest_first))
            return 0
        if args.cmd == "suggest":
            return _suggest(args)
        if args.cmd == "report":
            from treering.report import render_report

            print(render_report(RingLog(args.path).rings(), args.days, args.run))
            return 0
    except ValueError as e:
        print(f"CORRUPT: {e}", file=sys.stderr)
        return 1

    from treering.demo import main as demo

    if args.log and not key_file_for(args.log).exists():
        _keygen(args.log)
    demo(log_path=args.log)
    return 0


def _suggest(args: argparse.Namespace) -> int:
    from treering.history import suggest_rings
    from treering.notice import is_off, set_off, settled
    from treering.suggest import (
        HandEdited,
        Stale,
        accept,
        apply_command,
        apply_fix,
        dismiss,
        find_suggestion,
        render_suggestions,
        state_file,
        suggest,
    )

    if args.to and not args.accept:
        print("treering suggest: --to goes with --accept", file=sys.stderr)
        return 2
    if args.off or args.on:
        set_off(state_file(args.path), args.off)
        print(
            "suggestions off: no notification, badge or notice; `treering suggest` still works"
            if args.off
            else "suggestions on"
        )
        return 0
    picking = args.show or args.accept or args.apply or args.dismiss
    limit = 0 if picking else args.limit
    dirs = [Path(args.to)] if args.to else None
    state = state_file(args.path)
    rings, earlier = suggest_rings(args.path)
    data = suggest(rings, args.days, args.min_sessions, limit, dirs, state)
    data["off"] = is_off(state)
    data["imported_sessions"] = earlier
    if not picking:
        print(json.dumps(data, indent=2) if args.json else render_suggestions(data))
        if data["off"] and not args.json:
            print("\nSuggestions are off: nothing tells you about them. `--on` turns them on.")
        return 0
    found = find_suggestion(data, picking)
    if found is None:
        hint = " (a skill you kept may already cover it)" if data.get("already_kept") else ""
        print(f"treering suggest: no single suggestion matches '{picking}'{hint}", file=sys.stderr)
        return 1
    if args.dismiss:
        dismiss(state, found["id"])
        print(f"dismissed {found['id']}; it will not be shown again")
        return 0
    if args.apply:
        try:
            path = apply_fix(found)
        except (Stale, ValueError, OSError) as e:
            print(f"refused: {e}", file=sys.stderr)
            return 1
        settled(Path(args.path), found["id"])
        print(f"updated {path}")
        return 0
    if args.show:
        if args.json:
            print(json.dumps(found, indent=2))
        elif found["kind"] == "hook":
            print(_paint_diff(_hook_text(found)), end="")
        elif found["kind"] == "rule":
            print(_paint_diff(_rule_text(found)), end="")
        elif found["kind"] == "poll":
            print(f"# {found['target']}\n{found['draft']}\n# {found['script_target']}")
            print(found["script"], end="")
        else:
            print(_paint_diff(found.get("diff") or found["draft"]), end="")
        return 0
    from treering.init import InitError

    try:
        path = accept(found, args.to)
    except HandEdited as e:
        print(_paint_diff(found.get("diff", "")), end="")
        print(f"refused: {e}", file=sys.stderr)
        if found.get("root"):
            print(f"apply it: {apply_command(found)}", file=sys.stderr)
        return 1
    except FileExistsError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1
    except InitError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1
    settled(Path(args.path), found["id"])
    if found["kind"] == "hook":
        on = found.get("turned_on")
        how = f"turned it on in {on}" if on else "it was already on in this project's settings"
        print(f"wrote {path}; {how}")
        print(_hook_text(found, script=False, settings=False), end="")
        return 0
    if found["kind"] == "poll":
        script = path.parent / Path(found["script_target"]).name
        print(f"wrote {path} and {script}; the agent can use it as /{found['name']}")
        return 0
    updated = found["kind"] == "fix" or found.get("status") == "update"
    print(f"{'updated' if updated else 'wrote'} {path}")
    return 0


def _paint_diff(text: str) -> str:
    """Colour diff lines on a terminal; piped output (to `git apply`) stays plain."""
    if not sys.stdout.isatty():
        return text
    out = []
    for line in text.splitlines(keepends=True):
        if line.startswith(("+++", "---")):
            out.append(f"\033[1m{line.rstrip(chr(10))}\033[0m\n")
        elif line.startswith("+"):
            out.append(f"\033[32m{line.rstrip(chr(10))}\033[0m\n")
        elif line.startswith("-"):
            out.append(f"\033[31m{line.rstrip(chr(10))}\033[0m\n")
        elif line.startswith("@@"):
            out.append(f"\033[36m{line.rstrip(chr(10))}\033[0m\n")
        else:
            out.append(line)
    return "".join(out)


def _hook_text(found: dict, script: bool = True, settings: bool = True) -> str:
    parts = []
    if script:
        parts.append(f"# {found['target']}\n{found['draft']}")
    if settings:
        parts.append(
            f"# --accept adds this to {found.get('settings_target', '.claude/settings.local.json')}"
            " (what is there stays):\n" + found["settings"]
        )
    parts.append(
        "# and this rule to CLAUDE.md, so the checks do not run twice:\n" + found["rule_diff"]
    )
    return "\n".join(parts)


def _rule_text(found: dict) -> str:
    return (
        f"# --accept writes {found['target']}:\n{found['draft']}\n"
        f"# or, instead, add this line to {found['claude_md']} yourself"
        " (`--show <id> | git apply` from that folder):\n" + found["rule_diff"]
    )


def _is_person() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _seal(args: argparse.Namespace) -> int:
    from treering import sealing

    if not _is_person():
        print(sealing.HUMAN_ONLY, file=sys.stderr)
        return 2
    try:
        lines = sealing.seal(Path(args.path) if args.path else DEFAULT_LOG, getpass.getpass)
    except sealing.SealError as e:
        print(f"treering seal: {e}", file=sys.stderr)
        return 1
    print("\n".join(lines))
    return 0


def _protect(args: argparse.Namespace) -> int:
    from treering import protect, sealing

    if not _is_person():
        print(sealing.HUMAN_ONLY.replace("treering seal", "treering protect"), file=sys.stderr)
        return 2
    default = protect.invoking_user_home() / ".treering" / "rings.jsonl"
    path = Path(args.path) if args.path else default
    try:
        lines = protect.unprotect(path) if args.off else protect.protect(path)
    except (protect.ProtectError, OSError) as e:
        print(f"treering protect: {e}", file=sys.stderr)
        return 1
    print("\n".join(lines))
    return 0


def _codex_usage(args: argparse.Namespace) -> int:
    from treering import codex_usage

    if args.on and not codex_usage.binaries():
        print("treering codex-usage: Codex was not found on this machine", file=sys.stderr)
        return 1
    if args.on or args.off:
        codex_usage.set_on(args.on)
    if codex_usage.is_on():
        print(
            "codex-usage on: Codex costs come from your Codex account, asked through Codex's own "
            "sign-in\nuntil it answers, and for what it does not know, they are estimated (~)"
        )
    else:
        print("codex-usage off: Codex costs are estimated from tokens at OpenAI's API prices")
    return 0


def _sidebar(args: argparse.Namespace) -> int:
    from treering import sidebar

    lines = sidebar.remove_everywhere() if args.remove else sidebar.install_everywhere()
    if not lines:
        print(
            "treering sidebar: found neither VS Code's `code` nor Grok Build's command-line tool; "
            "install it from the editor's Command Palette (search for Shell Command)",
            file=sys.stderr,
        )
        return 1
    print("\n".join(lines))
    return 0


def _ui(args: argparse.Namespace) -> int:
    path = Path(args.path) if args.path else DEFAULT_LOG
    try:
        from treering.tui import run

        run(path)
    except ImportError:
        print(
            "treering ui needs curses (on Windows: pip install windows-curses);"
            " showing `treering watch` instead",
            file=sys.stderr,
        )
        return _watch(argparse.Namespace(path=args.path, flagged=False, last=10))
    except KeyboardInterrupt:
        pass
    return 0


def _watch(args: argparse.Namespace) -> int:
    from treering.watch import follow

    path = Path(args.path) if args.path else DEFAULT_LOG
    print(f"watching {path} (Ctrl-C to stop)", file=sys.stderr)
    try:
        follow(path, args.flagged, args.last, color=sys.stdout.isatty())
    except KeyboardInterrupt:
        pass
    return 0


def _hook(args: argparse.Namespace) -> int:
    from treering.hook import main_from_stdin
    from treering.policy import select_rules

    log_path = Path(args.log) if args.log else DEFAULT_LOG
    try:
        rules = select_rules(args.disable) if args.policy == "default" else ()
    except ValueError as e:
        print(f"treering hook: {e}", file=sys.stderr)
        return 1
    return main_from_stdin(log_path, args.deny, args.ask, args.module, rules, args.observe)


def _init(args: argparse.Namespace) -> int:
    from treering import init
    from treering.policy import select_rules

    home = Path.home()
    plan = init.Plan(
        home=home,
        cwd=Path.cwd(),
        scope=args.scope,
        log=Path(args.log).expanduser().resolve() if args.log else None,
        observe=not args.enforce,
        sidebar=not args.no_sidebar,
        disable=args.disable,
        notice=not args.no_notice,
        statusline=not args.no_statusline,
        os_notify=args.os_notify,
    )
    agents = {
        "auto": init.detect_agents(home),
        "all": ["claude", "codex", "opencode", "grok-build"],
    }.get(args.agent, [args.agent])
    try:
        select_rules(args.disable)
        if not agents:
            raise init.InitError(
                "found no Claude Code, Codex, opencode or Grok Build; pass --agent"
            )
        lines = init.run(plan, agents, remove=args.remove)
    except (init.InitError, ValueError) as e:
        print(f"treering init: {e}", file=sys.stderr)
        return 1
    if not args.remove and not args.no_history:
        from treering.history import import_history, render_import

        try:
            lines.insert(-1, render_import(import_history(plan.log_path, agents)))
        except OSError as e:
            lines.insert(-1, f"history   not read: {e}")
    print("\n".join(lines))
    return 0


def _history(args: argparse.Namespace) -> int:
    from treering.history import AGENTS, history_file, import_history, render_import

    log = Path(args.log).expanduser() if args.log else DEFAULT_LOG
    if args.clear:
        target = history_file(log)
        target.unlink(missing_ok=True)
        print(f"history   removed {target}")
        return 0
    agents = AGENTS if not args.agent or "all" in args.agent else args.agent
    try:
        result = import_history(log, agents, args.days)
    except (OSError, ValueError) as e:
        print(f"treering history: {e}", file=sys.stderr)
        return 1
    print(render_import(result))
    if result["sessions"]:
        print("Run `treering suggest` to see what repeats in them.")
    return 0


def _show_log(args: argparse.Namespace) -> int:
    log = RingLog(args.path)
    if args.runs:
        print(render_runs(log.runs()))
        return 0
    n = None if args.run or args.last == 0 else args.last
    rings = log.tail(n, run_id=args.run)
    print(render_jsonl(rings) if args.json else render_timeline(rings))
    ok, bad = log.verify()
    if not ok:
        print(f"\nWARNING: chain TAMPERED at ring {bad}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
