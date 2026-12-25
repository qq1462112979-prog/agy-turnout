"""v1.2 unified task routing, dual-clock activity watchdog, and salvage tests."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Iterator
from unittest import mock

from server import adapters, config, ctl, jobs, turnout_mcp
from server.adapters.dsh import DshAdapter
from server.config import TurnoutError
from server.worktree import remove_worktree


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True, shell=False)


@contextlib.contextmanager
def _recursion_depth_unset() -> Iterator[None]:
    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("AGY_TURNOUT_DEPTH", None)
        yield


class TestV12RoutingAndWatchdog(unittest.TestCase):
    def _init_git_repo(self, root: Path) -> None:
        root.mkdir(parents=True, exist_ok=True)
        _git(root, "init")
        _git(root, "config", "user.name", "Turnout Test")
        _git(root, "config", "user.email", "turnout-test@example.com")
        _git(root, "config", "core.autocrlf", "false")
        (root / "hello.txt").write_bytes(b"v1\n")
        _git(root, "add", "hello.txt")
        _git(root, "commit", "-m", "init hello")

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

    def test_structured_routing_and_legacy_migration(self) -> None:
        self.assertEqual(
            config.DEFAULT_CONFIG["routing"],
            {
                "cheap": {"backend": "auto", "model": ""},
                "strong": {"backend": "auto", "model": ""},
                "ro": {"backend": "follow_cheap", "model": ""},
            },
        )
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            # Write legacy v1.1 flat-string config.json
            legacy = {
                "version": 1,
                "routing": {"cheap": "dsh", "strong": "opencode", "ro": "auto"},
                "backends": {
                    "dsh": {"models": {"cheap": "m-cheap", "strong": "m-strong"}},
                },
            }
            config.config_path(data).write_text(json.dumps(legacy), encoding="utf-8")

            loaded, exists, _ = config.load_config(data)
            self.assertTrue(exists)
            self.assertEqual(
                loaded["routing"],
                {
                    "cheap": {"backend": "dsh", "model": ""},
                    "strong": {"backend": "opencode", "model": ""},
                    "ro": {"backend": "auto", "model": ""},
                },
            )

            saved = config.save_backend_settings(
                routing={
                    "cheap": {"backend": "opencode", "model": "opencode/flash"},
                    "ro": {"backend": "follow_cheap", "model": "should-be-cleared"},
                },
                data_dir=data,
            )
            self.assertEqual(saved["routing"]["cheap"], {"backend": "opencode", "model": "opencode/flash"})
            self.assertEqual(saved["routing"]["ro"], {"backend": "follow_cheap", "model": ""})

            with self.assertRaises(TurnoutError) as bad_follow:
                config.save_backend_settings(
                    routing={"cheap": {"backend": "follow_cheap", "model": ""}},
                    data_dir=data,
                )
            self.assertEqual(bad_follow.exception.code, "INVALID_ARGUMENT")

            saved_b = config.save_backend_settings(
                backend="dsh",
                default_model="deepseek-v4-pro",
                data_dir=data,
            )
            dsh_info = next(b for b in saved_b["backends"] if b["name"] == "dsh")
            self.assertEqual(dsh_info["default_model"], "deepseek-v4-pro")

    def test_resolve_route_models_follow_cheap_and_fallback_warning(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            cfg, _, _ = config.load_config(data)
            for name in ("opencode", "dsh"):
                cfg["backends"][name]["enabled"] = True
                cfg["backends"][name]["command"] = sys.executable
                cfg["backends"][name]["env_passthrough"] = []
            cfg["routing"] = {
                "cheap": {"backend": "opencode", "model": "opencode/flash"},
                "strong": {"backend": "dsh", "model": "deepseek-v4-pro"},
                "ro": {"backend": "follow_cheap", "model": ""},
            }

            b, _, m, w = adapters.resolve_route(cfg, requested="auto", tier="cheap", mode="rw")
            self.assertEqual((b, m, w), ("opencode", "opencode/flash", None))

            b, _, m, w = adapters.resolve_route(cfg, requested="auto", tier="strong", mode="rw")
            self.assertEqual((b, m, w), ("dsh", "deepseek-v4-pro", None))

            # ro follows cheap even when tier='strong'
            b, _, m, w = adapters.resolve_route(cfg, requested="auto", tier="strong", mode="ro")
            self.assertEqual((b, m, w), ("opencode", "opencode/flash", None))

            # Disable opencode -> degrade to dsh with fallback model + clear Chinese warning
            cfg["backends"]["opencode"]["enabled"] = False
            cfg["backends"]["dsh"]["default_model"] = "deepseek-fallback"
            b, _, m, w = adapters.resolve_route(cfg, requested="auto", tier="cheap", mode="rw")
            self.assertEqual(b, "dsh")
            self.assertEqual(m, "deepseek-fallback")
            self.assertIsNotNone(w)
            self.assertIn("opencode", w or "")
            self.assertIn("dsh", w or "")

    def test_dsh_default_config_has_no_hardcoded_models(self) -> None:
        dsh_cfg = DshAdapter().default_config()
        self.assertEqual(dsh_cfg["models"], {"cheap": "", "strong": ""})
        self.assertEqual(dsh_cfg["default_model"], "")

    def test_limits_validation_and_default_timeout_honored(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            work = Path(tmp) / "work"
            work.mkdir()

            saved = config.save_backend_settings(
                limits={"idle_timeout_sec": 60, "default_timeout_sec": 420, "max_steps": 30},
                data_dir=data,
            )
            self.assertEqual(
                saved["limits"],
                {
                    "idle_timeout_sec": 60,
                    "default_timeout_sec": 420,
                    "max_steps": 30,
                    "max_concurrent_jobs": 3,
                    "headless_preamble": True,
                    "worktree_base": "workspace",
                },
            )
            self.assertEqual(
                config.list_summary(data_dir=data)["limits"],
                {
                    "idle_timeout_sec": 60,
                    "default_timeout_sec": 420,
                    "max_steps": 30,
                    "max_concurrent_jobs": 3,
                    "headless_preamble": True,
                    "worktree_base": "workspace",
                },
            )

            for bad, expected_code in (
                ({"idle_timeout_sec": 5}, "INVALID_ARGUMENT"),
                ({"default_timeout_sec": 10}, "CONFIG_INVALID"),
                ({"unknown_limit": 1}, "INVALID_ARGUMENT"),
            ):
                with self.assertRaises(TurnoutError) as exc:
                    config.save_backend_settings(limits=bad, data_dir=data)
                self.assertEqual(exc.exception.code, expected_code)

            # Verify turnout_mcp.handle_tool_call("turnout_run") passes timeout_sec=None when omitted
            with mock.patch("server.turnout_mcp.start_job", return_value={
                "job_id": "job_test_1",
                "status": "completed",
                "backend": "dsh",
                "mode": "ro",
                "changed_files": [],
                "exit_code": 0,
                "duration_ms": 10,
            }) as mocked_start:
                turnout_mcp.handle_tool_call("turnout_run", {"cwd": str(work), "prompt": "hi"})
                self.assertIsNone(mocked_start.call_args.kwargs["timeout_sec"])

            # Verify start_job(..., timeout_sec=None) honors limits.default_timeout_sec=420
            cfg, _, _ = config.load_config(data)
            cfg["backends"]["dsh"]["enabled"] = True
            cfg["backends"]["dsh"]["command"] = sys.executable
            cfg["backends"]["dsh"]["env_passthrough"] = []
            config.save_config(cfg, data)

            plan = adapters.CommandPlan(
                backend="dsh",
                backend_type="dsh",
                model="",
                argv=[sys.executable, "-c", "print('ok')"],
                resolved_command=sys.executable,
            )
            with _recursion_depth_unset():
                with mock.patch("server.jobs.build_command", return_value=plan):
                    with mock.patch("server.jobs.select_backend", return_value=("dsh", {"env_passthrough": []})):
                        res = jobs.start_job(
                            str(work),
                            "hello",
                            mode="ro",
                            timeout_sec=None,
                            wait_sec=5,
                            data_dir=data,
                        )
            stored = jobs.load_job(res["job_id"], data_dir=data)
            self.assertEqual(stored["timeout_sec"], 420)
            self.assertEqual(stored["idle_timeout_sec"], 60)

            # User-owned timeout policy: 0 (unlimited hard duration) and 30..3600 are valid.
            for good in (0, 3600):
                saved_timeout = config.save_backend_settings(
                    limits={"default_timeout_sec": good}, data_dir=data
                )
                self.assertEqual(saved_timeout["limits"]["default_timeout_sec"], good)
                loaded_timeout, _, _ = config.load_config(data)
                self.assertEqual(loaded_timeout["limits"]["default_timeout_sec"], good)
                self.assertEqual(
                    config.list_summary(data_dir=data)["limits"]["default_timeout_sec"], good
                )
            for bad_timeout in (-1, 29, 3601):
                with self.assertRaises(TurnoutError) as exc_timeout:
                    config.save_backend_settings(
                        limits={"default_timeout_sec": bad_timeout}, data_dir=data
                    )
                self.assertEqual(exc_timeout.exception.code, "CONFIG_INVALID")

    def test_start_job_with_zero_hard_timeout_completes_normally(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            work = Path(tmp) / "work"
            work.mkdir()

            plan = adapters.CommandPlan(
                backend="dsh",
                backend_type="dsh",
                model="",
                argv=[sys.executable, "-c", "print('ok')"],
                resolved_command=sys.executable,
            )
            with _recursion_depth_unset():
                with mock.patch("server.jobs.build_command", return_value=plan):
                    with mock.patch(
                        "server.jobs.select_backend", return_value=("dsh", {"env_passthrough": []})
                    ):
                        res = jobs.start_job(
                            str(work),
                            "unlimited hard duration",
                            mode="ro",
                            timeout_sec=0,
                            idle_timeout_sec=1,
                            wait_sec=5,
                            data_dir=data,
                        )
            self.assertEqual(res["status"], "completed")
            self.assertIsNone(res["timeout_reason"])
            stored = jobs.load_job(res["job_id"], data_dir=data)
            self.assertEqual(stored["timeout_sec"], 0)

    def test_dual_clock_idle_timeout_vs_active_output(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            work = Path(tmp) / "work"
            work.mkdir()

            silent_plan = adapters.CommandPlan(
                backend="dsh",
                backend_type="dsh",
                model="",
                argv=[sys.executable, "-c", "import time; time.sleep(10)"],
                resolved_command=sys.executable,
            )
            t0 = time.monotonic()
            with _recursion_depth_unset():
                with mock.patch("server.jobs.build_command", return_value=silent_plan):
                    with mock.patch("server.jobs.select_backend", return_value=("dsh", {"env_passthrough": []})):
                        res_idle = jobs.start_job(
                            str(work),
                            "hang silently",
                            mode="ro",
                            timeout_sec=30,
                            idle_timeout_sec=1,
                            wait_sec=5,
                            data_dir=data,
                        )
            elapsed = time.monotonic() - t0
            self.assertEqual(res_idle["status"], "timed_out")
            self.assertEqual(res_idle["error"]["code"], "TIMEOUT")
            self.assertEqual(res_idle["timeout_reason"], "idle")
            self.assertLess(elapsed, 6.0)

            active_script = (
                "import sys, time\n"
                "for i in range(6):\n"
                "    print(f'tick {i}', flush=True)\n"
                "    time.sleep(0.35)\n"
            )
            active_plan = adapters.CommandPlan(
                backend="dsh",
                backend_type="dsh",
                model="",
                argv=[sys.executable, "-c", active_script],
                resolved_command=sys.executable,
            )
            with _recursion_depth_unset():
                with mock.patch("server.jobs.build_command", return_value=active_plan):
                    with mock.patch("server.jobs.select_backend", return_value=("dsh", {"env_passthrough": []})):
                        res_ok = jobs.start_job(
                            str(work),
                            "stay active",
                            mode="ro",
                            timeout_sec=15,
                            idle_timeout_sec=1,
                            wait_sec=8,
                            data_dir=data,
                        )
            self.assertEqual(res_ok["status"], "completed")
            self.assertEqual(res_ok["exit_code"], 0)

    def test_dsh_status_step_end_counts_steps(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            work = Path(tmp) / "work"
            work.mkdir()

            script = (
                "print('{\"type\":\"status\",\"phase\":\"step_start\"}', flush=True)\n"
                "print('{\"type\":\"status\",\"phase\":\"step_end\"}', flush=True)\n"
                "print('{\"type\":\"status\",\"phase\":\"step_start\"}', flush=True)\n"
                "print('{\"type\":\"status\",\"phase\":\"step_end\"}', flush=True)\n"
                "print('{\"type\":\"status\",\"phase\":\"turn_end\"}', flush=True)\n"
            )
            plan = adapters.CommandPlan(
                backend="dsh",
                backend_type="dsh",
                model="",
                argv=[sys.executable, "-c", script],
                resolved_command=sys.executable,
            )
            with _recursion_depth_unset():
                with mock.patch("server.jobs.build_command", return_value=plan):
                    with mock.patch("server.jobs.select_backend", return_value=("dsh", {"env_passthrough": []})):
                        res = jobs.start_job(
                            str(work),
                            "emit dsh status steps",
                            mode="ro",
                            timeout_sec=10,
                            wait_sec=8,
                            data_dir=data,
                        )
            self.assertEqual(res["status"], "completed")
            self.assertEqual(res["steps_count"], 2)

    def test_phase_aware_idle_timeout_relaxed_during_llm_step(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            work = Path(tmp) / "work"
            work.mkdir()

            script = (
                "import time\n"
                "print('{\"type\":\"status\",\"phase\":\"step_start\"}', flush=True)\n"
                "time.sleep(2.2)\n"
                "print('{\"type\":\"status\",\"phase\":\"step_end\"}', flush=True)\n"
            )
            plan = adapters.CommandPlan(
                backend="dsh",
                backend_type="dsh",
                model="",
                argv=[sys.executable, "-c", script],
                resolved_command=sys.executable,
            )
            with _recursion_depth_unset():
                with mock.patch("server.jobs.build_command", return_value=plan):
                    with mock.patch("server.jobs.select_backend", return_value=("dsh", {"env_passthrough": []})):
                        res = jobs.start_job(
                            str(work),
                            "long llm step with short idle timeout",
                            mode="ro",
                            timeout_sec=10,
                            idle_timeout_sec=1,
                            wait_sec=8,
                            data_dir=data,
                        )
            self.assertEqual(res["status"], "completed")
            self.assertIsNone(res["timeout_reason"])
            self.assertEqual(res["steps_count"], 1)

    def test_neutral_noise_after_step_start_does_not_reset_llm_step(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            work = Path(tmp) / "work"
            work.mkdir()

            script = (
                "import time\n"
                "print('{\"type\":\"status\",\"phase\":\"step_start\"}', flush=True)\n"
                "time.sleep(0.3)\n"
                "print('warning: transient stderr noise', flush=True)\n"
                "print('{\"type\":\"session\",\"sessionId\":\"s-noise\"}', flush=True)\n"
                "time.sleep(2.2)\n"
                "print('{\"type\":\"status\",\"phase\":\"step_end\"}', flush=True)\n"
            )
            plan = adapters.CommandPlan(
                backend="dsh",
                backend_type="dsh",
                model="",
                argv=[sys.executable, "-c", script],
                resolved_command=sys.executable,
            )
            with _recursion_depth_unset():
                with mock.patch("server.jobs.build_command", return_value=plan):
                    with mock.patch("server.jobs.select_backend", return_value=("dsh", {"env_passthrough": []})):
                        res = jobs.start_job(
                            str(work),
                            "noise must not reset relaxed idle during llm step",
                            mode="ro",
                            timeout_sec=10,
                            idle_timeout_sec=1,
                            wait_sec=8,
                            data_dir=data,
                        )
            self.assertEqual(res["status"], "completed")
            self.assertIsNone(res["timeout_reason"])
            self.assertEqual(res["steps_count"], 1)

    def test_custom_adapter_stream_decoupling_end_to_end(self) -> None:
        class CustomStreamAdapter(adapters.BackendAdapter):
            adapter_type = "custom_stream_test"
            display_name = "Custom Stream Test"
            default_command = "custom-stream"

            def build_command(self, name, bcfg, exe, prompt, model, mode, extra_args, session_id=None, data_dir=None, job_id=None):
                return adapters.CommandPlan(
                    backend=name,
                    backend_type=self.adapter_type,
                    model=model,
                    argv=[exe],
                    resolved_command=exe,
                )

            def inspect_stream_line(self, line: str) -> adapters.StreamSignal:
                try:
                    obj = json.loads(line.strip())
                except (json.JSONDecodeError, ValueError):
                    return adapters.StreamSignal()
                if not isinstance(obj, dict):
                    return adapters.StreamSignal()
                ev = obj.get("ev")
                if ev == "my_think_begin":
                    return adapters.StreamSignal(is_step_end=False, in_llm_step=True)
                if ev == "my_step_done":
                    return adapters.StreamSignal(is_step_end=True, in_llm_step=False)
                return adapters.StreamSignal()

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            work = Path(tmp) / "work"
            work.mkdir()

            script = (
                "print('{\"ev\":\"my_think_begin\"}', flush=True)\n"
                "print('{\"ev\":\"my_step_done\"}', flush=True)\n"
                "print('{\"ev\":\"my_think_begin\"}', flush=True)\n"
                "print('{\"ev\":\"my_step_done\"}', flush=True)\n"
            )
            plan = adapters.CommandPlan(
                backend="custom_stream_test",
                backend_type="custom_stream_test",
                model="",
                argv=[sys.executable, "-c", script],
                resolved_command=sys.executable,
            )
            adapters.register_adapter(CustomStreamAdapter())
            try:
                with _recursion_depth_unset():
                    with mock.patch("server.jobs.build_command", return_value=plan):
                        with mock.patch(
                            "server.jobs.select_backend",
                            return_value=("custom_stream_test", {"env_passthrough": []}),
                        ):
                            res = jobs.start_job(
                                str(work),
                                "custom private stream events",
                                mode="ro",
                                timeout_sec=10,
                                wait_sec=8,
                                data_dir=data,
                            )
            finally:
                adapters.unregister_adapter("custom_stream_test")
            self.assertEqual(res["status"], "completed")
            self.assertEqual(res["steps_count"], 2)

    def test_opencode_stream_steps_count_via_start_job(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            work = Path(tmp) / "work"
            work.mkdir()

            script = (
                "print('{\"type\":\"step_start\"}', flush=True)\n"
                "print('{\"type\":\"tool_use\"}', flush=True)\n"
                "print('{\"type\":\"step_finish\"}', flush=True)\n"
                "print('{\"type\":\"step_start\"}', flush=True)\n"
                "print('{\"type\":\"text\"}', flush=True)\n"
                "print('{\"type\":\"step_finish\"}', flush=True)\n"
            )
            plan = adapters.CommandPlan(
                backend="opencode",
                backend_type="opencode",
                model="",
                argv=[sys.executable, "-c", script],
                resolved_command=sys.executable,
            )
            with _recursion_depth_unset():
                with mock.patch("server.jobs.build_command", return_value=plan):
                    with mock.patch("server.jobs.select_backend", return_value=("opencode", {"env_passthrough": []})):
                        res = jobs.start_job(
                            str(work),
                            "emit opencode step events",
                            mode="ro",
                            timeout_sec=10,
                            wait_sec=8,
                            data_dir=data,
                        )
            self.assertEqual(res["status"], "completed")
            self.assertEqual(res["steps_count"], 2)

    def test_discard_rejects_applied_job(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            now = time.time()
            jobs.save_job(
                {
                    "job_id": "job_applied_guard",
                    "status": "applied",
                    "created_at": now,
                    "finished_at": now,
                    "log_path": str(config.logs_dir(data) / "job_applied_guard.log"),
                    "worktree_path": None,
                },
                data_dir=data,
            )
            with self.assertRaises(TurnoutError) as ctx:
                jobs.discard_job("job_applied_guard", data_dir=data)
            self.assertEqual(ctx.exception.code, "INVALID_STATE")
            self.assertIn("undo", ctx.exception.message)
            stored = jobs.load_job("job_applied_guard", data_dir=data)
            self.assertEqual(stored["status"], "applied")

    def test_timeout_partial_salvage_can_apply_but_never_auto_applies(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            data.mkdir()
            self._init_git_repo(repo)

            cfg, _, _ = config.load_config(data)
            cfg["apply_policy"] = "auto_apply"
            cfg["backends"]["dsh"]["enabled"] = True
            cfg["backends"]["dsh"]["command"] = sys.executable
            cfg["backends"]["dsh"]["env_passthrough"] = []
            config.save_config(cfg, data)

            script = (
                "from pathlib import Path; import time\n"
                "Path('hello.txt').write_text('v2\\n', encoding='utf-8')\n"
                "print('wrote v2', flush=True)\n"
                "time.sleep(10)\n"
            )
            plan = adapters.CommandPlan(
                backend="dsh",
                backend_type="dsh",
                model="",
                argv=[sys.executable, "-c", script],
                resolved_command=sys.executable,
            )
            wt_path: Path | None = None
            try:
                with _recursion_depth_unset():
                    with mock.patch("server.jobs.build_command", return_value=plan):
                        with mock.patch("server.jobs.select_backend", return_value=("dsh", {"env_passthrough": []})):
                            res = jobs.start_job(
                                str(repo),
                                "partial work then stall",
                                mode="rw",
                                use_worktree=True,
                                timeout_sec=20,
                                idle_timeout_sec=1,
                                wait_sec=5,
                                data_dir=data,
                            )

                self.assertEqual(res["status"], "timed_out")
                self.assertIs(res["auto_applied"], False)
                self.assertIs(res["partial_changes"], True)
                self.assertIs(res["can_apply"], True)
                self.assertEqual(res["changed_files"], ["hello.txt"])
                self.assertEqual((repo / "hello.txt").read_text(encoding="utf-8"), "v1\n")
                if res.get("worktree_path"):
                    wt_path = Path(res["worktree_path"])

                applied = jobs.apply_job(res["job_id"], data_dir=data)
                self.assertEqual(applied["status"], "applied")
                self.assertEqual((repo / "hello.txt").read_text(encoding="utf-8"), "v2\n")
            finally:
                self._cleanup_worktrees(repo, data, wt_path)

    def test_ctl_set_routing_with_model_and_set_timeouts(self) -> None:
        parser = ctl.build_parser()

        route_args = parser.parse_args(["config", "set-routing", "strong", "dsh", "deepseek-v4-pro"])
        self.assertEqual(route_args.slot, "strong")
        self.assertEqual(route_args.backend, "dsh")
        self.assertEqual(route_args.model, "deepseek-v4-pro")

        timeout_args = parser.parse_args(["config", "set-timeouts", "--idle", "120", "--hard", "600", "--max-steps", "50"])
        self.assertEqual(timeout_args.config_action, "set-timeouts")
        self.assertEqual(timeout_args.idle, 120)
        self.assertEqual(timeout_args.hard, 600)
        self.assertEqual(timeout_args.max_steps, 50)


if __name__ == "__main__":
    unittest.main()
