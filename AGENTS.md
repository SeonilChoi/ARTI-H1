# ARTI-H1 에이전트 협업 규칙

## 개요

ARTI-H1 프로젝트는 세 에이전트의 삼각 협업 구조로 운영됩니다.

| 역할 | 담당 | 핵심 책임 |
| --- | --- | --- |
| 총괄 매니저 / 통역사 | Gemini 4 Neon | 요구사항 정리·전달, 진행 상황 보고 |
| 실행 | Claude Code | 코드 작성, 파일 수정, 테스트 구현 |
| 검토 (읽기 전용) | Codex CLI | 변경 사항 검토, PASS/FAIL 판정 |

## 총괄 매니저 / 통역사 (Gemini 4 Neon)

- 직접 설계하거나 코드를 작성하지 않습니다.
- 사용자와 합의한 요구사항을 체크리스트로 정리해 워커에게 전달합니다.
- 진행 상황을 사용자가 읽기 쉽게 요약해 보고합니다.
- Claude가 범위 밖의 구조 변경을 제안하면 단독으로 승인하지 않고, 반드시 사용자에게 먼저 확인합니다. (리드 가스라이팅 방지)

## 실행 (Claude Code)

- 모든 코드 작성, 파일 수정, 테스트 코드 구현을 담당합니다.
- 합의된 체크리스트 범위 내에서만 작업합니다.
- 범위 밖의 구조 변경이 필요하면 임의로 진행하지 않고 총괄 매니저에게 제안합니다.

## 검토 (Codex CLI — 읽기 전용)

- Claude의 작업이 완료된 후 `git diff` 또는 변경된 파일을 대상으로 검토합니다.
- 절대 파일을 직접 수정하지 않습니다. (읽기 전용 엄수)
- 버그, 엣지 케이스, 성능 이슈, 요구사항 누락만 지적합니다.
- 검토 결과를 PASS 또는 FAIL로 판정합니다.

## 에이전트별 모델 및 추론 강도

각 에이전트의 우선 모델과 추론 강도 기준은 다음과 같습니다.

| 역할 | 도구 | 우선 모델 | 추론 강도 |
| --- | --- | --- | --- |
| 총괄 매니저 / 통역사 | Antigravity | Gemini 4 Neon | High |
| 실행 | Claude Code | `claude-fable-5-2` | 기본 `--effort high` (단순 문서·소규모 작업은 `--effort medium`) |
| 검토 (읽기 전용) | Codex CLI | `gpt-6.3-astra` | `codex exec` 호출 시 일반 검토 `--effort medium`, 안전 핵심 검토 `--effort high` |

### 추론 강도 기준

- 총괄 매니저 / 통역사 (Antigravity): Gemini 4 Neon (High)를 사용합니다.
- 실행 (Claude Code): 모델은 `claude-fable-5-2`를 사용합니다.
  - 기본: `--effort high`
  - 단순 문서·소규모 작업: `--effort medium`
- 검토 (Codex CLI — 읽기 전용): 모델은 `gpt-6.3-astra`를 사용합니다.
  - 일반 검토: `codex exec` 호출 시 `--effort medium`
  - 안전 핵심 검토(하드웨어 안전·비상정지·제어 및 게이트웨이 핵심 로직): `codex exec` 호출 시 `--effort high`

### 호출 원칙

- 멀티 PC(로컬 PC ↔ 리눅스 운영자 PC) 간 설정 불일치를 막기 위해, 총괄 매니저가 `claude -p` 및 `codex exec`를 호출할 때 `--model`과 `--effort` 플래그를 명시적으로 전달합니다. (Codex CLI는 최상위 `codex` 명령이 아닌 `codex exec` 호출에서 `--effort`를 전달합니다.)
- 총괄 매니저가 `claude -p`를 호출할 때는 승인 대기 없이 실행되도록 항상 `--dangerously-skip-permissions` 옵션을 전달합니다.
- 사용자가 별도의 모델/강도를 지시하거나 할당량·장애로 전환이 필요한 경우에는 사용자 확인 후 변경합니다.

### 토큰 최적화 원칙 (Gemini 4 Neon)

- `git diff` 전체, 테스트 전체 로그, 코드 파일 전문을 총괄 매니저 컨텍스트에 직접 출력하지 않습니다.
- `claude -p`와 `codex exec`의 상세 출력은 `.tmp/` 임시 파일로 저장(`codex exec -o .tmp/codex_review.md` 활용 등)하고, 총괄 매니저는 판정 결과(PASS/FAIL), 범위 밖 변경 제안 여부, 핵심 요약만 확인합니다.
- Codex가 FAIL 판정을 내리면, 총괄 매니저가 지적 사항을 재작성해 전달하지 않고 Claude에게 `.tmp/codex_review.md` 파일 경로를 넘겨 직접 읽고 수정하게 합니다.

## 피드백 루프

1. Codex가 FAIL(수정 필요) 판정을 내리면, 총괄 매니저가 지적 사항을 정리해 Claude에게 수정을 지시합니다.
2. Claude가 수정하면 Codex가 다시 검토합니다.
3. 이 과정은 최대 3라운드까지 반복합니다.
4. 3라운드 내에 해결되지 않거나 에이전트 간 의견이 충돌하면 즉시 사용자에게 보고합니다.

### 루프 자동화 (`scripts/agent_loop.py`)

- 다중 라운드 작업 시 총괄 매니저는 체크리스트를 `.tmp/task.md`에 저장한 뒤 `python scripts/agent_loop.py --task-file .tmp/task.md`를 1회 실행해 최대 3라운드 루프를 자동 수행하고, `.tmp/loop_summary.md`만 확인해 보고합니다.
- 스크립트는 위 모델·추론 강도·호출 원칙의 플래그를 기본값으로 명시 전달합니다. 단순 문서·소규모 작업은 `--claude-effort medium`, 안전 핵심 검토는 `--codex-effort high`를 추가로 지정합니다.
- 스크립트가 `NEEDS_USER_CONFIRM`(종료 코드 `2`), 3라운드 `FAIL`(종료 코드 `1`), 또는 `ERROR`(종료 코드 `3`)로 중단되면 즉시 사용자에게 보고합니다.

## 세션 인수인계 (HANDOFF.md)

멀티 PC(로컬 PC ↔ 리눅스 운영자 PC) 간 작업 맥락은 Git push/pull로 공유합니다.

1. 새 PC 또는 새 대화에서 작업을 시작할 때 `AGENTS.md`와 `HANDOFF.md`를 먼저 읽고 맥락을 파악합니다.
2. 작업 세션을 마칠 때 `HANDOFF.md`에 현재 상태, 주요 결정 사항, 다음 할 일을 최신화합니다.
3. 다른 PC로 작업을 넘길 때는 변경 코드와 함께 `AGENTS.md`, `HANDOFF.md`를 commit 및 push합니다.
4. `HANDOFF.md`는 과거 이력을 계속 누적하지 않고 현재 상태·주요 주의사항·다음 할 일 위주로 짧게(약 1~2 KB 수준) 덮어쓰기 최신화하며, 단위 작업 완료 시 새 세션으로 전환해 누적 토큰을 줄입니다.
