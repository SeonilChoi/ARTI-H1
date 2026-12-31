#!/usr/bin/env python3
"""Claude(실행) -> Codex(읽기 전용 검토) 피드백 루프 자동화 스크립트.

AGENTS.md의 삼각 협업 규칙에 따라 체크리스트 1건에 대해
`claude -p` 구현 -> `codex exec` 검토를 최대 N라운드 반복한다.
상세 출력은 모두 <tmp_dir> 아래 파일로 저장하고, 표준출력에는 짧은 요약만 남긴다.

종료 코드:
    0  PASS
    1  FAIL (max_rounds 소진)
    2  NEEDS_USER_CONFIRM (Claude의 범위 밖 제안 / 사용자 확인 필요)
    3  ERROR (실행 실패, 타임아웃, 판정 파싱 실패, 인자 오류 등)

Python 3.9+ 표준 라이브러리만 사용한다.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple

STATUS_PASS = "PASS"
STATUS_FAIL = "FAIL"
STATUS_NEEDS_USER_CONFIRM = "NEEDS_USER_CONFIRM"
STATUS_ERROR = "ERROR"

EXIT_CODES = {
    STATUS_PASS: 0,
    STATUS_FAIL: 1,
    STATUS_NEEDS_USER_CONFIRM: 2,
    STATUS_ERROR: 3,
}

CONFIRM_MARKER = "NEEDS_USER_CONFIRM:"

# <tmp_dir> 아래에 쓰는 출력 파일 이름
SUMMARY_NAME = "loop_summary.md"
REVIEW_NAME = "codex_review.md"
CLAUDE_OUT_NAME = "claude_out.md"

# loop_summary.md에 싣는 마지막 Claude 출력의 앞/뒤 최대 글자 수
SUMMARY_HEAD_CHARS = 1500
SUMMARY_TAIL_CHARS = 1500

# 타임아웃 후 프로세스 트리 종료에 쓰는 상한(초). 이 시간이 지나면 기다리지 않고 포기한다.
KILL_COMMAND_TIMEOUT_SEC = 10
KILL_WAIT_TIMEOUT_SEC = 5

# BOM·공백·빈 줄을 건너뛴 첫 번째 비어있지 않은 줄(줄 끝까지)
_FIRST_LINE_RE = re.compile(r"[^\s\ufeff][^\r\n]*")
# 첫 줄 전체가 판정이어야 한다: (글머리표) VERDICT|판정 : PASS|FAIL
# 강조(`**`)는 짝이 맞는 아래 형식만 인정한다. 열기만 하거나 닫기만 한 강조는 거부한다.
#   줄 전체:  **VERDICT: PASS**
#   라벨:     **VERDICT:** PASS  /  **VERDICT**: PASS
#   값:       VERDICT: **PASS**  (라벨 강조와 함께 써도 된다)
_VERDICT_KEY = r"(?:VERDICT|판정)"
_VERDICT_RE = re.compile(
    r"(?:[-*]\s+)?"
    r"(?:"
    r"\*\*{key}\s*:\s*(PASS|FAIL)\*\*"
    r"|"
    r"(?:{key}\s*:|\*\*{key}\s*:\*\*|\*\*{key}\*\*\s*:)\s*"
    r"(?:\*\*(PASS|FAIL)\*\*|(PASS|FAIL))"
    r")".format(key=_VERDICT_KEY),
    re.IGNORECASE,
)
# 첫 줄이 NEEDS_USER_CONFIRM: 으로 시작해야 한다. 대소문자는 정확히 구분한다.
# 강조는 짝이 맞는 `**NEEDS_USER_CONFIRM:** 이유` / `**NEEDS_USER_CONFIRM: 이유**` 와
# 콜론 직후 이유를 강조한 `NEEDS_USER_CONFIRM:**이유**` 만 인정한다. 마지막 형식은 `**` 바로
# 뒤와 닫는 `**` 바로 앞이 공백이 아니어야 한다(`NEEDS_USER_CONFIRM:** 이유` 는 닫는 강조만
# 있는 줄이므로 거부).
_CONFIRM_RE = re.compile(
    r"(?:"
    r"{marker}(?!\*\*)"
    r"|{marker}\*\*(?=\S)(?:(?!\*\*)[^\r\n])+(?<=\S)\*\*"
    r"|\*\*{marker}\*\*"
    r"|\*\*{marker}(?:(?!\*\*)[^\r\n])+\*\*$"
    r")".format(marker=re.escape(CONFIRM_MARKER))
)

_BATCH_SUFFIXES = (".cmd", ".bat")


@dataclass
class LoopConfig:
    task_file: Path
    workdir: Path
    tmp_dir: Path
    claude_bin: str
    codex_bin: str
    claude_model: str = "claude-fable-5-2"
    codex_model: str = "gpt-6.3-astra"
    claude_effort: str = "high"
    codex_effort: str = "medium"
    max_rounds: int = 3
    timeout: int = 600
    review_targets: Tuple[str, ...] = ()


@dataclass
class CliResult:
    returncode: Optional[int]
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    error: str = ""
    elapsed: float = 0.0

    @property
    def ok(self) -> bool:
        return not self.timed_out and not self.error and self.returncode == 0

    def failure_reason(self, timeout: int) -> str:
        reasons = []
        if self.timed_out:
            reasons.append("타임아웃({}초) 발생".format(timeout))
        if self.error:
            reasons.append(self.error)
        if not reasons:
            reasons.append("종료 코드 {}".format(self.returncode))
        return "; ".join(reasons)


@dataclass
class LoopResult:
    status: str
    rounds: int = 0
    detail: str = ""
    last_claude_output: str = ""
    last_review: str = ""
    logs: List[Path] = field(default_factory=list)

    @property
    def exit_code(self) -> int:
        return EXIT_CODES[self.status]


# ---------------------------------------------------------------------------
# 실행 파일 해석 / 서브프로세스 실행
# ---------------------------------------------------------------------------

def resolve_executable(
    name: str,
    os_name: str = os.name,
    which: Callable[[str], Optional[str]] = shutil.which,
) -> str:
    """실행 파일 경로를 찾는다. 찾지 못하면 이름 그대로 반환한다.

    Windows에서 npm 래퍼 `codex.ps1`의 ExecutionPolicy 오류를 피하기 위해
    `codex`는 `codex.cmd` / `codex.exe`를 우선 탐색한다.
    """
    candidates: List[str] = []
    if os_name == "nt" and name == "codex":
        candidates += ["codex.cmd", "codex.exe"]
    candidates.append(name)
    for candidate in candidates:
        found = which(candidate)
        if found:
            return found
    return name


def is_batch_wrapper(executable: str, os_name: str = os.name) -> bool:
    return os_name == "nt" and executable.lower().endswith(_BATCH_SUFFIXES)


def find_batch_unsafe_arg(args: Sequence[str]) -> Optional[str]:
    """cmd.exe 배치 래퍼(.cmd/.bat)로 넘기면 잘리거나 재해석되는 인자를 찾는다.

    배치 래퍼는 명령줄을 cmd.exe가 다시 해석하므로 줄바꿈(이후 잘림), 큰따옴표,
    `%`(변수 확장), 따옴표로 감싸지지 않는(공백 없는) 인자의 `&|<>^`가 위험하다.
    """
    for arg in args:
        if any(ch in arg for ch in '"%\r\n'):
            return arg
        if not any(ch in arg for ch in " \t") and any(ch in arg for ch in "&|<>^"):
            return arg
    return None


def _popen_tree_kwargs(os_name: str = os.name) -> dict:
    """타임아웃 시 하위 프로세스까지 한 번에 종료할 수 있게 하는 Popen 옵션."""
    if os_name == "nt":
        return {}  # Windows는 taskkill /T 로 PID 트리를 종료한다.
    return {"start_new_session": True}  # POSIX는 전용 프로세스 그룹을 만들어 killpg 한다.


def _kill_process_tree(proc: "subprocess.Popen", os_name: str = os.name) -> None:
    """프로세스와 그 하위 프로세스를 모두 강제 종료한다. 정해진 시간 안에 반드시 반환한다.

    `Popen.kill()`은 직접 실행한 프로세스만 끝낸다. Windows 배치 래퍼(.cmd)는
    cmd.exe가 node 등을 다시 띄우므로, 트리 전체를 종료해야 하위 프로세스가 남지 않는다.
    """
    if os_name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=KILL_COMMAND_TIMEOUT_SEC,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=KILL_WAIT_TIMEOUT_SEC)
    except (OSError, subprocess.SubprocessError):
        pass


def _read_capture(handle, label: str) -> Tuple[str, str]:
    """출력 캡처용 임시 파일을 처음부터 읽어 (텍스트, 오류 메시지)로 돌려준다.

    텍스트는 UTF-8로 풀고 줄바꿈을 정규화한다. 읽지 못하면 빈 출력으로 넘기지 않고
    오류 메시지를 돌려준다. 빈 문자열로 넘기면 호출 측이 "출력 없음"과 구분하지 못해
    `NEEDS_USER_CONFIRM:` 검사를 건너뛴 채 다음 단계로 진행하게 된다.
    """
    try:
        handle.seek(0)
        data = handle.read()
    except (OSError, ValueError) as exc:
        return "", "{} 출력 캡처를 읽을 수 없습니다: {}".format(label, exc)
    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    return text, ""


def run_cli(cmd: Sequence[str], cwd: Path, timeout: int) -> CliResult:
    """외부 CLI를 실행한다. stdin은 항상 닫아 대기 상태를 원천 차단한다.

    출력은 파이프가 아닌 임시 파일로 받는다. 파이프로 받으면 Windows 배치 래퍼(.cmd)가
    띄운 하위 프로세스가 파이프를 쥐고 있는 동안 타임아웃 이후에도 출력 수집이 끝나지
    않을 수 있다. 파일로 받으면 직접 실행한 프로세스의 종료만 기다리면 되므로, 타임아웃
    시 프로세스 트리를 종료하고 (타임아웃 + 종료 상한) 안에 반드시 반환한다.

    캡처한 출력을 읽지 못하면 `error`에 사유를 담아 실패(ok=False)로 돌려준다.
    """
    if is_batch_wrapper(cmd[0]):
        unsafe = find_batch_unsafe_arg(cmd[1:])
        if unsafe is not None:
            shown = unsafe if len(unsafe) <= 80 else unsafe[:80] + "..."
            return CliResult(
                returncode=None,
                error="Windows 배치 래퍼({})로 안전하게 전달할 수 없는 인자: {!r}".format(
                    Path(cmd[0]).name, shown
                ),
            )
    started = time.monotonic()
    returncode: Optional[int] = None
    timed_out = False
    with tempfile.TemporaryFile() as out_file, tempfile.TemporaryFile() as err_file:
        try:
            proc = subprocess.Popen(
                list(cmd),
                stdin=subprocess.DEVNULL,
                stdout=out_file,
                stderr=err_file,
                cwd=str(cwd),
                **_popen_tree_kwargs(),
            )
        except OSError as exc:
            return CliResult(
                returncode=None,
                error="실행 실패({}): {}".format(Path(cmd[0]).name, exc),
                elapsed=time.monotonic() - started,
            )
        try:
            returncode = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_process_tree(proc)
        except BaseException:
            # Ctrl+C 등으로 중단될 때도 하위 프로세스를 남기지 않는다.
            _kill_process_tree(proc)
            raise
        stdout, stdout_error = _read_capture(out_file, "stdout")
        stderr, stderr_error = _read_capture(err_file, "stderr")
    return CliResult(
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
        timed_out=timed_out,
        # 출력을 읽지 못했으면 종료 코드가 0이어도 성공(ok)으로 보지 않는다.
        error="; ".join(reason for reason in (stdout_error, stderr_error) if reason),
        elapsed=time.monotonic() - started,
    )


# ---------------------------------------------------------------------------
# 파싱 (첫 줄 엄격 규약)
# ---------------------------------------------------------------------------

def first_nonblank_line(text: str) -> str:
    """BOM과 앞선 빈 줄을 건너뛴 첫 번째 비어있지 않은 줄을 돌려준다(없으면 빈 문자열)."""
    match = _FIRST_LINE_RE.search(text)
    return match.group(0).rstrip() if match else ""


def has_confirm_marker(text: str) -> bool:
    """첫 번째 비어있지 않은 줄이 `NEEDS_USER_CONFIRM:`으로 시작하는지 검사한다.

    선행 공백과 짝이 맞는 강조(`**NEEDS_USER_CONFIRM:** 이유`, `**NEEDS_USER_CONFIRM: 이유**`)만
    허용하고 대소문자는 정확히 구분한다. 콜론 직후 이유를 정상적으로 강조한
    `NEEDS_USER_CONFIRM:**이유**`도 마커로 본다. 강조가 닫히지 않았거나
    (`**NEEDS_USER_CONFIRM: 이유`, `NEEDS_USER_CONFIRM:**이유`) 열리지 않은
    (`NEEDS_USER_CONFIRM:** 이유`) 줄은 마커로 보지 않는다.
    둘째 줄 이후의 마커는 예시·설명으로 보고 무시한다.
    """
    return _CONFIRM_RE.match(first_nonblank_line(text)) is not None


def parse_verdict(text: str) -> Optional[str]:
    """검토 결과의 첫 번째 비어있지 않은 줄 한 줄만 보고 판정을 파싱한다.

    그 줄 전체가 `VERDICT: PASS` 또는 `VERDICT: FAIL`일 때만 PASS / FAIL을 돌려준다
    (대소문자 무관, 선행 공백, 글머리표 `- ` / `* `, 짝이 맞는 강조 `**`, `판정:` 허용).
    값 뒤에 다른 말이 붙거나(`PASS_2`, `PASS 불가`, `pass / verdict: fail`), 강조의 짝이
    맞지 않거나(`VERDICT: PASS**`, `**VERDICT: PASS`), 첫 줄이 판정이 아니면 None을
    돌려준다(호출 측에서 ERROR 처리).
    둘째 줄 이후의 본문은 판정에 관여하지 않는다.
    """
    match = _VERDICT_RE.fullmatch(first_nonblank_line(text))
    if match is None:
        return None
    return next(group for group in match.groups() if group).upper()


# ---------------------------------------------------------------------------
# 프롬프트 / 커맨드
# ---------------------------------------------------------------------------

def display_path(path: Path, base: Path) -> str:
    """프롬프트·요약용 경로 표기. base 하위면 상대 경로(슬래시)로 줄인다."""
    try:
        return path.relative_to(base).as_posix()
    except ValueError:
        return str(path)


def round_output_paths(tmp_dir: Path, round_no: int) -> Tuple[Path, Path, Path]:
    """라운드별 (Claude 출력 로그, Codex 실행 로그, Codex 검토 결과 사본) 경로."""
    return (
        tmp_dir / "claude_round_{}.md".format(round_no),
        tmp_dir / "codex_round_{}.log".format(round_no),
        tmp_dir / "codex_review_round_{}.md".format(round_no),
    )


def output_paths(config: LoopConfig) -> List[Path]:
    """이 스크립트가 삭제하거나 덮어쓸 수 있는 모든 출력 파일 경로."""
    paths = [
        config.tmp_dir / SUMMARY_NAME,
        config.tmp_dir / REVIEW_NAME,
        config.tmp_dir / CLAUDE_OUT_NAME,
    ]
    for round_no in range(1, config.max_rounds + 1):
        paths.extend(round_output_paths(config.tmp_dir, round_no))
    return paths


def _same_path(first: Path, second: Path) -> bool:
    """두 경로가 같은 파일을 가리키는지 검사한다. 판단할 수 없으면 같다고 본다."""
    try:
        if os.path.samefile(str(first), str(second)):
            return True
    except (OSError, ValueError):
        pass  # 한쪽이 아직 없으면 경로 문자열로 비교한다.
    try:
        return os.path.normcase(os.path.realpath(str(first))) == os.path.normcase(
            os.path.realpath(str(second))
        )
    except (OSError, ValueError):
        return True


def find_output_collision(config: LoopConfig) -> Optional[Path]:
    """체크리스트(입력) 파일과 같은 경로인 출력 파일을 찾는다. 없으면 None."""
    for path in output_paths(config):
        if _same_path(config.task_file, path):
            return path
    return None


def _collision_detail(config: LoopConfig, collision: Path) -> str:
    return (
        "체크리스트 파일({})이 루프 출력 파일({})과 같은 경로입니다. 원본이 삭제·덮어쓰기"
        "되지 않도록 중단했습니다. 다른 경로의 체크리스트를 지정하세요.".format(
            display_path(config.task_file, config.workdir),
            display_path(collision, config.workdir),
        )
    )


def build_claude_prompt(config: LoopConfig, round_no: int, task_text: str) -> str:
    task = display_path(config.task_file, config.workdir)
    review = display_path(config.tmp_dir / REVIEW_NAME, config.workdir)
    # 배치 래퍼(claude.cmd)는 줄바꿈 이후를 잘라내므로 체크리스트 본문을 싣지 않고
    # 파일 경로만 넘긴 한 줄 프롬프트를 쓴다.
    inline = not is_batch_wrapper(config.claude_bin)
    lines = [
        "당신은 ARTI-H1 프로젝트의 실행 담당(Claude Code)입니다. "
        "AGENTS.md의 협업 규칙을 따르세요.",
    ]
    if round_no == 1:
        if inline:
            lines.append(
                "아래는 사용자와 합의한 요구사항 체크리스트입니다(원본 파일: {}).".format(task)
            )
        else:
            lines.append(
                "사용자와 합의한 요구사항 체크리스트 파일 {} 을(를) 직접 읽으세요.".format(task)
            )
        lines.append(
            "합의된 체크리스트 범위 내에서만 구현하고 직접 테스트·검증까지 마친 뒤, "
            "변경 요약과 검증 결과를 간결하게 보고하세요."
        )
    else:
        lines.append(
            "검토자(Codex)가 {}라운드 검토에서 FAIL 판정을 내렸습니다. "
            "검토 결과 파일 {} 을(를) 직접 읽고 FAIL 지적 사항을 모두 수정한 뒤 "
            "재검증하세요.".format(round_no - 1, review)
        )
        lines.append(
            "요구사항 체크리스트 파일 {} 의 합의된 범위 내에서만 수정하고, "
            "수정 요약과 재검증 결과를 간결하게 보고하세요.".format(task)
        )
    lines.append("검토자가 git diff로 변경을 검토하므로 git commit / git push는 하지 마세요.")
    lines.append(
        "범위 밖의 구조 변경을 제안해야 하거나 사용자 확인이 필요하면 파일을 수정하지 "
        "말고, 반드시 응답의 첫 번째 비어있지 않은 줄을 {marker} 으로 시작하고 이유를 "
        "간결히 적으세요. 그 외의 경우에는 응답의 첫 줄을 {marker} 으로 시작하지 "
        "마세요.".format(marker=CONFIRM_MARKER)
    )
    if round_no == 1 and inline:
        lines += ["", "--- 체크리스트 시작 ---", task_text.strip(), "--- 체크리스트 끝 ---"]
    return ("\n" if inline else " ").join(lines)


def build_codex_prompt(config: LoopConfig, round_no: int) -> str:
    """Codex 프롬프트. `codex.cmd` 배치 래퍼에서도 잘리지 않도록 항상 한 줄로 만든다."""
    task = display_path(config.task_file, config.workdir)
    parts = [
        "당신은 ARTI-H1 프로젝트의 읽기 전용 검토자(Codex CLI)입니다.",
        "절대 파일을 수정·생성·삭제하지 마세요(읽기 전용 엄수).",
        "요구사항 체크리스트 파일 {} 을(를) 읽고, 이를 기준으로 git diff 및 변경된 "
        "파일(추적되지 않은 신규 파일 포함)을 검토하세요.".format(task),
    ]
    if config.review_targets:
        parts.append(
            "검토 대상은 다음 경로로 한정합니다: {}".format(", ".join(config.review_targets))
            + " ."
        )
    parts += [
        "버그, 엣지 케이스, 성능 이슈, 요구사항 누락만 지적하세요.",
        "반드시 응답의 첫 줄(다른 설명·코드블록 없이 첫 번째 비어있지 않은 줄)에 "
        "VERDICT: PASS 또는 VERDICT: FAIL만 단독으로 출력하고, 지적 사항은 그 다음 "
        "줄부터 간결히 작성하세요.",
        "(이번 검토는 {}라운드입니다.)".format(round_no),
    ]
    return " ".join(parts)


def build_claude_command(config: LoopConfig, prompt: str) -> List[str]:
    return [
        config.claude_bin,
        "-p",
        "--model",
        config.claude_model,
        "--effort",
        config.claude_effort,
        "--dangerously-skip-permissions",
        "--no-session-persistence",
        "--",
        prompt,
    ]


def build_codex_command(config: LoopConfig, review_path: Path, prompt: str) -> List[str]:
    return [
        config.codex_bin,
        "exec",
        "--model",
        config.codex_model,
        "--effort",
        config.codex_effort,
        "--ephemeral",
        "-s",
        "read-only",
        "-o",
        str(review_path),
        prompt,
    ]


# ---------------------------------------------------------------------------
# 루프
# ---------------------------------------------------------------------------

def _write_text(path: Path, text: str) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _format_cli_output(result: CliResult, include_stderr: bool) -> str:
    text = result.stdout
    if include_stderr and result.stderr.strip():
        if text and not text.endswith("\n"):
            text += "\n"
        text += "\n--- stderr ---\n" + result.stderr
    return text


def run_loop(config: LoopConfig) -> LoopResult:
    """루프를 수행한다. 예외가 나도 그때까지의 진행 정보를 담은 ERROR 결과를 돌려준다."""
    result = LoopResult(status=STATUS_ERROR)
    try:
        _run_rounds(config, result)
    except Exception as exc:  # 어떤 예외도 PASS로 오인되지 않게 ERROR로 귀결시킨다.
        # 진행 라운드 수, 마지막 Claude 출력, 기존 로그 경로는 result에 그대로 남긴다.
        result.status = STATUS_ERROR
        result.detail = "예상치 못한 예외(진행 라운드 {}): {!r}".format(result.rounds, exc)
    return result


def _run_rounds(config: LoopConfig, result: LoopResult) -> None:
    """result를 갱신하며 라운드를 진행한다. 진행 정보는 실패할 수 있는 동작보다 먼저 기록한다."""
    collision = find_output_collision(config)
    if collision is not None:
        # 출력 파일을 지우거나 쓰기 전에 입력 파일과의 경로 충돌을 거른다.
        result.detail = _collision_detail(config, collision)
        return

    try:
        task_text = config.task_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        result.detail = "체크리스트 파일을 읽을 수 없습니다: {}".format(exc)
        return
    if not task_text.strip():
        result.detail = "체크리스트 파일이 비어 있습니다: {}".format(config.task_file)
        return

    config.tmp_dir.mkdir(parents=True, exist_ok=True)
    review_path = config.tmp_dir / REVIEW_NAME

    for round_no in range(1, config.max_rounds + 1):
        result.rounds = round_no
        claude_log, codex_log, review_copy = round_output_paths(config.tmp_dir, round_no)

        # --- Claude: 구현 / 수정 ---
        prompt = build_claude_prompt(config, round_no, task_text)
        claude = run_cli(build_claude_command(config, prompt), config.workdir, config.timeout)
        claude_text = _format_cli_output(claude, include_stderr=not claude.ok)
        result.last_claude_output = claude_text
        _write_text(claude_log, claude_text)
        result.logs.append(claude_log)
        _write_text(config.tmp_dir / CLAUDE_OUT_NAME, claude_text)
        if not claude.ok:
            result.detail = "{}라운드 Claude 호출 실패: {}".format(
                round_no, claude.failure_reason(config.timeout)
            )
            return
        if has_confirm_marker(claude.stdout):
            result.status = STATUS_NEEDS_USER_CONFIRM
            result.detail = (
                "{}라운드에서 Claude가 사용자 확인을 요청했습니다({}). "
                "Codex 검토 없이 중단합니다.".format(round_no, CONFIRM_MARKER)
            )
            return

        # --- Codex: 읽기 전용 검토 ---
        result.last_review = ""
        try:
            # 이전 라운드(또는 이전 실행) 결과를 이번 판정으로 오인하지 않도록 지운다.
            if review_path.exists():
                review_path.unlink()
        except OSError as exc:
            result.detail = "기존 {} 삭제 실패: {}".format(review_path.name, exc)
            return
        codex = run_cli(
            build_codex_command(config, review_path, build_codex_prompt(config, round_no)),
            config.workdir,
            config.timeout,
        )
        _write_text(
            codex_log,
            "--- stdout ---\n{}\n--- stderr ---\n{}\n".format(codex.stdout, codex.stderr),
        )
        result.logs.append(codex_log)
        if not codex.ok:
            result.detail = "{}라운드 Codex 호출 실패: {}".format(
                round_no, codex.failure_reason(config.timeout)
            )
            return
        try:
            review_text = review_path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            result.detail = "{}라운드 Codex 검토 결과 파일을 읽을 수 없습니다: {}".format(
                round_no, exc
            )
            return
        if not review_text.strip():
            result.detail = "{}라운드 Codex 검토 결과({})가 비어 있습니다.".format(
                round_no, review_path.name
            )
            return
        result.last_review = review_text
        shutil.copyfile(str(review_path), str(review_copy))
        result.logs.append(review_copy)

        verdict = parse_verdict(review_text)
        if verdict is None:
            result.detail = (
                "{}라운드 Codex 판정을 파싱할 수 없습니다(첫 번째 비어있지 않은 줄이 "
                "VERDICT: PASS 또는 VERDICT: FAIL이 아님).".format(round_no)
            )
            return
        if verdict == STATUS_PASS:
            result.status = STATUS_PASS
            result.detail = "{}라운드에서 Codex PASS 판정.".format(round_no)
            return
        # FAIL -> 다음 라운드에서 Claude가 codex_review.md를 직접 읽고 수정한다.

    result.status = STATUS_FAIL
    result.detail = "최대 {}라운드 내에 PASS 판정을 받지 못했습니다.".format(config.max_rounds)


# ---------------------------------------------------------------------------
# 요약
# ---------------------------------------------------------------------------

def _clip(text: str) -> str:
    text = text.strip()
    if len(text) <= SUMMARY_HEAD_CHARS + SUMMARY_TAIL_CHARS:
        return text
    omitted = len(text) - SUMMARY_HEAD_CHARS - SUMMARY_TAIL_CHARS
    return "{}\n\n...(중략: {}자 생략)...\n\n{}".format(
        text[:SUMMARY_HEAD_CHARS].rstrip(), omitted, text[-SUMMARY_TAIL_CHARS:].lstrip()
    )


def render_summary(config: LoopConfig, result: LoopResult) -> str:
    lines = [
        "# agent_loop 요약",
        "",
        "- 최종 상태: {} (종료 코드 {})".format(result.status, result.exit_code),
        "- 총 라운드 수: {} / 최대 {}".format(result.rounds, config.max_rounds),
        "- 사유: {}".format(result.detail or "-"),
        "- Claude: {} (effort {})".format(config.claude_model, config.claude_effort),
        "- Codex: {} (effort {})".format(config.codex_model, config.codex_effort),
        "- 체크리스트: {}".format(display_path(config.task_file, config.workdir)),
    ]
    if config.review_targets:
        lines.append("- 검토 대상: {}".format(", ".join(config.review_targets)))
    lines += [
        "",
        "## 마지막 Claude 요약",
        "",
        _clip(result.last_claude_output) or "(없음)",
        "",
        "## 마지막 Codex 판정 (전문)",
        "",
        result.last_review.strip() or "(없음)",
        "",
        "## 상세 로그",
        "",
    ]
    if result.logs:
        lines += ["- {}".format(display_path(path, config.workdir)) for path in result.logs]
    else:
        lines.append("(없음)")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

class _ArgumentParser(argparse.ArgumentParser):
    """인자 오류를 ERROR(3)로 종료한다. argparse 기본값 2는 NEEDS_USER_CONFIRM과 겹친다."""

    def error(self, message: str) -> None:  # type: ignore[override]
        self.print_usage(sys.stderr)
        self.exit(EXIT_CODES[STATUS_ERROR], "{}: error: {}\n".format(self.prog, message))


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("정수가 아닙니다: {!r}".format(value))
    if number < 1:
        raise argparse.ArgumentTypeError("1 이상이어야 합니다: {}".format(number))
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(
        description="Claude(실행) -> Codex(읽기 전용 검토) 피드백 루프를 자동 수행합니다.",
        epilog="종료 코드: 0=PASS, 1=FAIL(max-rounds 소진), 2=NEEDS_USER_CONFIRM, 3=ERROR",
    )
    parser.add_argument(
        "--task-file",
        required=True,
        help="합의된 체크리스트 파일 경로 (UTF-8, 상대 경로는 --workdir 기준)",
    )
    parser.add_argument("--claude-effort", choices=("medium", "high"), default="high")
    parser.add_argument("--codex-effort", choices=("medium", "high"), default="medium")
    parser.add_argument("--max-rounds", type=_positive_int, default=3)
    parser.add_argument("--claude-model", default="claude-fable-5-2")
    parser.add_argument("--codex-model", default="gpt-6.3-astra")
    parser.add_argument(
        "--review-targets",
        nargs="+",
        default=[],
        metavar="PATH",
        help="Codex 검토 대상을 한정할 파일/경로",
    )
    parser.add_argument(
        "--tmp-dir", default=".tmp", help="상세 출력 저장 디렉터리 (상대 경로는 --workdir 기준)"
    )
    parser.add_argument(
        "--timeout", type=_positive_int, default=600, help="각 CLI 호출 타임아웃(초)"
    )
    parser.add_argument("--workdir", default=None, help="작업 디렉터리 (기본: 현재 디렉터리)")
    return parser


def _resolve_under(base: Path, value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else base / path


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)

    stdout_reconfigure = getattr(sys.stdout, "reconfigure", None)
    if stdout_reconfigure is not None:
        # 콘솔 코드 페이지로 표현할 수 없는 문자 때문에 요약 출력이 죽지 않도록 한다.
        stdout_reconfigure(errors="replace")

    workdir = Path(args.workdir).resolve() if args.workdir else Path.cwd()
    config = LoopConfig(
        task_file=_resolve_under(workdir, args.task_file),
        workdir=workdir,
        tmp_dir=_resolve_under(workdir, args.tmp_dir),
        claude_bin=resolve_executable("claude"),
        codex_bin=resolve_executable("codex"),
        claude_model=args.claude_model,
        codex_model=args.codex_model,
        claude_effort=args.claude_effort,
        codex_effort=args.codex_effort,
        max_rounds=args.max_rounds,
        timeout=args.timeout,
        review_targets=tuple(args.review_targets),
    )
    summary_path = config.tmp_dir / SUMMARY_NAME

    # 어떤 파일도 지우거나 쓰기 전에 입력(체크리스트)과 출력 경로의 충돌부터 검사한다.
    collision = find_output_collision(config)
    # 요약 경로가 곧 체크리스트 파일이면 요약으로 원본을 덮어쓰지 않는다.
    summary_is_task_file = collision is not None and _same_path(config.task_file, summary_path)

    result = LoopResult(status=STATUS_ERROR)
    started = time.monotonic()
    try:
        if not workdir.is_dir():
            raise NotADirectoryError("작업 디렉터리가 없습니다: {}".format(workdir))
        if collision is not None:
            result.detail = _collision_detail(config, collision)
        else:
            # 이전 실행의 요약을 이번 결과로 오인하지 않도록 먼저 지운다.
            if summary_path.exists():
                summary_path.unlink()
            result = run_loop(config)
    except Exception as exc:  # 어떤 예외도 PASS로 오인되지 않게 ERROR로 귀결시킨다.
        result.status = STATUS_ERROR
        result.detail = "예상치 못한 예외: {!r}".format(exc)
    elapsed = time.monotonic() - started

    if summary_is_task_file:
        summary_shown = "(작성 생략: 체크리스트 파일과 같은 경로)"
    else:
        summary_shown = display_path(summary_path, workdir)
        try:
            config.tmp_dir.mkdir(parents=True, exist_ok=True)
            _write_text(summary_path, render_summary(config, result))
        except OSError as exc:
            summary_shown = "(작성 실패: {})".format(exc)
            if result.status == STATUS_PASS:
                # 요약을 남기지 못했다면 보고 근거가 없으므로 PASS로 끝내지 않는다.
                result.status = STATUS_ERROR
                result.detail = "{} 작성 실패: {}".format(SUMMARY_NAME, exc)

    print("STATUS: {}".format(result.status))
    print("EXIT_CODE: {}".format(result.exit_code))
    print("ROUNDS: {}/{}".format(result.rounds, config.max_rounds))
    print("DETAIL: {}".format(result.detail or "-"))
    print("ELAPSED_SEC: {:.0f}".format(elapsed))
    print("SUMMARY: {}".format(summary_shown))
    return result.exit_code


if __name__ == "__main__":
    sys.exit(main())
