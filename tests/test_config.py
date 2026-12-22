import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from server import config


class TestConfig(unittest.TestCase):
    def test_missing_config_falls_back_safely(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg, exists, path = config.load_config(Path(tmp))
            self.assertFalse(exists)
            self.assertEqual(path.name, "config.json")
            self.assertFalse(cfg["backends"]["opencode"]["enabled"])
            self.assertFalse(cfg["backends"]["dsh"]["enabled"])
            self.assertEqual(cfg["priority"], ["opencode", "dsh"])

    def test_set_modes_persists_atomically(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            res = config.set_modes(
                dispatch_mode="manual",
                view_mode="monitor",
                delegation_level="aggressive",
                data_dir=ddir,
            )
            self.assertEqual(res["dispatch_mode"], "manual")
            self.assertEqual(res["delegation_level"], "aggressive")
            self.assertEqual(res["view_mode"], "monitor")
            self.assertEqual(res["rules_sync"], "skipped_pending_poc")

            cfg, exists, _ = config.load_config(ddir)
            self.assertTrue(exists)
            self.assertEqual(cfg["dispatch_mode"], "manual")
            self.assertEqual(cfg["delegation_level"], "aggressive")
            self.assertEqual(cfg["view_mode"], "monitor")

    def test_invalid_mode_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(config.TurnoutError) as ctx:
                config.set_modes(dispatch_mode="invalid", data_dir=Path(tmp))
            self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")
            with self.assertRaises(config.TurnoutError) as ctx2:
                config.set_modes(delegation_level="ultra", data_dir=Path(tmp))
            self.assertEqual(ctx2.exception.code, "INVALID_ARGUMENT")

    def test_load_config_validation_hardening(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            (data / "config.json").write_text(
                json.dumps(
                    {
                        "apply_policy": "yolo",
                        "limits": {
                            "headless_preamble": "false",
                            "worktree_base": "invalid-base",
                        },
                        "backends": ["not", "a", "dict"],
                    }
                ),
                encoding="utf-8",
            )
            cfg, exists, _ = config.load_config(data)
            self.assertTrue(exists)
            self.assertEqual(cfg["apply_policy"], "review")
            self.assertIs(cfg["limits"]["headless_preamble"], True)
            self.assertEqual(cfg["limits"]["worktree_base"], "workspace")
            self.assertIsInstance(cfg["backends"], dict)

            (data / "config.json").write_text(
                json.dumps(
                    {
                        "limits": {"headless_preamble": False, "worktree_base": "head"},
                        "backends": {
                            "broken": "not-a-dict",
                            "opencode": {
                                "enabled": False,
                                "type": "opencode",
                                "command": "opencode",
                            },
                        },
                    }
                ),
                encoding="utf-8",
            )
            cfg2, _, _ = config.load_config(data)
            self.assertNotIn("broken", cfg2["backends"])
            self.assertIn("opencode", cfg2["backends"])
            self.assertIs(cfg2["limits"]["headless_preamble"], False)
            self.assertEqual(cfg2["limits"]["worktree_base"], "head")

    def test_validate_cwd_rejects_null_byte_as_invalid_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(config.validate_cwd(tmp), Path(tmp).resolve())
            with self.assertRaises(config.TurnoutError) as ctx:
                config.validate_cwd(str(Path(tmp) / "bad\x00name"))
            self.assertEqual(ctx.exception.code, "INVALID_CWD")
            with self.assertRaises(config.TurnoutError) as ctx2:
                config.validate_cwd("relative/path")
            self.assertEqual(ctx2.exception.code, "INVALID_CWD")

    def test_auto_model_discovery_skips_unavailable_enabled_backend(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            cfg = {
                "version": 1,
                "default_backend": "auto",
                "backends": {
                    "broken": {
                        "enabled": True,
                        "type": "dsh",
                        "command": "definitely-missing-cli-xyz-1984",
                        "profile": "headless",
                        "extra_args": [],
                    },
                    "working": {
                        "enabled": True,
                        "type": "dsh",
                        "command": sys.executable,
                        "profile": "headless",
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
                res = config.list_backend_models("auto", data_dir=data)
            self.assertEqual(calls, ["working"])
            self.assertEqual(res["backend"], "working")

    def test_secret_redaction(self) -> None:
        raw = "Authorization: Bearer abcdefghij12345 sk-1234567890abcdef API_KEY=supersecretvalue"
        out = config.redact_secrets(raw)
        self.assertNotIn("abcdefghij12345", out)
        self.assertNotIn("sk-1234567890abcdef", out)
        self.assertNotIn("supersecretvalue", out)
        self.assertIn("[REDACTED]", out)

    def test_secret_redaction_json_forms(self) -> None:
        raw = '{"API_KEY": "my-secret-value", "api_token": "abc123456"}'
        out = config.redact_secrets(raw)
        self.assertNotIn("my-secret-value", out)
        self.assertNotIn("abc123456", out)
        self.assertIn('"API_KEY": "[REDACTED]"', out)
        self.assertIn('"api_token": "[REDACTED]"', out)

    def test_import_secret_vault_without_circular_import(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        proc = subprocess.run(
            [sys.executable, "-c", "import server.secret_vault"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, msg=f"stdout={proc.stdout}\nstderr={proc.stderr}")

    def test_env_passthrough_blocks_forbidden_keys(self) -> None:
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(
            os.environ,
            {
                "LD_PRELOAD": "/tmp/evil.so",
                "AGY_TURNOUT_DEPTH": "9",
                "SAFE_PASSTHROUGH_KEY": "safe-value",
            },
            clear=False,
        ):
            bcfg = {
                "type": "dsh",
                "env_passthrough": [
                    "LD_PRELOAD",
                    "AGY_TURNOUT_DEPTH",
                    "TURNOUT_DATA_DIR",
                    "SAFE_PASSTHROUGH_KEY",
                ],
            }
            child_env = config.build_child_env(bcfg, data_dir=Path(td), backend_name="dsh")
            self.assertNotIn("LD_PRELOAD", child_env)
            self.assertNotIn("TURNOUT_DATA_DIR", child_env)
            self.assertEqual(child_env.get("AGY_TURNOUT_DEPTH"), "10")
            self.assertEqual(child_env.get("SAFE_PASSTHROUGH_KEY"), "safe-value")
            with self.assertRaises(config.TurnoutError) as ctx:
                config.build_child_env(
                    {"type": "dsh", "env_passthrough": "NOT_A_LIST"},
                    data_dir=Path(td),
                    backend_name="dsh",
                )
            self.assertEqual(ctx.exception.code, "CONFIG_INVALID")

    def test_job_id_validation_blocks_traversal(self) -> None:
        self.assertEqual(config.validate_job_id("job_123_abcd"), "job_123_abcd")
        for bad in ("../job_1", "job/../../etc", "", "bad-id"):
            with self.assertRaises(config.TurnoutError):
                config.validate_job_id(bad)

    def test_probe_env_presence_only_boolean(self) -> None:
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(
            os.environ, {"MY_TEST_SECRET_KEY": "top-secret-value"}, clear=False
        ):
            cfg = {
                "backends": {
                    "opencode": {
                        "enabled": False,
                        "type": "opencode",
                        "command": "definitely-nonexistent-cli-xyz",
                        "env_passthrough": ["MY_TEST_SECRET_KEY", "MISSING_KEY_XYZ"],
                    }
                }
            }
            probed = config.probe_backends(cfg, data_dir=Path(td))
            self.assertEqual(probed[0]["env_present"], {"MY_TEST_SECRET_KEY": True, "MISSING_KEY_XYZ": False})
            self.assertNotIn("top-secret-value", str(probed))

    def test_default_dsh_models_and_compact_list_tiers(self) -> None:
        from server import turnout_mcp

        self.assertEqual(config.DEFAULT_CONFIG["backends"]["dsh"]["models"], {"cheap": "", "strong": ""})

        summary = {
            "dispatch_mode": "auto",
            "delegation_level": "balanced",
            "delegation_policy": "route simple tasks to tier='cheap' and complex tasks to tier='strong'",
            "view_mode": "minimal",
            "default_backend": "dsh",
            "backends": [
                {
                    "name": "dsh",
                    "enabled": True,
                    "available": True,
                    "models": {"cheap": "opaque-model-v9", "strong": "opaque-model-v10"},
                },
                {
                    "name": "opencode",
                    "enabled": True,
                    "available": True,
                    "models": {"cheap": "", "strong": ""},
                },
            ],
        }
        text = turnout_mcp._compact_list_text(summary)
        self.assertIn("default=dsh", text)
        self.assertIn("dsh[cheap,strong]", text)
        self.assertIn("opencode[default]", text)
        self.assertNotIn("opaque-model-v9", text)
        self.assertNotIn("opaque-model-v10", text)

    def test_multi_slot_and_custom_env_secret_vault(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data = Path(td)
            # Legacy .env auto-migration
            (data / ".env").write_text("DEEPSEEK_API_KEY=sk-legacy-0001\n", encoding="utf-8")
            migrated = config.list_secret_slots(backend="dsh", data_dir=data)
            self.assertEqual(len(migrated), 1)
            self.assertEqual(migrated[0]["env_key"], "DEEPSEEK_API_KEY")
            self.assertTrue(migrated[0]["active"])
            self.assertNotIn("sk-legacy-0001", str(migrated))

            # Add second relay slot for same env_key and switch active slot
            slot2 = config.add_secret_slot(
                "DEEPSEEK_API_KEY",
                "sk-relay-0002",
                backend="dsh",
                label="备用号",
                activate=True,
                data_dir=data,
            )
            self.assertTrue(slot2["active"])
            self.assertEqual(config.load_secrets(data, backend="dsh")["DEEPSEEK_API_KEY"], "sk-relay-0002")

            # Reactivate slot 1
            config.activate_secret_slot(migrated[0]["id"], data_dir=data)
            self.assertEqual(config.load_secrets(data, backend="dsh")["DEEPSEEK_API_KEY"], "sk-legacy-0001")

            # Add custom env var under opencode and verify child env passthrough
            custom = config.add_secret_slot(
                "OPENAI_API_KEY",
                "sk-custom-openai-999",
                backend="opencode",
                label="主力",
                activate=True,
                data_dir=data,
            )
            self.assertEqual(custom["env_key"], "OPENAI_API_KEY")
            child_env = config.build_child_env({"type": "opencode", "env_passthrough": []}, data_dir=data, backend_name="opencode")
            self.assertEqual(child_env.get("OPENAI_API_KEY"), "sk-custom-openai-999")
            # Deleting active slot promotes remaining sibling
            config.delete_secret_slot(migrated[0]["id"], data_dir=data)
            self.assertEqual(config.load_secrets(data, backend="dsh")["DEEPSEEK_API_KEY"], "sk-relay-0002")

            # Forbidden OS env vars are rejected
            with self.assertRaises(config.TurnoutError) as ctx:
                config.add_secret_slot("PATH", "/evil", backend="opencode", data_dir=data)
            self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")

    def test_server_modules_do_not_shadow_stdlib(self) -> None:
        import sys
        from pathlib import Path

        server_dir = Path(__file__).resolve().parent.parent / "server"
        stdlib_names = set(getattr(sys, "stdlib_module_names", ()))
        for py_file in server_dir.glob("*.py"):
            stem = py_file.stem
            if stem == "__init__":
                continue
            self.assertNotIn(
                stem,
                stdlib_names,
                f"server/{py_file.name} shadows Python stdlib module '{stem}' when running scripts inside server/",
            )

    def _patch_windows_env(self):
        import types

        return mock.patch.object(config, "os", types.SimpleNamespace(name="nt", sep=os.sep))

    def test_resolve_executable_argv_unwraps_cmd_to_native_exe(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            native = root / "node_modules" / "fake-cli" / "native.exe"
            native.parent.mkdir(parents=True)
            native.write_text("", encoding="utf-8")
            shim = root / "fake-cli.cmd"
            shim.write_text(
                '@echo off\r\n"%~dp0\\node_modules\\fake-cli\\native.exe" %*\r\n',
                encoding="utf-8",
            )
            with self._patch_windows_env(), mock.patch.object(config.shutil, "which", return_value=str(shim)):
                argv, reason = config.resolve_executable_argv("fake-cli")
                self.assertIsNone(reason)
                self.assertEqual(argv, [str(native.resolve())])
                legacy_exe, legacy_reason = config.resolve_executable("fake-cli")
                self.assertIsNone(legacy_reason)
                self.assertEqual(legacy_exe, str(native.resolve()))

    def test_resolve_executable_argv_unwraps_npm_node_cmd_shim(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            node_exe = root / "node.exe"
            node_exe.write_text("", encoding="utf-8")
            entry_js = root / "node_modules" / "fake-cli" / "bin" / "cli.js"
            entry_js.parent.mkdir(parents=True)
            entry_js.write_text("", encoding="utf-8")
            shim = root / "fake-cli.cmd"
            shim.write_text(
                '@ECHO off\r\nSET "_prog=node"\r\n"%_prog%" "%~dp0\\node_modules\\fake-cli\\bin\\cli.js" %*\r\n',
                encoding="utf-8",
            )
            with self._patch_windows_env(), mock.patch.object(config.shutil, "which", return_value=str(shim)):
                argv, reason = config.resolve_executable_argv("fake-cli")
            self.assertIsNone(reason)
            self.assertEqual(argv, [str(node_exe.resolve()), str(entry_js.resolve())])

            # Fallback to shutil.which("node") when no sibling node.exe exists
            node_exe.unlink()
            external_node = root / "bin" / "node.exe"
            external_node.parent.mkdir(parents=True)
            external_node.write_text("", encoding="utf-8")

            def fake_which(name: str) -> str | None:
                if name == "node":
                    return str(external_node)
                return str(shim)

            with self._patch_windows_env(), mock.patch.object(config.shutil, "which", side_effect=fake_which):
                argv2, reason2 = config.resolve_executable_argv("fake-cli")
            self.assertIsNone(reason2)
            self.assertEqual(argv2, [str(external_node.resolve()), str(entry_js.resolve())])

    def test_windows_unwrappable_script_wrappers_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cmd_shim = root / "fake-cli.cmd"
            cmd_shim.write_text("@echo off\r\necho hello\r\n", encoding="utf-8")
            ps1_shim = root / "other-cli.ps1"
            ps1_shim.write_text("Write-Host 'hello'\r\n", encoding="utf-8")
            with self._patch_windows_env(), mock.patch.object(config.shutil, "which", return_value=str(cmd_shim)):
                argv, reason = config.resolve_executable_argv("fake-cli")
                self.assertIsNone(argv)
                self.assertIsNotNone(reason)
                self.assertIn("拒绝执行无法安全解包的 Windows 脚本包装器", reason)
                self.assertEqual(config.resolve_executable("fake-cli"), (None, reason))
            with self._patch_windows_env(), mock.patch.object(config.shutil, "which", return_value=str(ps1_shim)):
                argv2, reason2 = config.resolve_executable_argv("other-cli")
            self.assertIsNone(argv2)
            self.assertIsNotNone(reason2)
            self.assertIn("拒绝执行无法安全解包的 Windows 脚本包装器", reason2)

    def test_version_matches_plugin_json(self) -> None:
        import server

        repo_root = Path(__file__).resolve().parent.parent
        plugin = json.loads((repo_root / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(server.__version__, plugin["version"])

    def test_config_example_top_level_keys_match_default_config(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        example = json.loads((repo_root / "config.example.json").read_text(encoding="utf-8"))
        self.assertIsInstance(example, dict)
        self.assertEqual(set(example.keys()), set(config.DEFAULT_CONFIG.keys()))

    def test_default_priority_not_hardcoded_and_user_override_preserved(self) -> None:
        self.assertEqual(config.DEFAULT_CONFIG["priority"], [])
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            cfg, exists, _ = config.load_config(data)
            self.assertFalse(exists)
            self.assertEqual(cfg["priority"], ["opencode", "dsh"])

            (data / "config.json").write_text(
                json.dumps({"priority": ["custom-b", "custom-a"]}),
                encoding="utf-8",
            )
            cfg2, _, _ = config.load_config(data)
            self.assertEqual(cfg2["priority"], ["custom-b", "custom-a"])

            (data / "config.json").write_text(
                json.dumps(
                    {
                        "priority": [],
                        "backends": {
                            "custom": {"enabled": False, "type": "custom", "command": "custom-cli"}
                        },
                    }
                ),
                encoding="utf-8",
            )
            cfg3, _, _ = config.load_config(data)
            self.assertIn("custom", cfg3["priority"])

    def test_warm_session_ttl_min_defaults_and_fallback(self) -> None:
        self.assertEqual(config.DEFAULT_WARM_SESSION_TTL_MIN, 20)
        self.assertEqual(config.MIN_WARM_SESSION_TTL_MIN, 0)
        self.assertEqual(config.MAX_WARM_SESSION_TTL_MIN, 1440)
        self.assertEqual(config.DEFAULT_CONFIG["backends"]["opencode"]["warm_session_ttl_min"], 20)
        self.assertEqual(config.DEFAULT_CONFIG["backends"]["dsh"]["warm_session_ttl_min"], 20)
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            cfg, exists, _ = config.load_config(data)
            self.assertFalse(exists)
            self.assertEqual(config.get_backend_warm_session_ttl_min(cfg, "opencode"), 20)
            self.assertEqual(config.get_backend_warm_session_ttl_min(cfg, "missing"), 20)
            self.assertEqual(config.get_backend_warm_session_ttl_min(cfg, None), 20)

            # Old config without field + custom backend gets fallback 20
            (data / "config.json").write_text(
                json.dumps(
                    {
                        "backends": {
                            "legacy": {"enabled": False, "type": "custom"},
                            "weird": {"enabled": False, "type": "custom", "warm_session_ttl_min": True},
                            "bad": {"enabled": False, "type": "custom", "warm_session_ttl_min": 99999},
                            "custom5": {"enabled": False, "type": "custom", "warm_session_ttl_min": 5},
                        }
                    }
                ),
                encoding="utf-8",
            )
            cfg2, _, _ = config.load_config(data)
            self.assertEqual(cfg2["backends"]["legacy"]["warm_session_ttl_min"], 20)
            self.assertEqual(cfg2["backends"]["weird"]["warm_session_ttl_min"], 20)
            self.assertEqual(cfg2["backends"]["bad"]["warm_session_ttl_min"], 20)
            self.assertEqual(cfg2["backends"]["custom5"]["warm_session_ttl_min"], 5)
            # Default backends missing from raw still get 20 via merge/normalization
            self.assertEqual(cfg2["backends"]["opencode"]["warm_session_ttl_min"], 20)

    def test_warm_session_ttl_min_save_valid_and_reject_invalid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            for value in (0, 5, 60, 1440):
                res = config.save_backend_settings(
                    backend="opencode", warm_session_ttl_min=value, data_dir=data
                )
                self.assertEqual(res["backends"][0]["warm_session_ttl_min"], value)
                cfg, _, _ = config.load_config(data)
                self.assertEqual(cfg["backends"]["opencode"]["warm_session_ttl_min"], value)
                self.assertEqual(config.get_backend_warm_session_ttl_min(cfg, "opencode"), value)
            for bad in (-1, 1441, True, "20", 20.5):
                with self.assertRaises(config.TurnoutError) as ctx:
                    config.save_backend_settings(
                        backend="opencode", warm_session_ttl_min=bad, data_dir=data  # type: ignore[arg-type]
                    )
                self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")
            cfg_after, _, _ = config.load_config(data)
            self.assertEqual(cfg_after["backends"]["opencode"]["warm_session_ttl_min"], 1440)

    def test_probe_backends_includes_warm_session_ttl_min(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = {
                "backends": {
                    "a": {"enabled": False, "type": "custom", "command": "nonexistent-xyz", "warm_session_ttl_min": 7},
                    "b": {"enabled": False, "type": "custom", "command": "nonexistent-xyz"},
                }
            }
            probed = {item["name"]: item for item in config.probe_backends(cfg, data_dir=Path(td))}
            self.assertEqual(probed["a"]["warm_session_ttl_min"], 7)
            self.assertEqual(probed["b"]["warm_session_ttl_min"], 20)

    def test_validate_cli_token_blocks_injection_payloads(self) -> None:
        from server.adapters.base import normalize_exe_prefix, validate_cli_token

        self.assertEqual(validate_cli_token("session_123", "session_id"), "session_123")
        self.assertEqual(validate_cli_token("headless", "profile"), "headless")
        self.assertEqual(validate_cli_token("model:deepseek/v4@2026-01", "model"), "model:deepseek/v4@2026-01")
        bad_values = [
            'x" & echo pwn & rem ',
            "x' & echo pwn",
            " -flag",
            "-flag",
            "--profile",
            "has space",
            "a&b",
            "a|b",
            "a;b",
            "a>b",
            "a<b",
            "a^b",
            "a%b",
            "a$b",
            "a`b",
            "a(b)",
            "../etc",
            "a..b",
            "",
            "line\nbreak",
            "tab\tchar",
            "A" * 129,
        ]
        for bad in bad_values:
            with self.assertRaises(config.TurnoutError, msg=f"payload should be rejected: {bad!r}") as ctx:
                validate_cli_token(bad, "session_id")
            self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")

        self.assertEqual(normalize_exe_prefix("C:/bin/cli.exe"), ["C:/bin/cli.exe"])
        self.assertEqual(normalize_exe_prefix(["C:/bin/node.exe", "entry.js"]), ["C:/bin/node.exe", "entry.js"])
        for empty in ("", "   ", []):
            with self.assertRaises(config.TurnoutError) as ctx:
                normalize_exe_prefix(empty)  # type: ignore[arg-type]
            self.assertEqual(ctx.exception.code, "ADAPTER_ERROR")


if __name__ == "__main__":
    unittest.main()
