import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from server import config, hook_runner


class TestHooks(unittest.TestCase):
    @contextmanager
    def _ready_gate(self, ddir: Path, dispatch: str = "auto"):
        config.set_modes(dispatch_mode=dispatch, data_dir=ddir)
        config.save_backend_settings(
            backend="opencode", enabled=True, data_dir=ddir
        )
        with mock.patch.object(
            hook_runner,
            "resolve_executable",
            return_value=("C:/fake/opencode.exe", None),
        ):
            yield

    def _payload(
        self,
        ws: Path,
        name: str,
        args: dict,
        *,
        conv: str = "conv-gate",
        user: str = "do the task",
        artifact: Path | None = None,
    ) -> dict:
        payload = {
            "toolCall": {"name": name, "args": args},
            "conversationId": conv,
            "lastUserInput": user,
            "workspacePaths": [str(ws)],
            "cwd": str(ws),
        }
        if artifact is not None:
            payload["artifactDirectoryPath"] = str(artifact)
        return payload

    def test_pre_invocation_injects_once_and_reinjects_on_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            payload = {"conversationId": "conv-1"}

            first = hook_runner.handle_pre_invocation(payload, ddir)
            self.assertIn("injectSteps", first)
            steps = first["injectSteps"]
            self.assertEqual(len(steps), 1)
            msg = steps[0]["systemMessage"]["systemMessage"]
            self.assertIn(
                "[Turnout State] dispatch=auto apply=review ready=none "
                "routing=cheap=auto,strong=auto,ro=follow_cheap.",
                msg,
            )
            self.assertIn("Orchestrator-Worker:", msg)

            second = hook_runner.handle_pre_invocation(payload, ddir)
            self.assertEqual(second, {})

            config.set_modes(dispatch_mode="manual", data_dir=ddir)
            changed = hook_runner.handle_pre_invocation(payload, ddir)
            self.assertIn("injectSteps", changed)
            msg_manual = changed["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("[Turnout State] dispatch=manual apply=review", msg_manual)
            self.assertIn("Do NOT auto-delegate to Turnout", msg_manual)
            self.assertEqual(hook_runner.handle_pre_invocation(payload, ddir), {})

            config.set_modes(
                dispatch_mode="auto", apply_policy="auto_apply", data_dir=ddir
            )
            apply_changed = hook_runner.handle_pre_invocation(payload, ddir)
            self.assertIn("injectSteps", apply_changed)
            msg_apply = apply_changed["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("dispatch=auto apply=auto", msg_apply)
            self.assertEqual(hook_runner.handle_pre_invocation(payload, ddir), {})

            config.save_backend_settings(
                routing={"cheap": "opencode"}, data_dir=ddir
            )
            route_changed = hook_runner.handle_pre_invocation(payload, ddir)
            self.assertIn("injectSteps", route_changed)
            msg_route = route_changed["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("routing=cheap=opencode", msg_route)
            self.assertEqual(hook_runner.handle_pre_invocation(payload, ddir), {})

            config.save_backend_settings(
                backend="opencode", enabled=True, data_dir=ddir
            )
            with mock.patch.object(
                hook_runner,
                "resolve_executable",
                return_value=("C:/fake/opencode.exe", None),
            ):
                ready_changed = hook_runner.handle_pre_invocation(payload, ddir)
                self.assertIn("injectSteps", ready_changed)
                msg_ready = ready_changed["injectSteps"][0]["systemMessage"][
                    "systemMessage"
                ]
                self.assertIn("ready=opencode", msg_ready)
                self.assertEqual(
                    hook_runner.handle_pre_invocation(payload, ddir), {}
                )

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

            non_zero = dict(base, invocationNum=12, lastUserInput="/compact")
            non_zero_res = hook_runner.handle_pre_invocation(non_zero, ddir)
            self.assertIn("injectSteps", non_zero_res)
            self.assertIn(
                "[Turnout State]",
                non_zero_res["injectSteps"][0]["systemMessage"]["systemMessage"],
            )

            compact = dict(base, lastUserInput="please /compact this session")
            res = hook_runner.handle_pre_invocation(compact, ddir)
            self.assertIn("injectSteps", res)
            self.assertEqual(
                hook_runner.handle_pre_invocation(
                    dict(base, lastUserInput="after compact"), ddir
                ),
                {},
            )

    def test_pre_invocation_compact_injects_once_per_turn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            compact_input = "/compact \ncontinue work"
            first_payload = {
                "conversationId": "conv-compact-once",
                "invocationNum": 0,
                "initialNumSteps": 10,
                "lastUserInput": compact_input,
            }
            first = hook_runner.handle_pre_invocation(first_payload, ddir)
            self.assertIn("injectSteps", first)
            for invocation_num, steps in ((1, 11), (2, 12), (5, 15)):
                self.assertEqual(
                    hook_runner.handle_pre_invocation(
                        dict(
                            first_payload,
                            invocationNum=invocation_num,
                            initialNumSteps=steps,
                        ),
                        ddir,
                    ),
                    {},
                )
            # Background-task wakeup resets invocationNum to 0 with identical input.
            self.assertEqual(
                hook_runner.handle_pre_invocation(
                    dict(first_payload, invocationNum=0, initialNumSteps=16), ddir
                ),
                {},
            )

            # New /compact turn with different input injects once again.
            new_turn = dict(
                first_payload,
                invocationNum=0,
                initialNumSteps=17,
                lastUserInput="/compact \nnext task",
            )
            self.assertIn("injectSteps", hook_runner.handle_pre_invocation(new_turn, ddir))
            self.assertEqual(
                hook_runner.handle_pre_invocation(
                    dict(new_turn, invocationNum=1, initialNumSteps=18), ddir
                ),
                {},
            )

            # Same bare /compact after history compaction (step reset) injects once more.
            bare = dict(
                first_payload,
                invocationNum=0,
                initialNumSteps=19,
                lastUserInput="/compact",
            )
            self.assertIn("injectSteps", hook_runner.handle_pre_invocation(bare, ddir))
            self.assertEqual(
                hook_runner.handle_pre_invocation(
                    dict(bare, invocationNum=1, initialNumSteps=20), ddir
                ),
                {},
            )
            self.assertIn(
                "injectSteps",
                hook_runner.handle_pre_invocation(
                    dict(bare, invocationNum=0, initialNumSteps=3), ddir
                ),
            )

    def test_pre_invocation_state_message_is_compact(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            config.set_modes(
                dispatch_mode="auto",
                data_dir=ddir,
            )
            cfg, _, _ = config.load_config(ddir)
            _, msg = hook_runner._build_state_fingerprint(cfg)
            self.assertLess(len(msg), 420)
            self.assertNotIn("WaitMsBeforeAsync=500", msg)
            self.assertNotIn("Prefer structured task_type/files", msg)
            self.assertNotIn("delegation=", msg)
            self.assertNotIn("Swarm=", msg)
            self.assertIn("[Turnout State] dispatch=auto apply=review ready=none", msg)
            self.assertIn(
                "routing=cheap=auto,strong=auto,ro=follow_cheap", msg
            )
            self.assertIn("Orchestrator-Worker:", msg)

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

            with mock.patch.dict(
                os.environ, {"AGY_TURNOUT_DATA_DIR": str(artifact)}, clear=False
            ), mock.patch("sys.stdin", io.StringIO(json.dumps(payload))), mock.patch(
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

    def test_pre_tool_use_always_allows_native_tools_in_auto(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp) / "data"
            ws = Path(tmp) / "ws"
            ws.mkdir()
            config.set_modes(dispatch_mode="auto", data_dir=ddir)
            cases = (
                ("read_file", {"Path": str(ws / "src" / "a.py"), "StartLine": 1, "EndLine": 500}),
                ("view_file", {"Path": str(ws / "src" / "a.py"), "StartLine": 1, "EndLine": 500}),
                ("edit_file", {"Path": str(ws / "src" / "a.py"), "Target": "old", "Replacement": "new\n" * 100}),
                ("write_file", {"Path": str(ws / "src" / "w.py"), "Content": "x\n" * 100}),
                ("replace_file_content", {"TargetFile": "a.py", "ReplacementContent": "new\n" * 100}),
                ("write_to_file", {"TargetFile": "w.py", "Content": "x\n" * 100}),
                ("invoke_subagent", {"TypeName": "research"}),
            )
            for idx, (name, args) in enumerate(cases):
                res = hook_runner.handle_pre_tool_use(
                    self._payload(ws, name, args, conv=f"c-native-{idx}"), ddir
                )
                self.assertEqual(res, {"decision": "allow"}, msg=name)

            multi_core = {
                "prompt": "refactor",
                "files": ["a.py", "b.py", "c.py"],
            }
            no_conv = hook_runner.handle_pre_tool_use(
                {
                    "toolCall": {"name": "turnout_run", "args": multi_core},
                    "lastUserInput": "do the task",
                },
                ddir,
            )
            self.assertEqual(no_conv, {"decision": "allow"})
            with_conv = hook_runner.handle_pre_tool_use(
                self._payload(ws, "turnout_run", multi_core, conv="c-multi"), ddir
            )
            self.assertEqual(with_conv["decision"], "allow")
            self.assertEqual(with_conv["overwrite"], {"conversation_id": "c-multi"})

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
            self.assertEqual(
                res_direct,
                {
                    "decision": "allow",
                    "overwrite": {"conversation_id": "conv-abc"},
                },
            )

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
            self.assertEqual(
                res_wrapped,
                {
                    "decision": "allow",
                    "overwrite": {
                        "Arguments": {"prompt": "hi", "conversation_id": "conv-abc"}
                    },
                },
            )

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
                "不要直接改",
                "别直接改",
                "这个函数不用改",
                "拒绝外包",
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

            negated = hook_runner.handle_pre_tool_use(
                {
                    "toolCall": tool_call,
                    "conversationId": "c-neg-ok",
                    "lastUserInput": "不要用 turnout，我自己改",
                },
                ddir,
            )
            self.assertEqual(negated["decision"], "ask")
            override = hook_runner.handle_pre_tool_use(
                {
                    "toolCall": tool_call,
                    "conversationId": "c-neg-ok",
                    "lastUserInput": "请用子代理处理",
                },
                ddir,
            )
            self.assertEqual(override["decision"], "allow")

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

    def test_pre_tool_use_watchdog_stop_discard_and_await(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            for cmd in (
                "turnoutctl stop job_1",
                "turnoutctl discard job_1",
                "python server/ctl.py stop job_1",
                "turnoutctl.ps1 -d data stop job_1 && echo done",
            ):
                res = hook_runner.handle_pre_tool_use(
                    {
                        "toolCall": {
                            "name": "run_command",
                            "args": {"CommandLine": cmd},
                        },
                        "conversationId": "c-watch",
                        "lastUserInput": "run",
                    },
                    ddir,
                )
                self.assertEqual(res["decision"], "ask", msg=cmd)
                self.assertIn("turnoutctl stop/discard", res["reason"])

            deny = hook_runner.handle_pre_tool_use(
                {
                    "toolCall": {
                        "name": "run_command",
                        "args": {
                            "CommandLine": "turnoutctl await job_1",
                            "NotificationTimeoutSeconds": 30,
                        },
                    },
                    "conversationId": "c-watch",
                    "lastUserInput": "run",
                },
                ddir,
            )
            self.assertEqual(deny["decision"], "deny")
            self.assertIn("NotificationTimeoutSeconds", deny["reason"])

            deny_wrapped = hook_runner.handle_pre_tool_use(
                {
                    "toolCall": {
                        "name": "default_api:run_command",
                        "args": {
                            "CommandLine": "python server/ctl.py await job_1",
                            "notification_timeout_seconds": 5,
                        },
                    },
                    "conversationId": "c-watch",
                    "lastUserInput": "run",
                },
                ddir,
            )
            self.assertEqual(deny_wrapped["decision"], "deny")

            for cmd, extra in (
                ("turnoutctl await job_1", {}),
                ("turnoutctl await job_1", {"NotificationTimeoutSeconds": 0}),
                ("turnoutctl status job_1", {}),
                ("echo hello", {}),
            ):
                args = {"CommandLine": cmd}
                args.update(extra)
                res = hook_runner.handle_pre_tool_use(
                    {
                        "toolCall": {"name": "run_command", "args": args},
                        "conversationId": "c-watch",
                        "lastUserInput": "run",
                    },
                    ddir,
                )
                self.assertEqual(res, {"decision": "allow"}, msg=(cmd, extra))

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

    def test_pre_tool_use_native_fail_open_turnout_run_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp) / "data"
            ws = Path(tmp) / "ws"
            ws.mkdir()
            read_payload = self._payload(
                ws,
                "read_file",
                {"Path": str(ws / "src" / "a.py")},
                conv="c-error",
            )
            ddir.mkdir(parents=True, exist_ok=True)
            (ddir / "config.json").write_text("{not-valid-json", encoding="utf-8")
            native_res = hook_runner.handle_pre_tool_use(read_payload, ddir)
            self.assertEqual(native_res, {"decision": "allow"})

            env = {"AGY_TURNOUT_DATA_DIR": str(ddir)}
            out_native = io.StringIO()
            with mock.patch.dict(os.environ, env), mock.patch(
                "sys.stdin", io.StringIO(json.dumps(read_payload))
            ), mock.patch("sys.stdout", out_native):
                rc_native = hook_runner.main(["pre-tool-use"])
            self.assertEqual(rc_native, 0)
            self.assertEqual(
                json.loads(out_native.getvalue()), {"decision": "allow"}
            )

            run_payload = {
                "toolCall": {"name": "turnout_run", "args": {"prompt": "hi"}},
                "conversationId": "c-error",
                "lastUserInput": "do work",
            }
            out_run = io.StringIO()
            with mock.patch.dict(os.environ, env), mock.patch(
                "sys.stdin", io.StringIO(json.dumps(run_payload))
            ), mock.patch("sys.stdout", out_run):
                rc_run = hook_runner.main(["pre-tool-use"])
            self.assertEqual(rc_run, 0)
            run_result = json.loads(out_run.getvalue())
            self.assertEqual(run_result["decision"], "ask")
            self.assertEqual(
                run_result["reason"],
                "Turnout hook internal error; please confirm tool call.",
            )

    def test_state_lock_failure_does_not_overwrite_state(self) -> None:
        @contextmanager
        def _unacquired(_path: Path):
            yield False

        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp) / "data"
            ws = Path(tmp) / "ws"
            ws.mkdir()
            state_path = ddir / ".turnout_hook_state.json"
            state_path.parent.mkdir(parents=True, exist_ok=True)
            original = {
                "conv-lock": {"fp": "keep", "step": 3, "turn_input_hash": "abc"}
            }
            state_path.write_text(json.dumps(original), encoding="utf-8")
            a_path = str(ws / "src" / "a.py")
            with self._ready_gate(ddir, dispatch="auto"):
                with mock.patch.object(hook_runner, "_state_file_lock", _unacquired):
                    read_res = hook_runner.handle_pre_tool_use(
                        self._payload(
                            ws,
                            "read_file",
                            {"Path": a_path, "StartLine": 1, "EndLine": 5},
                            conv="conv-lock",
                        ),
                        ddir,
                    )
                    self.assertEqual(read_res, {"decision": "allow"})
                    edit_res = hook_runner.handle_pre_tool_use(
                        self._payload(
                            ws,
                            "edit_file",
                            {
                                "Path": a_path,
                                "Target": "old",
                                "Replacement": "new\n" * 5,
                            },
                            conv="conv-lock",
                        ),
                        ddir,
                    )
                    self.assertEqual(edit_res, {"decision": "allow"})
                    injection = hook_runner.handle_pre_invocation(
                        {"conversationId": "conv-lock", "invocationNum": 0},
                        ddir,
                    )
                    self.assertIn("injectSteps", injection)
            self.assertEqual(
                json.loads(state_path.read_text(encoding="utf-8")), original
            )

            with hook_runner._state_file_lock(state_path) as acquired:
                self.assertTrue(acquired)
            lock_path = state_path.with_name(state_path.name + ".lock")
            lock_path.unlink()
            lock_path.mkdir()
            with hook_runner._state_file_lock(state_path) as acquired:
                self.assertFalse(acquired)

    def test_pre_invocation_deferred_write_merges_under_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp) / "data"
            state_path = ddir / ".turnout_hook_state.json"
            state_path.parent.mkdir(parents=True, exist_ok=True)
            config.set_modes(dispatch_mode="auto", data_dir=ddir)
            cfg, _, _ = config.load_config(ddir)
            old_fp, _ = hook_runner._build_state_fingerprint(cfg)
            existing = {
                "fp": old_fp,
                "step": 5,
                "turn_input_hash": "old-hash",
            }
            state_path.write_text(
                json.dumps({"c-race": existing}), encoding="utf-8"
            )
            config.set_modes(dispatch_mode="manual", data_dir=ddir)

            deferred: list[tuple[Path, dict]] = []
            res = hook_runner.handle_pre_invocation(
                {
                    "conversationId": "c-race",
                    "invocationNum": 0,
                    "initialNumSteps": 8,
                    "lastUserInput": "do work",
                },
                ddir,
                deferred_writes=deferred,
            )
            self.assertIn("injectSteps", res)
            self.assertEqual(len(deferred), 1)
            # Deferred write has not touched disk yet.
            self.assertEqual(
                json.loads(state_path.read_text(encoding="utf-8"))["c-race"],
                existing,
            )
            # Simulate a concurrent writer updating state before persist.
            concurrent = dict(existing, concurrent=True)
            state_path.write_text(
                json.dumps({"c-race": concurrent}), encoding="utf-8"
            )
            for path, deferred_state in deferred:
                hook_runner._persist_state(path, deferred_state)
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["c-race"]["step"], 8)
            self.assertTrue(state["c-race"]["concurrent"])

            # Fresh state with no prior entry persists the target entry directly.
            deferred2: list[tuple[Path, dict]] = []
            res2 = hook_runner.handle_pre_invocation(
                {
                    "conversationId": "c-fresh",
                    "invocationNum": 0,
                    "initialNumSteps": 2,
                    "lastUserInput": "hello",
                },
                ddir,
                deferred_writes=deferred2,
            )
            self.assertIn("injectSteps", res2)
            self.assertFalse(
                "c-fresh"
                in json.loads(state_path.read_text(encoding="utf-8"))
            )
            for path, deferred_state in deferred2:
                hook_runner._persist_state(path, deferred_state)
            state2 = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(state2["c-fresh"]["step"], 2)
            self.assertIn("fp", state2["c-fresh"])

    def test_pre_tool_use_forces_trusted_conversation_for_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            direct = hook_runner.handle_pre_tool_use(
                {
                    "toolCall": {
                        "name": "turnout_status",
                        "args": {"job_id": "job_1", "conversation_id": "forged"},
                    },
                    "conversationId": "trusted",
                    "lastUserInput": "check status",
                },
                ddir,
            )
            self.assertEqual(
                direct,
                {
                    "decision": "allow",
                    "overwrite": {"conversation_id": "trusted"},
                },
            )
            wrapped = hook_runner.handle_pre_tool_use(
                {
                    "toolCall": {
                        "name": "call_mcp_tool",
                        "args": {
                            "ToolName": "turnout_status",
                            "Arguments": {
                                "job_ids": ["job_1"],
                                "conversation_id": "forged",
                            },
                        },
                    },
                    "conversationId": "trusted",
                    "lastUserInput": "check status",
                },
                ddir,
            )
            self.assertEqual(
                wrapped,
                {
                    "decision": "allow",
                    "overwrite": {
                        "Arguments": {
                            "job_ids": ["job_1"],
                            "conversation_id": "trusted",
                        }
                    },
                },
            )
            same = hook_runner.handle_pre_tool_use(
                {
                    "toolCall": {
                        "name": "turnout_status",
                        "args": {"conversation_id": "trusted"},
                    },
                    "conversationId": "trusted",
                    "lastUserInput": "check status",
                },
                ddir,
            )
            self.assertEqual(same, {"decision": "allow"})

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
        matcher = lifecycle["PreToolUse"][0]["matcher"]
        self.assertEqual(matcher, "(?i).*(mcp|turnout|run_command).*")
        for token in ("mcp", "turnout", "run_command"):
            self.assertIn(token, matcher)
        for removed in (
            "read_file",
            "view_file",
            "edit_file",
            "write_file",
            "invoke_subagent",
        ):
            self.assertNotIn(removed, matcher)
        self.assertEqual(
            lifecycle["PreToolUse"][0]["hooks"][0]["command"],
            "python server/hook_runner.py pre-tool-use",
        )


if __name__ == "__main__":
    unittest.main()
