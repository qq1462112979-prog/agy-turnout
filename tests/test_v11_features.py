"""v1.1 backend feature tests.

Covers apply policy, per-tier/read-only routing, recursion depth guard and
injection, session continuation guards, compact MCP text output, and the new
turnoutctl parser entries.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Iterator
from unittest import mock

from server import adapters, config, ctl, jobs, turnout_mcp
from server.config import TurnoutError
from server.worktree import remove_worktree


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True, shell=False)


@contextlib.contextmanager
def _recursion_depth_unset() -> Iterator[None]:
    """Temporarily remove AGY_TURNOUT_DEPTH so nested test runs behave like a top-level host."""
    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("AGY_TURNOUT_DEPTH", None)
        yield


class TestV11Features(unittest.TestCase):
    def _init_git_repo(self, root: Path) -> None:
        root.mkdir(parents=True, exist_ok=True)
        _git(root, "init")
        _git(root, "config", "user.name", "Turnout Test")
        _git(root, "config", "user.email", "turnout-test@example.com")
        _git(root, "config", "core.autocrlf", "false")
        (root / "hello.txt").write_bytes(b"v1\n")
        _git(root, "add", "hello.txt")
        _git(root, "commit", "-m", "init hello")

    def _fake_plan(self, script: str) -> adapters.CommandPlan:
        return adapters.CommandPlan(
            backend="dsh",
            backend_type="dsh",
            model="",
            argv=[sys.executable, "-c", script],
            resolved_command=sys.executable,
        )

    def _write_auto_apply_config(self, data_dir: Path) -> None:
        cfg, _, _ = config.load_config(data_dir)
        cfg["apply_policy"] = "auto_apply"
        dsh = cfg["backends"]["dsh"]
        dsh["enabled"] = True
        dsh["command"] = sys.executable
        dsh["env_passthrough"] = []
        config.save_config(cfg, data_dir)

    def _cleanup_worktrees(self, repo: Path, data_dir: Path, known_wt: Path | None) -> None:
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

    def test_apply_policy_and_routing_config_validation(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()

            summary = config.list_summary(data_dir=data)
            self.assertEqual(summary["apply_policy"], "review")
            self.assertEqual(
                summary["routing"],
                {
                    "cheap": {"backend": "auto", "model": ""},
                    "strong": {"backend": "auto", "model": ""},
                    "ro": {"backend": "follow_cheap", "model": ""},
                },
            )

            modes = config.set_modes(apply_policy="auto_apply", data_dir=data)
            self.assertEqual(modes["apply_policy"], "auto_apply")
            cfg, exists, _ = config.load_config(data)
            self.assertTrue(exists)
            self.assertEqual(cfg["apply_policy"], "auto_apply")
            self.assertEqual(config.list_summary(data_dir=data)["apply_policy"], "auto_apply")

            with self.assertRaises(TurnoutError) as bad_policy:
                config.set_modes(apply_policy="yolo", data_dir=data)
            self.assertEqual(bad_policy.exception.code, "INVALID_ARGUMENT")
            self.assertEqual(config.load_config(data)[0]["apply_policy"], "auto_apply")

            saved = config.save_backend_settings(
                routing={"cheap": "dsh", "strong": "opencode", "ro": "dsh"},
                data_dir=data,
            )
            expected_routing = {
                "cheap": {"backend": "dsh", "model": ""},
                "strong": {"backend": "opencode", "model": ""},
                "ro": {"backend": "dsh", "model": ""},
            }
            self.assertEqual(saved["routing"], expected_routing)
            self.assertEqual(config.load_config(data)[0]["routing"], expected_routing)
            self.assertEqual(config.list_summary(data_dir=data)["routing"], expected_routing)

            with self.assertRaises(TurnoutError) as bad_slot:
                config.save_backend_settings(routing={"unknown": "dsh"}, data_dir=data)
            self.assertEqual(bad_slot.exception.code, "INVALID_ARGUMENT")

            with self.assertRaises(TurnoutError) as bad_backend:
                config.save_backend_settings(routing={"cheap": "nonexistent"}, data_dir=data)
            self.assertEqual(bad_backend.exception.code, "INVALID_ARGUMENT")

            self.assertEqual(config.load_config(data)[0]["routing"], expected_routing)

    def test_select_backend_routing_priority(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            cfg, _, _ = config.load_config(data)
            for name in ("opencode", "dsh"):
                cfg["backends"][name]["enabled"] = True
                cfg["backends"][name]["command"] = sys.executable
                cfg["backends"][name]["env_passthrough"] = []
            cfg["default_backend"] = "dsh"
            cfg["routing"] = {"cheap": "dsh", "strong": "opencode", "ro": "opencode"}
            config.save_config(cfg, data)
            cfg, _, _ = config.load_config(data)

            self.assertEqual(adapters.select_backend(cfg, requested="auto", tier="cheap", mode="rw")[0], "dsh")
            self.assertEqual(adapters.select_backend(cfg, requested="auto", tier="strong", mode="rw")[0], "opencode")
            self.assertEqual(adapters.select_backend(cfg, requested="auto", tier="cheap", mode="ro")[0], "opencode")

            cfg["routing"]["ro"] = "auto"
            self.assertEqual(adapters.select_backend(cfg, requested="auto", tier="strong", mode="ro")[0], "opencode")
            self.assertEqual(adapters.select_backend(cfg, requested="auto", tier="cheap", mode="ro")[0], "dsh")

            self.assertEqual(adapters.select_backend(cfg, requested="dsh", tier="strong", mode="rw")[0], "dsh")
            self.assertEqual(adapters.select_backend(cfg, requested="opencode", tier="cheap", mode="ro")[0], "opencode")

    def test_auto_apply_success_and_undo_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            data.mkdir()
            self._init_git_repo(repo)
            self._write_auto_apply_config(data)

            script = (
                "from pathlib import Path; "
                "Path('hello.txt').write_text('v2\\n', encoding='utf-8'); "
                "print('done')"
            )
            plan = self._fake_plan(script)
            wt_path: Path | None = None
            try:
                with _recursion_depth_unset():
                    with mock.patch("server.jobs.build_command", return_value=plan):
                        with mock.patch("server.jobs.select_backend", return_value=("dsh", {"env_passthrough": []})):
                            res = jobs.start_job(
                                str(repo),
                                "edit hello",
                                mode="rw",
                                use_worktree=True,
                                wait_sec=10,
                                data_dir=data,
                            )

                self.assertEqual(res["status"], "applied")
                self.assertIs(res["auto_applied"], True)
                self.assertIs(res["can_undo"], True)
                self.assertTrue(res["worktree_path"])
                wt_path = Path(res["worktree_path"])
                self.assertEqual((repo / "hello.txt").read_text(encoding="utf-8"), "v2\n")

                undo_res = jobs.undo_job(res["job_id"], data_dir=data)
                self.assertEqual(undo_res["status"], "reverted")
                self.assertEqual((repo / "hello.txt").read_text(encoding="utf-8"), "v1\n")
            finally:
                self._cleanup_worktrees(repo, data, wt_path)

    def test_auto_apply_conflict_falls_back_to_completed(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            data.mkdir()
            self._init_git_repo(repo)
            self._write_auto_apply_config(data)

            # Simulate a concurrent user edit in the main workspace while the subagent runs.
            script = (
                "from pathlib import Path; "
                f"Path({str(repo / 'hello.txt')!r}).write_bytes(b'local dirty\\n'); "
                "Path('hello.txt').write_text('subagent edit\\n', encoding='utf-8'); "
                "print('done')"
            )
            plan = self._fake_plan(script)
            wt_path: Path | None = None
            try:
                with _recursion_depth_unset():
                    with mock.patch("server.jobs.build_command", return_value=plan):
                        with mock.patch("server.jobs.select_backend", return_value=("dsh", {"env_passthrough": []})):
                            res = jobs.start_job(
                                str(repo),
                                "edit hello",
                                mode="rw",
                                use_worktree=True,
                                wait_sec=10,
                                data_dir=data,
                            )

                self.assertEqual(res["status"], "completed")
                self.assertIs(res["auto_applied"], False)
                self.assertIs(res["can_apply"], True)
                self.assertIn("APPLY_CONFLICT", res["warning"] or "")
                self.assertEqual((repo / "hello.txt").read_text(encoding="utf-8"), "local dirty\n")
                if res.get("worktree_path"):
                    wt_path = Path(res["worktree_path"])
            finally:
                self._cleanup_worktrees(repo, data, wt_path)

    def test_recursion_depth_env_and_guard(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            data.mkdir()
            work = base / "work"
            work.mkdir()

            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("AGY_TURNOUT_DEPTH", None)
                child_env = config.build_child_env({"env_passthrough": []}, data_dir=data)
            self.assertEqual(child_env["AGY_TURNOUT_DEPTH"], "1")

            with mock.patch.dict(os.environ, {"AGY_TURNOUT_DEPTH": "1"}, clear=False):
                with self.assertRaises(TurnoutError) as nested:
                    jobs.start_job(str(work), "nested delegation", mode="ro", wait_sec=0, data_dir=data)
            self.assertEqual(nested.exception.code, "RECURSION_LIMIT")

    def test_session_continuation_guards_and_compact_output(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            data.mkdir()
            repo = base / "repo"
            repo.mkdir()
            prior_wt = base / "prior_worktree"
            prior_wt.mkdir()
            prior_log = base / "logs" / "job_prior_rw.log"
            prior_log.parent.mkdir(parents=True, exist_ok=True)
            prior_log.write_text("", encoding="utf-8")

            jobs.save_job(
                {
                    "job_id": "job_prior_rw",
                    "status": "completed",
                    "session_id": "ses_abc123",
                    "backend": "dsh",
                    "mode": "rw",
                    "worktree_path": str(prior_wt),
                    "changed_files": ["a.py"],
                    "created_at": 1000.0,
                    "finished_at": 1001.0,
                    "log_path": str(prior_log),
                },
                data_dir=data,
            )

            with _recursion_depth_unset():
                with self.assertRaises(TurnoutError) as cross_backend:
                    jobs.start_job(
                        str(repo),
                        "continue with another backend",
                        backend="opencode",
                        mode="ro",
                        session_id="ses_abc123",
                        data_dir=data,
                    )
                self.assertEqual(cross_backend.exception.code, "INVALID_ARGUMENT")

                with self.assertRaises(TurnoutError) as unapplied_prior:
                    jobs.start_job(
                        str(repo),
                        "continue writing before prior apply",
                        backend="auto",
                        mode="rw",
                        use_worktree=True,
                        session_id="ses_abc123",
                        data_dir=data,
                    )
                self.assertEqual(unapplied_prior.exception.code, "INVALID_STATE")

            job_text = turnout_mcp._compact_job_text(
                {
                    "job_id": "job_1",
                    "status": "applied",
                    "backend": "dsh",
                    "mode": "rw",
                    "auto_applied": True,
                    "session_id": "ses_abc123",
                    "changed_files": ["a.py"],
                    "exit_code": 0,
                    "duration_ms": 120,
                }
            )
            self.assertIn("auto_applied=true", job_text)
            self.assertIn("session=ses_abc123", job_text)

            list_text = turnout_mcp._compact_list_text(
                {
                    "dispatch_mode": "auto",
                    "delegation_level": "aggressive",
                    "apply_policy": "auto_apply",
                    "view_mode": "monitor",
                    "default_backend": "dsh",
                    "routing": {"cheap": "dsh", "strong": "opencode", "ro": "auto"},
                    "backends": [],
                }
            )
            self.assertIn("apply=auto_apply", list_text)
            self.assertIn("routing: cheap=dsh strong=opencode", list_text)

    def test_ctl_apply_policy_and_set_routing(self) -> None:
        parser = ctl.build_parser()

        apply_args = parser.parse_args(["apply-policy", "auto_apply"])
        self.assertEqual(apply_args.command, "apply-policy")
        self.assertEqual(apply_args.value, "auto_apply")

        route_args = parser.parse_args(["config", "set-routing", "strong", "opencode"])
        self.assertEqual(route_args.command, "config")
        self.assertEqual(route_args.config_action, "set-routing")
        self.assertEqual(route_args.slot, "strong")
        self.assertEqual(route_args.backend, "opencode")


if __name__ == "__main__":
    unittest.main()
