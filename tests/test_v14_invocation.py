"""v1.4 structured briefs, blocking await, batch status, and manual policy tests."""

from __future__ import annotations

import contextlib
import inspect
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from server import config, ctl, jobs, turnout_mcp
from server.config import TurnoutError


class TestV14Invocation(unittest.TestCase):
    def _save_fake_job(self, data_dir: Path, job_id: str, status: str = "completed", **extra) -> dict:
        now = time.time()
        job = {
            "job_id": job_id,
            "status": status,
            "backend": "dsh",
            "mode": "ro",
            "created_at": now,
            "finished_at": now if status != "running" else None,
            "last_activity_at": now,
            "exit_code": 0 if status != "running" else None,
            "duration_ms": 20 if status != "running" else None,
            "changed_files": [],
            "summary": "done" if status != "running" else "",
            "log_path": str(config.logs_dir(data_dir) / f"{job_id}.log"),
            "auto_applied": False,
        }
        job.update(extra)
        jobs.save_job(job, data_dir=data_dir)
        return job

    def _mark_completed(self, data_dir: Path, job_id: str) -> None:
        job = jobs.load_job(job_id, data_dir=data_dir)
        job["status"] = "completed"
        job["exit_code"] = 0
        job["finished_at"] = time.time()
        job["duration_ms"] = 10
        job["summary"] = "done"
        jobs.save_job(job, data_dir=data_dir)

    def _find_assemble(self):
        fn = getattr(jobs, "assemble_worker_prompt", None)
        if fn is None:
            fn = getattr(config, "assemble_worker_prompt", None)
        self.assertIsNotNone(fn, "assemble_worker_prompt not found in server.jobs/server.config")
        return fn

    def _assemble(
        self,
        prompt: str,
        *,
        task_type: str | None = None,
        files: list[str] | None = None,
        context: str | None = None,
        verify: str | None = None,
        resumed: bool = False,
    ) -> str:
        fn = self._find_assemble()
        params = inspect.signature(fn).parameters
        kwargs = {}
        for key, val in (
            ("task_type", task_type),
            ("files", files),
            ("context", context),
            ("verify", verify),
        ):
            if val is not None and key in params:
                kwargs[key] = val
        if resumed:
            for key, val in (
                ("session_id", "ses_resume_v14"),
                ("is_resume", True),
                ("resumed", True),
                ("resume", True),
                ("is_resumed", True),
                ("resume_session", True),
                ("use_preamble", False),
                ("include_preamble", False),
                ("with_preamble", False),
                ("prepend_preamble", False),
                ("headless_preamble", False),
                ("include_headless_preamble", False),
                ("preamble", False),
            ):
                if key in params:
                    kwargs[key] = val
                    break
        return fn(prompt, **kwargs)

    def test_assemble_worker_prompt_structured_fields_and_resume(self) -> None:
        preamble = config.HEADLESS_WORKER_PREAMBLE
        plain = self._assemble("plain task body")
        self.assertIn("plain task body", plain)
        self.assertTrue(plain.startswith(preamble))

        for task_type in ("edit", "explore", "review", "test"):
            out = self._assemble(
                "do scoped work",
                task_type=task_type,
                files=["server/ctl.py", "server/turnout_mcp.py"],
                context="wire v1.4 params",
                verify="python -m unittest",
            )
            self.assertIn("do scoped work", out)
            self.assertIn(task_type.upper(), out)
            self.assertIn("server/ctl.py", out)
            self.assertIn("wire v1.4 params", out)
            self.assertIn("python -m unittest", out)

        with self.assertRaises(TurnoutError) as ctx:
            self._assemble("bad task", task_type="deploy")
        self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")

        resumed = self._assemble("resume task body", resumed=True)
        self.assertIn("resume task body", resumed)
        self.assertNotIn(preamble, resumed)

    def test_await_jobs_all_any_and_timeout(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp)
            self._save_fake_job(data, "job_all_a", status="completed")
            self._save_fake_job(data, "job_all_b", status="running")
            timer = threading.Timer(0.15, self._mark_completed, args=(data, "job_all_b"))
            timer.start()
            try:
                res_all = jobs.await_jobs(
                    ["job_all_a", "job_all_b"],
                    any_mode=False,
                    timeout_sec=3,
                    poll_interval_sec=0.05,
                    data_dir=data,
                )
            finally:
                timer.cancel()
            self.assertFalse(res_all["timed_out"])
            self.assertTrue(res_all["all_done"])
            by_id = {j["job_id"]: j for j in res_all["jobs"]}
            self.assertEqual(by_id["job_all_b"]["status"], "completed")

            self._save_fake_job(data, "job_any_a", status="running")
            self._save_fake_job(data, "job_any_b", status="running")
            timer = threading.Timer(0.15, self._mark_completed, args=(data, "job_any_a"))
            timer.start()
            try:
                res_any = jobs.await_jobs(
                    ["job_any_a", "job_any_b"],
                    any_mode=True,
                    timeout_sec=3,
                    poll_interval_sec=0.05,
                    data_dir=data,
                )
            finally:
                timer.cancel()
            self.assertFalse(res_any["timed_out"])
            self.assertTrue(res_any["any_done"])
            any_by_id = {j["job_id"]: j for j in res_any["jobs"]}
            self.assertEqual(any_by_id["job_any_a"]["status"], "completed")
            self.assertEqual(any_by_id["job_any_b"]["status"], "running")

            self._save_fake_job(data, "job_timeout_v14", status="running")
            res_timeout = jobs.await_jobs(
                ["job_timeout_v14"],
                timeout_sec=1,
                poll_interval_sec=0.05,
                data_dir=data,
            )
            self.assertTrue(res_timeout["timed_out"])
            self.assertFalse(res_timeout["all_done"])

    def test_mcp_tool_calls_and_manual_policy(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            work = base / "work"
            data.mkdir()
            work.mkdir()
            dummy_job = {
                "job_id": "job_mcp_v14",
                "status": "completed",
                "backend": "dsh",
                "mode": "ro",
                "changed_files": [],
                "exit_code": 0,
                "duration_ms": 5,
                "auto_applied": False,
                "summary": "done",
            }
            with patch.dict(os.environ, {"AGY_TURNOUT_DATA_DIR": str(data)}, clear=False):
                with patch("server.turnout_mcp.start_job", return_value=dummy_job) as mocked_start:
                    resp_run = turnout_mcp.handle_tool_call(
                        "turnout_run",
                        {
                            "cwd": str(work),
                            "prompt": "edit scoped files",
                            "task_type": "edit",
                            "files": ["server/ctl.py"],
                            "context": "v1.4 wiring",
                            "verify": "python -m unittest",
                            "wait_sec": 30,
                        },
                    )
                self.assertFalse(resp_run["isError"])
                mocked_start.assert_called_once()
                kwargs = mocked_start.call_args.kwargs
                self.assertEqual(kwargs.get("task_type"), "edit")
                self.assertEqual(kwargs.get("files"), ["server/ctl.py"])
                self.assertEqual(kwargs.get("context"), "v1.4 wiring")
                self.assertEqual(kwargs.get("verify"), "python -m unittest")
                self.assertEqual(kwargs.get("wait_sec"), 30)

                self._save_fake_job(data, "job_v14_a", status="completed")
                self._save_fake_job(data, "job_v14_b", status="completed")
                resp_batch = turnout_mcp.handle_tool_call(
                    "turnout_status",
                    {"job_ids": ["job_v14_a", "job_v14_b"], "wait_sec": 1, "tail_chars": 400},
                )
                self.assertFalse(resp_batch["isError"])
                sc = resp_batch["structuredContent"]
                self.assertEqual([j["job_id"] for j in sc["jobs"]], ["job_v14_a", "job_v14_b"])
                self.assertTrue(sc["all_done"])
                self.assertFalse(sc["timed_out"])
                self.assertIn("job=job_v14_a", resp_batch["content"][0]["text"])

                resp_batch0 = turnout_mcp.handle_tool_call(
                    "turnout_status", {"job_ids": ["job_v14_a"], "wait_sec": 0}
                )
                self.assertFalse(resp_batch0["isError"])
                self.assertEqual(len(resp_batch0["structuredContent"]["jobs"]), 1)

                resp_single = turnout_mcp.handle_tool_call(
                    "turnout_status", {"job_id": "job_v14_b", "wait_sec": 1}
                )
                self.assertFalse(resp_single["isError"])
                self.assertEqual(resp_single["structuredContent"]["job_id"], "job_v14_b")

                config.set_modes(dispatch_mode="manual", data_dir=data)
                resp_list = turnout_mcp.handle_tool_call("turnout_list", {})
                self.assertFalse(resp_list["isError"])
                text = resp_list["content"][0]["text"]
                self.assertIn("dispatch=manual", text)
                self.assertIn("policy:", text)
                self.assertIn(config.MANUAL_DISPATCH_POLICY, text)

    def test_ctl_await_exit_codes_and_worktree_base(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            self._save_fake_job(data, "job_ctl_done", status="completed")
            self._save_fake_job(data, "job_ctl_running", status="running")
            with patch.dict(os.environ, {"AGY_TURNOUT_DATA_DIR": str(data)}, clear=False):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = ctl.main(["await", "job_ctl_done", "--timeout", "1", "--json"])
                self.assertEqual(rc, 0)
                self.assertIn("job_ctl_done", buf.getvalue())

                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc_timeout = ctl.main(["await", "job_ctl_running", "--timeout", "1"])
                self.assertEqual(rc_timeout, 124)
                out = buf.getvalue()
                self.assertIn("job=job_ctl_running", out)
                self.assertIn("[AWAIT TIMEOUT]", out)

                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc_cfg = ctl.main(["config", "set-timeouts", "--worktree-base", "head"])
                self.assertEqual(rc_cfg, 0)
                loaded = config.load_config(data)[0]
                self.assertEqual(loaded.get("limits", {}).get("worktree_base"), "head")

    def test_ctl_await_failure_exit_codes_and_watch(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            for jid, status in (
                ("job_fail_ctl", "failed"),
                ("job_timeout_ctl", "timed_out"),
                ("job_stop_ctl", "stopped"),
            ):
                log_file = config.logs_dir(data) / f"{jid}.log"
                log_file.parent.mkdir(parents=True, exist_ok=True)
                log_file.write_text("sample log line\n", encoding="utf-8")
                self._save_fake_job(data, jid, status=status, log_path=str(log_file))
            self._save_fake_job(data, "job_applied_ctl", status="applied")
            self._save_fake_job(data, "job_ok_ctl", status="completed")
            with patch.dict(os.environ, {"AGY_TURNOUT_DATA_DIR": str(data)}, clear=False):
                for jid in ("job_fail_ctl", "job_timeout_ctl", "job_stop_ctl"):
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        rc_text = ctl.main(["await", jid, "--timeout", "1"])
                    self.assertEqual(rc_text, 1, jid)
                    self.assertIn("status=", buf.getvalue())
                    buf_json = io.StringIO()
                    with contextlib.redirect_stdout(buf_json):
                        rc_json = ctl.main(["await", jid, "--timeout", "1", "--json"])
                    self.assertEqual(rc_json, 1, jid)
                    payload = json.loads(buf_json.getvalue())
                    self.assertEqual(payload["jobs"][0]["job_id"], jid)

                for jid in ("job_ok_ctl", "job_applied_ctl"):
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        rc_ok = ctl.main(["await", jid, "--timeout", "1", "--json"])
                    self.assertEqual(rc_ok, 0, jid)

                buf_watch = io.StringIO()
                with contextlib.redirect_stdout(buf_watch):
                    rc_watch = ctl.main(["watch", "job_fail_ctl"])
                self.assertEqual(rc_watch, 1)
                self.assertIn("任务已结束：failed", buf_watch.getvalue())

    def test_list_active_job_ids_filters_and_sorts(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            self._save_fake_job(
                data, "job_act_old", status="running", created_at=100.0, conversation_id="conv_a"
            )
            self._save_fake_job(
                data, "job_act_new", status="running", created_at=300.0, conversation_id="conv_b"
            )
            self._save_fake_job(
                data, "job_act_mid", status="running", created_at=200.0, conversation_id="conv_a"
            )
            self._save_fake_job(
                data, "job_act_done", status="completed", created_at=50.0, conversation_id="conv_a"
            )
            self._save_fake_job(
                data, "job_act_failed", status="failed", created_at=60.0, conversation_id="conv_a"
            )
            with patch.dict(os.environ, {"AGY_CONVERSATION_ID": ""}, clear=False):
                self.assertEqual(
                    jobs.list_active_job_ids(data_dir=data),
                    ["job_act_old", "job_act_mid", "job_act_new"],
                )
                self.assertEqual(
                    jobs.list_active_job_ids(conversation_id="conv_a", data_dir=data),
                    ["job_act_old", "job_act_mid"],
                )
                self.assertEqual(
                    jobs.list_active_job_ids(conversation_id="missing", data_dir=data), []
                )
            with patch.dict(os.environ, {"AGY_CONVERSATION_ID": "conv_b"}, clear=False):
                self.assertEqual(
                    jobs.list_active_job_ids(data_dir=data), ["job_act_new"]
                )
                self.assertEqual(
                    jobs.list_active_job_ids(conversation_id="conv_a", data_dir=data),
                    ["job_act_old", "job_act_mid"],
                )

    def test_ctl_await_active_brief_when_running_and_none(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            env = {
                **os.environ,
                "AGY_TURNOUT_DATA_DIR": str(data),
                "AGY_CONVERSATION_ID": "",
            }
            with patch.dict(os.environ, env, clear=False):
                buf_none = io.StringIO()
                with contextlib.redirect_stdout(buf_none):
                    rc_none = ctl.main(["await", "--active", "--brief"])
                self.assertEqual(rc_none, 0)
                self.assertIn("no active running jobs", buf_none.getvalue())

                buf_none_json = io.StringIO()
                with contextlib.redirect_stdout(buf_none_json):
                    rc_none_json = ctl.main(["await", "--active", "--json"])
                self.assertEqual(rc_none_json, 0)
                self.assertEqual(
                    json.loads(buf_none_json.getvalue()),
                    {"jobs": [], "timed_out": False, "all_ok": True},
                )

                self._save_fake_job(
                    data, "job_active_run", status="running", conversation_id="conv_x"
                )
                self._save_fake_job(
                    data, "job_active_done", status="completed", conversation_id="conv_x"
                )
                timer = threading.Timer(
                    0.15, self._mark_completed, args=(data, "job_active_run")
                )
                timer.start()
                try:
                    buf_running = io.StringIO()
                    with contextlib.redirect_stdout(buf_running):
                        rc_running = ctl.main(
                            ["await", "--active", "--brief", "--timeout", "3"]
                        )
                finally:
                    timer.cancel()
                self.assertEqual(rc_running, 0)
                out = buf_running.getvalue()
                self.assertIn("job=job_active_run", out)
                self.assertIn("status=completed", out)
                self.assertNotIn("job_active_done", out)

    def test_ctl_idle_boundary_validation(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            with patch.dict(os.environ, {"AGY_TURNOUT_DATA_DIR": str(data)}, clear=False):
                for bad in ("1", "5", "14", "-1", "601"):
                    err = io.StringIO()
                    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                        rc = ctl.main(["config", "set-timeouts", "--idle", bad])
                    self.assertNotEqual(rc, 0, bad)
                    self.assertIn("INVALID_ARGUMENT", err.getvalue(), bad)
                for good in ("0", "15", "600"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        rc = ctl.main(["config", "set-timeouts", "--idle", good])
                    self.assertEqual(rc, 0, good)
                loaded = config.load_config(data)[0]
                self.assertEqual(loaded["limits"]["idle_timeout_sec"], 600)

    def test_ctl_unexpected_exception_is_sanitized(self) -> None:
        secret = "sk-super-secret-value-1234567890"
        err = io.StringIO()
        with patch("server.ctl.list_jobs", side_effect=RuntimeError(f"boom {secret}")):
            with contextlib.redirect_stderr(err):
                rc = ctl.main(["list"])
        self.assertEqual(rc, 1)
        text = err.getvalue()
        self.assertIn("RuntimeError", text)
        self.assertNotIn(secret, text)
        self.assertNotIn("Traceback", text)

    def test_v14_mcp_validation_and_batch_any_done(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            work = base / "work"
            data.mkdir()
            work.mkdir()
            with patch.dict(os.environ, {"AGY_TURNOUT_DATA_DIR": str(data)}, clear=False):
                self._save_fake_job(data, "job_any_ok", status="completed")
                self._save_fake_job(data, "job_any_run", status="running")
                resp = turnout_mcp.handle_tool_call(
                    "turnout_status",
                    {"job_ids": ["job_any_ok", "job_any_run"], "wait_sec": 0},
                )
                self.assertFalse(resp["isError"])
                sc = resp["structuredContent"]
                self.assertTrue(sc["any_done"])
                self.assertFalse(sc["all_done"])
                self.assertFalse(sc["timed_out"])

                with patch("server.turnout_mcp.set_secret") as mocked_set_secret:
                    resp_secret = turnout_mcp.handle_tool_call(
                        "turnout_ui_save_settings",
                        {
                            "secret_action": "invalid_action",
                            "secret_key": "BAD_KEY",
                            "secret_value": "secret-value",
                        },
                    )
                self.assertTrue(resp_secret["isError"])
                self.assertEqual(
                    resp_secret["structuredContent"]["error"]["code"], "INVALID_ARGUMENT"
                )
                mocked_set_secret.assert_not_called()

                with patch("server.turnout_mcp.start_job") as mocked_start:
                    for bad_args in (
                        {"cwd": str(work), "prompt": "x", "use_worktree": "false"},
                        {"cwd": str(work), "prompt": "x", "wait_sec": "abc"},
                        {"cwd": str(work), "prompt": "x", "wait_sec": 301},
                    ):
                        resp_bad = turnout_mcp.handle_tool_call("turnout_run", bad_args)
                        self.assertTrue(resp_bad["isError"], bad_args)
                        self.assertEqual(
                            resp_bad["structuredContent"]["error"]["code"],
                            "INVALID_ARGUMENT",
                            bad_args,
                        )
                mocked_start.assert_not_called()

                turnout_run_tool = next(
                    t for t in turnout_mcp.TOOLS if t["name"] == "turnout_run"
                )
                self.assertNotIn(
                    "timeout_sec", turnout_run_tool["inputSchema"]["properties"]
                )

                dummy_job = {
                    "job_id": "job_inject_timeout",
                    "status": "completed",
                    "backend": "dsh",
                    "mode": "ro",
                    "changed_files": [],
                    "exit_code": 0,
                    "duration_ms": 5,
                    "auto_applied": False,
                    "summary": "done",
                }
                with patch(
                    "server.turnout_mcp.start_job", return_value=dummy_job
                ) as mocked_start_inject:
                    resp_inject = turnout_mcp.handle_tool_call(
                        "turnout_run",
                        {"cwd": str(work), "prompt": "x", "timeout_sec": 60},
                    )
                    self.assertFalse(resp_inject["isError"])
                    mocked_start_inject.assert_called_once()
                    self.assertIsNone(
                        mocked_start_inject.call_args.kwargs.get("timeout_sec")
                    )

                resp_bad_status = turnout_mcp.handle_tool_call(
                    "turnout_status", {"job_id": "job_any_ok", "wait_sec": "abc"}
                )
                self.assertTrue(resp_bad_status["isError"])
                self.assertEqual(
                    resp_bad_status["structuredContent"]["error"]["code"], "INVALID_ARGUMENT"
                )

    def test_ctl_invalid_numeric_arguments(self) -> None:
        stderr_buf = io.StringIO()
        with contextlib.redirect_stderr(stderr_buf):
            rc_limit = ctl.main(["list", "--limit", "0"])
        self.assertNotEqual(rc_limit, 0)
        self.assertIn("INVALID_ARGUMENT", stderr_buf.getvalue())

        stderr_buf = io.StringIO()
        with contextlib.redirect_stderr(stderr_buf):
            rc_timeout = ctl.main(["await", "job_any", "--timeout", "0"])
        self.assertNotEqual(rc_timeout, 0)
        self.assertIn("INVALID_ARGUMENT", stderr_buf.getvalue())

        stderr_buf = io.StringIO()
        with contextlib.redirect_stderr(stderr_buf):
            rc_tail = ctl.main(["await", "job_any", "--tail", "-1"])
        self.assertNotEqual(rc_tail, 0)
        self.assertIn("INVALID_ARGUMENT", stderr_buf.getvalue())

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp)
            with patch.dict(os.environ, {"AGY_TURNOUT_DATA_DIR": str(data)}, clear=False):
                stderr_buf = io.StringIO()
                with patch.object(sys, "stdin", io.StringIO("\r\n")), contextlib.redirect_stderr(stderr_buf):
                    rc_secret = ctl.main(["config", "set-secret", "EMPTY_KEY"])
                self.assertNotEqual(rc_secret, 0)
                self.assertIn("密钥值不能为空", stderr_buf.getvalue())

    def test_await_dynamic_timeout_and_orphan_recovery(self) -> None:
        import subprocess
        import sys

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()

            # 1. Dynamic timeout alignment: max(job.timeout_sec) + 15s, or config default + 15s
            config.save_backend_settings(limits={"default_timeout_sec": 420}, data_dir=data)
            self._save_fake_job(data, "job_t1", status="completed", timeout_sec=180)
            self._save_fake_job(data, "job_t2", status="completed", timeout_sec=600)
            res_dyn = jobs.await_jobs(["job_t1", "job_t2"], timeout_sec=None, data_dir=data)
            self.assertEqual(res_dyn["effective_timeout_sec"], 615)

            self._save_fake_job(data, "job_t3", status="completed")
            res_cfg = jobs.await_jobs(["job_t3"], timeout_sec=None, data_dir=data)
            self.assertEqual(res_cfg["effective_timeout_sec"], 435)

            res_explicit = jobs.await_jobs(["job_t3"], timeout_sec=90, data_dir=data)
            self.assertEqual(res_explicit["effective_timeout_sec"], 90)

            # 2. Cross-platform OS PID liveness check
            self.assertTrue(jobs._is_pid_alive(os.getpid()))
            dead_proc = subprocess.Popen([sys.executable, "-c", "pass"], shell=False)
            dead_proc.wait(timeout=10)
            self.assertFalse(jobs._is_pid_alive(dead_proc.pid))

            # 3. Dead child + dead monitor -> fast ORPHANED_JOB recovery with log tail preserved
            log_file = config.logs_dir(data) / "job_orphan_dead.log"
            log_file.parent.mkdir(parents=True, exist_ok=True)
            log_file.write_text("last line before crash\n", encoding="utf-8")
            self._save_fake_job(
                data,
                "job_orphan_dead",
                status="running",
                pid=dead_proc.pid,
                monitor_pid=dead_proc.pid,
                log_path=str(log_file),
            )
            res_orphan = jobs.await_jobs(
                ["job_orphan_dead"],
                timeout_sec=5,
                poll_interval_sec=0.05,
                orphan_grace_sec=0.1,
                data_dir=data,
            )
            self.assertFalse(res_orphan["timed_out"])
            self.assertTrue(res_orphan["all_done"])
            j_orphan = res_orphan["jobs"][0]
            self.assertEqual(j_orphan["status"], "failed")
            self.assertEqual((j_orphan.get("error") or {}).get("code"), "ORPHANED_JOB")
            self.assertIn("last line before crash", j_orphan.get("summary") or "")
            # Persisted on disk so panel & CLI no longer show zombie running state
            persisted = jobs.load_job("job_orphan_dead", data_dir=data)
            self.assertEqual(persisted["status"], "failed")
            self.assertEqual((persisted.get("error") or {}).get("code"), "ORPHANED_JOB")

            # 4. Alive child PID must NOT be marked orphaned
            self._save_fake_job(
                data,
                "job_alive_pid",
                status="running",
                pid=os.getpid(),
                monitor_pid=dead_proc.pid,
            )
            res_alive = jobs.await_jobs(
                ["job_alive_pid"],
                timeout_sec=1,
                poll_interval_sec=0.05,
                orphan_grace_sec=0.05,
                data_dir=data,
            )
            self.assertTrue(res_alive["timed_out"])
            self.assertEqual(res_alive["jobs"][0]["status"], "running")

            # 5. Dead child but ALIVE monitor_pid gets extended grace (protects auto_apply post-processing)
            self._save_fake_job(
                data,
                "job_live_monitor",
                status="running",
                pid=dead_proc.pid,
                monitor_pid=os.getpid(),
            )
            res_mon = jobs.await_jobs(
                ["job_live_monitor"],
                timeout_sec=1,
                poll_interval_sec=0.05,
                orphan_grace_sec=0.05,
                data_dir=data,
            )
            self.assertTrue(res_mon["timed_out"])
            self.assertEqual(res_mon["jobs"][0]["status"], "running")

    def test_await_jobs_unlimited_timeout_resolves_to_3600(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()

            self._save_fake_job(data, "job_unlimited_hard", status="completed", timeout_sec=0)
            res_job_zero = jobs.await_jobs(
                ["job_unlimited_hard"], timeout_sec=None, data_dir=data
            )
            self.assertEqual(res_job_zero["effective_timeout_sec"], 3600)

            config.save_backend_settings(limits={"default_timeout_sec": 0}, data_dir=data)
            self._save_fake_job(data, "job_config_unlimited", status="completed")
            res_cfg_zero = jobs.await_jobs(
                ["job_config_unlimited"], timeout_sec=None, data_dir=data
            )
            self.assertEqual(res_cfg_zero["effective_timeout_sec"], 3600)

    def test_ctl_await_brief_compacts_completed_but_keeps_failed_diagnostics(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            self._save_fake_job(
                data,
                "job_brief_ok",
                status="completed",
                summary="VERBOSE_SUMMARY_SENTINEL completed prose",
            )
            self._save_fake_job(
                data,
                "job_brief_applied",
                status="applied",
                summary="VERBOSE_APPLIED_SENTINEL applied prose",
            )
            self._save_fake_job(
                data,
                "job_brief_fail",
                status="failed",
                exit_code=1,
                error={"code": "ADAPTER_ERROR", "message": "boom details"},
            )
            with patch.dict(os.environ, {"AGY_TURNOUT_DATA_DIR": str(data)}, clear=False):
                buf_ok = io.StringIO()
                with contextlib.redirect_stdout(buf_ok):
                    rc_ok = ctl.main(["await", "job_brief_ok", "--timeout", "1", "--brief"])
                self.assertEqual(rc_ok, 0)
                out_ok = buf_ok.getvalue()
                self.assertIn("job=job_brief_ok", out_ok)
                self.assertNotIn("VERBOSE_SUMMARY_SENTINEL", out_ok)
                self.assertNotIn("report_required", out_ok)

                buf_applied = io.StringIO()
                with contextlib.redirect_stdout(buf_applied):
                    rc_applied = ctl.main(
                        ["await", "job_brief_applied", "--timeout", "1", "--brief"]
                    )
                self.assertEqual(rc_applied, 0)
                out_applied = buf_applied.getvalue()
                self.assertIn("job=job_brief_applied", out_applied)
                self.assertNotIn("VERBOSE_APPLIED_SENTINEL", out_applied)

                buf_fail = io.StringIO()
                with contextlib.redirect_stdout(buf_fail):
                    rc_fail = ctl.main(["await", "job_brief_fail", "--timeout", "1", "--brief"])
                self.assertEqual(rc_fail, 1)
                out_fail = buf_fail.getvalue()
                self.assertIn("job=job_brief_fail", out_fail)
                self.assertIn("ADAPTER_ERROR", out_fail)
                self.assertIn("boom details", out_fail)
                self.assertIn("report_required", out_fail)

    def test_ctl_await_prints_session_id_in_normal_and_brief_modes(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            self._save_fake_job(
                data, "job_sess_normal", status="completed", session_id="ses_abc123"
            )
            self._save_fake_job(
                data, "job_sess_brief", status="completed", session_id="ses_abc123"
            )
            self._save_fake_job(
                data, "job_sess_none", status="completed", session_id=None
            )
            self._save_fake_job(
                data, "job_sess_empty", status="completed", session_id="  "
            )
            with patch.dict(os.environ, {"AGY_TURNOUT_DATA_DIR": str(data)}, clear=False):
                for job_id, extra_args in (
                    ("job_sess_normal", []),
                    ("job_sess_brief", ["--brief"]),
                ):
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        rc = ctl.main(["await", job_id, "--timeout", "1", *extra_args])
                    self.assertEqual(rc, 0)
                    out = buf.getvalue()
                    self.assertIn(f"job={job_id}", out)
                    self.assertIn("session=ses_abc123", out)

                for job_id in ("job_sess_none", "job_sess_empty"):
                    for extra_args in ([], ["--brief"]):
                        buf = io.StringIO()
                        with contextlib.redirect_stdout(buf):
                            rc = ctl.main(
                                ["await", job_id, "--timeout", "1", *extra_args]
                            )
                        self.assertEqual(rc, 0)
                        out = buf.getvalue()
                        self.assertIn(f"job={job_id}", out)
                        self.assertNotIn("session=", out)

    def test_orphan_reconcile_alive_monitor_20s_within_grace_not_orphaned(self) -> None:
        import subprocess
        import sys

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            dead_proc = subprocess.Popen([sys.executable, "-c", "pass"], shell=False)
            dead_proc.wait(timeout=10)
            now_wall = time.time()
            self._save_fake_job(
                data,
                "job_mon_alive_20s",
                status="running",
                pid=dead_proc.pid,
                monitor_pid=os.getpid(),
                last_activity_at=now_wall - 20.0,
            )
            job_path = jobs._job_path("job_mon_alive_20s", data)
            os.utime(job_path, (now_wall - 20.0, now_wall - 20.0))
            now_mono = time.monotonic()
            result = jobs._try_reconcile_orphaned_job(
                "job_mon_alive_20s",
                jobs.load_job("job_mon_alive_20s", data_dir=data),
                {"job_mon_alive_20s": now_mono - 20.0},
                now_mono,
                0.05,
                1500,
                data,
            )
            self.assertEqual(result["status"], "running")
            persisted = jobs.load_job("job_mon_alive_20s", data_dir=data)
            self.assertEqual(persisted["status"], "running")

    def test_monitor_terminal_write_reclaims_orphan_but_not_stopped(self) -> None:
        import time

        prev_depth = os.environ.pop("AGY_TURNOUT_DEPTH", None)

        def _restore_depth() -> None:
            if prev_depth is not None:
                os.environ["AGY_TURNOUT_DEPTH"] = prev_depth
            else:
                os.environ.pop("AGY_TURNOUT_DEPTH", None)

        self.addCleanup(_restore_depth)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            work = Path(tmp) / "work"
            work.mkdir()
            cfg = {
                "version": 1,
                "dispatch_mode": "auto",
                "view_mode": "minimal",
                "priority": ["dsh"],
                "apply_policy": "review",
                "limits": {"max_summary_chars": 1500},
                "backends": {
                    "dsh": {
                        "enabled": True,
                        "type": "dsh",
                        "command": sys.executable,
                        "profile": "",
                        "extra_args": [],
                    }
                },
            }
            config.save_config(cfg, data)
            from server import adapters

            fake_plan = adapters.CommandPlan(
                backend="dsh",
                backend_type="dsh",
                model="",
                argv=[sys.executable, "-c", "print('ok')"],
                resolved_command=sys.executable,
            )

            def _overwrite_orphan(log_path, **kwargs):
                jid = Path(str(log_path)).stem
                cur = jobs.load_job(jid, data_dir=data)
                cur["status"] = "failed"
                cur["error"] = {"code": "ORPHANED_JOB", "message": "premature"}
                cur["finished_at"] = time.time()
                jobs.save_job(cur, data_dir=data)
                return {"summary": "final summary", "session_id": None, "usage": None}

            with patch("server.jobs.parse_ndjson_summary", side_effect=_overwrite_orphan):
                with patch("server.jobs.build_command", return_value=fake_plan):
                    with patch("server.jobs.select_backend", return_value=("dsh", {"env_passthrough": []})):
                        res = jobs.start_job(str(work), "reclaim orphan", mode="ro", wait_sec=10, data_dir=data)
            self.assertEqual(res["status"], "completed")
            persisted = jobs.load_job(res["job_id"], data_dir=data)
            self.assertEqual(persisted["status"], "completed")
            self.assertIsNone(persisted.get("error"))

            def _overwrite_stopped(log_path, **kwargs):
                jid = Path(str(log_path)).stem
                cur = jobs.load_job(jid, data_dir=data)
                cur["status"] = "stopped"
                jobs.save_job(cur, data_dir=data)
                return {"summary": "final summary", "session_id": None, "usage": None}

            with patch("server.jobs.parse_ndjson_summary", side_effect=_overwrite_stopped):
                with patch("server.jobs.build_command", return_value=fake_plan):
                    with patch("server.jobs.select_backend", return_value=("dsh", {"env_passthrough": []})):
                        res_stopped = jobs.start_job(str(work), "keep stopped", mode="ro", wait_sec=10, data_dir=data)
            self.assertEqual(res_stopped["status"], "stopped")
            persisted_stopped = jobs.load_job(res_stopped["job_id"], data_dir=data)
            self.assertEqual(persisted_stopped["status"], "stopped")


    def test_mcp_force_strict_bool_and_tail_bounds(self) -> None:
        with patch("server.turnout_mcp.apply_job", return_value={"applied": True}) as m_apply:
            for raw, expected in (
                ("false", False),
                ("0", False),
                (False, False),
                ("true", True),
                ("1", True),
                (True, True),
            ):
                resp = turnout_mcp.handle_tool_call(
                    "turnout_ui_apply", {"job_id": "job_f", "force": raw}
                )
                self.assertFalse(resp["isError"], raw)
                self.assertIs(m_apply.call_args.kwargs.get("force"), expected, raw)
            self.assertEqual(m_apply.call_count, 6)
            for bad in ("yes", "on", "", 2, [], {}):
                resp_bad = turnout_mcp.handle_tool_call(
                    "turnout_ui_apply", {"job_id": "job_f", "force": bad}
                )
                self.assertTrue(resp_bad["isError"], bad)
                self.assertEqual(
                    resp_bad["structuredContent"]["error"]["code"], "INVALID_ARGUMENT"
                )
            self.assertEqual(m_apply.call_count, 6)

        with patch("server.turnout_mcp.undo_job", return_value={"reverted": True}) as m_undo:
            resp_undo = turnout_mcp.handle_tool_call(
                "turnout_ui_undo", {"job_id": "job_u", "force": "false"}
            )
            self.assertFalse(resp_undo["isError"])
            self.assertIs(m_undo.call_args.kwargs.get("force"), False)
            resp_undo_bad = turnout_mcp.handle_tool_call(
                "turnout_ui_undo", {"job_id": "job_u", "force": "maybe"}
            )
            self.assertTrue(resp_undo_bad["isError"])
            self.assertEqual(
                resp_undo_bad["structuredContent"]["error"]["code"], "INVALID_ARGUMENT"
            )
            self.assertEqual(m_undo.call_count, 1)

        with patch(
            "server.turnout_mcp.tail_log_chunk", return_value={"chunk": "", "eof": True}
        ) as m_tail:
            for bad_args in (
                {"offset": -1},
                {"offset": "0"},
                {"offset": True},
                {"offset": 1.5},
                {"limit_bytes": 0},
                {"limit_bytes": 1048577},
                {"limit_bytes": "abc"},
                {"limit_bytes": True},
            ):
                resp_tail = turnout_mcp.handle_tool_call(
                    "turnout_ui_tail", {"job_id": "job_tail", **bad_args}
                )
                self.assertTrue(resp_tail["isError"], bad_args)
                self.assertEqual(
                    resp_tail["structuredContent"]["error"]["code"],
                    "INVALID_ARGUMENT",
                    bad_args,
                )
            m_tail.assert_not_called()

            resp_tail_ok = turnout_mcp.handle_tool_call(
                "turnout_ui_tail",
                {"job_id": "job_tail", "offset": 0, "limit_bytes": 1048576},
            )
            self.assertFalse(resp_tail_ok["isError"])
            m_tail.assert_called_once_with(job_id="job_tail", offset=0, limit_bytes=1048576)

    def test_mcp_run_strict_prompt_cwd_files_task_and_session(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            work = Path(tmp) / "work"
            work.mkdir()
            dummy_job = {
                "job_id": "job_strict_ok",
                "status": "completed",
                "backend": "dsh",
                "mode": "ro",
                "changed_files": [],
                "exit_code": 0,
                "duration_ms": 1,
                "auto_applied": False,
            }
            with patch("server.turnout_mcp.start_job", return_value=dummy_job) as m_start:
                bad_calls = [
                    {"cwd": str(work), "prompt": None},
                    {"cwd": str(work), "prompt": 123},
                    {"cwd": str(work), "prompt": "   "},
                    {"cwd": str(work)},
                    {"cwd": None, "prompt": "ok"},
                    {"cwd": 123, "prompt": "ok"},
                    {"cwd": "  ", "prompt": "ok"},
                    {"cwd": str(work), "prompt": "ok", "files": "a.py"},
                    {"cwd": str(work), "prompt": "ok", "files": [1, "b.py"]},
                    {"cwd": str(work), "prompt": "ok", "files": {"a.py": 1}},
                    {"cwd": str(work), "prompt": "ok", "task_type": "deploy"},
                    {"cwd": str(work), "prompt": "ok", "task_type": ""},
                    {"cwd": str(work), "prompt": "ok", "task_type": 1},
                    {"cwd": str(work), "prompt": "ok", "session_id": ""},
                    {"cwd": str(work), "prompt": "ok", "session_id": 123},
                    {"cwd": str(work), "prompt": "ok", "session_id": "bad id"},
                    {"cwd": str(work), "prompt": "ok", "session_id": "a;b"},
                    {"cwd": str(work), "prompt": "ok", "session_id": "a&b"},
                    {"cwd": str(work), "prompt": "ok", "session_id": "a|b"},
                    {"cwd": str(work), "prompt": "ok", "session_id": "a$b"},
                    {"cwd": str(work), "prompt": "ok", "session_id": "a%b"},
                    {"cwd": str(work), "prompt": "ok", "session_id": "a^b"},
                    {"cwd": str(work), "prompt": "ok", "session_id": "a<b"},
                    {"cwd": str(work), "prompt": "ok", "session_id": "a>b"},
                    {"cwd": str(work), "prompt": "ok", "session_id": "a'b"},
                    {"cwd": str(work), "prompt": "ok", "session_id": 'a"b'},
                    {"cwd": str(work), "prompt": "ok", "session_id": "a\nb"},
                    {"cwd": str(work), "prompt": "ok", "session_id": "a\tb"},
                    {"cwd": str(work), "prompt": "ok", "session_id": "a\x00b"},
                ]
                for bad in bad_calls:
                    resp_bad = turnout_mcp.handle_tool_call("turnout_run", bad)
                    self.assertTrue(resp_bad["isError"], bad)
                    self.assertEqual(
                        resp_bad["structuredContent"]["error"]["code"],
                        "INVALID_ARGUMENT",
                        bad,
                    )
                m_start.assert_not_called()

                resp_ok = turnout_mcp.handle_tool_call(
                    "turnout_run",
                    {
                        "cwd": str(work),
                        "prompt": "ok",
                        "files": ["a.py", "b.py"],
                        "task_type": "review",
                        "session_id": "ses-valid_123",
                    },
                )
                self.assertFalse(resp_ok["isError"])
                m_start.assert_called_once()
                kwargs = m_start.call_args.kwargs
                self.assertEqual(kwargs.get("cwd"), str(work))
                self.assertEqual(kwargs.get("prompt"), "ok")
                self.assertEqual(kwargs.get("files"), ["a.py", "b.py"])
                self.assertEqual(kwargs.get("task_type"), "review")
                self.assertEqual(kwargs.get("session_id"), "ses-valid_123")


if __name__ == "__main__":
    unittest.main()
