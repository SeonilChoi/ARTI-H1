# ARTI-H1 세션 인수인계 (HANDOFF)

## 1. 문서 목적 및 사용법

- 멀티 PC(Windows 개발 PC ↔ Linux 운영자 PC) 간 대화 맥락을 Git으로 이어가기 위한 인수인계 문서입니다.
- 새 세션을 시작할 때 `AGENTS.md`와 함께 읽습니다.
- 세션을 마칠 때 현재 상태, 주요 결정 사항, 다음 할 일을 최신화합니다.

## 2. 프로젝트 요약 (README.md 기준)

- **ARTI-H1**: Future Artifact의 1세대 이족 보행 로봇.
- **최종 목표**: 행거 없이 제한 구역에서 조이스틱과 LLM 명령으로 서고 걷는다.
- **단계**: H1-0(서기·보행) → H1-1(하드웨어 안전) → H1-2(LLM 보행) → H1-3(제한 구역) → H1-4(소리·영상) 순서로 통과합니다.
  - H1-1이 끝나기 전에는 H1-2 이후의 실물 시험을 하지 않습니다.
- **주요 모듈 폴더**: `behavior`, `controller`, `firmware`, `gateway`, `interfaces`, `perception`, `ui`

## 3. 협업 규칙 요약

상세 내용은 `AGENTS.md`를 참조합니다.

| 역할 | 담당 |
| --- | --- |
| 총괄 매니저 | Gemini 4 Neon |
| 실행 | Claude Code |
| 검토 (읽기 전용) | Codex CLI |

- Codex가 FAIL 판정을 내리면 수정 → 재검토를 최대 3라운드까지 반복합니다.

## 4. 현재까지 완료된 작업 (2026-12-31, Windows 로컬 PC)

- 로컬 PC에서 Claude Code(`claude`) 및 Codex CLI(`codex`) 설치·로그인 상태 확인 완료.
- `AGENTS.md` 작성 및 Codex CLI 검토 PASS.
- `README.md` 로드맵 분석 완료.
- 멀티 PC Git 인수인계 체계(`HANDOFF.md` + `AGENTS.md` 규칙 추가) 구축.

## 5. 환경 및 참고 사항

- 코드 빌드 및 실물 운용 환경은 리눅스 운영자 PC입니다.
- 운영자 PC에서도 삼각 협업 구조를 사용하려면 `claude`, `codex` CLI 설치 및 로그인이 필요합니다.
- 로컬 프로젝트 루트는 Git 저장소로 초기화되어 있고, `origin` 원격이 설정되어 `main` 브랜치의 첫 커밋이 push된 상태입니다. (2026-12-31 확인, 원격 주소는 `git remote -v`로 확인)
- 빌드 명령어와 모듈별 코드 구현 현황은 아직 확인되지 않았습니다.

## 6. 다음 할 일

- [ ] 이번 변경(`AGENTS.md`, `HANDOFF.md`)을 commit 및 push한 뒤 리눅스 운영자 PC에서 `git clone`.
- [ ] 리눅스 운영자 PC에서 `claude`, `codex` CLI 설치 및 로그인 상태 확인.
- [ ] 운영자 PC에서 `AGENTS.md`와 `HANDOFF.md`를 읽고 우선 착수할 단계의 빌드·구현 현황 점검 시작.

## 7. 업데이트 로그

| 날짜 | 작업 환경 | 변경 요약 |
| --- | --- | --- |
| 2026-12-31 | Windows 로컬 PC | `HANDOFF.md` 초기 작성, `AGENTS.md`에 세션 인수인계 섹션 추가 |
