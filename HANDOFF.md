# ARTI-H1 HANDOFF

## 1. 현재 상태 (2026-12-31)

- ARTI-H1: Future Artifact 1세대 이족 보행 로봇. H1-0~H1-4 순차 진행 (H1-1 완료 전 H1-2 이후 실물 시험 금지).
- 모듈 8개: behavior, controller, firmware, gateway, interfaces, perception, ui, simulation.

Windows 개발 PC (IsaacLab 학습·시뮬):

- `simulation/` 초슬림 구성 및 `ARTI` 체계 통일 완료: `simulation/source/arti`(패키지 `arti`, 환경명 `ARTI-H1-{Walk,Stand,Live}-v0`)·`simulation/source/arti_link`(CLI `arti-sim-robot`), `simulation/` 내 `humanoid` 0건, 48개 파일 약 19.8 MB, `pytest` 54/54 및 Codex PASS.
- `controller`·`gateway`·`simulation` 전체 `arti-h1` 일괄 리네이밍 완료(ONNX/NPZ 무결성 유지, C++17 헤더 컴파일 통과).
- `C:\isaac\IsaacLab\.venv`(IsaacLab 3.0.0, RTX 5070 Ti)에 `simulation/source/arti` editable 재등록 완료(스모크 학습 72 steps 통과 후 `ARTI` 패키지로 교체).

Linux 운영자 PC (x86_64, Ubuntu 22.04, ROS 2 Humble):

- 기존 7개 모듈 빌드·호스트 테스트 통과. 단, 리네이밍 반영 후 controller 빌드와 gateway `cargo test` 재검증 필요.

## 2. 주요 주의사항

- Linux 빌드: ROS 2(`/opt/ros/humble`), openrobots(`/opt/openrobots`), `~/xspublic`, uv(`~/.local/bin/uv`, `ui/.venv` 사용), behavior speech는 `-DSHERPA_ONNX_DIR=$HOME/.local/sherpa-onnx`(기존 `~/.local/lib/libonnxruntime.so.1.20.1` 충돌 방지), cargo는 `~/.cargo/env` 로드, PlatformIO는 `~/pio-venv/bin` PATH 포함.
- 실물 안전: `firmware/estop-wireless/include/estop_secrets.h`는 더미 값. 실물 업로드 전 실제 MAC·랜덤 PMK/LMK 키로 교체 필수.
- 보류: `arti_h1_walk_keys.yaml` ↔ `arti_h1_kb_reference.npz` 기존 미세 차이(최대 1.1e-4), `arti_link` [test] extra에 numpy/pyyaml 미포함.

## 3. 다음 할 일

- [ ] Linux 운영자 PC에서 `git pull` 후 `controller` CMake/ROS 2 빌드 및 `gateway` `cargo test` 재검증.
- [ ] `firmware/estop-wireless/include/estop_secrets.h` 실제 MAC·PMK/LMK 키 교체.
- [ ] H1-0(서기·보행) / H1-1(하드웨어 안전) 우선 작업 착수.
