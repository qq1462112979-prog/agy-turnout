import contextlib
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from server import adapters, config, hook_runner, secret_vault


class TestOverrideSecretScope(unittest.TestCase):
    def test_native_gate_propagates_cfg_for_dynamic_override_keywords(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp) / "data"
            ws = Path(tmp) / "ws"
            ws.mkdir(parents=True)
            ddir.mkdir(parents=True)

            cfg = copy.deepcopy(config.DEFAULT_CONFIG)
            cfg["dispatch_mode"] = "auto"
            cfg["delegation_level"] = "max"
            backend = copy.deepcopy(cfg["backends"]["opencode"])
            backend["enabled"] = True
            backend["command"] = "customrelay"
            cfg["backends"]["customrelay"] = backend
            config.save_config(cfg, ddir)

            base_payload = {
                "toolCall": {
                    "name": "invoke_subagent",
                    "args": {"TypeName": "research"},
                },
                "conversationId": "conv-custom-override",
                "workspacePaths": [str(ws)],
                "cwd": str(ws),
            }
            with mock.patch.object(
                hook_runner,
                "resolve_executable",
                return_value=("C:/fake/relay.exe", None),
            ):
                denied = hook_runner._evaluate_native_gate(
                    dict(base_payload, lastUserInput="please handle this"),
                    ddir,
                )
                self.assertEqual(denied["decision"], "deny")

                allowed = hook_runner._evaluate_native_gate(
                    dict(base_payload, lastUserInput="don't use customrelay"),
                    ddir,
                )
                self.assertEqual(allowed["decision"], "allow")

            self.assertFalse(
                hook_runner._instance_last_input_matches_override(
                    "don't use customrelay", None
                )
            )
            self.assertTrue(
                hook_runner._instance_last_input_matches_override(
                    "don't use customrelay", cfg
                )
            )

    def test_infer_backend_unknown_key_returns_wildcard(self) -> None:
        self.assertIn("opencode", adapters.registered_adapter_types())
        self.assertEqual(
            secret_vault._infer_backend_for_env_key("ZZ_UNCLAIMED_CREDENTIAL_9"),
            "*",
        )

    def test_infer_backend_failure_is_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            legacy_secret = "sk-legacy-should-not-widen"
            env_path = data / ".env"
            env_bytes = f"DEEPSEEK_API_KEY={legacy_secret}\n".encode("utf-8")
            env_path.write_bytes(env_bytes)
            stderr = io.StringIO()
            vault_path = secret_vault.secrets_vault_path(data)

            with mock.patch.object(
                adapters,
                "infer_backend_for_secret_key",
                side_effect=RuntimeError("registry broken"),
            ):
                with self.assertRaises(config.TurnoutError) as ctx:
                    secret_vault._infer_backend_for_env_key("DEEPSEEK_API_KEY")
                self.assertEqual(ctx.exception.code, "ADAPTER_ERROR")

                with contextlib.redirect_stderr(stderr):
                    with self.assertRaises(config.TurnoutError) as slots_ctx:
                        secret_vault.list_secret_slots(data_dir=data)
                    self.assertEqual(slots_ctx.exception.code, "ADAPTER_ERROR")
                    with self.assertRaises(config.TurnoutError) as load_ctx:
                        secret_vault.load_secrets(data)
                    self.assertEqual(load_ctx.exception.code, "ADAPTER_ERROR")

                # Failed migration must not persist anything or destroy legacy .env.
                self.assertEqual(env_path.read_bytes(), env_bytes)
                self.assertFalse(vault_path.exists())

                # Failed inference still must not expose the secret as a global '*' secret.
                with self.assertRaises(config.TurnoutError) as add_ctx:
                    secret_vault.add_secret_slot(
                        "DEEPSEEK_API_KEY", "sk-new-value", data_dir=data
                    )
                self.assertEqual(add_ctx.exception.code, "ADAPTER_ERROR")

            self.assertNotIn(legacy_secret, stderr.getvalue())
            for exc in (ctx.exception, slots_ctx.exception, load_ctx.exception):
                self.assertNotIn(legacy_secret, str(exc))
                self.assertNotIn(legacy_secret, json.dumps(exc.to_dict()))

            # Once inference recovers, the untouched legacy .env migrates successfully.
            migrated = secret_vault.list_secret_slots(data_dir=data)
            self.assertEqual(len(migrated), 1)
            self.assertEqual(migrated[0]["env_key"], "DEEPSEEK_API_KEY")
            self.assertEqual(migrated[0]["backend"], "dsh")
            self.assertTrue(vault_path.exists())
            self.assertEqual(
                secret_vault.load_secrets(data, backend="dsh")["DEEPSEEK_API_KEY"],
                legacy_secret,
            )

    def test_stale_allowed_secret_keys_constant_removed(self) -> None:
        self.assertFalse(hasattr(secret_vault, "ALLOWED_SECRET_KEYS"))
        self.assertFalse(hasattr(config, "ALLOWED_SECRET_KEYS"))
        self.assertIn("DEEPSEEK_API_KEY", secret_vault.allowed_secret_keys())


if __name__ == "__main__":
    unittest.main()
