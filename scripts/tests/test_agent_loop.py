"""scripts/agent_loop.py 단위 테스트.

실제 `claude` / `codex` 를 호출하지 않고 `subprocess.Popen` 을 가짜로 바꿔 검증한다.
(`TestRunCliProcessTree` 만 실제 하위 프로세스를 띄워 타임아웃 동작을 검증한다.)

    python -m unittest discover -s scripts/tests -v
"""

import ast
import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent_loop  # noqa: E402

TASK_TEXT = "# 체크리스트\n- [ ] 항목 A 구현\n- [ ] 항목 B 테스트\n"

PASS_REVIEW = "VERDICT: PASS\n지적 사항 없음.\n"
FAIL_REVIEW = "VERDICT: FAIL\n- foo.py: 경계값 처리 누락\n"


class FakeProcess:
    """`subprocess.Popen` 객체 대역."""

    # 실수로 실제 프로세스 종료 경로를 타면 바로 드러나도록 유효한 PID를 주지 않는다.
    pid = None

    def __init__(self, args, returncode, hang=False):
        self.args = args
        self.returncode = returncode
        self.hang = hang
        self.wait_timeouts = []

    def wait(self, timeout=None):
        self.wait_timeouts.append(timeout)
        if self.hang:
            raise subprocess.TimeoutExpired(self.args, timeout)
        return self.returncode


class FakeCli:
    """`subprocess.Popen` 대역. 호출 순서대로 준비된 Claude/Codex 응답을 돌려준다.

    claude 항목: str(stdout) | (returncode, stdout, stderr)
                 | TimeoutExpired(끝나지 않는 프로세스, output=그때까지의 출력) | 그 외 Exception(실행 실패)
    codex 항목:  str(-o 파일에 쓸 검토 결과) | None(파일 미작성)
                 | (returncode, 검토 결과 또는 None) | TimeoutExpired | 그 외 Exception
    """

    def __init__(self, claude=(), codex=()):
        self.claude_steps = list(claude)
        self.codex_steps = list(codex)
        self.claude_calls = []
        self.codex_calls = []
        self.claude_procs = []
        self.codex_procs = []
        self.review_existed_before_codex = []

    def __call__(self, cmd, **kwargs):
        cmd = list(cmd)
        if cmd[1] == "exec":
            return self._codex(cmd, kwargs)
        return self._claude(cmd, kwargs)

    @staticmethod
    def _emit(kwargs, stdout, stderr):
        for key, text in (("stdout", stdout), ("stderr", stderr)):
            data = text if isinstance(text, bytes) else (text or "").encode("utf-8")
            kwargs[key].write(data)

    def _claude(self, cmd, kwargs):
        self.claude_calls.append((cmd, kwargs))
        step = self.claude_steps.pop(0)
        hang = isinstance(step, subprocess.TimeoutExpired)
        if hang:
            returncode, stdout, stderr = None, step.output, ""
        elif isinstance(step, Exception):
            raise step
        elif isinstance(step, tuple):
            returncode, stdout, stderr = step
        else:
            returncode, stdout, stderr = 0, step, ""
        self._emit(kwargs, stdout, stderr)
        proc = FakeProcess(cmd, returncode, hang=hang)
        self.claude_procs.append(proc)
        return proc

    def _codex(self, cmd, kwargs):
        self.codex_calls.append((cmd, kwargs))
        review_path = Path(cmd[cmd.index("-o") + 1])
        self.review_existed_before_codex.append(review_path.exists())
        step = self.codex_steps.pop(0)
        hang = isinstance(step, subprocess.TimeoutExpired)
        if hang:
            returncode, review = None, None
        elif isinstance(step, Exception):
            raise step
        else:
            returncode, review = step if isinstance(step, tuple) else (0, step)
        if review is not None:
            review_path.write_text(review, encoding="utf-8")
        self._emit(kwargs, "codex 장황한 로그", "codex stderr")
        proc = FakeProcess(cmd, returncode, hang=hang)
        self.codex_procs.append(proc)
        return proc


class UnreadableCapture:
    """읽기만 실패하는 출력 캡처 파일 대역. 쓰기·fileno 등은 실제 임시 파일에 맡긴다."""

    def __init__(self, real, fail_on="read"):
        self._real = real
        self._fail_on = fail_on

    def __enter__(self):
        self._real.__enter__()
        return self

    def __exit__(self, *exc_info):
        return self._real.__exit__(*exc_info)

    def fileno(self):
        return self._real.fileno()

    def write(self, data):
        return self._real.write(data)

    def seek(self, *args):
        if self._fail_on == "seek":
            raise ValueError("seek of closed file")
        return self._real.seek(*args)

    def read(self, *args):
        raise OSError("capture read failed")


def unreadable_captures(*broken_calls, fail_on="read"):
    """run_cli 의 n번째(0부터) 캡처 파일을 읽을 수 없게 만드는 patch.

    run_cli 는 호출마다 stdout, stderr 순으로 임시 파일을 만든다
    (루프 기준 0: Claude stdout, 1: Claude stderr, 2: Codex stdout, 3: Codex stderr).
    """
    real_temporary_file = tempfile.TemporaryFile
    created = []

    def factory(*args, **kwargs):
        handle = real_temporary_file(*args, **kwargs)
        created.append(handle)
        if len(created) - 1 in broken_calls:
            return UnreadableCapture(handle, fail_on=fail_on)
        return handle

    return mock.patch.object(agent_loop.tempfile, "TemporaryFile", side_effect=factory)


class LoopTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.workdir = Path(tmp.name).resolve()
        self.tmp_dir = self.workdir / ".tmp"
        self.tmp_dir.mkdir()
        self.task_file = self.tmp_dir / "task.md"
        self.task_file.write_text(TASK_TEXT, encoding="utf-8")
        self.kill_tree = None

    def run_main(self, fake, extra_args=(), task_file=".tmp/task.md"):
        """main()을 실행하고 (종료 코드, stdout)을 돌려준다."""
        argv = ["--task-file", task_file, "--workdir", str(self.workdir)]
        argv += list(extra_args)
        stdout = io.StringIO()
        with mock.patch.object(agent_loop.subprocess, "Popen", fake), mock.patch.object(
            agent_loop, "_kill_process_tree"
        ) as kill_tree, mock.patch.object(
            agent_loop, "resolve_executable", side_effect=lambda name: name
        ), contextlib.redirect_stdout(stdout):
            code = agent_loop.main(argv)
        self.kill_tree = kill_tree
        return code, stdout.getvalue()

    def read(self, name):
        return (self.tmp_dir / name).read_text(encoding="utf-8")

    def assert_exists(self, *names):
        for name in names:
            self.assertTrue((self.tmp_dir / name).is_file(), name)


class TestLoopFlow(LoopTestCase):
    def test_pass_on_first_round(self):
        fake = FakeCli(claude=["구현 완료: 항목 A, B"], codex=[PASS_REVIEW])
        code, stdout = self.run_main(fake)

        self.assertEqual(code, 0)
        self.assertEqual(len(fake.claude_calls), 1)
        self.assertEqual(len(fake.codex_calls), 1)
        self.assert_exists(
            "loop_summary.md",
            "claude_round_1.md",
            "claude_out.md",
            "codex_round_1.log",
            "codex_review.md",
            "codex_review_round_1.md",
        )
        self.assertEqual(self.read("claude_round_1.md"), "구현 완료: 항목 A, B")
        self.assertEqual(self.read("claude_out.md"), "구현 완료: 항목 A, B")
        self.assertEqual(self.read("codex_review_round_1.md"), PASS_REVIEW)

        summary = self.read("loop_summary.md")
        self.assertIn("최종 상태: PASS (종료 코드 0)", summary)
        self.assertIn("총 라운드 수: 1 / 최대 3", summary)
        self.assertIn("claude-fable-5-2 (effort high)", summary)
        self.assertIn("gpt-6.3-astra (effort medium)", summary)
        self.assertIn("구현 완료: 항목 A, B", summary)
        self.assertIn("VERDICT: PASS", summary)
        self.assertIn(".tmp/claude_round_1.md", summary)
        self.assertIn(".tmp/codex_round_1.log", summary)

        # 1라운드 프롬프트에는 체크리스트 본문과 NEEDS_USER_CONFIRM 지시가 실린다.
        prompt = fake.claude_calls[0][0][-1]
        self.assertIn("항목 A 구현", prompt)
        self.assertIn(".tmp/task.md", prompt)
        self.assertIn("NEEDS_USER_CONFIRM:", prompt)
        self.assertIn("첫 번째 비어있지 않은 줄", prompt)

    def test_stdout_is_short_and_codex_output_not_dumped(self):
        fake = FakeCli(claude=["구현 완료\n" * 500], codex=[PASS_REVIEW])
        code, stdout = self.run_main(fake)

        self.assertEqual(code, 0)
        lines = stdout.splitlines()
        self.assertLessEqual(len(lines), 15)
        self.assertIn("STATUS: PASS", lines)
        self.assertIn("ROUNDS: 1/3", lines)
        self.assertIn("SUMMARY: .tmp/loop_summary.md", lines)
        self.assertNotIn("codex 장황한 로그", stdout)
        self.assertIn("codex 장황한 로그", self.read("codex_round_1.log"))
        self.assertIn("codex stderr", self.read("codex_round_1.log"))

    def test_fail_then_pass(self):
        fake = FakeCli(claude=["1차 구현", "지적 사항 수정"], codex=[FAIL_REVIEW, PASS_REVIEW])
        code, _ = self.run_main(fake)

        self.assertEqual(code, 0)
        self.assertEqual(len(fake.claude_calls), 2)
        self.assertEqual(len(fake.codex_calls), 2)

        first_prompt = fake.claude_calls[0][0][-1]
        second_prompt = fake.claude_calls[1][0][-1]
        self.assertNotIn("codex_review.md", first_prompt)
        self.assertIn(".tmp/codex_review.md", second_prompt)
        self.assertIn("FAIL", second_prompt)
        self.assertIn("NEEDS_USER_CONFIRM:", second_prompt)
        self.assertIn("첫 번째 비어있지 않은 줄", second_prompt)

        # 매 라운드 Codex 호출 전에 이전 codex_review.md 가 지워져 있어야 한다.
        self.assertEqual(fake.review_existed_before_codex, [False, False])
        self.assertEqual(self.read("codex_review_round_1.md"), FAIL_REVIEW)
        self.assertEqual(self.read("codex_review_round_2.md"), PASS_REVIEW)
        self.assertEqual(self.read("claude_out.md"), "지적 사항 수정")

        summary = self.read("loop_summary.md")
        self.assertIn("최종 상태: PASS", summary)
        self.assertIn("총 라운드 수: 2 / 최대 3", summary)
        self.assertIn("지적 사항 수정", summary)

    def test_three_consecutive_fails(self):
        fake = FakeCli(claude=["r1", "r2", "r3"], codex=[FAIL_REVIEW] * 3)
        code, stdout = self.run_main(fake)

        self.assertEqual(code, 1)
        self.assertEqual(len(fake.claude_calls), 3)
        self.assertEqual(len(fake.codex_calls), 3)
        for round_no in (1, 2, 3):
            self.assert_exists(
                "claude_round_{}.md".format(round_no),
                "codex_round_{}.log".format(round_no),
                "codex_review_round_{}.md".format(round_no),
            )
        self.assertIn("STATUS: FAIL", stdout)
        self.assertIn("ROUNDS: 3/3", stdout)
        summary = self.read("loop_summary.md")
        self.assertIn("최종 상태: FAIL (종료 코드 1)", summary)
        self.assertIn("경계값 처리 누락", summary)
        self.assertIn(".tmp/codex_review_round_3.md", summary)

    def test_max_rounds_option_limits_loop(self):
        fake = FakeCli(claude=["r1"], codex=[FAIL_REVIEW])
        code, _ = self.run_main(fake, ["--max-rounds", "1"])

        self.assertEqual(code, 1)
        self.assertEqual(len(fake.claude_calls), 1)
        self.assertEqual(len(fake.codex_calls), 1)


class TestNeedsUserConfirm(LoopTestCase):
    """Claude 출력의 첫 번째 비어있지 않은 줄만 보고 사용자 확인 요청을 감지한다."""

    def test_first_line_marker_stops_before_codex(self):
        output = "NEEDS_USER_CONFIRM: 인터페이스 구조 변경이 필요합니다.\n상세 설명\n"
        fake = FakeCli(claude=[output], codex=[PASS_REVIEW])
        code, stdout = self.run_main(fake)

        self.assertEqual(code, 2)
        self.assertEqual(len(fake.codex_calls), 0)
        self.assertIn("STATUS: NEEDS_USER_CONFIRM", stdout)
        summary = self.read("loop_summary.md")
        self.assertIn("최종 상태: NEEDS_USER_CONFIRM (종료 코드 2)", summary)
        self.assertIn("인터페이스 구조 변경이 필요합니다.", summary)
        self.assertFalse((self.tmp_dir / "codex_review.md").exists())

    def test_marker_after_bom_and_blank_lines_stops_before_codex(self):
        for output in (
            "\ufeffNEEDS_USER_CONFIRM: 이유\n",
            "\n\r\n  \n  **NEEDS_USER_CONFIRM:** 이유\n본문\n",
            "\ufeff\n\nNEEDS_USER_CONFIRM: 이유",
        ):
            with self.subTest(output=output):
                fake = FakeCli(claude=[output], codex=[PASS_REVIEW])
                code, _ = self.run_main(fake)
                self.assertEqual(code, 2)
                self.assertEqual(len(fake.codex_calls), 0)

    def test_marker_in_second_round_stops_loop(self):
        fake = FakeCli(
            claude=["1차 구현", "NEEDS_USER_CONFIRM: 범위 밖 수정 필요"],
            codex=[FAIL_REVIEW, PASS_REVIEW],
        )
        code, _ = self.run_main(fake)

        self.assertEqual(code, 2)
        self.assertEqual(len(fake.codex_calls), 1)

    def test_marker_after_first_line_is_ignored(self):
        # 둘째 줄 이후의 마커는 예시·설명으로 보고 Codex 검토로 진행한다.
        outputs = [
            "구현 완료.\nNEEDS_USER_CONFIRM: 예시 문구\n",
            "구현 완료. 프롬프트 예시:\n```text\nNEEDS_USER_CONFIRM: 예시 문구\n```\n",
            "\n\n요약\n\n**NEEDS_USER_CONFIRM:** 은 첫 줄에만 씁니다.\n",
        ]
        for output in outputs:
            with self.subTest(output=output):
                fake = FakeCli(claude=[output], codex=[PASS_REVIEW])
                code, stdout = self.run_main(fake)
                self.assertEqual(code, 0)
                self.assertEqual(len(fake.codex_calls), 1)
                self.assertIn("STATUS: PASS", stdout)

    def test_has_confirm_marker(self):
        detect = agent_loop.has_confirm_marker
        self.assertTrue(detect("NEEDS_USER_CONFIRM: 이유"))
        self.assertTrue(detect("NEEDS_USER_CONFIRM:"))
        self.assertTrue(detect("   NEEDS_USER_CONFIRM: 이유\n본문"))
        self.assertTrue(detect("\tNEEDS_USER_CONFIRM: 이유"))
        self.assertTrue(detect("**NEEDS_USER_CONFIRM:** 이유"))
        self.assertTrue(detect("\ufeffNEEDS_USER_CONFIRM: 이유"))
        self.assertTrue(detect("\ufeff\n \n\r\nNEEDS_USER_CONFIRM: 이유\r\n본문"))
        # 둘째 줄 이후는 보지 않는다.
        self.assertFalse(detect("요약\nNEEDS_USER_CONFIRM: 이유\n"))
        self.assertFalse(detect("요약\n\nNEEDS_USER_CONFIRM: 이유\n"))
        self.assertFalse(detect("```text\nNEEDS_USER_CONFIRM: 예시\n```\n"))
        # 첫 줄이라도 마커로 시작하지 않으면 감지하지 않는다.
        self.assertFalse(detect("이번에는 NEEDS_USER_CONFIRM: 을 출력하지 않았습니다."))
        self.assertFalse(detect("`NEEDS_USER_CONFIRM:` 은 필요하지 않았습니다."))
        self.assertFalse(detect("- NEEDS_USER_CONFIRM: 이유"))
        self.assertFalse(detect("NEEDS_USER_CONFIRM 이유"))
        # 대소문자는 정확히 구분한다.
        self.assertFalse(detect("needs_user_confirm: 이유"))
        self.assertFalse(detect("Needs_User_Confirm: 이유"))
        self.assertFalse(detect(""))
        self.assertFalse(detect("\ufeff\n  \n"))

    def test_has_confirm_marker_requires_balanced_emphasis(self):
        detect = agent_loop.has_confirm_marker
        # 짝이 맞는 강조만 인정한다.
        self.assertTrue(detect("**NEEDS_USER_CONFIRM:** 이유"))
        self.assertTrue(detect("**NEEDS_USER_CONFIRM:**"))
        self.assertTrue(detect("**NEEDS_USER_CONFIRM: 이유**"))
        self.assertTrue(detect("  **NEEDS_USER_CONFIRM: 이유**  \n본문"))
        # 강조 없는 마커 뒤 본문의 강조는 마커와 무관하다.
        self.assertTrue(detect("NEEDS_USER_CONFIRM: **중요** 이유"))
        # 강조가 닫히지 않은 입력(Codex 검토 재현 사례)
        self.assertFalse(detect("**NEEDS_USER_CONFIRM: 이유"))
        self.assertFalse(detect("**NEEDS_USER_CONFIRM:"))
        self.assertFalse(detect("**NEEDS_USER_CONFIRM: 이유\n본문**"))
        self.assertFalse(detect("**NEEDS_USER_CONFIRM: 이유 **중요**"))
        self.assertFalse(detect("**NEEDS_USER_CONFIRM: 이유** 그리고 **미완"))
        # 강조가 열리지 않은 입력
        self.assertFalse(detect("NEEDS_USER_CONFIRM:** 이유"))
        self.assertFalse(detect("NEEDS_USER_CONFIRM:**"))
        # 강조 기호 개수가 다른 입력
        self.assertFalse(detect("*NEEDS_USER_CONFIRM:* 이유"))
        self.assertFalse(detect("***NEEDS_USER_CONFIRM:*** 이유"))

    def test_unbalanced_emphasis_marker_does_not_stop_loop(self):
        # 강조가 닫히지 않은 첫 줄은 확인 요청이 아니므로 Codex 검토로 진행한다.
        for output in ("**NEEDS_USER_CONFIRM: 이유\n", "NEEDS_USER_CONFIRM:** 이유\n"):
            with self.subTest(output=output):
                fake = FakeCli(claude=[output], codex=[PASS_REVIEW])
                code, stdout = self.run_main(fake)
                self.assertEqual(code, 0)
                self.assertEqual(len(fake.codex_calls), 1)
                self.assertIn("STATUS: PASS", stdout)

    def test_has_confirm_marker_accepts_emphasized_reason_after_colon(self):
        detect = agent_loop.has_confirm_marker
        # 콜론 직후 이유를 정상적으로 강조한 입력(Codex 검토 재현 사례)
        self.assertTrue(detect("NEEDS_USER_CONFIRM:**이유**"))
        self.assertTrue(detect("NEEDS_USER_CONFIRM:**이유** 상세 설명"))
        self.assertTrue(detect("NEEDS_USER_CONFIRM:**범위 밖 구조 변경** 필요"))
        self.assertTrue(detect("\ufeff\n  NEEDS_USER_CONFIRM:**이유**  \n본문"))
        # 콜론 직후 강조의 짝이 맞지 않는 입력은 계속 거부한다.
        self.assertFalse(detect("NEEDS_USER_CONFIRM:**이유"))
        self.assertFalse(detect("NEEDS_USER_CONFIRM:**이유\n본문**"))
        self.assertFalse(detect("NEEDS_USER_CONFIRM:** 이유"))
        self.assertFalse(detect("NEEDS_USER_CONFIRM:** 이유 **중요**"))
        self.assertFalse(detect("NEEDS_USER_CONFIRM:**이유 **"))
        self.assertFalse(detect("NEEDS_USER_CONFIRM:**"))
        self.assertFalse(detect("NEEDS_USER_CONFIRM:****"))
        self.assertFalse(detect("NEEDS_USER_CONFIRM:** **"))

    def test_emphasized_reason_after_colon_stops_before_codex(self):
        fake = FakeCli(claude=["NEEDS_USER_CONFIRM:**이유**\n상세 설명\n"], codex=[PASS_REVIEW])
        code, stdout = self.run_main(fake)
        self.assertEqual(code, 2)
        self.assertEqual(len(fake.codex_calls), 0)
        self.assertIn("STATUS: NEEDS_USER_CONFIRM", stdout)


class TestErrors(LoopTestCase):
    def assert_error(self, fake, extra_args=()):
        code, stdout = self.run_main(fake, extra_args)
        self.assertEqual(code, 3)
        self.assertIn("STATUS: ERROR", stdout)
        self.assertIn("최종 상태: ERROR (종료 코드 3)", self.read("loop_summary.md"))
        return stdout

    def test_codex_review_without_verdict(self):
        fake = FakeCli(claude=["구현"], codex=["전반적으로 괜찮아 보입니다.\n"])
        self.assert_error(fake)
        self.assertEqual(len(fake.claude_calls), 1)

    def test_codex_review_with_both_verdicts_on_one_line(self):
        fake = FakeCli(claude=["구현"], codex=["VERDICT: PASS 또는 VERDICT: FAIL\n"])
        self.assert_error(fake)

    def test_codex_review_with_invalid_first_line_verdict(self):
        reviews = [
            "VERDICT: pass / verdict: fail\n",
            "VERDICT: PASS_2\n",
            "VERDICT: PASS 불가\n",
        ]
        for review in reviews:
            with self.subTest(review=review):
                fake = FakeCli(claude=["구현"], codex=[review])
                self.assert_error(fake)
                self.assertEqual(len(fake.claude_calls), 1)

    def test_codex_review_with_unbalanced_emphasis_verdict(self):
        # 짝이 맞지 않는 강조는 PASS 로 오판하지 않고 ERROR(3)로 처리한다(Codex 검토 재현 사례).
        reviews = [
            "VERDICT: PASS**\n",
            "**VERDICT: PASS\n",
            "**VERDICT:** **PASS\n",
            "VERDICT: FAIL**\n지적 사항\n",
        ]
        for review in reviews:
            with self.subTest(review=review):
                fake = FakeCli(claude=["구현"], codex=[review])
                stdout = self.assert_error(fake)
                self.assertIn("판정을 파싱할 수 없습니다", stdout)
                self.assertEqual(len(fake.claude_calls), 1)

    def test_codex_review_with_verdict_only_after_first_line(self):
        # 첫 줄이 일반 문장·코드 펜스이면 뒤에 VERDICT: PASS 가 있어도 판정으로 보지 않는다.
        reviews = [
            "검토 결과입니다.\nVERDICT: PASS\n",
            "판정 형식 예시:\n```\nVERDICT: PASS\n```\n",
            "```\nVERDICT: PASS\n```\n",
            "```text\nVERDICT: PASS\n```\nVERDICT: PASS\n",
            # 3라운드 Codex 검토에서 PASS 로 오판되던 재현 사례
            "intro\n2. example\n   ```text\nVERDICT: PASS\n   ```",
            "intro\n2. example\n   ```text\nVERDICT: PASS\n   ```\n",
        ]
        for review in reviews:
            with self.subTest(review=review):
                fake = FakeCli(claude=["구현"], codex=[review])
                stdout = self.assert_error(fake)
                self.assertIn("판정을 파싱할 수 없습니다", stdout)
                self.assertEqual(len(fake.claude_calls), 1)

    def test_first_line_pass_wins_over_fail_examples_in_body(self):
        reviews = [
            "VERDICT: PASS\n...\nVERDICT: FAIL\n",
            "VERDICT: PASS\n```\nVERDICT: FAIL\n```\n",
            "VERDICT: PASS\n- 예전 출력: `VERDICT: FAIL`\n> 최종 판정: FAIL\n",
            "\ufeff\n\n**VERDICT: PASS**\n\n**VERDICT:** **FAIL** 예시는 더 이상 오판되지 않음\n",
        ]
        for review in reviews:
            with self.subTest(review=review):
                fake = FakeCli(claude=["구현"], codex=[review])
                code, stdout = self.run_main(fake)
                self.assertEqual(code, 0)
                self.assertIn("STATUS: PASS", stdout)
                self.assertIn("ROUNDS: 1/3", stdout)

    def test_first_line_fail_wins_over_pass_examples_in_body(self):
        review = "판정: FAIL\n```\nVERDICT: PASS\n```\nVERDICT: PASS\n"
        fake = FakeCli(claude=["r1", "r2", "r3"], codex=[review] * 3)
        code, stdout = self.run_main(fake)

        self.assertEqual(code, 1)
        self.assertEqual(len(fake.codex_calls), 3)
        self.assertIn("STATUS: FAIL", stdout)

    def test_codex_nonzero_exit_is_not_pass(self):
        # 검토 파일에 PASS 가 적혀 있어도 종료 코드가 0이 아니면 ERROR.
        fake = FakeCli(claude=["구현"], codex=[(1, PASS_REVIEW)])
        self.assert_error(fake)
        self.assert_exists("codex_round_1.log")

    def test_codex_timeout(self):
        fake = FakeCli(claude=["구현"], codex=[subprocess.TimeoutExpired(["codex"], 600)])
        stdout = self.assert_error(fake)
        self.assertIn("타임아웃", stdout)
        # 타임아웃 시 직접 실행한 프로세스뿐 아니라 프로세스 트리를 종료한다.
        self.kill_tree.assert_called_once_with(fake.codex_procs[0])
        self.assertIn("codex 장황한 로그", self.read("codex_round_1.log"))

    def test_codex_empty_review(self):
        fake = FakeCli(claude=["구현"], codex=["  \n"])
        self.assert_error(fake)

    def test_codex_missing_review_file(self):
        fake = FakeCli(claude=["구현"], codex=[None])
        self.assert_error(fake)

    def test_stale_review_from_previous_run_is_not_reused(self):
        (self.tmp_dir / "codex_review.md").write_text(PASS_REVIEW, encoding="utf-8")
        fake = FakeCli(claude=["구현"], codex=[None])
        self.assert_error(fake)
        self.assertEqual(fake.review_existed_before_codex, [False])

    def test_codex_executable_missing(self):
        fake = FakeCli(claude=["구현"], codex=[FileNotFoundError("codex")])
        self.assert_error(fake)

    def test_claude_nonzero_exit_skips_codex(self):
        fake = FakeCli(claude=[(1, "부분 출력", "인증 오류")], codex=[PASS_REVIEW])
        self.assert_error(fake)
        self.assertEqual(len(fake.codex_calls), 0)
        # 실패 시에는 stderr 도 함께 저장한다.
        saved = self.read("claude_round_1.md")
        self.assertIn("부분 출력", saved)
        self.assertIn("인증 오류", saved)

    def test_claude_timeout_skips_codex(self):
        fake = FakeCli(
            claude=[subprocess.TimeoutExpired(["claude"], 600, output=b"partial")],
            codex=[PASS_REVIEW],
        )
        stdout = self.assert_error(fake)
        self.assertIn("타임아웃", stdout)
        self.assertEqual(len(fake.codex_calls), 0)
        self.assertIn("partial", self.read("claude_round_1.md"))
        self.kill_tree.assert_called_once_with(fake.claude_procs[0])

    def test_no_tree_kill_without_timeout(self):
        fake = FakeCli(claude=["구현"], codex=[PASS_REVIEW])
        code, _ = self.run_main(fake)
        self.assertEqual(code, 0)
        self.kill_tree.assert_not_called()

    def test_missing_task_file(self):
        self.task_file.unlink()
        fake = FakeCli()
        self.assert_error(fake)
        self.assertEqual(len(fake.claude_calls), 0)

    def test_empty_task_file(self):
        self.task_file.write_text("\n", encoding="utf-8")
        fake = FakeCli()
        self.assert_error(fake)
        self.assertEqual(len(fake.claude_calls), 0)

    def test_stale_summary_is_replaced(self):
        (self.tmp_dir / "loop_summary.md").write_text("최종 상태: PASS", encoding="utf-8")
        fake = FakeCli(claude=["구현"], codex=["판정 없음"])
        self.assert_error(fake)
        self.assertNotIn("최종 상태: PASS", self.read("loop_summary.md"))


class TestCaptureReadFailure(LoopTestCase):
    """출력 캡처를 읽지 못하면 빈 출력으로 넘기지 않고 ERROR(3)로 중단한다."""

    CONFIRM_OUTPUT = "NEEDS_USER_CONFIRM: 범위 밖 구조 변경 필요\n"

    def assert_capture_error(self, fake, *broken_calls, **kwargs):
        with unreadable_captures(*broken_calls, **kwargs):
            code, stdout = self.run_main(fake)
        self.assertEqual(code, 3)
        self.assertIn("STATUS: ERROR", stdout)
        self.assertIn("읽을 수 없습니다", stdout)
        summary = self.read("loop_summary.md")
        self.assertIn("최종 상태: ERROR (종료 코드 3)", summary)
        self.assertIn("읽을 수 없습니다", summary)
        return stdout

    def test_claude_stdout_read_failure_does_not_reach_codex(self):
        # 종료 코드가 0이어도, 확인 요청 여부를 검사하지 못했으므로 Codex 로 넘어가지 않는다.
        fake = FakeCli(claude=[self.CONFIRM_OUTPUT], codex=[PASS_REVIEW])
        stdout = self.assert_capture_error(fake, 0)

        self.assertEqual(len(fake.claude_calls), 1)
        self.assertEqual(len(fake.codex_calls), 0)
        self.assertIn("1라운드 Claude 호출 실패", stdout)
        self.assertIn("stdout", stdout)
        self.assertIn("ROUNDS: 1/3", stdout)
        self.assertFalse((self.tmp_dir / "codex_review.md").exists())

    def test_claude_stdout_seek_failure_does_not_reach_codex(self):
        fake = FakeCli(claude=["구현 완료"], codex=[PASS_REVIEW])
        self.assert_capture_error(fake, 0, fail_on="seek")
        self.assertEqual(len(fake.codex_calls), 0)

    def test_claude_stderr_read_failure_keeps_stdout_and_stops(self):
        fake = FakeCli(claude=["구현 완료 요약"], codex=[PASS_REVIEW])
        stdout = self.assert_capture_error(fake, 1)

        self.assertEqual(len(fake.codex_calls), 0)
        self.assertIn("stderr", stdout)
        # 읽을 수 있었던 stdout 은 로그와 요약에 남긴다.
        self.assertIn("구현 완료 요약", self.read("claude_round_1.md"))
        self.assertIn("구현 완료 요약", self.read("loop_summary.md"))

    def test_claude_read_failure_in_second_round(self):
        fake = FakeCli(claude=["1차 구현", self.CONFIRM_OUTPUT], codex=[FAIL_REVIEW, PASS_REVIEW])
        # 0·1: 1라운드 Claude, 2·3: 1라운드 Codex, 4: 2라운드 Claude stdout
        stdout = self.assert_capture_error(fake, 4)

        self.assertEqual(len(fake.claude_calls), 2)
        self.assertEqual(len(fake.codex_calls), 1)
        self.assertIn("2라운드 Claude 호출 실패", stdout)
        self.assertIn("ROUNDS: 2/3", stdout)

    def test_codex_capture_read_failure_is_not_pass(self):
        for broken_call in (2, 3):
            with self.subTest(broken_call=broken_call):
                fake = FakeCli(claude=["구현"], codex=[PASS_REVIEW])
                stdout = self.assert_capture_error(fake, broken_call)
                self.assertIn("1라운드 Codex 호출 실패", stdout)
                self.assert_exists("codex_round_1.log")

    def test_timeout_and_read_failure_are_both_reported(self):
        fake = FakeCli(
            claude=[subprocess.TimeoutExpired(["claude"], 600, output=b"partial")],
            codex=[PASS_REVIEW],
        )
        stdout = self.assert_capture_error(fake, 0)

        self.assertIn("타임아웃", stdout)
        self.assertEqual(len(fake.codex_calls), 0)
        self.kill_tree.assert_called_once_with(fake.claude_procs[0])

    def test_read_capture_reports_error_instead_of_empty_output(self):
        text, error = agent_loop._read_capture(io.BytesIO("한글\r\n둘째\r".encode("utf-8")), "stdout")
        self.assertEqual((text, error), ("한글\n둘째\n", ""))
        # 정상적으로 읽은 빈 출력은 오류가 아니다.
        self.assertEqual(agent_loop._read_capture(io.BytesIO(), "stdout"), ("", ""))

        for fail_on, raised in (("read", "capture read failed"), ("seek", "seek of closed file")):
            with self.subTest(fail_on=fail_on):
                handle = UnreadableCapture(io.BytesIO(b"data"), fail_on=fail_on)
                text, error = agent_loop._read_capture(handle, "stderr")
                self.assertEqual(text, "")
                self.assertIn("stderr", error)
                self.assertIn(raised, error)

        closed = io.BytesIO(b"data")
        closed.close()
        text, error = agent_loop._read_capture(closed, "stdout")
        self.assertEqual(text, "")
        self.assertIn("stdout", error)

    def test_failure_reason(self):
        result = agent_loop.CliResult
        self.assertEqual(result(returncode=7).failure_reason(5), "종료 코드 7")
        self.assertEqual(result(returncode=None, timed_out=True).failure_reason(5), "타임아웃(5초) 발생")
        self.assertEqual(result(returncode=0, error="읽기 실패").failure_reason(5), "읽기 실패")
        self.assertFalse(result(returncode=0, error="읽기 실패").ok)
        both = result(returncode=None, timed_out=True, error="읽기 실패").failure_reason(5)
        self.assertIn("타임아웃(5초) 발생", both)
        self.assertIn("읽기 실패", both)


class TestPathCollision(LoopTestCase):
    """체크리스트(입력) 파일이 출력 파일 경로와 겹치면 아무것도 지우거나 쓰지 않는다."""

    def use_task_file(self, name):
        self.task_file.unlink()
        path = self.tmp_dir / name
        path.write_text(TASK_TEXT, encoding="utf-8")
        return path

    def test_task_file_is_summary_path(self):
        path = self.use_task_file("loop_summary.md")
        fake = FakeCli(claude=["구현"], codex=[PASS_REVIEW])
        code, stdout = self.run_main(fake, task_file=".tmp/loop_summary.md")

        self.assertEqual(code, 3)
        self.assertIn("STATUS: ERROR", stdout)
        self.assertIn("같은 경로", stdout)
        self.assertIn("SUMMARY: (작성 생략", stdout)
        self.assertEqual(len(fake.claude_calls), 0)
        self.assertEqual(len(fake.codex_calls), 0)
        # 원본은 삭제되지도, 요약으로 덮어써지지도 않는다.
        self.assertEqual(path.read_text(encoding="utf-8"), TASK_TEXT)
        self.assertEqual(sorted(p.name for p in self.tmp_dir.iterdir()), ["loop_summary.md"])

    def test_task_file_is_review_path(self):
        path = self.use_task_file("codex_review.md")
        fake = FakeCli(claude=["구현"], codex=[PASS_REVIEW])
        code, stdout = self.run_main(fake, task_file=".tmp/codex_review.md")

        self.assertEqual(code, 3)
        self.assertEqual(len(fake.claude_calls), 0)
        self.assertEqual(len(fake.codex_calls), 0)
        self.assertEqual(path.read_text(encoding="utf-8"), TASK_TEXT)
        # 요약 경로와는 겹치지 않으므로 ERROR 요약은 남긴다.
        summary = self.read("loop_summary.md")
        self.assertIn("최종 상태: ERROR (종료 코드 3)", summary)
        self.assertIn("같은 경로", summary)
        self.assertIn("SUMMARY: .tmp/loop_summary.md", stdout)

    def test_task_file_is_any_other_output_path(self):
        for name in (
            "claude_out.md",
            "claude_round_1.md",
            "codex_round_2.log",
            "codex_review_round_3.md",
        ):
            with self.subTest(name=name):
                path = self.tmp_dir / name
                path.write_text(TASK_TEXT, encoding="utf-8")
                fake = FakeCli(claude=["구현"], codex=[PASS_REVIEW])
                code, _ = self.run_main(fake, task_file=".tmp/" + name)

                self.assertEqual(code, 3)
                self.assertEqual(len(fake.claude_calls), 0)
                self.assertEqual(path.read_text(encoding="utf-8"), TASK_TEXT)
                path.unlink()

    def test_collision_through_differently_spelled_path(self):
        path = self.use_task_file("codex_review.md")
        fake = FakeCli(claude=["구현"], codex=[PASS_REVIEW])
        code, _ = self.run_main(fake, task_file=".tmp/../.tmp/./codex_review.md")

        self.assertEqual(code, 3)
        self.assertEqual(len(fake.claude_calls), 0)
        self.assertEqual(path.read_text(encoding="utf-8"), TASK_TEXT)

    @unittest.skipUnless(os.path.normcase("A") == "a", "대소문자를 구분하지 않는 경로 전용")
    def test_collision_ignores_case_on_case_insensitive_paths(self):
        path = self.use_task_file("codex_review.md")
        fake = FakeCli(claude=["구현"], codex=[PASS_REVIEW])
        code, _ = self.run_main(fake, task_file=".tmp/CODEX_REVIEW.MD")

        self.assertEqual(code, 3)
        self.assertEqual(len(fake.claude_calls), 0)
        self.assertEqual(path.read_text(encoding="utf-8"), TASK_TEXT)

    def test_round_file_beyond_max_rounds_is_not_a_collision(self):
        # --max-rounds 1 이면 claude_round_2.md 는 출력 파일이 아니다.
        self.use_task_file("claude_round_2.md")
        fake = FakeCli(claude=["구현"], codex=[PASS_REVIEW])
        code, _ = self.run_main(
            fake, ["--max-rounds", "1"], task_file=".tmp/claude_round_2.md"
        )
        self.assertEqual(code, 0)

    def test_find_output_collision(self):
        def config_for(task_file, max_rounds=3):
            return agent_loop.LoopConfig(
                task_file=task_file,
                workdir=self.workdir,
                tmp_dir=self.tmp_dir,
                claude_bin="claude",
                codex_bin="codex",
                max_rounds=max_rounds,
            )

        self.assertIsNone(agent_loop.find_output_collision(config_for(self.task_file)))
        self.assertIsNone(
            agent_loop.find_output_collision(config_for(self.workdir / "codex_review.md"))
        )
        for name in ("loop_summary.md", "codex_review.md", "claude_out.md", "codex_round_3.log"):
            self.assertEqual(
                agent_loop.find_output_collision(config_for(self.tmp_dir / name)),
                self.tmp_dir / name,
            )

    def test_run_loop_itself_refuses_collision(self):
        path = self.use_task_file("codex_review.md")
        config = agent_loop.LoopConfig(
            task_file=path,
            workdir=self.workdir,
            tmp_dir=self.tmp_dir,
            claude_bin="claude",
            codex_bin="codex",
        )
        fake = FakeCli(claude=["구현"], codex=[PASS_REVIEW])
        with mock.patch.object(agent_loop.subprocess, "Popen", fake):
            result = agent_loop.run_loop(config)

        self.assertEqual(result.status, agent_loop.STATUS_ERROR)
        self.assertEqual(len(fake.claude_calls), 0)
        self.assertEqual(path.read_text(encoding="utf-8"), TASK_TEXT)


class TestProgressKeptOnException(LoopTestCase):
    """로그 저장·검토 결과 복사 중 예외가 나도 그때까지의 진행 정보를 요약에 남긴다."""

    def test_review_copy_failure_in_second_round(self):
        real_copyfile = shutil.copyfile
        calls = []

        def flaky_copyfile(src, dst):
            calls.append(dst)
            if len(calls) == 2:
                raise OSError("disk full")
            return real_copyfile(src, dst)

        fake = FakeCli(claude=["1차 구현", "2차 수정 완료"], codex=[FAIL_REVIEW, PASS_REVIEW])
        with mock.patch.object(agent_loop.shutil, "copyfile", side_effect=flaky_copyfile):
            code, stdout = self.run_main(fake)

        # 검토 결과에 PASS 가 있어도 예외가 났으면 PASS 로 끝내지 않는다.
        self.assertEqual(code, 3)
        self.assertIn("STATUS: ERROR", stdout)
        self.assertIn("ROUNDS: 2/3", stdout)
        self.assertIn("disk full", stdout)

        summary = self.read("loop_summary.md")
        self.assertIn("최종 상태: ERROR (종료 코드 3)", summary)
        self.assertIn("총 라운드 수: 2 / 최대 3", summary)
        self.assertIn("disk full", summary)
        self.assertIn("2차 수정 완료", summary)
        self.assertIn("VERDICT: PASS", summary)
        for name in (
            "claude_round_1.md",
            "codex_round_1.log",
            "codex_review_round_1.md",
            "claude_round_2.md",
            "codex_round_2.log",
        ):
            self.assertIn(".tmp/" + name, summary)
        self.assertNotIn(".tmp/codex_review_round_2.md", summary)

    def test_log_write_failure_keeps_claude_progress(self):
        real_write_text = agent_loop._write_text

        def flaky_write_text(path, text):
            if Path(path).name == "codex_round_1.log":
                raise OSError("log write denied")
            return real_write_text(path, text)

        fake = FakeCli(claude=["1차 구현 요약"], codex=[PASS_REVIEW])
        with mock.patch.object(agent_loop, "_write_text", side_effect=flaky_write_text):
            code, stdout = self.run_main(fake)

        self.assertEqual(code, 3)
        self.assertIn("ROUNDS: 1/3", stdout)
        summary = self.read("loop_summary.md")
        self.assertIn("총 라운드 수: 1 / 최대 3", summary)
        self.assertIn("log write denied", summary)
        self.assertIn("1차 구현 요약", summary)
        self.assertIn(".tmp/claude_round_1.md", summary)

    def test_claude_log_write_failure_keeps_last_output(self):
        real_write_text = agent_loop._write_text

        def flaky_write_text(path, text):
            if Path(path).name == "claude_round_1.md":
                raise OSError("log write denied")
            return real_write_text(path, text)

        fake = FakeCli(claude=["1차 구현 요약"], codex=[PASS_REVIEW])
        with mock.patch.object(agent_loop, "_write_text", side_effect=flaky_write_text):
            code, _ = self.run_main(fake)

        self.assertEqual(code, 3)
        self.assertEqual(len(fake.codex_calls), 0)
        summary = self.read("loop_summary.md")
        self.assertIn("총 라운드 수: 1 / 최대 3", summary)
        self.assertIn("1차 구현 요약", summary)


class TestCommandArguments(LoopTestCase):
    def test_default_command_arguments(self):
        fake = FakeCli(claude=["구현"], codex=[PASS_REVIEW])
        code, _ = self.run_main(fake)
        self.assertEqual(code, 0)

        claude_cmd, claude_kwargs = fake.claude_calls[0]
        self.assertEqual(
            claude_cmd[:-1],
            [
                "claude",
                "-p",
                "--model",
                "claude-fable-5-2",
                "--effort",
                "high",
                "--dangerously-skip-permissions",
                "--no-session-persistence",
                "--",
            ],
        )

        codex_cmd, codex_kwargs = fake.codex_calls[0]
        self.assertEqual(
            codex_cmd[:-1],
            [
                "codex",
                "exec",
                "--model",
                "gpt-6.3-astra",
                "--effort",
                "medium",
                "--ephemeral",
                "-s",
                "read-only",
                "-o",
                str(self.tmp_dir / "codex_review.md"),
            ],
        )

        for kwargs in (claude_kwargs, codex_kwargs):
            self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
            # 하위 프로세스가 파이프를 쥐고 대기시키지 못하도록 출력은 파일로 받는다.
            self.assertIsNot(kwargs["stdout"], subprocess.PIPE)
            self.assertIsNot(kwargs["stderr"], subprocess.PIPE)
            self.assertTrue(hasattr(kwargs["stdout"], "fileno"))
            self.assertTrue(hasattr(kwargs["stderr"], "fileno"))
            self.assertEqual(Path(kwargs["cwd"]), self.workdir)
        for proc in (fake.claude_procs[0], fake.codex_procs[0]):
            self.assertEqual(proc.wait_timeouts, [600])

    def test_custom_models_efforts_and_timeout(self):
        fake = FakeCli(claude=["구현"], codex=[PASS_REVIEW])
        code, _ = self.run_main(
            fake,
            [
                "--claude-model", "claude-x",
                "--claude-effort", "medium",
                "--codex-model", "gpt-x",
                "--codex-effort", "high",
                "--timeout", "42",
                "--tmp-dir", "out/logs",
            ],
        )
        self.assertEqual(code, 0)

        claude_cmd, _ = fake.claude_calls[0]
        self.assertEqual(claude_cmd[claude_cmd.index("--model") + 1], "claude-x")
        self.assertEqual(claude_cmd[claude_cmd.index("--effort") + 1], "medium")
        self.assertEqual(fake.claude_procs[0].wait_timeouts, [42])

        codex_cmd, _ = fake.codex_calls[0]
        self.assertEqual(codex_cmd[codex_cmd.index("--model") + 1], "gpt-x")
        self.assertEqual(codex_cmd[codex_cmd.index("--effort") + 1], "high")
        self.assertEqual(codex_cmd[codex_cmd.index("-s") + 1], "read-only")
        self.assertEqual(
            codex_cmd[codex_cmd.index("-o") + 1],
            str(self.workdir / "out" / "logs" / "codex_review.md"),
        )
        self.assertEqual(fake.codex_procs[0].wait_timeouts, [42])
        self.assertTrue((self.workdir / "out" / "logs" / "loop_summary.md").is_file())

    def test_codex_prompt_is_read_only_single_line_with_verdict_instruction(self):
        fake = FakeCli(claude=["구현"], codex=[PASS_REVIEW])
        self.run_main(fake)

        prompt = fake.codex_calls[0][0][-1]
        self.assertNotIn("\n", prompt)
        self.assertIn("읽기 전용", prompt)
        self.assertIn(".tmp/task.md", prompt)
        self.assertIn("git diff", prompt)
        self.assertIn("VERDICT: PASS", prompt)
        self.assertIn("VERDICT: FAIL", prompt)
        self.assertIn("첫 번째 비어있지 않은 줄", prompt)
        self.assertIn("단독으로", prompt)
        self.assertNotIn("검토 대상은 다음 경로로 한정", prompt)

    def test_review_targets_in_codex_prompt(self):
        fake = FakeCli(claude=["구현"], codex=[PASS_REVIEW])
        code, _ = self.run_main(
            fake, ["--review-targets", "scripts/agent_loop.py", "AGENTS.md"]
        )
        self.assertEqual(code, 0)

        prompt = fake.codex_calls[0][0][-1]
        self.assertIn("검토 대상은 다음 경로로 한정", prompt)
        self.assertIn("scripts/agent_loop.py", prompt)
        self.assertIn("AGENTS.md", prompt)
        self.assertIn("scripts/agent_loop.py, AGENTS.md", self.read("loop_summary.md"))


class TestArgumentParsing(unittest.TestCase):
    def parse_error_code(self, argv):
        with self.assertRaises(SystemExit) as caught, contextlib.redirect_stderr(io.StringIO()):
            agent_loop.build_parser().parse_args(argv)
        return caught.exception.code

    def test_defaults(self):
        args = agent_loop.build_parser().parse_args(["--task-file", "t.md"])
        self.assertEqual(args.claude_effort, "high")
        self.assertEqual(args.codex_effort, "medium")
        self.assertEqual(args.max_rounds, 3)
        self.assertEqual(args.claude_model, "claude-fable-5-2")
        self.assertEqual(args.codex_model, "gpt-6.3-astra")
        self.assertEqual(args.review_targets, [])
        self.assertEqual(args.tmp_dir, ".tmp")
        self.assertEqual(args.timeout, 600)
        self.assertIsNone(args.workdir)

    def test_task_file_is_required(self):
        self.assertEqual(self.parse_error_code([]), 3)

    def test_max_rounds_below_one_is_argument_error(self):
        self.assertEqual(self.parse_error_code(["--task-file", "t.md", "--max-rounds", "0"]), 3)
        self.assertEqual(self.parse_error_code(["--task-file", "t.md", "--max-rounds", "-1"]), 3)

    def test_invalid_effort_is_argument_error(self):
        self.assertEqual(
            self.parse_error_code(["--task-file", "t.md", "--claude-effort", "low"]), 3
        )


class TestVerdictParsing(unittest.TestCase):
    """판정은 BOM·빈 줄을 건너뛴 첫 번째 비어있지 않은 줄 한 줄로만 정한다."""

    def test_accepted_first_line_forms(self):
        parse = agent_loop.parse_verdict
        self.assertEqual(parse("VERDICT: PASS"), "PASS")
        self.assertEqual(parse("VERDICT: FAIL\n- 지적 1\n"), "FAIL")
        self.assertEqual(parse("VERDICT: PASS   \r\n본문"), "PASS")
        self.assertEqual(parse("   VERDICT: FAIL"), "FAIL")
        # 대소문자 무관
        self.assertEqual(parse("verdict: pass"), "PASS")
        self.assertEqual(parse("Verdict: Fail"), "FAIL")
        # 글머리표
        self.assertEqual(parse("- VERDICT: FAIL"), "FAIL")
        self.assertEqual(parse("* VERDICT: PASS"), "PASS")
        # 강조
        self.assertEqual(parse("**VERDICT: PASS**"), "PASS")
        self.assertEqual(parse("**VERDICT:** FAIL"), "FAIL")
        self.assertEqual(parse("**VERDICT:** **PASS**"), "PASS")
        self.assertEqual(parse("**VERDICT**: PASS"), "PASS")
        self.assertEqual(parse("VERDICT: **FAIL**"), "FAIL")
        self.assertEqual(parse("- **verdict: pass**"), "PASS")
        # 판정:
        self.assertEqual(parse("판정: PASS"), "PASS")
        self.assertEqual(parse("**판정: FAIL**"), "FAIL")

    def test_bom_and_leading_blank_lines_are_skipped(self):
        parse = agent_loop.parse_verdict
        self.assertEqual(parse("\ufeffVERDICT: PASS\n본문"), "PASS")
        self.assertEqual(parse("\n\nVERDICT: FAIL\n본문"), "FAIL")
        self.assertEqual(parse("\ufeff\r\n  \r\n\t\r\nVERDICT: PASS\r\n본문"), "PASS")
        self.assertEqual(parse("\ufeff\n\n**판정: FAIL**\n"), "FAIL")
        self.assertEqual(parse("\rVERDICT: PASS\r본문"), "PASS")

    def test_body_after_first_line_is_ignored(self):
        parse = agent_loop.parse_verdict
        # 첫 줄이 PASS 이면 본문의 FAIL 예시·인용과 충돌하지 않는다.
        self.assertEqual(parse("VERDICT: PASS\nVERDICT: FAIL"), "PASS")
        self.assertEqual(parse("VERDICT: PASS\n```\nVERDICT: FAIL\n```\n"), "PASS")
        self.assertEqual(parse("VERDICT: PASS\n- 예전 출력: `VERDICT: FAIL`\n"), "PASS")
        self.assertEqual(parse("VERDICT: PASS\n**VERDICT:** **FAIL**"), "PASS")
        self.assertEqual(parse("VERDICT: PASS\n최종 판정: FAIL\nVERDICT: PASS_2"), "PASS")
        # 첫 줄이 FAIL 이면 본문의 PASS 예시·인용과 충돌하지 않는다.
        self.assertEqual(parse("VERDICT: FAIL\nVERDICT: PASS"), "FAIL")
        self.assertEqual(parse("VERDICT: FAIL\n```\nVERDICT: PASS\n```\n"), "FAIL")
        self.assertEqual(parse("VERDICT: FAIL\n- 테스트가 PASS 하지 않음"), "FAIL")
        # 판정 파서 자체를 지적하는 실제 검토 결과 형태(목록 안 4중 백틱 펜스에 예시 인용).
        review = (
            "VERDICT: FAIL\n"
            "\n"
            "### 수정 필요 사항\n"
            "\n"
            "1. **[높음] 코드 펜스 내부 판정 및 충돌 오판** — `scripts/agent_loop.py:59`\n"
            "   - 다음 입력이 `PASS`로 판정되는 것을 직접 확인했습니다.\n"
            "   ````text\n"
            "   VERDICT: PASS\n"
            "   - ```text\n"
            "     sample\n"
            "     ```\n"
            "   VERDICT: FAIL\n"
            "   ````\n"
            "   - 동일한 펜스 처리 오류로 `NEEDS_USER_CONFIRM:`도 누락될 수 있습니다.\n"
        )
        self.assertEqual(parse(review), "FAIL")
        self.assertFalse(agent_loop.has_confirm_marker(review))

    def test_verdict_only_after_first_line_is_rejected(self):
        parse = agent_loop.parse_verdict
        self.assertIsNone(parse("머리말\n\nVERDICT: PASS\n본문"))
        self.assertIsNone(parse("문제 없어 보입니다.\nVERDICT: PASS"))
        self.assertIsNone(parse("```\nVERDICT: PASS\n```\n"))
        self.assertIsNone(parse("예시:\n~~~markdown\nVERDICT: PASS\n~~~\n문제 없어 보입니다."))
        self.assertIsNone(parse("> 인용\nVERDICT: FAIL"))
        # 3라운드 Codex 검토에서 PASS 로 오판되던 재현 사례
        self.assertIsNone(parse("intro\n2. example\n   ```text\nVERDICT: PASS\n   ```"))
        self.assertIsNone(parse("intro\n2. example\n   ```text\nVERDICT: PASS\n   ```\n"))

    def test_rejected_first_line_forms(self):
        parse = agent_loop.parse_verdict
        self.assertIsNone(parse(""))
        self.assertIsNone(parse("\ufeff\n  \n"))
        self.assertIsNone(parse("문제 없어 보입니다. PASS"))
        self.assertIsNone(parse("PASS"))
        self.assertIsNone(parse("VERDICT:"))
        self.assertIsNone(parse("VERDICT: 보류"))
        self.assertIsNone(parse("VERDICT PASS"))
        # 값 뒤에 다른 말이 붙으면 인정하지 않는다.
        self.assertIsNone(parse("VERDICT: pass / verdict: fail"))
        self.assertIsNone(parse("verdict: fail / VERDICT: pass"))
        self.assertIsNone(parse("VERDICT: PASS_2"))
        self.assertIsNone(parse("VERDICT: PASS2"))
        self.assertIsNone(parse("VERDICT: PASSED"))
        self.assertIsNone(parse("VERDICT: PASS-ISH"))
        self.assertIsNone(parse("VERDICT: PASS 불가"))
        self.assertIsNone(parse("VERDICT: PASS (조건부)"))
        self.assertIsNone(parse("VERDICT: PASS/FAIL"))
        self.assertIsNone(parse("VERDICT: PASS 또는 VERDICT: FAIL"))
        self.assertIsNone(parse("VERDICT: NOT PASS"))
        self.assertIsNone(parse("VERDICT: PASS."))
        # 값 앞에 다른 말이 붙거나 인라인 코드로 감싼 표기도 판정 줄이 아니다.
        self.assertIsNone(parse("최종 VERDICT: PASS"))
        self.assertIsNone(parse("이전 라운드 판정: PASS"))
        self.assertIsNone(parse("`VERDICT: PASS`"))
        self.assertIsNone(parse("```VERDICT: PASS```"))
        # 첫 줄이 잘못된 판정이면 뒤에 올바른 판정 줄이 있어도 거부한다.
        self.assertIsNone(parse("VERDICT: PASS_2\nVERDICT: PASS"))
        self.assertIsNone(parse("VERDICT: 보류\nVERDICT: FAIL"))

    def test_unbalanced_emphasis_is_rejected(self):
        parse = agent_loop.parse_verdict
        # 짝이 맞는 형식은 PASS / FAIL 모두, 글머리표·판정: 과 함께여도 인정한다.
        for value in ("PASS", "FAIL"):
            for line in (
                "**VERDICT: {}**",
                "**VERDICT:** {}",
                "**VERDICT**: {}",
                "VERDICT: **{}**",
                "**VERDICT:** **{}**",
                "**VERDICT**: **{}**",
                "- **VERDICT:** **{}**",
                "* **판정: {}**",
            ):
                with self.subTest(line=line, value=value):
                    self.assertEqual(parse(line.format(value)), value)
        # 닫기만 있거나 열기만 있는 강조(Codex 검토 재현 사례)
        rejected = [
            "VERDICT: PASS**",
            "**VERDICT: PASS",
            "VERDICT: FAIL**",
            "**VERDICT: FAIL",
            "**판정: PASS",
            "판정: PASS**",
            "- **VERDICT: PASS",
            "* VERDICT: PASS**",
            # 라벨·값 일부만 열리거나 닫힌 강조
            "**VERDICT:** PASS**",
            "**VERDICT:** **PASS",
            "**VERDICT**: PASS**",
            "**VERDICT**: **PASS",
            "VERDICT: **PASS",
            "VERDICT:** PASS",
            "VERDICT**: PASS",
            "**VERDICT: **PASS**",
            "**VERDICT: PASS****",
            "****VERDICT: PASS**",
            "**VERDICT**:** PASS",
            "**VERDICT:** PASS **",
            # 강조 기호 개수가 다른 입력
            "*VERDICT: PASS*",
            "***VERDICT: PASS***",
            "VERDICT: *PASS*",
            "**VERDICT: PASS*",
        ]
        for line in rejected:
            with self.subTest(line=line):
                self.assertIsNone(parse(line))
                # 뒤에 올바른 판정 줄이 있어도 첫 줄만 본다.
                self.assertIsNone(parse(line + "\nVERDICT: PASS\n"))

    def test_first_nonblank_line(self):
        first = agent_loop.first_nonblank_line
        self.assertEqual(first("a\nb"), "a")
        self.assertEqual(first("\ufeff\n \t\r\n  a b  \r\nc"), "a b")
        self.assertEqual(first("\ufeffa"), "a")
        self.assertEqual(first(""), "")
        self.assertEqual(first("\ufeff \n\n"), "")


class TestExecutableResolution(unittest.TestCase):
    def test_windows_prefers_codex_cmd_then_exe(self):
        found = {"codex.cmd": r"C:\npm\codex.cmd", "codex.exe": r"C:\bin\codex.exe"}
        self.assertEqual(
            agent_loop.resolve_executable("codex", os_name="nt", which=found.get),
            r"C:\npm\codex.cmd",
        )
        del found["codex.cmd"]
        self.assertEqual(
            agent_loop.resolve_executable("codex", os_name="nt", which=found.get),
            r"C:\bin\codex.exe",
        )

    def test_windows_falls_back_to_plain_name(self):
        self.assertEqual(
            agent_loop.resolve_executable("codex", os_name="nt", which=lambda name: None),
            "codex",
        )

    def test_posix_uses_plain_codex(self):
        asked = []

        def which(name):
            asked.append(name)
            return "/usr/bin/" + name

        self.assertEqual(
            agent_loop.resolve_executable("codex", os_name="posix", which=which),
            "/usr/bin/codex",
        )
        self.assertEqual(asked, ["codex"])

    def test_claude_resolved_with_which(self):
        self.assertEqual(
            agent_loop.resolve_executable(
                "claude", os_name="nt", which=lambda name: r"C:\bin\claude.exe"
            ),
            r"C:\bin\claude.exe",
        )
        self.assertEqual(
            agent_loop.resolve_executable("claude", os_name="posix", which=lambda name: None),
            "claude",
        )


class TestBatchWrapperSafety(unittest.TestCase):
    def test_is_batch_wrapper(self):
        self.assertTrue(agent_loop.is_batch_wrapper(r"C:\npm\codex.CMD", os_name="nt"))
        self.assertTrue(agent_loop.is_batch_wrapper("run.bat", os_name="nt"))
        self.assertFalse(agent_loop.is_batch_wrapper(r"C:\bin\claude.exe", os_name="nt"))
        self.assertFalse(agent_loop.is_batch_wrapper("codex.cmd", os_name="posix"))

    def test_find_batch_unsafe_arg(self):
        find = agent_loop.find_batch_unsafe_arg
        self.assertIsNone(find(["exec", "--model", "gpt-x", "한 줄 프롬프트 a&b (괄호)"]))
        self.assertEqual(find(["ok", "줄\n바꿈"]), "줄\n바꿈")
        self.assertEqual(find(['따옴표 " 포함']), '따옴표 " 포함')
        self.assertEqual(find(["%PATH% 확장"]), "%PATH% 확장")
        self.assertEqual(find(["a&calc"]), "a&calc")

    def test_run_cli_refuses_unsafe_batch_argument(self):
        with mock.patch.object(agent_loop, "is_batch_wrapper", return_value=True), mock.patch.object(
            agent_loop.subprocess, "Popen"
        ) as run:
            result = agent_loop.run_cli(["codex.cmd", "exec", "첫 줄\n둘째 줄"], Path("."), 5)
        run.assert_not_called()
        self.assertFalse(result.ok)
        self.assertIn("배치 래퍼", result.error)

    def test_claude_prompt_is_single_line_for_batch_wrapper(self):
        config = agent_loop.LoopConfig(
            task_file=Path("work") / ".tmp" / "task.md",
            workdir=Path("work"),
            tmp_dir=Path("work") / ".tmp",
            claude_bin="claude.cmd",
            codex_bin="codex.cmd",
        )
        with mock.patch.object(agent_loop, "is_batch_wrapper", return_value=True):
            first = agent_loop.build_claude_prompt(config, 1, TASK_TEXT)
            second = agent_loop.build_claude_prompt(config, 2, TASK_TEXT)
        for prompt in (first, second):
            self.assertIsNone(agent_loop.find_batch_unsafe_arg([prompt]))
            self.assertIn(".tmp/task.md", prompt)
            self.assertIn("NEEDS_USER_CONFIRM:", prompt)
            self.assertIn("첫 번째 비어있지 않은 줄", prompt)
        self.assertNotIn("항목 A 구현", first)
        self.assertIn(".tmp/codex_review.md", second)
        self.assertIsNone(
            agent_loop.find_batch_unsafe_arg([agent_loop.build_codex_prompt(config, 1)])
        )


class TestProcessTreeKill(unittest.TestCase):
    def test_popen_tree_kwargs(self):
        self.assertEqual(agent_loop._popen_tree_kwargs("posix"), {"start_new_session": True})
        self.assertEqual(agent_loop._popen_tree_kwargs("nt"), {})

    def test_windows_kills_pid_tree_with_bounded_waits(self):
        proc = mock.Mock(pid=4321)
        with mock.patch.object(agent_loop.subprocess, "run") as run:
            agent_loop._kill_process_tree(proc, os_name="nt")

        (cmd,), kwargs = run.call_args
        self.assertEqual(cmd, ["taskkill", "/F", "/T", "/PID", "4321"])
        self.assertEqual(kwargs["timeout"], agent_loop.KILL_COMMAND_TIMEOUT_SEC)
        self.assertIs(kwargs["stdout"], subprocess.DEVNULL)
        proc.kill.assert_called_once_with()
        proc.wait.assert_called_once_with(timeout=agent_loop.KILL_WAIT_TIMEOUT_SEC)

    def test_posix_kills_process_group(self):
        proc = mock.Mock(pid=4321)
        with mock.patch.object(agent_loop.os, "killpg", create=True) as killpg, mock.patch.object(
            agent_loop.signal, "SIGKILL", 9, create=True
        ), mock.patch.object(agent_loop.subprocess, "run") as run:
            agent_loop._kill_process_tree(proc, os_name="posix")

        killpg.assert_called_once_with(4321, 9)
        run.assert_not_called()
        proc.kill.assert_called_once_with()
        proc.wait.assert_called_once_with(timeout=agent_loop.KILL_WAIT_TIMEOUT_SEC)

    def test_kill_failures_do_not_propagate(self):
        proc = mock.Mock(pid=4321)
        proc.kill.side_effect = OSError("already gone")
        proc.wait.side_effect = subprocess.TimeoutExpired(["x"], 5)
        with mock.patch.object(
            agent_loop.subprocess, "run", side_effect=subprocess.TimeoutExpired(["taskkill"], 10)
        ):
            agent_loop._kill_process_tree(proc, os_name="nt")
        with mock.patch.object(
            agent_loop.os, "killpg", create=True, side_effect=ProcessLookupError()
        ), mock.patch.object(agent_loop.signal, "SIGKILL", 9, create=True):
            agent_loop._kill_process_tree(proc, os_name="posix")


# 출력 핸들을 물려받은 채 오래 살아남는 하위 프로세스. 살아 있는 동안 heartbeat 파일을 키운다.
HOLDER_SCRIPT = """\
import os, sys, time
heartbeat, stop = sys.argv[1], sys.argv[2]
deadline = time.time() + 30
while time.time() < deadline and not os.path.exists(stop):
    with open(heartbeat, "ab") as handle:
        handle.write(b".")
    time.sleep(0.05)
"""

# 래퍼 역할의 직접 자식. holder 를 띄운 뒤 mode 에 따라 계속 기다리거나("wait") 바로 끝난다("exit").
WRAPPER_SCRIPT = """\
import os, subprocess, sys, time
holder, heartbeat, stop, mode = sys.argv[1:5]
subprocess.Popen([sys.executable, holder, heartbeat, stop])
deadline = time.time() + 30
while time.time() < deadline and not os.path.exists(heartbeat):
    time.sleep(0.02)
print("holder-started", flush=True)
while mode == "wait" and time.time() < deadline and not os.path.exists(stop):
    time.sleep(0.05)
"""


class TestRunCliProcessTree(unittest.TestCase):
    """실제 프로세스 트리로 run_cli 의 타임아웃 보장을 검증한다(가짜 예외를 쓰지 않는다)."""

    TIMEOUT = 3
    # 예전 구현은 하위 프로세스가 출력 핸들을 놓을 때(최대 30초)까지 반환하지 못했다.
    MAX_ELAPSED = 20

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="agent_loop_test_")).resolve()
        self.addCleanup(shutil.rmtree, str(self.dir), ignore_errors=True)
        self.heartbeat = self.dir / "heartbeat"
        self.stop = self.dir / "stop"
        self.holder = self.dir / "holder.py"
        self.wrapper = self.dir / "wrapper.py"
        self.holder.write_text(HOLDER_SCRIPT, encoding="utf-8")
        self.wrapper.write_text(WRAPPER_SCRIPT, encoding="utf-8")
        # 남은 하위 프로세스가 있더라도 임시 디렉터리 삭제 전에 스스로 끝나게 한다.
        self.addCleanup(self._stop_survivors)

    def _heartbeat_size(self):
        try:
            return self.heartbeat.stat().st_size
        except OSError:
            return 0

    def _holder_alive(self, window=0.6):
        before = self._heartbeat_size()
        time.sleep(window)
        return self._heartbeat_size() != before

    def _stop_survivors(self):
        self.stop.write_text("stop", encoding="utf-8")
        for _ in range(20):
            if not self._holder_alive(window=0.15):
                break

    def _wrapper_cmd(self, mode):
        return [
            sys.executable,
            str(self.wrapper),
            str(self.holder),
            str(self.heartbeat),
            str(self.stop),
            mode,
        ]

    def test_timeout_kills_whole_tree_and_returns_promptly(self):
        result = agent_loop.run_cli(self._wrapper_cmd("wait"), self.dir, self.TIMEOUT)

        self.assertTrue(result.timed_out)
        self.assertFalse(result.ok)
        self.assertIsNone(result.returncode)
        self.assertLess(result.elapsed, self.MAX_ELAPSED)
        # 타임아웃 전까지의 출력은 보존한다.
        self.assertIn("holder-started", result.stdout)
        # 출력 핸들을 물려받은 하위 프로세스까지 종료됐다.
        self.assertGreater(self._heartbeat_size(), 0)
        self.assertFalse(self._holder_alive())

    def test_exited_wrapper_does_not_wait_for_descendant_holding_output(self):
        # 래퍼는 바로 끝났지만 하위 프로세스가 출력 핸들을 계속 쥐고 있는 경우,
        # 파이프 EOF 를 기다리지 않고 래퍼의 종료만으로 정상 반환한다.
        result = agent_loop.run_cli(self._wrapper_cmd("exit"), self.dir, self.MAX_ELAPSED)

        self.assertTrue(result.ok)
        self.assertFalse(result.timed_out)
        self.assertIn("holder-started", result.stdout)
        self.assertLess(result.elapsed, self.MAX_ELAPSED)
        self.assertTrue(self._holder_alive())

    @unittest.skipUnless(os.name == "nt", "Windows 배치 래퍼(.cmd) 전용")
    def test_windows_batch_wrapper_timeout(self):
        # npm 의 codex.cmd / claude.cmd 처럼 cmd.exe 가 실제 프로그램을 다시 띄우는 구조.
        batch = self.dir / "wrapper.cmd"
        # Path.write_text(newline=...) 는 Python 3.10+ 전용이므로 CRLF 를 바이트로 직접 쓴다.
        batch.write_bytes(
            b"@echo off\r\n"
            b"echo wrapper-started\r\n"
            b'"%AGENT_LOOP_TEST_PYTHON%" "%~dp0holder.py" "%~dp0heartbeat" "%~dp0stop"\r\n'
        )
        self.assertTrue(agent_loop.is_batch_wrapper(str(batch)))

        with mock.patch.dict(os.environ, {"AGENT_LOOP_TEST_PYTHON": sys.executable}):
            result = agent_loop.run_cli([str(batch)], self.dir, self.TIMEOUT)

        self.assertTrue(result.timed_out)
        self.assertFalse(result.ok)
        self.assertLess(result.elapsed, self.MAX_ELAPSED)
        self.assertIn("wrapper-started", result.stdout)
        self.assertGreater(self._heartbeat_size(), 0)
        self.assertFalse(self._holder_alive())

    def test_output_is_decoded_as_utf8_with_normalized_newlines(self):
        script = (
            "import sys; "
            "sys.stdout.buffer.write('한글 출력\\r\\n둘째 줄\\n'.encode('utf-8')); "
            "sys.stderr.buffer.write(b'warn\\r\\n'); "
            "sys.exit(7)"
        )
        result = agent_loop.run_cli([sys.executable, "-c", script], self.dir, self.MAX_ELAPSED)

        self.assertEqual(result.returncode, 7)
        self.assertFalse(result.ok)
        self.assertFalse(result.timed_out)
        self.assertEqual(result.stdout, "한글 출력\n둘째 줄\n")
        self.assertEqual(result.stderr, "warn\n")

    def test_unreadable_stdout_capture_is_an_error_even_with_exit_code_zero(self):
        script = "print('NEEDS_USER_CONFIRM: reason')"
        with unreadable_captures(0):
            result = agent_loop.run_cli([sys.executable, "-c", script], self.dir, self.MAX_ELAPSED)

        self.assertEqual(result.returncode, 0)
        self.assertFalse(result.timed_out)
        self.assertFalse(result.ok)
        self.assertEqual(result.stdout, "")
        self.assertIn("stdout", result.error)
        self.assertIn("capture read failed", result.error)
        self.assertNotIn("stderr", result.error)

    def test_unreadable_stderr_capture_is_an_error_and_keeps_stdout(self):
        script = "print('done')"
        with unreadable_captures(1):
            result = agent_loop.run_cli([sys.executable, "-c", script], self.dir, self.MAX_ELAPSED)

        self.assertEqual(result.returncode, 0)
        self.assertFalse(result.ok)
        self.assertEqual(result.stdout, "done\n")
        self.assertIn("stderr", result.error)

    def test_empty_output_is_not_a_capture_error(self):
        result = agent_loop.run_cli([sys.executable, "-c", "pass"], self.dir, self.MAX_ELAPSED)

        self.assertTrue(result.ok)
        self.assertEqual(result.error, "")
        self.assertEqual(result.stdout, "")

    def test_missing_executable_is_reported_as_error(self):
        result = agent_loop.run_cli(
            [str(self.dir / "no_such_program_for_agent_loop_test")], self.dir, self.TIMEOUT
        )
        self.assertFalse(result.ok)
        self.assertFalse(result.timed_out)
        self.assertIn("실행 실패", result.error)


class TestPython39Compatibility(unittest.TestCase):
    """스크립트와 테스트가 Python 3.9 에서 동작하지 않는 구문·인자를 쓰지 않는지 정적으로 검사한다."""

    SOURCES = (Path(agent_loop.__file__).resolve(), Path(__file__).resolve())

    def parse(self, path):
        with open(str(path), encoding="utf-8") as handle:
            return ast.parse(handle.read(), filename=str(path), feature_version=(3, 9))

    def test_sources_parse_with_python39_grammar(self):
        for path in self.SOURCES:
            with self.subTest(path=path.name):
                self.assertEqual(path.suffix, ".py")
                self.parse(path)

    def test_path_text_helpers_do_not_use_newline_argument(self):
        # Path.write_text(newline=...) 는 3.10+, Path.read_text(newline=...) 는 3.13+ 전용이다.
        # 3.9 에서는 TypeError 가 나므로 open(..., newline=...) 이나 write_bytes 를 써야 한다.
        for path in self.SOURCES:
            for node in ast.walk(self.parse(path)):
                if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                    continue
                if node.func.attr not in ("write_text", "read_text"):
                    continue
                with self.subTest(path=path.name, line=node.lineno):
                    self.assertNotIn("newline", [keyword.arg for keyword in node.keywords])

    def test_no_runtime_evaluated_new_style_annotations(self):
        # `X | None`, `list[str]` 같은 표기는 3.9 에서 실행 시점에 평가되면 실패할 수 있다.
        # 스크립트는 `from __future__ import annotations` 로 평가를 미뤄야 한다.
        tree = self.parse(self.SOURCES[0])
        future_imports = [
            alias.name
            for node in tree.body
            if isinstance(node, ast.ImportFrom) and node.module == "__future__"
            for alias in node.names
        ]
        self.assertIn("annotations", future_imports)


class TestSummary(unittest.TestCase):
    def test_long_claude_output_is_clipped(self):
        config = agent_loop.LoopConfig(
            task_file=Path("work") / "task.md",
            workdir=Path("work"),
            tmp_dir=Path("work") / ".tmp",
            claude_bin="claude",
            codex_bin="codex",
        )
        long_output = "HEAD-MARK " + "x" * 20000 + " TAIL-MARK"
        result = agent_loop.LoopResult(
            status=agent_loop.STATUS_PASS,
            rounds=1,
            last_claude_output=long_output,
            last_review=PASS_REVIEW,
        )
        summary = agent_loop.render_summary(config, result)
        self.assertIn("HEAD-MARK", summary)
        self.assertIn("TAIL-MARK", summary)
        self.assertIn("중략", summary)
        self.assertLess(len(summary), 5000)
        self.assertIn(PASS_REVIEW.strip(), summary)


if __name__ == "__main__":
    unittest.main()
