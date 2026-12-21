import json
import tempfile
import unittest
from pathlib import Path

from server import config, jobs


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
            backup = ddir / "secrets_vault.json.corrupt"
            self.assertTrue(backup.exists())
            self.assertEqual(backup.read_text(encoding="utf-8"), corrupt)

            malformed = json.dumps({"version": 1, "slots": "not-a-list"})
            vault.write_text(malformed, encoding="utf-8")
            with self.assertRaises(config.TurnoutError) as ctx2:
                config.list_secret_slots(data_dir=ddir)
            self.assertEqual(ctx2.exception.code, "CONFIG_INVALID")
            self.assertEqual(vault.read_text(encoding="utf-8"), malformed)
            self.assertEqual(backup.read_text(encoding="utf-8"), malformed)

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
