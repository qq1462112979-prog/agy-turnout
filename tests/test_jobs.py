import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from server import adapters, config, jobs
from server.config import TurnoutError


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

    def test_full_prompt_persistence_list_and_ui_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            work = Path(tmp) / "work"
            work.mkdir()
            self._write_cfg(data)

            fake_plan = adapters.CommandPlan(
                backend="dsh",
                backend_type="dsh",
                model="",
                argv=[sys.executable, "-c", "print('prompt persisted')"],
                resolved_command=sys.executable,
            )
            captured: dict = {}

            def _fake_build(name, bcfg, **kwargs):
                captured.update(kwargs)
                return fake_plan

            with mock.patch("server.jobs.build_command", side_effect=_fake_build):
                with mock.patch("server.jobs.select_backend", return_value=("dsh", {"env_passthrough": []})):
                    res = jobs.start_job(
                        str(work),
                        "inspect prompt persistence",
                        mode="ro",
                        wait_sec=10,
                        data_dir=data,
                        task_type="explore",
                        files=["server/jobs.py", "tests/test_jobs.py"],
                        context="context payload",
                        verify="python -m unittest",
                    )
            self.assertEqual(res["status"], "completed")
            assembled = captured.get("prompt") or ""
            self.assertIn("inspect prompt persistence", assembled)
            self.assertIn("server/jobs.py", assembled)

            detailed = jobs.get_job_status(res["job_id"], include_details=True, data_dir=data)
            self.assertEqual(detailed["prompt"], "inspect prompt persistence")
            self.assertEqual(detailed["assembled_prompt"], assembled)
            self.assertEqual(detailed["prompt_files"], ["server/jobs.py", "tests/test_jobs.py"])
            self.assertEqual(detailed["prompt_context"], "context payload")
            self.assertEqual(detailed["prompt_verify"], "python -m unittest")
            self.assertTrue(detailed["has_full_prompt"])
            self.assertTrue(detailed["prompt_preview"].startswith("inspect prompt persistence"))

            light = jobs.get_job_status(res["job_id"], data_dir=data)
            for key in ("prompt", "assembled_prompt", "prompt_files", "prompt_context", "prompt_verify"):
                self.assertNotIn(key, light)
            self.assertTrue(light["has_full_prompt"])
            self.assertEqual(light["prompt_preview"], detailed["prompt_preview"])

            listed = jobs.list_jobs(data_dir=data)
            self.assertEqual(len(listed), 1)
            item = listed[0]
            for key in ("prompt", "assembled_prompt", "prompt_files", "prompt_context", "prompt_verify"):
                self.assertNotIn(key, item)
            self.assertTrue(item.get("has_full_prompt"))
            self.assertEqual(item.get("prompt_preview"), detailed["prompt_preview"])

            from server import turnout_mcp

            with mock.patch.dict(os.environ, {"AGY_TURNOUT_DATA_DIR": str(data)}, clear=False):
                state = turnout_mcp._ui_state(job_id=res["job_id"])
            selected = state["selected"]
            self.assertIsNotNone(selected)
            assert selected is not None
            self.assertEqual(selected["prompt"], "inspect prompt persistence")
            self.assertEqual(selected["assembled_prompt"], assembled)
            self.assertEqual(selected["prompt_files"], ["server/jobs.py", "tests/test_jobs.py"])
            self.assertEqual(selected["prompt_context"], "context payload")
            self.assertEqual(selected["prompt_verify"], "python -m unittest")
            ui_item = next(j for j in state["jobs"] if j["job_id"] == res["job_id"])
            for key in ("prompt", "assembled_prompt", "prompt_files", "prompt_context", "prompt_verify"):
                self.assertNotIn(key, ui_item)
            self.assertTrue(ui_item.get("has_full_prompt"))
            self.assertTrue(ui_item.get("prompt_preview"))

    def test_running_job_summary_empty_and_activity_populated(self) -> None:
        import time

        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            work = Path(tmp) / "work"
            work.mkdir()
            self._write_cfg(data)

            script = (
                "import json, time\n"
                "def emit(e):\n"
                "    print(json.dumps(e), flush=True)\n"
                "emit({'type': 'status', 'phase': 'step_start'})\n"
                "time.sleep(0.3)\n"
                "emit({'type': 'thinking', 'text': 'analyzing files'})\n"
                "time.sleep(1.8)\n"
                "emit({'type': 'tool_call', 'name': 'read', 'arguments': {'file_path': 'server/jobs.py'}})\n"
                "time.sleep(30)\n"
            )
            fake_plan = adapters.CommandPlan(
                backend="dsh",
                backend_type="dsh",
                model="",
                argv=[sys.executable, "-c", script],
                resolved_command=sys.executable,
            )
            job_id = None
            try:
                with mock.patch("server.jobs.build_command", return_value=fake_plan):
                    with mock.patch("server.jobs.select_backend", return_value=("dsh", {"env_passthrough": []})):
                        res = jobs.start_job(str(work), "long running task", mode="ro", wait_sec=0, data_dir=data)
                job_id = res["job_id"]
                self.assertEqual(res["status"], "running")
                self.assertEqual(res["summary"], "")

                status = jobs.get_job_status(job_id, data_dir=data)
                deadline = time.monotonic() + 8.0
                while time.monotonic() < deadline:
                    status = jobs.get_job_status(job_id, data_dir=data)
                    if (
                        status["current_activity"] == "调用工具：read"
                        and len(status["recent_activities"]) >= 3
                    ):
                        break
                    time.sleep(0.1)

                self.assertEqual(status["status"], "running")
                self.assertEqual(status["summary"], "")
                self.assertEqual(status["current_activity"], "调用工具：read")
                kinds = [entry.get("kind") for entry in status["recent_activities"]]
                self.assertEqual(kinds[:3], ["step", "thinking", "tool"])
                tool_entry = status["recent_activities"][2]
                self.assertEqual(tool_entry.get("title"), "调用工具：read")
                self.assertEqual(tool_entry.get("detail"), "server/jobs.py")
                log_text = Path(status["log_path"]).read_text(encoding="utf-8")
                self.assertIn("step_start", log_text)
                self.assertNotIn("step_start", status["summary"])
            finally:
                if job_id:
                    current = jobs.load_job(job_id, data_dir=data)
                    if current.get("status") == "running":
                        jobs.stop_job(job_id, data_dir=data)

    def test_list_backend_models_resolves_default_dynamically(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            cfg = {
                "version": 1,
                "default_backend": "auto",
                "priority": ["alpha"],
                "limits": {"max_summary_chars": 1500},
                "backends": {
                    "alpha": {
                        "enabled": False,
                        "type": "dsh",
                        "command": sys.executable,
                        "profile": "",
                        "extra_args": [],
                    },
                    "beta": {
                        "enabled": True,
                        "type": "dsh",
                        "command": sys.executable,
                        "profile": "",
                        "extra_args": [],
                    },
                },
            }
            config.save_config(cfg, data)
            calls: list[str] = []

            def _fake_list_models(backend, bcfg, env=None):
                calls.append(backend)
                return {"backend": backend, "models": []}

            with mock.patch("server.adapters.list_models_for_backend", side_effect=_fake_list_models):
                r_none = config.list_backend_models(None, data_dir=data)
                r_auto = config.list_backend_models("auto", data_dir=data)
            self.assertEqual(calls, ["beta", "beta"])
            self.assertEqual(r_none["backend"], "beta")
            self.assertEqual(r_auto["backend"], "beta")

            cfg["default_backend"] = "alpha"
            config.save_config(cfg, data)
            calls.clear()
            with mock.patch("server.adapters.list_models_for_backend", side_effect=_fake_list_models):
                r_default = config.list_backend_models(None, data_dir=data)
            self.assertEqual(calls, ["alpha"])
            self.assertEqual(r_default["backend"], "alpha")

    def test_summary_defaults_and_status_tail_chars_upper_bound(self) -> None:
        self.assertEqual(config.DEFAULT_CONFIG["limits"]["max_summary_chars"], 4000)
        self.assertIn("Return <= 2500 chars", config.TASK_TYPE_OUTPUT_PROTOCOLS["explore"])
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            jobs.save_job(
                {
                    "job_id": "job_summary_defaults",
                    "status": "completed",
                    "summary": "S" * 10000,
                    "log_path": str(data / "job_summary_defaults.log"),
                    "changed_files": [],
                },
                data_dir=data,
            )
            status = jobs.get_job_status("job_summary_defaults", tail_chars=8000, data_dir=data)
            self.assertLessEqual(len(status["summary"]), 8000)
            self.assertGreater(len(status["summary"]), 4000)

    def test_completed_job_tps_and_ui_vs_llm_summary_bounds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            work = Path(tmp) / "work"
            work.mkdir()
            self._write_cfg(data)

            script = (
                "import json\n"
                "print(json.dumps({'type': 'status', 'phase': 'step_end', 'usage': "
                "{'inputTokens': 100, 'outputTokens': 200, 'reasoningTokens': 100}}), flush=True)\n"
                "print(json.dumps({'type': 'final', 'sessionId': 'ses_tps', 'text': 'X' * 15000}), flush=True)\n"
            )
            fake_plan = adapters.CommandPlan(
                backend="dsh",
                backend_type="dsh",
                model="",
                argv=[sys.executable, "-c", script],
                resolved_command=sys.executable,
            )
            with mock.patch("server.jobs.build_command", return_value=fake_plan):
                with mock.patch("server.jobs.select_backend", return_value=("dsh", {"env_passthrough": []})):
                    res = jobs.start_job(str(work), "tps and summary bounds", mode="ro", wait_sec=10, data_dir=data)

            self.assertEqual(res["status"], "completed")
            self.assertEqual(res["session_id"], "ses_tps")
            duration_ms = res["duration_ms"]
            self.assertIsInstance(duration_ms, int)
            assert duration_ms is not None
            self.assertGreater(duration_ms, 0)
            expected_tps = round((200 + 100) / (duration_ms / 1000.0), 1)
            self.assertEqual(res["usage"]["output_tps"], expected_tps)

            stored = jobs.load_job(res["job_id"], data_dir=data)
            stored_summary = stored["summary"]
            self.assertGreater(len(stored_summary), 1500)
            self.assertLessEqual(len(stored_summary), 12000)

            llm_status = jobs.get_job_status(res["job_id"], tail_chars=1500, data_dir=data)
            self.assertLessEqual(len(llm_status["summary"]), 1500)
            self.assertGreater(len(llm_status["summary"]), 1000)
            self.assertEqual(llm_status["usage"]["output_tps"], expected_tps)

            from server import turnout_mcp

            with mock.patch.dict(os.environ, {"AGY_TURNOUT_DATA_DIR": str(data)}, clear=False):
                state = turnout_mcp._ui_state(job_id=res["job_id"])
            selected = state["selected"]
            self.assertIsNotNone(selected)
            assert selected is not None
            self.assertEqual(selected["summary"], stored_summary)
            self.assertGreater(len(selected["summary"]), 1500)
            self.assertLessEqual(len(selected["summary"]), 12000)
            self.assertEqual(selected["usage"]["output_tps"], expected_tps)

    def test_tail_log_chunk_includes_structured_events(self) -> None:
        import json

        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            data.mkdir(parents=True)
            logs = config.logs_dir(data)
            logs.mkdir(parents=True, exist_ok=True)
            log = logs / "job_tail_events.log"
            raw = (
                "\n".join(
                    [
                        json.dumps({"type": "status", "phase": "step_start"}),
                        json.dumps({"type": "tool_call", "name": "read", "arguments": {"file_path": "a.py"}}),
                        json.dumps(
                            {
                                "type": "status",
                                "phase": "step_end",
                                "reason": "stop",
                                "usage": {"inputTokens": 10, "outputTokens": 5, "reasoningTokens": 2},
                            }
                        ),
                        json.dumps({"type": "final", "text": "FINAL"}),
                    ]
                )
                + "\n"
            )
            log.write_bytes(raw.encode("utf-8"))
            jobs.save_job(
                {
                    "job_id": "job_tail_events",
                    "status": "completed",
                    "backend": "dsh",
                    "backend_type": "dsh",
                    "log_path": str(log),
                },
                data_dir=data,
            )

            res = jobs.tail_log_chunk("job_tail_events", offset=0, data_dir=data)
            self.assertEqual(res["chunk"], raw)
            self.assertEqual(res["next_offset"], len(raw.encode("utf-8")))
            self.assertEqual(res["size"], len(raw.encode("utf-8")))
            self.assertTrue(res["eof"])
            events = res["events"]
            self.assertEqual(len(events), 4)
            expected_keys = {"index", "kind", "title", "detail", "step", "timestamp_ms", "tokens"}
            for event in events:
                self.assertEqual(set(event.keys()), expected_keys)
            self.assertEqual([e["index"] for e in events], [1, 2, 3, 4])
            self.assertEqual(
                (events[0]["kind"], events[0]["title"], events[0]["step"]),
                ("step", "步骤 1 · 开始推理", 1),
            )
            self.assertEqual(events[1]["kind"], "tool")
            self.assertEqual(events[1]["title"], "调用工具 · read")
            self.assertIn("a.py", events[1]["detail"])
            self.assertEqual(events[2]["title"], "步骤 1 完成")
            self.assertEqual(events[2]["tokens"], {"input": 10, "output": 5, "reasoning": 2})
            self.assertEqual(
                (events[3]["kind"], events[3]["title"], events[3]["detail"]),
                ("text", "最终回复", "FINAL"),
            )

            jobs.save_job(
                {
                    "job_id": "job_tail_missing",
                    "status": "running",
                    "backend": "dsh",
                    "log_path": str(logs / "missing.log"),
                },
                data_dir=data,
            )
            missing = jobs.tail_log_chunk("job_tail_missing", data_dir=data)
            self.assertEqual(missing["chunk"], "")
            self.assertEqual(missing["events"], [])

    def test_compact_job_text_emits_tps_and_report_required(self) -> None:
        from server import turnout_mcp

        base = {
            "job_id": "job_compact_1",
            "status": "completed",
            "backend": "dsh",
            "mode": "ro",
            "changed_files": [],
            "exit_code": 0,
            "duration_ms": 4000,
            "usage": {
                "input_tokens": 100,
                "output_tokens": 70,
                "reasoning_tokens": 30,
                "cost": 0.002,
                "output_tps": 25.0,
            },
            "summary": "all good",
        }
        ok_text = turnout_mcp._compact_job_text(base)
        self.assertIn("tps=25.0", ok_text)
        self.assertNotIn("report_required:", ok_text)

        failed = {
            **base,
            "status": "failed",
            "exit_code": 1,
            "error": {"code": "ADAPTER_ERROR", "message": "cli exited 1"},
            "summary": "",
        }
        failed_text = turnout_mcp._compact_job_text(failed)
        self.assertIn("tps=25.0", failed_text)
        self.assertIn("report_required: Explain this failed (ADAPTER_ERROR)", failed_text)

        timed_out = {
            **base,
            "status": "timed_out",
            "exit_code": None,
            "error": {"code": "TIMEOUT", "message": "hard timeout"},
            "summary": "",
        }
        timed_out_text = turnout_mcp._compact_job_text(timed_out)
        self.assertIn("tps=25.0", timed_out_text)
        self.assertIn("report_required: Explain this timed_out (TIMEOUT)", timed_out_text)

        warning = {
            **base,
            "status": "completed",
            "warning": "自动合入已跳过（CONFLICT），请手动应用。",
        }
        warning_text = turnout_mcp._compact_job_text(warning)
        self.assertIn("tps=25.0", warning_text)
        self.assertIn("warning: ", warning_text)
        self.assertIn("report_required: Explain this completed", warning_text)
        self.assertIn("CONFLICT", warning_text)

    def test_llm_step_idle_timeout_message_reports_effective_idle_seconds(self) -> None:
        import time

        class _OffsetTime:
            def __init__(self) -> None:
                self.offset = 0.0

            def monotonic(self) -> float:
                return time.monotonic() + self.offset

            def time(self) -> float:
                return time.time()

            def sleep(self, secs: float) -> None:
                time.sleep(secs)

        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            work = Path(tmp) / "work"
            work.mkdir()
            self._write_cfg(data)

            script = (
                "import time\n"
                "print('{\"type\":\"status\",\"phase\":\"step_start\"}', flush=True)\n"
                "time.sleep(30)\n"
            )
            fake_plan = adapters.CommandPlan(
                backend="dsh",
                backend_type="dsh",
                model="",
                argv=[sys.executable, "-c", script],
                resolved_command=sys.executable,
            )
            offset_time = _OffsetTime()
            job_id = None
            try:
                with mock.patch("server.jobs.time", offset_time):
                    with mock.patch("server.jobs.build_command", return_value=fake_plan):
                        with mock.patch("server.jobs.select_backend", return_value=("dsh", {"env_passthrough": []})):
                            res = jobs.start_job(
                                str(work),
                                "llm silent timeout",
                                mode="ro",
                                timeout_sec=300,
                                idle_timeout_sec=1,
                                wait_sec=0,
                                data_dir=data,
                            )
                    job_id = res["job_id"]
                    self.assertEqual(res["status"], "running")

                    deadline = time.monotonic() + 8.0
                    log_path = Path(res["log_path"])
                    while time.monotonic() < deadline:
                        if log_path.exists() and "step_start" in log_path.read_text(encoding="utf-8"):
                            break
                        time.sleep(0.05)
                    else:
                        self.fail("未观察到 step_start 流事件")
                    time.sleep(0.25)
                    # Jump fake monotonic clock past relaxed LLM-step idle threshold (150s)
                    # but below the hard timeout (300s).
                    offset_time.offset = 160.0

                    final = None
                    deadline = time.monotonic() + 8.0
                    while time.monotonic() < deadline:
                        final = jobs.load_job(job_id, data_dir=data)
                        if final.get("status") in jobs.TERMINAL_STATUSES:
                            break
                        time.sleep(0.05)
                    assert final is not None
                    self.assertEqual(final["status"], "timed_out")
                    self.assertEqual(final["timeout_reason"], "idle")
                    message = final["error"]["message"]
                    self.assertIn("150s", message)
                    self.assertNotIn("连续 1s", message)
            finally:
                if job_id:
                    current = jobs.load_job(job_id, data_dir=data)
                    if current.get("status") == "running":
                        jobs.stop_job(job_id, data_dir=data)

    def test_start_job_prep_failure_leaves_no_zombie_and_cleans_plan_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            work = Path(tmp) / "work"
            work.mkdir()
            self._write_cfg(data)

            temp_file = Path(tmp) / "prompt_tmp.txt"
            temp_file.write_text("tmp", encoding="utf-8")
            fake_plan = adapters.CommandPlan(
                backend="dsh",
                backend_type="dsh",
                model="",
                argv=[sys.executable, "-c", "print('never')"],
                resolved_command=sys.executable,
                cleanup_files=(str(temp_file),),
            )
            with mock.patch("server.jobs.build_command", return_value=fake_plan):
                with mock.patch("server.jobs.select_backend", return_value=("dsh", {"env_passthrough": []})):
                    with mock.patch("server.jobs.build_child_env", side_effect=RuntimeError("env boom")):
                        with self.assertRaises(TurnoutError) as ctx:
                            jobs.start_job(str(work), "prep fail", mode="ro", wait_sec=0, data_dir=data)
            self.assertEqual(ctx.exception.code, "ADAPTER_ERROR")
            self.assertFalse(temp_file.exists())
            self.assertEqual(jobs.list_jobs(data_dir=data), [])
            self.assertEqual(list(config.jobs_dir(data).glob("job_*.json")), [])

            temp_file2 = Path(tmp) / "prompt_tmp2.txt"
            temp_file2.write_text("tmp", encoding="utf-8")
            fake_plan2 = adapters.CommandPlan(
                backend="dsh",
                backend_type="dsh",
                model="",
                argv=[sys.executable, "-c", "print('never')"],
                resolved_command=sys.executable,
                cleanup_files=(str(temp_file2),),
            )
            with mock.patch("server.jobs.build_command", return_value=fake_plan2):
                with mock.patch("server.jobs.select_backend", return_value=("dsh", {"env_passthrough": []})):
                    with mock.patch(
                        "server.jobs.create_worktree",
                        side_effect=TurnoutError("WORKTREE_FAILED", "no worktree"),
                    ):
                        with self.assertRaises(TurnoutError) as ctx2:
                            jobs.start_job(
                                str(work),
                                "prep fail worktree",
                                mode="rw",
                                use_worktree=True,
                                wait_sec=0,
                                data_dir=data,
                            )
            self.assertEqual(ctx2.exception.code, "WORKTREE_FAILED")
            self.assertFalse(temp_file2.exists())
            self.assertEqual(jobs.list_jobs(data_dir=data), [])

    def test_monitor_reclaims_orphaned_job_and_clears_error(self) -> None:
        import time

        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            work = Path(tmp) / "work"
            work.mkdir()
            self._write_cfg(data)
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

            with mock.patch("server.jobs.parse_ndjson_summary", side_effect=_overwrite_orphan):
                with mock.patch("server.jobs.build_command", return_value=fake_plan):
                    with mock.patch("server.jobs.select_backend", return_value=("dsh", {"env_passthrough": []})):
                        res = jobs.start_job(
                            str(work), "reclaim orphan", mode="ro", wait_sec=10, data_dir=data
                        )
            self.assertEqual(res["status"], "completed")
            self.assertIsNone(res["error"])
            persisted = jobs.load_job(res["job_id"], data_dir=data)
            self.assertEqual(persisted["status"], "completed")
            self.assertIsNone(persisted.get("error"))

    def test_orphan_grace_clock_rollback_uses_monotonic_elapsed(self) -> None:
        import time

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            dead_proc = subprocess.Popen([sys.executable, "-c", "pass"], shell=False)
            dead_proc.wait(timeout=10)
            now_wall = time.time()
            now_mono = time.monotonic()
            job_id = "job_clock_rollback"
            jobs.save_job(
                {
                    "job_id": job_id,
                    "status": "running",
                    "pid": dead_proc.pid,
                    "monitor_pid": os.getpid(),
                    "created_at": now_wall,
                    "last_activity_at": now_wall - 10.0,
                    "changed_files": [],
                },
                data_dir=data,
            )
            job_path = jobs._job_path(job_id, data)
            os.utime(job_path, (now_wall - 10.0, now_wall - 10.0))
            job = jobs.load_job(job_id, data_dir=data)
            with mock.patch("server.jobs.time.time", return_value=now_wall - 1000.0):
                result = jobs._try_reconcile_orphaned_job(
                    job_id,
                    job,
                    {job_id: now_mono - 130.0},
                    now_mono,
                    orphan_grace_sec=0.05,
                    tail_chars=1500,
                    data_dir=data,
                )
            self.assertEqual(result["status"], "failed")
            self.assertEqual((result.get("error") or {}).get("code"), "ORPHANED_JOB")

            job_id2 = "job_clock_rollback_recent"
            jobs.save_job(
                {
                    "job_id": job_id2,
                    "status": "running",
                    "pid": dead_proc.pid,
                    "monitor_pid": os.getpid(),
                    "created_at": now_wall,
                    "last_activity_at": now_wall - 10.0,
                    "changed_files": [],
                },
                data_dir=data,
            )
            job_path2 = jobs._job_path(job_id2, data)
            os.utime(job_path2, (now_wall - 10.0, now_wall - 10.0))
            job2 = jobs.load_job(job_id2, data_dir=data)
            with mock.patch("server.jobs.time.time", return_value=now_wall - 1000.0):
                result2 = jobs._try_reconcile_orphaned_job(
                    job_id2,
                    job2,
                    {job_id2: now_mono - 10.0},
                    now_mono,
                    orphan_grace_sec=0.05,
                    tail_chars=1500,
                    data_dir=data,
                )
            self.assertEqual(result2["status"], "running")

    def test_external_stop_requested_preserves_changed_files(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            data.mkdir()
            self._init_git_repo(repo)
            fake_plan = adapters.CommandPlan(
                backend="dsh",
                backend_type="dsh",
                model="",
                argv=[
                    sys.executable,
                    "-c",
                    "from pathlib import Path; Path('hello.txt').write_text('v2\\n', encoding='utf-8'); print('done')",
                ],
                resolved_command=sys.executable,
            )

            def _mark_stop(log_path, **kwargs):
                jid = Path(str(log_path)).stem
                cur = jobs.load_job(jid, data_dir=data)
                cur["stop_requested"] = True
                jobs.save_job(cur, data_dir=data)
                return {
                    "summary": "final summary",
                    "session_id": None,
                    "usage": {"input_tokens": 2, "output_tokens": 5},
                }

            try:
                with mock.patch("server.jobs.parse_ndjson_summary", side_effect=_mark_stop):
                    with mock.patch("server.jobs.build_command", return_value=fake_plan):
                        with mock.patch("server.jobs.select_backend", return_value=("dsh", {"env_passthrough": []})):
                            res = jobs.start_job(
                                str(repo),
                                "write then external stop",
                                mode="rw",
                                use_worktree=True,
                                wait_sec=10,
                                data_dir=data,
                            )
                self.assertEqual(res["status"], "stopped")
                self.assertIsNone(res["error"])
                self.assertEqual(res["changed_files"], ["hello.txt"])
                self.assertEqual(res["summary"], "final summary")
                self.assertIsNotNone(res["usage"])
                persisted = jobs.load_job(res["job_id"], data_dir=data)
                self.assertEqual(persisted["status"], "stopped")
                self.assertEqual(persisted.get("changed_files"), ["hello.txt"])
                self.assertEqual((repo / "hello.txt").read_text(encoding="utf-8"), "v1\n")
            finally:
                from server.worktree import remove_worktree

                wt_root = config.worktrees_dir(data)
                if wt_root.exists():
                    for child in wt_root.iterdir():
                        if child.is_dir():
                            remove_worktree(repo, child, data_dir=data)

    def test_stream_heartbeat_does_not_overwrite_terminal_status(self) -> None:
        import threading
        import time

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            work = Path(tmp) / "work"
            work.mkdir()
            self._write_cfg(data)
            script = (
                "import time\n"
                "for i in range(9):\n"
                "    print(f'line {i}', flush=True)\n"
                "    time.sleep(0.25)\n"
            )
            fake_plan = adapters.CommandPlan(
                backend="dsh",
                backend_type="dsh",
                model="",
                argv=[sys.executable, "-c", script],
                resolved_command=sys.executable,
            )
            job_id = None
            try:
                with mock.patch("server.jobs.build_command", return_value=fake_plan):
                    with mock.patch("server.jobs.select_backend", return_value=("dsh", {"env_passthrough": []})):
                        res = jobs.start_job(
                            str(work), "heartbeat guard", mode="ro", wait_sec=0, data_dir=data
                        )
                job_id = res["job_id"]
                cur = jobs.load_job(job_id, data_dir=data)
                cur["status"] = "stopped"
                cur["current_activity"] = "terminal-marker"
                cur["steps_count"] = 99
                jobs.save_job(cur, data_dir=data)

                time.sleep(1.8)
                persisted = jobs.load_job(job_id, data_dir=data)
                self.assertEqual(persisted["status"], "stopped")
                self.assertEqual(persisted["current_activity"], "terminal-marker")
                self.assertEqual(persisted["steps_count"], 99)

                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    with jobs._LOCK:
                        thread = jobs._MONITOR_THREADS.get(job_id)
                    if thread is None or not thread.is_alive():
                        break
                    time.sleep(0.05)
            finally:
                if job_id:
                    cur = jobs.load_job(job_id, data_dir=data)
                    if cur.get("status") == "running":
                        jobs.stop_job(job_id, data_dir=data)

    def test_job_reads_retry_transient_permission_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            jobs.save_job(
                {
                    "job_id": "job_retry_read",
                    "status": "completed",
                    "created_at": 1.0,
                },
                data_dir=data,
            )
            original_read_text = Path.read_text
            attempts = {"count": 0}

            def _flaky_read_text(self_path, *args, **kwargs):
                attempts["count"] += 1
                if attempts["count"] <= 2:
                    raise PermissionError(13, "sharing violation")
                return original_read_text(self_path, *args, **kwargs)

            with mock.patch.object(Path, "read_text", _flaky_read_text):
                loaded = jobs.load_job("job_retry_read", data_dir=data)
                listed = jobs.list_jobs(data_dir=data)
            self.assertEqual(loaded["status"], "completed")
            self.assertEqual(len(listed), 1)
            self.assertGreaterEqual(attempts["count"], 3)


if __name__ == "__main__":
    unittest.main()
