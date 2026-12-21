"""Independent regression tests for stability fixes (no network, no real CLI)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from server import adapters, ctl, config, jobs
from server.adapters.opencode import OpenCodeAdapter
from server.config import TurnoutError
from server.worktree import create_worktree, is_ignored_worktree_path, remove_worktree


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True, shell=False)


def _init_git_repo(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init")
    _git(root, "config", "user.name", "Turnout Test")
    _git(root, "config", "user.email", "turnout-test@example.com")
    _git(root, "config", "core.autocrlf", "false")
    (root / "hello.txt").write_bytes(b"v1\n")
    _git(root, "add", "hello.txt")
    _git(root, "commit", "-m", "init hello")


def _usage_log_line() -> str:
    return json.dumps(
        {
            "type": "step_finish",
            "sessionID": "ses_usage_test",
            "part": {
                "reason": "stop",
                "tokens": {
                    "input": 120,
                    "output": 30,
                    "reasoning": 5,
                    "cache": {"read": 40, "write": 10},
                },
            },
        },
        ensure_ascii=False,
    )


class TestStabilityFixes(unittest.TestCase):
    def test_default_config_matches_example(self) -> None:
        example_path = Path(__file__).resolve().parent.parent / "config.example.json"
        example = json.loads(example_path.read_text(encoding="utf-8"))
        self.assertEqual(config.DEFAULT_CONFIG, example)
        limits = example["limits"]
        self.assertEqual(limits["idle_timeout_sec"], 300)
        self.assertEqual(limits["default_timeout_sec"], 0)
        self.assertEqual(limits["max_steps"], 0)
        self.assertEqual(example["priority"], [])

    def test_build_child_env_preserves_systemdrive_on_windows(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            with mock.patch("server.config.os.name", "nt"):
                with mock.patch.dict(os.environ, {"SYSTEMDRIVE": "Z:"}, clear=False):
                    env = config.build_child_env({}, data_dir=data)
            self.assertEqual(env.get("SYSTEMDRIVE"), "Z:")

    def test_validate_limits_consistency(self) -> None:
        bad = config.validate_limits_consistency(
            {"default_timeout_sec": 120, "idle_timeout_sec": 300}
        )
        self.assertTrue(bad)
        self.assertIn("idle_timeout_sec", bad[0])
        self.assertIn("default_timeout_sec", bad[0])

        self.assertEqual(
            config.validate_limits_consistency(
                {"default_timeout_sec": 0, "idle_timeout_sec": 300}
            ),
            [],
        )
        self.assertEqual(
            config.validate_limits_consistency(
                {"default_timeout_sec": 300, "idle_timeout_sec": 0}
            ),
            [],
        )
        self.assertEqual(
            config.validate_limits_consistency(
                {"default_timeout_sec": 300, "idle_timeout_sec": 300}
            ),
            [],
        )

    def test_ignored_worktree_paths(self) -> None:
        ignored = [
            "%SystemDrive%/ProgramData/Microsoft/Windows/Caches/a.db",
            "%systemdrive%\\foo",
            "%SystemDrive%",
        ]
        for rel in ignored:
            self.assertTrue(is_ignored_worktree_path(rel), rel)
        for rel in ("src/app.py", "docs/README.md"):
            self.assertFalse(is_ignored_worktree_path(rel), rel)

    def test_opencode_inspect_stream_line_signals(self) -> None:
        adapter = OpenCodeAdapter()
        finish = adapter.inspect_stream_line(
            json.dumps({"type": "step_finish", "part": {"reason": "stop"}})
        )
        self.assertTrue(finish.is_step_end)
        self.assertFalse(finish.in_llm_step)
        self.assertTrue(finish.turn_stopped)

        wait = adapter.inspect_stream_line(
            json.dumps({"type": "background_wait", "jobs": [{"title": "slow task"}]})
        )
        self.assertTrue(wait.awaiting_background)
        self.assertFalse(wait.in_llm_step)
        self.assertEqual(wait.event_kind, "wait")

    def test_compute_cache_hit_rate(self) -> None:
        rate = jobs.compute_cache_hit_rate(
            {"input_tokens": 300, "cache_read_tokens": 100}
        )
        self.assertAlmostEqual(rate, 0.25, places=4)
        self.assertIsNone(jobs.compute_cache_hit_rate({"input_tokens": 0, "cache_read_tokens": 0}))
        self.assertIsNone(jobs.compute_cache_hit_rate({}))
        self.assertIsNone(jobs.compute_cache_hit_rate(None))

    def test_zero_idle_timeout_never_triggers_during_llm_step(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            work = Path(tmp) / "work"
            work.mkdir()

            script = (
                "import time\n"
                'print(\'{"type":"step_start"}\', flush=True)\n'
                "time.sleep(1.3)\n"
                'print(\'{"type":"step_finish","part":{"reason":"stop"}}\', flush=True)\n'
            )
            plan = adapters.CommandPlan(
                backend="opencode",
                backend_type="opencode",
                model="",
                argv=[sys.executable, "-c", script],
                resolved_command=sys.executable,
            )
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("AGY_TURNOUT_DEPTH", None)
                with mock.patch("server.jobs.build_command", return_value=plan):
                    with mock.patch(
                        "server.jobs.select_backend",
                        return_value=("opencode", {"env_passthrough": []}),
                    ):
                        res = jobs.start_job(
                            str(work),
                            "llm step with disabled idle timeout",
                            mode="ro",
                            timeout_sec=0,
                            idle_timeout_sec=0,
                            wait_sec=6,
                            data_dir=data,
                        )
            self.assertEqual(res["status"], "completed")
            self.assertIsNone(res["timeout_reason"])
            stored = jobs.load_job(res["job_id"], data_dir=data)
            self.assertEqual(stored["idle_timeout_sec"], 0)

    def test_discard_and_reconcile_backfill_usage_from_log(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            logs = config.logs_dir(data)
            logs.mkdir(parents=True, exist_ok=True)

            # discard_job backfills historical token usage from logs/<job_id>.log.
            jid_discard = "job_usage_discard"
            log_discard = logs / f"{jid_discard}.log"
            log_discard.write_text(_usage_log_line() + "\n", encoding="utf-8")
            now = time.time()
            jobs.save_job(
                {
                    "job_id": jid_discard,
                    "status": "failed",
                    "backend": "opencode",
                    "backend_type": "opencode",
                    "created_at": now,
                    "finished_at": now,
                    "log_path": str(log_discard),
                    "worktree_path": None,
                    "repo_root": None,
                    "usage": {},
                },
                data_dir=data,
            )
            discarded = jobs.discard_job(jid_discard, data_dir=data)
            self.assertEqual(discarded["status"], "discarded")
            stored_discard = jobs.load_job(jid_discard, data_dir=data)
            self.assertGreater(int(stored_discard["usage"]["input_tokens"]), 0)
            self.assertGreater(int(stored_discard["usage"]["total_tokens"]), 0)

            # _try_reconcile_orphaned_job also recovers usage when marking ORPHANED_JOB.
            jid_orphan = "job_usage_orphan"
            log_orphan = logs / f"{jid_orphan}.log"
            log_orphan.write_text(_usage_log_line() + "\n", encoding="utf-8")
            jobs.save_job(
                {
                    "job_id": jid_orphan,
                    "status": "running",
                    "backend": "opencode",
                    "backend_type": "opencode",
                    "created_at": now,
                    "finished_at": None,
                    "log_path": str(log_orphan),
                    "worktree_path": None,
                    "repo_root": None,
                    "pid": 424242,
                    "usage": {},
                },
                data_dir=data,
            )
            dead_since: dict[str, float] = {}
            with mock.patch("server.jobs._is_pid_alive", return_value=False):
                job = jobs.load_job(jid_orphan, data_dir=data)
                first = jobs._try_reconcile_orphaned_job(
                    jid_orphan, job, dead_since, 100.0, 15.0, 1500, data
                )
                self.assertEqual(first["status"], "running")
                reconciled = jobs._try_reconcile_orphaned_job(
                    jid_orphan, job, dead_since, 200.0, 15.0, 1500, data
                )
            self.assertEqual(reconciled["status"], "failed")
            self.assertEqual(reconciled["error"]["code"], "ORPHANED_JOB")
            stored_orphan = jobs.load_job(jid_orphan, data_dir=data)
            self.assertGreater(int(stored_orphan["usage"]["input_tokens"]), 0)
            self.assertGreater(int(stored_orphan["usage"]["total_tokens"]), 0)

    def test_orphaned_job_recovery_requires_force(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            data.mkdir()
            _init_git_repo(repo)

            jid = "job_orphan_recover"
            wt_path: Path | None = None
            try:
                created = create_worktree(
                    jid,
                    repo,
                    data_dir=data,
                    worktree_base="head",
                )
                wt_path = Path(created["worktree_path"])
                base_commit = str(created["base_commit"])
                (wt_path / "hello.txt").write_text("v2\n", encoding="utf-8")
                now = time.time()
                jobs.save_job(
                    {
                        "job_id": jid,
                        "status": "failed",
                        "error": {
                            "code": "ORPHANED_JOB",
                            "message": "监控连接中断",
                        },
                        "termination_reason": "monitor_restart",
                        "backend": "opencode",
                        "backend_type": "opencode",
                        "mode": "rw",
                        "created_at": now,
                        "finished_at": now,
                        "repo_root": str(repo),
                        "worktree_path": str(wt_path),
                        "base_commit": base_commit,
                        "changed_files": ["hello.txt"],
                        "has_recoverable_changes": True,
                        "log_path": str(config.logs_dir(data) / f"{jid}.log"),
                    },
                    data_dir=data,
                )

                with self.assertRaises(TurnoutError) as ctx:
                    jobs.apply_job(jid, force=False, data_dir=data)
                self.assertEqual(ctx.exception.code, "INVALID_STATE")

                applied = jobs.apply_job(jid, force=True, data_dir=data)
                self.assertEqual(applied["status"], "applied")
                self.assertTrue(applied.get("recovered_from_orphan"))
                self.assertEqual((repo / "hello.txt").read_text(encoding="utf-8"), "v2\n")
                stored = jobs.load_job(jid, data_dir=data)
                self.assertEqual(stored["status"], "applied")
            finally:
                if wt_path is not None and wt_path.exists():
                    remove_worktree(repo, wt_path, data_dir=data)

    def test_guard_refresh_no_active_jobs_returns_zero(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            jobs.save_job(
                {
                    "job_id": "job_guard_done",
                    "status": "completed",
                    "backend": "opencode",
                    "pid": 111,
                    "conversation_id": "conv_guard",
                    "created_at": 1.0,
                },
                data_dir=data,
            )
            with mock.patch.dict(os.environ, {"AGY_TURNOUT_DATA_DIR": str(data)}, clear=False):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = ctl.main(["guard-refresh"])
            self.assertEqual(rc, 0)
            self.assertIn("SAFE_TO_REFRESH: 0 active jobs", buf.getvalue())

    def test_guard_refresh_active_job_returns_two_and_lists_job_id(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            jobs.save_job(
                {
                    "job_id": "job_guard_running",
                    "status": "running",
                    "backend": "opencode",
                    "pid": 4321,
                    "conversation_id": "conv_guard",
                    "created_at": 1.0,
                },
                data_dir=data,
            )
            env = {"AGY_TURNOUT_DATA_DIR": str(data), "AGY_CONVERSATION_ID": "other_conv"}
            with mock.patch.dict(os.environ, env, clear=False):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = ctl.main(["guard-refresh"])
                self.assertEqual(rc, 2)
                out = buf.getvalue()
                self.assertIn("job_guard_running", out)
                self.assertIn("opencode", out)
                self.assertIn("4321", out)
                self.assertIn("conv_guard", out)
                self.assertIn("RefreshMcpServers", out)

                buf_json = io.StringIO()
                with contextlib.redirect_stdout(buf_json):
                    rc_json = ctl.main(["guard-refresh", "--json"])
            self.assertEqual(rc_json, 2)
            payload = json.loads(buf_json.getvalue())
            self.assertFalse(payload["safe"])
            self.assertEqual(payload["active_count"], 1)
            self.assertEqual(payload["active_jobs"][0]["job_id"], "job_guard_running")

    def test_background_wait_grace_exit_completes_with_warning(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            work = Path(tmp) / "work"
            work.mkdir()

            script = (
                "import time\n"
                'print(\'{"type":"step_finish","part":{"reason":"stop"}}\', flush=True)\n'
                'print(\'{"type":"background_wait","jobs":[{"title":"bg"}]}\', flush=True)\n'
                "time.sleep(8)\n"
            )
            plan = adapters.CommandPlan(
                backend="opencode",
                backend_type="opencode",
                model="",
                argv=[sys.executable, "-c", script],
                resolved_command=sys.executable,
            )
            orig_monotonic = time.monotonic
            t0 = orig_monotonic()

            def accelerated_monotonic() -> float:
                return t0 + (orig_monotonic() - t0) * 2000.0

            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("AGY_TURNOUT_DEPTH", None)
                with mock.patch("server.jobs.time.monotonic", side_effect=accelerated_monotonic):
                    with mock.patch("server.jobs.build_command", return_value=plan):
                        with mock.patch(
                            "server.jobs.select_backend",
                            return_value=("opencode", {"env_passthrough": []}),
                        ):
                            res = jobs.start_job(
                                str(work),
                                "background wait grace exit",
                                mode="ro",
                                timeout_sec=0,
                                idle_timeout_sec=0,
                                wait_sec=5,
                                data_dir=data,
                            )
            self.assertEqual(res["status"], "completed")
            self.assertEqual(res.get("termination_reason"), "background_wait_grace_exit")
            warning = res.get("warning") or ""
            self.assertIn("后台残留", warning)
            self.assertIn("自动收口", warning)


if __name__ == "__main__":
    unittest.main()
