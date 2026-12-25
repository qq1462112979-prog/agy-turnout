import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from server import turnout_mcp

ROOT = Path(__file__).resolve().parent.parent


class TestMcpProtocol(unittest.TestCase):
    def test_tools_visibility_and_counts(self) -> None:
        resp = turnout_mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        tools = resp["result"]["tools"]
        model_visible = [
            t for t in tools if (t.get("_meta", {}).get("ui", {}).get("visibility") != ["app"])
        ]
        app_only = [
            t for t in tools if (t.get("_meta", {}).get("ui", {}).get("visibility") == ["app"])
        ]
        self.assertEqual([t["name"] for t in model_visible], ["turnout_list", "turnout_run", "turnout_status"])
        self.assertEqual(len(app_only), 10)
        for t in app_only:
            self.assertTrue(t["name"].startswith("turnout_ui_"))
        self.assertIn("turnout_ui_set_modes", [t["name"] for t in app_only])
        self.assertEqual(len(model_visible), 3)

    def test_ui_resource_mime_and_content(self) -> None:
        resp = turnout_mcp.handle_request(
            {"jsonrpc": "2.0", "id": 2, "method": "resources/read", "params": {"uri": turnout_mcp.APP_URI}}
        )
        item = resp["result"]["contents"][0]
        self.assertEqual(item["mimeType"], "text/html;profile=mcp-app")
        self.assertIn("<!doctype html>", item["text"].lower())

    def test_stdio_roundtrip_and_ctl_doctor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "AGY_TURNOUT_DATA_DIR": tmp}
            reqs = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "turnout_list", "arguments": {}}},
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "turnout_ui_set_modes", "arguments": {"dispatch_mode": "manual", "view_mode": "monitor"}},
                },
            ]
            payload = "\n".join(json.dumps(r) for r in reqs) + "\n"
            proc = subprocess.run(
                [sys.executable, str(ROOT / "server" / "turnout_mcp.py")],
                input=payload,
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                shell=False,
                check=True,
            )
            lines = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
            self.assertEqual(len(lines), 3)
            self.assertEqual(lines[0]["result"]["serverInfo"]["name"], "agy-turnout")
            self.assertFalse(lines[1]["result"]["isError"])
            self.assertIn("content", lines[1]["result"])
            self.assertIn("structuredContent", lines[1]["result"])
            self.assertEqual(lines[2]["result"]["structuredContent"]["dispatch_mode"], "manual")

            ctl_proc = subprocess.run(
                [sys.executable, str(ROOT / "server" / "ctl.py"), "doctor"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                shell=False,
                check=True,
            )
            report = json.loads(ctl_proc.stdout)
            self.assertEqual(report["dispatch_mode"], "manual")
            self.assertEqual(report["view_mode"], "monitor")

    def test_malformed_params_and_non_dict_top_level(self) -> None:
        for method in ("initialize", "tools/call", "resources/read"):
            resp = turnout_mcp.handle_request(
                {"jsonrpc": "2.0", "id": 21, "method": method, "params": ["bad"]}
            )
            self.assertIsNotNone(resp)
            self.assertEqual(resp["error"]["code"], -32602, method)

        resp_args = turnout_mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 22,
                "method": "tools/call",
                "params": {"name": "turnout_list", "arguments": "not-an-object"},
            }
        )
        self.assertEqual(resp_args["error"]["code"], -32602)

        resp_name = turnout_mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 23,
                "method": "tools/call",
                "params": {"name": 123, "arguments": {}},
            }
        )
        self.assertEqual(resp_name["error"]["code"], -32602)

        resp_bad_args_direct = turnout_mcp.handle_tool_call("turnout_list", ["bad"])  # type: ignore[arg-type]
        self.assertTrue(resp_bad_args_direct["isError"])
        self.assertEqual(
            resp_bad_args_direct["structuredContent"]["error"]["code"], "INVALID_ARGUMENT"
        )

        for bad_msg in (["not", "an", "object"], "bare-string", 42, None):
            resp = turnout_mcp.handle_request(bad_msg)  # type: ignore[arg-type]
            self.assertIsNotNone(resp)
            self.assertEqual(resp["error"]["code"], -32600)

    def test_malformed_jsonrpc_fuzz_matrix(self) -> None:
        for bad_root in (["not", "a", "dict"], "str", 42, None, True, 3.14):
            resp = turnout_mcp.handle_request(bad_root)  # type: ignore[arg-type]
            self.assertIsInstance(resp, dict, bad_root)
            self.assertEqual(resp["jsonrpc"], "2.0")
            self.assertEqual(resp["error"]["code"], -32600, bad_root)
            self.assertIsNone(resp["id"])

        for bad_method in (123, None, [], {}, True, ""):
            resp = turnout_mcp.handle_request(
                {"jsonrpc": "2.0", "id": 40, "method": bad_method, "params": {}}  # type: ignore[dict-item]
            )
            self.assertIsInstance(resp, dict, bad_method)
            self.assertEqual(resp["error"]["code"], -32600, bad_method)

        for bad_params in (["x"], "x", 123, True, [], 3.5):
            for method in ("initialize", "tools/call", "resources/read"):
                resp = turnout_mcp.handle_request(
                    {"jsonrpc": "2.0", "id": 41, "method": method, "params": bad_params}
                )
                self.assertIsInstance(resp, dict, (method, bad_params))
                self.assertEqual(resp["error"]["code"], -32602, (method, bad_params))

        for bad_name in (None, 123, [], {}, "", "   "):
            resp = turnout_mcp.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 42,
                    "method": "tools/call",
                    "params": {"name": bad_name, "arguments": {}},
                }
            )
            self.assertEqual(resp["error"]["code"], -32602, bad_name)

        for bad_arguments in ("not-an-object", [], 42, True, 3.5):
            resp = turnout_mcp.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 43,
                    "method": "tools/call",
                    "params": {"name": "turnout_list", "arguments": bad_arguments},
                }
            )
            self.assertEqual(resp["error"]["code"], -32602, bad_arguments)

        resp_no_params_name = turnout_mcp.handle_request(
            {"jsonrpc": "2.0", "id": 44, "method": "tools/call"}
        )
        self.assertEqual(resp_no_params_name["error"]["code"], -32602)

    def test_save_settings_failure_leaves_secrets_unchanged(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            with patch.dict(os.environ, {"AGY_TURNOUT_DATA_DIR": tmp}, clear=False):
                resp_first = turnout_mcp.handle_tool_call(
                    "turnout_ui_save_settings",
                    {
                        "secret_action": "add",
                        "secret_key": "DEEPSEEK_API_KEY",
                        "secret_value": "sk-first-secret-1234567890",
                        "secret_label": "first",
                    },
                )
                self.assertFalse(resp_first["isError"], resp_first)
                before_slots = turnout_mcp.list_secret_slots()
                self.assertEqual(len(before_slots), 1)
                vault_path = Path(tmp) / "secrets_vault.json"
                env_path = Path(tmp) / ".env"
                before_vault = vault_path.read_bytes()
                before_env = env_path.read_bytes()

                resp_fail_add = turnout_mcp.handle_tool_call(
                    "turnout_ui_save_settings",
                    {
                        "secret_action": "add",
                        "secret_key": "DEEPSEEK_API_KEY",
                        "secret_value": "sk-second-secret-9999999999",
                        "secret_label": "second",
                        "limits": {"idle_timeout_sec": 9999},
                    },
                )
                self.assertTrue(resp_fail_add["isError"])
                self.assertEqual(
                    resp_fail_add["structuredContent"]["error"]["code"], "INVALID_ARGUMENT"
                )
                self.assertEqual(turnout_mcp.list_secret_slots(), before_slots)
                self.assertEqual(vault_path.read_bytes(), before_vault)
                self.assertEqual(env_path.read_bytes(), before_env)

                resp_fail_update = turnout_mcp.handle_tool_call(
                    "turnout_ui_save_settings",
                    {
                        "secret_action": "update",
                        "secret_id": before_slots[0]["id"],
                        "secret_value": "sk-mutated-secret-0000000000",
                        "default_backend": "does-not-exist",
                    },
                )
                self.assertTrue(resp_fail_update["isError"])
                self.assertEqual(
                    resp_fail_update["structuredContent"]["error"]["code"], "INVALID_ARGUMENT"
                )
                self.assertEqual(turnout_mcp.list_secret_slots(), before_slots)
                self.assertEqual(vault_path.read_bytes(), before_vault)
                self.assertEqual(env_path.read_bytes(), before_env)

    def test_generic_exceptions_sanitize_host_paths_and_stack(self) -> None:
        host_message = (
            r"boom C:\Users\alice\.gemini\token.txt "
            r"and /home/alice/.config/secret.json"
            '\nTraceback (most recent call last):\n  File "C:\\work\\server.py", line 1'
        )
        with patch.object(turnout_mcp, "list_summary", side_effect=RuntimeError(host_message)):
            resp = turnout_mcp.handle_tool_call("turnout_list", {})
        self.assertTrue(resp["isError"])
        self.assertEqual(resp["structuredContent"]["error"]["code"], "INTERNAL_ERROR")
        blob = json.dumps(resp, ensure_ascii=False)
        self.assertIn("RuntimeError", blob)
        self.assertNotIn("C:\\Users\\alice", blob)
        self.assertNotIn("/home/alice", blob)
        self.assertNotIn("Traceback", blob)

        with patch.object(
            turnout_mcp,
            "_read_panel_html",
            side_effect=turnout_mcp.TurnoutError(
                "INTERNAL_ERROR", r"未找到 UI 资源：C:\Users\alice\panel.html"
            ),
        ):
            resp_resource = turnout_mcp.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 45,
                    "method": "resources/read",
                    "params": {"uri": turnout_mcp.APP_URI},
                }
            )
        self.assertEqual(resp_resource["error"]["code"], -32603)
        self.assertNotIn("C:\\Users\\alice", resp_resource["error"]["message"])

        clear = turnout_mcp._err_result(
            turnout_mcp.TurnoutError("INVALID_ARGUMENT", "参数无效：limits 超出范围。")
        )
        self.assertIn("参数无效：limits 超出范围。", clear["content"][0]["text"])

    def test_initialize_protocol_version_negotiation(self) -> None:
        for version in sorted(turnout_mcp.SUPPORTED_PROTOCOL_VERSIONS):
            resp = turnout_mcp.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 30,
                    "method": "initialize",
                    "params": {"protocolVersion": version},
                }
            )
            self.assertEqual(resp["result"]["protocolVersion"], version)

        unknown = turnout_mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 31,
                "method": "initialize",
                "params": {"protocolVersion": "1999-01-01"},
            }
        )
        self.assertEqual(unknown["result"]["protocolVersion"], turnout_mcp.LATEST_PROTOCOL_VERSION)

        missing = turnout_mcp.handle_request(
            {"jsonrpc": "2.0", "id": 32, "method": "initialize"}
        )
        self.assertEqual(missing["result"]["protocolVersion"], turnout_mcp.LATEST_PROTOCOL_VERSION)

        for bad_version in (123, None, {}, ["2024-11-05"]):
            resp = turnout_mcp.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 33,
                    "method": "initialize",
                    "params": {"protocolVersion": bad_version},
                }
            )
            self.assertEqual(resp["error"]["code"], -32602, bad_version)

    def test_stdio_survives_malformed_messages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "AGY_TURNOUT_DATA_DIR": tmp}
            lines = [
                json.dumps([1, 2]),
                json.dumps({"jsonrpc": "2.0", "id": 10, "method": "initialize", "params": []}),
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 11,
                        "method": "tools/call",
                        "params": {"name": "turnout_list", "arguments": "bad"},
                    }
                ),
                json.dumps({"jsonrpc": "2.0", "id": 12, "method": "resources/read", "params": []}),
                json.dumps({"jsonrpc": "2.0", "id": 13, "method": "ping"}),
            ]
            proc = subprocess.run(
                [sys.executable, str(ROOT / "server" / "turnout_mcp.py")],
                input="\n".join(lines) + "\n",
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                shell=False,
                check=True,
            )
            resps = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
            self.assertEqual(len(resps), 5)
            self.assertEqual(resps[0]["error"]["code"], -32600)
            for idx in (1, 2, 3):
                self.assertEqual(resps[idx]["error"]["code"], -32602, idx)
            self.assertEqual(resps[4]["id"], 13)
            self.assertEqual(resps[4]["result"], {})

    def test_unexpected_exceptions_return_redacted_internal_error(self) -> None:
        buf = io.StringIO()
        with patch.object(
            turnout_mcp, "handle_request", side_effect=RuntimeError("secret-traceback-detail")
        ):
            with contextlib.redirect_stdout(buf):
                turnout_mcp._process_tools_call({"jsonrpc": "2.0", "id": 9, "method": "tools/call"})
        resp = json.loads(buf.getvalue().strip())
        self.assertEqual(resp["id"], 9)
        self.assertEqual(resp["error"]["code"], -32603)
        self.assertNotIn("secret", resp["error"]["message"])
        self.assertNotIn("Traceback", resp["error"]["message"])

        buf = io.StringIO()
        with patch.object(
            turnout_mcp, "handle_request", side_effect=RuntimeError("secret-sync-detail")
        ):
            with patch.object(
                sys,
                "stdin",
                io.StringIO(json.dumps({"jsonrpc": "2.0", "id": 14, "method": "ping"}) + "\n"),
            ):
                with contextlib.redirect_stdout(buf):
                    rc = turnout_mcp.serve_stdio()
        self.assertEqual(rc, 0)
        resp_sync = json.loads(buf.getvalue().strip())
        self.assertEqual(resp_sync["id"], 14)
        self.assertEqual(resp_sync["error"]["code"], -32603)
        self.assertNotIn("secret", resp_sync["error"]["message"])

    def test_stale_process_fingerprint_and_surfaces(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "server").mkdir()
            (root / "plugin.json").write_text("{}", encoding="utf-8")
            mod = root / "server" / "mod.py"
            mod.write_text("value = 1\n", encoding="utf-8")
            cache_dir = root / "server" / "__pycache__"
            cache_dir.mkdir()
            (cache_dir / "mod.pyc").write_bytes(b"junk")

            fp_boot = turnout_mcp._compute_server_code_fingerprint(root)
            rels = [item[0] for item in fp_boot]
            self.assertEqual(rels, ["plugin.json", "server/mod.py"])
            self.assertFalse(
                turnout_mcp._is_server_code_stale(root, fp_boot, bypass_cache=True)
            )
            mod.write_text("value = 12345\n", encoding="utf-8")
            fp_changed = turnout_mcp._compute_server_code_fingerprint(root)
            self.assertNotEqual(fp_boot, fp_changed)
            self.assertTrue(
                turnout_mcp._is_server_code_stale(root, fp_boot, bypass_cache=True)
            )
            self.assertFalse(
                turnout_mcp._is_server_code_stale(root, fp_changed, bypass_cache=True)
            )

        minimal_summary = {
            "backends": [],
            "dispatch_mode": "auto",
            "view_mode": "monitor",
            "apply_policy": "review",
            "default_backend": "auto",
            "routing": {},
            "secrets": {},
            "secret_slots": [],
        }
        with patch.object(turnout_mcp, "list_summary", return_value=minimal_summary), patch.object(
            turnout_mcp, "_is_server_code_stale", return_value=True
        ):
            resp = turnout_mcp.handle_tool_call("turnout_list", {})
        self.assertFalse(resp["isError"])
        self.assertTrue(resp["structuredContent"]["stale_process"])
        self.assertIn("MCP server process is stale", resp["content"][0]["text"])

        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"AGY_TURNOUT_DATA_DIR": tmp}, clear=False):
                with patch.object(
                    turnout_mcp, "_is_server_code_stale", return_value=True
                ), patch.object(turnout_mcp, "list_jobs", return_value=[]), patch.object(
                    turnout_mcp, "load_sessions", return_value={}
                ), patch.object(
                    turnout_mcp, "get_adapter_ui_schemas", return_value=[]
                ), patch.object(turnout_mcp, "get_secret_specs", return_value=[]):
                    state_resp = turnout_mcp.handle_tool_call("turnout_ui_state", {})
                self.assertFalse(state_resp["isError"])
                self.assertIs(state_resp["structuredContent"]["stale_process"], True)

                with patch.object(
                    turnout_mcp, "_is_server_code_stale", return_value=False
                ), patch.object(turnout_mcp, "list_jobs", return_value=[]), patch.object(
                    turnout_mcp, "load_sessions", return_value={}
                ), patch.object(
                    turnout_mcp, "get_adapter_ui_schemas", return_value=[]
                ), patch.object(turnout_mcp, "get_secret_specs", return_value=[]):
                    fresh = turnout_mcp.handle_tool_call("turnout_ui_state", {})
                self.assertIs(fresh["structuredContent"]["stale_process"], False)

    def test_plugin_manifest_structure(self) -> None:
        manifest = json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))
        allowed = {"name", "description", "logo", "suggestedPrompts", "displayName", "version", "author", "homepage", "repository", "disabled"}
        self.assertTrue(set(manifest.keys()).issubset(allowed))
        self.assertEqual(manifest.get("logo"), "assets/logo.svg")
        logo_path = ROOT / "assets" / "logo.svg"
        self.assertTrue(logo_path.is_file())
        self.assertIn("<svg", logo_path.read_text(encoding="utf-8"))
        mcp_cfg = json.loads((ROOT / "mcp_config.json").read_text(encoding="utf-8"))
        self.assertIn("turnout", mcp_cfg["mcpServers"])

    def test_monitor_tool_entrypoints(self) -> None:
        tools = turnout_mcp.handle_request({"jsonrpc": "2.0", "id": 15, "method": "tools/list"})[
            "result"
        ]["tools"]
        entrypoint_tools = [
            t["name"]
            for t in tools
            if t.get("_meta", {}).get("com.google.antigravity/ui", {}).get("entrypoints")
        ]
        self.assertEqual(entrypoint_tools, ["turnout_status"])
        status_tool = next(t for t in tools if t["name"] == "turnout_status")
        entrypoints = status_tool["_meta"]["com.google.antigravity/ui"]["entrypoints"]
        aux = next(e for e in entrypoints if e["type"] == "aux_pane")
        self.assertEqual(aux["title"], "Turnout")
        self.assertIs(aux["hideFloatingComposer"], True)
        glob = next(e for e in entrypoints if e["type"] == "global")
        self.assertEqual(glob["title"], "Turnout")


if __name__ == "__main__":
    unittest.main()
