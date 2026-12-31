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

## 4. 현재까지 완료된 작업

### 4.1 Windows 로컬 PC (2026-12-31)

- 로컬 PC에서 Claude Code(`claude`) 및 Codex CLI(`codex`) 설치·로그인 상태 확인 완료.
- `AGENTS.md` 작성 및 Codex CLI 검토 PASS.
- `README.md` 로드맵 분석 완료.
- 멀티 PC Git 인수인계 체계(`HANDOFF.md` + `AGENTS.md` 규칙 추가) 구축.

### 4.2 Linux 운영자 PC (2026-12-31, x86_64 / Ubuntu 22.04 / ROS 2 Humble)

- `main` 브랜치(`076e7de`) clone 완료.
- `claude`(v2.1.337, claude.ai Team) 및 `codex`(v0.180.0, ChatGPT) CLI 설치·로그인 확인 완료.
- Google Drive의 `xspublic.zip`을 내려받아 기본 경로 `~/xspublic`에 압축 해제.
- 누락 툴체인·SDK 설치 완료:
  - Rust: `rustc`/`cargo` 1.101.0 (`~/.cargo`)
  - uv 0.14.0 (`~/.local/bin/uv`), `ui/.venv`에 `interfaces`·`ui` editable 설치
  - sherpa-onnx v2.0.4: `~/.local/sherpa-onnx`에 격리 설치 (기존 `~/.local/lib/libonnxruntime.so.1.20.1`과의 `VERS_1.28.2` 충돌 방지)
- `firmware/estop-wireless/include/estop_secrets.h` 생성: 빌드 확인용으로 `estop_secrets.example.h`를 복사한 것이며 `.gitignore` 대상입니다.
  - **주의: 실물 보드 업로드 전 반드시 실제 MAC 주소 및 랜덤 PMK/LMK 키로 교체해야 합니다.**
- 전체 7개 모듈 빌드 및 호스트 테스트 100% 통과 확인:

| 모듈 | 검증 결과 |
| --- | --- |
| `interfaces` | ROS 2(`humanoid_interfaces`, `safety_frame`) colcon build 성공, Python editable 설치 및 import 검증 |
| `controller` | 기본 `~/xspublic` 경로로 일반 CMake(벤치 툴 7종 포함) 및 ROS 2 `humanoid_controller` colcon build 성공, C++ 테스트 5/5 + Python 테스트(`test_i3_link_check.py`) 1/1 통과 |
| `firmware` | `safety-esp32`(RAM 8.9%, Flash 14.0%) 및 `estop-wireless` tx/rx(RAM 11.0%, Flash 72.0%) PlatformIO 빌드 성공 |
| `perception` | 일반 CMake + ROS 2(`pose_judge`) 빌드 성공, C++ 테스트 2/2 통과 |
| `behavior` | 일반 CMake(`speech_core`, 테스트 1/1 통과) 및 ROS 2(`speech` 노드, `-DSHERPA_ONNX_DIR=$HOME/.local/sherpa-onnx`, `ldd` 링크 검증) 빌드 성공 |
| `gateway` | `cargo test` 46/46 통과 |
| `ui` | `ui/.venv` 설치 및 주요 모듈 import 검증 완료 |

## 5. 환경 및 참고 사항

- 코드 빌드 및 실물 운용 환경은 리눅스 운영자 PC(x86_64, Ubuntu 22.04, ROS 2 Humble)입니다.
- 운영자 PC에도 `claude`, `codex` CLI가 설치·로그인되어 있어 삼각 협업 구조를 그대로 사용할 수 있습니다.
- 로컬 프로젝트 루트는 Git 저장소로 초기화되어 있고, `origin` 원격이 설정되어 `main` 브랜치가 push된 상태입니다. (2026-12-31 확인, 원격 주소는 `git remote -v`로 확인)

### 리눅스 운영자 PC 검증된 빌드 환경 (2026-12-31)

| 항목 | 경로 / 설정 |
| --- | --- |
| ROS 2 Humble | `/opt/ros/humble` |
| openrobots | `/opt/openrobots` |
| 기존 onnxruntime | `~/.local/lib/libonnxruntime.so.1.20.1` |
| Xsens SDK (xspublic) | `~/xspublic` (controller 기본 경로) |
| sherpa-onnx v2.0.4 | `~/.local/sherpa-onnx` (격리 설치) |
| Rust 툴체인 | `~/.cargo` (`~/.cargo/env` 로드 필요) |
| uv | `~/.local/bin/uv` (`ui/.venv` 사용) |
| PlatformIO | `~/pio-venv/bin` (PATH에 포함 필요) |

주의사항:

- `behavior`의 ROS 2 `speech` 노드 빌드 시 `-DSHERPA_ONNX_DIR=$HOME/.local/sherpa-onnx` 옵션을 지정합니다. sherpa-onnx는 기존 `~/.local/lib/libonnxruntime.so.1.20.1`과의 `VERS_1.28.2` 충돌을 피하기 위해 격리 설치되어 있습니다.
- `cargo` 사용 전 `~/.cargo/env`를 로드하고, PlatformIO 빌드 전 PATH에 `~/pio-venv/bin`이 포함되어 있는지 확인합니다.
- `firmware/estop-wireless/include/estop_secrets.h`는 현재 예제 파일을 복사한 더미 값입니다(`.gitignore` 대상). 실물 보드 업로드 전 반드시 실제 MAC 주소 및 랜덤 PMK/LMK 키로 교체해야 합니다.
- 임시 빌드 산출물은 `/tmp/arti_h1_build`에서 검증했으므로 빌드 산출물로 인한 Git 변경사항은 없습니다.

## 6. 다음 할 일

- [x] 변경(`AGENTS.md`, `HANDOFF.md`)을 commit 및 push한 뒤 리눅스 운영자 PC에서 `git clone`.
- [x] 리눅스 운영자 PC에서 `claude`, `codex` CLI 설치 및 로그인 상태 확인.
- [x] 운영자 PC에서 `AGENTS.md`와 `HANDOFF.md`를 읽고 빌드·구현 현황 점검 (전체 7개 모듈 빌드 및 호스트 테스트 통과).
- [ ] `firmware/estop-wireless/include/estop_secrets.h`를 실제 MAC 주소 및 랜덤 PMK/LMK 키로 교체 (실물 보드 업로드 전 필수).
- [ ] H1-0(서기·보행) / H1-1(하드웨어 안전) 우선 작업 착수.
- [ ] 작업 변경사항 commit 및 push.

## 7. 업데이트 로그

| 날짜 | 작업 환경 | 변경 요약 |
| --- | --- | --- |
| 2026-12-31 | Windows 로컬 PC | `HANDOFF.md` 초기 작성, `AGENTS.md`에 세션 인수인계 섹션 추가 |
| 2026-12-31 | Linux 운영자 PC | 저장소 clone, CLI·툴체인·SDK 설치, 전체 7개 모듈 빌드 및 호스트 테스트 통과 확인, 검증된 빌드 환경·주의사항 및 다음 할 일 최신화 |
