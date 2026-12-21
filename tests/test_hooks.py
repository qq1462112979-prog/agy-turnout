import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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

    def test_pre_invocation_compact_reinjects(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            base = {
                "conversationId": "conv-compact",
                "invocationNum": 0,
                "initialNumSteps": 5,
                "lastUserInput": "normal question",
            }
            self.assertIn("injectSteps", hook_runner.handle_pre_invocation(base, ddir))
            self.assertEqual(hook_runner.handle_pre_invocation(base, ddir), {})

            non_zero = dict(base, invocationNum=1, lastUserInput="/compact")
            self.assertEqual(hook_runner.handle_pre_invocation(non_zero, ddir), {})

            compact = dict(base, lastUserInput="please /compact this session")
            res = hook_runner.handle_pre_invocation(compact, ddir)
            self.assertIn("injectSteps", res)
            self.assertEqual(
                hook_runner.handle_pre_invocation(
                    dict(base, lastUserInput="after compact"), ddir
                ),
                {},
            )

    def test_pre_invocation_periodic_and_reset_reinjection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            payload = {
                "conversationId": "conv-step",
                "invocationNum": 0,
                "initialNumSteps": 10,
                "lastUserInput": "start",
            }
            self.assertIn("injectSteps", hook_runner.handle_pre_invocation(payload, ddir))
            self.assertEqual(
                hook_runner.handle_pre_invocation(
                    dict(payload, invocationNum=1, initialNumSteps=49), ddir
                ),
                {},
            )
            self.assertEqual(
                hook_runner.handle_pre_invocation(
                    dict(payload, invocationNum=2, initialNumSteps=50), ddir
                ),
                {},
            )
            periodic = hook_runner.handle_pre_invocation(
                dict(payload, invocationNum=0, initialNumSteps=50), ddir
            )
            self.assertIn("injectSteps", periodic)
            self.assertEqual(
                hook_runner.handle_pre_invocation(
                    dict(payload, invocationNum=3, initialNumSteps=51), ddir
                ),
                {},
            )
            reset = hook_runner.handle_pre_invocation(
                dict(payload, invocationNum=4, initialNumSteps=5), ddir
            )
            self.assertIn("injectSteps", reset)
            state = json.loads(
                (ddir / ".turnout_hook_state.json").read_text(encoding="utf-8")
            )
            self.assertIsInstance(state["conv-step"], dict)
            self.assertEqual(state["conv-step"]["step"], 5)
            self.assertIn("fp", state["conv-step"])

    def test_pre_invocation_legacy_string_state_compatible(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            config.set_modes(dispatch_mode="auto", data_dir=ddir)
            cfg, _, _ = config.load_config(ddir)
            fp, _ = hook_runner._build_state_fingerprint(cfg)
            state_path = ddir / ".turnout_hook_state.json"
            state_path.write_text(json.dumps({"conv-old": fp}), encoding="utf-8")
            payload = {
                "conversationId": "conv-old",
                "invocationNum": 0,
                "initialNumSteps": 3,
            }
            self.assertEqual(hook_runner.handle_pre_invocation(payload, ddir), {})
            config.set_modes(dispatch_mode="manual", data_dir=ddir)
            res = hook_runner.handle_pre_invocation(payload, ddir)
            self.assertIn("injectSteps", res)

    def test_pre_invocation_missing_conversation_id_no_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            for payload in (
                {"invocationNum": 0, "lastUserInput": "hello"},
                {"conversationId": "   ", "invocationNum": 0, "lastUserInput": "hello"},
            ):
                payload["artifactDirectoryPath"] = str(ddir)
                first = hook_runner.handle_pre_invocation(payload, ddir)
                second = hook_runner.handle_pre_invocation(payload, ddir)
                self.assertIn("injectSteps", first)
                self.assertIn("injectSteps", second)
            state_path = ddir / "scratch" / ".turnout_hook_state.json"
            self.assertFalse(state_path.exists())

    def test_main_pre_invocation_flushes_stdout_before_state_write(self) -> None:
        class TrackingStdout(io.StringIO):
            def __init__(self) -> None:
                super().__init__()
                self.order: list[str] = []

            def write(self, text: str) -> int:
                if text.strip():
                    self.order.append("stdout")
                return super().write(text)

        with tempfile.TemporaryDirectory() as tmp:
            artifact = Path(tmp)
            payload = {
                "conversationId": "conv-order",
                "invocationNum": 0,
                "initialNumSteps": 0,
                "lastUserInput": "hello",
                "artifactDirectoryPath": str(artifact),
            }
            out = TrackingStdout()
            real_persist = hook_runner._persist_state

            def tracking_persist(path: Path, state: dict) -> None:
                out.order.append("state")
                real_persist(path, state)

            with mock.patch("sys.stdin", io.StringIO(json.dumps(payload))), mock.patch(
                "sys.stdout", out
            ), mock.patch.object(hook_runner, "_persist_state", side_effect=tracking_persist):
                rc = hook_runner.main(["pre-invocation"])
            self.assertEqual(rc, 0)
            parsed = json.loads(out.getvalue())
            self.assertIn("injectSteps", parsed)
            self.assertEqual(out.order, ["stdout", "state"])
            self.assertTrue(
                (artifact / "scratch" / ".turnout_hook_state.json").exists()
            )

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

    def test_pre_tool_use_manual_negation_does_not_bypass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            config.set_modes(dispatch_mode="manual", data_dir=ddir)
            tool_call = {"name": "turnout_run", "args": {"prompt": "hi"}}
            texts = (
                "不要用 turnout 派发",
                "别用 dsh 子代理",
                "不用委派",
                "禁止使用 turnout",
                "不要走 turnout",
                "别走子代理",
                "不要委派子代理",
                "别委派 turnout",
                "don't use turnout",
                "Do not use Turnout",
                "no turnout please",
                "not turnout now",
                "without turnout",
                "never use subagent",
            )
            for text in texts:
                res = hook_runner.handle_pre_tool_use(
                    {
                        "toolCall": tool_call,
                        "conversationId": "c-neg",
                        "lastUserInput": text,
                    },
                    ddir,
                )
                self.assertEqual(res["decision"], "ask", msg=text)
                self.assertEqual(res["overwrite"], {"conversation_id": "c-neg"})

    def test_pre_tool_use_wrapped_arguments_string_protection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            valid_payload = {
                "toolCall": {
                    "name": "call_mcp_tool",
                    "args": {
                        "ToolName": "turnout_run",
                        "Arguments": json.dumps({"prompt": "hi", "files": ["a.py"]}),
                    },
                },
                "conversationId": "conv-str",
                "lastUserInput": "do work",
            }
            res = hook_runner.handle_pre_tool_use(valid_payload, ddir)
            self.assertEqual(res["decision"], "allow")
            self.assertEqual(
                res["overwrite"],
                {
                    "Arguments": {
                        "prompt": "hi",
                        "files": ["a.py"],
                        "conversation_id": "conv-str",
                    }
                },
            )

            for bad_args in (
                "{not valid json",
                json.dumps(["a", "b"]),
                json.dumps("text"),
                ["raw", "list"],
            ):
                payload = {
                    "toolCall": {
                        "name": "call_mcp_tool",
                        "args": {"ToolName": "turnout_run", "Arguments": bad_args},
                    },
                    "conversationId": "conv-bad",
                    "lastUserInput": "do work",
                }
                bad_res = hook_runner.handle_pre_tool_use(payload, ddir)
                self.assertEqual(bad_res["decision"], "allow", msg=repr(bad_args))
                self.assertNotIn("overwrite", bad_res, msg=repr(bad_args))

    def test_pre_tool_use_fail_closed_on_error(self) -> None:
        out = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO("{not-json")), mock.patch(
            "sys.stdout", out
        ):
            rc = hook_runner.main(["pre-tool-use"])
        self.assertEqual(rc, 0)
        result = json.loads(out.getvalue())
        self.assertEqual(result["decision"], "ask")
        self.assertEqual(
            result["reason"],
            "Turnout hook internal error; please confirm tool call.",
        )

        out2 = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO("{}")), mock.patch(
            "sys.stdout", out2
        ), mock.patch.object(
            hook_runner, "handle_pre_tool_use", side_effect=RuntimeError("boom")
        ):
            rc2 = hook_runner.main(["pre-tool-use"])
        self.assertEqual(rc2, 0)
        result2 = json.loads(out2.getvalue())
        self.assertEqual(result2["decision"], "ask")
        self.assertEqual(
            result2["reason"],
            "Turnout hook internal error; please confirm tool call.",
        )

    def test_script_runs_from_non_plugin_cwd(self) -> None:
        plugin_root = Path(__file__).resolve().parent.parent
        script = plugin_root / "server" / "hook_runner.py"
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            payload = {
                "conversationId": "conv-sub",
                "invocationNum": 0,
                "initialNumSteps": 0,
                "lastUserInput": "hello",
                "artifactDirectoryPath": str(cwd),
            }
            env = dict(os.environ)
            env.pop("PYTHONPATH", None)
            env["AGY_TURNOUT_DATA_DIR"] = str(cwd / "data")
            proc = subprocess.run(
                [sys.executable, str(script), "pre-invocation"],
                input=json.dumps(payload),
                text=True,
                encoding="utf-8",
                capture_output=True,
                cwd=str(cwd),
                env=env,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            result = json.loads(proc.stdout)
            self.assertIn("injectSteps", result)
            msg = result["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("[Turnout State]", msg)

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
            "python server/hook_runner.py pre-invocation",
        )
        self.assertEqual(
            lifecycle["PreToolUse"][0]["matcher"],
            "(?i).*(mcp|turnout).*",
        )
        self.assertEqual(
            lifecycle["PreToolUse"][0]["hooks"][0]["command"],
            "python server/hook_runner.py pre-tool-use",
        )


if __name__ == "__main__":
    unittest.main()
