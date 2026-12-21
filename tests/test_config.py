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


if __name__ == "__main__":
    unittest.main()
