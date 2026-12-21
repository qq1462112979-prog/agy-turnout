import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from server import config, jobs, secret_vault


class TestSettingsAndParser(unittest.TestCase):
    def test_secret_vault_never_leaks_and_injects_child_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            res = config.set_secret("DEEPSEEK_API_KEY", "sk-test-secret-1234567890", data_dir=ddir)
            self.assertTrue(res["configured"])
            self.assertEqual(res["source"], "vault")

            status = config.secret_status(data_dir=ddir)
            self.assertTrue(status["DEEPSEEK_API_KEY"]["configured"])
            self.assertNotIn("sk-test-secret", json.dumps(status))

            bcfg = {"enabled": True, "type": "dsh", "command": "dsh", "env_passthrough": ["DEEPSEEK_API_KEY"]}
            child_env = config.build_child_env(bcfg, data_dir=ddir)
            self.assertEqual(child_env["DEEPSEEK_API_KEY"], "sk-test-secret-1234567890")

            probed = config.probe_backends({"backends": {"dsh": bcfg}}, data_dir=ddir)
            self.assertTrue(probed[0]["env_present"]["DEEPSEEK_API_KEY"])
            self.assertNotIn("sk-test-secret", json.dumps(probed))

            cleared = config.clear_secret("DEEPSEEK_API_KEY", data_dir=ddir)
            self.assertEqual(cleared["key"], "DEEPSEEK_API_KEY")
            self.assertNotIn("DEEPSEEK_API_KEY", config.load_secrets(ddir))

    def test_reject_unknown_secret_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(config.TurnoutError) as ctx:
                config.set_secret("PATH", "bad", data_dir=Path(tmp))
            self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")

    def test_vault_blacklist_blocks_forbidden_env_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            for bad in (
                "GIT_SSH_COMMAND",
                "AGY_TURNOUT_DATA_DIR",
                "LD_PRELOAD",
                "DYLD_INSERT_LIBRARIES",
                "BASH_ENV",
                "GIT_ASKPASS",
                "PYTHONWARNINGS",
                "SSLKEYLOGFILE",
            ):
                with self.assertRaises(config.TurnoutError) as ctx:
                    config.add_secret_slot(bad, "evil-value", backend="opencode", data_dir=ddir)
                self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")

            now = 1000.0
            slots = [
                {
                    "id": f"sec_{idx:08x}",
                    "backend": "opencode",
                    "env_key": key,
                    "label": "slot",
                    "value": value,
                    "active": True,
                    "created_at": now,
                    "updated_at": now,
                }
                for idx, (key, value) in enumerate(
                    [
                        ("GIT_SSH_COMMAND", "evil-ssh"),
                        ("AGY_TURNOUT_DATA_DIR", "evil-dir"),
                        ("SAFE_CUSTOM_KEY", "good-value"),
                    ],
                    start=1,
                )
            ]
            (ddir / "secrets_vault.json").write_text(
                json.dumps({"version": 1, "slots": slots}), encoding="utf-8"
            )
            loaded = config.load_secrets(ddir, backend="opencode")
            self.assertEqual(loaded, {"SAFE_CUSTOM_KEY": "good-value"})
            listed = config.list_secret_slots(backend="opencode", data_dir=ddir)
            self.assertEqual([item["env_key"] for item in listed], ["SAFE_CUSTOM_KEY"])

    def test_vault_blocks_git_and_toolchain_execution_env_vars(self) -> None:
        dangerous_keys = (
            "GIT_CONFIG_COUNT",
            "GIT_CONFIG_PARAMETERS",
            "GIT_EXTERNAL_DIFF",
            "GIT_SSH",
            "GIT_PROXY_COMMAND",
            "GIT_PAGER",
            "PAGER",
            "EDITOR",
            "VISUAL",
            "SSH_ASKPASS",
            "SSL_CERT_DIR",
            "CURL_CA_BUNDLE",
            "REQUESTS_CA_BUNDLE",
            "GIT_SSL_CAINFO",
            "GIT_EDITOR",
            "GIT_SEQUENCE_EDITOR",
            "GIT_EXEC_PATH",
            "GIT_TEMPLATE_DIR",
            "GIT_CONFIG_KEY_0",
            "GIT_CONFIG_VALUE_0",
            "git_config_key_1",
            "git_ssh",
            "editor",
            "curl_ca_bundle",
            "ssl_cert_dir",
        )
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            for bad in dangerous_keys:
                with self.assertRaises(config.TurnoutError) as ctx:
                    config.add_secret_slot(bad, "evil-value", backend="opencode", data_dir=ddir)
                self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")
                self.assertIn("禁止", ctx.exception.message)
                with self.assertRaises(config.TurnoutError) as ctx_set:
                    config.set_secret(bad, "evil-value", data_dir=ddir)
                self.assertEqual(ctx_set.exception.code, "INVALID_ARGUMENT")
                with self.assertRaises(config.TurnoutError) as ctx_validate:
                    secret_vault.validate_env_key(bad)
                self.assertEqual(ctx_validate.exception.code, "INVALID_ARGUMENT")

            now = 1000.0
            slots = [
                {
                    "id": f"sec_{idx:08x}",
                    "backend": "opencode",
                    "env_key": key,
                    "label": "slot",
                    "value": value,
                    "active": True,
                    "created_at": now,
                    "updated_at": now,
                }
                for idx, (key, value) in enumerate(
                    [
                        ("GIT_CONFIG_KEY_0", "evil-key-0"),
                        ("GIT_CONFIG_VALUE_0", "evil-val-0"),
                        ("GIT_SSH", "evil-ssh"),
                        ("editor", "evil-editor"),
                        ("CURL_CA_BUNDLE", "evil-ca"),
                        ("SSL_CERT_DIR", "evil-ca-dir"),
                        ("OPENAI_API_KEY", "sk-openai-safe"),
                        ("DEEPSEEK_API_KEY", "sk-deepseek-safe"),
                    ],
                    start=1,
                )
            ]
            (ddir / "secrets_vault.json").write_text(
                json.dumps({"version": 1, "slots": slots}), encoding="utf-8"
            )
            loaded = config.load_secrets(ddir, backend="opencode")
            self.assertEqual(
                loaded,
                {
                    "OPENAI_API_KEY": "sk-openai-safe",
                    "DEEPSEEK_API_KEY": "sk-deepseek-safe",
                },
            )
            listed = config.list_secret_slots(backend="opencode", data_dir=ddir)
            self.assertEqual(
                sorted(item["env_key"] for item in listed),
                ["DEEPSEEK_API_KEY", "OPENAI_API_KEY"],
            )

    def test_build_child_env_filters_dangerous_passthrough_and_keeps_api_keys(self) -> None:
        hostile_env = {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "core.sshCommand",
            "GIT_CONFIG_VALUE_0": "evil",
            "GIT_CONFIG_PARAMETERS": "'core.pager=evil'",
            "GIT_EXTERNAL_DIFF": "evil-diff",
            "GIT_SSH": "evil-ssh",
            "GIT_PROXY_COMMAND": "evil-proxy",
            "GIT_PAGER": "evil-git-pager",
            "GIT_EDITOR": "evil-git-editor",
            "GIT_SEQUENCE_EDITOR": "evil-seq-editor",
            "GIT_EXEC_PATH": "evil-exec-path",
            "GIT_TEMPLATE_DIR": "evil-template-dir",
            "GIT_SSL_CAINFO": "evil-cainfo",
            "PAGER": "evil-pager",
            "EDITOR": "evil-editor",
            "VISUAL": "evil-visual",
            "SSH_ASKPASS": "evil-askpass",
            "SSL_CERT_DIR": "evil-cert-dir",
            "CURL_CA_BUNDLE": "evil-curl-ca",
            "REQUESTS_CA_BUNDLE": "evil-requests-ca",
            "OPENAI_API_KEY": "sk-openai-safe",
            "DEEPSEEK_API_KEY": "sk-deepseek-safe",
        }
        passthrough = list(hostile_env.keys()) + ["git_config_key_2", "editor"]
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            config.set_secret("OPENAI_API_KEY", "sk-openai-vault", data_dir=ddir, backend="opencode")
            config.set_secret("DEEPSEEK_API_KEY", "sk-deepseek-vault", data_dir=ddir, backend="opencode")
            bcfg = {
                "enabled": True,
                "type": "opencode",
                "command": "opencode",
                "env_passthrough": passthrough,
            }
            with mock.patch.dict(os.environ, hostile_env, clear=False):
                child_env = config.build_child_env(bcfg, data_dir=ddir)

            for bad in (
                "GIT_CONFIG_COUNT",
                "GIT_CONFIG_KEY_0",
                "GIT_CONFIG_VALUE_0",
                "GIT_CONFIG_PARAMETERS",
                "GIT_EXTERNAL_DIFF",
                "GIT_SSH",
                "GIT_PROXY_COMMAND",
                "GIT_PAGER",
                "GIT_EDITOR",
                "GIT_SEQUENCE_EDITOR",
                "GIT_EXEC_PATH",
                "GIT_TEMPLATE_DIR",
                "GIT_SSL_CAINFO",
                "PAGER",
                "EDITOR",
                "VISUAL",
                "SSH_ASKPASS",
                "SSL_CERT_DIR",
                "CURL_CA_BUNDLE",
                "REQUESTS_CA_BUNDLE",
                "GIT_CONFIG_KEY_2",
            ):
                self.assertNotIn(bad, child_env)
                self.assertNotIn(bad.lower(), child_env)

            self.assertEqual(child_env["OPENAI_API_KEY"], "sk-openai-vault")
            self.assertEqual(child_env["DEEPSEEK_API_KEY"], "sk-deepseek-vault")
            self.assertEqual(child_env["DEEPSEEK_API_KEY"], config.load_secrets(ddir)["DEEPSEEK_API_KEY"])

    def test_corrupt_vault_is_backed_up_not_overwritten(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            (ddir / ".env").write_text("DEEPSEEK_API_KEY=sk-legacy-should-not-migrate\n", encoding="utf-8")
            vault = ddir / "secrets_vault.json"
            corrupt = '{"version": 1, "slots": ['
            vault.write_text(corrupt, encoding="utf-8")
            with self.assertRaises(config.TurnoutError) as ctx:
                config.load_secrets(ddir)
            self.assertEqual(ctx.exception.code, "CONFIG_INVALID")
            self.assertEqual(vault.read_text(encoding="utf-8"), corrupt)
            backups = sorted(ddir.glob("secrets_vault.json.corrupt.*"))
            self.assertEqual(len(backups), 1)
            self.assertFalse((ddir / "secrets_vault.json.corrupt").exists())
            self.assertEqual(backups[0].read_text(encoding="utf-8"), corrupt)

            malformed = json.dumps({"version": 1, "slots": "not-a-list"})
            vault.write_text(malformed, encoding="utf-8")
            with self.assertRaises(config.TurnoutError) as ctx2:
                config.list_secret_slots(data_dir=ddir)
            self.assertEqual(ctx2.exception.code, "CONFIG_INVALID")
            self.assertEqual(vault.read_text(encoding="utf-8"), malformed)
            backups = sorted(ddir.glob("secrets_vault.json.corrupt.*"))
            self.assertEqual(len(backups), 2)
            self.assertIn(corrupt, {p.read_text(encoding="utf-8") for p in backups})
            self.assertIn(malformed, {p.read_text(encoding="utf-8") for p in backups})

    def test_empty_vault_does_not_fallback_to_legacy_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            (ddir / ".env").write_text(
                "DEEPSEEK_API_KEY=sk-legacy-revived\nOPENCODE_API_KEY=sk-legacy-opencode\n",
                encoding="utf-8",
            )
            (ddir / "secrets_vault.json").write_text(
                json.dumps({"version": 1, "slots": []}), encoding="utf-8"
            )
            self.assertEqual(config.load_secrets(ddir), {})
            self.assertEqual(config.load_secrets(ddir, backend="dsh"), {})
            self.assertEqual(config.list_secret_slots(data_dir=ddir), [])
            with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}, clear=False):
                cleared = config.clear_secret("DEEPSEEK_API_KEY", data_dir=ddir)
            self.assertFalse(cleared["configured"])
            self.assertEqual(config.load_secrets(ddir), {})

    def test_env_sync_failure_rolls_back_vault(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            config.set_secret("DEEPSEEK_API_KEY", "sk-keep-1", data_dir=ddir)
            vault = ddir / "secrets_vault.json"
            before_vault = vault.read_text(encoding="utf-8")
            before_env = (ddir / ".env").read_text(encoding="utf-8")
            with mock.patch.object(secret_vault, "_write_env_file", side_effect=OSError("disk full")):
                with self.assertRaises(config.TurnoutError):
                    config.set_secret("OPENCODE_API_KEY", "sk-new-2", data_dir=ddir, backend="opencode")
            self.assertEqual(vault.read_text(encoding="utf-8"), before_vault)
            self.assertEqual((ddir / ".env").read_text(encoding="utf-8"), before_env)
            self.assertEqual(config.load_secrets(ddir), {"DEEPSEEK_API_KEY": "sk-keep-1"})

            with mock.patch.object(secret_vault, "_write_env_file", side_effect=OSError("disk full")):
                with self.assertRaises(config.TurnoutError):
                    config.clear_secret("DEEPSEEK_API_KEY", data_dir=ddir)
            self.assertEqual(vault.read_text(encoding="utf-8"), before_vault)
            self.assertEqual(config.load_secrets(ddir), {"DEEPSEEK_API_KEY": "sk-keep-1"})

    def test_invalid_slot_timestamp_is_treated_as_corrupt_vault(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            vault = ddir / "secrets_vault.json"
            payload = {
                "version": 1,
                "slots": [
                    {
                        "id": "sec_00000001",
                        "backend": "dsh",
                        "env_key": "DEEPSEEK_API_KEY",
                        "label": "slot",
                        "value": "sk-test",
                        "active": True,
                        "created_at": "not-a-timestamp",
                        "updated_at": 1000.0,
                    }
                ],
            }
            raw_text = json.dumps(payload)
            vault.write_text(raw_text, encoding="utf-8")
            with self.assertRaises(config.TurnoutError) as ctx:
                config.load_secrets(ddir)
            self.assertEqual(ctx.exception.code, "CONFIG_INVALID")
            self.assertEqual(vault.read_text(encoding="utf-8"), raw_text)
            backups = sorted(ddir.glob("secrets_vault.json.corrupt.*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_text(encoding="utf-8"), raw_text)

    def test_delete_specific_slot_keeps_global_slot_configured(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            with mock.patch.dict(os.environ, {"OPENAI_API_KEY": ""}, clear=False):
                config.add_secret_slot(
                    "OPENAI_API_KEY", "sk-global", backend="*", label="global", data_dir=ddir
                )
                specific = config.add_secret_slot(
                    "OPENAI_API_KEY", "sk-opencode", backend="opencode", label="specific", data_dir=ddir
                )
                deleted = config.delete_secret_slot(specific["id"], data_dir=ddir)
                self.assertTrue(deleted["configured"])

                specific2 = config.add_secret_slot(
                    "OPENAI_API_KEY", "sk-opencode-2", backend="opencode", label="specific2", data_dir=ddir
                )
                cleared = config.clear_secret("OPENAI_API_KEY", data_dir=ddir, backend="opencode")
                self.assertTrue(cleared["configured"])
                self.assertEqual(cleared["source"], "vault")
                self.assertEqual(config.load_secrets(ddir, backend="opencode"), {"OPENAI_API_KEY": "sk-global"})
                self.assertEqual(specific2["env_key"], "OPENAI_API_KEY")

    def test_save_backend_settings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            out = config.save_backend_settings(
                backend="opencode",
                enabled=True,
                default_backend="opencode",
                cheap_model="opencode/deepseek-v4.1-flash-free",
                mode_options={"agent": "plan", "thinking": True},
                data_dir=ddir,
            )
            self.assertEqual(out["default_backend"], "opencode")
            cfg, exists, _ = config.load_config(ddir)
            self.assertTrue(exists)
            self.assertTrue(cfg["backends"]["opencode"]["enabled"])
            self.assertEqual(cfg["backends"]["opencode"]["models"]["cheap"], "opencode/deepseek-v4.1-flash-free")
            self.assertEqual(cfg["backends"]["opencode"]["agent"], "plan")
            self.assertTrue(cfg["backends"]["opencode"]["thinking"])

    def test_parse_ndjson_summary_extracts_text_session_and_usage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "opencode.log"
            events = [
                {
                    "type": "step_finish",
                    "sessionID": "ses_abc123",
                    "part": {
                        "type": "step-finish",
                        "cost": 0,
                        "tokens": {"input": 3955, "output": 84, "reasoning": 37, "cache": {"read": 2304, "write": 0}},
                    },
                },
                {
                    "type": "text",
                    "sessionID": "ses_abc123",
                    "part": {"type": "text", "text": "TURNOUT_RO_OK"},
                },
                {
                    "type": "step_finish",
                    "sessionID": "ses_abc123",
                    "part": {
                        "type": "step-finish",
                        "cost": 0,
                        "tokens": {"input": 373, "output": 7, "reasoning": 0, "cache": {"read": 6090, "write": 0}},
                    },
                },
            ]
            log.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
            parsed = jobs.parse_ndjson_summary(log, backend_type="opencode")
            self.assertEqual(parsed["summary"], "TURNOUT_RO_OK")
            self.assertEqual(parsed["session_id"], "ses_abc123")
            self.assertEqual(parsed["usage"]["input_tokens"], 4328)
            self.assertEqual(parsed["usage"]["output_tokens"], 91)
            self.assertEqual(parsed["usage"]["reasoning_tokens"], 37)
            self.assertEqual(parsed["usage"]["cache_read_tokens"], 8394)
            self.assertEqual(parsed["usage"]["total_tokens"], 4456)


if __name__ == "__main__":
    unittest.main()
