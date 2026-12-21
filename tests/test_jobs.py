import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from server import adapters, config, jobs


class TestJobs(unittest.TestCase):
    def setUp(self) -> None:
        depth_env = mock.patch.dict(os.environ, {}, clear=False)
        depth_env.start()
        os.environ.pop("AGY_TURNOUT_DEPTH", None)
        self.addCleanup(depth_env.stop)

    def _write_cfg(self, data_dir: Path) -> None:
        cfg = {
            "version": 1,
            "dispatch_mode": "auto",
            "view_mode": "minimal",
            "priority": ["dsh"],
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
        config.save_config(cfg, data_dir)

    def test_large_output_truncated_and_secret_redacted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            work = Path(tmp) / "work"
            work.mkdir()
            self._write_cfg(data)

            script = "print('Bearer supersecrettoken12345'); print('A' * 102400)"
            fake_plan = adapters.CommandPlan(
                backend="dsh",
                backend_type="dsh",
                model="",
                argv=[sys.executable, "-c", script],
                resolved_command=sys.executable,
            )
            with mock.patch("server.jobs.build_command", return_value=fake_plan):
                with mock.patch("server.jobs.select_backend", return_value=("dsh", {"env_passthrough": []})):
                    res = jobs.start_job(str(work), "dump output", mode="ro", wait_sec=10, data_dir=data)

            self.assertEqual(res["status"], "completed")
            self.assertLessEqual(len(res["summary"]), 1520)  # includes truncated prefix marker
            log_text = Path(res["log_path"]).read_text(encoding="utf-8")
            self.assertGreater(len(log_text), 100000)
            self.assertNotIn("supersecrettoken12345", log_text)
            self.assertIn("[REDACTED]", log_text)

    def test_stop_running_job(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            work = Path(tmp) / "work"
            work.mkdir()
            self._write_cfg(data)

            fake_plan = adapters.CommandPlan(
                backend="dsh",
                backend_type="dsh",
                model="",
                argv=[sys.executable, "-c", "import time; print('started', flush=True); time.sleep(30)"],
                resolved_command=sys.executable,
            )
            with mock.patch("server.jobs.build_command", return_value=fake_plan):
                with mock.patch("server.jobs.select_backend", return_value=("dsh", {"env_passthrough": []})):
                    res = jobs.start_job(str(work), "sleep", mode="ro", wait_sec=0, data_dir=data)
            self.assertEqual(res["status"], "running")

            stopped = jobs.stop_job(res["job_id"], data_dir=data)
            self.assertEqual(stopped["status"], "stopped")

    def test_limit_error_classified_as_subagent_limit_reached(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            work = Path(tmp) / "work"
            work.mkdir()
            self._write_cfg(data)

            fake_plan = adapters.CommandPlan(
                backend="dsh",
                backend_type="dsh",
                model="",
                argv=[sys.executable, "-c", "import sys; print('Error 429: rate limit exceeded'); sys.exit(1)"],
                resolved_command=sys.executable,
            )
            with mock.patch("server.jobs.build_command", return_value=fake_plan):
                with mock.patch("server.jobs.select_backend", return_value=("dsh", {"env_passthrough": []})):
                    res = jobs.start_job(str(work), "trigger limit", mode="ro", wait_sec=10, data_dir=data)

            self.assertEqual(res["status"], "failed")
            self.assertEqual(res["error"]["code"], "SUBAGENT_LIMIT_REACHED")
            self.assertIs(res["error"]["fallback_to_host"], True)

    def test_cleanup_expired_removes_old_logs_and_keeps_active_worktree(self) -> None:
        import os
        import time

        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            self._write_cfg(data)

            logs = config.logs_dir(data)
            logs.mkdir(parents=True, exist_ok=True)
            old_ts = time.time() - 10 * 86400

            old_log = logs / "job_old_inactive.log"
            old_log.write_text("old inactive log", encoding="utf-8")
            jobs.save_job(
                {
                    "job_id": "job_old_inactive",
                    "status": "completed",
                    "created_at": old_ts,
                    "finished_at": old_ts,
                    "log_path": str(old_log),
                    "worktree_path": None,
                },
                data_dir=data,
            )

            active_log = logs / "job_old_active.log"
            active_log.write_text("old active log", encoding="utf-8")
            jobs.save_job(
                {
                    "job_id": "job_old_active",
                    "status": "completed",
                    "created_at": old_ts,
                    "finished_at": old_ts,
                    "log_path": str(active_log),
                    "worktree_path": str(Path(tmp) / "active_worktree"),
                },
                data_dir=data,
            )

            snaps = config.snapshots_dir(data)
            snaps.mkdir(parents=True, exist_ok=True)
            old_snap = snaps / "snap_old"
            old_snap.mkdir()
            old_snap_mtime = time.time() - 20 * 86400
            os.utime(old_snap, (old_snap_mtime, old_snap_mtime))

            result = jobs.cleanup_expired(data_dir=data)

            self.assertEqual(result["removed_logs"], 1)
            self.assertEqual(result["removed_snapshots"], 1)
            self.assertFalse(old_log.exists())
            self.assertFalse(old_snap.exists())
            self.assertTrue(active_log.exists())


if __name__ == "__main__":
    unittest.main()
