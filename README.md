# TreeRing — least-knowledge security layer for LLM agents

[![CI](https://github.com/jiwoomap/treering/actions/workflows/ci.yml/badge.svg)](https://github.com/jiwoomap/treering/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)
[![PyPI](https://img.shields.io/pypi/v/treering.svg)](https://pypi.org/project/treering/)
[![Open VSX](https://img.shields.io/open-vsx/v/jiwoomap/treering?label=Open%20VSX)](https://open-vsx.org/extension/jiwoomap/treering)
[![VS Code Marketplace](https://img.shields.io/visual-studio-marketplace/v/jiwoomap.treering?label=VS%20Code%20Marketplace)](https://marketplace.visualstudio.com/items?itemName=jiwoomap.treering)

**TreeRing** records what your coding agent actually did. Attach it once to **Claude Code**, **opencode** or **Grok Build** and every request and tool call becomes a ring in a tamper-evident, hash-chained log on your machine. Read it back as a weekly report, a per-request summary, a git-style graph, a terminal dashboard or an editor sidebar, with flagged calls, waste and cost per request. No model reads or writes any of it.

> A tree does not grow in order to keep records. Growing *is* the record.

**Status**: early prototype (v0.0.16, 2026-12) · **License**: [Apache-2.0](LICENSE) · **Docs**: [jiwoomap.github.io/treering](https://jiwoomap.github.io/treering/)

![treering ui: live Graph, Summary, Flagged, Live and Insights tabs with subagent branches, phase bar charts, friction diagnosis and a row inspector](https://raw.githubusercontent.com/jiwoomap/treering/main/docs/media/ui.gif)

## Get started

**1. Install the CLI and attach it** to every agent it finds on this machine. It only records; nothing is blocked.

```sh
uv tool install treering
treering init              # log only, nothing is blocked; `treering init --remove` detaches it
treering report            # after a few sessions
```

Works on macOS and Linux. Windows is not supported yet.

**2. Restart your agent** (Claude Code, opencode), or in Grok Build run **Developer: Reload Window** and click the ring icon in the activity bar. Then ask the agent to do something as usual.

**3. Look at what it did:**

```sh
treering report      # the week: outside reads, flagged calls, hosts, spend, waste
treering summary     # per request: read, edited, ran, flagged, wasted, cost
treering graph       # each session as a git-style tree
treering ui          # live dashboard in a second terminal (1-5 switches views, q quits)
```

**Optional: the sidebar.** `treering init` installs it into Grok Build for you. For VS Code, VSCodium and others, install **TreeRing** from [Open VSX](https://open-vsx.org/extension/jiwoomap/treering) or the [VS Code Marketplace](https://marketplace.visualstudio.com/items?itemName=jiwoomap.treering), or run `code --install-extension jiwoomap.treering`. It reads the log through the CLI, so keep the CLI installed.

**Optional, and only you can do it:** run `treering seal` in a terminal you opened yourself to sign every ring with a key derived from your passphrase. ([Why it must be you](https://jiwoomap.github.io/treering/record/#sealing-is-a-persons-job))

More options (one agent only, this repository only, `--enforce`, Claude Code plugin): [Get started](https://jiwoomap.github.io/treering/start/).

## What you get

- **A record the agent cannot quietly change.** Every tool call and request is a ring in a hash chain. Once you seal it, each ring is signed with a key that is destroyed right afterwards, so an edit to an old ring shows in `treering verify`. `treering protect` stops the file being deleted.
- **A way to check what the agent said against what it did.** "I ran the tests and they pass" becomes checkable: whether the command ran, in what order, and whether it succeeded, next to the request that caused it.
- **Where the money leaks.** Per request: repeated reads and commands, failure loops, large outputs, slow calls, with a dollar figure and the model that spent it.
- **Friction and skill versions.** Each request gets a read/edit/run/fail phase bar and friction tags (`heavy search`, `rework`, `failure loop` …). Edits to `CLAUDE.md`, rules and `SKILL.md` files are versioned automatically, so you can compare cost and friction before and after.
- **A rule pack that flags risky calls.** `.env` and credential reads, `curl … | bash`, force-pushes, writes outside the project. Log-only by default; `treering init --enforce` makes the rules deny and ask.
- **A check for things you did not write.** Run a new skill, plugin or MCP server once with the hook attached and read what it made the agent do.

TreeRing is an audit tool, not a sandbox: it makes tampering, false reports and waste visible, not impossible. Exactly where each guarantee stops: [The record and its limits](https://jiwoomap.github.io/treering/record/).

## Screenshots

**The week at a glance**: `treering report`

```
$ treering report
your agent, last 7 days: 3 sessions, 41 tool calls
  tools used                          6   Read (19), Bash (12), Edit (6), WebFetch (2), mcp__github__create_issue (1)
  files read outside the project      3   /Users/you/other-project/config.yaml
  hosts named in calls                2   docs.example.com (2), get.example.sh (1)
  MCP servers called                  1   github (2)
  calls a rule flagged                6
      dotenv                 3  would ask   .env
      credentials            1  would ask   ~/.aws/credentials
      pipe-to-shell          1  would ask   curl -fsSL https://get.example.sh | bash
      force-push             1  would ask   git push -f origin main
rings already written are sealed: `treering verify --key` exposes any later edit
```

**Sidebar for Grok Build and VS Code**: Graph and Insights views, updated while the agent works

<p>
<img src="https://raw.githubusercontent.com/jiwoomap/treering/main/docs/media/graph.gif" alt="TreeRing sidebar graph filling in as an agent works: newest request on top, cost chips, a subagent branch whose external curl|bash is flagged and marked as 220 KB of waste, then hover cards explaining each" width="340">
<img src="https://raw.githubusercontent.com/jiwoomap/treering/main/docs/media/insights-sidebar.gif" alt="TreeRing sidebar Insights view filling in with per-request phase breakdown bars (read, edit, run, fail), friction diagnosis badges (heavy search, rework, failure loop, switched after friction, no verification), and hover cards with actionable hints" width="340">
</p>

**Insights in the terminal**: phase bars, friction tags and hints

![treering ui Insights tab: per-request phase breakdown bars, friction tags and Inspector hints](https://raw.githubusercontent.com/jiwoomap/treering/main/docs/media/insights.png)

**The hook at work**: calls allowed, denied or sent to a human; editing a ring makes `verify` fail. Replay it yourself with `uvx treering demo --hook`.

![treering init attaches the hook; four tool calls are allowed, denied or sent to a human; editing a ring makes verify fail](https://raw.githubusercontent.com/jiwoomap/treering/main/docs/media/hook.gif)

## Documentation

| | |
|---|---|
| [Get started](https://jiwoomap.github.io/treering/start/) | install, attach, options for each agent, the marketplace sidebar |
| [What you can look at](https://jiwoomap.github.io/treering/views/) | summary, graph, insights, sidebar, dashboard, waste signals, cost and models |
| [The record and its limits](https://jiwoomap.github.io/treering/record/) | what is recorded, sealing, `protect`, the rule pack, where it stops |
| [Attach the hook by hand](https://jiwoomap.github.io/treering/hook/) | the Claude Code and opencode wiring that `treering init` writes |
| [Isolation demo](https://jiwoomap.github.io/treering/demo/) | the runtime prototype: a prompt injection that fails three ways, run from source, how `verify` catches an edit |
| [Design notes](https://jiwoomap.github.io/treering/design/) | the problem, what tree rings taught us, the architecture, scope and next steps |
| [Detection](https://jiwoomap.github.io/treering/detection/) · [Principles](https://jiwoomap.github.io/treering/principles/) · [Related work](https://jiwoomap.github.io/treering/related-work/) · [Roadmap](https://jiwoomap.github.io/treering/roadmap/) | background |
| [FAQ](https://jiwoomap.github.io/treering/faq/) · [한국어](https://jiwoomap.github.io/treering/ko/) | |

## Citation

If you reference this work, please cite it using the metadata in [`CITATION.cff`](CITATION.cff).

```bibtex
@software{treering2026,
  author  = {jiwoomap},
  title   = {TreeRing: least-knowledge security layer for LLM agents},
  year    = {2026},
  url     = {https://github.com/jiwoomap/treering},
  license = {Apache-2.0}
}
```

---

<details>
<summary>한국어 요약 (Korean summary)</summary>

**TreeRing(나이테)** 은 LLM 에이전트를 위한 오픈소스(Apache-2.0) 보안 레이어입니다. 프롬프트 인젝션을 *탐지*가 아니라 *격리*로 막습니다: 계획을 세우는 privileged 모듈은 외부 데이터를 절대 보지 않고, 외부 데이터를 읽는 quarantined 모듈은 도구가 없으며, 모듈 사이에는 정해진 스키마의 값만 흐릅니다. 모든 값에는 출처(provenance) 태그가 붙고, 모든 결정은 해시 체인으로 연결된 변조 감지 로그에 남으며, 필요한 지점에서만 사람이 승인합니다. 나무의 나이테가 그 해의 기후를 나무에게 묻지 않고도 기록하듯, 에이전트의 결정 이력을 나중에 잘라서 읽을 수 있게 하는 것이 목표입니다.

키워드: AI 에이전트 보안, LLM 보안, 프롬프트 인젝션 방어, 정보 흐름 제어, 최소 지식, 출처 추적, 감사 로그, AI 안전, MCP

</details>
