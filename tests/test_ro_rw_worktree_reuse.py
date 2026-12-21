import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from server import adapters, config, jobs, turnout_mcp
from server.config import TurnoutError
from server.worktree import remove_worktree


class TestRoRwWorktreeReuse(unittest.TestCase):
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

    def _init_git_repo(self, root: Path) -> None:
        root.mkdir(parents=True, exist_ok=True)

        def _git(*args: str) -> None:
            subprocess.run(
                ["git", *args],
                cwd=str(root),
                check=True,
                capture_output=True,
                shell=False,
            )

        _git("init")
        _git("config", "user.name", "Turnout Test")
        _git("config", "user.email", "turnout-test@example.com")
        _git("config", "core.autocrlf", "false")
        (root / "hello.txt").write_bytes(b"v1\n")
        _git("add", "hello.txt")
        _git("commit", "-m", "init hello")

    def _run_job(self, cwd: Path, data_dir: Path, prompt: str, **kwargs: object) -> dict:
        script = kwargs.pop("script", "print('ok')")
        fake_plan = adapters.CommandPlan(
            backend="dsh",
            backend_type="dsh",
            model="",
            argv=[sys.executable, "-c", str(script)],
            resolved_command=sys.executable,
        )
        kwargs.setdefault("wait_sec", 10)
        with mock.patch("server.jobs.build_command", return_value=fake_plan):
            with mock.patch("server.jobs.select_backend", return_value=("dsh", {"env_passthrough": []})):
                return jobs.start_job(str(cwd), prompt, data_dir=data_dir, **kwargs)

    def _save_extra_job(self, data_dir: Path, job: dict) -> None:
        jobs.save_job(job, data_dir)

    def test_ro_omitted_use_worktree_runs_in_target_cwd_without_worktree(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            repo = base / "repo"
            self._write_cfg(data)
            self._init_git_repo(repo)

            res = self._run_job(repo, data, "inspect default ro", mode="ro")
            self.assertEqual(res["status"], "completed")
            stored = jobs.load_job(res["job_id"], data_dir=data)
            self.assertIsNone(stored.get("worktree_path"))
            self.assertEqual(Path(str(stored["run_cwd"])).resolve(), repo.resolve())
            self.assertNotIn("reused_worktree_from", stored)
            wt_root = config.worktrees_dir(data)
            self.assertFalse(wt_root.exists() and any(wt_root.iterdir()))

    def test_ro_explicit_use_worktree_creates_and_retains_worktree(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            repo = base / "repo"
            self._write_cfg(data)
            self._init_git_repo(repo)

            res = self._run_job(
                repo, data, "inspect in worktree", mode="ro", use_worktree=True
            )
            self.assertEqual(res["status"], "completed")
            stored = jobs.load_job(res["job_id"], data_dir=data)
            wt_raw = stored.get("worktree_path")
            self.assertTrue(wt_raw)
            wt_path = Path(str(wt_raw))
            self.assertTrue(wt_path.exists())
            self.assertNotEqual(wt_path.resolve(), repo.resolve())
            self.assertEqual(Path(str(stored["run_cwd"])).resolve(), wt_path.resolve())
            self.assertEqual(Path(str(stored["repo_root"])).resolve(), repo.resolve())
            self.assertTrue(stored.get("base_commit"))

    def test_rw_reuses_ro_worktree_and_prior_discard_does_not_delete_it(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            repo = base / "repo"
            self._write_cfg(data)
            self._init_git_repo(repo)

            ro = self._run_job(
                repo,
                data,
                "explore",
                mode="ro",
                use_worktree=True,
                session_id="ses_ro_to_rw",
            )
            ro_stored = jobs.load_job(ro["job_id"], data_dir=data)
            wt_path = Path(str(ro_stored["worktree_path"]))
            self.assertTrue(wt_path.exists())

            rw = self._run_job(repo, data, "edit", mode="rw", session_id="ses_ro_to_rw")
            rw_stored = jobs.load_job(rw["job_id"], data_dir=data)
            self.assertEqual(Path(str(rw_stored["worktree_path"])).resolve(), wt_path.resolve())
            self.assertEqual(rw_stored["reused_worktree_from"], ro["job_id"])
            self.assertEqual(rw_stored["base_commit"], ro_stored["base_commit"])
            self.assertEqual(Path(str(rw_stored["run_cwd"])).resolve(), wt_path.resolve())

            ro_after_handoff = jobs.load_job(ro["job_id"], data_dir=data)
            self.assertEqual(ro_after_handoff["worktree_handed_off_to"], rw["job_id"])

            discarded = jobs.discard_job(ro["job_id"], data_dir=data)
            self.assertEqual(discarded["status"], "discarded")
            ro_after_discard = jobs.load_job(ro["job_id"], data_dir=data)
            self.assertIsNone(ro_after_discard.get("worktree_path"))
            self.assertTrue(wt_path.exists())
            rw_after_discard = jobs.load_job(rw["job_id"], data_dir=data)
            self.assertEqual(Path(str(rw_after_discard["worktree_path"])).resolve(), wt_path.resolve())

    def test_ro_ro_rw_three_turn_chain_reuses_same_worktree(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            repo = base / "repo"
            self._write_cfg(data)
            self._init_git_repo(repo)

            ro1 = self._run_job(
                repo,
                data,
                "explore one",
                mode="ro",
                use_worktree=True,
                session_id="ses_chain",
            )
            ro1_stored = jobs.load_job(ro1["job_id"], data_dir=data)
            wt_path = Path(str(ro1_stored["worktree_path"]))
            self.assertTrue(wt_path.exists())

            ro2 = self._run_job(repo, data, "explore two", mode="ro", session_id="ses_chain")
            ro2_stored = jobs.load_job(ro2["job_id"], data_dir=data)
            self.assertEqual(Path(str(ro2_stored["worktree_path"])).resolve(), wt_path.resolve())
            self.assertEqual(ro2_stored["reused_worktree_from"], ro1["job_id"])
            self.assertEqual(
                jobs.load_job(ro1["job_id"], data_dir=data)["worktree_handed_off_to"],
                ro2["job_id"],
            )

            rw = self._run_job(repo, data, "edit after chains", mode="rw", session_id="ses_chain")
            rw_stored = jobs.load_job(rw["job_id"], data_dir=data)
            self.assertEqual(Path(str(rw_stored["worktree_path"])).resolve(), wt_path.resolve())
            self.assertEqual(rw_stored["reused_worktree_from"], ro2["job_id"])
            self.assertEqual(
                jobs.load_job(ro2["job_id"], data_dir=data)["worktree_handed_off_to"],
                rw["job_id"],
            )
            self.assertEqual(
                jobs.load_job(ro1["job_id"], data_dir=data)["worktree_handed_off_to"],
                ro2["job_id"],
            )

    def test_reuse_while_prior_running_or_worktree_busy_raises_invalid_state(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            repo = base / "repo"
            self._write_cfg(data)
            self._init_git_repo(repo)

            wt_root = config.worktrees_dir(data)
            wt_root.mkdir(parents=True, exist_ok=True)
            running_wt = wt_root / "job_running_ro"
            running_wt.mkdir()
            now = time.time()
            self._save_extra_job(
                data,
                {
                    "job_id": "job_running_ro",
                    "status": "running",
                    "mode": "ro",
                    "backend": "dsh",
                    "session_id": "ses_running_prior",
                    "worktree_path": str(running_wt),
                    "repo_root": str(repo.resolve()),
                    "base_commit": "deadbeef",
                    "run_cwd": str(running_wt),
                    "created_at": now,
                    "log_path": str(config.logs_dir(data) / "job_running_ro.log"),
                },
            )
            with self.assertRaises(TurnoutError) as ctx_running:
                self._run_job(
                    repo, data, "edit while running", mode="rw", session_id="ses_running_prior"
                )
            self.assertEqual(ctx_running.exception.code, "INVALID_STATE")

            ro = self._run_job(
                repo,
                data,
                "explore",
                mode="ro",
                use_worktree=True,
                session_id="ses_busy_wt",
            )
            ro_stored = jobs.load_job(ro["job_id"], data_dir=data)
            wt_path = Path(str(ro_stored["worktree_path"]))
            self._save_extra_job(
                data,
                {
                    "job_id": "job_other_running",
                    "status": "running",
                    "mode": "rw",
                    "backend": "dsh",
                    "worktree_path": str(wt_path),
                    "repo_root": str(repo.resolve()),
                    "created_at": now + 1.0,
                    "log_path": str(config.logs_dir(data) / "job_other_running.log"),
                },
            )
            with self.assertRaises(TurnoutError) as ctx_busy:
                self._run_job(repo, data, "edit busy", mode="rw", session_id="ses_busy_wt")
            self.assertEqual(ctx_busy.exception.code, "INVALID_STATE")

    def test_non_worktree_ro_session_to_rw_fails_fast(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            repo = base / "repo"
            self._write_cfg(data)
            self._init_git_repo(repo)

            ro = self._run_job(repo, data, "plain ro", mode="ro", session_id="ses_plain_ro")
            ro_stored = jobs.load_job(ro["job_id"], data_dir=data)
            self.assertIsNone(ro_stored.get("worktree_path"))

            with self.assertRaises(TurnoutError) as ctx:
                self._run_job(repo, data, "edit", mode="rw", session_id="ses_plain_ro")
            self.assertEqual(ctx.exception.code, "INVALID_STATE")
            self.assertIn("无 Worktree", ctx.exception.message)

    def test_handed_off_or_deleted_worktree_session_to_rw_fails_fast(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            repo = base / "repo"
            self._write_cfg(data)
            self._init_git_repo(repo)

            ro_handed = self._run_job(
                repo,
                data,
                "explore handed",
                mode="ro",
                use_worktree=True,
                session_id="ses_handed_off",
            )
            handed_job = jobs.load_job(ro_handed["job_id"], data_dir=data)
            handed_job["worktree_handed_off_to"] = "job_other_owner"
            jobs.save_job(handed_job, data_dir=data)
            with self.assertRaises(TurnoutError) as ctx_handed:
                self._run_job(repo, data, "edit", mode="rw", session_id="ses_handed_off")
            self.assertEqual(ctx_handed.exception.code, "INVALID_STATE")

            ro_deleted = self._run_job(
                repo,
                data,
                "explore deleted",
                mode="ro",
                use_worktree=True,
                session_id="ses_deleted_wt",
            )
            deleted_job = jobs.load_job(ro_deleted["job_id"], data_dir=data)
            wt_path = Path(str(deleted_job["worktree_path"]))
            remove_worktree(repo, wt_path, data_dir=data)
            self.assertFalse(wt_path.exists())
            with self.assertRaises(TurnoutError) as ctx_deleted:
                self._run_job(repo, data, "edit", mode="rw", session_id="ses_deleted_wt")
            self.assertEqual(ctx_deleted.exception.code, "INVALID_STATE")

    def test_cleanup_expired_removes_stale_unpromoted_ro_worktrees_only(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            repo = base / "repo"
            self._write_cfg(data)
            self._init_git_repo(repo)

            wt_root = config.worktrees_dir(data)
            wt_root.mkdir(parents=True, exist_ok=True)
            stale_wt = wt_root / "job_ro_stale"
            fresh_wt = wt_root / "job_ro_fresh"
            handed_wt = wt_root / "job_ro_handed"
            for path in (stale_wt, fresh_wt, handed_wt):
                path.mkdir()
            old_ts = time.time() - 25 * 3600
            fresh_ts = time.time() - 3600
            base_job = {
                "status": "completed",
                "mode": "ro",
                "backend": "dsh",
                "changed_files": [],
                "repo_root": str(repo.resolve()),
                "log_path": str(config.logs_dir(data) / "job_placeholder.log"),
            }
            jobs.save_job(
                {
                    **base_job,
                    "job_id": "job_ro_stale",
                    "created_at": old_ts,
                    "finished_at": old_ts,
                    "worktree_path": str(stale_wt),
                },
                data_dir=data,
            )
            jobs.save_job(
                {
                    **base_job,
                    "job_id": "job_ro_fresh",
                    "created_at": fresh_ts,
                    "finished_at": fresh_ts,
                    "worktree_path": str(fresh_wt),
                },
                data_dir=data,
            )
            jobs.save_job(
                {
                    **base_job,
                    "job_id": "job_ro_handed",
                    "created_at": old_ts,
                    "finished_at": old_ts,
                    "worktree_path": str(handed_wt),
                    "worktree_handed_off_to": "job_ro_active_owner",
                },
                data_dir=data,
            )

            removed: list[Path] = []

            def _fake_remove(repo_root: Path, worktree_path: Path, data_dir=None) -> None:
                removed.append(Path(worktree_path).resolve())
                shutil.rmtree(worktree_path, ignore_errors=True)

            with mock.patch("server.jobs.remove_worktree", side_effect=_fake_remove):
                result = jobs.cleanup_expired(data_dir=data)

            self.assertEqual(result["removed_ro_worktrees"], 1)
            self.assertEqual(removed, [stale_wt.resolve()])
            self.assertFalse(stale_wt.exists())
            self.assertTrue(fresh_wt.exists())
            self.assertTrue(handed_wt.exists())
            stale_job = jobs.load_job("job_ro_stale", data_dir=data)
            self.assertIsNone(stale_job.get("worktree_path"))
            fresh_job = jobs.load_job("job_ro_fresh", data_dir=data)
            self.assertEqual(Path(str(fresh_job["worktree_path"])).resolve(), fresh_wt.resolve())
            handed_job = jobs.load_job("job_ro_handed", data_dir=data)
            self.assertEqual(Path(str(handed_job["worktree_path"])).resolve(), handed_wt.resolve())

    def test_mcp_turnout_run_defaults_use_worktree_by_mode(self) -> None:
        dummy = {
            "job_id": "job_mcp_default",
            "status": "completed",
            "backend": "dsh",
            "mode": "ro",
            "changed_files": [],
            "exit_code": 0,
            "duration_ms": 5,
            "auto_applied": False,
            "summary": "done",
        }
        with mock.patch("server.turnout_mcp.start_job", return_value=dummy) as mocked_start:
            resp_ro = turnout_mcp.handle_tool_call(
                "turnout_run", {"cwd": ".", "prompt": "x", "mode": "ro"}
            )
            self.assertFalse(resp_ro["isError"])
            self.assertIs(mocked_start.call_args.kwargs.get("use_worktree"), False)

            resp_rw = turnout_mcp.handle_tool_call(
                "turnout_run", {"cwd": ".", "prompt": "x", "mode": "rw"}
            )
            self.assertFalse(resp_rw["isError"])
            self.assertIs(mocked_start.call_args.kwargs.get("use_worktree"), True)

            resp_ro_explicit = turnout_mcp.handle_tool_call(
                "turnout_run",
                {"cwd": ".", "prompt": "x", "mode": "ro", "use_worktree": True},
            )
            self.assertFalse(resp_ro_explicit["isError"])
            self.assertIs(mocked_start.call_args.kwargs.get("use_worktree"), True)

            resp_rw_explicit = turnout_mcp.handle_tool_call(
                "turnout_run",
                {"cwd": ".", "prompt": "x", "mode": "rw", "use_worktree": False},
            )
            self.assertFalse(resp_rw_explicit["isError"])
            self.assertIs(mocked_start.call_args.kwargs.get("use_worktree"), False)

        with mock.patch("server.turnout_mcp.start_job") as mocked_bad:
            resp_bad = turnout_mcp.handle_tool_call(
                "turnout_run",
                {"cwd": ".", "prompt": "x", "mode": "rw", "use_worktree": "false"},
            )
            self.assertTrue(resp_bad["isError"])
            self.assertEqual(
                resp_bad["structuredContent"]["error"]["code"], "INVALID_ARGUMENT"
            )
            mocked_bad.assert_not_called()


if __name__ == "__main__":
    unittest.main()
