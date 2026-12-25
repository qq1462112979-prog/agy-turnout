"""Loopback-only local HTTP bridge serving `ui/panel.html` and JSON APIs.

Designed for non-Antigravity hosts (such as Gemini App via FR-20 / ADR-14)
using Python 3.10+ stdlib only, zero third-party runtime dependencies, and
sharing the same `${PLUGIN_DATA}` directory as `turnout_mcp.py` and `ctl.py`.
"""

from __future__ import annotations

import argparse
import hmac
import ipaddress
import json
import os
import secrets
import socket
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import server  # noqa: E402
import server.turnout_mcp as turnout_mcp  # noqa: E402
from server.config import (  # noqa: E402
    TurnoutError,
    get_data_dir,
    list_backend_models,
    list_secret_slots,
    list_summary,
    plugin_root,
    save_backend_settings,
    secret_status,
    set_modes,
)
from server.jobs import (  # noqa: E402
    apply_job,
    diff_job,
    discard_job,
    get_job_status,
    list_jobs,
    stop_job,
    tail_log_chunk,
    undo_job,
)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
MAX_REQUEST_BODY_BYTES = 1024 * 1024


def is_loopback_host(host: str) -> bool:
    """Return True strictly for loopback hostnames or IP addresses."""
    cleaned = (host or "").strip().lower().strip("[]")
    if cleaned == "localhost":
        return True
    try:
        return ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return False


_LOOPBACK_HOST_NAMES = frozenset({"127.0.0.1", "localhost", "::1"})


def _format_origin_host(host: str) -> str:
    cleaned = (host or "").strip().lower().strip("[]")
    if ":" in cleaned:
        return f"[{cleaned}]"
    return cleaned


def _allowed_host_names(bound_host: str) -> frozenset[str]:
    names = set(_LOOPBACK_HOST_NAMES)
    cleaned = (bound_host or "").strip().lower().strip("[]")
    if cleaned:
        names.add(cleaned)
    return frozenset(names)


def _own_origins(bound_host: str, bound_port: int) -> frozenset[str]:
    return frozenset(
        f"http://{_format_origin_host(name)}:{bound_port}" for name in _allowed_host_names(bound_host)
    )


def _is_allowed_origin(origin: str, allowed_origins: frozenset[str]) -> bool:
    return origin in allowed_origins


def _parse_bool_field(body: dict[str, Any], name: str, default: bool = False) -> bool:
    if name not in body:
        return default
    value = body[name]
    if not isinstance(value, bool):
        raise TurnoutError("INVALID_ARGUMENT", f"参数 {name} 必须是 JSON 布尔值。")
    return value


def _http_status_for_error(code: str) -> HTTPStatus:
    upper = (code or "").upper()
    if upper.endswith("NOT_FOUND"):
        return HTTPStatus.NOT_FOUND
    if upper == "LOCK_TIMEOUT":
        return HTTPStatus.SERVICE_UNAVAILABLE
    if (
        upper == "INVALID_STATE"
        or upper == "OUT_OF_SCOPE_EDIT"
        or "CONFLICT" in upper
    ):
        return HTTPStatus.CONFLICT
    return HTTPStatus.BAD_REQUEST


def _mask_token(token: str) -> str:
    if len(token) <= 4:
        return "..."
    return f"{token[:4]}..."


def _write_token_file(data_dir: Path, token: str) -> Path:
    data_dir.mkdir(parents=True, exist_ok=True)
    token_path = data_dir / "web_token"
    token_path.write_text(token, encoding="utf-8")
    try:
        token_path.chmod(0o600)
    except OSError:
        pass
    return token_path


def _first_query_param(query: dict[str, list[str]], name: str) -> str | None:
    values = query.get(name)
    return values[0] if values else None


def _parse_int_param(query: dict[str, list[str]], name: str, default: int, minimum: int, maximum: int) -> int:
    raw = _first_query_param(query, name)
    if raw is None or raw == "":
        return default
    try:
        val = int(raw)
    except ValueError as exc:
        raise TurnoutError("INVALID_ARGUMENT", f"参数 {name} 必须是整数。") from exc
    if val < minimum or val > maximum:
        raise TurnoutError("INVALID_ARGUMENT", f"参数 {name} 必须在 {minimum}..{maximum} 范围内。")
    return val


def _json_bytes(payload: Any) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _list_models_payload(backend: str, data_dir: Path) -> Any:
    fn = getattr(turnout_mcp, "_ui_list_models", None)
    if callable(fn):
        return fn({"backend": backend})
    res = list_backend_models(backend, data_dir=data_dir)
    if isinstance(res, dict):
        res = dict(res)
        res["secrets"] = secret_status(data_dir=data_dir)
        res["secret_slots"] = list_secret_slots(data_dir=data_dir)
    return res


class TurnoutWebBridgeServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        data_dir: Path,
        panel_path: Path,
        auth_token: str | None,
    ) -> None:
        self.data_dir = data_dir
        self.panel_path = panel_path
        self.auth_token = auth_token
        super().__init__(server_address, _BridgeRequestHandler)
        self.allowed_origins = _own_origins(str(self.server_address[0]), int(self.server_address[1]))


class TurnoutWebBridgeIPv6Server(TurnoutWebBridgeServer):
    address_family = socket.AF_INET6


class _BridgeRequestHandler(BaseHTTPRequestHandler):
    server: TurnoutWebBridgeServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        origin = (self.headers.get("Origin") or "").strip()
        if origin and _is_allowed_origin(origin, self.server.allowed_origins):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Turnout-Token")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

    def _send_json(self, status: int, payload: Any) -> None:
        body = _json_bytes(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._send_security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(self, status: int, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        err: dict[str, Any] = {"code": code, "message": message}
        if details:
            err["details"] = details
        self._send_json(status, err)

    def _check_host(self) -> bool:
        raw = (self.headers.get("Host") or "").strip()
        if not raw or "://" in raw or "/" in raw or "@" in raw:
            self._send_error_json(HTTPStatus.FORBIDDEN, "FORBIDDEN_HOST", "Host 头必须匹配本地回环地址与当前端口。")
            return False
        try:
            parsed = urlparse(f"//{raw}")
            hostname = (parsed.hostname or "").strip().lower()
            port = parsed.port
            if parsed.path or parsed.query or parsed.fragment:
                raise ValueError("unexpected host components")
        except ValueError:
            self._send_error_json(HTTPStatus.FORBIDDEN, "FORBIDDEN_HOST", "Host 头必须匹配本地回环地址与当前端口。")
            return False
        bound_host = str(self.server.server_address[0])
        bound_port = int(self.server.server_address[1])
        if hostname not in _allowed_host_names(bound_host) or port != bound_port:
            self._send_error_json(HTTPStatus.FORBIDDEN, "FORBIDDEN_HOST", "Host 头必须匹配本地回环地址与当前端口。")
            return False
        return True

    def _check_origin(self) -> bool:
        if not self._check_host():
            return False
        origin = self.headers.get("Origin")
        if origin is not None and not _is_allowed_origin(origin.strip(), self.server.allowed_origins):
            self._send_error_json(HTTPStatus.FORBIDDEN, "FORBIDDEN_ORIGIN", "仅允许当前桥接服务的本地回环 Origin 访问。")
            return False
        return True

    def _check_auth(self) -> bool:
        expected = self.server.auth_token
        if not expected:
            return True
        provided = self.headers.get("X-Turnout-Token") or ""
        try:
            matches = hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))
        except UnicodeEncodeError:
            matches = False
        if not matches:
            self._send_error_json(HTTPStatus.UNAUTHORIZED, "UNAUTHORIZED", "缺少或无效的 X-Turnout-Token。")
            return False
        return True

    def _read_json_body(self) -> dict[str, Any]:
        raw_len = self.headers.get("Content-Length") or "0"
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise TurnoutError("INVALID_ARGUMENT", "无效的 Content-Length。") from exc
        if length < 0 or length > MAX_REQUEST_BODY_BYTES:
            raise TurnoutError("INVALID_ARGUMENT", "请求体过大或长度非法。")
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise TurnoutError("INVALID_ARGUMENT", "请求体必须是合法的 UTF-8 JSON。") from exc
        if not isinstance(parsed, dict):
            raise TurnoutError("INVALID_ARGUMENT", "请求体 JSON 顶层必须是对象。")
        return parsed

    def do_OPTIONS(self) -> None:  # noqa: N802
        if not self._check_origin():
            return
        self.send_response(HTTPStatus.NO_CONTENT)
        self._send_security_headers()
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        if not self._check_origin():
            return
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query, keep_blank_values=False)
        ddir = self.server.data_dir

        if path in ("/", "/panel.html"):
            if not self.server.panel_path.is_file():
                self._send_error_json(HTTPStatus.NOT_FOUND, "PANEL_NOT_FOUND", "未找到 ui/panel.html。")
                return
            try:
                body = self.server.panel_path.read_text(encoding="utf-8").encode("utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                self._send_error_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    "INTERNAL_ERROR",
                    f"未预期错误：{type(exc).__name__}",
                )
                return
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self._send_security_headers()
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/api/health":
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "version": server.__version__,
                    "auth_required": bool(self.server.auth_token),
                },
            )
            return

        if not self._check_auth():
            return

        try:
            if path == "/api/state":
                limit = _parse_int_param(query, "limit", 30, 1, 200)
                conv = _first_query_param(query, "conversation_id")
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "config": list_summary(data_dir=ddir),
                        "jobs": list_jobs(limit=limit, conversation_id=conv, data_dir=ddir),
                    },
                )
                return

            if path == "/api/models":
                raw_backend = (query.get("backend") or [""])[0]
                backend = raw_backend.strip() if isinstance(raw_backend, str) else ""
                if not backend:
                    raise TurnoutError("INVALID_ARGUMENT", "缺少必填查询参数 backend。")
                self._send_json(HTTPStatus.OK, _list_models_payload(backend, ddir))
                return

            if path == "/api/jobs":
                limit = _parse_int_param(query, "limit", 30, 1, 200)
                conv = _first_query_param(query, "conversation_id")
                self._send_json(HTTPStatus.OK, {"jobs": list_jobs(limit=limit, conversation_id=conv, data_dir=ddir)})
                return

            if path.startswith("/api/jobs/"):
                parts = [unquote(p) for p in path[len("/api/jobs/") :].split("/") if p]
                if len(parts) == 1:
                    self._send_json(HTTPStatus.OK, get_job_status(parts[0], data_dir=ddir))
                    return
                if len(parts) == 2 and parts[1] == "diff":
                    self._send_json(HTTPStatus.OK, diff_job(parts[0], data_dir=ddir))
                    return
                if len(parts) == 2 and parts[1] == "log":
                    offset = _parse_int_param(query, "offset", 0, 0, 10**9)
                    limit_bytes = _parse_int_param(query, "limit_bytes", 65536, 1, 512 * 1024)
                    self._send_json(
                        HTTPStatus.OK,
                        tail_log_chunk(parts[0], offset=offset, limit_bytes=limit_bytes, data_dir=ddir),
                    )
                    return

            self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", f"未知路径：{path}")
        except TurnoutError as exc:
            self._send_error_json(_http_status_for_error(exc.code), exc.code, exc.message, exc.details)
        except Exception as exc:
            self._send_error_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "INTERNAL_ERROR",
                f"未预期错误：{type(exc).__name__}",
            )

    def do_POST(self) -> None:  # noqa: N802
        if not self._check_origin() or not self._check_auth():
            return
        parsed = urlparse(self.path)
        path = parsed.path
        ddir = self.server.data_dir

        try:
            body = self._read_json_body()

            if path.startswith("/api/jobs/"):
                parts = [unquote(p) for p in path[len("/api/jobs/") :].split("/") if p]
                if len(parts) == 2:
                    job_id, action = parts
                    if action == "apply":
                        self._send_json(
                            HTTPStatus.OK,
                            apply_job(job_id, force=_parse_bool_field(body, "force"), data_dir=ddir),
                        )
                        return
                    if action == "undo":
                        self._send_json(
                            HTTPStatus.OK,
                            undo_job(job_id, force=_parse_bool_field(body, "force"), data_dir=ddir),
                        )
                        return
                    if action == "stop":
                        self._send_json(HTTPStatus.OK, stop_job(job_id, data_dir=ddir))
                        return
                    if action == "discard":
                        self._send_json(HTTPStatus.OK, discard_job(job_id, data_dir=ddir))
                        return

            if path == "/api/modes":
                res = set_modes(
                    dispatch_mode=body.get("dispatch_mode"),
                    view_mode=body.get("view_mode"),
                    apply_policy=body.get("apply_policy"),
                    default_backend=body.get("default_backend"),
                    data_dir=ddir,
                )
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/config/settings":
                res = save_backend_settings(
                    backend=body.get("backend"),
                    enabled=body.get("enabled"),
                    default_model=body.get("default_model"),
                    cheap_model=body.get("cheap_model"),
                    strong_model=body.get("strong_model"),
                    mode_options=body.get("mode_options"),
                    default_backend=body.get("default_backend"),
                    routing=body.get("routing"),
                    limits=body.get("limits"),
                    data_dir=ddir,
                )
                self._send_json(HTTPStatus.OK, res)
                return

            self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", f"未知路径：{path}")
        except TurnoutError as exc:
            self._send_error_json(_http_status_for_error(exc.code), exc.code, exc.message, exc.details)
        except Exception as exc:
            self._send_error_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "INTERNAL_ERROR",
                f"未预期错误：{type(exc).__name__}",
            )


def create_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    *,
    data_dir: Path | None = None,
    panel_path: Path | None = None,
    auth_token: str | None = None,
) -> TurnoutWebBridgeServer:
    """Create a loopback-only HTTP bridge server without binding externally."""
    if not is_loopback_host(host):
        raise ValueError(f"web_bridge 仅允许绑定本地回环地址（收到：{host}）。")
    cleaned_host = (host or "").strip().lower().strip("[]")
    bind_host = cleaned_host if cleaned_host == "::1" else host
    server_cls = TurnoutWebBridgeIPv6Server if cleaned_host == "::1" else TurnoutWebBridgeServer
    ddir = data_dir or get_data_dir()
    panel = panel_path or (plugin_root() / "ui" / "panel.html")
    return server_cls(
        (bind_host, port),
        data_dir=ddir,
        panel_path=panel,
        auth_token=auth_token,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="turnout-web-bridge",
        description="agy-turnout 本地 127.0.0.1 Web 面板桥接服务（零第三方依赖）",
    )
    parser.add_argument("--host", default=DEFAULT_HOST, help="监听地址（仅限回环地址，默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="监听端口（默认 8765，0 为随机）")
    parser.add_argument("--data-dir", default=None, help="覆盖 AGY_TURNOUT_DATA_DIR")
    parser.add_argument(
        "--token",
        default=None,
        help="接口 X-Turnout-Token（省略时读取 TURNOUT_WEB_TOKEN 环境变量，否则自动生成并写入 <data_dir>/web_token）",
    )
    parser.add_argument("--no-auth", action="store_true", help="关闭接口令牌校验（仅限受信任本机调试）")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.port < 0 or args.port > 65535:
        parser.error("--port 必须在 0..65535 范围内")
    ddir = Path(args.data_dir) if args.data_dir else get_data_dir()
    env_token = (os.environ.get("TURNOUT_WEB_TOKEN") or "").strip() or None
    generated = False
    if args.no_auth:
        token = None
    elif args.token:
        token = args.token
    elif env_token:
        token = env_token
    else:
        token = secrets.token_urlsafe(24)
        generated = True
    httpd = create_server(args.host, args.port, data_dir=ddir, auth_token=token)
    bound_host, bound_port = httpd.server_address[:2]
    display_host = _format_origin_host(str(bound_host))
    print(f"agy-turnout web bridge listening on http://{display_host}:{bound_port}/", flush=True)
    if token:
        if generated:
            try:
                token_path = _write_token_file(ddir, token)
            except OSError as exc:
                print(f"无法写入 web_token 文件：{type(exc).__name__}", file=sys.stderr, flush=True)
            else:
                print(f"生成的 X-Turnout-Token 已写入：{token_path}", flush=True)
        print(f"X-Turnout-Token (masked): {_mask_token(token)}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
