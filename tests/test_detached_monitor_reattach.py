"""Tests for file-backed detached workers and post-restart monitor re-attachment."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from server import adapters, config, jobs
from server.config import TurnoutError


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"], shell=False)
    proc.wait(timeout=10)
    return proc.pid


def _wait_thread_gone(job_id: str, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with jobs._LOCK:
            thread = jobs._MONITOR_THREADS.get(job_id)
        if thread is None or not thread.is_alive():
            return
        time.sleep(0.05)


def _wait_terminal(job_id: str, data_dir: Path, timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = jobs.load_job(job_id, data_dir=data_dir)
    while time.monotonic() < deadline:
        last = jobs.load_job(job_id, data_dir=data_dir)
        if last.get("status") in jobs.TERMINAL_STATUSES:
            return last
        time.sleep(0.05)
    return last


class TestDetachedMonitorReattach(unittest.TestCase):
    def setUp(self) -> None:
        depth_env = mock.patch.dict(os.environ, {}, clear=False)
        depth_env.start()
        os.environ.pop("AGY_TURNOUT_DEPTH", None)
        self.addCleanup(depth_env.stop)
        self._orig_can_reattach = jobs._CAN_REATTACH
        self.addCleanup(lambda: jobs.enable_monitor_reattach(self._orig_can_reattach))

    def _opencode_plan(self, script: str) -> adapters.CommandPlan:
        return adapters.CommandPlan(
            backend="opencode",
            backend_type="opencode",
            model="",
            argv=[sys.executable, "-c", script],
            resolved_command=sys.executable,
        )

    def test_file_backed_stdout_tailing_and_summary(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            work = Path(tmp) / "work"
            work.mkdir()

            script = (
                "import json, time\n"
                "print(json.dumps({'type': 'step_start'}), flush=True)\n"
                "time.sleep(0.15)\n"
                "print(json.dumps({'type': 'text', 'part': {'text': 'detached stdout ok'}}), flush=True)\n"
                "print(json.dumps({'type': 'step_finish', 'sessionID': 'ses_detached', "
                "'part': {'reason': 'stop', 'tokens': {'input': 10, 'output': 5}}}), flush=True)\n"
            )
            plan = self._opencode_plan(script)
            with mock.patch("server.jobs.build_command", return_value=plan):
                with mock.patch("server.jobs.select_backend", return_value=("opencode", {"env_passthrough": []})):
                    res = jobs.start_job(
                        str(work),
                        "file backed stdout",
                        mode="ro",
                        timeout_sec=15,
                        idle_timeout_sec=0,
                        wait_sec=10,
                        data_dir=data,
                    )

            self.assertEqual(res["status"], "completed")
            self.assertEqual(res["exit_code"], 0)
            self.assertGreaterEqual(int(res["steps_count"]), 1)
            self.assertEqual(res["session_id"], "ses_detached")
            self.assertIn("detached stdout ok", res["summary"] or "")
            log_text = Path(res["log_path"]).read_text(encoding="utf-8")
            self.assertIn("detached stdout ok", log_text)
            self.assertIn("step_finish", log_text)

    def test_post_restart_reattaches_detached_child(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            work = Path(tmp) / "work"
            work.mkdir()
            logs = config.logs_dir(data)
            logs.mkdir(parents=True, exist_ok=True)

            job_id = "job_reattach_live"
            log_path = logs / f"{job_id}.log"
            script = (
                "import json, time\n"
                "print(json.dumps({'type': 'step_start'}), flush=True)\n"
                "for i in range(6):\n"
                "    time.sleep(0.2)\n"
                "    print(json.dumps({'type': 'text', 'part': {'text': f'chunk {i}'}}), flush=True)\n"
                "print(json.dumps({'type': 'step_finish', 'sessionID': 'ses_reattach', "
                "'part': {'reason': 'stop', 'tokens': {'input': 7, 'output': 3}}}), flush=True)\n"
            )
            log_fh = log_path.open("ab")
            try:
                if os.name == "nt":
                    creationflags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                    proc = subprocess.Popen(
                        [sys.executable, "-c", script],
                        cwd=str(work),
                        stdin=subprocess.DEVNULL,
                        stdout=log_fh,
                        stderr=subprocess.STDOUT,
                        shell=False,
                        creationflags=creationflags,
                    )
                else:
                    proc = subprocess.Popen(
                        [sys.executable, "-c", script],
                        cwd=str(work),
                        stdin=subprocess.DEVNULL,
                        stdout=log_fh,
                        stderr=subprocess.STDOUT,
                        shell=False,
                        start_new_session=True,
                    )
            finally:
                log_fh.close()

            dead_monitor_pid = _dead_pid()
            now = time.time()
            try:
                jobs.save_job(
                    {
                        "job_id": job_id,
                        "status": "running",
                        "backend": "opencode",
                        "backend_type": "opencode",
                        "model": "",
                        "mode": "ro",
                        "task_type": None,
                        "worktree_base": "head",
                        "prompt_preview": "",
                        "prompt": "",
                        "assembled_prompt": "",
                        "prompt_files": [],
                        "prompt_context": "",
                        "prompt_verify": "",
                        "current_activity": "",
                        "recent_activities": [],
                        "cwd": str(work),
                        "run_cwd": str(work),
                        "repo_root": None,
                        "base_commit": None,
                        "worktree_path": None,
                        "session_id": None,
                        "conversation_id": None,
                        "timeout_sec": 15,
                        "idle_timeout_sec": 0,
                        "steps_count": 0,
                        "last_activity_at": now,
                        "timeout_reason": None,
                        "termination_reason": None,
                        "has_recoverable_changes": False,
                        "created_at": now,
                        "finished_at": None,
                        "duration_ms": None,
                        "exit_code": None,
                        "changed_files": [],
                        "summary": "",
                        "log_path": str(log_path),
                        "warning": None,
                        "worktree_warnings": [],
                        "auto_applied": False,
                        "error": None,
                        "pid": proc.pid,
                        "monitor_pid": dead_monitor_pid,
                    },
                    data_dir=data,
                )

                reattached = jobs.reattach_live_jobs(data_dir=data)
                self.assertIn(job_id, reattached)
                claimed = jobs.load_job(job_id, data_dir=data)
                self.assertEqual(claimed["monitor_pid"], os.getpid())
                self.assertEqual(claimed["status"], "running")

                final = _wait_terminal(job_id, data, timeout=10.0)
                self.assertEqual(final["status"], "completed")
                self.assertEqual(final["exit_code"], 0)
                self.assertIsNone(final.get("error"))
                self.assertEqual(final["session_id"], "ses_reattach")
                self.assertIn("chunk 5", final["summary"] or "")
                self.assertIn("chunk 5", log_path.read_text(encoding="utf-8"))
                _wait_thread_gone(job_id)
            finally:
                try:
                    if proc.poll() is None:
                        jobs._terminate_external_process(proc.pid)
                    proc.wait(timeout=3.0)
                except Exception:
                    pass

    def test_reconcile_without_reattach_capability_keeps_live_job_running(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            logs = config.logs_dir(data)
            logs.mkdir(parents=True, exist_ok=True)
            child = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                shell=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                job_id = "job_reconcile_no_reattach"
                dead_monitor_pid = _dead_pid()
                now = time.time()
                log_path = logs / f"{job_id}.log"
                log_path.write_text("running\n", encoding="utf-8")
                jobs.save_job(
                    {
                        "job_id": job_id,
                        "status": "running",
                        "backend": "opencode",
                        "backend_type": "opencode",
                        "pid": child.pid,
                        "monitor_pid": dead_monitor_pid,
                        "created_at": now,
                        "last_activity_at": now,
                        "log_path": str(log_path),
                        "changed_files": [],
                    },
                    data_dir=data,
                )
                jobs.enable_monitor_reattach(False)
                job = jobs.load_job(job_id, data_dir=data)
                dead_since: dict[str, float] = {}
                now_mono = time.monotonic()
                result = jobs._try_reconcile_orphaned_job(
                    job_id, job, dead_since, now_mono, 15.0, 1500, data
                )
                self.assertEqual(result["status"], "running")
                result2 = jobs._try_reconcile_orphaned_job(
                    job_id, job, {job_id: now_mono - 1000.0}, now_mono, 0.05, 1500, data
                )
                self.assertEqual(result2["status"], "running")
                persisted = jobs.load_job(job_id, data_dir=data)
                self.assertEqual(persisted["status"], "running")
                self.assertEqual(persisted["monitor_pid"], dead_monitor_pid)
                self.assertIsNone(persisted.get("error"))
                with jobs._LOCK:
                    self.assertNotIn(job_id, jobs._MONITOR_THREADS)
            finally:
                try:
                    child.kill()
                    child.wait(timeout=5.0)
                except Exception:
                    pass

    @unittest.skipUnless(os.name == "nt", "Windows creationflags only")
    def test_windows_creationflags_detached_without_breakaway(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            work = Path(tmp) / "work"
            work.mkdir()
            captured: dict = {}

            def fake_popen(argv, **kwargs):
                captured.update(kwargs)
                raise RuntimeError("stop after capture")

            plan = self._opencode_plan("print('never')")
            with mock.patch("server.jobs.build_command", return_value=plan):
                with mock.patch("server.jobs.select_backend", return_value=("opencode", {"env_passthrough": []})):
                    with mock.patch(
                        "server.jobs.detect_repo_root",
                        side_effect=TurnoutError("NO_REPO", "not a repo"),
                    ):
                        with mock.patch("server.jobs.subprocess.Popen", side_effect=fake_popen):
                            with self.assertRaises(TurnoutError) as ctx:
                                jobs.start_job(
                                    str(work),
                                    "capture flags",
                                    mode="ro",
                                    timeout_sec=10,
                                    idle_timeout_sec=0,
                                    wait_sec=0,
                                    data_dir=data,
                                )
            self.assertEqual(ctx.exception.code, "ADAPTER_ERROR")
            flags = int(captured.get("creationflags", 0))
            expected = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
            self.assertEqual(flags, expected)
            self.assertEqual(flags & 0x01000000, 0)
            self.assertNotEqual(captured.get("stdout"), subprocess.PIPE)
            self.assertTrue(hasattr(captured.get("stdout"), "fileno"))

    def test_secret_redaction_in_finalized_log_and_tail_log_chunk(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            work = Path(tmp) / "work"
            work.mkdir()
            secret = "supersecrettoken12345"

            plan = self._opencode_plan(f"print('Bearer {secret}', flush=True)")
            with mock.patch("server.jobs.build_command", return_value=plan):
                with mock.patch("server.jobs.select_backend", return_value=("opencode", {"env_passthrough": []})):
                    res = jobs.start_job(
                        str(work),
                        "redact final log",
                        mode="ro",
                        timeout_sec=10,
                        idle_timeout_sec=0,
                        wait_sec=10,
                        data_dir=data,
                    )
            self.assertEqual(res["status"], "completed")
            log_text = Path(res["log_path"]).read_text(encoding="utf-8")
            self.assertNotIn(secret, log_text)
            self.assertIn("[REDACTED]", log_text)
            chunk = jobs.tail_log_chunk(res["job_id"], offset=0, data_dir=data)
            self.assertNotIn(secret, chunk["chunk"])
            self.assertIn("[REDACTED]", chunk["chunk"])

            # tail_log_chunk also redacts logs that have not been finalized/sanitized yet.
            raw_job_id = "job_tail_redact_raw"
            raw_log = config.logs_dir(data) / f"{raw_job_id}.log"
            raw_log.write_text(f"Bearer {secret}\n", encoding="utf-8")
            jobs.save_job(
                {
                    "job_id": raw_job_id,
                    "status": "running",
                    "backend": "opencode",
                    "backend_type": "opencode",
                    "created_at": time.time(),
                    "log_path": str(raw_log),
                },
                data_dir=data,
            )
            raw_chunk = jobs.tail_log_chunk(raw_job_id, offset=0, data_dir=data)
            self.assertNotIn(secret, raw_chunk["chunk"])
            self.assertIn("[REDACTED]", raw_chunk["chunk"])


if __name__ == "__main__":
    unittest.main()
