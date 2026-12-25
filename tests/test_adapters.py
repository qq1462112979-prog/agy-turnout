import unittest
from unittest import mock

from server import adapters, config


class TestAdapters(unittest.TestCase):
    def test_opencode_ro_never_passes_auto(self) -> None:
        bcfg = {
            "enabled": True,
            "type": "opencode",
            "command": "opencode",
            "standalone": True,
            "models": {"cheap": "opencode/fast", "strong": "opencode/pro"},
            "extra_args": [],
        }
        with mock.patch("server.adapters.resolve_executable", return_value=("C:/bin/opencode.exe", None)):
            plan = adapters.build_command(
                "opencode",
                bcfg,
                prompt="check $(whoami) & echo hi",
                tier="cheap",
                mode="ro",
            )
        self.assertEqual(plan.argv[0], "C:/bin/opencode.exe")
        self.assertIn("--format", plan.argv)
        self.assertIn("json", plan.argv)
        self.assertIn("--archived", plan.argv)
        self.assertIn("--standalone", plan.argv)
        self.assertNotIn("--auto", plan.argv)
        self.assertEqual(plan.argv[-1], "check $(whoami) & echo hi")

    def test_opencode_rw_passes_auto_and_session(self) -> None:
        bcfg = {
            "enabled": True,
            "type": "opencode",
            "command": "opencode",
            "standalone": False,
            "models": {"cheap": "opencode/fast", "strong": "opencode/pro"},
        }
        with mock.patch("server.adapters.resolve_executable", return_value=("C:/bin/opencode.exe", None)):
            plan = adapters.build_command(
                "opencode",
                bcfg,
                prompt="fix bug",
                tier="strong",
                mode="rw",
                session_id="ses_123",
            )
        self.assertIn("--auto", plan.argv)
        self.assertIn("--session", plan.argv)
        self.assertIn("ses_123", plan.argv)
        self.assertIn("opencode/pro", plan.argv)
        self.assertNotIn("--standalone", plan.argv)

    def test_extra_args_blocks_auto_in_ro_mode(self) -> None:
        bcfg = {
            "enabled": True,
            "type": "opencode",
            "command": "opencode",
            "extra_args": ["--auto"],
        }
        with mock.patch("server.adapters.resolve_executable", return_value=("C:/bin/opencode.exe", None)):
            with self.assertRaises(config.TurnoutError) as ctx:
                adapters.build_command("opencode", bcfg, prompt="inspect", mode="ro")
        self.assertEqual(ctx.exception.code, "ADAPTER_ERROR")

    def test_dsh_headless_flags_and_stdin_prompt(self) -> None:
        bcfg = {
            "enabled": True,
            "type": "dsh",
            "command": "dsh",
            "profile": "headless",
            "extra_args": [],
        }
        with mock.patch("server.adapters.resolve_executable", return_value=("Z:/npm-global/dsh.cmd", None)):
            plan = adapters.build_command("dsh", bcfg, prompt="summarize repo", mode="ro")
        self.assertEqual(
            plan.argv,
            ["Z:/npm-global/dsh.cmd", "--profile", "headless", "--json", "--permission-mode", "read-only", "-"],
        )
        self.assertEqual(plan.stdin_text, "summarize repo")

        with mock.patch("server.adapters.resolve_executable", return_value=("Z:/npm-global/dsh.cmd", None)):
            rw_plan = adapters.build_command(
                "dsh",
                {**bcfg, "permission_mode": "workspace-write", "approval_policy": "never"},
                prompt="edit file",
                mode="rw",
                session_id="session-abc",
            )
        self.assertIn("workspace-write", rw_plan.argv)
        self.assertIn("--approval-policy", rw_plan.argv)
        self.assertIn("never", rw_plan.argv)
        self.assertIn("--session-id", rw_plan.argv)
        self.assertIn("session-abc", rw_plan.argv)
        self.assertEqual(rw_plan.stdin_text, "edit file")

    def test_dsh_model_patch_and_json_parser(self) -> None:
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            bcfg = {
                "enabled": True,
                "type": "dsh",
                "command": "dsh",
                "profile": "headless",
                "permission_mode": "workspace-write",
                "approval_policy": "never",
                "provider": "deepseek-official",
                "models": {"cheap": "deepseek-flash", "strong": "deepseek-v4-pro"},
            }
            with mock.patch("server.adapters.resolve_executable", return_value=("Z:/npm-global/dsh.cmd", None)):
                plan = adapters.build_command(
                    "dsh",
                    bcfg,
                    prompt="refactor module",
                    tier="strong",
                    mode="rw",
                    data_dir=ddir,
                    job_id="job_test_dsh",
                )
            self.assertIn("--patch", plan.argv)
            self.assertLess(plan.argv.index("--patch"), plan.argv.index("--json"))
            self.assertEqual(len(plan.cleanup_files), 1)
            patch_path = Path(plan.cleanup_files[0])
            self.assertTrue(patch_path.exists())
            raw_bytes = patch_path.read_bytes()
            self.assertFalse(raw_bytes.startswith(b"\xef\xbb\xbf"))
            text = raw_bytes.decode("utf-8")
            self.assertIn("id: agent-default-model", text)
            self.assertIn('provider: "deepseek-official"', text)
            self.assertIn('model: "deepseek-v4-pro"', text)

            # Verify DSH --json output parser (camelCase sessionId + step_end usage + final text)
            ndjson = "\n".join(
                [
                    '{"type":"session","sessionId":"ses_dsh_99","cwd":"/repo"}',
                    '{"type":"text","text":"working..."}',
                    '{"type":"status","phase":"step_end","usage":{"inputTokens":1200,"outputTokens":300,"reasoningTokens":150,"cacheReadTokens":400}}',
                    '{"type":"final","sessionId":"ses_dsh_99","reason":"stop","text":"DSH final summary"}',
                ]
            )
            parsed = adapters.parse_backend_output("dsh", ndjson, "raw-tail", tail_chars=500)
            self.assertEqual(parsed.session_id, "ses_dsh_99")
            self.assertEqual(parsed.summary, "DSH final summary")
            self.assertIsNotNone(parsed.usage)
            assert parsed.usage is not None
            self.assertEqual(parsed.usage["input_tokens"], 1200)
            self.assertEqual(parsed.usage["output_tokens"], 300)
            self.assertEqual(parsed.usage["reasoning_tokens"], 150)
            self.assertEqual(parsed.usage["cache_read_tokens"], 400)
            self.assertEqual(parsed.usage["total_tokens"], 1650)

    def test_dsh_live_model_probing_merges_api_cli_and_bundle(self) -> None:
        from server.adapters import dsh as dsh_mod

        adapter = dsh_mod.DshAdapter()
        with (
            mock.patch.object(dsh_mod, "_probe_deepseek_api_models", return_value=["deepseek-chat", "deepseek-reasoner"]),
            mock.patch.object(dsh_mod, "_probe_dsh_dump_config_models", return_value=["deepseek-flash"]),
            mock.patch.object(dsh_mod, "_probe_dsh_installed_bundle_models", return_value=["deepseek-flash", "deepseek-v4-pro"]),
        ):
            res = adapter.list_models("dsh", {"profile": "headless"}, exe="Z:/npm-global/dsh.cmd", env={"DEEPSEEK_API_KEY": "sk-test"})
        self.assertEqual(res["models"], ["deepseek-chat", "deepseek-reasoner", "deepseek-flash", "deepseek-v4-pro"])
        self.assertEqual(res["source"], "api+cli+bundle")

    def test_custom_adapter_registration_decoupling(self) -> None:
        class DummyCodexAdapter(adapters.BackendAdapter):
            adapter_type = "dummy_codex"
            display_name = "Dummy Codex"
            default_command = "codex"
            secret_keys = (adapters.SecretSpec(key="OPENAI_API_KEY", label="OpenAI Key", required_for_headless=True),)
            option_specs = (
                adapters.OptionSpec(key="sandbox", label="沙箱", kind="select", default="read-only"),
            )

            def build_command(self, name, bcfg, exe, prompt, model, mode, extra_args, session_id=None, data_dir=None, job_id=None):
                exe_prefix = list(exe) if isinstance(exe, (list, tuple)) else [exe]
                return adapters.CommandPlan(
                    backend=name,
                    backend_type=self.adapter_type,
                    model=model,
                    argv=[*exe_prefix, "exec", prompt],
                    resolved_command=exe_prefix[0],
                )

        adapters.register_adapter(DummyCodexAdapter())
        try:
            self.assertIn("OPENAI_API_KEY", adapters.get_allowed_secret_keys())
            self.assertIn("sandbox", adapters.get_allowed_mode_options("dummy_codex"))
            schemas = adapters.get_adapter_ui_schemas()
            self.assertIn("dummy_codex", schemas)
            with mock.patch("server.adapters.resolve_executable", return_value=("C:/bin/codex.exe", None)):
                plan = adapters.build_command(
                    "dummy_codex",
                    {"enabled": True, "type": "dummy_codex", "command": "codex"},
                    prompt="hello",
                )
            self.assertEqual(plan.argv, ["C:/bin/codex.exe", "exec", "hello"])
        finally:
            adapters.unregister_adapter("dummy_codex")

    def test_dsh_inspect_stream_line(self) -> None:
        from server.adapters.dsh import DshAdapter

        adapter = DshAdapter()
        neutral = adapters.StreamSignal(is_step_end=False, in_llm_step=None)

        self.assertEqual(
            adapter.inspect_stream_line('{"type": "status", "phase": "step_start"}'),
            adapters.StreamSignal(is_step_end=False, in_llm_step=True),
        )
        self.assertEqual(
            adapter.inspect_stream_line('{"type": "status", "phase": "step_end"}'),
            adapters.StreamSignal(is_step_end=True, in_llm_step=False),
        )
        self.assertEqual(
            adapter.inspect_stream_line('{"type": "status", "phase": "turn_end"}'),
            adapters.StreamSignal(is_step_end=False, in_llm_step=False),
        )
        for event_type in ("tool_call", "text", "final"):
            with self.subTest(event_type=event_type):
                self.assertEqual(
                    adapter.inspect_stream_line(f'{{"type": "{event_type}"}}'),
                    adapters.StreamSignal(is_step_end=False, in_llm_step=False),
                )
        for line in (
            "warning: something",
            '{"type": "session", "sessionId": "s1"}',
            '{"type": "status", "phase": "init"}',
            '{"type": "step_finish"}',
        ):
            with self.subTest(line=line):
                self.assertEqual(adapter.inspect_stream_line(line), neutral)

    def test_opencode_inspect_stream_line(self) -> None:
        from server.adapters.opencode import OpenCodeAdapter

        adapter = OpenCodeAdapter()
        neutral = adapters.StreamSignal(is_step_end=False, in_llm_step=None)

        self.assertEqual(
            adapter.inspect_stream_line('{"type": "step_start"}'),
            adapters.StreamSignal(is_step_end=False, in_llm_step=True),
        )
        self.assertEqual(
            adapter.inspect_stream_line('{"type": "step_finish"}'),
            adapters.StreamSignal(is_step_end=True, in_llm_step=False),
        )
        for event_type in ("tool_use", "text"):
            with self.subTest(event_type=event_type):
                self.assertEqual(
                    adapter.inspect_stream_line(f'{{"type": "{event_type}"}}'),
                    adapters.StreamSignal(is_step_end=False, in_llm_step=False),
                )
        for line in (
            "warning: something",
            '{"type": "mystery_event"}',
            '{"type": "status", "phase": "step_end"}',
        ):
            with self.subTest(line=line):
                self.assertEqual(adapter.inspect_stream_line(line), neutral)

    def test_inspect_backend_stream_line_dispatch_and_unknown(self) -> None:
        neutral = adapters.StreamSignal(is_step_end=False, in_llm_step=None)
        self.assertEqual(
            adapters.inspect_backend_stream_line("dsh", '{"type": "status", "phase": "step_start"}'),
            adapters.StreamSignal(is_step_end=False, in_llm_step=True),
        )
        self.assertEqual(
            adapters.inspect_backend_stream_line("dsh", '{"type": "step_finish"}'),
            neutral,
        )
        self.assertEqual(
            adapters.inspect_backend_stream_line("opencode", '{"type": "step_start"}'),
            adapters.StreamSignal(is_step_end=False, in_llm_step=True),
        )
        self.assertEqual(
            adapters.inspect_backend_stream_line("opencode", '{"type": "step_finish"}'),
            adapters.StreamSignal(is_step_end=True, in_llm_step=False),
        )
        self.assertEqual(
            adapters.inspect_backend_stream_line("opencode", '{"type": "status", "phase": "step_end"}'),
            neutral,
        )
        for unknown in ("not_registered", ""):
            with self.subTest(unknown=unknown):
                self.assertEqual(
                    adapters.inspect_backend_stream_line(unknown, '{"type": "step_start"}'),
                    neutral,
                )

    def test_default_adapter_inspect_stream_line_is_neutral(self) -> None:
        class DummyCodexAdapter(adapters.BackendAdapter):
            adapter_type = "dummy_codex_stream"
            display_name = "Dummy Codex Stream"
            default_command = "codex"

            def build_command(self, name, bcfg, exe, prompt, model, mode, extra_args, session_id=None, data_dir=None, job_id=None):
                return adapters.CommandPlan(
                    backend=name,
                    backend_type=self.adapter_type,
                    model=model,
                    argv=[exe, "exec", prompt],
                    resolved_command=exe,
                )

        adapter = DummyCodexAdapter()
        neutral = adapters.StreamSignal(is_step_end=False, in_llm_step=None)
        for line in (
            '{"type": "status", "phase": "step_start"}',
            '{"type": "step_start"}',
            "plain noise",
        ):
            with self.subTest(line=line):
                self.assertEqual(adapter.inspect_stream_line(line), neutral)

        adapters.register_adapter(adapter)
        try:
            self.assertEqual(
                adapters.inspect_backend_stream_line("dummy_codex_stream", '{"type": "step_start"}'),
                neutral,
            )
        finally:
            adapters.unregister_adapter("dummy_codex_stream")

    def test_unsupported_adapter_rejected(self) -> None:
        bcfg = {"enabled": True, "type": "codex", "command": "codex"}
        with mock.patch("server.adapters.resolve_executable", return_value=("codex", None)):
            with self.assertRaises(config.TurnoutError) as ctx:
                adapters.build_command("codex", bcfg, prompt="hi")
        self.assertEqual(ctx.exception.code, "ADAPTER_ERROR")

    def test_select_backend_honors_default_backend(self) -> None:
        cfg = {
            "default_backend": "dsh",
            "priority": ["opencode", "dsh"],
            "backends": {
                "opencode": {"enabled": True, "type": "opencode", "command": "opencode"},
                "dsh": {"enabled": True, "type": "dsh", "command": "dsh"},
            },
        }
        with mock.patch("server.adapters.resolve_executable", side_effect=lambda cmd: (f"/bin/{cmd}", None)):
            bname, _ = adapters.select_backend(cfg, requested="auto")
        self.assertEqual(bname, "dsh")

    def test_dsh_ro_rejects_non_headless_profile(self) -> None:
        bcfg = {
            "enabled": True,
            "type": "dsh",
            "command": "dsh",
            "profile": "interactive",
            "extra_args": [],
        }
        with mock.patch("server.adapters.resolve_executable", return_value=("Z:/dsh.cmd", None)):
            with self.assertRaises(config.TurnoutError) as ctx:
                adapters.build_command("dsh", bcfg, prompt="inspect", mode="ro")
        self.assertEqual(ctx.exception.code, "ADAPTER_ERROR")

    def test_dsh_ro_ignores_patch_path_and_blocks_controlled_extra_args(self) -> None:
        from server.adapters.dsh import DshAdapter

        adapter = DshAdapter()
        bcfg = {
            "profile": "headless",
            "patch_path": "/tmp/user-patch.yml",
            "permission_mode": "workspace-write",
            "approval_policy": "never",
        }
        plan = adapter.build_command(
            name="dsh",
            bcfg=bcfg,
            exe="Z:/dsh.cmd",
            prompt="inspect",
            model="",
            mode="ro",
            extra_args=[],
        )
        self.assertNotIn("/tmp/user-patch.yml", plan.argv)
        self.assertIn("read-only", plan.argv)

        rw_plan = adapter.build_command(
            name="dsh",
            bcfg=bcfg,
            exe="Z:/dsh.cmd",
            prompt="edit",
            model="",
            mode="rw",
            extra_args=[],
        )
        self.assertIn("/tmp/user-patch.yml", rw_plan.argv)

        for flag in (
            "--permission-mode=workspace-write",
            "--permission-mode",
            "--approval-policy=never",
            "--patch=/tmp/evil.yml",
            "--add-dir=/tmp",
        ):
            with self.subTest(flag=flag):
                with self.assertRaises(config.TurnoutError) as ctx:
                    adapter.build_command(
                        name="dsh",
                        bcfg=bcfg,
                        exe="Z:/dsh.cmd",
                        prompt="inspect",
                        model="",
                        mode="ro",
                        extra_args=[flag],
                    )
                self.assertEqual(ctx.exception.code, "ADAPTER_ERROR")

    def test_dsh_base_url_validation_and_probe_error_handling(self) -> None:
        from server.adapters import dsh as dsh_mod

        with mock.patch.object(dsh_mod.urllib.request, "urlopen") as urlopen:
            for bad in ("file:///etc/passwd", "http://example.com", "ftp://host", "not a url", "https://"):
                with self.subTest(url=bad):
                    res = dsh_mod._probe_deepseek_api_models(
                        {"DEEPSEEK_API_KEY": "sk-test", "DEEPSEEK_BASE_URL": bad}
                    )
                    self.assertEqual(res, [])
            urlopen.assert_not_called()

        class _FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b'{"data":[{"id":"deepseek-chat"}]}'

        with mock.patch.object(dsh_mod.urllib.request, "urlopen", return_value=_FakeResp()) as urlopen:
            res = dsh_mod._probe_deepseek_api_models(
                {"DEEPSEEK_API_KEY": "sk-test", "DEEPSEEK_BASE_URL": "http://127.0.0.1:8080"}
            )
        self.assertEqual(res, ["deepseek-chat"])
        requested = urlopen.call_args.args[0]
        self.assertEqual(requested.full_url, "http://127.0.0.1:8080/models")

        with mock.patch.object(
            dsh_mod.urllib.request, "urlopen", side_effect=ValueError("bad url")
        ):
            res = dsh_mod._probe_deepseek_api_models(
                {"DEEPSEEK_API_KEY": "sk-test", "DEEPSEEK_BASE_URL": "https://api.deepseek.com"}
            )
        self.assertEqual(res, [])

    def test_dsh_dump_config_probe_only_reads_default_model_entry(self) -> None:
        from server.adapters import dsh as dsh_mod

        dump = "\n".join(
            [
                "- id: other-agent",
                "  config:",
                "    model: other-model",
                "- id: agent-default-model",
                "  config:",
                "    provider: deepseek-official",
                "    model: deepseek-flash",
                "- id: next-agent",
                "  config:",
                "    model: leaked-model",
            ]
        )
        proc = mock.Mock(returncode=0, stdout=dump, stderr="")
        with mock.patch.object(dsh_mod.subprocess, "run", return_value=proc):
            models = dsh_mod._probe_dsh_dump_config_models("Z:/dsh.cmd", "headless", {})
        self.assertEqual(models, ["deepseek-flash"])

    def test_dsh_empty_model_id_rejected_and_patch_names_unique(self) -> None:
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            bcfg = {
                "enabled": True,
                "type": "dsh",
                "command": "dsh",
                "profile": "headless",
                "provider": "deepseek-official",
                "models": {"cheap": "deepseek-official/", "strong": ""},
            }
            with mock.patch("server.adapters.resolve_executable", return_value=("Z:/dsh.cmd", None)):
                with self.assertRaises(config.TurnoutError) as ctx:
                    adapters.build_command(
                        "dsh", bcfg, prompt="hi", tier="cheap", mode="rw", data_dir=ddir, job_id="job_empty"
                    )
            self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")

            bcfg["models"]["cheap"] = "deepseek-flash"
            with mock.patch("server.adapters.resolve_executable", return_value=("Z:/dsh.cmd", None)):
                plan1 = adapters.build_command(
                    "dsh", bcfg, prompt="a", tier="cheap", mode="rw", data_dir=ddir, job_id="job_same"
                )
                plan2 = adapters.build_command(
                    "dsh", bcfg, prompt="b", tier="cheap", mode="rw", data_dir=ddir, job_id="job_same"
                )
            self.assertNotEqual(plan1.cleanup_files, plan2.cleanup_files)
            self.assertTrue(Path(plan1.cleanup_files[0]).exists())
            self.assertTrue(Path(plan2.cleanup_files[0]).exists())

    def test_dsh_usage_tolerance_and_tail_chars_non_positive(self) -> None:
        import json

        ndjson = "\n".join(
            [
                json.dumps(
                    {
                        "type": "status",
                        "usage": {
                            "inputTokens": "oops",
                            "outputTokens": "12",
                            "reasoningTokens": None,
                            "cacheReadTokens": [],
                            "cacheWriteTokens": "3",
                            "cost": "1.5",
                        },
                    }
                ),
                json.dumps({"type": "final", "text": "A" * 50}),
            ]
        )
        parsed = adapters.parse_backend_output("dsh", ndjson, "raw-tail", tail_chars=500)
        assert parsed.usage is not None
        self.assertEqual(parsed.usage["input_tokens"], 0)
        self.assertEqual(parsed.usage["output_tokens"], 12)
        self.assertEqual(parsed.usage["reasoning_tokens"], 0)
        self.assertEqual(parsed.usage["cache_read_tokens"], 0)
        self.assertEqual(parsed.usage["cache_write_tokens"], 3)
        self.assertEqual(parsed.usage["cost"], 1.5)
        self.assertEqual(parsed.summary, "A" * 50)

        zero_tail = adapters.parse_backend_output("dsh", ndjson, "raw-tail", tail_chars=0)
        self.assertEqual(zero_tail.summary, "")
        neg_tail = adapters.parse_backend_output("dsh", ndjson, "raw-tail", tail_chars=-5)
        self.assertEqual(neg_tail.summary, "")

    def test_opencode_prompt_separator_blocks_option_injection(self) -> None:
        bcfg = {
            "enabled": True,
            "type": "opencode",
            "command": "opencode",
        }
        with mock.patch("server.adapters.resolve_executable", return_value=("C:/bin/opencode.exe", None)):
            plan = adapters.build_command("opencode", bcfg, prompt="--help", mode="ro")
        self.assertEqual(plan.argv[-2:], ["--", "--help"])
        self.assertEqual(plan.argv.count("--"), 1)

    def test_opencode_ro_downgrades_build_agent_and_blocks_extra_flags(self) -> None:
        from server.adapters.opencode import OpenCodeAdapter

        adapter = OpenCodeAdapter()
        bcfg = {"standalone": True, "agent": "build"}
        plan = adapter.build_command(
            name="opencode",
            bcfg=bcfg,
            exe="C:/bin/opencode.exe",
            prompt="inspect",
            model="",
            mode="ro",
            extra_args=[],
        )
        self.assertIn("--agent", plan.argv)
        self.assertIn("plan", plan.argv)
        self.assertNotIn("build", plan.argv)

        for flag in ("--agent=build", "--agent", "--auto", "--auto=true"):
            with self.subTest(flag=flag):
                with self.assertRaises(config.TurnoutError) as ctx:
                    adapter.build_command(
                        name="opencode",
                        bcfg=bcfg,
                        exe="C:/bin/opencode.exe",
                        prompt="inspect",
                        model="",
                        mode="ro",
                        extra_args=[flag],
                    )
                self.assertEqual(ctx.exception.code, "ADAPTER_ERROR")

        rw_plan = adapter.build_command(
            name="opencode",
            bcfg=bcfg,
            exe="C:/bin/opencode.exe",
            prompt="edit",
            model="",
            mode="rw",
            extra_args=[],
        )
        self.assertIn("--auto", rw_plan.argv)
        self.assertIn("build", rw_plan.argv)

    def test_opencode_usage_tolerance_and_tail_chars_non_positive(self) -> None:
        import json

        ndjson = "\n".join(
            [
                json.dumps(
                    {
                        "type": "text",
                        "part": {
                            "text": "B" * 50,
                            "tokens": {
                                "input": "bad",
                                "output": "7",
                                "reasoning": None,
                                "cache": {"read": "x", "write": 2},
                            },
                            "cost": "0.25",
                        },
                    }
                )
            ]
        )
        parsed = adapters.parse_backend_output("opencode", ndjson, "raw-tail", tail_chars=500)
        assert parsed.usage is not None
        self.assertEqual(parsed.usage["input_tokens"], 0)
        self.assertEqual(parsed.usage["output_tokens"], 7)
        self.assertEqual(parsed.usage["reasoning_tokens"], 0)
        self.assertEqual(parsed.usage["cache_read_tokens"], 0)
        self.assertEqual(parsed.usage["cache_write_tokens"], 2)
        self.assertEqual(parsed.usage["cost"], 0.25)
        self.assertEqual(parsed.summary, "B" * 50)

        zero_tail = adapters.parse_backend_output("opencode", ndjson, "raw-tail", tail_chars=0)
        self.assertEqual(zero_tail.summary, "")

    def test_adapter_registry_filters_flag_equals_value_and_unknown_options(self) -> None:
        bcfg = {
            "enabled": True,
            "type": "opencode",
            "command": "opencode",
        }
        for flag in (
            "--auto=true",
            "--permission-mode=workspace-write",
            "--approval-policy=never",
            "--agent=build",
            "--patch=/tmp/x.yml",
            "--dangerously-skip-permissions=true",
            "-y",
        ):
            with self.subTest(flag=flag):
                bad_cfg = {**bcfg, "extra_args": [flag]}
                with mock.patch("server.adapters.resolve_executable", return_value=("C:/bin/opencode.exe", None)):
                    with self.assertRaises(config.TurnoutError) as ctx:
                        adapters.build_command("opencode", bad_cfg, prompt="hi", mode="ro")
                self.assertEqual(ctx.exception.code, "ADAPTER_ERROR")

        self.assertEqual(adapters.get_allowed_mode_options("unknown_adapter_type"), set())
        self.assertIn("profile", adapters.get_allowed_mode_options("dsh"))

    def test_stream_signal_display_metadata_opencode(self) -> None:
        from server.adapters.opencode import OpenCodeAdapter

        adapter = OpenCodeAdapter()

        sig = adapter.inspect_stream_line('{"type": "step_start"}')
        self.assertEqual((sig.is_step_end, sig.in_llm_step), (False, True))
        self.assertEqual(sig, adapters.StreamSignal(is_step_end=False, in_llm_step=True))
        self.assertEqual(sig.activity, "正在推理思考…")
        self.assertEqual(sig.event_kind, "step")
        self.assertIsNone(sig.event_detail)

        sig = adapter.inspect_stream_line(
            '{"type": "tool_use", "part": {"tool": "read", "state": {"input": {"filePath": "server/jobs.py"}}}}'
        )
        self.assertEqual((sig.is_step_end, sig.in_llm_step), (False, False))
        self.assertEqual(sig.activity, "调用工具：read")
        self.assertEqual(sig.event_kind, "tool")
        self.assertEqual(sig.event_detail, "server/jobs.py")

        sig = adapter.inspect_stream_line(
            '{"type": "tool_call", "name": "bash", "input": {"command": "python -m unittest"}}'
        )
        self.assertEqual((sig.is_step_end, sig.in_llm_step), (False, False))
        self.assertEqual(sig.activity, "调用工具：bash")
        self.assertEqual(sig.event_kind, "tool")
        self.assertEqual(sig.event_detail, "python -m unittest")

        sig = adapter.inspect_stream_line('{"type": "thinking", "part": {"text": "checking layout"}}')
        self.assertEqual((sig.is_step_end, sig.in_llm_step), (False, False))
        self.assertEqual(sig.activity, "正在深度思考…")
        self.assertEqual(sig.event_kind, "thinking")
        self.assertEqual(sig.event_detail, "checking layout")

        sig = adapter.inspect_stream_line('{"type": "text", "part": {"text": "hello world"}}')
        self.assertEqual((sig.is_step_end, sig.in_llm_step), (False, False))
        self.assertEqual(sig.activity, "输出阶段回复")
        self.assertEqual(sig.event_kind, "text")
        self.assertEqual(sig.event_detail, "hello world")

        sig = adapter.inspect_stream_line('{"type": "final", "text": "done"}')
        self.assertEqual(sig.event_kind, "text")
        self.assertEqual(sig.event_detail, "done")

        for ev_type in ("step_finish", "step_end", "turn_end"):
            with self.subTest(ev_type=ev_type):
                sig = adapter.inspect_stream_line(f'{{"type": "{ev_type}"}}')
                self.assertEqual((sig.is_step_end, sig.in_llm_step), (True, False))
                self.assertEqual(sig, adapters.StreamSignal(is_step_end=True, in_llm_step=False))
                self.assertEqual(sig.activity, "步骤完成")
                self.assertEqual(sig.event_kind, "step")
                self.assertIsNone(sig.event_detail)

    def test_stream_signal_display_metadata_dsh(self) -> None:
        from server.adapters.dsh import DshAdapter

        adapter = DshAdapter()

        sig = adapter.inspect_stream_line('{"type": "status", "phase": "step_start"}')
        self.assertEqual((sig.is_step_end, sig.in_llm_step), (False, True))
        self.assertEqual(sig, adapters.StreamSignal(is_step_end=False, in_llm_step=True))
        self.assertEqual(sig.activity, "正在推理思考…")
        self.assertEqual(sig.event_kind, "step")
        self.assertIsNone(sig.event_detail)

        sig = adapter.inspect_stream_line('{"type": "status", "phase": "step_end"}')
        self.assertEqual((sig.is_step_end, sig.in_llm_step), (True, False))
        self.assertEqual(sig, adapters.StreamSignal(is_step_end=True, in_llm_step=False))
        self.assertEqual(sig.activity, "步骤完成")
        self.assertEqual(sig.event_kind, "step")
        self.assertIsNone(sig.event_detail)

        sig = adapter.inspect_stream_line('{"type": "status", "phase": "turn_end"}')
        self.assertEqual((sig.is_step_end, sig.in_llm_step), (False, False))
        self.assertEqual(sig, adapters.StreamSignal(is_step_end=False, in_llm_step=False))
        self.assertIsNone(sig.activity)

        sig = adapter.inspect_stream_line('{"type": "thinking", "text": "plan steps"}')
        self.assertEqual((sig.is_step_end, sig.in_llm_step), (False, False))
        self.assertEqual(sig.activity, "正在深度思考…")
        self.assertEqual(sig.event_kind, "thinking")
        self.assertEqual(sig.event_detail, "plan steps")

        sig = adapter.inspect_stream_line('{"type": "tool_call", "name": "grep", "arguments": {"pattern": "TODO"}}')
        self.assertEqual((sig.is_step_end, sig.in_llm_step), (False, False))
        self.assertEqual(sig.activity, "调用工具：grep")
        self.assertEqual(sig.event_kind, "tool")
        self.assertEqual(sig.event_detail, "TODO")

        sig = adapter.inspect_stream_line('{"type": "tool_use", "tool": "read", "input": {"file_path": "a.py"}}')
        self.assertEqual(sig.activity, "调用工具：read")
        self.assertEqual(sig.event_kind, "tool")
        self.assertEqual(sig.event_detail, "a.py")

        sig = adapter.inspect_stream_line('{"type": "text", "text": "draft reply"}')
        self.assertEqual((sig.is_step_end, sig.in_llm_step), (False, False))
        self.assertEqual(sig.activity, "输出阶段回复")
        self.assertEqual(sig.event_kind, "text")
        self.assertEqual(sig.event_detail, "draft reply")

        sig = adapter.inspect_stream_line('{"type": "final", "text": "final answer"}')
        self.assertEqual((sig.is_step_end, sig.in_llm_step), (False, False))
        self.assertEqual(sig.activity, "生成最终回复")
        self.assertEqual(sig.event_kind, "text")
        self.assertEqual(sig.event_detail, "final answer")

    def test_parse_log_events_opencode_structured_and_dispatch(self) -> None:
        import json

        from server.adapters.opencode import OpenCodeAdapter

        raw = "\n".join(
            [
                json.dumps({"type": "step_start", "timestamp_ms": 1700000000000}),
                json.dumps({"type": "thinking", "part": {"text": "weigh options"}}),
                json.dumps(
                    {
                        "type": "tool_use",
                        "part": {
                            "tool": "read",
                            "state": {
                                "input": {"filePath": "server/jobs.py"},
                                "status": "completed",
                                "output": "file body",
                            },
                        },
                    }
                ),
                "warning: stderr noise",
                "Error: stderr failure",
                json.dumps({"type": "text", "part": {"text": "assistant says hi"}}),
                json.dumps(
                    {
                        "type": "step_finish",
                        "part": {"reason": "stop", "tokens": {"input": 120, "output": 30, "reasoning": 7}},
                    }
                ),
            ]
        )

        adapter = OpenCodeAdapter()
        events = adapter.parse_log_events(raw, limit=200)
        self.assertEqual(len(events), 7)
        self.assertEqual([e["index"] for e in events], list(range(1, 8)))

        self.assertEqual(
            (events[0]["kind"], events[0]["title"], events[0]["detail"], events[0]["step"]),
            ("step", "步骤 1 · 开始推理", "", 1),
        )
        self.assertEqual(events[0]["timestamp_ms"], 1700000000000)
        self.assertIsNone(events[0]["tokens"])

        self.assertEqual(
            (events[1]["kind"], events[1]["title"], events[1]["detail"], events[1]["step"]),
            ("thinking", "推理思考", "weigh options", 1),
        )

        self.assertEqual(events[2]["kind"], "tool")
        self.assertEqual(events[2]["title"], "调用工具 · read")
        self.assertIn("server/jobs.py", events[2]["detail"])
        self.assertIn("状态：completed", events[2]["detail"])
        self.assertIn("结果：file body", events[2]["detail"])

        self.assertEqual(
            (events[3]["kind"], events[3]["title"], events[3]["detail"]),
            ("status", "终端输出", "warning: stderr noise"),
        )
        self.assertEqual(
            (events[4]["kind"], events[4]["title"], events[4]["detail"]),
            ("error", "终端输出", "Error: stderr failure"),
        )
        self.assertEqual(
            (events[5]["kind"], events[5]["title"], events[5]["detail"]),
            ("text", "助手输出", "assistant says hi"),
        )
        self.assertEqual(events[6]["kind"], "step")
        self.assertEqual(events[6]["title"], "步骤 1 完成")
        self.assertEqual(events[6]["detail"], "stop")
        self.assertEqual(events[6]["tokens"], {"input": 120, "output": 30, "reasoning": 7})

        self.assertEqual(adapters.parse_backend_log_events("opencode", raw, limit=200), events)

        sliced = adapters.parse_backend_log_events("opencode", raw, limit=2)
        self.assertEqual([e["index"] for e in sliced], [1, 2])
        self.assertEqual([e["title"] for e in sliced], ["助手输出", "步骤 1 完成"])
        self.assertEqual(sliced[1]["tokens"], {"input": 120, "output": 30, "reasoning": 7})
        self.assertEqual(adapter.parse_log_events(raw, limit=0), [])

    def test_parse_log_events_dsh_structured_and_dispatch(self) -> None:
        import json

        from server.adapters.dsh import DshAdapter

        raw = "\n".join(
            [
                json.dumps({"type": "status", "phase": "step_start", "ts": 1700000000}),
                json.dumps({"type": "thinking", "text": "think deeply"}),
                json.dumps(
                    {
                        "type": "tool_call",
                        "name": "read",
                        "arguments": {"file_path": "server/jobs.py"},
                        "status": "ok",
                    }
                ),
                json.dumps({"type": "tool_result", "name": "read", "output": "content here"}),
                "plain stderr line",
                "fatal: stderr failure",
                json.dumps({"type": "text", "text": "draft answer"}),
                json.dumps(
                    {
                        "type": "status",
                        "phase": "step_end",
                        "reason": "stop",
                        "usage": {"inputTokens": 50, "outputTokens": 12, "reasoningTokens": 3},
                    }
                ),
                json.dumps({"type": "final", "text": "final answer"}),
            ]
        )

        adapter = DshAdapter()
        events = adapter.parse_log_events(raw, limit=200)
        self.assertEqual(len(events), 9)
        self.assertEqual([e["index"] for e in events], list(range(1, 10)))

        self.assertEqual(
            (events[0]["kind"], events[0]["title"], events[0]["detail"], events[0]["step"]),
            ("step", "步骤 1 · 开始推理", "", 1),
        )
        self.assertEqual(events[0]["timestamp_ms"], 1700000000000)
        self.assertIsNone(events[0]["tokens"])

        self.assertEqual(
            (events[1]["kind"], events[1]["title"], events[1]["detail"]),
            ("thinking", "推理思考", "think deeply"),
        )
        self.assertEqual(events[2]["kind"], "tool")
        self.assertEqual(events[2]["title"], "调用工具 · read")
        self.assertIn("server/jobs.py", events[2]["detail"])
        self.assertIn("状态：ok", events[2]["detail"])
        self.assertEqual(
            (events[3]["kind"], events[3]["title"], events[3]["detail"]),
            ("tool", "工具结果 · read", "content here"),
        )
        self.assertEqual(
            (events[4]["kind"], events[4]["title"], events[4]["detail"]),
            ("status", "终端输出", "plain stderr line"),
        )
        self.assertEqual(
            (events[5]["kind"], events[5]["title"], events[5]["detail"]),
            ("error", "终端输出", "fatal: stderr failure"),
        )
        self.assertEqual(
            (events[6]["kind"], events[6]["title"], events[6]["detail"]),
            ("text", "助手输出", "draft answer"),
        )
        self.assertEqual(events[7]["kind"], "step")
        self.assertEqual(events[7]["title"], "步骤 1 完成")
        self.assertEqual(events[7]["detail"], "stop")
        self.assertEqual(events[7]["tokens"], {"input": 50, "output": 12, "reasoning": 3})
        self.assertEqual(
            (events[8]["kind"], events[8]["title"], events[8]["detail"]),
            ("text", "最终回复", "final answer"),
        )

        self.assertEqual(adapters.parse_backend_log_events("dsh", raw, limit=200), events)

        sliced = adapters.parse_backend_log_events("dsh", raw, limit=3)
        self.assertEqual([e["index"] for e in sliced], [1, 2, 3])
        self.assertEqual([e["title"] for e in sliced], ["助手输出", "步骤 1 完成", "最终回复"])
        self.assertEqual(sliced[1]["tokens"], {"input": 50, "output": 12, "reasoning": 3})
        self.assertEqual(adapter.parse_log_events(raw, limit=0), [])

    def test_parse_log_events_unknown_backend_plain_fallback(self) -> None:
        raw = "first plain line\n\nsecond plain line\nthird plain line\n"
        events = adapters.parse_backend_log_events("mystery_backend", raw, limit=200)
        self.assertEqual(len(events), 3)
        self.assertEqual(
            events[0],
            {
                "index": 1,
                "kind": "status",
                "title": "输出",
                "detail": "first plain line",
                "step": None,
                "timestamp_ms": None,
                "tokens": None,
            },
        )
        self.assertEqual(
            [e["detail"] for e in events],
            ["first plain line", "second plain line", "third plain line"],
        )
        self.assertEqual([e["index"] for e in events], [1, 2, 3])
        self.assertTrue(all(e["kind"] == "status" and e["title"] == "输出" for e in events))

        sliced = adapters.parse_backend_log_events("", raw, limit=2)
        self.assertEqual([e["index"] for e in sliced], [1, 2])
        self.assertEqual([e["detail"] for e in sliced], ["second plain line", "third plain line"])
        self.assertEqual(adapters.parse_backend_log_events("mystery_backend", raw, limit=0), [])

    def test_parse_log_events_preserve_long_text_output(self) -> None:
        import json

        from server.adapters.dsh import DshAdapter
        from server.adapters.opencode import OpenCodeAdapter

        long_text = "A" * 12000
        self.assertGreater(len(long_text), 1500)

        oc_events = OpenCodeAdapter().parse_log_events(
            json.dumps({"type": "text", "part": {"text": long_text}}), limit=10
        )
        self.assertEqual(len(oc_events), 1)
        self.assertEqual(oc_events[0]["kind"], "text")
        self.assertEqual(oc_events[0]["detail"], long_text)

        dsh_events = DshAdapter().parse_log_events(
            json.dumps({"type": "final", "text": long_text}), limit=10
        )
        self.assertEqual(len(dsh_events), 1)
        self.assertEqual(dsh_events[0]["kind"], "text")
        self.assertEqual(dsh_events[0]["detail"], long_text)

    def test_truncate_summary_strict_bound_and_clean_start(self) -> None:
        import re

        from server.adapters.base import _truncate_summary, _truncate_tail

        text = "\n".join(f"line {i:03d}: alpha beta gamma delta epsilon" for i in range(200))

        out = _truncate_summary(text, 200)
        self.assertLessEqual(len(out), 200)
        marker = re.search(r"\n\.\.\. \[truncated \d+ chars\] \.\.\.\n", out)
        self.assertIsNotNone(marker)
        assert marker is not None
        head = out[: marker.start()]
        tail = out[marker.end() :]
        self.assertTrue(head)
        self.assertTrue(tail)
        self.assertTrue(text.startswith(head))
        self.assertIn(text[len(head)], (" ", "\n"))
        self.assertIn(head.split()[-1], {"line", "000:", "alpha", "beta", "gamma", "delta", "epsilon"})
        self.assertTrue(text.endswith(tail))
        self.assertIn(text[len(text) - len(tail) - 1], (" ", "\n"))

        for limit in (1, 2, 5, 21, 22, 23, 40, 80, 119, 120, 200, 500, 1500):
            with self.subTest(limit=limit):
                result = _truncate_summary(text, limit)
                self.assertLessEqual(len(result), limit)
                if limit >= 120:
                    self.assertTrue(result.startswith("line 000:"))

        solid = "A" * 5000
        for limit in (1, 10, 119, 120, 500, 1500):
            with self.subTest(solid_limit=limit):
                self.assertLessEqual(len(_truncate_summary(solid, limit)), limit)

        self.assertEqual(_truncate_summary(text, None), text)
        self.assertEqual(_truncate_summary(text, 0), text)
        self.assertEqual(_truncate_summary("short text", 200), "short text")

        for limit in (1, 2, 5, 21, 22, 23, 80, 119, 120, 200, 1500):
            with self.subTest(tail_limit=limit):
                self.assertLessEqual(len(_truncate_tail(text, limit)), limit)
        self.assertEqual(_truncate_tail(text, 0), "")
        self.assertLessEqual(len(_truncate_tail(text, None)), 1500)


    def test_node_shim_prefix_passthrough(self) -> None:
        node_prefix = ["C:/node/node.exe", "C:/npm/node_modules/opencode/bin.js"]
        for btype, bcfg in (
            ("opencode", {"enabled": True, "type": "opencode", "command": "opencode"}),
            ("dsh", {"enabled": True, "type": "dsh", "command": "dsh", "profile": "headless"}),
        ):
            with self.subTest(btype=btype):
                with mock.patch("server.adapters.resolve_executable_argv", return_value=(node_prefix, None)):
                    plan = adapters.build_command(btype, bcfg, prompt="inspect", mode="ro")
                self.assertEqual(plan.argv[:2], node_prefix)
                self.assertEqual(plan.resolved_command, node_prefix[0])

        from server.adapters.opencode import OpenCodeAdapter

        proc = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch("server.adapters.opencode.subprocess.run", return_value=proc) as run:
            res = OpenCodeAdapter().list_models("opencode", {}, exe=node_prefix, env={})
        self.assertEqual(run.call_args.args[0][:3], [*node_prefix, "models"])
        self.assertEqual(res["models"], [])

    def test_dsh_rejects_malicious_profile_and_session_id(self) -> None:
        from server.adapters.dsh import DshAdapter

        adapter = DshAdapter()
        for profile in ("headless; rm -rf /", "--profile=evil", "bad profile", "../etc"):
            with self.subTest(profile=profile):
                with self.assertRaises(config.TurnoutError) as ctx:
                    adapter.build_command(
                        name="dsh",
                        bcfg={"profile": profile},
                        exe="Z:/dsh.cmd",
                        prompt="inspect",
                        model="",
                        mode="rw",
                        extra_args=[],
                    )
                self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")
        for session_id in ("--session-id=evil", "abc; whoami", "$(id)", "a b", "../escape"):
            with self.subTest(session_id=session_id):
                with self.assertRaises(config.TurnoutError) as ctx:
                    adapter.build_command(
                        name="dsh",
                        bcfg={"profile": "headless"},
                        exe="Z:/dsh.cmd",
                        prompt="inspect",
                        model="",
                        mode="rw",
                        extra_args=[],
                        session_id=session_id,
                    )
                self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")

    def test_dsh_turn_end_does_not_double_count_steps(self) -> None:
        import json

        from server.adapters.dsh import DshAdapter

        adapter = DshAdapter()
        sig = adapter.inspect_stream_line('{"type": "status", "phase": "turn_end"}')
        self.assertFalse(sig.is_step_end)
        self.assertIs(sig.in_llm_step, False)

        raw = "\n".join(
            [
                json.dumps({"type": "status", "phase": "step_start"}),
                json.dumps({"type": "status", "phase": "step_end", "reason": "stop"}),
                json.dumps({"type": "status", "phase": "turn_end"}),
            ]
        )
        events = adapter.parse_log_events(raw, limit=200)
        completed = [e for e in events if e["title"].endswith("完成")]
        self.assertEqual(len(completed), 1)
        self.assertEqual(completed[0]["title"], "步骤 1 完成")
        self.assertEqual(len(events), 2)

    def test_opencode_ro_forces_plan_agent_and_blocks_worktree(self) -> None:
        from server.adapters.opencode import OpenCodeAdapter

        adapter = OpenCodeAdapter()
        for agent in ("", "build", "PLAN", "plan"):
            with self.subTest(agent=agent):
                plan = adapter.build_command(
                    name="opencode",
                    bcfg={"standalone": True, "agent": agent},
                    exe="C:/bin/opencode.exe",
                    prompt="inspect",
                    model="",
                    mode="ro",
                    extra_args=[],
                )
                self.assertIn("--agent", plan.argv)
                self.assertEqual(plan.argv[plan.argv.index("--agent") + 1], "plan")
        for agent in ("custom", "reviewer", "build2"):
            with self.subTest(agent=agent):
                with self.assertRaises(config.TurnoutError) as ctx:
                    adapter.build_command(
                        name="opencode",
                        bcfg={"standalone": True, "agent": agent},
                        exe="C:/bin/opencode.exe",
                        prompt="inspect",
                        model="",
                        mode="ro",
                        extra_args=[],
                    )
                self.assertEqual(ctx.exception.code, "ADAPTER_ERROR")
        for flag in ("--worktree", "-w", "--worktree=foo", "-w=foo"):
            with self.subTest(flag=flag):
                with self.assertRaises(config.TurnoutError) as ctx:
                    adapter.build_command(
                        name="opencode",
                        bcfg={"standalone": True, "agent": "plan"},
                        exe="C:/bin/opencode.exe",
                        prompt="inspect",
                        model="",
                        mode="ro",
                        extra_args=[flag],
                    )
                self.assertEqual(ctx.exception.code, "ADAPTER_ERROR")
        with self.assertRaises(config.TurnoutError) as ctx:
            adapter.build_command(
                name="opencode",
                bcfg={"standalone": True, "agent": "plan"},
                exe="C:/bin/opencode.exe",
                prompt="inspect",
                model="",
                mode="ro",
                extra_args=[],
                session_id="--evil",
            )
        self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")

    def test_opencode_step_finish_tool_calls_keeps_in_llm_step(self) -> None:
        from server.adapters.opencode import OpenCodeAdapter

        adapter = OpenCodeAdapter()
        sig = adapter.inspect_stream_line('{"type": "step_finish", "part": {"reason": "tool-calls"}}')
        self.assertTrue(sig.is_step_end)
        self.assertIs(sig.in_llm_step, True)
        self.assertEqual(sig.activity, "步骤完成")
        self.assertEqual(sig.event_kind, "step")

        sig = adapter.inspect_stream_line('{"type": "step_finish", "part": {"reason": "stop"}}')
        self.assertTrue(sig.is_step_end)
        self.assertIs(sig.in_llm_step, False)

        sig = adapter.inspect_stream_line('{"type": "step_finish"}')
        self.assertTrue(sig.is_step_end)
        self.assertIs(sig.in_llm_step, False)

    def test_deeply_nested_json_lines_do_not_raise(self) -> None:
        from server.adapters.dsh import DshAdapter
        from server.adapters.opencode import OpenCodeAdapter

        deep_lines = (
            "[" * 2000 + "]" * 2000,
            '{"a":' * 2000 + "null" + "}" * 2000,
        )
        neutral = adapters.StreamSignal(is_step_end=False, in_llm_step=None)
        for adapter in (OpenCodeAdapter(), DshAdapter()):
            for line in deep_lines:
                with self.subTest(adapter=adapter.adapter_type, prefix=line[:8]):
                    self.assertEqual(adapter.inspect_stream_line(line), neutral)
                    events = adapter.parse_log_events(line, limit=10)
                    self.assertIsInstance(events, list)
                    self.assertEqual(adapter.parse_output(line, "raw-tail", tail_chars=100).summary, "raw-tail")

    def test_unknown_backend_type_not_ready_and_falls_back(self) -> None:
        cfg = {
            "default_backend": "legacy",
            "priority": ["legacy", "dsh"],
            "routing": {
                "cheap": {"backend": "legacy", "model": ""},
                "strong": {"backend": "legacy", "model": ""},
                "ro": "follow_cheap",
            },
            "backends": {
                "legacy": {"enabled": True, "type": "nonexistent_cli", "command": "legacy-cli"},
                "dsh": {"enabled": True, "type": "dsh", "command": "dsh", "models": {"cheap": "deepseek-flash"}},
            },
        }
        with mock.patch("server.adapters.resolve_executable", side_effect=lambda cmd: (f"/bin/{cmd}", None)):
            bname, _bcfg, model, warn = adapters.resolve_route(cfg, requested="auto", tier="cheap", mode="rw")
            self.assertEqual(bname, "dsh")
            self.assertEqual(model, "deepseek-flash")
            self.assertIsNotNone(warn)
            assert warn is not None
            self.assertIn("适配器未注册", warn)

            auto_cfg = {**cfg, "routing": {"cheap": "auto", "strong": "auto", "ro": "follow_cheap"}}
            bname_auto, _ = adapters.select_backend(auto_cfg, requested="auto", tier="cheap", mode="rw")
            self.assertEqual(bname_auto, "dsh")

            with self.assertRaises(config.TurnoutError) as ctx:
                adapters.resolve_route(cfg, requested="legacy", tier="cheap", mode="rw")
            self.assertEqual(ctx.exception.code, "NO_BACKEND_AVAILABLE")

    def test_dsh_api_probe_handles_http_exception_and_recursion(self) -> None:
        import http.client

        from server.adapters import dsh as dsh_mod

        env = {"DEEPSEEK_API_KEY": "sk-test", "DEEPSEEK_BASE_URL": "https://api.deepseek.com"}
        for exc in (http.client.BadStatusLine("bad status"), RecursionError("too deep")):
            with self.subTest(exc=type(exc).__name__):
                with mock.patch.object(dsh_mod.urllib.request, "urlopen", side_effect=exc):
                    self.assertEqual(dsh_mod._probe_deepseek_api_models(env), [])

        class _DeepResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return ("[" * 2000 + "]" * 2000).encode("utf-8")

        with mock.patch.object(dsh_mod.urllib.request, "urlopen", return_value=_DeepResp()):
            self.assertEqual(dsh_mod._probe_deepseek_api_models(env), [])

    def test_dsh_profile_and_patch_path_options_are_exposed_and_clearable(self) -> None:
        from server.adapters.dsh import DshAdapter

        adapter = DshAdapter()
        spec_keys = {opt.key for opt in adapter.option_specs}
        self.assertTrue({"profile", "patch_path"} <= spec_keys)
        self.assertTrue({"profile", "patch_path"} <= adapter.allowed_option_keys())

        plan = adapter.build_command(
            name="dsh",
            bcfg={"profile": "", "patch_path": ""},
            exe="Z:/dsh.cmd",
            prompt="hi",
            model="",
            mode="rw",
            extra_args=[],
        )
        self.assertEqual(plan.argv[plan.argv.index("--profile") + 1], "headless")
        self.assertNotIn("--patch", plan.argv)


if __name__ == "__main__":
    unittest.main()
