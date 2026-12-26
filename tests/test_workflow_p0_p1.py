"""Targeted tests for P0/P1 workflow features.

Covers:
- P0-1: applied diff cache + 1h applied-worktree TTL cleanup
- P0-2: single-shot same-worktree verify auto-fix
- P1-1: parallel rw `files` overlap precheck
- P1-2: health-aware routing and degraded state visibility in hooks
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Iterator
from unittest import mock

from server import acceptance, adapters, backend_health, config, hook_runner, job_actions, jobs
from server.config import TurnoutError, snapshots_dir
from server.worktree import remove_worktree


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        check=True,
        capture_output=True,
        shell=False,
    )


def _init_repo(root: Path, files: dict[str, bytes]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init")
    _git(root, "config", "user.name", "Turnout Test")
    _git(root, "config", "user.email", "turnout-test@example.com")
    _git(root, "config", "core.autocrlf", "false")
    for rel, data in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    _git(root, "add", ".")
    _git(root, "commit", "-m", "init")


@contextlib.contextmanager
def _recursion_depth_unset() -> Iterator[None]:
    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("AGY_TURNOUT_DEPTH", None)
        yield


def _fake_plan(script: str) -> adapters.CommandPlan:
    return adapters.CommandPlan(
        backend="dsh",
        backend_type="dsh",
        model="",
        argv=[sys.executable, "-c", script],
        resolved_command=sys.executable,
    )


def _write_config(data_dir: Path, *, apply_policy: str = "auto") -> None:
    cfg, _, _ = config.load_config(data_dir)
    cfg["apply_policy"] = apply_policy
    dsh = cfg["backends"]["dsh"]
    dsh["enabled"] = True
    dsh["command"] = sys.executable
    dsh["env_passthrough"] = []
    config.save_config(cfg, data_dir)


def _cleanup_worktrees(repo: Path, data_dir: Path, known_wt: Path | None = None) -> None:
    candidates: list[Path] = []
    if known_wt is not None:
        candidates.append(known_wt)
    wt_root = config.worktrees_dir(data_dir)
    if wt_root.exists():
        for child in wt_root.iterdir():
            if child.is_dir() and child not in candidates:
                candidates.append(child)
    for wt in candidates:
        if wt.exists():
            remove_worktree(repo, wt, data_dir=data_dir)


def _run_job(
    repo: Path,
    data_dir: Path,
    script: str,
    *,
    mode: str = "rw",
    files: list[str] | None = None,
    verify: str | None = None,
    **kwargs,
) -> dict:
    plan = _fake_plan(script)
    use_worktree = mode == "rw"
    with _recursion_depth_unset():
        with mock.patch("server.jobs.build_command", return_value=plan):
            with mock.patch(
                "server.jobs.select_backend",
                return_value=("dsh", {"env_passthrough": []}),
            ):
                with mock.patch(
                    "server.jobs.schedule_background_cleanup", return_value=False
                ):
                    return jobs.start_job(
                        str(repo),
                        "edit files",
                        mode=mode,
                        use_worktree=use_worktree,
                        files=files,
                        verify=verify,
                        wait_sec=15,
                        data_dir=data_dir,
                        **kwargs,
                    )


class TestP0AppliedDiffCacheAndTTL(unittest.TestCase):
    def test_applied_diff_cache_survives_expired_worktree_cleanup_and_undo(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            data.mkdir()
            _init_repo(repo, {"hello.txt": b"v1\n"})
            _write_config(data, apply_policy="review")
            wt_path: Path | None = None
            try:
                script = (
                    "from pathlib import Path\n"
                    "Path('hello.txt').write_text('v2\\n', encoding='utf-8')\n"
                    "print('done')\n"
                )
                res = _run_job(repo, data, script, files=["hello.txt"])
                job_id = res["job_id"]
                self.assertEqual(res["status"], "completed", res.get("error"))
                wt_path = Path(str(res["worktree_path"]))

                with mock.patch(
                    "server.job_actions.schedule_background_cleanup", return_value=False
                ):
                    applied = job_actions.apply_job(job_id, data_dir=data)
                self.assertEqual(applied["status"], "applied")
                self.assertEqual(
                    (repo / "hello.txt").read_text(encoding="utf-8"), "v2\n"
                )

                snap_dir = snapshots_dir(data) / job_id
                manifest_path = snap_dir / "manifest.json"
                diff_cache_path = snap_dir / "applied_diff.json"
                self.assertTrue(manifest_path.is_file())
                self.assertTrue(diff_cache_path.is_file())

                stored = jobs.load_job(job_id, data_dir=data)
                stored["applied_at"] = time.time() - 7200
                jobs.save_job(stored, data_dir=data)

                cleanup = jobs.cleanup_expired(data_dir=data)
                self.assertEqual(cleanup["removed_applied_worktrees"], 1)
                self.assertFalse(wt_path.exists())
                self.assertTrue(manifest_path.is_file())
                self.assertTrue(diff_cache_path.is_file())
                cleanup_job = jobs.load_job(job_id, data_dir=data)
                self.assertIsNone(cleanup_job.get("worktree_path"))

                diff = job_actions.diff_job(job_id, data_dir=data)
                self.assertIs(diff.get("from_snapshot_cache"), True)
                self.assertIn("v2", str(diff.get("diff") or ""))

                undone = job_actions.undo_job(job_id, data_dir=data)
                self.assertEqual(undone["status"], "reverted")
                self.assertEqual((repo / "hello.txt").read_bytes(), b"v1\n")
            finally:
                _cleanup_worktrees(repo, data, wt_path)

    def test_fresh_applied_worktree_is_not_removed_by_cleanup(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            data.mkdir()
            _init_repo(repo, {"hello.txt": b"v1\n"})
            _write_config(data, apply_policy="review")
            wt_path: Path | None = None
            try:
                script = (
                    "from pathlib import Path\n"
                    "Path('hello.txt').write_text('v2\\n', encoding='utf-8')\n"
                    "print('done')\n"
                )
                res = _run_job(repo, data, script, files=["hello.txt"])
                job_id = res["job_id"]
                self.assertEqual(res["status"], "completed", res.get("error"))
                wt_path = Path(str(res["worktree_path"]))

                with mock.patch(
                    "server.job_actions.schedule_background_cleanup", return_value=False
                ):
                    applied = job_actions.apply_job(job_id, data_dir=data)
                self.assertEqual(applied["status"], "applied")

                stored = jobs.load_job(job_id, data_dir=data)
                stored["applied_at"] = time.time() - 60
                jobs.save_job(stored, data_dir=data)

                cleanup = jobs.cleanup_expired(data_dir=data)
                self.assertEqual(cleanup["removed_applied_worktrees"], 0)
                self.assertTrue(wt_path.exists())
                still = jobs.load_job(job_id, data_dir=data)
                self.assertEqual(
                    Path(str(still["worktree_path"])).resolve(), wt_path.resolve()
                )
            finally:
                _cleanup_worktrees(repo, data, wt_path)


class TestP0VerifyAutoFix(unittest.TestCase):
    def _setup_repo(self, tmp: str, apply_policy: str = "auto") -> tuple[Path, Path]:
        base = Path(tmp)
        repo = base / "repo"
        data = base / "data"
        data.mkdir()
        _init_repo(
            repo,
            {
                "hello.txt": b"v1\n",
                "verify_check.py": (
                    b"import pathlib, sys\n"
                    b"text = pathlib.Path('hello.txt').read_text(encoding='utf-8').strip()\n"
                    b"sys.exit(0 if text == 'ok' else 1)\n"
                ),
            },
        )
        _write_config(data, apply_policy=apply_policy)
        return repo, data

    def _verify_cmd(self) -> str:
        return subprocess.list2cmdline([sys.executable, "verify_check.py"])

    def _parsed(self) -> dict:
        return {"summary": "done", "session_id": "ses_autofix_1", "usage": None}

    def test_case_a_recovered_in_same_worktree_with_session_id(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            repo, data = self._setup_repo(tmp)
            calls: list[dict] = []
            verify_calls: list[str] = []

            def build_side_effect(*args, **kwargs):
                calls.append(dict(kwargs))
                job_id_arg = str(kwargs.get("job_id") or "")
                if job_id_arg.endswith("_fix1"):
                    script = (
                        "from pathlib import Path\n"
                        "Path('hello.txt').write_bytes(b'ok\\n')\n"
                        "print('fixed')\n"
                    )
                else:
                    script = (
                        "from pathlib import Path\n"
                        "Path('hello.txt').write_bytes(b'broken\\n')\n"
                        "print('done')\n"
                    )
                return _fake_plan(script)

            def verify_wrapper(*args, **kwargs):
                verify_calls.append(str(args[1] if len(args) > 1 else kwargs.get("command")))
                return acceptance.run_verify_command(*args, **kwargs)

            wt_path: Path | None = None
            try:
                with _recursion_depth_unset():
                    with mock.patch(
                        "server.jobs.build_command", side_effect=build_side_effect
                    ):
                        with mock.patch(
                            "server.jobs.select_backend",
                            return_value=("dsh", {"env_passthrough": []}),
                        ):
                            with mock.patch(
                                "server.jobs.parse_ndjson_summary",
                                side_effect=lambda *a, **k: self._parsed(),
                            ):
                                with mock.patch(
                                    "server.job_monitor.run_verify_command",
                                    side_effect=verify_wrapper,
                                ):
                                    with mock.patch(
                                        "server.jobs.schedule_background_cleanup",
                                        return_value=False,
                                    ):
                                        res = jobs.start_job(
                                            str(repo),
                                            "edit files",
                                            mode="rw",
                                            use_worktree=True,
                                            files=["hello.txt"],
                                            verify=self._verify_cmd(),
                                            wait_sec=15,
                                            data_dir=data,
                                        )
                if res.get("worktree_path"):
                    wt_path = Path(str(res["worktree_path"]))
                self.assertEqual(res["status"], "applied", res.get("error"))
                self.assertIs(res["auto_applied"], True)
                self.assertIs(res["verify_result"]["passed"], True)
                self.assertEqual(len(verify_calls), 2)
                self.assertEqual(len(calls), 2)
                self.assertIsNone(calls[0].get("session_id"))
                self.assertEqual(calls[1].get("session_id"), "ses_autofix_1")
                self.assertTrue(str(calls[1].get("job_id") or "").endswith("_fix1"))

                stored = jobs.load_job(res["job_id"], data_dir=data)
                auto_fix = stored.get("verify_auto_fix") or {}
                self.assertIs(auto_fix.get("attempted"), True)
                self.assertIs(auto_fix.get("recovered"), True)
                self.assertEqual((repo / "hello.txt").read_bytes(), b"ok\n")
            finally:
                _cleanup_worktrees(repo, data, wt_path)

    def test_case_b_still_failing_is_capped_at_one_fix(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            repo, data = self._setup_repo(tmp)
            calls: list[dict] = []
            verify_calls: list[str] = []

            def build_side_effect(*args, **kwargs):
                calls.append(dict(kwargs))
                job_id_arg = str(kwargs.get("job_id") or "")
                if job_id_arg.endswith("_fix1"):
                    script = (
                        "from pathlib import Path\n"
                        "Path('hello.txt').write_bytes(b'still_broken\\n')\n"
                        "print('fixed')\n"
                    )
                else:
                    script = (
                        "from pathlib import Path\n"
                        "Path('hello.txt').write_bytes(b'broken\\n')\n"
                        "print('done')\n"
                    )
                return _fake_plan(script)

            def verify_wrapper(*args, **kwargs):
                verify_calls.append(str(args[1] if len(args) > 1 else kwargs.get("command")))
                return acceptance.run_verify_command(*args, **kwargs)

            wt_path: Path | None = None
            try:
                with _recursion_depth_unset():
                    with mock.patch(
                        "server.jobs.build_command", side_effect=build_side_effect
                    ):
                        with mock.patch(
                            "server.jobs.select_backend",
                            return_value=("dsh", {"env_passthrough": []}),
                        ):
                            with mock.patch(
                                "server.jobs.parse_ndjson_summary",
                                side_effect=lambda *a, **k: self._parsed(),
                            ):
                                with mock.patch(
                                    "server.job_monitor.run_verify_command",
                                    side_effect=verify_wrapper,
                                ):
                                    with mock.patch(
                                        "server.jobs.schedule_background_cleanup",
                                        return_value=False,
                                    ):
                                        res = jobs.start_job(
                                            str(repo),
                                            "edit files",
                                            mode="rw",
                                            use_worktree=True,
                                            files=["hello.txt"],
                                            verify=self._verify_cmd(),
                                            wait_sec=15,
                                            data_dir=data,
                                        )
                if res.get("worktree_path"):
                    wt_path = Path(str(res["worktree_path"]))
                self.assertEqual(res["status"], "completed", res.get("error"))
                self.assertIs(res["auto_applied"], False)
                self.assertEqual(len(verify_calls), 2)
                self.assertEqual(len(calls), 2)
                self.assertEqual(calls[1].get("session_id"), "ses_autofix_1")

                stored = jobs.load_job(res["job_id"], data_dir=data)
                auto_fix = stored.get("verify_auto_fix") or {}
                self.assertIs(auto_fix.get("attempted"), True)
                self.assertIs(auto_fix.get("recovered"), False)
                warning = res.get("warning") or ""
                self.assertIn("已尝试 1 次同 Worktree 自动修复仍未通过", warning)
            finally:
                _cleanup_worktrees(repo, data, wt_path)

    def test_case_c_out_of_scope_skips_auto_fix(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            repo, data = self._setup_repo(tmp)
            calls: list[dict] = []

            def build_side_effect(*args, **kwargs):
                calls.append(dict(kwargs))
                script = (
                    "from pathlib import Path\n"
                    "Path('hello.txt').write_bytes(b'broken\\n')\n"
                    "Path('extra.txt').write_bytes(b'extra\\n')\n"
                    "print('done')\n"
                )
                return _fake_plan(script)

            wt_path: Path | None = None
            try:
                with _recursion_depth_unset():
                    with mock.patch(
                        "server.jobs.build_command", side_effect=build_side_effect
                    ):
                        with mock.patch(
                            "server.jobs.select_backend",
                            return_value=("dsh", {"env_passthrough": []}),
                        ):
                            with mock.patch(
                                "server.jobs.parse_ndjson_summary",
                                side_effect=lambda *a, **k: self._parsed(),
                            ):
                                with mock.patch(
                                    "server.jobs.schedule_background_cleanup",
                                    return_value=False,
                                ):
                                    res = jobs.start_job(
                                        str(repo),
                                        "edit files",
                                        mode="rw",
                                        use_worktree=True,
                                        files=["hello.txt"],
                                        verify=self._verify_cmd(),
                                        wait_sec=15,
                                        data_dir=data,
                                    )
                if res.get("worktree_path"):
                    wt_path = Path(str(res["worktree_path"]))
                self.assertEqual(res["status"], "completed", res.get("error"))
                self.assertEqual(len(calls), 1)
                self.assertIn("extra.txt", res.get("out_of_scope_files") or [])
                stored = jobs.load_job(res["job_id"], data_dir=data)
                self.assertIsNone(stored.get("verify_auto_fix"))
            finally:
                _cleanup_worktrees(repo, data, wt_path)

    def test_case_d_verify_command_error_skips_auto_fix_and_exposes_field(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            repo, data = self._setup_repo(tmp)
            calls: list[dict] = []

            def build_side_effect(*args, **kwargs):
                calls.append(dict(kwargs))
                script = (
                    "from pathlib import Path\n"
                    "Path('hello.txt').write_bytes(b'ok\\n')\n"
                    "print('done')\n"
                )
                return _fake_plan(script)

            wt_path: Path | None = None
            try:
                with _recursion_depth_unset():
                    with mock.patch(
                        "server.jobs.build_command", side_effect=build_side_effect
                    ):
                        with mock.patch(
                            "server.jobs.select_backend",
                            return_value=("dsh", {"env_passthrough": []}),
                        ):
                            with mock.patch(
                                "server.jobs.parse_ndjson_summary",
                                side_effect=lambda *a, **k: self._parsed(),
                            ):
                                with mock.patch(
                                    "server.jobs.schedule_background_cleanup",
                                    return_value=False,
                                ):
                                    res = jobs.start_job(
                                        str(repo),
                                        "edit hello",
                                        mode="rw",
                                        use_worktree=True,
                                        files=["hello.txt"],
                                        verify="__turnout_no_such_verify_cmd_xyz__",
                                        wait_sec=15,
                                        data_dir=data,
                                    )
                if res.get("worktree_path"):
                    wt_path = Path(str(res["worktree_path"]))
                self.assertEqual(res["status"], "completed", res.get("error"))
                self.assertFalse(res.get("auto_applied"))
                self.assertEqual(len(calls), 1)
                auto_fix = res.get("verify_auto_fix")
                self.assertIsInstance(auto_fix, dict)
                self.assertFalse(auto_fix.get("attempted"))
                self.assertEqual(auto_fix.get("skipped_reason"), "verify_command_error")
                self.assertIn("跳过自动修复", str(res.get("warning") or ""))
            finally:
                _cleanup_worktrees(repo, data, wt_path)


class TestP1RwFileOverlapPrecheck(unittest.TestCase):
    def _save_active_job(self, data: Path, repo: Path) -> None:
        jobs.save_job(
            {
                "job_id": "job_active_rw_scope",
                "status": "running",
                "mode": "rw",
                "repo_root": str(repo.resolve()),
                "prompt_files": ["src/utils/a.py", "src/core"],
                "created_at": time.time(),
            },
            data,
        )

    def _call_start(self, repo: Path, data: Path, **kwargs) -> dict:
        with _recursion_depth_unset():
            return jobs.start_job(
                str(repo),
                "do work",
                wait_sec=0,
                data_dir=data,
                **kwargs,
            )

    def test_exact_and_directory_prefix_overlaps_raise(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            data.mkdir()
            _init_repo(repo, {"README.md": b"init\n"})
            self._save_active_job(data, repo)

            with self.assertRaises(TurnoutError) as exact:
                self._call_start(
                    repo, data, mode="rw", files=["./src\\utils\\a.py"]
                )
            self.assertEqual(exact.exception.code, "FILE_CONFLICT_WITH_ACTIVE_JOB")
            conflict_ids = [
                c.get("job_id")
                for c in (exact.exception.details.get("conflicts") or [])
            ]
            self.assertIn("job_active_rw_scope", conflict_ids)

            with self.assertRaises(TurnoutError) as prefix:
                self._call_start(repo, data, mode="rw", files=["src/core/sub.py"])
            self.assertEqual(prefix.exception.code, "FILE_CONFLICT_WITH_ACTIVE_JOB")
            conflict_ids = [
                c.get("job_id")
                for c in (prefix.exception.details.get("conflicts") or [])
            ]
            self.assertIn("job_active_rw_scope", conflict_ids)

    def test_disjoint_rw_and_ro_bypass_precheck(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            data.mkdir()
            _init_repo(repo, {"README.md": b"init\n"})
            self._save_active_job(data, repo)

            launched: list[str] = []

            def fake_launch(job_id, launch_spec, cfg, ddir, reuse_info=None):
                launched.append(str(launch_spec.get("mode")))
                job = {
                    "job_id": job_id,
                    "status": "completed",
                    "mode": launch_spec.get("mode"),
                    "backend": "dsh",
                    "changed_files": [],
                    "summary": "ok",
                    "log_path": str(ddir / "logs" / f"{job_id}.log"),
                }
                jobs.save_job(job, ddir)
                thread = mock.Mock()
                thread.join = mock.Mock()
                return job, thread

            with mock.patch(
                "server.jobs._launch_job_process", side_effect=fake_launch
            ):
                rw_res = self._call_start(
                    repo, data, mode="rw", files=["src/other.py"]
                )
                ro_res = self._call_start(
                    repo, data, mode="ro", files=["src/utils/a.py"]
                )

            self.assertEqual(rw_res.get("status"), "completed")
            self.assertEqual(ro_res.get("status"), "completed")
            self.assertEqual(launched, ["rw", "ro"])


class TestP1HealthAwareRoutingAndHooks(unittest.TestCase):
    def _cfg(self, data_dir: Path) -> dict:
        cfg, _, _ = config.load_config(data_dir)
        for name in ("opencode", "dsh"):
            cfg["backends"][name]["enabled"] = True
            cfg["backends"][name]["command"] = sys.executable
            cfg["backends"][name]["env_passthrough"] = []
        cfg["routing"] = {
            "cheap": {"backend": "opencode", "model": ""},
            "strong": {"backend": "dsh", "model": ""},
            "ro": {"backend": "follow_cheap", "model": ""},
        }
        return cfg

    def test_resolve_route_skips_degraded_and_explicit_bypasses(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            cfg = self._cfg(data)

            degraded = {"opencode": {"reason": "rate_limit", "remaining_sec": 120}}
            bname, _bcfg, _model, warn = adapters.resolve_route(
                cfg, requested="auto", tier="cheap", mode="rw", degraded=degraded
            )
            self.assertEqual(bname, "dsh")
            self.assertTrue(warn)
            self.assertIn("opencode", warn or "")

            all_degraded = {
                "opencode": {"reason": "rate_limit", "remaining_sec": 120},
                "dsh": {"reason": "auth_error", "remaining_sec": 120},
            }
            with self.assertRaises(TurnoutError) as ctx:
                adapters.resolve_route(
                    cfg, requested="auto", tier="cheap", mode="rw", degraded=all_degraded
                )
            self.assertEqual(ctx.exception.code, "SUBAGENT_LIMIT_REACHED")

            explicit, _bcfg, _model, explicit_warn = adapters.resolve_route(
                cfg,
                requested="opencode",
                tier="cheap",
                mode="rw",
                degraded=degraded,
            )
            self.assertEqual(explicit, "opencode")
            self.assertIsNone(explicit_warn)

    def test_pre_invocation_degraded_visibility_and_recovery(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            ddir = Path(tmp) / "data"
            ddir.mkdir()
            cfg = self._cfg(ddir)
            cfg["backends"]["dsh"]["enabled"] = False
            config.save_config(cfg, ddir)

            backend_health.record_backend_failure(
                "opencode", "rate_limit", data_dir=ddir
            )
            payload = {
                "conversationId": "conv-degraded-vis",
                "invocationNum": 0,
                "lastUserInput": "do it",
            }

            first = hook_runner.handle_pre_invocation(payload, ddir)
            self.assertIn("injectSteps", first)
            msg = first["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("degraded=opencode(rate_limit)", msg)
            self.assertIn("ready=none", msg)
            self.assertNotIn("ready=opencode", msg)

            self.assertEqual(hook_runner.handle_pre_invocation(payload, ddir), {})

            backend_health.record_backend_success("opencode", data_dir=ddir)
            recovered = hook_runner.handle_pre_invocation(payload, ddir)
            self.assertIn("injectSteps", recovered)
            msg2 = recovered["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("ready=opencode", msg2)
            self.assertNotIn("degraded=", msg2)

            self.assertEqual(hook_runner.handle_pre_invocation(payload, ddir), {})


if __name__ == "__main__":
    unittest.main()
