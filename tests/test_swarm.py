"""End-to-end tests for Swarm mode: config, guards, grouping, queueing, batch control, MCP & CLI."""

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

from server import adapters, config, ctl, hook_runner, jobs, swarm, turnout_mcp
from server.config import TurnoutError


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        check=True,
        capture_output=True,
        shell=False,
    )


@contextlib.contextmanager
def _recursion_depth_unset():
    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("AGY_TURNOUT_DEPTH", None)
        yield


class TestSwarm(unittest.TestCase):
    def setUp(self) -> None:
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("AGY_TURNOUT_DEPTH", None)
        os.environ.pop("AGY_CONVERSATION_ID", None)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _write_job_config(self, data_dir: Path, swarm_cfg: dict | None = None) -> None:
        cfg, _, _ = config.load_config(data_dir)
        dsh = cfg["backends"]["dsh"]
        dsh["enabled"] = True
        dsh["command"] = sys.executable
        dsh["env_passthrough"] = []
        if swarm_cfg is not None:
            cfg["swarm"] = dict(swarm_cfg)
        config.save_config(cfg, data_dir)

    def _init_git_repo(self, root: Path, files: dict[str, str] | None = None) -> None:
        root.mkdir(parents=True, exist_ok=True)
        _git(root, "init")
        _git(root, "config", "user.name", "Turnout Test")
        _git(root, "config", "user.email", "turnout-test@example.com")
        _git(root, "config", "core.autocrlf", "false")
        content = files if files is not None else {"hello.txt": "v1\n"}
        for name, text in content.items():
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        _git(root, "add", ".")
        _git(root, "commit", "-m", "init")

    def _fake_plan(self, script: str) -> adapters.CommandPlan:
        return adapters.CommandPlan(
            backend="dsh",
            backend_type="dsh",
            model="",
            argv=[sys.executable, "-c", script],
            resolved_command=sys.executable,
        )

    def _start_job_with_plan(
        self,
        data: Path,
        cwd: Path,
        plan: adapters.CommandPlan,
        prompt: str,
        **kwargs,
    ) -> dict:
        with _recursion_depth_unset():
            with mock.patch("server.jobs.build_command", return_value=plan):
                with mock.patch(
                    "server.jobs.select_backend",
                    return_value=("dsh", {"env_passthrough": []}),
                ):
                    return jobs.start_job(
                        str(cwd),
                        prompt,
                        mode=kwargs.pop("mode", "ro"),
                        data_dir=data,
                        **kwargs,
                    )

    def _start_rw_job(
        self,
        data: Path,
        repo: Path,
        filename: str,
        content: str,
        swarm_id: str | None = None,
    ) -> dict:
        script = (
            "from pathlib import Path; "
            f"Path({filename!r}).write_text({content!r}, encoding='utf-8'); "
            "print('done')"
        )
        plan = self._fake_plan(script)
        return self._start_job_with_plan(
            data,
            repo,
            plan,
            f"edit {filename}",
            mode="rw",
            use_worktree=True,
            wait_sec=10,
            swarm_id=swarm_id,
            files=[filename],
        )

    # ------------------------------------------------------------------
    # Config
    # ------------------------------------------------------------------
    def test_config_intensity_tiers_concurrency_and_validation(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()

            self.assertEqual(
                config.VALID_SWARM_INTENSITIES, ("off", "light", "standard", "turbo")
            )
            self.assertEqual(
                config.SWARM_INTENSITY_DEFAULTS,
                {"off": 1, "light": 2, "standard": 4, "turbo": 6},
            )
            self.assertEqual(
                config.load_config(data)[0]["swarm"],
                {"intensity": "off", "max_concurrency": 4, "strict_file_lock": True},
            )

            for intensity, expected_max in (
                ("light", 2),
                ("standard", 4),
                ("turbo", 6),
            ):
                res = config.set_modes(swarm_intensity=intensity, data_dir=data)
                self.assertEqual(res["swarm"]["intensity"], intensity)
                self.assertEqual(res["swarm"]["max_concurrency"], expected_max)
                persisted = config.load_config(data)[0]["swarm"]
                self.assertEqual(persisted["intensity"], intensity)
                self.assertEqual(persisted["max_concurrency"], expected_max)

            off_res = config.set_modes(swarm_intensity="off", data_dir=data)
            self.assertEqual(off_res["swarm"]["intensity"], "off")
            with self.assertRaises(TurnoutError) as bad_intensity:
                config.set_modes(swarm_intensity="insane", data_dir=data)
            self.assertEqual(bad_intensity.exception.code, "INVALID_ARGUMENT")

            for value in (1, 8):
                saved = config.save_backend_settings(
                    swarm={
                        "intensity": "standard",
                        "max_concurrency": value,
                        "strict_file_lock": False,
                    },
                    data_dir=data,
                )
                self.assertEqual(saved["swarm"]["max_concurrency"], value)
                self.assertEqual(saved["swarm"]["strict_file_lock"], False)
                self.assertEqual(
                    config.load_config(data)[0]["swarm"]["max_concurrency"], value
                )

            for bad in (0, 9, -1, True, "4", 1.5):
                with self.assertRaises(TurnoutError) as ctx:
                    config.save_backend_settings(
                        swarm={"max_concurrency": bad}, data_dir=data
                    )
                self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT", bad)

            with self.assertRaises(TurnoutError) as bad_key:
                config.save_backend_settings(swarm={"unknown": 1}, data_dir=data)
            self.assertEqual(bad_key.exception.code, "INVALID_ARGUMENT")

            synced = config.save_backend_settings(
                swarm={"intensity": "light"}, data_dir=data
            )
            self.assertEqual(synced["swarm"]["max_concurrency"], 2)
            synced_turbo = config.save_backend_settings(
                swarm={"intensity": "turbo"}, data_dir=data
            )
            self.assertEqual(synced_turbo["swarm"]["max_concurrency"], 6)
            explicit = config.save_backend_settings(
                swarm={"intensity": "standard", "max_concurrency": 5}, data_dir=data
            )
            self.assertEqual(explicit["swarm"]["max_concurrency"], 5)

            self.assertEqual(
                swarm.effective_max_concurrency(
                    {"swarm": {"intensity": "off", "max_concurrency": 1}}
                ),
                0,
            )
            self.assertEqual(
                swarm.effective_max_concurrency(
                    {"swarm": {"intensity": "turbo", "max_concurrency": 6}}
                ),
                6,
            )

    # ------------------------------------------------------------------
    # Conflict guard
    # ------------------------------------------------------------------
    def test_conflict_guard_normalization_overlap_and_blocking(self) -> None:
        self.assertEqual(
            swarm.normalize_target_files(
                [
                    "src\\app.py:10-20",
                    "./src/app.py:5",
                    "src\\app.py",
                    "pkg\\sub\\x.py:1",
                    "",
                    "   ",
                ]
            ),
            ["src/app.py", "pkg/sub/x.py"],
        )

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            abs_target = str(repo / "pkg" / "a.py")
            self.assertEqual(
                swarm.normalize_target_files(
                    [abs_target, "pkg\\a.py"], repo_root=str(repo)
                ),
                ["pkg/a.py"],
            )

        self.assertEqual(
            swarm.paths_overlap(["src/a.py"], ["src\\a.py"]), ["src/a.py"]
        )
        self.assertEqual(
            swarm.paths_overlap(["src"], ["src/a.py"]), ["src", "src/a.py"]
        )
        self.assertEqual(swarm.paths_overlap(["src/a.py"], ["src/ab.py"]), [])
        self.assertEqual(
            swarm.paths_overlap(["src/a.py"], ["src/dir/b.py"]), []
        )

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            cfg = {
                "swarm": {
                    "intensity": "standard",
                    "max_concurrency": 4,
                    "strict_file_lock": True,
                }
            }
            active = [
                {
                    "job_id": "job_rw_active",
                    "mode": "rw",
                    "status": "running",
                    "repo_root": str(repo),
                    "prompt_files": ["src/a.py"],
                    "swarm_id": "swm_active",
                }
            ]

            with self.assertRaises(TurnoutError) as overlap:
                swarm.check_write_file_conflicts(
                    ["src\\a.py:1-5"], str(repo), "swm_active", active, cfg
                )
            self.assertEqual(overlap.exception.code, "SWARM_FILE_CONFLICT")
            self.assertEqual(overlap.exception.details["conflicts"], ["src/a.py"])
            self.assertEqual(
                overlap.exception.details["blocking_job_ids"], ["job_rw_active"]
            )

            with self.assertRaises(TurnoutError) as empty_files:
                swarm.check_write_file_conflicts(
                    [], str(repo), "swm_active", active, cfg
                )
            self.assertEqual(empty_files.exception.code, "SWARM_FILE_CONFLICT")
            self.assertEqual(
                empty_files.exception.details["blocking_job_ids"], ["job_rw_active"]
            )

            swarm.check_write_file_conflicts(
                ["src/b.py"], str(repo), "swm_active", active, cfg
            )
            swarm.check_write_file_conflicts(
                None,
                str(repo),
                "swm_active",
                active,
                {"swarm": {"intensity": "off"}},
            )
            swarm.check_write_file_conflicts(
                [],
                str(repo),
                "swm_active",
                active,
                {
                    "swarm": {
                        "intensity": "standard",
                        "strict_file_lock": False,
                    }
                },
            )

            ro_existing = [dict(active[0], mode="ro")]
            swarm.check_write_file_conflicts(
                ["src/a.py"], str(repo), "swm_active", ro_existing, cfg
            )

            completed_same_swarm = [
                {
                    "job_id": "job_done_same",
                    "mode": "rw",
                    "status": "completed",
                    "repo_root": str(repo),
                    "changed_files": ["src/c.py"],
                    "swarm_id": "swm_same",
                }
            ]
            with self.assertRaises(TurnoutError) as same_swarm:
                swarm.check_write_file_conflicts(
                    ["src/c.py"],
                    str(repo),
                    "swm_same",
                    completed_same_swarm,
                    cfg,
                )
            self.assertEqual(same_swarm.exception.code, "SWARM_FILE_CONFLICT")
            swarm.check_write_file_conflicts(
                ["src/c.py"],
                str(repo),
                "swm_other",
                completed_same_swarm,
                cfg,
            )

    # ------------------------------------------------------------------
    # Auto-grouping
    # ------------------------------------------------------------------
    def test_auto_grouping_resolves_and_backfills_active_jobs(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            data.mkdir()
            repo = base / "repo"
            repo.mkdir()

            cfg_off = {"swarm": {"intensity": "off"}}
            cfg_on = {
                "swarm": {
                    "intensity": "standard",
                    "max_concurrency": 4,
                    "strict_file_lock": True,
                }
            }
            active = [
                {
                    "job_id": "job_active_1",
                    "status": "running",
                    "conversation_id": "conv-1",
                    "repo_root": str(repo),
                }
            ]

            self.assertEqual(
                swarm.resolve_or_create_swarm_id(
                    None, cfg_off, "conv-1", str(repo), active, data
                ),
                (None, []),
            )
            self.assertEqual(
                swarm.resolve_or_create_swarm_id(
                    "swm_explicit", cfg_off, "conv-1", str(repo), active, data
                ),
                ("swm_explicit", []),
            )
            self.assertEqual(
                swarm.resolve_or_create_swarm_id(
                    None, cfg_on, "conv-other", str(repo / "other"), [], data
                ),
                (None, []),
            )

            sid, backfill = swarm.resolve_or_create_swarm_id(
                None, cfg_on, "conv-1", str(repo), active, data
            )
            self.assertIsNotNone(sid)
            self.assertTrue(str(sid).startswith("swm_"))
            self.assertEqual(backfill, ["job_active_1"])
            record = swarm.load_swarm(str(sid), data)
            self.assertEqual(record["job_ids"], ["job_active_1"])
            self.assertEqual(record["conversation_id"], "conv-1")

            active_with_swarm = [dict(active[0], swarm_id=sid)]
            self.assertEqual(
                swarm.resolve_or_create_swarm_id(
                    None, cfg_on, "conv-1", str(repo), active_with_swarm, data
                ),
                (sid, []),
            )

            sid_by_repo, backfill_by_repo = swarm.resolve_or_create_swarm_id(
                None, cfg_on, "conv-2", str(repo), active, data
            )
            self.assertNotEqual(sid_by_repo, sid)
            self.assertEqual(backfill_by_repo, ["job_active_1"])

            with self.assertRaises(TurnoutError) as bad_id:
                swarm.resolve_or_create_swarm_id(
                    "bad id!", cfg_on, "conv-1", str(repo), active, data
                )
            self.assertEqual(bad_id.exception.code, "INVALID_ARGUMENT")

    # ------------------------------------------------------------------
    # Queueing & backpressure
    # ------------------------------------------------------------------
    def test_queueing_await_stop_and_dispatch(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            work = base / "work"
            data.mkdir()
            work.mkdir()
            self._write_job_config(
                data,
                swarm_cfg={
                    "intensity": "light",
                    "max_concurrency": 1,
                    "strict_file_lock": True,
                },
            )

            sleep_plan = self._fake_plan(
                "import time; print('started', flush=True); time.sleep(30)"
            )
            quick_plan = self._fake_plan("print('quick done')")

            def _build_for(*args, **kwargs):
                prompt = str(kwargs.get("prompt") or "")
                if "hold the only slot" in prompt:
                    return sleep_plan
                return quick_plan

            with _recursion_depth_unset():
                with mock.patch("server.jobs.build_command", side_effect=_build_for):
                    with mock.patch(
                        "server.jobs.select_backend",
                        return_value=("dsh", {"env_passthrough": []}),
                    ):
                        j1 = jobs.start_job(
                            str(work),
                            "hold the only slot",
                            mode="ro",
                            wait_sec=0,
                            data_dir=data,
                        )
                        self.assertEqual(j1["status"], "running")
                        try:
                            j2 = jobs.start_job(
                                str(work),
                                "queued behind job 1",
                                mode="ro",
                                wait_sec=0,
                                data_dir=data,
                            )
                            self.assertEqual(j2["status"], "queued")
                            self.assertTrue(j2.get("swarm_id"))
                            j1_after = jobs.load_job(j1["job_id"], data_dir=data)
                            self.assertEqual(
                                j1_after.get("swarm_id"), j2["swarm_id"]
                            )
                            record = swarm.load_swarm(
                                str(j2["swarm_id"]), data
                            )
                            self.assertIn(j1["job_id"], record["job_ids"])
                            self.assertIn(j2["job_id"], record["job_ids"])

                            awaited = jobs.await_jobs(
                                [j2["job_id"]],
                                timeout_sec=0.35,
                                poll_interval_sec=0.05,
                                data_dir=data,
                            )
                            self.assertTrue(awaited["timed_out"])
                            queued_state = jobs.load_job(
                                j2["job_id"], data_dir=data
                            )
                            self.assertEqual(queued_state["status"], "queued")
                            self.assertNotEqual(
                                (queued_state.get("error") or {}).get("code"),
                                "ORPHANED_JOB",
                            )

                            stopped_queued = jobs.stop_job(
                                j2["job_id"], data_dir=data
                            )
                            self.assertEqual(stopped_queued["status"], "stopped")
                            self.assertIsNone(stopped_queued.get("error"))

                            j3 = jobs.start_job(
                                str(work),
                                "dispatch after stop",
                                mode="ro",
                                wait_sec=0,
                                data_dir=data,
                            )
                            self.assertEqual(j3["status"], "queued")

                            stopped_running = jobs.stop_job(
                                j1["job_id"], data_dir=data
                            )
                            self.assertEqual(stopped_running["status"], "stopped")
                            awaited_j3 = jobs.await_jobs(
                                [j3["job_id"]],
                                timeout_sec=8,
                                poll_interval_sec=0.05,
                                data_dir=data,
                            )
                            self.assertFalse(awaited_j3["timed_out"])
                            self.assertEqual(
                                awaited_j3["jobs"][0]["status"], "completed"
                            )
                        finally:
                            try:
                                jobs.stop_job(j1["job_id"], data_dir=data)
                            except Exception:
                                pass

    def test_completing_job_dispatches_next_queued_job(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            work = base / "work"
            data.mkdir()
            work.mkdir()
            self._write_job_config(
                data,
                swarm_cfg={
                    "intensity": "light",
                    "max_concurrency": 1,
                    "strict_file_lock": True,
                },
            )

            first_plan = self._fake_plan(
                "import time; time.sleep(0.8); print('first completed')"
            )
            second_plan = self._fake_plan("print('second completed')")

            def _build_for(*args, **kwargs):
                prompt = str(kwargs.get("prompt") or "")
                if "second job" in prompt:
                    return second_plan
                return first_plan

            with _recursion_depth_unset():
                with mock.patch("server.jobs.build_command", side_effect=_build_for):
                    with mock.patch(
                        "server.jobs.select_backend",
                        return_value=("dsh", {"env_passthrough": []}),
                    ):
                        j1 = jobs.start_job(
                            str(work),
                            "first job",
                            mode="ro",
                            wait_sec=0,
                            data_dir=data,
                        )
                        self.assertEqual(j1["status"], "running")
                        j2 = jobs.start_job(
                            str(work),
                            "second job",
                            mode="ro",
                            wait_sec=0,
                            data_dir=data,
                        )
                        self.assertEqual(j2["status"], "queued")

                        awaited = jobs.await_jobs(
                            [j1["job_id"], j2["job_id"]],
                            timeout_sec=8,
                            poll_interval_sec=0.05,
                            data_dir=data,
                        )
                        self.assertFalse(awaited["timed_out"])
                        by_id = {j["job_id"]: j for j in awaited["jobs"]}
                        self.assertEqual(
                            by_id[j1["job_id"]]["status"], "completed"
                        )
                        self.assertEqual(
                            by_id[j2["job_id"]]["status"], "completed"
                        )

    # ------------------------------------------------------------------
    # Shared context & brief
    # ------------------------------------------------------------------
    def test_shared_context_caching_and_adaptive_brief(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            work = base / "work"
            data.mkdir()
            work.mkdir()
            self._write_job_config(data)

            sid = "swm_context_test"
            swarm.save_swarm({"swarm_id": sid, "job_ids": []}, data)
            self.assertIsNone(swarm.save_shared_context(sid, "   ", data))
            context_path = swarm.save_shared_context(sid, "shared design notes", data)
            self.assertIsNotNone(context_path)
            self.assertTrue(Path(str(context_path)).exists())
            self.assertEqual(
                (swarm.load_shared_context(sid, data) or "").strip(),
                "shared design notes",
            )
            self.assertIsNone(
                swarm.save_shared_context(sid, "overwrite attempt", data)
            )
            self.assertEqual(
                (swarm.load_shared_context(sid, data) or "").strip(),
                "shared design notes"
            )
            record = swarm.load_swarm(sid, data)
            self.assertEqual(record["shared_context_path"], str(context_path))

            captured: list[str] = []
            plan = self._fake_plan("print('ok')")
            sid_jobs = "swm_context_jobs"
            swarm.save_swarm({"swarm_id": sid_jobs, "job_ids": []}, data)

            def _fake_build(*args, **kwargs):
                captured.append(str(kwargs.get("prompt") or ""))
                return plan

            with _recursion_depth_unset():
                with mock.patch("server.jobs.build_command", side_effect=_fake_build):
                    with mock.patch(
                        "server.jobs.select_backend",
                        return_value=("dsh", {"env_passthrough": []}),
                    ):
                        res1 = jobs.start_job(
                            str(work),
                            "task one",
                            mode="ro",
                            wait_sec=5,
                            data_dir=data,
                            swarm_id=sid_jobs,
                            conversation_id="conv_context",
                            context="shared context marker",
                        )
                        res2 = jobs.start_job(
                            str(work),
                            "task two",
                            mode="ro",
                            wait_sec=5,
                            data_dir=data,
                            swarm_id=sid_jobs,
                            conversation_id="conv_context",
                        )
            self.assertEqual(res1["status"], "completed")
            self.assertEqual(res2["status"], "completed")
            self.assertEqual(len(captured), 2)
            self.assertIn("shared context marker", captured[0])
            self.assertIn("shared context marker", captured[1])
            self.assertEqual(
                (swarm.load_shared_context(sid_jobs, data) or "").strip(),
                "shared context marker",
            )

            job_list = [
                {
                    "job_id": f"job_brief_{i}",
                    "status": "completed",
                    "mode": "ro",
                    "summary": "x" * 2000,
                    "changed_files": [f"src/f{i}.py"],
                    "usage": {
                        "total_tokens": 100 + i,
                        "cache_read_tokens": 50,
                    },
                }
                for i in range(6)
            ]
            brief = swarm.format_swarm_brief(sid, job_list, max_total_chars=1200)
            self.assertLessEqual(len(brief), 1200)
            self.assertIn(f"Swarm {sid}", brief)
            self.assertIn("job_brief_0", brief)
            self.assertEqual(
                swarm.format_swarm_brief(sid, job_list, max_total_chars=0), ""
            )
            summary = swarm.compute_swarm_summary({"swarm_id": sid}, job_list)
            self.assertEqual(summary["status"], "completed")
            self.assertEqual(summary["total_jobs"], 6)
            self.assertEqual(summary["completed"], 6)
            self.assertEqual(summary["non_cache_tokens"], 615)
            self.assertEqual(summary["cache_read_tokens"], 300)

    # ------------------------------------------------------------------
    # Hook injection
    # ------------------------------------------------------------------
    def test_hook_injection_swarm_directives_and_fingerprint(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            ddir = Path(tmp) / "data"
            ddir.mkdir()
            with mock.patch.object(
                hook_runner,
                "resolve_executable",
                return_value=("C:/fake/opencode.exe", None),
            ):
                config.set_modes(
                    dispatch_mode="auto",
                    delegation_level="balanced",
                    data_dir=ddir,
                )
                cfg_off = config.load_config(ddir)[0]
                fp_off, msg_off = hook_runner._build_state_fingerprint(cfg_off)
                self.assertNotIn("Swarm=", msg_off)

                off_res = hook_runner.handle_pre_invocation(
                    {"conversationId": "conv_swarm_off"}, ddir
                )
                off_msg = off_res["injectSteps"][0]["systemMessage"]["systemMessage"]
                self.assertNotIn("Swarm=", off_msg)

                for intensity, expected_max in (
                    ("light", 2),
                    ("standard", 4),
                    ("turbo", 6),
                ):
                    config.set_modes(swarm_intensity=intensity, data_dir=ddir)
                    cfg = config.load_config(ddir)[0]
                    fp, msg = hook_runner._build_state_fingerprint(cfg)
                    self.assertNotEqual(fp, fp_off)
                    self.assertIn(
                        f"Swarm={intensity}(max={expected_max})", msg
                    )
                    self.assertGreater(len(msg), len(msg_off))

                conv = {"conversationId": "conv_swarm_reinject"}
                config.set_modes(swarm_intensity="light", data_dir=ddir)
                first = hook_runner.handle_pre_invocation(conv, ddir)
                self.assertIn(
                    "Swarm=light(max=2)",
                    first["injectSteps"][0]["systemMessage"]["systemMessage"],
                )
                self.assertEqual(hook_runner.handle_pre_invocation(conv, ddir), {})
                config.set_modes(swarm_intensity="turbo", data_dir=ddir)
                changed = hook_runner.handle_pre_invocation(conv, ddir)
                self.assertIn(
                    "Swarm=turbo(max=6)",
                    changed["injectSteps"][0]["systemMessage"]["systemMessage"],
                )

                config.set_modes(
                    dispatch_mode="manual", swarm_intensity="turbo", data_dir=ddir
                )
                cfg_manual_turbo = config.load_config(ddir)[0]
                fp_mt, msg_mt = hook_runner._build_state_fingerprint(
                    cfg_manual_turbo
                )
                config.set_modes(
                    dispatch_mode="manual", swarm_intensity="off", data_dir=ddir
                )
                cfg_manual_off = config.load_config(ddir)[0]
                fp_mo, msg_mo = hook_runner._build_state_fingerprint(cfg_manual_off)
                self.assertEqual(msg_mt, msg_mo)
                self.assertNotIn("Swarm=", msg_mt)
                self.assertNotEqual(fp_mt, fp_mo)

                manual_res = hook_runner.handle_pre_invocation(
                    {"conversationId": "conv_manual_swarm"}, ddir
                )
                manual_msg = manual_res["injectSteps"][0]["systemMessage"][
                    "systemMessage"
                ]
                self.assertNotIn("Swarm=", manual_msg)

    # ------------------------------------------------------------------
    # Zero-token batch control
    # ------------------------------------------------------------------
    def test_stop_swarm_stops_queued_and_running_and_skips_terminal(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            work = base / "work"
            data.mkdir()
            work.mkdir()
            self._write_job_config(
                data,
                swarm_cfg={
                    "intensity": "light",
                    "max_concurrency": 1,
                    "strict_file_lock": True,
                },
            )

            for jid in ("job_q1", "job_q2"):
                jobs.save_job(
                    {
                        "job_id": jid,
                        "status": "queued",
                        "created_at": time.time(),
                        "launch_spec": None,
                    },
                    data,
                )
            swarm.save_swarm(
                {"swarm_id": "swm_stop_q", "job_ids": ["job_q1", "job_q2"]}, data
            )
            queued_res = swarm.stop_swarm("swm_stop_q", data)
            self.assertEqual(
                set(queued_res["stopped_job_ids"]), {"job_q1", "job_q2"}
            )
            self.assertEqual(queued_res["skipped_job_ids"], [])
            for jid in ("job_q1", "job_q2"):
                stopped = jobs.load_job(jid, data)
                self.assertEqual(stopped["status"], "stopped")
                self.assertIsNone(stopped["error"])
                self.assertEqual(stopped["termination_reason"], "stop_requested")

            jobs.save_job({"job_id": "job_done_stop", "status": "completed"}, data)
            swarm.save_swarm(
                {"swarm_id": "swm_stop_skip", "job_ids": ["job_done_stop"]}, data
            )
            skip_res = swarm.stop_swarm("swm_stop_skip", data)
            self.assertEqual(skip_res["stopped_job_ids"], [])
            self.assertEqual(skip_res["skipped_job_ids"], ["job_done_stop"])

            sleep_plan = self._fake_plan(
                "import time; print('started', flush=True); time.sleep(30)"
            )
            running = self._start_job_with_plan(
                data,
                work,
                sleep_plan,
                "running swarm member",
                wait_sec=0,
                swarm_id="swm_stop_run",
            )
            self.assertEqual(running["status"], "running")
            try:
                run_res = swarm.stop_swarm("swm_stop_run", data)
                self.assertIn(running["job_id"], run_res["stopped_job_ids"])
                self.assertEqual(
                    jobs.load_job(running["job_id"], data)["status"], "stopped"
                )
            finally:
                try:
                    jobs.stop_job(running["job_id"], data_dir=data)
                except Exception:
                    pass

    def test_apply_swarm_detects_cross_job_conflict(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            repo = base / "repo"
            data.mkdir()
            self._init_git_repo(repo, {"shared.txt": "base\n"})
            self._write_job_config(data)

            sid = "swm_apply_conflict"
            j1 = self._start_rw_job(data, repo, "shared.txt", "a\n", swarm_id=sid)
            j2 = self._start_rw_job(data, repo, "shared.txt", "b\n", swarm_id=sid)
            self.assertEqual(j1["status"], "completed")
            self.assertEqual(j2["status"], "completed")
            self.assertIn("shared.txt", j1["changed_files"])
            self.assertIn("shared.txt", j2["changed_files"])

            with self.assertRaises(TurnoutError) as ctx:
                swarm.apply_swarm(sid, data_dir=data)
            self.assertEqual(ctx.exception.code, "SWARM_APPLY_CONFLICT")
            self.assertEqual(ctx.exception.details["conflicts"], ["shared.txt"])
            self.assertEqual((repo / "shared.txt").read_text(encoding="utf-8"), "base\n")
            self.assertEqual(jobs.load_job(j1["job_id"], data)["status"], "completed")
            self.assertEqual(jobs.load_job(j2["job_id"], data)["status"], "completed")

            discarded = swarm.discard_swarm(sid, data)
            self.assertEqual(
                set(discarded["discarded_job_ids"]),
                {j1["job_id"], j2["job_id"]},
            )

    def test_apply_swarm_sequential_and_undo_reverse_order(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            repo = base / "repo"
            data.mkdir()
            self._init_git_repo(repo, {"a.txt": "base-a\n", "b.txt": "base-b\n"})
            self._write_job_config(data)

            sid = "swm_apply_ok"
            j1 = self._start_rw_job(data, repo, "a.txt", "new-a\n", swarm_id=sid)
            j2 = self._start_rw_job(data, repo, "b.txt", "new-b\n", swarm_id=sid)
            self.assertEqual(j1["status"], "completed")
            self.assertEqual(j2["status"], "completed")

            applied = swarm.apply_swarm(sid, data_dir=data)
            self.assertEqual(applied["status"], "applied")
            self.assertEqual(
                applied["applied_job_ids"], [j1["job_id"], j2["job_id"]]
            )
            self.assertEqual(jobs.load_job(j1["job_id"], data)["status"], "applied")
            self.assertEqual(jobs.load_job(j2["job_id"], data)["status"], "applied")
            self.assertEqual((repo / "a.txt").read_text(encoding="utf-8"), "new-a\n")
            self.assertEqual((repo / "b.txt").read_text(encoding="utf-8"), "new-b\n")
            self.assertEqual(
                swarm.load_swarm(sid, data)["applied_job_ids"],
                [j1["job_id"], j2["job_id"]],
            )

            undone = swarm.undo_swarm(sid, data_dir=data)
            self.assertEqual(undone["status"], "reverted")
            self.assertEqual(undone["undone_job_ids"], [j2["job_id"], j1["job_id"]])
            self.assertEqual(jobs.load_job(j1["job_id"], data)["status"], "reverted")
            self.assertEqual(jobs.load_job(j2["job_id"], data)["status"], "reverted")
            self.assertEqual((repo / "a.txt").read_text(encoding="utf-8"), "base-a\n")
            self.assertEqual((repo / "b.txt").read_text(encoding="utf-8"), "base-b\n")
            self.assertEqual(swarm.load_swarm(sid, data)["applied_job_ids"], [])

            discarded = swarm.discard_swarm(sid, data)
            self.assertEqual(
                set(discarded["discarded_job_ids"]),
                {j1["job_id"], j2["job_id"]},
            )

    def test_apply_swarm_midway_failure_rolls_back_prior_applies(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            repo = base / "repo"
            data.mkdir()
            self._init_git_repo(repo, {"a.txt": "base-a\n", "b.txt": "base-b\n"})
            self._write_job_config(data)

            sid = "swm_apply_rollback"
            j1 = self._start_rw_job(data, repo, "a.txt", "new-a\n", swarm_id=sid)
            j2 = self._start_rw_job(data, repo, "b.txt", "new-b\n", swarm_id=sid)
            self.assertEqual(j1["status"], "completed")
            self.assertEqual(j2["status"], "completed")

            real_apply = jobs.apply_job

            def _failing_apply(job_id: str, force: bool = False, data_dir=None):
                if job_id == j2["job_id"]:
                    raise TurnoutError(
                        "APPLY_CONFLICT",
                        "simulated mid-way apply failure",
                        {"job_id": job_id},
                    )
                return real_apply(job_id, force=force, data_dir=data_dir)

            with mock.patch("server.jobs.apply_job", side_effect=_failing_apply):
                with self.assertRaises(TurnoutError) as ctx:
                    swarm.apply_swarm(sid, data_dir=data)

            self.assertEqual(ctx.exception.code, "APPLY_CONFLICT")
            details = ctx.exception.details
            self.assertEqual(details["failed_job_id"], j2["job_id"])
            self.assertEqual(details["applied_before_failure"], [j1["job_id"]])
            self.assertEqual(details["rolled_back_job_ids"], [j1["job_id"]])
            self.assertEqual(details["rollback_failed_job_ids"], [])
            self.assertEqual((repo / "a.txt").read_text(encoding="utf-8"), "base-a\n")
            self.assertEqual((repo / "b.txt").read_text(encoding="utf-8"), "base-b\n")
            self.assertEqual(jobs.load_job(j1["job_id"], data)["status"], "reverted")
            self.assertEqual(jobs.load_job(j2["job_id"], data)["status"], "completed")
            self.assertEqual(swarm.load_swarm(sid, data)["applied_job_ids"], [])

            discarded = swarm.discard_swarm(sid, data)
            self.assertEqual(
                set(discarded["discarded_job_ids"]),
                {j1["job_id"], j2["job_id"]},
            )

    def test_discard_swarm_stops_and_discards_discardable_jobs(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            jobs.save_job(
                {"job_id": "job_d_q", "status": "queued", "created_at": 1.0},
                data,
            )
            jobs.save_job(
                {"job_id": "job_d_c", "status": "completed", "created_at": 2.0},
                data,
            )
            jobs.save_job(
                {"job_id": "job_d_a", "status": "applied", "created_at": 3.0},
                data,
            )
            swarm.save_swarm(
                {
                    "swarm_id": "swm_discard_test",
                    "job_ids": ["job_d_q", "job_d_c", "job_d_a"],
                },
                data,
            )

            res = swarm.discard_swarm("swm_discard_test", data)
            self.assertEqual(res["status"], "discarded")
            self.assertEqual(res["stopped_job_ids"], ["job_d_q"])
            self.assertEqual(
                set(res["discarded_job_ids"]), {"job_d_q", "job_d_c"}
            )
            self.assertEqual(res["skipped_job_ids"], ["job_d_a"])
            self.assertEqual(jobs.load_job("job_d_q", data)["status"], "discarded")
            self.assertEqual(jobs.load_job("job_d_c", data)["status"], "discarded")
            self.assertEqual(jobs.load_job("job_d_a", data)["status"], "applied")

            again = swarm.discard_swarm("swm_discard_test", data)
            self.assertEqual(again["discarded_job_ids"], [])
            self.assertEqual(
                set(again["skipped_job_ids"]),
                {"job_d_q", "job_d_c", "job_d_a"},
            )

    def test_ro_worktree_job_has_no_apply_or_undo_and_cannot_apply(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            repo = base / "repo"
            data.mkdir()
            self._init_git_repo(repo, {"hello.txt": "v1\n"})
            self._write_job_config(data)

            plan = self._fake_plan("print('read only done')")
            res = self._start_job_with_plan(
                data,
                repo,
                plan,
                "inspect only",
                mode="ro",
                use_worktree=True,
                wait_sec=10,
            )
            self.assertEqual(res["status"], "completed")
            self.assertEqual(res["changed_files"], [])
            self.assertFalse(res["can_apply"])
            self.assertFalse(res["can_undo"])

            listed = jobs.list_jobs(data_dir=data)
            ro_listed = next(item for item in listed if item["job_id"] == res["job_id"])
            self.assertFalse(ro_listed["can_apply"])
            self.assertFalse(ro_listed["can_undo"])

            with self.assertRaises(TurnoutError) as ctx:
                jobs.apply_job(res["job_id"], data_dir=data)
            self.assertEqual(ctx.exception.code, "INVALID_STATE")
            stored = jobs.load_job(res["job_id"], data_dir=data)
            self.assertEqual(stored["status"], "completed")
            self.assertIsNone(stored.get("snapshot_path"))

    def test_ro_handoff_worktree_not_undoable_or_inherited_by_rw(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            repo = base / "repo"
            data.mkdir()
            self._init_git_repo(repo, {"hello.txt": "v1\n"})
            self._write_job_config(data)
            sid = "swm_ro_handoff"

            ro_plan = self._fake_plan("print('inspect only')")
            ro = self._start_job_with_plan(
                data,
                repo,
                ro_plan,
                "inspect only",
                mode="ro",
                use_worktree=True,
                wait_sec=10,
                swarm_id=sid,
            )
            ro_id = ro["job_id"]
            ro_job = jobs.load_job(ro_id, data)
            ro_job["session_id"] = "ses_ro_handoff"
            jobs.save_job(ro_job, data)

            rw_plan = self._fake_plan(
                "from pathlib import Path; "
                "Path('handoff.txt').write_text('rw\\n', encoding='utf-8'); "
                "print('done')"
            )
            rw = self._start_job_with_plan(
                data,
                repo,
                rw_plan,
                "edit after ro",
                mode="rw",
                use_worktree=True,
                session_id="ses_ro_handoff",
                wait_sec=10,
                swarm_id=sid,
            )
            rw_id = rw["job_id"]
            self.assertEqual(rw["status"], "completed")
            self.assertEqual(rw.get("reused_worktree_from"), ro_id)
            rw_job = jobs.load_job(rw_id, data)
            self.assertIn("handoff.txt", rw_job["changed_files"])

            ro_after = jobs.load_job(ro_id, data)
            self.assertEqual(ro_after.get("worktree_handed_off_to"), rw_id)
            self.assertEqual(ro_after.get("changed_files"), [])
            jobs._backfill_job_from_log_and_worktree(
                ro_after, parse_usage=False, refresh_changes=True
            )
            self.assertEqual(ro_after.get("changed_files"), [])
            ro_status = jobs.get_job_status(ro_id, data_dir=data)
            self.assertFalse(ro_status["can_apply"])
            self.assertFalse(ro_status["can_undo"])

            # Simulate a legacy RO record previously marked applied; it must stay excluded.
            ro_after["status"] = "applied"
            ro_after["changed_files"] = ["handoff.txt"]
            ro_after["snapshot_path"] = None
            jobs.save_job(ro_after, data)
            applied = jobs.apply_job(rw_id, data_dir=data)
            self.assertEqual(applied["status"], "applied")
            swarm.save_swarm(
                {
                    "swarm_id": sid,
                    "job_ids": [ro_id, rw_id],
                    "applied_job_ids": [ro_id, rw_id],
                },
                data,
            )
            record = swarm.load_swarm(sid, data)
            summary = swarm.compute_swarm_summary(
                record,
                [jobs.load_job(ro_id, data), jobs.load_job(rw_id, data)],
            )
            self.assertTrue(summary["can_undo"])
            self.assertEqual(summary["changed_files_count"], 1)
            only_ro_summary = swarm.compute_swarm_summary(
                record, [jobs.load_job(ro_id, data)]
            )
            self.assertFalse(only_ro_summary["can_undo"])

            undone = swarm.undo_swarm(sid, data_dir=data)
            self.assertEqual(undone["undone_job_ids"], [rw_id])
            self.assertEqual(jobs.load_job(ro_id, data)["status"], "applied")

    def test_summary_can_apply_false_for_empty_changed_files_despite_flag(self) -> None:
        job = {
            "job_id": "job_empty_rw",
            "mode": "rw",
            "status": "completed",
            "changed_files": [],
            "can_apply": True,
        }
        summary = swarm.compute_swarm_summary({"swarm_id": "swm_empty"}, [job])
        self.assertFalse(summary["can_apply"])

    # ------------------------------------------------------------------
    # MCP & CLI integration
    # ------------------------------------------------------------------
    def test_mcp_and_ctl_swarm_integration(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            data.mkdir()
            sid = "swm_mcp_cli"
            job = {
                "job_id": "job_mcp_swarm_1",
                "status": "completed",
                "backend": "dsh",
                "mode": "rw",
                "changed_files": ["a.txt"],
                "summary": "done",
                "exit_code": 0,
                "duration_ms": 5,
                "swarm_id": sid,
                "created_at": 100.0,
                "finished_at": 101.0,
                "last_activity_at": 101.0,
                "repo_root": str(base),
                "cwd": str(base),
                "log_path": str(data / "logs" / "job_mcp_swarm_1.log"),
                "worktree_path": None,
                "usage": {"total_tokens": 120, "cache_read_tokens": 20},
            }
            jobs.save_job(job, data)
            swarm.save_swarm(
                {
                    "swarm_id": sid,
                    "job_ids": ["job_mcp_swarm_1"],
                    "conversation_id": "conv_mcp",
                    "repo_root": str(base),
                },
                data,
            )

            with mock.patch.dict(
                os.environ, {"AGY_TURNOUT_DATA_DIR": str(data)}, clear=False
            ):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc_auto = ctl.main(["config", "set-swarm", "light"])
                self.assertEqual(rc_auto, 0)
                auto_payload = json.loads(buf.getvalue())
                self.assertEqual(auto_payload["swarm"]["intensity"], "light")
                self.assertEqual(auto_payload["swarm"]["max_concurrency"], 2)

                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc_set = ctl.main(
                        [
                            "config",
                            "set-swarm",
                            "standard",
                            "--max-concurrency",
                            "3",
                            "--strict-lock",
                            "off",
                        ]
                    )
                self.assertEqual(rc_set, 0)
                set_payload = json.loads(buf.getvalue())
                self.assertEqual(
                    set_payload["swarm"],
                    {
                        "intensity": "standard",
                        "max_concurrency": 3,
                        "strict_file_lock": False,
                    },
                )
                self.assertEqual(
                    config.load_config(data)[0]["swarm"],
                    {
                        "intensity": "standard",
                        "max_concurrency": 3,
                        "strict_file_lock": False,
                    },
                )

                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    rc_bad = ctl.main(
                        ["config", "set-swarm", "standard", "--max-concurrency", "9"]
                    )
                self.assertEqual(rc_bad, 1)
                self.assertIn("INVALID_ARGUMENT", err.getvalue())

                list_buf = io.StringIO()
                with contextlib.redirect_stdout(list_buf):
                    rc_list = ctl.main(["swarm", "list", "--json"])
                self.assertEqual(rc_list, 0)
                list_payload = json.loads(list_buf.getvalue())
                self.assertEqual(
                    [item["swarm_id"] for item in list_payload["swarms"]], [sid]
                )
                self.assertEqual(list_payload["swarms"][0]["total_jobs"], 1)

                status_buf = io.StringIO()
                with contextlib.redirect_stdout(status_buf):
                    rc_status = ctl.main(["swarm", "status", sid, "--json"])
                self.assertEqual(rc_status, 0)
                status_payload = json.loads(status_buf.getvalue())
                self.assertEqual(status_payload["swarm_id"], sid)
                self.assertEqual(status_payload["summary"]["total_jobs"], 1)
                self.assertIn(f"Swarm {sid}", status_payload["brief"])

                state_resp = turnout_mcp.handle_tool_call("turnout_ui_state", {})
                self.assertFalse(state_resp["isError"], state_resp)
                state = state_resp["structuredContent"]
                self.assertEqual(state["swarm"]["intensity"], "standard")
                self.assertEqual(state["swarm"]["max_concurrency"], 3)
                self.assertTrue(
                    any(item["swarm_id"] == sid for item in state["swarms"])
                )

                action_resp = turnout_mcp.handle_tool_call(
                    "turnout_ui_swarm_action",
                    {"swarm_id": sid, "action": "discard"},
                )
                self.assertFalse(action_resp["isError"], action_resp)
                action_payload = action_resp["structuredContent"]
                self.assertEqual(action_payload["status"], "discarded")
                self.assertIn(
                    "job_mcp_swarm_1", action_payload["discarded_job_ids"]
                )

                bad_action = turnout_mcp.handle_tool_call(
                    "turnout_ui_swarm_action",
                    {"swarm_id": sid, "action": "bogus"},
                )
                self.assertTrue(bad_action["isError"])
                self.assertEqual(
                    bad_action["structuredContent"]["error"]["code"],
                    "INVALID_ARGUMENT",
                )


if __name__ == "__main__":
    unittest.main()
