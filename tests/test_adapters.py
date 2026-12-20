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
                return adapters.CommandPlan(
                    backend=name,
                    backend_type=self.adapter_type,
                    model=model,
                    argv=[exe, "exec", prompt],
                    resolved_command=exe,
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


if __name__ == "__main__":
    unittest.main()
