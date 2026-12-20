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

    def test_unsupported_adapter_rejected(self) -> None:
        bcfg = {"enabled": True, "type": "codex", "command": "codex"}
        with mock.patch("server.adapters.resolve_executable", return_value=("codex", None)):
            with self.assertRaises(config.TurnoutError) as ctx:
                adapters.build_command("codex", bcfg, prompt="hi")
        self.assertEqual(ctx.exception.code, "ADAPTER_ERROR")


if __name__ == "__main__":
    unittest.main()
