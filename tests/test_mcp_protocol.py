import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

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

    def test_plugin_manifest_structure(self) -> None:
        manifest = json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))
        allowed = {"name", "description", "logo", "suggestedPrompts", "displayName", "version", "author", "homepage", "repository", "disabled"}
        self.assertTrue(set(manifest.keys()).issubset(allowed))
        mcp_cfg = json.loads((ROOT / "mcp_config.json").read_text(encoding="utf-8"))
        self.assertIn("turnout", mcp_cfg["mcpServers"])


if __name__ == "__main__":
    unittest.main()
