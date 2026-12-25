"""Unit tests for `turnoutctl run` subcommand."""

from __future__ import annotations

import inspect
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server import ctl  # noqa: E402
from server import jobs as jobs_module  # noqa: E402
from server.config import TurnoutError  # noqa: E402


class TestCtlRun(unittest.TestCase):
    def _run_cli(
        self,
        argv: list[str],
        stdin_text: str | None = None,
        stdin_bytes: bytes | None = None,
    ) -> tuple[int, str, str]:
        out = io.StringIO()
        err = io.StringIO()
        if stdin_bytes is not None:
            fake_stdin = io.TextIOWrapper(io.BytesIO(stdin_bytes), encoding="utf-8")
            with patch.object(sys, "stdin", fake_stdin):
                with redirect_stdout(out), redirect_stderr(err):
                    code = ctl.main(argv)
        elif stdin_text is not None:
            with patch.object(sys, "stdin", io.StringIO(stdin_text)):
                with redirect_stdout(out), redirect_stderr(err):
                    code = ctl.main(argv)
        else:
            with redirect_stdout(out), redirect_stderr(err):
                code = ctl.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_run_forwards_arguments_and_prints_compact_line(self) -> None:
        fake_res = {
            "job_id": "job_abc123",
            "status": "running",
            "backend": "opencode",
            "mode": "rw",
            "auto_applied": False,
            "changed_files": [],
            "session_id": "sess_1",
            "worktree_path": "C:/wt/job_abc123",
        }
        with patch.object(ctl, "start_job", return_value=fake_res) as mock_start:
            code, out, err = self._run_cli(
                [
                    "run",
                    "--cwd",
                    "C:/repo",
                    "--prompt",
                    "fix bug",
                    "--backend",
                    "opencode",
                    "--tier",
                    "strong",
                    "--mode",
                    "rw",
                    "--use-worktree",
                    "--session-id",
                    "sess_0",
                    "--wait",
                    "15",
                    "--conv",
                    "conv_99",
                    "--task-type",
                    "edit",
                    "--files",
                    "a.py, b.py",
                    "--files",
                    "b.py",
                    "--files",
                    "c.py",
                    "--context",
                    "ctx",
                    "--verify",
                    "pytest -q",
                    "--swarm-id",
                    "sw_1",
                ]
            )
        self.assertEqual(code, 0, err)
        self.assertEqual(err, "")
        expected_cwd = str(Path("C:/repo").expanduser().resolve())
        mock_start.assert_called_once_with(
            cwd=expected_cwd,
            prompt="fix bug",
            backend="opencode",
            tier="strong",
            mode="rw",
            use_worktree=True,
            session_id="sess_0",
            wait_sec=15,
            conversation_id="conv_99",
            task_type="edit",
            files=["a.py", "b.py", "c.py"],
            context="ctx",
            verify="pytest -q",
            swarm_id="sw_1",
            criteria=None,
            target_job_id=None,
        )
        self.assertIn("job=job_abc123", out)
        self.assertIn("status=running", out)
        self.assertIn("session=sess_1", out)
        self.assertIn("worktree=C:/wt/job_abc123", out)

    def test_run_kwargs_match_start_job_signature(self) -> None:
        fake_res = {"job_id": "job_sig", "status": "queued", "backend": "dsh", "mode": "ro"}
        with patch.object(ctl, "start_job", return_value=fake_res) as mock_start:
            code, _, err = self._run_cli(["run", "--prompt", "hi", "--files", "a.py"])
        self.assertEqual(code, 0, err)
        kwargs = mock_start.call_args.kwargs
        bound = inspect.signature(jobs_module.start_job).bind(**kwargs)
        self.assertEqual(bound.arguments["files"], ["a.py"])
        self.assertEqual(bound.arguments["prompt"], "hi")
        self.assertTrue(set(kwargs).issubset(inspect.signature(jobs_module.start_job).parameters))

    def test_run_use_worktree_flag_variants(self) -> None:
        fake_res = {"job_id": "job_1", "status": "queued", "backend": "dsh", "mode": "ro"}
        for extra, expected in [
            ([], None),
            (["--use-worktree"], True),
            (["--no-use-worktree"], False),
        ]:
            with self.subTest(extra=extra):
                with patch.object(ctl, "start_job", return_value=fake_res) as mock_start:
                    code, _, err = self._run_cli(["run", "--prompt", "hi", *extra])
                self.assertEqual(code, 0, err)
                self.assertIs(mock_start.call_args.kwargs["use_worktree"], expected)

    def test_run_prompt_file_and_stdin(self) -> None:
        fake_res = {"job_id": "job_2", "status": "completed", "backend": "dsh", "mode": "ro"}
        with tempfile.TemporaryDirectory() as tmp:
            pfile = Path(tmp) / "prompt.txt"
            pfile.write_text("第一行\n第二行", encoding="utf-8")
            with patch.object(ctl, "start_job", return_value=fake_res) as mock_start:
                code, _, err = self._run_cli(["run", "--prompt-file", str(pfile)])
            self.assertEqual(code, 0, err)
            self.assertEqual(mock_start.call_args.kwargs["prompt"], "第一行\n第二行")

        with patch.object(ctl, "start_job", return_value=fake_res) as mock_start:
            code, _, err = self._run_cli(["run", "--prompt-file", "-"], stdin_text="from stdin\n")
        self.assertEqual(code, 0, err)
        self.assertEqual(mock_start.call_args.kwargs["prompt"], "from stdin\n")

        with patch.object(ctl, "start_job", return_value=fake_res) as mock_start:
            code, _, err = self._run_cli(
                ["run", "--prompt-file", "-"],
                stdin_bytes="\ufeff中文指令\n".encode("utf-8"),
            )
        self.assertEqual(code, 0, err)
        self.assertEqual(mock_start.call_args.kwargs["prompt"], "中文指令\n")

    def test_run_rejects_invalid_utf8_and_unreadable_prompt_file(self) -> None:
        with patch.object(ctl, "start_job") as mock_start:
            code, _, err = self._run_cli(
                ["run", "--prompt-file", "-"],
                stdin_bytes=b"\xff\xfe\x00bad",
            )
        self.assertEqual(code, 1)
        self.assertIn("INVALID_ARGUMENT", err)
        mock_start.assert_not_called()

        with tempfile.TemporaryDirectory() as tmp:
            bad_file = Path(tmp) / "bad.txt"
            bad_file.write_bytes(b"\xff\xfe\x00bad")
            with patch.object(ctl, "start_job") as mock_start:
                code, _, err = self._run_cli(["run", "--prompt-file", str(bad_file)])
            self.assertEqual(code, 1)
            self.assertIn("INVALID_ARGUMENT", err)
            mock_start.assert_not_called()

            with patch.object(ctl, "start_job") as mock_start:
                code, _, err = self._run_cli(
                    ["run", "--prompt-file", str(Path(tmp) / "missing.txt")]
                )
            self.assertEqual(code, 1)
            self.assertIn("INVALID_ARGUMENT", err)
            mock_start.assert_not_called()

    def test_run_rejects_empty_files_and_normalizes_cwd(self) -> None:
        fake_res = {"job_id": "job_f", "status": "queued", "backend": "dsh", "mode": "rw"}
        for raw in ("", "   ", " , "):
            with self.subTest(raw=raw):
                with patch.object(ctl, "start_job") as mock_start:
                    code, _, err = self._run_cli(["run", "--prompt", "x", "--files", raw])
                self.assertEqual(code, 1)
                self.assertIn("INVALID_ARGUMENT", err)
                mock_start.assert_not_called()

        with patch.object(ctl, "start_job", return_value=fake_res) as mock_start:
            code, _, err = self._run_cli(["run", "--prompt", "x"])
        self.assertEqual(code, 0, err)
        self.assertIsNone(mock_start.call_args.kwargs["files"])

        with tempfile.TemporaryDirectory() as tmp:
            raw_cwd = str(Path(tmp) / "sub" / ".." / ".")
            with patch.object(ctl, "start_job", return_value=fake_res) as mock_start:
                code, _, err = self._run_cli(["run", "--prompt", "x", "--cwd", raw_cwd])
            self.assertEqual(code, 0, err)
            expected_cwd = str(Path(raw_cwd).expanduser().resolve())
            self.assertEqual(mock_start.call_args.kwargs["cwd"], expected_cwd)

    def test_run_rejects_invalid_prompt_and_wait_range(self) -> None:
        code, _, err = self._run_cli(["run", "--prompt", "a", "--prompt-file", "-"])
        self.assertEqual(code, 1)
        self.assertIn("INVALID_ARGUMENT", err)

        code, _, err = self._run_cli(["run"])
        self.assertEqual(code, 1)
        self.assertIn("INVALID_ARGUMENT", err)

        code, _, err = self._run_cli(["run", "--prompt", "a", "--wait", "301"])
        self.assertEqual(code, 1)
        self.assertIn("INVALID_ARGUMENT", err)

        code, _, err = self._run_cli(["run", "--prompt", "a", "--wait", "-1"])
        self.assertEqual(code, 1)
        self.assertIn("INVALID_ARGUMENT", err)

    def test_run_json_and_failure_exit_code(self) -> None:
        failed_res = {
            "job_id": "job_fail",
            "status": "failed",
            "backend": "dsh",
            "mode": "rw",
            "auto_applied": False,
            "changed_files": ["a.py"],
            "warning": "fallback",
            "error": {"code": "EXIT_NONZERO", "message": "boom"},
            "change_fingerprint": {
                "total_added": 2,
                "total_deleted": 1,
                "files_changed": 1,
                "files": [{"path": "a.py", "added": 2, "deleted": 1}],
                "flags": [],
            },
        }
        with patch.object(ctl, "start_job", return_value=failed_res):
            code, out, err = self._run_cli(["run", "--prompt", "x", "--json"])
        self.assertEqual(code, 1)
        self.assertEqual(err, "")
        parsed = json.loads(out)
        self.assertEqual(parsed["job_id"], "job_fail")

        with patch.object(ctl, "start_job", return_value=failed_res):
            code, out, _ = self._run_cli(["run", "--prompt", "x"])
        self.assertEqual(code, 1)
        self.assertIn("diff: +2/-1", out)
        self.assertIn("warning: fallback", out)
        self.assertIn("error: EXIT_NONZERO - boom", out)

    def test_await_text_mode_prints_fingerprint_compact_line(self) -> None:
        job = {
            "job_id": "job_aw1",
            "status": "completed",
            "backend": "opencode",
            "mode": "rw",
            "auto_applied": False,
            "changed_files": ["a.py"],
            "duration_ms": 1500,
            "change_fingerprint": {
                "total_added": 2,
                "total_deleted": 1,
                "files_changed": 1,
                "files": [{"path": "a.py", "added": 2, "deleted": 1}],
                "flags": [],
            },
        }
        res = {"jobs": [job], "timed_out": False}
        with patch.object(ctl, "await_jobs", return_value=res):
            code, out, err = self._run_cli(["await", "job_aw1"])
        self.assertEqual(code, 0, err)
        self.assertIn("diff: +2/-1 (1 files: a.py +2/-1)", out)

        with patch.object(ctl, "await_jobs", return_value=res):
            code, out, err = self._run_cli(["await", "job_aw1", "--brief"])
        self.assertEqual(code, 0, err)
        self.assertIn("job=job_aw1 status=completed", out)
        self.assertIn("diff: +2/-1 (1 files: a.py +2/-1)", out)

    def test_out_of_scope_edit_prints_force_hint_to_stderr(self) -> None:
        exc = TurnoutError(
            "OUT_OF_SCOPE_EDIT",
            "检测到越界改动",
            {"out_of_scope_files": ["b.py", "c.py"]},
        )
        with patch.object(ctl, "apply_job", side_effect=exc):
            code, out, err = self._run_cli(["apply", "job_oos"])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn('"OUT_OF_SCOPE_EDIT"', err)
        self.assertIn("OUT_OF_SCOPE_EDIT: 越界文件：b.py, c.py；已中止合入", err)
        self.assertIn("--force", err)


if __name__ == "__main__":
    unittest.main()
