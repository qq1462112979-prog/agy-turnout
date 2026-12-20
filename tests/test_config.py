import os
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

    def test_job_id_validation_blocks_traversal(self) -> None:
        self.assertEqual(config.validate_job_id("job_123_abcd"), "job_123_abcd")
        for bad in ("../job_1", "job/../../etc", "", "bad-id"):
            with self.assertRaises(config.TurnoutError):
                config.validate_job_id(bad)

    def test_probe_env_presence_only_boolean(self) -> None:
        with mock.patch.dict(os.environ, {"MY_TEST_SECRET_KEY": "top-secret-value"}, clear=False):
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
            probed = config.probe_backends(cfg)
            self.assertEqual(probed[0]["env_present"], {"MY_TEST_SECRET_KEY": True, "MISSING_KEY_XYZ": False})
            self.assertNotIn("top-secret-value", str(probed))


if __name__ == "__main__":
    unittest.main()
