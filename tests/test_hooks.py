import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from server import config, hook_runner


class TestHooks(unittest.TestCase):
    @contextmanager
    def _ready_gate(self, ddir: Path, level: str = "max", dispatch: str = "auto"):
        config.set_modes(
            dispatch_mode=dispatch, delegation_level=level, data_dir=ddir
        )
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

    @staticmethod
    def _write_lines(path: Path, count: int) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "\n".join(f"line {i}" for i in range(count)) + "\n",
            encoding="utf-8",
        )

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
                delegation_level="max",
                swarm_intensity="turbo",
                data_dir=ddir,
            )
            cfg, _, _ = config.load_config(ddir)
            _, msg = hook_runner._build_state_fingerprint(cfg)
            self.assertLess(len(msg), 420)
            self.assertNotIn("WaitMsBeforeAsync=500", msg)
            self.assertNotIn("Prefer structured task_type/files", msg)
            self.assertIn("[Turnout State] dispatch=auto", msg)
            self.assertIn("delegation=max", msg)
            self.assertIn("Swarm=turbo(max=6)", msg)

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

    def test_native_gate_research_subagent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp) / "data"
            ws = Path(tmp) / "ws"
            ws.mkdir()
            research = {"TypeName": "research"}
            for level in ("balanced", "max"):
                with self._ready_gate(ddir, level=level):
                    denied = hook_runner.handle_pre_tool_use(
                        self._payload(
                            ws,
                            "invoke_subagent",
                            research,
                            conv=f"c-research-{level}",
                        ),
                        ddir,
                    )
                    self.assertEqual(denied["decision"], "deny", msg=level)
                    self.assertIn("turnout_run(mode='ro'", denied["reason"])
                    browser = hook_runner.handle_pre_tool_use(
                        self._payload(
                            ws,
                            "invoke_subagent",
                            {"TypeName": "browser"},
                            conv=f"c-browser-{level}",
                        ),
                        ddir,
                    )
                    self.assertEqual(browser, {"decision": "allow"}, msg=level)
            with self._ready_gate(ddir, level="conservative"):
                allowed = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "invoke_subagent",
                        research,
                        conv="c-research-conservative",
                    ),
                    ddir,
                )
                self.assertEqual(allowed, {"decision": "allow"})
            with self._ready_gate(ddir, level="max", dispatch="manual"):
                manual = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "invoke_subagent",
                        research,
                        conv="c-research-manual",
                    ),
                    ddir,
                )
                self.assertEqual(manual, {"decision": "allow"})

    def test_native_gate_read_file_unique_budget_in_max(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp) / "data"
            ws = Path(tmp) / "ws"
            ws.mkdir()
            a_path = str(ws / "src" / "a.py")
            b_path = str(ws / "src" / "b.py")
            with self._ready_gate(ddir, level="max"):
                first = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "read_file",
                        {"Path": a_path, "StartLine": 1, "EndLine": 5},
                        conv="c-read-budget",
                    ),
                    ddir,
                )
                self.assertEqual(first, {"decision": "allow"})
                for start in (6, 11):
                    repeated = hook_runner.handle_pre_tool_use(
                        self._payload(
                            ws,
                            "read_file",
                            {
                                "Path": a_path,
                                "StartLine": start,
                                "EndLine": start + 4,
                            },
                            conv="c-read-budget",
                        ),
                        ddir,
                    )
                    self.assertEqual(repeated, {"decision": "allow"})
                second = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "view_file",
                        {"AbsolutePath": b_path, "StartLine": 1, "EndLine": 5},
                        conv="c-read-budget",
                    ),
                    ddir,
                )
                self.assertEqual(second["decision"], "deny")
                self.assertIn("1/1", second["reason"])
                self.assertIn("this user turn", second["reason"])
                self.assertIn("turnout_run(mode='ro'", second["reason"])
                self.assertIn("Get-Content", second["reason"])
                self.assertIn("Select-String", second["reason"])

    def test_native_gate_single_read_line_cap_in_max(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp) / "data"
            ws = Path(tmp) / "ws"
            big = ws / "src" / "big.py"
            small = ws / "src" / "small.py"
            self._write_lines(big, 151)
            self._write_lines(small, 150)
            with self._ready_gate(ddir, level="max"):
                explicit = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "read_file",
                        {"Path": str(big), "StartLine": 1, "EndLine": 151},
                        conv="c-cap-explicit",
                    ),
                    ddir,
                )
                self.assertEqual(explicit["decision"], "deny")
                self.assertIn("150-line cap", explicit["reason"])
                self.assertIn("Get-Content", explicit["reason"])
                self.assertIn("Select-String", explicit["reason"])
                self.assertIn("session_id", explicit["reason"])
                omitted = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "read_file",
                        {"Path": str(big)},
                        conv="c-cap-omitted",
                    ),
                    ddir,
                )
                self.assertEqual(omitted["decision"], "deny")
                self.assertIn("150-line cap", omitted["reason"])
                small_res = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "view_file",
                        {"Path": str(small)},
                        conv="c-cap-small",
                    ),
                    ddir,
                )
                self.assertEqual(small_res, {"decision": "allow"})
                boundary = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "read_file",
                        {"Path": str(big), "StartLine": 1, "EndLine": 150},
                        conv="c-cap-boundary",
                    ),
                    ddir,
                )
                self.assertEqual(boundary, {"decision": "allow"})

    def test_native_gate_turn_reset_on_pre_invocation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp) / "data"
            ws = Path(tmp) / "ws"
            ws.mkdir()
            state_path = ddir / ".turnout_hook_state.json"
            a_path = str(ws / "src" / "a.py")
            b_path = str(ws / "src" / "b.py")
            big_edit = {"Path": a_path, "Target": "old", "Replacement": "new\n" * 15}
            with self._ready_gate(ddir, level="max"):
                conv = "c-reset-invocation"
                self.assertEqual(
                    hook_runner.handle_pre_tool_use(
                        self._payload(
                            ws,
                            "read_file",
                            {"Path": a_path, "StartLine": 1, "EndLine": 5},
                            conv=conv,
                        ),
                        ddir,
                    ),
                    {"decision": "allow"},
                )
                self.assertEqual(
                    hook_runner.handle_pre_tool_use(
                        self._payload(ws, "edit_file", big_edit, conv=conv), ddir
                    ),
                    {"decision": "allow"},
                )
                self.assertEqual(
                    hook_runner.handle_pre_tool_use(
                        self._payload(
                            ws,
                            "read_file",
                            {"Path": b_path, "StartLine": 1, "EndLine": 5},
                            conv=conv,
                        ),
                        ddir,
                    )["decision"],
                    "deny",
                )
                hook_runner.handle_pre_invocation(
                    {
                        "conversationId": conv,
                        "invocationNum": 0,
                        "lastUserInput": "do the task",
                    },
                    ddir,
                )
                state = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertEqual(state[conv]["turn_read_files"], [])
                self.assertEqual(state[conv]["turn_edit_lines"], 0)
                self.assertEqual(
                    hook_runner.handle_pre_tool_use(
                        self._payload(
                            ws,
                            "read_file",
                            {"Path": b_path, "StartLine": 1, "EndLine": 5},
                            conv=conv,
                        ),
                        ddir,
                    ),
                    {"decision": "allow"},
                )
                self.assertEqual(
                    hook_runner.handle_pre_tool_use(
                        self._payload(ws, "edit_file", big_edit, conv=conv), ddir
                    ),
                    {"decision": "allow"},
                )

                conv2 = "c-reset-input"
                self.assertEqual(
                    hook_runner.handle_pre_tool_use(
                        self._payload(
                            ws,
                            "read_file",
                            {"Path": a_path, "StartLine": 1, "EndLine": 5},
                            conv=conv2,
                        ),
                        ddir,
                    ),
                    {"decision": "allow"},
                )
                self.assertEqual(
                    hook_runner.handle_pre_tool_use(
                        self._payload(ws, "edit_file", big_edit, conv=conv2), ddir
                    ),
                    {"decision": "allow"},
                )
                hook_runner.handle_pre_invocation(
                    {
                        "conversationId": conv2,
                        "invocationNum": 1,
                        "lastUserInput": "a different request",
                    },
                    ddir,
                )
                state = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertEqual(state[conv2]["turn_read_files"], [])
                self.assertEqual(state[conv2]["turn_edit_lines"], 0)
                self.assertEqual(
                    hook_runner.handle_pre_tool_use(
                        self._payload(
                            ws,
                            "read_file",
                            {"Path": b_path, "StartLine": 1, "EndLine": 5},
                            conv=conv2,
                        ),
                        ddir,
                    ),
                    {"decision": "allow"},
                )
                self.assertEqual(
                    hook_runner.handle_pre_tool_use(
                        self._payload(ws, "edit_file", big_edit, conv=conv2), ddir
                    ),
                    {"decision": "allow"},
                )
                self.assertEqual(
                    hook_runner.handle_pre_tool_use(
                        self._payload(
                            ws,
                            "edit_file",
                            {
                                "Path": a_path,
                                "Target": "old",
                                "Replacement": "new\n" * 6,
                            },
                            conv=conv2,
                        ),
                        ddir,
                    )["decision"],
                    "deny",
                )

    def test_native_gate_edit_line_budget_and_anti_salami(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp) / "data"
            ws = Path(tmp) / "ws"
            ws.mkdir()
            state_path = ddir / ".turnout_hook_state.json"
            a_path = str(ws / "src" / "a.py")
            r_path = str(ws / "src" / "r.py")
            w_path = str(ws / "src" / "w.py")
            with self._ready_gate(ddir, level="max"):
                large = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "edit_file",
                        {"Path": a_path, "Target": "old", "Replacement": "new\n" * 21},
                        conv="c-edit-large",
                    ),
                    ddir,
                )
                self.assertEqual(large["decision"], "deny")
                self.assertIn("turnout_run(mode='rw'", large["reason"])

                conv = "c-salami"
                small = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "edit_file",
                        {"Path": a_path, "Target": "old", "Replacement": "new\n" * 10},
                        conv=conv,
                    ),
                    ddir,
                )
                self.assertEqual(small, {"decision": "allow"})
                cumulative = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "edit_file",
                        {"Path": a_path, "Target": "old", "Replacement": "new\n" * 12},
                        conv=conv,
                    ),
                    ddir,
                )
                self.assertEqual(cumulative["decision"], "deny")
                self.assertIn("22/20", cumulative["reason"])
                self.assertIn("turnout_run(mode='rw'", cumulative["reason"])
                state = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertEqual(state[conv]["turn_edit_lines"], 10)
                boundary = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "write_file",
                        {"Path": w_path, "Content": "x\n" * 10},
                        conv=conv,
                    ),
                    ddir,
                )
                self.assertEqual(boundary, {"decision": "allow"})
                state = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertEqual(state[conv]["turn_edit_lines"], 20)

                edits_denied = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "edit_file",
                        {
                            "Path": a_path,
                            "Edits": [
                                {"Target": "a", "Replacement": "r\n" * 11},
                                {"Target": "b", "Replacement": "s\n" * 10},
                            ],
                        },
                        conv="c-edits",
                    ),
                    ddir,
                )
                self.assertEqual(edits_denied["decision"], "deny")
                edits_allowed = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "edit_file",
                        {
                            "Path": a_path,
                            "Edits": [
                                {"Target": "a\nb", "Replacement": "x\ny"},
                                {"Target": "c", "Replacement": "z"},
                            ],
                        },
                        conv="c-edits-ok",
                    ),
                    ddir,
                )
                self.assertEqual(edits_allowed, {"decision": "allow"})

                replace_denied = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "replace_file_content",
                        {
                            "TargetFile": r_path,
                            "TargetContent": "old",
                            "ReplacementContent": "new\n" * 21,
                        },
                        conv="c-replace",
                    ),
                    ddir,
                )
                self.assertEqual(replace_denied["decision"], "deny")
                replace_allowed = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "replace_file_content",
                        {
                            "TargetFile": r_path,
                            "TargetContent": "old",
                            "ReplacementContent": "new\n" * 5,
                        },
                        conv="c-replace-ok",
                    ),
                    ddir,
                )
                self.assertEqual(replace_allowed, {"decision": "allow"})

                write_to_denied = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "write_to_file",
                        {"TargetFile": w_path, "Content": "x\n" * 21},
                        conv="c-write-to",
                    ),
                    ddir,
                )
                self.assertEqual(write_to_denied["decision"], "deny")
                write_to_allowed = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "write_to_file",
                        {"TargetFile": w_path, "Content": "x\n" * 5},
                        conv="c-write-to-ok",
                    ),
                    ddir,
                )
                self.assertEqual(write_to_allowed, {"decision": "allow"})

    def test_native_gate_path_exemptions_do_not_consume_budget(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp) / "data"
            ws = Path(tmp) / "ws"
            ws.mkdir()
            state_path = ddir / ".turnout_hook_state.json"
            artifact = Path(tmp) / "artifact" / "transcript.json"
            exempt_paths = [
                artifact,
                ws / "docs" / "guide.md",
                ws / ".agents" / "rules.md",
                ws / "AGENTS.md",
                ws / "README.md",
            ]
            a_path = str(ws / "src" / "a.py")
            with self._ready_gate(ddir, level="max"):
                conv = "c-exempt"
                for path in exempt_paths:
                    read_res = hook_runner.handle_pre_tool_use(
                        self._payload(
                            ws,
                            "read_file",
                            {"Path": str(path), "StartLine": 1, "EndLine": 500},
                            conv=conv,
                        ),
                        ddir,
                    )
                    self.assertEqual(read_res, {"decision": "allow"}, msg=str(path))
                    write_res = hook_runner.handle_pre_tool_use(
                        self._payload(
                            ws,
                            "write_to_file",
                            {"TargetFile": str(path), "Content": "x\n" * 500},
                            conv=conv,
                        ),
                        ddir,
                    )
                    self.assertEqual(write_res, {"decision": "allow"}, msg=str(path))
                self.assertEqual(
                    hook_runner.handle_pre_tool_use(
                        self._payload(
                            ws,
                            "read_file",
                            {"Path": a_path, "StartLine": 1, "EndLine": 5},
                            conv=conv,
                        ),
                        ddir,
                    ),
                    {"decision": "allow"},
                )
                self.assertEqual(
                    hook_runner.handle_pre_tool_use(
                        self._payload(
                            ws,
                            "edit_file",
                            {"Path": a_path, "Target": "old", "Replacement": "new\n" * 15},
                            conv=conv,
                        ),
                        ddir,
                    ),
                    {"decision": "allow"},
                )
                state = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertEqual(len(state[conv]["turn_read_files"]), 1)
                self.assertEqual(state[conv]["turn_edit_lines"], 15)

    def test_native_gate_escape_hatches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp) / "data"
            ws = Path(tmp) / "ws"
            ws.mkdir()
            a_path = str(ws / "src" / "a.py")
            b_path = str(ws / "src" / "b.py")
            research = {"TypeName": "research"}
            large_edit = {"Path": a_path, "Target": "old", "Replacement": "new\n" * 500}
            read_a = {"Path": a_path, "StartLine": 1, "EndLine": 5}
            read_b = {"Path": b_path, "StartLine": 1, "EndLine": 5}

            with self._ready_gate(ddir, level="max", dispatch="manual"):
                for name, args in (
                    ("invoke_subagent", research),
                    ("read_file", read_a),
                    ("read_file", read_b),
                    ("edit_file", large_edit),
                ):
                    res = hook_runner.handle_pre_tool_use(
                        self._payload(ws, name, args, conv="c-manual"), ddir
                    )
                    self.assertEqual(res, {"decision": "allow"}, msg=name)

            config.set_modes(dispatch_mode="auto", delegation_level="max", data_dir=ddir)
            config.save_backend_settings(
                backend="opencode", enabled=False, data_dir=ddir
            )
            with mock.patch.object(
                hook_runner,
                "resolve_executable",
                return_value=(None, "not found"),
            ):
                for name, args in (
                    ("invoke_subagent", research),
                    ("read_file", read_a),
                    ("read_file", read_b),
                    ("edit_file", large_edit),
                ):
                    res = hook_runner.handle_pre_tool_use(
                        self._payload(ws, name, args, conv="c-no-backend"), ddir
                    )
                    self.assertEqual(res, {"decision": "allow"}, msg=name)

            with self._ready_gate(ddir, level="max"):
                for idx, text in enumerate(("别用 turnout", "自己改")):
                    conv = f"c-override-{idx}"
                    for name, args in (
                        ("invoke_subagent", research),
                        ("read_file", read_a),
                        ("read_file", read_b),
                        ("edit_file", large_edit),
                    ):
                        res = hook_runner.handle_pre_tool_use(
                            self._payload(
                                ws, name, args, conv=conv, user=text
                            ),
                            ddir,
                        )
                        self.assertEqual(
                            res, {"decision": "allow"}, msg=(text, name)
                        )

    def test_native_gate_recent_host_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp) / "data"
            ws = Path(tmp) / "ws"
            ws.mkdir()
            jobs = ddir / "jobs"
            jobs.mkdir(parents=True)
            now = time.time()

            def make_job(
                job_id: str,
                conv: str,
                age_sec: float,
                status: str = "failed",
                error: dict | None = None,
            ) -> None:
                data: dict = {
                    "conversation_id": conv,
                    "created_at": now - age_sec,
                    "status": status,
                }
                if error is not None:
                    data["error"] = error
                (jobs / f"{job_id}.json").write_text(
                    json.dumps(data), encoding="utf-8"
                )

            make_job(
                "job_fallback",
                "c-fallback",
                5,
                "failed",
                {"code": "SUBAGENT_LIMIT_REACHED", "fallback_to_host": True},
            )
            make_job("job_fail_a", "c-two-failed", 5, "failed", {"code": "ERR"})
            make_job("job_fail_b", "c-two-failed", 15, "failed", {"code": "ERR"})
            make_job("job_single", "c-single-failed", 5, "failed", {"code": "ERR"})

            research = {"TypeName": "research"}
            a_path = str(ws / "src" / "a.py")
            large_edit = {"Path": a_path, "Target": "old", "Replacement": "new\n" * 21}
            with self._ready_gate(ddir, level="max"):
                for conv in ("c-fallback", "c-two-failed"):
                    res = hook_runner.handle_pre_tool_use(
                        self._payload(
                            ws, "invoke_subagent", research, conv=conv
                        ),
                        ddir,
                    )
                    self.assertEqual(res, {"decision": "allow"}, msg=conv)
                    edit_res = hook_runner.handle_pre_tool_use(
                        self._payload(ws, "edit_file", large_edit, conv=conv),
                        ddir,
                    )
                    self.assertEqual(edit_res, {"decision": "allow"}, msg=conv)
                control = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws, "invoke_subagent", research, conv="c-single-failed"
                    ),
                    ddir,
                )
                self.assertEqual(control["decision"], "deny")

    def test_native_gate_failure_history_time_window(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp) / "data"
            ws = Path(tmp) / "ws"
            ws.mkdir()
            jobs = ddir / "jobs"
            jobs.mkdir(parents=True)
            now = time.time()

            def make_job(
                job_id: str,
                conv: str,
                age_sec: float,
                *,
                ended_age: float | None = None,
            ) -> None:
                data: dict = {
                    "conversation_id": conv,
                    "created_at": now - age_sec,
                    "status": "failed",
                }
                if ended_age is not None:
                    data["ended_at"] = now - ended_age
                (jobs / f"{job_id}.json").write_text(
                    json.dumps(data), encoding="utf-8"
                )

            make_job("job_old_a", "c-stale-fail", 7200)
            make_job("job_old_b", "c-stale-fail", 7300)
            make_job("job_new_a", "c-recent-fail", 120)
            make_job("job_new_b", "c-recent-fail", 130)
            make_job("job_ended_old_a", "c-ended-stale", 60, ended_age=7200)
            make_job("job_ended_old_b", "c-ended-stale", 90, ended_age=7300)

            research = {"TypeName": "research"}
            with self._ready_gate(ddir, level="max"):
                stale = hook_runner.handle_pre_tool_use(
                    self._payload(ws, "invoke_subagent", research, conv="c-stale-fail"),
                    ddir,
                )
                self.assertEqual(stale["decision"], "deny")
                ended_stale = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws, "invoke_subagent", research, conv="c-ended-stale"
                    ),
                    ddir,
                )
                self.assertEqual(ended_stale["decision"], "deny")
                recent = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws, "invoke_subagent", research, conv="c-recent-fail"
                    ),
                    ddir,
                )
                self.assertEqual(recent, {"decision": "allow"})

    def test_native_gate_third_party_mcp_tools_not_intercepted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp) / "data"
            ws = Path(tmp) / "ws"
            ws.mkdir()
            a_path = str(ws / "src" / "a.py")
            args = {
                "Path": a_path,
                "StartLine": 1,
                "EndLine": 500,
                "Target": "old",
                "Replacement": "new\n" * 500,
            }
            self.assertEqual(
                hook_runner._base_tool_name("mcp__other__read_file"),
                "mcp__other__read_file",
            )
            self.assertEqual(
                hook_runner._base_tool_name("some_plugin__edit_file"),
                "some_plugin__edit_file",
            )
            for raw, expected in (
                ("default_api:read_file", "read_file"),
                ("default_api__read_file", "read_file"),
                ("antigravity:edit_file", "edit_file"),
                ("read_file", "read_file"),
            ):
                self.assertEqual(hook_runner._base_tool_name(raw), expected, msg=raw)

            with self._ready_gate(ddir, level="max"):
                for idx, name in enumerate(
                    (
                        "mcp__other__read_file",
                        "some_plugin__edit_file",
                        "custom__read_file",
                    )
                ):
                    res = hook_runner.handle_pre_tool_use(
                        self._payload(ws, name, args, conv=f"c-third-party-{idx}"),
                        ddir,
                    )
                    self.assertEqual(res, {"decision": "allow"}, msg=name)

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
            (ddir).mkdir(parents=True, exist_ok=True)
            (ddir / "config.json").write_text("{not-valid-json", encoding="utf-8")
            native_res = hook_runner.handle_pre_tool_use(read_payload, ddir)
            self.assertEqual(native_res, {"decision": "allow"})

            with mock.patch.object(
                hook_runner, "_classify_native_tool", side_effect=RuntimeError("boom")
            ):
                raised_res = hook_runner.handle_pre_tool_use(read_payload, ddir)
                self.assertEqual(raised_res, {"decision": "allow"})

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

    def test_native_gate_single_read_single_endpoint_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp) / "data"
            ws = Path(tmp) / "ws"
            big = ws / "src" / "big.py"
            self._write_lines(big, 200)
            missing = ws / "src" / "missing.py"
            with self._ready_gate(ddir, level="max"):
                cases = (
                    ("read_file", {"Path": str(big), "StartLine": 50}, "deny"),
                    ("read_file", {"Path": str(big), "StartLine": 51}, "allow"),
                    ("view_file", {"Path": str(big), "EndLine": 151}, "deny"),
                    ("view_file", {"Path": str(big), "EndLine": 150}, "allow"),
                    ("read_file", {"Path": str(missing), "StartLine": 1}, "allow"),
                    ("read_file", {"Path": str(missing), "EndLine": 151}, "deny"),
                )
                for idx, (name, args, expected) in enumerate(cases):
                    res = hook_runner.handle_pre_tool_use(
                        self._payload(
                            ws,
                            name,
                            args,
                            conv=f"c-single-endpoint-{idx}",
                        ),
                        ddir,
                    )
                    self.assertEqual(res["decision"], expected, msg=(name, args))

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
            original = {"conv-lock": {"fp": "keep", "turn_read_files": ["a"], "turn_edit_lines": 7}}
            state_path.write_text(json.dumps(original), encoding="utf-8")
            a_path = str(ws / "src" / "a.py")
            with self._ready_gate(ddir, level="max"):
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

    def test_pre_invocation_deferred_write_preserves_pretool_counts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp) / "data"
            ws = Path(tmp) / "ws"
            ws.mkdir()
            a_path = str(ws / "src" / "a.py")
            conv = "c-race"
            with self._ready_gate(ddir, level="max"):
                deferred: list[tuple[Path, dict]] = []
                res = hook_runner.handle_pre_invocation(
                    {
                        "conversationId": conv,
                        "invocationNum": 0,
                        "initialNumSteps": 0,
                        "lastUserInput": "do work",
                    },
                    ddir,
                    deferred_writes=deferred,
                )
                self.assertIn("injectSteps", res)
                self.assertEqual(len(deferred), 1)
                self.assertEqual(
                    hook_runner.handle_pre_tool_use(
                        self._payload(
                            ws,
                            "read_file",
                            {"Path": a_path, "StartLine": 1, "EndLine": 5},
                            conv=conv,
                            user="do work",
                        ),
                        ddir,
                    ),
                    {"decision": "allow"},
                )
                self.assertEqual(
                    hook_runner.handle_pre_tool_use(
                        self._payload(
                            ws,
                            "edit_file",
                            {
                                "Path": a_path,
                                "Target": "old",
                                "Replacement": "new\n" * 12,
                            },
                            conv=conv,
                            user="do work",
                        ),
                        ddir,
                    ),
                    {"decision": "allow"},
                )
                for state_path, deferred_state in deferred:
                    hook_runner._persist_state(state_path, deferred_state)
                state = json.loads(
                    (ddir / ".turnout_hook_state.json").read_text(encoding="utf-8")
                )
                self.assertEqual(len(state[conv]["turn_read_files"]), 1)
                self.assertEqual(state[conv]["turn_edit_lines"], 12)
                self.assertEqual(state[conv]["step"], 0)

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

    def test_negated_bypass_and_generic_negation_are_tightened(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp) / "data"
            ws = Path(tmp) / "ws"
            ws.mkdir()
            a_path = str(ws / "src" / "a.py")
            large_edit = {"Path": a_path, "Target": "old", "Replacement": "new\n" * 21}
            with self._ready_gate(ddir, level="max"):
                for idx, text in enumerate(
                    ("不要直接改", "别直接改", "不要跳过", "这个函数不用改", "不用改这个文件")
                ):
                    res = hook_runner.handle_pre_tool_use(
                        self._payload(
                            ws,
                            "edit_file",
                            large_edit,
                            conv=f"c-negated-bypass-{idx}",
                            user=text,
                        ),
                        ddir,
                    )
                    self.assertEqual(res["decision"], "deny", msg=text)
                allowed = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "edit_file",
                        large_edit,
                        conv="c-outage-negation",
                        user="不要用 turnout，我自己改",
                    ),
                    ddir,
                )
                self.assertEqual(allowed, {"decision": "allow"})

            with self._ready_gate(ddir, level="max", dispatch="manual"):
                tool_call = {"name": "turnout_run", "args": {"prompt": "hi"}}
                for text in (
                    "不要委派子代理",
                    "请勿委派子代理",
                    "不用委派子代理",
                    "拒绝外包",
                    "这个函数不用改",
                ):
                    res = hook_runner.handle_pre_tool_use(
                        {
                            "toolCall": tool_call,
                            "conversationId": "c-manual-neg",
                            "lastUserInput": text,
                        },
                        ddir,
                    )
                    self.assertEqual(res["decision"], "ask", msg=text)
                for text in ("请用子代理处理", "please use Turnout to delegate"):
                    res = hook_runner.handle_pre_tool_use(
                        {
                            "toolCall": tool_call,
                            "conversationId": "c-manual-ok",
                            "lastUserInput": text,
                        },
                        ddir,
                    )
                    self.assertEqual(res["decision"], "allow", msg=text)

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
        expected_matcher = (
            "(?i).*(mcp|turnout|read_file|view_file|edit_file|write_file|"
            "replace_file_content|multi_replace_file_content|write_to_file|"
            "invoke_subagent).*"
        )
        matcher = lifecycle["PreToolUse"][0]["matcher"]
        self.assertEqual(matcher, expected_matcher)
        for token in (
            "mcp",
            "turnout",
            "read_file",
            "view_file",
            "edit_file",
            "write_file",
            "replace_file_content",
            "multi_replace_file_content",
            "write_to_file",
            "invoke_subagent",
        ):
            self.assertIn(token, matcher)
        self.assertEqual(
            lifecycle["PreToolUse"][0]["hooks"][0]["command"],
            "python server/hook_runner.py pre-tool-use",
        )


if __name__ == "__main__":
    unittest.main()
