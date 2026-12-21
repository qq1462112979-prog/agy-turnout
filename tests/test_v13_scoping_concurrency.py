"""v1.3 conversation scoping, headless preamble, DSH permissions, and MCP concurrency tests."""

from __future__ import annotations

import json
import os
import queue
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from server import adapters, config, jobs, session_registry, turnout_mcp
from server.adapters.dsh import DshAdapter

ROOT = Path(__file__).resolve().parent.parent


class TestV13ScopingConcurrency(unittest.TestCase):
    def _write_job_config(self, data_dir: Path) -> None:
        cfg, _, _ = config.load_config(data_dir)
        dsh = cfg["backends"]["dsh"]
        dsh["enabled"] = True
        dsh["command"] = sys.executable
        dsh["env_passthrough"] = []
        config.save_config(cfg, data_dir)

    def _save_fake_job(
        self,
        data_dir: Path,
        job_id: str,
        conversation_id: str,
        repo_root: Path,
        ts: float,
    ) -> None:
        jobs.save_job(
            {
                "job_id": job_id,
                "status": "completed",
                "conversation_id": conversation_id,
                "repo_root": str(repo_root),
                "backend": "dsh",
                "mode": "ro",
                "created_at": ts,
                "finished_at": ts,
                "last_activity_at": ts,
                "exit_code": 0,
                "duration_ms": 10,
                "changed_files": [],
                "summary": "done",
                "log_path": str(config.logs_dir(data_dir) / f"{job_id}.log"),
            },
            data_dir=data_dir,
        )

    def _start_with_captured_prompt(
        self,
        data_dir: Path,
        cwd: Path,
        prompt: str,
        **kwargs,
    ) -> tuple[dict, list[str]]:
        captured: list[str] = []
        plan = adapters.CommandPlan(
            backend="dsh",
            backend_type="dsh",
            model="",
            argv=[sys.executable, "-c", "print('ok')"],
            resolved_command=sys.executable,
        )

        def _fake_build(*args, **build_kwargs):
            value = build_kwargs.get("prompt")
            if value is None and len(args) > 2:
                value = args[2]
            captured.append(str(value))
            return plan

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AGY_TURNOUT_DEPTH", None)
            with patch("server.jobs.build_command", side_effect=_fake_build):
                with patch("server.jobs.select_backend", return_value=("dsh", {"env_passthrough": []})):
                    result = jobs.start_job(
                        str(cwd),
                        prompt,
                        mode="ro",
                        wait_sec=5,
                        data_dir=data_dir,
                        **kwargs,
                    )
        return result, captured

    def test_headless_preamble_config_and_limits(self) -> None:
        self.assertIsInstance(config.HEADLESS_WORKER_PREAMBLE, str)
        self.assertTrue(config.HEADLESS_WORKER_PREAMBLE.strip())
        self.assertIs(config.DEFAULT_HEADLESS_PREAMBLE, True)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            initial = config.list_summary(data_dir=data)
            self.assertIn("headless_preamble", initial["limits"])
            self.assertIs(initial["limits"]["headless_preamble"], True)

            config.save_backend_settings(
                limits={"headless_preamble": False},
                data_dir=data,
            )
            persisted = config.load_config(data)[0]
            self.assertIs(persisted["limits"]["headless_preamble"], False)
            updated = config.list_summary(data_dir=data)
            self.assertIn("headless_preamble", updated["limits"])
            self.assertIs(updated["limits"]["headless_preamble"], False)

    def test_start_job_preamble_conversation_id_and_resume_inheritance(self) -> None:
        preamble = config.HEADLESS_WORKER_PREAMBLE
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            work = base / "work"
            data.mkdir()
            work.mkdir()
            self._write_job_config(data)

            original = "fresh original task alpha"
            res, prompts = self._start_with_captured_prompt(
                data,
                work,
                original,
                conversation_id="conv_fresh_v13",
            )
            self.assertEqual(len(prompts), 1)
            self.assertTrue(prompts[0].startswith(preamble))
            self.assertIn(original, prompts[0])
            stored = jobs.load_job(res["job_id"], data_dir=data)
            self.assertEqual(stored["conversation_id"], "conv_fresh_v13")
            self.assertEqual(stored["prompt_preview"], original)

            # Resuming via session_id without conversation_id inherits prior scope and skips preamble.
            self._save_fake_job(data, "job_prior_resume", "conv_inherited", work, 100.0)
            prior = jobs.load_job("job_prior_resume", data_dir=data)
            prior["session_id"] = "ses_resume_v13"
            jobs.save_job(prior, data_dir=data)

            resume_prompt = "resume task beta"
            res_resume, resume_prompts = self._start_with_captured_prompt(
                data,
                work,
                resume_prompt,
                session_id="ses_resume_v13",
            )
            self.assertEqual(len(resume_prompts), 1)
            self.assertEqual(resume_prompts[0], resume_prompt)
            self.assertFalse(resume_prompts[0].startswith(preamble))
            stored_resume = jobs.load_job(res_resume["job_id"], data_dir=data)
            self.assertEqual(stored_resume["conversation_id"], "conv_inherited")

            # Explicitly disabling headless_preamble skips it for fresh sessions.
            config.save_backend_settings(limits={"headless_preamble": False}, data_dir=data)
            no_pre_prompt = "fresh task without preamble"
            res_no_pre, no_pre_prompts = self._start_with_captured_prompt(
                data,
                work,
                no_pre_prompt,
                conversation_id="conv_no_pre_v13",
            )
            self.assertEqual(len(no_pre_prompts), 1)
            self.assertEqual(no_pre_prompts[0], no_pre_prompt)
            self.assertFalse(no_pre_prompts[0].startswith(preamble))
            stored_no_pre = jobs.load_job(res_no_pre["job_id"], data_dir=data)
            self.assertEqual(stored_no_pre["conversation_id"], "conv_no_pre_v13")
            self.assertEqual(stored_no_pre["prompt_preview"], no_pre_prompt)

    def test_list_jobs_filters_by_conversation_id_and_repo_root(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            repo_a = base / "repo_a"
            repo_b = base / "repo_b"
            data.mkdir()
            repo_a.mkdir()
            repo_b.mkdir()

            self._save_fake_job(data, "job_filter_1", "conv_a", repo_a, 100.0)
            self._save_fake_job(data, "job_filter_2", "conv_a", repo_b, 200.0)
            self._save_fake_job(data, "job_filter_3", "conv_b", repo_a, 300.0)

            all_jobs = jobs.list_jobs(limit=30, data_dir=data)
            self.assertEqual(len(all_jobs), 3)

            by_conv = jobs.list_jobs(limit=30, data_dir=data, conversation_id="conv_a")
            self.assertEqual(
                [j["job_id"] for j in by_conv],
                ["job_filter_2", "job_filter_1"],
            )

            by_repo = jobs.list_jobs(limit=30, data_dir=data, repo_root=str(repo_a))
            self.assertEqual(
                [j["job_id"] for j in by_repo],
                ["job_filter_3", "job_filter_1"],
            )

            combined = jobs.list_jobs(
                limit=30,
                data_dir=data,
                conversation_id="conv_a",
                repo_root=str(repo_b),
            )
            self.assertEqual([j["job_id"] for j in combined], ["job_filter_2"])

    def test_mcp_conversation_meta_extraction_and_ui_state(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            repo_a = base / "repo_a"
            repo_b = base / "repo_b"
            data.mkdir()
            repo_a.mkdir()
            repo_b.mkdir()

            self._save_fake_job(data, "job_mcp_a1", "conv_ui_a", repo_a, 100.0)
            self._save_fake_job(data, "job_mcp_a2", "conv_ui_a", repo_a, 200.0)
            self._save_fake_job(data, "job_mcp_b1", "conv_ui_b", repo_b, 300.0)

            with patch.dict(os.environ, {"AGY_TURNOUT_DATA_DIR": str(data)}, clear=False):
                status_resp = turnout_mcp.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 20,
                        "method": "tools/call",
                        "params": {
                            "name": "turnout_status",
                            "arguments": {},
                            "_meta": {"conversationId": "conv_ui_a"},
                        },
                    }
                )
                self.assertFalse(status_resp["result"]["isError"])
                status_state = status_resp["result"]["structuredContent"]
                self.assertEqual(status_state["active_conversation_id"], "conv_ui_a")
                self.assertIsNotNone(status_state.get("selected"))
                self.assertEqual(status_state["selected"]["job_id"], "job_mcp_a2")

                ui_resp = turnout_mcp.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 21,
                        "method": "tools/call",
                        "params": {
                            "name": "turnout_ui_state",
                            "arguments": {},
                            "_meta": {"conversationId": "conv_ui_b"},
                        },
                    }
                )
                self.assertFalse(ui_resp["result"]["isError"])
                ui_state = ui_resp["result"]["structuredContent"]
                self.assertEqual(ui_state["active_conversation_id"], "conv_ui_b")
                self.assertIsNotNone(ui_state.get("selected"))
                self.assertEqual(ui_state["selected"]["job_id"], "job_mcp_b1")

                conversations = ui_state["conversations"]
                self.assertIsInstance(conversations, list)
                by_id = {entry["conversation_id"]: entry for entry in conversations}
                self.assertIn("conv_ui_a", by_id)
                self.assertIn("conv_ui_b", by_id)
                entry_a = by_id["conv_ui_a"]
                self.assertTrue(
                    {"conversation_id", "count", "last_at", "repo_root"}.issubset(entry_a.keys())
                )
                self.assertEqual(entry_a["conversation_id"], "conv_ui_a")
                self.assertEqual(entry_a["count"], 2)
                self.assertEqual(entry_a["last_at"], 200.0)
                self.assertEqual(entry_a["repo_root"], str(repo_a))

                entry_b = by_id["conv_ui_b"]
                self.assertTrue(
                    {"conversation_id", "count", "last_at", "repo_root"}.issubset(entry_b.keys())
                )
                self.assertEqual(entry_b["count"], 1)
                self.assertEqual(entry_b["last_at"], 300.0)
                self.assertEqual(entry_b["repo_root"], str(repo_b))

            dummy_job = {
                "job_id": "job_mcp_run",
                "status": "completed",
                "backend": "dsh",
                "mode": "ro",
                "changed_files": [],
                "exit_code": 0,
                "duration_ms": 5,
            }
            with patch("server.turnout_mcp.start_job", return_value=dummy_job) as mocked_start:
                run_resp = turnout_mcp.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 22,
                        "method": "tools/call",
                        "params": {
                            "name": "turnout_run",
                            "arguments": {"cwd": str(repo_a), "prompt": "hello"},
                            "_meta": {"conversationId": "conv_ui_run"},
                        },
                    }
                )
            self.assertFalse(run_resp["result"]["isError"])
            mocked_start.assert_called_once()
            self.assertEqual(mocked_start.call_args.kwargs.get("conversation_id"), "conv_ui_run")

    def test_dsh_permission_mode_danger_full_access_and_ro_override(self) -> None:
        adapter = DshAdapter()
        spec = next(s for s in adapter.option_specs if s.key == "permission_mode")
        values = [choice.value for choice in spec.choices]
        self.assertIn("danger-full-access", values)

        bcfg = adapter.default_config()
        bcfg["permission_mode"] = "danger-full-access"
        rw_plan = adapter.build_command(
            name="dsh",
            bcfg=bcfg,
            exe="dsh",
            prompt="edit files",
            model="",
            mode="rw",
            extra_args=[],
        )
        rw_index = rw_plan.argv.index("--permission-mode")
        self.assertEqual(rw_plan.argv[rw_index + 1], "danger-full-access")

        ro_plan = adapter.build_command(
            name="dsh",
            bcfg=bcfg,
            exe="dsh",
            prompt="inspect files",
            model="",
            mode="ro",
            extra_args=[],
        )
        ro_index = ro_plan.argv.index("--permission-mode")
        self.assertEqual(ro_plan.argv[ro_index + 1], "read-only")
        self.assertNotIn("danger-full-access", ro_plan.argv)

    def test_mcp_stdio_ping_non_blocking_and_concurrent_runs(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            work = base / "work"
            data.mkdir()
            work.mkdir()

            harness = (
                "import sys, time\n"
                f"sys.path.insert(0, {str(ROOT)!r})\n"
                "import server.turnout_mcp as m\n"
                "def fake_start_job(*args, **kwargs):\n"
                "    time.sleep(0.8)\n"
                "    return {\n"
                "        'job_id': 'job_conc',\n"
                "        'status': 'completed',\n"
                "        'backend': 'dsh',\n"
                "        'mode': 'ro',\n"
                "        'changed_files': [],\n"
                "        'exit_code': 0,\n"
                "        'duration_ms': 800,\n"
                "    }\n"
                "m.start_job = fake_start_job\n"
                "raise SystemExit(m.main())\n"
            )
            env = os.environ.copy()
            env["AGY_TURNOUT_DATA_DIR"] = str(data)
            env.pop("AGY_TURNOUT_DEPTH", None)

            proc = subprocess.Popen(
                [sys.executable, "-c", harness],
                cwd=str(ROOT),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=env,
                shell=False,
            )
            assert proc.stdin is not None
            assert proc.stdout is not None
            lines: queue.Queue = queue.Queue()
            stderr_chunks: list[str] = []

            def _read_stdout() -> None:
                try:
                    for line in proc.stdout:
                        lines.put((time.monotonic(), line))
                finally:
                    lines.put((time.monotonic(), None))

            def _read_stderr() -> None:
                if proc.stderr is not None:
                    stderr_chunks.append(proc.stderr.read())

            threading.Thread(target=_read_stdout, daemon=True).start()
            threading.Thread(target=_read_stderr, daemon=True).start()

            try:
                init_req = {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2024-11-05"},
                }
                proc.stdin.write(json.dumps(init_req) + "\n")
                proc.stdin.flush()
                _, init_line = lines.get(timeout=5.0)
                self.assertIsNotNone(init_line, f"server exited early: {''.join(stderr_chunks)}")
                init_resp = json.loads(init_line)
                self.assertEqual(init_resp["id"], 1)

                def _run_request(req_id: int, prompt: str) -> dict:
                    return {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "method": "tools/call",
                        "params": {
                            "name": "turnout_run",
                            "arguments": {
                                "cwd": str(work),
                                "prompt": prompt,
                                "wait_sec": 2,
                            },
                        },
                    }

                requests = [
                    _run_request(10, "first concurrent task"),
                    _run_request(11, "second concurrent task"),
                    {"jsonrpc": "2.0", "id": 12, "method": "ping"},
                ]
                t0 = time.monotonic()
                for req in requests:
                    proc.stdin.write(json.dumps(req) + "\n")
                proc.stdin.flush()

                received: list[tuple[float, dict]] = []
                for _ in range(3):
                    ts, line = lines.get(timeout=5.0)
                    self.assertIsNotNone(line, f"missing response: {''.join(stderr_chunks)}")
                    received.append((ts, json.loads(line)))
                proc.stdin.close()
                proc.wait(timeout=5.0)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5.0)
                for pipe in (proc.stdin, proc.stdout, proc.stderr):
                    if pipe is not None and not pipe.closed:
                        pipe.close()

            by_id = {obj["id"]: (ts - t0, obj) for ts, obj in received}
            self.assertEqual(set(by_id.keys()), {10, 11, 12})
            for _, response in received:
                self.assertEqual(response.get("jsonrpc"), "2.0")
                self.assertIn("result", response)
            for req_id in (10, 11):
                self.assertFalse(by_id[req_id][1]["result"].get("isError"))

            ping_time = by_id[12][0]
            run_times = [by_id[10][0], by_id[11][0]]
            self.assertLess(ping_time, min(run_times))
            self.assertLess(max(run_times), 1.45)

    def test_extract_meta_conversation_id_prefers_antigravity_key(self) -> None:
        self.assertEqual(
            turnout_mcp._extract_meta_conversation_id(
                {
                    "conversationId": "legacy_conv",
                    "antigravity.google/conversation_id": "  conv_primary  ",
                }
            ),
            "conv_primary",
        )
        self.assertEqual(
            turnout_mcp._extract_meta_conversation_id(
                {
                    "conversationId": "legacy_conv",
                    "antigravity.google/conversation_id": "   ",
                }
            ),
            "legacy_conv",
        )
        self.assertIsNone(
            turnout_mcp._extract_meta_conversation_id(
                {"antigravity.google/conversation_id": ""}
            )
        )
        self.assertEqual(
            turnout_mcp._extract_meta_conversation_id({"thread_id": "thread_42"}),
            "thread_42",
        )

    def test_session_registry_record_throttle_and_title_hint(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            repo_a = base / "repo_a"
            repo_b = base / "repo_b"
            data.mkdir()
            repo_a.mkdir()
            repo_b.mkdir()

            self.assertEqual(session_registry.load_sessions(data), {})
            self.assertEqual(
                session_registry.normalize_path_key("C:\\Repo\\Alpha\\"), "c:/repo/alpha"
            )
            self.assertEqual(session_registry.normalize_path_key("C:\\"), "c:/")
            self.assertEqual(session_registry.path_basename("C:\\Repo\\Alpha\\"), "Alpha")

            payload = {
                "conversationId": "conv_reg_1",
                "workspacePaths": [str(repo_a), str(repo_b)],
                "cwd": str(repo_b),
                "lastUserInput": "<user>\n  Hello   <b>World</b>  \nsecond line</user>",
            }
            self.assertTrue(
                session_registry.record_session_context(payload, data_dir=data, now=1000.0)
            )
            entry = session_registry.load_sessions(data)["conv_reg_1"]
            self.assertEqual(entry["conversation_id"], "conv_reg_1")
            self.assertEqual(entry["workspace_root"], str(repo_a))
            self.assertEqual(entry["cwd"], str(repo_b))
            self.assertEqual(entry["title_hint"], "Hello World")
            self.assertEqual(entry["last_active_at"], 1000.0)

            # Within 15s with unchanged workspace: throttled (no rewrite), title preserved.
            throttled = dict(payload, lastUserInput="Completely different title")
            self.assertTrue(
                session_registry.record_session_context(throttled, data_dir=data, now=1005.0)
            )
            entry = session_registry.load_sessions(data)["conv_reg_1"]
            self.assertEqual(entry["last_active_at"], 1000.0)
            self.assertEqual(entry["title_hint"], "Hello World")

            # After throttle window: refresh timestamp, never overwrite existing title_hint.
            self.assertTrue(
                session_registry.record_session_context(throttled, data_dir=data, now=1020.0)
            )
            entry = session_registry.load_sessions(data)["conv_reg_1"]
            self.assertEqual(entry["last_active_at"], 1020.0)
            self.assertEqual(entry["title_hint"], "Hello World")

            # Without workspacePaths, workspace_root falls back to cwd.
            self.assertTrue(
                session_registry.record_session_context(
                    {"conversationId": "conv_reg_2", "cwd": str(repo_b)},
                    data_dir=data,
                    now=1030.0,
                )
            )
            entry2 = session_registry.load_sessions(data)["conv_reg_2"]
            self.assertEqual(entry2["workspace_root"], str(repo_b))

            sessions = session_registry.load_sessions(data)
            jobs_snapshot = [
                {"job_id": "job_x", "conversation_id": "conv_reg_2", "repo_root": str(repo_a), "created_at": 5.0}
            ]
            self.assertEqual(
                session_registry.resolve_session_workspace("conv_reg_1", sessions, jobs_snapshot),
                str(repo_a),
            )
            self.assertEqual(
                session_registry.resolve_session_workspace("conv_reg_2", sessions, jobs_snapshot),
                str(repo_b),
            )
            self.assertIsNone(
                session_registry.resolve_session_workspace("conv_unknown", sessions, jobs_snapshot)
            )

            # Corrupt sessions.json safely loads as empty.
            (data / "sessions.json").write_text("{not json", encoding="utf-8")
            self.assertEqual(session_registry.load_sessions(data), {})

    def test_ui_state_host_conversation_brand_new_scoped_workspace(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            repo_a = base / "repo_a"
            repo_b = base / "repo_b"
            data.mkdir()
            repo_a.mkdir()
            repo_b.mkdir()

            self._save_fake_job(data, "job_other_conv", "conv_other", repo_b, 300.0)
            self.assertTrue(
                session_registry.record_session_context(
                    {
                        "conversationId": "conv_brand_new",
                        "workspacePaths": [str(repo_a)],
                        "cwd": str(repo_a),
                        "lastUserInput": "Implement authoritative binding",
                    },
                    data_dir=data,
                    now=400.0,
                )
            )

            with patch.dict(os.environ, {"AGY_TURNOUT_DATA_DIR": str(data)}, clear=False):
                state = turnout_mcp._ui_state(host_conversation_id="conv_brand_new")
                resp = turnout_mcp.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 31,
                        "method": "tools/call",
                        "params": {
                            "name": "turnout_ui_state",
                            "arguments": {},
                            "_meta": {
                                "antigravity.google/conversation_id": "conv_brand_new"
                            },
                        },
                    }
                )

            for candidate in (state, resp["result"]["structuredContent"]):
                self.assertEqual(candidate["host_conversation_id"], "conv_brand_new")
                self.assertEqual(candidate["active_conversation_id"], "conv_brand_new")
                self.assertEqual(candidate["active_repo_root"], str(repo_a))
                self.assertIsNone(candidate["selected"])
                by_id = {e["conversation_id"]: e for e in candidate["conversations"]}
                self.assertIn("conv_brand_new", by_id)
                self.assertEqual(by_id["conv_brand_new"]["count"], 0)
                self.assertEqual(by_id["conv_brand_new"]["workspace_root"], str(repo_a))
                self.assertEqual(
                    by_id["conv_brand_new"]["title_hint"],
                    "Implement authoritative binding",
                )

    def test_ui_state_workspaces_dedup_case_insensitive(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            data = base / "data"
            data.mkdir()

            self._save_fake_job(data, "job_ws_1", "conv_ws_1", "C:\\Repo\\Alpha", 100.0)  # type: ignore[arg-type]
            self._save_fake_job(data, "job_ws_2", "conv_ws_2", "c:/repo/alpha/", 200.0)  # type: ignore[arg-type]
            self._save_fake_job(data, "job_ws_3", "conv_ws_3", "C:/Repo/Beta", 150.0)  # type: ignore[arg-type]

            with patch.dict(os.environ, {"AGY_TURNOUT_DATA_DIR": str(data)}, clear=False):
                state = turnout_mcp._ui_state(host_conversation_id="conv_ws_1")

            workspaces = state["workspaces"]
            self.assertIsInstance(workspaces, list)
            self.assertEqual(len(workspaces), 2)
            for item in workspaces:
                self.assertTrue({"repo_root", "name", "count", "last_at"}.issubset(item.keys()))
            alpha = next(w for w in workspaces if w["name"].lower() == "alpha")
            beta = next(w for w in workspaces if w["name"].lower() == "beta")
            self.assertEqual(alpha["count"], 2)
            self.assertEqual(beta["count"], 1)
            self.assertEqual(workspaces[0]["name"].lower(), "alpha")
            self.assertGreaterEqual(workspaces[0]["last_at"], workspaces[1]["last_at"])
            self.assertEqual(workspaces[0]["last_at"], 200.0)

    def test_ui_state_host_conversation_titles_from_summaries_db(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            fake_app_data = base / "app_data"
            data = fake_app_data / "plugin_data" / "agy-turnout"
            repo = base / "repo"
            data.mkdir(parents=True)
            repo.mkdir()

            host_db = fake_app_data / "conversation_summaries.db"
            conn = sqlite3.connect(str(host_db))
            try:
                conn.execute(
                    "CREATE TABLE conversation_summaries ("
                    "conversation_id TEXT PRIMARY KEY, title TEXT NOT NULL)"
                )
                conn.execute(
                    "INSERT INTO conversation_summaries (conversation_id, title) VALUES (?, ?)",
                    ("conv_titled", "  Real Host Title  "),
                )
                conn.execute(
                    "INSERT INTO conversation_summaries (conversation_id, title) VALUES (?, ?)",
                    ("conv_blank_title", "   "),
                )
                conn.commit()
            finally:
                conn.close()

            self._save_fake_job(data, "job_titled", "conv_titled", repo, 100.0)
            self._save_fake_job(data, "job_missing", "conv_missing", repo, 200.0)
            self._save_fake_job(data, "job_blank", "conv_blank_title", repo, 150.0)

            with patch.dict(os.environ, {"AGY_TURNOUT_DATA_DIR": str(data)}, clear=False):
                state = turnout_mcp._ui_state(host_conversation_id="conv_titled")

            by_id = {e["conversation_id"]: e for e in state["conversations"]}
            self.assertEqual(by_id["conv_titled"]["title"], "Real Host Title")
            self.assertEqual(by_id["conv_missing"]["title"], "")
            self.assertEqual(by_id["conv_blank_title"]["title"], "")

            # Non-plugin_data data dirs never derive a host DB path.
            isolated = base / "isolated"
            isolated.mkdir()
            self.assertEqual(
                session_registry.load_conversation_titles(["conv_titled"], data_dir=isolated),
                {},
            )


if __name__ == "__main__":
    unittest.main()
