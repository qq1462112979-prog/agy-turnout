import json
import tempfile
import unittest
from pathlib import Path

from server import config, hook_runner


class TestHooks(unittest.TestCase):
    def test_pre_invocation_injects_once_and_reinjects_on_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            payload = {"conversationId": "conv-1"}

            first = hook_runner.handle_pre_invocation(payload, ddir)
            self.assertIn("injectSteps", first)
            steps = first["injectSteps"]
            self.assertEqual(len(steps), 1)
            msg = steps[0]["systemMessage"]["systemMessage"]
            self.assertIn("[Turnout State] dispatch=auto", msg)

            second = hook_runner.handle_pre_invocation(payload, ddir)
            self.assertEqual(second, {})

            config.set_modes(dispatch_mode="manual", data_dir=ddir)
            changed = hook_runner.handle_pre_invocation(payload, ddir)
            self.assertIn("injectSteps", changed)
            self.assertEqual(hook_runner.handle_pre_invocation(payload, ddir), {})

            config.set_modes(dispatch_mode="auto", delegation_level="aggressive", data_dir=ddir)
            level_changed = hook_runner.handle_pre_invocation(payload, ddir)
            self.assertIn("injectSteps", level_changed)
            msg2 = level_changed["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("delegation=aggressive", msg2)

    def test_pre_invocation_manual_directive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            config.set_modes(dispatch_mode="manual", data_dir=ddir)
            res = hook_runner.handle_pre_invocation({"conversationId": "conv-m"}, ddir)
            msg = res["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("dispatch=manual", msg)
            self.assertIn("Do NOT auto-delegate to Turnout", msg)

    def test_pre_tool_use_ignores_non_turnout_tools(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            payload = {
                "toolCall": {"name": "read_file", "args": {"path": "a.txt"}},
                "conversationId": "conv-1",
                "lastUserInput": "hello",
            }
            res = hook_runner.handle_pre_tool_use(payload, ddir)
            self.assertEqual(res, {"decision": "allow"})

    def test_pre_tool_use_overwrite_direct_and_wrapped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            payload = {
                "toolCall": {"name": "turnout_run", "args": {"prompt": "hi", "files": ["a.py"]}},
                "conversationId": "conv-abc",
                "lastUserInput": "do work",
            }
            res = hook_runner.handle_pre_tool_use(payload, ddir)
            self.assertEqual(res["decision"], "allow")
            self.assertEqual(res["overwrite"], {"conversation_id": "conv-abc"})

            wrapped_payload = {
                "toolCall": {
                    "name": "call_mcp_tool",
                    "args": {
                        "ToolName": "turnout_run",
                        "Arguments": {"prompt": "hi", "files": ["a.py"]},
                    },
                },
                "conversationId": "conv-abc",
                "lastUserInput": "do work",
            }
            wrapped_res = hook_runner.handle_pre_tool_use(wrapped_payload, ddir)
            self.assertEqual(wrapped_res["decision"], "allow")
            self.assertEqual(
                wrapped_res["overwrite"],
                {"Arguments": {"prompt": "hi", "files": ["a.py"], "conversation_id": "conv-abc"}},
            )
            self.assertNotIn(
                "conversation_id",
                wrapped_payload["toolCall"]["args"]["Arguments"],
            )

            provided_direct = {
                "toolCall": {
                    "name": "turnout_run",
                    "args": {"prompt": "hi", "conversation_id": "already"},
                },
                "conversationId": "conv-abc",
                "lastUserInput": "do work",
            }
            res_direct = hook_runner.handle_pre_tool_use(provided_direct, ddir)
            self.assertEqual(res_direct, {"decision": "allow"})

            provided_wrapped = {
                "toolCall": {
                    "name": "call_mcp_tool",
                    "args": {
                        "ToolName": "turnout_run",
                        "Arguments": {"prompt": "hi", "conversation_id": "already"},
                    },
                },
                "conversationId": "conv-abc",
                "lastUserInput": "do work",
            }
            res_wrapped = hook_runner.handle_pre_tool_use(provided_wrapped, ddir)
            self.assertEqual(res_wrapped, {"decision": "allow"})

    def test_pre_tool_use_manual_gating(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            config.set_modes(dispatch_mode="manual", data_dir=ddir)
            tool_call = {"name": "turnout_run", "args": {"prompt": "hi"}}

            denied = hook_runner.handle_pre_tool_use(
                {"toolCall": tool_call, "conversationId": "c1", "lastUserInput": "please fix the bug"},
                ddir,
            )
            self.assertEqual(denied["decision"], "ask")
            self.assertIn("手动模式", denied["reason"])
            self.assertEqual(denied["overwrite"], {"conversation_id": "c1"})

            for text in ("please use Turnout to delegate", "请用子代理处理"):
                allowed = hook_runner.handle_pre_tool_use(
                    {"toolCall": tool_call, "conversationId": "c1", "lastUserInput": text},
                    ddir,
                )
                self.assertEqual(allowed["decision"], "allow")
                self.assertEqual(allowed["overwrite"], {"conversation_id": "c1"})

    def test_hooks_json_valid_and_expected_events(self) -> None:
        hooks_path = Path(__file__).resolve().parent.parent / "hooks.json"
        data = json.loads(hooks_path.read_text(encoding="utf-8"))
        self.assertIsInstance(data, dict)
        self.assertIn("agy-turnout-lifecycle", data)
        lifecycle = data["agy-turnout-lifecycle"]
        self.assertIn("PreInvocation", lifecycle)
        self.assertIn("PreToolUse", lifecycle)
        self.assertEqual(
            lifecycle["PreInvocation"][0]["command"],
            "python -m server.hook_runner pre-invocation",
        )
        self.assertIn("matcher", lifecycle["PreToolUse"][0])
        self.assertEqual(
            lifecycle["PreToolUse"][0]["hooks"][0]["command"],
            "python -m server.hook_runner pre-tool-use",
        )


if __name__ == "__main__":
    unittest.main()
