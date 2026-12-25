import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from server import adapters, config, jobs
from server.config import TurnoutError
from server.worktree import create_worktree, remove_worktree, sync_worktree_to_base


class TestJobs(unittest.TestCase):
    def setUp(self) -> None:
        depth_env = mock.patch.dict(os.environ, {}, clear=False)
        depth_env.start()
        os.environ.pop("AGY_TURNOUT_DEPTH", None)
        self.addCleanup(depth_env.stop)

    def _write_cfg(
        self,
        data_dir: Path,
        *,
        warm_session_ttl_min: int | None = None,
        swarm: dict | None = None,
    ) -> None:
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
        if warm_session_ttl_min is not None:
            cfg["backends"]["dsh"]["warm_session_ttl_min"] = warm_session_ttl_min
        if swarm is not None:
            cfg["swarm"] = swarm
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

    def _run_script_job(
        self,
        cwd: Path,
        data_dir: Path,
        prompt: str,
        script: str,
        **kwargs: object,
    ) -> dict:
        fake_plan = adapters.CommandPlan(
            backend="dsh",
            backend_type="dsh",
            model="",
            argv=[sys.executable, "-c", script],
            resolved_command=sys.executable,
        )
        kwargs.setdefault("wait_sec", 10)
        with mock.patch("server.jobs.build_command", return_value=fake_plan):
            with mock.patch(
                "server.jobs.select_backend",
                return_value=("dsh", {"env_passthrough": []}),
            ):
                return jobs.start_job(str(cwd), prompt, data_dir=data_dir, **kwargs)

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

    def test_tail_log_chunk_large_log_preserves_all_steps_and_cache(self) -> None:
        import json

        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            data.mkdir(parents=True)
            logs = config.logs_dir(data)
            logs.mkdir(parents=True, exist_ok=True)
            log = logs / "job_tail_large.log"
            lines: list[str] = []
            padding = "X" * 5000
            for step in range(1, 26):
                lines.append(json.dumps({"type": "status", "phase": "step_start"}))
                lines.append(json.dumps({"type": "thinking", "text": f"thinking {step}"}))
                lines.append(
                    json.dumps({"type": "tool_call", "name": "read", "arguments": {"file_path": f"f{step}.py"}})
                )
                lines.append(json.dumps({"type": "tool_result", "name": "read", "result": f"ok {step}"}))
                for idx in range(5):
                    lines.append(json.dumps({"type": "text", "text": f"step {step} part {idx} {padding}"}))
                lines.append(json.dumps({"type": "status", "phase": "step_end", "reason": "stop"}))
            log.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
            self.assertGreater(log.stat().st_size, 600 * 1024)
            jobs.save_job(
                {
                    "job_id": "job_tail_large",
                    "status": "completed",
                    "backend": "dsh",
                    "backend_type": "dsh",
                    "log_path": str(log),
                },
                data_dir=data,
            )

            res = jobs.tail_log_chunk("job_tail_large", offset=0, limit_bytes=700000, data_dir=data)
            events = res["events"]
            self.assertLess(len(events), 250)
            self.assertGreater(len(events), 1)
            self.assertEqual(res["next_offset"], 262144)
            self.assertFalse(res["eof"])
            self.assertEqual([ev["index"] for ev in events], list(range(1, len(events) + 1)))
            self.assertFalse(any("终端输出" in ev["title"] for ev in events))
            steps = [ev["step"] for ev in events if ev["step"] is not None]
            self.assertEqual(steps, sorted(steps))
            self.assertGreaterEqual(steps[0], 1)
            self.assertEqual(events[-1]["title"], "步骤 25 完成")
            self.assertEqual(events[-1]["step"], 25)

            first_title = events[0]["title"]
            events[0]["title"] = "MUTATED"
            cached = jobs.tail_log_chunk("job_tail_large", offset=0, limit_bytes=700000, data_dir=data)
            self.assertEqual(cached["events"][0]["title"], first_title)
            self.assertTrue(any(key[0] == str(log) for key in jobs._LOG_EVENTS_CACHE))

            with log.open("a", encoding="utf-8", newline="") as fh:
                fh.write(json.dumps({"type": "status", "phase": "step_start"}) + "\n")
            grown = jobs.tail_log_chunk("job_tail_large", offset=0, limit_bytes=700000, data_dir=data)
            self.assertEqual(grown["events"][-1]["title"], "步骤 26 · 开始推理")
            self.assertEqual(grown["events"][-1]["step"], 26)
            self.assertEqual(grown["events"][-1]["index"], len(grown["events"]))

            secret_log = logs / "job_tail_secret.log"
            secret_log.write_text(
                json.dumps({"type": "text", "text": "token sk-abcdefghijklmnop"}) + "\n",
                encoding="utf-8",
            )
            jobs.save_job(
                {
                    "job_id": "job_tail_secret",
                    "status": "completed",
                    "backend": "dsh",
                    "backend_type": "dsh",
                    "log_path": str(secret_log),
                },
                data_dir=data,
            )
            secret_res = jobs.tail_log_chunk("job_tail_secret", data_dir=data)
            self.assertEqual(secret_res["events"][0]["title"], "助手输出")
            self.assertTrue(any(key[0] == str(secret_log) for key in jobs._LOG_EVENTS_CACHE))
            jobs._sanitize_log_in_place(secret_log)
            self.assertFalse(any(key[0] == str(secret_log) for key in jobs._LOG_EVENTS_CACHE))
            self.assertNotIn("sk-abcdefghijklmnop", secret_log.read_text(encoding="utf-8"))

    def test_tail_log_chunk_bounds_huge_event_payload(self) -> None:
        import json

        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            data.mkdir(parents=True)
            logs = config.logs_dir(data)
            logs.mkdir(parents=True, exist_ok=True)
            log = logs / "job_tail_huge_events.log"
            detail = "Y" * 10000
            lines: list[str] = []
            for step in range(1, 101):
                lines.append(json.dumps({"type": "status", "phase": "step_start"}))
                lines.append(json.dumps({"type": "text", "text": f"step {step} {detail}"}))
            raw = ("\n".join(lines) + "\n").encode("utf-8")
            self.assertGreater(len(raw), 1_000_000)
            log.write_bytes(raw)
            jobs.save_job(
                {
                    "job_id": "job_tail_huge",
                    "status": "completed",
                    "backend": "dsh",
                    "backend_type": "dsh",
                    "log_path": str(log),
                },
                data_dir=data,
            )

            res = jobs.tail_log_chunk("job_tail_huge", offset=0, data_dir=data)
            serialized = json.dumps(res, ensure_ascii=False)
            self.assertLess(len(serialized.encode("utf-8")), 600_000)
            events = res["events"]
            self.assertGreater(len(events), 1)
            self.assertLess(len(events), 200)
            self.assertEqual([ev["index"] for ev in events], list(range(1, len(events) + 1)))
            self.assertGreater(events[0]["step"], 1)
            self.assertEqual(events[-2]["title"], "步骤 100 · 开始推理")
            self.assertEqual(events[-2]["step"], 100)
            self.assertEqual(events[-1]["title"], "助手输出")
            self.assertEqual(events[-1]["step"], 100)
            self.assertEqual(events[-1]["detail"], f"step 100 {detail}")

    def test_tail_log_chunk_growing_log_reuses_single_cache_key(self) -> None:
        import json

        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            data.mkdir(parents=True)
            logs = config.logs_dir(data)
            logs.mkdir(parents=True, exist_ok=True)
            log = logs / "job_tail_growing.log"
            log.write_text(json.dumps({"type": "status", "phase": "step_start"}) + "\n", encoding="utf-8")
            jobs.save_job(
                {
                    "job_id": "job_tail_growing",
                    "status": "running",
                    "backend": "dsh",
                    "backend_type": "dsh",
                    "log_path": str(log),
                },
                data_dir=data,
            )
            expected_key = (str(log), 2000)

            for step in range(1, 7):
                if step > 1:
                    with log.open("a", encoding="utf-8", newline="") as fh:
                        fh.write(json.dumps({"type": "status", "phase": "step_start"}) + "\n")
                res = jobs.tail_log_chunk("job_tail_growing", offset=0, data_dir=data)
                self.assertEqual(res["events"][-1]["step"], step)
                matching = [key for key in jobs._LOG_EVENTS_CACHE if key[0] == str(log)]
                self.assertEqual(matching, [expected_key])
                self.assertIn(expected_key, jobs._LOG_EVENTS_CACHE)
                self.assertEqual(jobs._LOG_EVENTS_CACHE[expected_key][0], log.stat().st_size)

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


    def test_rw_applied_to_rw_reuses_worktree_syncs_in_place_and_keeps_undo(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            repo = base / "repo"
            self._write_cfg(data)
            self._init_git_repo(repo)

            rw1_script = (
                "from pathlib import Path\n"
                "Path('hello.txt').write_bytes(b'rw1\\n')\n"
                "Path('rw1.txt').write_bytes(b'rw1 new\\n')\n"
                "print('done')\n"
            )
            rw1 = self._run_script_job(
                repo,
                data,
                "rw1 edit",
                rw1_script,
                mode="rw",
                session_id="ses_rw_chain",
            )
            self.assertEqual(rw1["status"], "completed")
            rw1_job = jobs.load_job(rw1["job_id"], data_dir=data)
            wt_path = Path(str(rw1_job["worktree_path"]))
            self.assertEqual(rw1_job["changed_files"], ["hello.txt", "rw1.txt"])

            applied1 = jobs.apply_job(rw1["job_id"], data_dir=data)
            self.assertEqual(applied1["status"], "applied")
            self.assertEqual((repo / "hello.txt").read_bytes(), b"rw1\n")
            self.assertTrue((repo / "rw1.txt").exists())

            # Main workspace changes after RW1 apply must be captured by the fresh baseline.
            (repo / "main_only.txt").write_bytes(b"main only\n")
            rw2_script = (
                "from pathlib import Path\n"
                "assert Path('hello.txt').read_bytes() == b'rw1\\n'\n"
                "assert Path('rw1.txt').read_bytes() == b'rw1 new\\n'\n"
                "assert Path('main_only.txt').read_bytes() == b'main only\\n'\n"
                "Path('rw2.txt').write_bytes(b'rw2 new\\n')\n"
                "print('done')\n"
            )
            rw2 = self._run_script_job(
                repo,
                data,
                "rw2 incremental edit",
                rw2_script,
                mode="rw",
                session_id="ses_rw_chain",
            )
            self.assertEqual(rw2["status"], "completed", rw2.get("error"))
            rw2_job = jobs.load_job(rw2["job_id"], data_dir=data)
            self.assertEqual(
                Path(str(rw2_job["worktree_path"])).resolve(), wt_path.resolve()
            )
            self.assertEqual(rw2_job["reused_worktree_from"], rw1["job_id"])
            self.assertEqual(rw2_job["changed_files"], ["rw2.txt"])
            self.assertNotEqual(rw2_job["base_commit"], rw1_job["base_commit"])
            self.assertEqual(
                jobs.load_job(rw1["job_id"], data_dir=data)["worktree_handed_off_to"],
                rw2["job_id"],
            )

            applied2 = jobs.apply_job(rw2["job_id"], data_dir=data)
            self.assertEqual(applied2["status"], "applied")
            self.assertEqual((repo / "rw2.txt").read_bytes(), b"rw2 new\n")

            # RW1 undo still restores RW1's raw-byte snapshot, untouched by worktree reuse.
            undone1 = jobs.undo_job(rw1["job_id"], data_dir=data)
            self.assertEqual(undone1["status"], "reverted")
            self.assertEqual((repo / "hello.txt").read_bytes(), b"v1\n")
            self.assertFalse((repo / "rw1.txt").exists())
            self.assertTrue((repo / "main_only.txt").exists())
            self.assertTrue((repo / "rw2.txt").exists())

            # RW1 was handed off and then reverted: it must never double-apply RW2's worktree.
            with self.assertRaises(TurnoutError) as ctx:
                jobs.apply_job(rw1["job_id"], data_dir=data)
            self.assertEqual(ctx.exception.code, "INVALID_STATE")

    def test_rw_completed_review_mode_hands_off_worktree_and_blocks_prior_apply(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            repo = base / "repo"
            self._write_cfg(data)
            self._init_git_repo(repo)

            rw1_script = (
                "from pathlib import Path\n"
                "Path('hello.txt').write_bytes(b'review edit\\n')\n"
                "Path('rw1_new.txt').write_bytes(b'review new\\n')\n"
                "print('done')\n"
            )
            rw1 = self._run_script_job(
                repo,
                data,
                "rw1 review edit",
                rw1_script,
                mode="rw",
                session_id="ses_rw_handoff",
            )
            self.assertEqual(rw1["status"], "completed")
            rw1_job = jobs.load_job(rw1["job_id"], data_dir=data)
            wt_path = Path(str(rw1_job["worktree_path"]))
            base1 = rw1_job["base_commit"]
            self.assertFalse(rw1_job.get("worktree_handed_off_to"))

            rw2_script = (
                "from pathlib import Path\n"
                "assert Path('hello.txt').read_bytes() == b'review edit\\n'\n"
                "assert Path('rw1_new.txt').read_bytes() == b'review new\\n'\n"
                "Path('rw2.txt').write_bytes(b'rw2 after review\\n')\n"
                "print('done')\n"
            )
            rw2 = self._run_script_job(
                repo,
                data,
                "rw2 continue review",
                rw2_script,
                mode="rw",
                session_id="ses_rw_handoff",
            )
            self.assertEqual(rw2["status"], "completed", rw2.get("error"))
            rw2_job = jobs.load_job(rw2["job_id"], data_dir=data)
            self.assertEqual(
                Path(str(rw2_job["worktree_path"])).resolve(), wt_path.resolve()
            )
            self.assertEqual(rw2_job["base_commit"], base1)
            self.assertEqual(rw2_job["reused_worktree_from"], rw1["job_id"])
            self.assertEqual(
                sorted(rw2_job["changed_files"]),
                ["hello.txt", "rw1_new.txt", "rw2.txt"],
            )
            rw1_after = jobs.load_job(rw1["job_id"], data_dir=data)
            self.assertEqual(rw1_after["worktree_handed_off_to"], rw2["job_id"])

            with self.assertRaises(TurnoutError) as ctx:
                jobs.apply_job(rw1["job_id"], data_dir=data)
            self.assertEqual(ctx.exception.code, "INVALID_STATE")

            applied2 = jobs.apply_job(rw2["job_id"], data_dir=data)
            self.assertEqual(applied2["status"], "applied")
            self.assertEqual(
                sorted(applied2["applied"]), ["hello.txt", "rw1_new.txt", "rw2.txt"]
            )
            self.assertEqual((repo / "hello.txt").read_bytes(), b"review edit\n")
            self.assertEqual((repo / "rw1_new.txt").read_bytes(), b"review new\n")
            self.assertEqual((repo / "rw2.txt").read_bytes(), b"rw2 after review\n")

            undone2 = jobs.undo_job(rw2["job_id"], data_dir=data)
            self.assertEqual(undone2["status"], "reverted")
            self.assertEqual((repo / "hello.txt").read_bytes(), b"v1\n")
            self.assertFalse((repo / "rw1_new.txt").exists())
            self.assertFalse((repo / "rw2.txt").exists())

    def test_rw_deleted_or_discarded_prior_worktree_fails_fast_without_new_worktree(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            repo = base / "repo"
            self._write_cfg(data)
            self._init_git_repo(repo)
            wt_root = config.worktrees_dir(data)
            jobs_dir = config.jobs_dir(data)

            rw_deleted = self._run_script_job(
                repo,
                data,
                "rw deleted prior",
                "print('done')",
                mode="rw",
                session_id="ses_rw_deleted",
            )
            rw_deleted_job = jobs.load_job(rw_deleted["job_id"], data_dir=data)
            deleted_wt = Path(str(rw_deleted_job["worktree_path"]))
            remove_worktree(repo, deleted_wt, data_dir=data)
            self.assertFalse(deleted_wt.exists())
            jobs_before = {p.name for p in jobs_dir.glob("job_*.json")}
            wts_before = {p.name for p in wt_root.iterdir()}
            with self.assertRaises(TurnoutError) as ctx_deleted:
                self._run_script_job(
                    repo,
                    data,
                    "rw2 after deleted",
                    "print('should not launch')",
                    mode="rw",
                    session_id="ses_rw_deleted",
                )
            self.assertEqual(ctx_deleted.exception.code, "INVALID_STATE")
            self.assertIn("Worktree", ctx_deleted.exception.message)
            self.assertEqual({p.name for p in jobs_dir.glob("job_*.json")}, jobs_before)
            self.assertEqual({p.name for p in wt_root.iterdir()}, wts_before)

            rw_discarded = self._run_script_job(
                repo,
                data,
                "rw discarded prior",
                "print('done')",
                mode="rw",
                session_id="ses_rw_discarded",
            )
            rw_discarded_job = jobs.load_job(rw_discarded["job_id"], data_dir=data)
            discarded_wt = Path(str(rw_discarded_job["worktree_path"]))
            discarded = jobs.discard_job(rw_discarded["job_id"], data_dir=data)
            self.assertEqual(discarded["status"], "discarded")
            self.assertFalse(discarded_wt.exists())
            jobs_before = {p.name for p in jobs_dir.glob("job_*.json")}
            wts_before = {p.name for p in wt_root.iterdir()}
            with self.assertRaises(TurnoutError) as ctx_discarded:
                self._run_script_job(
                    repo,
                    data,
                    "rw2 after discard",
                    "print('should not launch')",
                    mode="rw",
                    session_id="ses_rw_discarded",
                )
            self.assertEqual(ctx_discarded.exception.code, "INVALID_STATE")
            self.assertIn("Worktree", ctx_discarded.exception.message)
            self.assertEqual({p.name for p in jobs_dir.glob("job_*.json")}, jobs_before)
            self.assertEqual({p.name for p in wt_root.iterdir()}, wts_before)

    def test_rw_dirty_terminal_prior_rejected_and_sync_boundary_checked(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            repo = base / "repo"
            self._write_cfg(data)
            self._init_git_repo(repo)

            rw1 = self._run_script_job(
                repo,
                data,
                "rw1 dirty stopped",
                "from pathlib import Path; Path('hello.txt').write_bytes(b'partial\\n'); print('done')",
                mode="rw",
                session_id="ses_rw_dirty_stopped",
            )
            rw1_job = jobs.load_job(rw1["job_id"], data_dir=data)
            wt_path = Path(str(rw1_job["worktree_path"]))
            rw1_job["status"] = "stopped"
            jobs.save_job(rw1_job, data_dir=data)
            with self.assertRaises(TurnoutError) as ctx_dirty:
                self._run_script_job(
                    repo,
                    data,
                    "rw2 after dirty stop",
                    "print('should not launch')",
                    mode="rw",
                    session_id="ses_rw_dirty_stopped",
                )
            self.assertEqual(ctx_dirty.exception.code, "INVALID_STATE")
            self.assertEqual((repo / "hello.txt").read_bytes(), b"v1\n")
            self.assertFalse((repo / "partial.txt").exists())

            # Direct sync must refuse the main repo, external dirs, and foreign worktrees.
            outside = base / "outside"
            outside.mkdir()
            (outside / "keep.txt").write_bytes(b"keep\n")
            for target in (repo, outside):
                with self.assertRaises(TurnoutError) as ctx_unsafe:
                    sync_worktree_to_base(target, repo, "head", data_dir=data)
                self.assertEqual(ctx_unsafe.exception.code, "WORKTREE_ERROR")
            self.assertEqual((repo / "hello.txt").read_bytes(), b"v1\n")
            self.assertTrue((outside / "keep.txt").exists())

            foreign_repo = base / "foreign_repo"
            self._init_git_repo(foreign_repo)
            foreign = create_worktree("job_foreign_sync", foreign_repo, data_dir=data)
            foreign_wt = Path(str(foreign["worktree_path"]))
            (foreign_wt / "hello.txt").write_bytes(b"foreign dirty\n")
            with self.assertRaises(TurnoutError) as ctx_foreign:
                sync_worktree_to_base(foreign_wt, repo, "head", data_dir=data)
            self.assertEqual(ctx_foreign.exception.code, "WORKTREE_ERROR")
            self.assertEqual((foreign_wt / "hello.txt").read_bytes(), b"foreign dirty\n")

            # Sync the valid RW1 worktree in place to HEAD, dropping its stale diff.
            (repo / "hello.txt").write_bytes(b"current main\n")
            new_base = sync_worktree_to_base(wt_path, repo, "workspace", data_dir=data)
            self.assertNotEqual(new_base, rw1_job["base_commit"])
            self.assertEqual((wt_path / "hello.txt").read_bytes(), b"current main\n")
            self.assertEqual((repo / "hello.txt").read_bytes(), b"current main\n")
            self.assertTrue(wt_path.exists())

            # Rejected dirty stopped prior was not handed off.
            self.assertFalse(
                jobs.load_job(rw1["job_id"], data_dir=data).get("worktree_handed_off_to")
            )

    def _save_warm_job(self, data: Path, **overrides: object) -> dict:
        import time

        now = time.time()
        session_id = str(overrides.get("session_id", "ses_warm"))
        job: dict = {
            "job_id": f"job_warm_{session_id}",
            "status": "completed",
            "backend": "dsh",
            "model": "m1",
            "mode": "ro",
            "session_id": session_id,
            "conversation_id": "conv1",
            "repo_root": None,
            "worktree_path": None,
            "prompt_files": ["hello.txt"],
            "changed_files": [],
            "steps_count": 3,
            "usage": {"output_tokens": 1000, "reasoning_tokens": 100},
            "created_at": now - 900,
            "finished_at": now - 900,
            "log_path": str(data / "logs" / "dummy.log"),
        }
        job.update(overrides)
        jobs.save_job(job, data_dir=data)
        return job

    def test_auto_candidate_warm_ttl_window_and_expired_miss(self) -> None:
        import time

        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            now = time.time()
            self._save_warm_job(
                data,
                session_id="ses_warm",
                created_at=now - 16 * 60,
                finished_at=now - 15 * 60,
            )
            kwargs = dict(
                conversation_id="conv1",
                repo_root=None,
                target_files=["hello.txt"],
                target_backend="dsh",
                target_model="m1",
                mode="ro",
                use_worktree=False,
            )
            self.assertEqual(
                jobs._resolve_auto_session_candidate(data, now_ts=now, **kwargs),
                "ses_warm",
            )
            self.assertIsNone(
                jobs._resolve_auto_session_candidate(
                    data, now_ts=now + 10 * 60, **kwargs
                )
            )

    def test_auto_candidate_requires_files_and_prefers_subset_overlap(self) -> None:
        import time

        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            now = time.time()
            self._save_warm_job(
                data,
                job_id="job_partial",
                session_id="ses_partial",
                prompt_files=["a.py", "x.py"],
                created_at=now - 70,
                finished_at=now - 60,
            )
            self._save_warm_job(
                data,
                job_id="job_subset",
                session_id="ses_subset",
                prompt_files=["a.py", "b.py", "c.py"],
                created_at=now - 610,
                finished_at=now - 600,
            )
            kwargs = dict(
                conversation_id="conv1",
                repo_root=None,
                target_backend="dsh",
                target_model="m1",
                mode="ro",
                use_worktree=False,
                now_ts=now,
            )
            self.assertIsNone(
                jobs._resolve_auto_session_candidate(data, target_files=[], **kwargs)
            )
            self.assertIsNone(
                jobs._resolve_auto_session_candidate(data, target_files=None, **kwargs)
            )
            self.assertIsNone(
                jobs._resolve_auto_session_candidate(
                    data, target_files=["zzz.py"], **kwargs
                )
            )
            self.assertEqual(
                jobs._resolve_auto_session_candidate(
                    data, target_files=["a.py", "b.py"], **kwargs
                ),
                "ses_subset",
            )
            self.assertEqual(
                jobs._resolve_auto_session_candidate(
                    data, target_files=["a.py"], **kwargs
                ),
                "ses_partial",
            )
            self.assertEqual(
                jobs._resolve_auto_session_candidate(
                    data, target_files=["a.py", "b.py", "zzz.py"], **kwargs
                ),
                "ses_subset",
            )

    def test_auto_candidate_rejects_unhealthy_busy_handed_off_mismatched_and_bloated(
        self,
    ) -> None:
        import time

        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            now = time.time()
            kwargs = dict(
                conversation_id="conv1",
                repo_root=None,
                target_files=["hello.txt"],
                target_backend="dsh",
                target_model="m1",
                mode="ro",
                use_worktree=False,
                now_ts=now,
            )
            for idx, status in enumerate(
                ("failed", "timed_out", "stopped", "reverted", "discarded")
            ):
                self._save_warm_job(
                    data,
                    job_id=f"job_bad_status_{idx}",
                    session_id=f"ses_bad_{idx}",
                    status=status,
                    finished_at=now - 10,
                )
            self.assertIsNone(
                jobs._resolve_auto_session_candidate(data, **kwargs)
            )
            self._save_warm_job(
                data,
                job_id="job_handed_off",
                session_id="ses_handed_off",
                worktree_handed_off_to="job_new_owner",
                finished_at=now - 10,
            )
            self.assertIsNone(
                jobs._resolve_auto_session_candidate(data, **kwargs)
            )
            self._save_warm_job(
                data,
                job_id="job_busy_cand",
                session_id="ses_busy",
                finished_at=now - 10,
            )
            self._save_warm_job(
                data,
                job_id="job_busy_runner",
                session_id="ses_busy",
                status="running",
                finished_at=None,
            )
            self.assertIsNone(
                jobs._resolve_auto_session_candidate(data, **kwargs)
            )
            self._save_warm_job(
                data,
                job_id="job_busy_q_cand",
                session_id="ses_busy_q",
                finished_at=now - 10,
            )
            self._save_warm_job(
                data,
                job_id="job_busy_queued",
                session_id=None,
                status="queued",
                finished_at=None,
                launch_spec={"session_id": "ses_busy_q"},
            )
            self.assertIsNone(
                jobs._resolve_auto_session_candidate(data, **kwargs)
            )
            self._save_warm_job(
                data,
                job_id="job_wrong_backend",
                session_id="ses_wrong_backend",
                backend="other",
                finished_at=now - 10,
            )
            self.assertIsNone(
                jobs._resolve_auto_session_candidate(data, **kwargs)
            )
            self._save_warm_job(
                data,
                job_id="job_wrong_model",
                session_id="ses_wrong_model",
                model="m2",
                finished_at=now - 10,
            )
            self.assertIsNone(
                jobs._resolve_auto_session_candidate(data, **kwargs)
            )
            self._save_warm_job(
                data,
                job_id="job_wrong_conv",
                session_id="ses_wrong_conv",
                conversation_id="conv2",
                finished_at=now - 10,
            )
            self.assertIsNone(
                jobs._resolve_auto_session_candidate(data, **kwargs)
            )
            self._save_warm_job(
                data,
                job_id="job_too_many_steps",
                session_id="ses_too_many_steps",
                steps_count=26,
                finished_at=now - 10,
            )
            self.assertIsNone(
                jobs._resolve_auto_session_candidate(data, **kwargs)
            )
            self._save_warm_job(
                data,
                job_id="job_too_many_tokens",
                session_id="ses_too_many_tokens",
                usage={"output_tokens": 40000, "reasoning_tokens": 20001},
                finished_at=now - 10,
            )
            self.assertIsNone(
                jobs._resolve_auto_session_candidate(data, **kwargs)
            )
            self._save_warm_job(
                data,
                job_id="job_at_limit",
                session_id="ses_at_limit",
                steps_count=25,
                usage={"output_tokens": 50000, "reasoning_tokens": 10000},
                finished_at=now - 10,
            )
            self.assertEqual(
                jobs._resolve_auto_session_candidate(data, **kwargs),
                "ses_at_limit",
            )

    def test_start_job_auto_falls_back_to_fresh_and_never_passes_literal_auto(
        self,
    ) -> None:
        import time

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            repo = base / "repo"
            self._write_cfg(data)
            self._init_git_repo(repo)
            now = time.time()
            missing_wt = base / "missing_worktree"
            self._save_warm_job(
                data,
                job_id="job_missing_wt",
                session_id="ses_missing_wt",
                mode="rw",
                repo_root=str(repo),
                worktree_path=str(missing_wt),
                prompt_files=["hello.txt"],
                created_at=now - 40,
                finished_at=now - 30,
            )
            seen_session_ids: list[object] = []

            def _fake_build_command(*args, **kwargs):
                seen_session_ids.append(kwargs.get("session_id"))
                return adapters.CommandPlan(
                    backend="dsh",
                    backend_type="dsh",
                    model="",
                    argv=[sys.executable, "-c", "print('done')"],
                    resolved_command=sys.executable,
                )

            with mock.patch(
                "server.jobs.build_command", side_effect=_fake_build_command
            ):
                with mock.patch(
                    "server.jobs.select_backend",
                    return_value=("dsh", {"env_passthrough": []}),
                ):
                    res = jobs.start_job(
                        str(repo),
                        "auto fallback missing worktree",
                        mode="rw",
                        session_id="auto",
                        files=["hello.txt"],
                        wait_sec=10,
                        data_dir=data,
                    )
                    res_no_match = jobs.start_job(
                        str(repo),
                        "auto fallback no candidate",
                        mode="rw",
                        session_id="auto",
                        files=["no_overlap.txt"],
                        wait_sec=10,
                        data_dir=data,
                    )
            self.assertEqual(res["status"], "completed", res.get("error"))
            self.assertEqual(
                res_no_match["status"], "completed", res_no_match.get("error")
            )
            self.assertIsNone(res.get("session_reuse"))
            self.assertIsNone(res_no_match.get("session_reuse"))
            self.assertEqual(len(seen_session_ids), 2)
            self.assertTrue(all(sid is None for sid in seen_session_ids))

    def test_start_job_auto_match_sets_session_reuse_auto(self) -> None:
        import time

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data = base / "data"
            work = base / "work"
            work.mkdir()
            self._write_cfg(data)
            now = time.time()
            self._save_warm_job(
                data,
                job_id="job_warm_hit",
                session_id="ses_auto_hit",
                mode="ro",
                repo_root=None,
                worktree_path=None,
                prompt_files=["hello.txt"],
                changed_files=[],
                created_at=now - 120,
                finished_at=now - 60,
            )
            seen_session_ids: list[object] = []

            def _fake_build_command(*args, **kwargs):
                seen_session_ids.append(kwargs.get("session_id"))
                return adapters.CommandPlan(
                    backend="dsh",
                    backend_type="dsh",
                    model="",
                    argv=[sys.executable, "-c", "print('done')"],
                    resolved_command=sys.executable,
                )

            with mock.patch(
                "server.jobs.build_command", side_effect=_fake_build_command
            ):
                with mock.patch(
                    "server.jobs.select_backend",
                    return_value=("dsh", {"env_passthrough": []}),
                ):
                    res = jobs.start_job(
                        str(work),
                        "auto warm hit",
                        mode="ro",
                        session_id="auto",
                        files=["hello.txt"],
                        wait_sec=10,
                        data_dir=data,
                    )
            self.assertEqual(res["status"], "completed", res.get("error"))
            self.assertEqual(res.get("session_reuse"), "auto")
            self.assertEqual(res.get("session_id"), "ses_auto_hit")
            self.assertEqual(seen_session_ids, ["ses_auto_hit"])
            stored = jobs.load_job(res["job_id"], data_dir=data)
            self.assertEqual(stored.get("session_reuse"), "auto")


    def test_auto_candidate_uses_per_backend_warm_ttl_and_zero_disables(self) -> None:
        import time

        def _auto_run(data: Path, work: Path) -> tuple[dict, list[object]]:
            seen: list[object] = []

            def _fake_build_command(*args, **kwargs):
                seen.append(kwargs.get("session_id"))
                return adapters.CommandPlan(
                    backend="dsh",
                    backend_type="dsh",
                    model="",
                    argv=[sys.executable, "-c", "print('done')"],
                    resolved_command=sys.executable,
                )

            with mock.patch("server.jobs.build_command", side_effect=_fake_build_command):
                with mock.patch(
                    "server.jobs.select_backend",
                    return_value=("dsh", {"env_passthrough": []}),
                ):
                    res = jobs.start_job(
                        str(work),
                        "auto ttl",
                        mode="ro",
                        session_id="auto",
                        files=["hello.txt"],
                        wait_sec=10,
                        data_dir=data,
                    )
            return res, seen

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            now = time.time()

            data_long = base / "data_long"
            work_long = base / "work_long"
            work_long.mkdir()
            self._write_cfg(data_long, warm_session_ttl_min=60)
            self._save_warm_job(
                data_long,
                job_id="job_old_45min",
                session_id="ses_old_45min",
                created_at=now - 46 * 60,
                finished_at=now - 45 * 60,
            )
            res_long, seen_long = _auto_run(data_long, work_long)
            self.assertEqual(res_long["status"], "completed", res_long.get("error"))
            self.assertEqual(res_long.get("session_reuse"), "auto")
            self.assertEqual(res_long.get("session_id"), "ses_old_45min")
            self.assertEqual(seen_long, ["ses_old_45min"])

            data_short = base / "data_short"
            work_short = base / "work_short"
            work_short.mkdir()
            self._write_cfg(data_short, warm_session_ttl_min=5)
            self._save_warm_job(
                data_short,
                job_id="job_old_10min",
                session_id="ses_old_10min",
                created_at=now - 11 * 60,
                finished_at=now - 10 * 60,
            )
            res_short, seen_short = _auto_run(data_short, work_short)
            self.assertEqual(res_short["status"], "completed", res_short.get("error"))
            self.assertIsNone(res_short.get("session_reuse"))
            self.assertEqual(seen_short, [None])

            data_zero = base / "data_zero"
            work_zero = base / "work_zero"
            work_zero.mkdir()
            self._write_cfg(data_zero, warm_session_ttl_min=0)
            self._save_warm_job(
                data_zero,
                job_id="job_fresh_10s",
                session_id="ses_fresh_10s",
                created_at=now - 20,
                finished_at=now - 10,
            )
            cfg_zero, _, _ = config.load_config(data_zero)
            self.assertEqual(jobs._backend_warm_ttl_sec(cfg_zero, "dsh"), 0)
            self.assertIsNone(
                jobs._resolve_auto_session_candidate(
                    data_zero,
                    conversation_id="conv1",
                    repo_root=None,
                    target_files=["hello.txt"],
                    target_backend="dsh",
                    target_model="m1",
                    mode="ro",
                    use_worktree=False,
                    ttl_sec=jobs._backend_warm_ttl_sec(cfg_zero, "dsh"),
                )
            )
            res_zero, seen_zero = _auto_run(data_zero, work_zero)
            self.assertEqual(res_zero["status"], "completed", res_zero.get("error"))
            self.assertIsNone(res_zero.get("session_reuse"))
            self.assertEqual(seen_zero, [None])

    def test_auto_candidate_enforces_mode_compatibility(self) -> None:
        import time

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            now = time.time()
            wt = str(base / "wt")

            def _save(name: str, **overrides: object) -> Path:
                data = base / name
                params: dict = {
                    "job_id": f"job_{name}",
                    "session_id": f"ses_{name}",
                    "created_at": now - 30,
                    "finished_at": now - 20,
                }
                params.update(overrides)
                self._save_warm_job(data, **params)
                return data

            def _resolve(data: Path, *, mode: str, use_worktree: bool) -> str | None:
                return jobs._resolve_auto_session_candidate(
                    data,
                    conversation_id="conv1",
                    repo_root=None,
                    target_files=["hello.txt"],
                    target_backend="dsh",
                    target_model="m1",
                    mode=mode,
                    use_worktree=use_worktree,
                    now_ts=now,
                )

            # RO auto-reuse never picks RW candidates (completed or applied).
            d_rw_completed = _save(
                "ro_rejects_rw_completed", mode="rw", status="completed"
            )
            self.assertIsNone(
                _resolve(d_rw_completed, mode="ro", use_worktree=False)
            )
            d_rw_applied = _save(
                "ro_rejects_rw_applied",
                mode="rw",
                status="applied",
                worktree_path=wt,
            )
            self.assertIsNone(_resolve(d_rw_applied, mode="ro", use_worktree=False))
            d_rw_completed_wt = _save(
                "ro_rejects_rw_completed_wt",
                mode="rw",
                status="completed",
                worktree_path=wt,
            )
            self.assertIsNone(
                _resolve(d_rw_completed_wt, mode="ro", use_worktree=True)
            )
            self.assertIsNone(_resolve(d_rw_applied, mode="ro", use_worktree=True))

            # RO without worktree skips RO candidates that carry a worktree.
            d_ro_wt = _save(
                "ro_rejects_wt_without_use",
                mode="ro",
                status="completed",
                worktree_path=wt,
            )
            self.assertIsNone(_resolve(d_ro_wt, mode="ro", use_worktree=False))
            # RO without worktree accepts plain RO candidates.
            d_ro_plain = _save(
                "ro_accepts_plain",
                mode="ro",
                status="completed",
                worktree_path=None,
            )
            self.assertEqual(
                _resolve(d_ro_plain, mode="ro", use_worktree=False),
                "ses_ro_accepts_plain",
            )
            # RO with worktree accepts RO worktree candidates.
            self.assertEqual(
                _resolve(d_ro_wt, mode="ro", use_worktree=True),
                "ses_ro_rejects_wt_without_use",
            )

            # RW with worktree rejects unapplied RW and accepts applied RW.
            d_rw_unapplied = _save(
                "rw_rejects_completed",
                mode="rw",
                status="completed",
                worktree_path=wt,
            )
            self.assertIsNone(
                _resolve(d_rw_unapplied, mode="rw", use_worktree=True)
            )
            d_rw_applied_ok = _save(
                "rw_accepts_applied",
                mode="rw",
                status="applied",
                worktree_path=wt,
            )
            self.assertEqual(
                _resolve(d_rw_applied_ok, mode="rw", use_worktree=True),
                "ses_rw_accepts_applied",
            )
            # RW with worktree may reuse an RO worktree-backed candidate.
            self.assertEqual(
                _resolve(d_ro_wt, mode="rw", use_worktree=True),
                "ses_ro_rejects_wt_without_use",
            )

    def test_queued_auto_preserves_auto_and_resolves_freshest_on_launch(self) -> None:
        import time

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data = base / "data"
            work = base / "work"
            work.mkdir()
            self._write_cfg(
                data,
                swarm={"intensity": "light", "max_concurrency": 1, "strict_file_lock": True},
            )
            now = time.time()
            self._save_warm_job(
                data,
                job_id="job_queue_old",
                session_id="ses_queue_old",
                created_at=now - 120,
                finished_at=now - 60,
            )
            jobs.save_job(
                {
                    "job_id": "job_queue_blocker",
                    "status": "running",
                    "backend": "dsh",
                    "backend_type": "dsh",
                    "model": "m1",
                    "mode": "ro",
                    "session_id": "ses_blocker",
                    "cwd": str(work),
                    "run_cwd": str(work),
                    "repo_root": str(work),
                    "created_at": now,
                    "finished_at": None,
                    "worktree_base": "head",
                    "log_path": str(data / "logs" / "job_queue_blocker.log"),
                },
                data_dir=data,
            )
            res = jobs.start_job(
                str(work),
                "queued auto",
                mode="ro",
                session_id="auto",
                files=["hello.txt"],
                wait_sec=0,
                data_dir=data,
            )
            self.assertEqual(res["status"], "queued")
            queued = jobs.load_job(res["job_id"], data_dir=data)
            self.assertEqual(queued["launch_spec"]["session_id"], "auto")
            self.assertEqual(queued.get("session_id"), "auto")

            blocker = jobs.load_job("job_queue_blocker", data_dir=data)
            blocker["status"] = "stopped"
            blocker["finished_at"] = time.time()
            jobs.save_job(blocker, data_dir=data)
            self._save_warm_job(
                data,
                job_id="job_queue_new",
                session_id="ses_queue_new",
                created_at=now - 30,
                finished_at=now - 10,
            )
            seen: list[object] = []

            def _fake_build_command(*args, **kwargs):
                seen.append(kwargs.get("session_id"))
                return adapters.CommandPlan(
                    backend="dsh",
                    backend_type="dsh",
                    model="",
                    argv=[sys.executable, "-c", "print('done')"],
                    resolved_command=sys.executable,
                )

            with mock.patch("server.jobs.build_command", side_effect=_fake_build_command):
                with mock.patch(
                    "server.jobs.select_backend",
                    return_value=("dsh", {"env_passthrough": []}),
                ):
                    launched = jobs.dispatch_next_queued_jobs(data_dir=data)
                    self.assertEqual(launched, [res["job_id"]])
                    jobs.await_jobs([res["job_id"]], timeout_sec=10, data_dir=data)
            final = jobs.load_job(res["job_id"], data_dir=data)
            self.assertEqual(final["status"], "completed", final.get("error"))
            self.assertEqual(final.get("session_id"), "ses_queue_new")
            self.assertEqual(final.get("session_reuse"), "auto")
            self.assertEqual(seen, ["ses_queue_new"])

    def test_launch_failure_after_sync_attempt_releases_worktree_handoff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data = base / "data"
            repo = base / "repo"
            self._write_cfg(data)
            self._init_git_repo(repo)
            first = self._run_script_job(
                repo,
                data,
                "rw prior for handoff release",
                "print('done')",
                mode="rw",
                session_id="ses_handoff_release",
            )
            self.assertEqual(first["status"], "completed", first.get("error"))
            prior = jobs.load_job(first["job_id"], data_dir=data)
            self.assertTrue(prior.get("worktree_path"))
            self.assertFalse(prior.get("worktree_handed_off_to"))

            fake_plan = adapters.CommandPlan(
                backend="dsh",
                backend_type="dsh",
                model="",
                argv=[sys.executable, "-c", "print('should not run')"],
                resolved_command=sys.executable,
            )
            with mock.patch("server.jobs.build_command", return_value=fake_plan):
                with mock.patch(
                    "server.jobs.select_backend",
                    return_value=("dsh", {"env_passthrough": []}),
                ):
                    with mock.patch(
                        "server.jobs.sync_worktree_to_base",
                        side_effect=TurnoutError("WORKTREE_ERROR", "sync boom"),
                    ):
                        with self.assertRaises(TurnoutError) as ctx:
                            jobs.start_job(
                                str(repo),
                                "rw reuse with failing sync",
                                mode="rw",
                                session_id="ses_handoff_release",
                                wait_sec=10,
                                data_dir=data,
                            )
            self.assertEqual(ctx.exception.code, "WORKTREE_ERROR")
            after = jobs.load_job(first["job_id"], data_dir=data)
            self.assertFalse(after.get("worktree_handed_off_to"))


if __name__ == "__main__":
    unittest.main()
