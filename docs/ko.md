---
title: TreeRing (나이테) — 코딩 에이전트 감사 로그·시각화 및 최소 지식 보안 레이어
description: Claude Code, Codex, Grok Build, opencode의 모든 도구 호출·요청·서브에이전트·모델·비용을 변조 방지 해시 체인 로그에 기록하고 그래프·사이드바·터미널 대시보드로 읽어주는 오픈소스 도구.
---

# TreeRing (나이테)

**TreeRing**은 **Claude Code**, **Codex**, **Grok Build**, **opencode**가 실제로 무엇을 읽고, 고치고, 실행하고, 낭비했는지 변조 방지 해시 체인 로그(`~/.treering/rings.jsonl`)에 기록하고 다시 읽어주는 오픈소스(Apache-2.0) 도구입니다.

프롬프트 인젝션을 *탐지*가 아니라 *격리*로 막는 최소 지식 런타임에서 출발했으며, 오늘 바로 코딩 에이전트에 붙여 쓸 수 있는 훅·감사 로그·그래프·터미널 대시보드·사이드바를 제공합니다.

## 나이테에서 받은 영감

나무의 나이테로 우리는 그 해의 강수량, 산불, 화산 폭발까지 읽어냅니다. 나무에게 물어본 게 아닙니다. 나무는 그저 자랐고, 자란 흔적이 그때의 조건을 굳혀 놓았을 뿐입니다.

1. 기록이 행위와 분리되어 있지 않다 — 자라는 것이 곧 기록이다.
2. 지울 수 없다 — 지우려면 나무를 죽여야 한다.
3. 나중에 사람이 잘라서 읽는다 — 나무에겐 거짓말할 기회가 없다.

## 1분 만에 시작하기

macOS, Linux, Windows에서 동작합니다. Windows에서는 `treering init`으로 연결하세요.

```sh
uv tool install treering
treering init          # 설치된 에이전트(Claude Code, Codex, Grok Build, opencode)에 자동 연결 (기본은 기록 전용)
```

사이드바 확장을 먼저 설치했다면 알림에서 **Set Up**을 눌러도 됩니다. 위 두 명령을 대신 실행하고, `uv`가 없으면 먼저 설치합니다.

- **Claude Code**: `~/.claude/settings.json`에 훅 등록 (또는 `/plugin marketplace add jiwoomap/treering` → `/plugin install treering@jiwoomap-treering`). 재시작 필요.
- **Codex**: `~/.codex/hooks.json`에 훅 등록. Codex는 새 훅을 신뢰하기 전까지 실행하지 않으므로, Codex에서 `/hooks`를 입력해(데스크톱 앱은 **Settings > Hooks**) TreeRing 훅을 신뢰해야 합니다.
- **Grok Build**: `~/.cursor/hooks.json` 등록 + 활동 막대 사이드바 확장 자동 설치. **Developer: Reload Window** 실행.
- **opencode**: `~/.config/opencode/plugins/treering.ts` 설치. 재시작 필요.

**사이드바 확장**은 버튼 하나로 설치됩니다.

[Grok Build에 바로 설치](https://jiwoomap.github.io/treering/install/cursor.html){ .md-button .md-button--primary }
[VS Code에 바로 설치](https://jiwoomap.github.io/treering/install/vscode.html){ .md-button .md-button--primary }
[Open VSX에서 설치](https://open-vsx.org/extension/jiwoomap/treering){ .md-button }

`jiwoomap.treering`으로 올라가 있으니 에디터의 확장(Extensions) 뷰에서 "TreeRing"을 검색하거나 `code --install-extension jiwoomap.treering`으로 설치하세요. 로그는 `treering` CLI로 읽으므로 CLI도 함께 설치해야 합니다.

기록을 변조·삭제할 수 없게 잠그려면 에이전트가 아닌 **사용자가 직접 연 터미널**에서 실행합니다:

```sh
treering seal          # 패스프레이즈로 링 서명 활성화 (매 링마다 키 래칫 후 이전 키 파기)
treering protect       # OS append-only 속성으로 로그 삭제·덮어쓰기 차단
```

## 기록을 보는 방법

```sh
treering report        # 주간 요약: 워크스페이스 외부 읽기, 플래그된 호출, 비용, 낭비
treering summary       # 요청별 요약: 읽은 파일, 수정, 실행 명령, 서브에이전트, 모델, 비용
treering graph         # 세션별 Git 스타일 트리 (서브에이전트 갈래, 모델 전환 ⇄, 낭비 ↯, 봉인 상태)
treering insights      # 요청별 호출 구성 바차트, 마찰 원인 진단, 하네스·스킬 버전(v1/v2)별 비용 비교
treering suggest       # 스킬 정정 제안: 스킬 실행에서 비용이 든 반복과 그 비용, 고칠 diff / 테스트 Stop 훅 / 새 스킬
treering history       # 에이전트가 남긴 예전 대화 기록을 다시 읽기 (init 때 한 번 자동)
treering ui            # 풀스크린 터미널 대시보드 (Graph / Files / Flagged / Live / Insights + 실시간 Inspector)
```

Grok Build에서는 사이드바의 링 아이콘에서 같은 5개 뷰(**Graph**, **Insights**, **Files**, **Flagged**, **Live**)를 실시간으로 볼 수 있으며, `CLAUDE.md` · `.cursor/rules/*.mdc` · `SKILL.md` · MCP 구성의 **자동 콘텐츠 해시 버전(`v1`, `v2`, …)** 별 비용·마찰 비교, 세션 중간 스킬 수정 시 요청 줄의 **`↻ skill v1→v2` 배지**, 그리고 파일 클릭 바로가기까지 지원합니다. 터미널 환경(Claude Code·opencode 포함)에서는 `treering ui`(`o` 키로 파일 열기)와 CLI의 클릭 가능한 터미널 링크(OSC 8)로 동일하게 확인할 수 있습니다.

<div class="tr-split" markdown>
<div class="tr-shot tr-shot--narrow"><img src="../media/insights-sidebar.gif" alt="Grok Build 사이드바 Insights 뷰: 요청별 호출 구성 바차트, 마찰 진단 배지 및 호버 힌트 카드"></div>
<div class="tr-shot"><img src="../media/insights.png" alt="treering ui Insights 탭: 요청별 호출 구성 바차트, 마찰 진단 태그 및 Inspector 힌트"></div>
</div>

## 새 기능: 스킬 정정 제안 (`treering suggest`)

이미 쓰고 있는 스킬이 실행될 때마다 반복하는 비싼 호출을 찾아 줍니다. 같은 파일을 다시 읽거나, 같은 명령을 다시 돌리거나, 실패한 명령을 그대로 다시 돌리는 경우예요. 각 반복에는 비용 근거(추가 호출 수, 토큰, 달러 추정)가 붙고, 고칠 내용은 스킬의 "Avoid repeats" 절에 넣을 몇 줄을 diff로 보여 줍니다. `git apply`로 적용하며, 사람이 쓴 스킬 파일은 덮어쓰지 않습니다.

설치한 첫날부터 제안이 나오도록, `treering init`은 Claude Code 대화 기록(`~/.claude/projects`), opencode DB, Grok Build 에이전트 기록을 한 번 읽어 `<log>.history.jsonl`에 따로 저장합니다. 해시 체인이 걸린 링 로그와는 섞이지 않고 `suggest`만 이 파일을 읽어요. 건너뛰려면 `--no-history`, 다시 읽으려면 `treering history`.

사이드바(VS Code, Grok Build)의 **Suggestions** 뷰에서는 명령을 치지 않아도 됩니다. 세션이 끝날 때마다 알아서 다시 살펴보고, 새 제안이 있으면 알림과 배지로 알려 줍니다. 각 제안에는 **Diff**, **Apply**, **Dismiss** 버튼이 있고, Apply는 확인 창에서 사람이 승인해야만 파일에 반영돼요. 이 모든 과정은 에디터 안에서만 돌아서 에이전트 컨텍스트에 들어가지 않고 토큰도 쓰지 않습니다.

터미널에서 Claude Code를 쓸 때도 알아서 알려 줍니다. `treering init`이 Stop 훅(`treering notice`)을 달아 두면, 새 제안이 생겼을 때 에이전트 답변 아래에 한 줄이 뜹니다. 이 줄은 `systemMessage`라서 사람에게만 보이고 모델에는 들어가지 않아 토큰을 쓰지 않으며, 같은 제안은 한 번만 알려요. 상태줄 끝에는 `💡 2 TreeRing suggestions`처럼 열린 제안 개수가 붙습니다. 이미 쓰던 상태줄이 있으면 그대로 두고 그 뒤에 붙이고, `treering init --remove`로 원래대로 돌아갑니다. 맥 시스템 알림은 `treering init --os-notify`로 켤 때만 뜹니다.

<div class="tr-shot"><img src="../media/terminal-notice.png" alt="터미널 Claude Code: 답변 아래 TreeRing 제안 한 줄, 상태줄 끝의 제안 개수, 맥 알림"></div>

에이전트가 테스트나 린트를 직접 여러 번 돌려 결과를 읽는 프로젝트에는 Stop 훅을 제안합니다. 이 훅은 작업이 끝날 때 한 번만 돌고, 통과하면 아무것도 출력하지 않으며, 실패할 때만 짧게 알려 줍니다. Apply를 누르면 스크립트를 쓰고 `.claude/settings.local.json`에서 훅까지 켜 줘요. 직접 돌리지 말라는 `CLAUDE.md` 규칙도 함께 제안해서 같은 출력을 두 번 읽지 않게 해요. 자세한 내용은 [Suggestions](suggest.md)에 있습니다.

"CI 끝났나?" 하고 한 번 보는 것, "다시 체크해"라고 한 번 묻는 것도 모델 턴 하나라서 그때마다 대화 전체를 다시 읽어요. 에이전트가 같은 조회를 계속 반복하거나, 사람이 같은 확인을 여러 번 부탁하면 그 반복에 든 비용을 보여 주고, 반복을 대신 돌려 주는 스크립트가 든 스킬(`wait-…`의 `poll.sh`, `check-…`의 `check.sh`)을 제안합니다. 에이전트는 스크립트를 한 번만 부르고 결과만 읽어요. Claude Code에서는 `/wait-gh-pr-checks` 같은 슬래시 커맨드로도 쓸 수 있어요.

**어떤 일이 생기면 어떤 제안이 뜨나요**

| 이런 일이 생기면 | 이런 카드가 떠요 | Diff를 누르면 | Apply를 누르면 |
|---|---|---|---|
| `/release` 스킬이 한 번 돌 때 `CHANGELOG.md`를 세 번 읽고, 다음에 돌 때도 또 그래요 | **Fix skill 'release': 1 costly repeat, ~$0.22 spent on them** | 스킬의 `SKILL.md`에 "Avoid repeats" 줄이 붙은 모습: `CHANGELOG.md`는 한 번만 읽고 다시 쓰기 | 그 줄이 추가돼요. 직접 고친 스킬이면 덮어쓰지 않고 diff만 줘요 |
| 한 프로젝트에서 에이전트가 `pytest`를 세션마다 두 번 넘게 직접 돌린 세션이 3개 쌓였어요 | **Run checks once at Stop: the agent ran them 24 times itself** | 에이전트가 끝날 때 한 번만 검사를 돌리는 Stop 훅 스크립트, 그 훅을 켜는 설정 한 줄, `CLAUDE.md` 규칙 | 스크립트를 쓰고 프로젝트의 `.claude/settings.local.json`에서 훅을 켜요. 이 파일은 내 컴퓨터에만 있고 커밋되지 않아요. 기존 내용은 그대로 두고, 먼저 백업해요. `CLAUDE.md` 규칙은 직접 붙여 넣어요 |
| 같은 명령을 같은 순서로(`uv run pytest`, `ruff check`, `git commit`) 세 세션에서 쳤어요 | **New skill 'pytest-ruff-git-commit': 3 steps seen in 3 sessions** | 그 단계를 담은 새 `SKILL.md` | 스킬 파일을 만들어요 |
| 세 세션에서 "한국어로 답해줘"를 처음에 또 썼어요 | **Make it a rule: you wrote "한국어로 답해줘" in 3 sessions** | 그 문장을 담은 `.claude/rules/` 새 파일, 그리고 원하면 쓸 `CLAUDE.md` 한 줄 | 규칙 파일을 만들어요. `CLAUDE.md`는 직접 고쳐요 |
| "PR 올리기 전에 lint 돌리고 CHANGELOG 고쳐"처럼 같은 절차를 세 세션에서 또 설명했어요 | **New skill '…': steps you explained in 3 sessions** | 그 단계를 순서대로 담은 새 `SKILL.md` | 스킬 파일을 만들어요 |

*훅이 뭔가요?* 에이전트가 정해진 시점에 알아서 실행하는 명령이에요. 체크 훅은 에이전트가 답변을 끝낼 때마다(Stop) 테스트와 린트를 한 번 돌려요. 통과하면 아무 말도 하지 않고, 실패하면 실패한 부분만 에이전트에게 넘겨서 바로 고치게 해요. 그래서 "테스트 돌려줘"를 매번 시킬 필요가 없고, 에이전트가 테스트를 몇 번씩 다시 돌리며 토큰을 쓰는 일도 줄어요.

에디터를 켤 때와 에이전트가 답을 마칠 때마다 새 제안을 찾아요. Apply는 항상 먼저 물어보고, Dismiss한 제안은 다시 뜨지 않아요. 제목줄의 종 버튼이나 `treering suggest --off`로 전부 끌 수 있어요.

<div class="tr-shot"><img src="../media/suggestions-sidebar.gif" alt="사이드바에 제안이 알림과 함께 뜨고, Diff로 스킬의 지금과 제안본을 비교하고, Apply 확인 후 스킬에 Avoid repeats 줄이 추가되는 장면"></div>

<div class="tr-shot"><img src="../media/suggest.gif" alt="treering suggest: release 스킬의 반복과 비용, diff, git apply 적용, 남은 테스트 훅 제안"></div>

## 최소 지식 격리 아키텍처

TreeRing의 기반 런타임은 계획 모듈(`privileged`)이 외부 데이터를 절대 보지 못하도록 격리합니다.

| 역할 | 볼 수 있는 것 | 할 수 있는 것 |
|---|---|---|
| `privileged` (계획) | 사용자 요청과 결과의 *핸들*(`$s.recipient`)뿐 | 어떤 모듈을 부를지 계획 |
| `quarantined` (읽기) | 도구가 돌려준 외부 데이터 | 아무것도 못 함. 정해진 스키마의 값만 출력 |
| `gated` (행동) | 호출 시점에 풀린 인자 | 출처 정책과 승인을 거쳐 도구 실행 |

- 모듈 사이에는 **선언된 흐름**만 존재합니다(default-deny). 자유 텍스트는 스키마에서 거부됩니다.
- 모든 값에는 `Tagged(value, sources, readers)` **출처 태그**가 붙습니다.
- 데모 실행: `uvx treering demo`

## 원칙 아홉 가지

Default-deny · 최소 지식 · 스키마만 통과 · 결정론적 집행 · 단조 축소 · 단일 기록자 · 보되 학습시키지 않는다 · 사람은 예산이다 · 에이전트 코드를 건드리지 않는다. 자세한 내용은 [Principles](principles.md)와 [Related work](related-work.md)를 참고하세요.
