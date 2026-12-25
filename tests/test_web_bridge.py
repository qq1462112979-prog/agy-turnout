"""Unit tests for the loopback-only local HTTP bridge (`server/web_bridge.py`)."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.parse import urlunparse
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server import web_bridge  # noqa: E402
from server.config import TurnoutError  # noqa: E402


class TestWebBridge(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name) / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.panel_path = Path(self._tmp.name) / "panel.html"
        self.panel_path.write_text("<html><body>Turnout Panel</body></html>", encoding="utf-8")
        self.token = "test-secret-token"
        self.server = web_bridge.create_server(
            "127.0.0.1",
            0,
            data_dir=self.data_dir,
            panel_path=self.panel_path,
            auth_token=self.token,
        )
        host, port = self.server.server_address[:2]
        self.host = host
        self.port = port
        self.base_url = urlunparse(("http", f"{host}:{port}", "", "", "", ""))
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=2)
        self._tmp.cleanup()

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: dict | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], str]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req_headers = dict(headers or {})
        if body is not None:
            req_headers.setdefault("Content-Type", "application/json")
        req = Request(self.base_url + path, data=data, headers=req_headers, method=method)
        try:
            with urlopen(req, timeout=5) as resp:
                return resp.status, dict(resp.headers.items()), resp.read().decode("utf-8")
        except HTTPError as err:
            with err:
                return err.code, dict(err.headers.items()), err.read().decode("utf-8")

    def test_rejects_non_loopback_bind(self) -> None:
        for bad_host in ("0.0.0.0", "192.168.1.10", "::", "non-loopback.local"):
            with self.subTest(host=bad_host):
                with self.assertRaises(ValueError):
                    web_bridge.create_server(bad_host, 0, data_dir=self.data_dir, panel_path=self.panel_path)

    def test_serves_panel_and_health(self) -> None:
        status, headers, body = self._request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertIn("Turnout Panel", body)

        status, _, body = self._request("GET", "/api/health")
        self.assertEqual(status, 200)
        parsed = json.loads(body)
        self.assertTrue(parsed["ok"])
        self.assertTrue(parsed["auth_required"])
        self.assertNotIn("data_dir", parsed)

    def test_origin_and_token_guards(self) -> None:
        bad_origin = urlunparse(("http", "10.0.0.1:8080", "", "", "", ""))
        status, _, body = self._request("GET", "/api/health", headers={"Origin": bad_origin})
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(body)["code"], "FORBIDDEN_ORIGIN")

        own_origin = self.base_url
        status, headers, _ = self._request("OPTIONS", "/api/modes", headers={"Origin": own_origin})
        self.assertEqual(status, 204)
        self.assertEqual(headers.get("Access-Control-Allow-Origin"), own_origin)

        foreign_origin = urlunparse(("http", f"127.0.0.1:{self.port + 1}", "", "", "", ""))
        status, _, body = self._request("OPTIONS", "/api/modes", headers={"Origin": foreign_origin})
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(body)["code"], "FORBIDDEN_ORIGIN")

        status, _, body = self._request(
            "GET",
            "/api/health",
            headers={"Host": f"evil.example:{self.port}"},
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(body)["code"], "FORBIDDEN_HOST")

        status, _, body = self._request("POST", "/api/modes", body={"view_mode": "monitor"})
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(body)["code"], "UNAUTHORIZED")

        for path in ("/api/state", "/api/jobs", "/api/jobs/j1"):
            with self.subTest(path=path):
                status, _, body = self._request("GET", path)
                self.assertEqual(status, 401)
                self.assertEqual(json.loads(body)["code"], "UNAUTHORIZED")

        status, _, body = self._request(
            "POST",
            "/api/modes",
            body={"view_mode": "monitor"},
            headers={"X-Turnout-Token": "tést-token"},
        )
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(body)["code"], "UNAUTHORIZED")

    def test_force_field_requires_json_bool(self) -> None:
        with patch.object(web_bridge, "apply_job", return_value={"job_id": "j1", "status": "applied"}) as mock_apply:
            status, _, _ = self._request(
                "POST",
                "/api/jobs/j1/apply",
                body={},
                headers={"X-Turnout-Token": self.token},
            )
            self.assertEqual(status, 200)
            mock_apply.assert_called_once_with("j1", force=False, data_dir=self.data_dir)

            mock_apply.reset_mock()
            status, _, body = self._request(
                "POST",
                "/api/jobs/j1/apply",
                body={"force": "false"},
                headers={"X-Turnout-Token": self.token},
            )
            self.assertEqual(status, 400)
            self.assertEqual(json.loads(body)["code"], "INVALID_ARGUMENT")
            mock_apply.assert_not_called()

        with patch.object(web_bridge, "undo_job", return_value={"job_id": "j1", "status": "undone"}) as mock_undo:
            status, _, _ = self._request(
                "POST",
                "/api/jobs/j1/undo",
                body={"force": True},
                headers={"X-Turnout-Token": self.token},
            )
            self.assertEqual(status, 200)
            mock_undo.assert_called_once_with("j1", force=True, data_dir=self.data_dir)

    def test_error_status_mapping(self) -> None:
        with patch.object(
            web_bridge,
            "get_job_status",
            side_effect=TurnoutError("JOB_NOT_FOUND", "未找到任务：j1", {"job_id": "j1"}),
        ):
            status, _, body = self._request("GET", "/api/jobs/j1", headers={"X-Turnout-Token": self.token})
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body)["code"], "JOB_NOT_FOUND")

        with patch.object(
            web_bridge,
            "apply_job",
            side_effect=TurnoutError("APPLY_CONFLICT", "冲突"),
        ):
            status, _, body = self._request(
                "POST",
                "/api/jobs/j1/apply",
                body={},
                headers={"X-Turnout-Token": self.token},
            )
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body)["code"], "APPLY_CONFLICT")

        with patch.object(
            web_bridge,
            "stop_job",
            side_effect=TurnoutError("LOCK_TIMEOUT", "锁超时"),
        ):
            status, _, body = self._request(
                "POST",
                "/api/jobs/j1/stop",
                body={},
                headers={"X-Turnout-Token": self.token},
            )
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(body)["code"], "LOCK_TIMEOUT")

    def test_routes_forward_to_core_modules(self) -> None:
        auth = {"X-Turnout-Token": self.token}
        with patch.object(web_bridge, "list_jobs", return_value=[{"job_id": "j1"}]) as mock_list:
            status, _, body = self._request(
                "GET",
                "/api/jobs?limit=5&conversation_id=c1",
                headers=auth,
            )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["jobs"][0]["job_id"], "j1")
        mock_list.assert_called_once_with(limit=5, conversation_id="c1", data_dir=self.data_dir)

        with patch.object(web_bridge, "apply_job", return_value={"job_id": "j1", "status": "applied"}) as mock_apply:
            status, _, body = self._request(
                "POST",
                "/api/jobs/j1/apply",
                body={"force": True},
                headers={"X-Turnout-Token": self.token},
            )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["status"], "applied")
        mock_apply.assert_called_once_with("j1", force=True, data_dir=self.data_dir)

        with patch.object(web_bridge, "tail_log_chunk", return_value={"chunk": "ok", "offset": 2}) as mock_log:
            status, _, body = self._request(
                "GET",
                "/api/jobs/j1/log?offset=0&limit_bytes=128",
                headers=auth,
            )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["chunk"], "ok")
        mock_log.assert_called_once_with("j1", offset=0, limit_bytes=128, data_dir=self.data_dir)

        with patch.object(web_bridge, "set_modes", return_value={"view_mode": "monitor"}) as mock_modes:
            status, _, body = self._request(
                "POST",
                "/api/modes",
                body={"view_mode": "monitor"},
                headers={"X-Turnout-Token": self.token},
            )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["view_mode"], "monitor")
        mock_modes.assert_called_once_with(
            dispatch_mode=None,
            view_mode="monitor",
            apply_policy=None,
            default_backend=None,
            data_dir=self.data_dir,
        )

    def test_models_endpoint_auth_backend_and_delegation(self) -> None:
        status, _, body = self._request("GET", "/api/models?backend=opencode")
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(body)["code"], "UNAUTHORIZED")

        auth = {"X-Turnout-Token": self.token}
        for path in ("/api/models", "/api/models?backend=", "/api/models?backend=%20%20"):
            with self.subTest(path=path):
                status, _, body = self._request("GET", path, headers=auth)
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(body)["code"], "INVALID_ARGUMENT")

        expected = {
            "backend": "opencode",
            "models": ["model-a"],
            "source": "probe",
            "secrets": {},
            "secret_slots": [],
        }
        with patch.object(
            web_bridge.turnout_mcp, "_ui_list_models", return_value=expected, create=True
        ) as mock_models:
            status, _, body = self._request(
                "GET", "/api/models?backend=opencode", headers=auth
            )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), expected)
        mock_models.assert_called_once_with({"backend": "opencode"})

        with patch.object(
            web_bridge,
            "list_backend_models",
            return_value={"backend": "dsh", "models": ["m1"], "source": "config"},
        ) as mock_list, patch.object(
            web_bridge, "secret_status", return_value={"KEY": {"configured": False, "source": "none"}}
        ), patch.object(web_bridge, "list_secret_slots", return_value=[]):
            status, _, body = self._request("GET", "/api/models?backend=dsh", headers=auth)
        self.assertEqual(status, 200)
        parsed = json.loads(body)
        self.assertEqual(parsed["models"], ["m1"])
        self.assertIn("secrets", parsed)
        self.assertIn("secret_slots", parsed)
        mock_list.assert_called_once_with("dsh", data_dir=self.data_dir)

    def test_main_env_token_and_generated_token_file(self) -> None:
        fake = MagicMock()
        fake.server_address = ("127.0.0.1", 8765)

        env_out = io.StringIO()
        with patch.dict(os.environ, {"TURNOUT_WEB_TOKEN": "env-secret-token"}, clear=False):
            with patch.object(web_bridge, "create_server", return_value=fake) as mock_create:
                with redirect_stdout(env_out):
                    rc = web_bridge.main(["--data-dir", str(self.data_dir)])
        self.assertEqual(rc, 0)
        self.assertEqual(mock_create.call_args.kwargs["auth_token"], "env-secret-token")
        self.assertNotIn("env-secret-token", env_out.getvalue())
        self.assertIn("env-...", env_out.getvalue())

        gen_out = io.StringIO()
        with patch.dict(os.environ, {"TURNOUT_WEB_TOKEN": ""}, clear=False):
            with patch.object(web_bridge, "create_server", return_value=fake) as mock_create:
                with redirect_stdout(gen_out):
                    rc = web_bridge.main(["--data-dir", str(self.data_dir)])
        self.assertEqual(rc, 0)
        generated_token = mock_create.call_args.kwargs["auth_token"]
        self.assertTrue(generated_token)
        token_path = self.data_dir / "web_token"
        self.assertEqual(token_path.read_text(encoding="utf-8"), generated_token)
        output = gen_out.getvalue()
        self.assertNotIn(generated_token, output)
        self.assertIn(str(token_path), output)


if __name__ == "__main__":
    unittest.main()
