"""Zero-dependency MCP stdio JSON-RPC 2.0 server with SEP-1865 MCP Apps support.

Exposes:
- Exactly 3 LLM-visible tools: turnout_list, turnout_run, turnout_status
- 10 App-only tools (`_meta.ui.visibility: ["app"]`): turnout_ui_*
- 1 UI resource: ui://agy-turnout/panel.html (MIME: text/html;profile=mcp-app)
"""

from __future__ import annotations

import atexit
import concurrent.futures
import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, overload

# Support running directly via `python server/turnout_mcp.py`
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

_STALE_CACHE_TTL_SEC = 5.0
_STALE_CACHE_LOCK = threading.Lock()
_STALE_CACHE: dict[str, Any] = {"at": -1.0, "value": False}


def _compute_server_code_fingerprint(
    root: Path | None = None,
) -> tuple[tuple[str, int, int], ...]:
    base = Path(root) if root is not None else _ROOT
    entries: list[tuple[str, int, int]] = []
    candidates: list[Path] = [base / "plugin.json"]
    server_dir = base / "server"
    try:
        if server_dir.is_dir():
            for dirpath, dirnames, filenames in os.walk(server_dir):
                dirnames[:] = [d for d in dirnames if d != "__pycache__"]
                for filename in filenames:
                    if filename.endswith(".py"):
                        candidates.append(Path(dirpath) / filename)
    except OSError:
        pass
    for path in candidates:
        try:
            st = path.stat()
            if not path.is_file():
                continue
            rel = path.relative_to(base).as_posix()
        except (OSError, ValueError):
            continue
        entries.append((rel, int(st.st_mtime_ns), int(st.st_size)))
    entries.sort(key=lambda item: item[0])
    return tuple(entries)


_BOOT_CODE_FINGERPRINT = _compute_server_code_fingerprint(_ROOT)


def _is_server_code_stale(
    root: Path | None = None,
    boot_fingerprint: tuple[tuple[str, int, int], ...] | None = None,
    *,
    bypass_cache: bool = False,
) -> bool:
    use_default = root is None and boot_fingerprint is None
    target_root = _ROOT if root is None else Path(root)
    boot = _BOOT_CODE_FINGERPRINT if boot_fingerprint is None else boot_fingerprint
    if not boot:
        return False
    if use_default and not bypass_cache:
        now = time.monotonic()
        with _STALE_CACHE_LOCK:
            cached_at = float(_STALE_CACHE.get("at", -1.0))
            if cached_at >= 0.0 and (now - cached_at) < _STALE_CACHE_TTL_SEC:
                return bool(_STALE_CACHE.get("value", False))
        current = _compute_server_code_fingerprint(target_root)
        stale = current != tuple(boot)
        with _STALE_CACHE_LOCK:
            _STALE_CACHE["at"] = time.monotonic()
            _STALE_CACHE["value"] = stale
        return stale
    current = _compute_server_code_fingerprint(target_root)
    stale = current != tuple(boot)
    if use_default:
        with _STALE_CACHE_LOCK:
            _STALE_CACHE["at"] = time.monotonic()
            _STALE_CACHE["value"] = stale
    return stale

from server import __version__, jobs  # noqa: E402
from server.adapters import get_adapter_ui_schemas, get_secret_specs
from server.config import (  # noqa: E402
    TurnoutError,
    activate_secret_slot,
    add_secret_slot,
    clear_secret,
    config_path,
    delete_secret_slot,
    list_backend_models,
    list_secret_slots,
    list_summary,
    logs_dir,
    plugin_root,
    redact_secrets,
    save_backend_settings,
    secret_status,
    set_modes,
    set_secret,
    update_secret_slot,
)
from server.jobs import (  # noqa: E402
    apply_job,
    await_jobs,
    diff_job,
    discard_job,
    get_job_status,
    list_jobs,
    start_job,
    stop_job,
    tail_log_chunk,
    undo_job,
)
from server.session_registry import (  # noqa: E402
    load_conversation_titles,
    load_sessions,
    normalize_path_key,
    path_basename,
    resolve_session_workspace,
)
from server.worktree import format_change_fingerprint_compact  # noqa: E402

APP_URI = "ui://agy-turnout/panel.html"
APP_MIME = "text/html;profile=mcp-app"
SUPPORTED_PROTOCOL_VERSIONS = frozenset(
    {
        "2024-11-05",
        "2025-03-26",
        "2025-06-18",
        "2025-11-25",
    }
)
LATEST_PROTOCOL_VERSION = "2025-11-25"
SUPPORTED_PROTOCOL_VERSION = LATEST_PROTOCOL_VERSION
_INTERNAL_ERROR_MESSAGE = "Internal error"
_TRACEBACK_MARKERS = (
    "Traceback (most recent call last):",
    '\n  File "',
    '\nFile "',
)
_WIN_ABS_PATH_RE = re.compile(r"(?:[A-Za-z]:[\\/]|\\\\)[^\s\"'<>|]+")
_POSIX_ABS_PATH_RE = re.compile(r"(?<![\w:./])/(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+")

APP_ONLY_META = {"ui": {"visibility": ["app"]}}
MONITOR_TOOL_META = {
    "ui": {"resourceUri": APP_URI},
    "com.google.antigravity/ui": {
        "entrypoints": [
            {"type": "aux_pane", "title": "Turnout", "hideFloatingComposer": True},
            {"type": "global", "title": "Turnout"},
        ]
    },
}

TOOLS: list[dict[str, Any]] = [
    # --- 3 LLM-visible tools (keep descriptions compact for token budget <= 430) ---
    {
        "name": "turnout_list",
        "description": "List modes/backends.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "turnout_run",
        "description": "Delegate task to external CLI.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "cwd": {"type": "string"},
                "prompt": {"type": "string"},
                "backend": {"type": "string", "default": "auto"},
                "tier": {"type": "string", "enum": ["cheap", "strong"], "default": "cheap"},
                "mode": {"type": "string", "enum": ["ro", "rw"], "default": "ro"},
                "use_worktree": {"type": "boolean"},
                "session_id": {"type": ["string", "null"]},
                "conversation_id": {"type": ["string", "null"]},
                "wait_sec": {"type": "integer", "minimum": 0, "maximum": 300, "default": 10},
                "task_type": {"type": "string", "enum": ["edit", "explore", "review", "test"]},
                "files": {"type": "array", "items": {"type": "string"}},
                "context": {"type": "string"},
                "verify": {"type": "string", "description": "Shell cmd (Win: cmd && or PS)"},
            },
            "required": ["cwd", "prompt"],
            "additionalProperties": False,
        },
        "_meta": {"ui": {"resourceUri": APP_URI}},
    },
    {
        "name": "turnout_status",
        "description": "Job status (empty=panel).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string"},
                "job_ids": {"type": "array", "items": {"type": "string"}},
                "wait_sec": {"type": "integer", "minimum": 0, "maximum": 300, "default": 0},
                "tail_chars": {"type": "integer", "minimum": 100, "maximum": 8000, "default": 4000},
                "conversation_id": {"type": ["string", "null"]},
            },
            "additionalProperties": False,
        },
        "_meta": MONITOR_TOOL_META,
    },
    # --- 10 App-only zero-token tools (hidden from LLM by host) ---
    {
        "name": "turnout_ui_state",
        "description": "Return modes, job list, and optional selected job metadata.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string"},
                "conversation_id": {"type": ["string", "null"]},
                "repo_root": {"type": ["string", "null"]},
            },
            "additionalProperties": False,
        },
        "_meta": APP_ONLY_META,
    },
    {
        "name": "turnout_ui_tail",
        "description": "Read incremental log chunk for panel streaming.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string"},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
                "limit_bytes": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 1048576,
                    "default": 65536,
                },
            },
            "required": ["job_id"],
            "additionalProperties": False,
        },
        "_meta": APP_ONLY_META,
    },
    {
        "name": "turnout_ui_diff",
        "description": "Return truncated unified diff for a job worktree.",
        "inputSchema": {
            "type": "object",
            "properties": {"job_id": {"type": "string"}},
            "required": ["job_id"],
            "additionalProperties": False,
        },
        "_meta": APP_ONLY_META,
    },
    {
        "name": "turnout_ui_stop",
        "description": "Stop a running job process tree.",
        "inputSchema": {
            "type": "object",
            "properties": {"job_id": {"type": "string"}},
            "required": ["job_id"],
            "additionalProperties": False,
        },
        "_meta": APP_ONLY_META,
    },
    {
        "name": "turnout_ui_apply",
        "description": "Snapshot main workspace and apply worktree changes.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string"},
                "force": {"type": "boolean", "default": False},
            },
            "required": ["job_id"],
            "additionalProperties": False,
        },
        "_meta": APP_ONLY_META,
    },
    {
        "name": "turnout_ui_undo",
        "description": "Revert applied job changes using SHA-256 snapshot.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string"},
                "force": {"type": "boolean", "default": False},
            },
            "required": ["job_id"],
            "additionalProperties": False,
        },
        "_meta": APP_ONLY_META,
    },
    {
        "name": "turnout_ui_discard",
        "description": "Discard a job worktree without touching main workspace.",
        "inputSchema": {
            "type": "object",
            "properties": {"job_id": {"type": "string"}},
            "required": ["job_id"],
            "additionalProperties": False,
        },
        "_meta": APP_ONLY_META,
    },
    {
        "name": "turnout_ui_set_modes",
        "description": "Update dispatch_mode, apply_policy, and/or view_mode in config.json.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dispatch_mode": {"type": "string", "enum": ["auto", "manual"]},
                "view_mode": {"type": "string", "enum": ["minimal", "monitor"]},
                "apply_policy": {"type": "string", "enum": ["review", "auto", "auto_apply"]},
            },
            "additionalProperties": False,
        },
        "_meta": APP_ONLY_META,
    },
    {
        "name": "turnout_ui_models",
        "description": "Discover available models and secret presence flags (no secret values).",
        "inputSchema": {
            "type": "object",
            "properties": {"backend": {"type": "string", "description": "后端名称；留空使用当前配置的默认后端"}},
            "additionalProperties": False,
        },
        "_meta": APP_ONLY_META,
    },
    {
        "name": "turnout_ui_save_settings",
        "description": "Save non-secret backend settings or update local secret vault (no echo).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "default_backend": {"type": "string"},
                "backend": {"type": "string"},
                "enabled": {"type": "boolean"},
                "cheap_model": {"type": "string"},
                "strong_model": {"type": "string"},
                "default_model": {"type": "string"},
                "mode_options": {"type": "object"},
                "routing": {"type": "object"},
                "limits": {"type": "object"},
                "secret_action": {"type": "string", "enum": ["add", "update", "activate", "delete"]},
                "secret_id": {"type": "string"},
                "secret_backend": {"type": "string"},
                "secret_label": {"type": "string"},
                "secret_key": {"type": "string"},
                "secret_value": {"type": "string"},
                "clear_secret_key": {"type": "string"},
            },
            "additionalProperties": False,
        },
        "_meta": APP_ONLY_META,
    },
]


def _compact_list_text(summary: dict[str, Any]) -> str:
    backends = summary.get("backends") or []
    ready: list[str] = []
    off: list[str] = []
    for b in backends:
        name = str(b.get("name"))
        if not (b.get("enabled") and b.get("available")):
            off.append(name)
            continue
        models = b.get("models") if isinstance(b.get("models"), dict) else {}
        tiers: list[str] = []
        if models.get("cheap"):
            tiers.append("cheap")
        if models.get("strong"):
            tiers.append("strong")
        ready.append(f"{name}[{','.join(tiers) if tiers else 'default'}]")
    dispatch_mode = summary.get("dispatch_mode", "auto")
    default_backend = summary.get("default_backend", "auto")
    apply_policy = summary.get("apply_policy", "review")
    if apply_policy == "auto_apply":
        apply_policy = "auto"
    ready_text = ",".join(ready) if ready else "none"
    routing_value = summary.get("routing")
    routing = routing_value if isinstance(routing_value, dict) else {}
    active_routes: list[tuple[str, str]] = []
    for slot in ("cheap", "strong", "ro"):
        val = routing.get(slot, "auto")
        b = str(val.get("backend", "auto") if isinstance(val, dict) else (val or "auto")).strip()
        model = str(val.get("model", "") if isinstance(val, dict) else "").strip()
        if slot == "ro":
            if b in ("", "auto", "follow_cheap") and not model:
                continue
        else:
            if b in ("", "auto") and not model:
                continue
        active_routes.append((slot, b))
    routing_text = ",".join(f"{k}={v}" for k, v in active_routes) if active_routes else "none"
    lines = [
        f"dispatch={dispatch_mode} apply={apply_policy} ready={ready_text} routing={routing_text}",
        f"view={summary.get('view_mode', 'monitor')} default={default_backend}",
    ]
    if off:
        lines.append(f"unavailable_or_disabled: {', '.join(off)}")
    if summary.get("setup_hint"):
        lines.append(f"hint: {summary['setup_hint']}")
    if summary.get("stale_process") is True:
        lines.append(
            "warning: MCP server process is stale (plugin files changed on disk); reload the plugin."
        )
    return "\n".join(lines)


def _compact_job_text(result: dict[str, Any]) -> str:
    changed = result.get("changed_files") or []
    line1 = (
        f"job={result['job_id']} status={result['status']} backend={result.get('backend')} mode={result.get('mode')}"
    )
    if result.get("auto_applied"):
        line1 += " auto_applied=true"
    line2 = f"changed={len(changed)} exit={result.get('exit_code')} duration_ms={result.get('duration_ms')}"
    if result.get("session_id"):
        line2 += f" session={result['session_id']}"
    parts = [line1, line2]
    fingerprint_text = format_change_fingerprint_compact(result.get("change_fingerprint"))
    if fingerprint_text:
        parts.append(fingerprint_text)
    verify_result = result.get("verify_result")
    if isinstance(verify_result, dict):
        if verify_result.get("passed"):
            parts.append("verify=pass")
        else:
            parts.append(f"verify=fail(exit={verify_result.get('exit_code')})")
    out_of_scope = result.get("out_of_scope_files")
    if isinstance(out_of_scope, list) and out_of_scope:
        parts.append(f"out_of_scope={','.join(str(p) for p in out_of_scope)}")
    usage = result.get("usage")
    if isinstance(usage, dict):
        usage_line = (
            f"usage: in={usage.get('input_tokens', 0)} out={usage.get('output_tokens', 0)} "
            f"reason={usage.get('reasoning_tokens', 0)} cost={usage.get('cost', 0)}"
        )
        if usage.get("output_tps") is not None:
            usage_line += f" tps={usage['output_tps']}"
        cache_rate = usage.get("cache_hit_rate")
        if cache_rate is None:
            cache_rate = result.get("cache_hit_rate")
        if isinstance(cache_rate, (int, float)) and not isinstance(cache_rate, bool):
            usage_line += f" cache_hit={float(cache_rate) * 100:.1f}%"
        parts.append(usage_line)
    if result.get("termination_reason"):
        parts.append(f"termination_reason={result['termination_reason']}")
    if result.get("has_recoverable_changes"):
        parts.append(f"recoverable=true (turnoutctl apply --force {result.get('job_id')})")
    if result.get("warning"):
        parts.append(f"warning: {result['warning']}")
    if result.get("error"):
        err = result["error"]
        parts.append(f"error: {err.get('code')} - {err.get('message')}")
    status = result.get("status")
    warning = result.get("warning")
    if status in ("failed", "timed_out", "stopped") or warning:
        err = result.get("error")
        if isinstance(err, dict):
            err_code = str(err.get("code") or "")
        elif err:
            err_code = str(err)
        else:
            err_code = ""
        detail = err_code or str(warning or "")[:120]
        parts.append(
            f"report_required: Explain this {status} ({detail}) and your fallback/remediation action to the user."
        )
    if result.get("summary"):
        parts.append(result["summary"])
    if result.get("ctl_hint"):
        parts.append(f"ctl: {result['ctl_hint']}")
    return "\n".join(parts)


def _ok_result(text: str, structured: dict[str, Any]) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": text}],
        "structuredContent": structured,
        "isError": False,
    }


def _sanitize_error_message(message: Any, fallback: str = "内部错误，请查看服务端日志。") -> str:
    """Strip stack details, secrets, and raw host absolute paths from error text."""
    text = str(message or "")
    for marker in _TRACEBACK_MARKERS:
        idx = text.find(marker)
        if idx != -1:
            text = text[:idx]
    text = redact_secrets(text)
    text = _WIN_ABS_PATH_RE.sub("<path>", text)
    text = _POSIX_ABS_PATH_RE.sub("<path>", text)
    text = " ".join(text.split())
    return text or fallback


def _sanitize_details(value: Any) -> Any:
    if isinstance(value, str):
        return _sanitize_error_message(value, fallback="")
    if isinstance(value, dict):
        return {k: _sanitize_details(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_details(v) for v in value]
    return value


def _file_snapshot(paths: dict[str, Path]) -> dict[str, bytes | None]:
    snapshot: dict[str, bytes | None] = {}
    for key, path in paths.items():
        try:
            snapshot[key] = path.read_bytes() if path.exists() else None
        except OSError:
            snapshot[key] = None
    return snapshot


def _restore_file_snapshot(paths: dict[str, Path], snapshot: dict[str, bytes | None]) -> None:
    for key, path in paths.items():
        content = snapshot.get(key)
        try:
            if content is None:
                path.unlink(missing_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
        except OSError:
            pass


def _err_result(err: TurnoutError) -> dict[str, Any]:
    payload = err.to_dict()
    sanitized_message = _sanitize_error_message(
        payload.get("message"), fallback="内部错误，请查看服务端日志。"
    )
    payload["message"] = sanitized_message
    if "details" in payload:
        payload["details"] = _sanitize_details(payload.get("details"))
    return {
        "content": [{"type": "text", "text": f"{err.code}: {sanitized_message}"}],
        "structuredContent": {"error": payload},
        "isError": True,
    }


def _parse_bool(
    value: Any,
    field: str,
    default: bool | None = None,
    *,
    allow_strings: bool = True,
) -> bool:
    if value is None:
        if default is None:
            raise TurnoutError("INVALID_ARGUMENT", f"{field} 必须为布尔值。")
        return default
    if isinstance(value, bool):
        return value
    if allow_strings and isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in ("true", "1"):
            return True
        if normalized in ("false", "0"):
            return False
    raise TurnoutError("INVALID_ARGUMENT", f"{field} 必须为布尔值。")


def _require_non_empty_str(params: dict[str, Any], field: str) -> str:
    value = params.get(field)
    if not isinstance(value, str) or not value.strip():
        raise TurnoutError("INVALID_ARGUMENT", f"{field} 必须为非空字符串。")
    return value


_SESSION_ID_FORBIDDEN_CHARS = frozenset("'\"&|;<>^%$")


def _validate_session_id(params: dict[str, Any]) -> str | None:
    value = params.get("session_id")
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise TurnoutError("INVALID_ARGUMENT", "session_id 必须为非空字符串。")
    for ch in value:
        if (
            ch.isspace()
            or ord(ch) < 32
            or ord(ch) == 127
            or ch in _SESSION_ID_FORBIDDEN_CHARS
        ):
            raise TurnoutError(
                "INVALID_ARGUMENT", "session_id 包含非法字符（空白、控制符或引号/命令元字符）。"
            )
    return value


@overload
def _parse_int(
    value: Any,
    field: str,
    *,
    default: int,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int: ...


@overload
def _parse_int(
    value: Any,
    field: str,
    *,
    default: None = None,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int | None: ...


def _parse_int(
    value: Any,
    field: str,
    *,
    default: int | None = None,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int | None:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise TurnoutError("INVALID_ARGUMENT", f"{field} 必须为整数。")
    if minimum is not None and value < minimum:
        raise TurnoutError("INVALID_ARGUMENT", f"{field} 不能小于 {minimum}。")
    if maximum is not None and value > maximum:
        raise TurnoutError("INVALID_ARGUMENT", f"{field} 不能大于 {maximum}。")
    return value


_STDOUT_LOCK = threading.Lock()


def _write_json_line(payload: dict[str, Any]) -> None:
    line = json.dumps(payload, ensure_ascii=False) + "\n"
    with _STDOUT_LOCK:
        sys.stdout.write(line)
        sys.stdout.flush()


_META_CONVERSATION_KEYS = (
    "antigravity.google/conversation_id",
    "conversationId",
    "conversation_id",
    "threadId",
    "thread_id",
)


def _normalize_cid(raw: Any) -> str | None:
    if isinstance(raw, str):
        trimmed = raw.strip()
        if trimmed:
            return trimmed[:128]
    return None


def _extract_meta_conversation_id(meta: Any) -> str | None:
    if isinstance(meta, dict):
        for key in _META_CONVERSATION_KEYS:
            val = _normalize_cid(meta.get(key))
            if val:
                return val
    return None


def _ui_state(
    job_id: str | None = None,
    active_conversation_id: str | None = None,
    host_conversation_id: str | None = None,
) -> dict[str, Any]:
    summary = list_summary()
    jobs = list_jobs(limit=150)
    host_cid = _normalize_cid(host_conversation_id)
    req_cid = _normalize_cid(active_conversation_id)
    effective_cid = req_cid or host_cid
    sessions = load_sessions()

    def _session_workspace(session: Any) -> str:
        if not isinstance(session, dict):
            return ""
        for key in ("workspace_root", "cwd"):
            value = session.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    def _session_last_active(session: Any) -> float:
        if not isinstance(session, dict):
            return 0.0
        try:
            return float(session.get("last_active_at") or 0.0)
        except (TypeError, ValueError):
            return 0.0

    conv_map: dict[str, dict[str, Any]] = {}
    for j in jobs:
        raw_cid = j.get("conversation_id")
        if not isinstance(raw_cid, str) or not raw_cid.strip():
            continue
        cid = raw_cid.strip()
        try:
            created = float(j.get("created_at") or 0.0)
        except (TypeError, ValueError):
            created = 0.0
        repo = j.get("repo_root") or j.get("cwd") or ""
        entry = conv_map.get(cid)
        if entry is None:
            conv_map[cid] = {
                "conversation_id": cid,
                "count": 1,
                "last_at": created,
                "repo_root": repo,
                "workspace_root": "",
                "title_hint": "",
            }
        else:
            entry["count"] += 1
            if created >= float(entry.get("last_at") or 0.0):
                entry["last_at"] = created
                entry["repo_root"] = repo or entry.get("repo_root", "")
            elif repo and not entry.get("repo_root"):
                entry["repo_root"] = repo

    # Merge authoritative session contexts (and include recent zero-job sessions).
    recent_session_cids: list[str] = []
    for cid, session in sessions.items():
        if not isinstance(cid, str) or not isinstance(session, dict):
            continue
        if _session_workspace(session):
            recent_session_cids.append(cid)
    recent_session_cids.sort(key=lambda cid: _session_last_active(sessions.get(cid)), reverse=True)
    eligible_session_cids = set(recent_session_cids[:20])
    if host_cid:
        eligible_session_cids.add(host_cid)
    if effective_cid:
        eligible_session_cids.add(effective_cid)

    for cid, session in sessions.items():
        if not isinstance(cid, str) or not isinstance(session, dict):
            continue
        session_ws = _session_workspace(session)
        title = str(session.get("title_hint") or "").strip()
        last_active = _session_last_active(session)
        entry = conv_map.get(cid)
        if entry is not None:
            if title:
                entry["title_hint"] = title
            if session_ws:
                entry["workspace_root"] = session_ws
                if not entry.get("repo_root"):
                    entry["repo_root"] = session_ws
            if last_active > float(entry.get("last_at") or 0.0):
                entry["last_at"] = last_active
        elif cid in eligible_session_cids and session_ws:
            conv_map[cid] = {
                "conversation_id": cid,
                "count": 0,
                "last_at": last_active,
                "repo_root": session_ws,
                "workspace_root": session_ws,
                "title_hint": title,
            }

    titles = load_conversation_titles(list(conv_map.keys()))
    for cid, entry in conv_map.items():
        entry["title"] = titles.get(cid, "")
        if not entry.get("workspace_root"):
            entry["workspace_root"] = entry.get("repo_root", "")

    conversations = sorted(
        conv_map.values(), key=lambda x: float(x.get("last_at") or 0.0), reverse=True
    )
    active_repo_root = resolve_session_workspace(effective_cid, sessions, jobs)

    workspaces_by_key: dict[str, dict[str, Any]] = {}

    def _add_workspace(repo_root: Any, count_inc: int, last_at: float) -> None:
        if not isinstance(repo_root, str):
            return
        cleaned = repo_root.strip()
        if not cleaned:
            return
        key = normalize_path_key(cleaned)
        if not key:
            return
        existing = workspaces_by_key.get(key)
        if existing is None:
            workspaces_by_key[key] = {
                "repo_root": cleaned,
                "name": path_basename(cleaned),
                "count": count_inc,
                "last_at": last_at,
            }
        else:
            existing["count"] += count_inc
            if last_at > float(existing.get("last_at") or 0.0):
                existing["last_at"] = last_at

    for j in jobs:
        try:
            job_ts = float(j.get("created_at") or 0.0)
        except (TypeError, ValueError):
            job_ts = 0.0
        _add_workspace(j.get("repo_root") or j.get("cwd") or "", 1, job_ts)
    for cid, session in sessions.items():
        if not isinstance(cid, str) or not isinstance(session, dict):
            continue
        _add_workspace(_session_workspace(session), 0, _session_last_active(session))
    if active_repo_root:
        active_session_ts = _session_last_active(sessions.get(effective_cid or ""))
        _add_workspace(active_repo_root, 0, active_session_ts)
    workspaces = sorted(
        workspaces_by_key.values(), key=lambda x: float(x.get("last_at") or 0.0), reverse=True
    )

    selected = None
    if job_id:
        selected = get_job_status(job_id, tail_chars=12000, include_details=True)
    elif effective_cid:
        preferred = next(
            (j for j in jobs if j.get("conversation_id") == effective_cid),
            None,
        )
        if preferred is not None:
            selected = get_job_status(preferred["job_id"], tail_chars=12000, include_details=True)
    elif jobs:
        selected = get_job_status(jobs[0]["job_id"], tail_chars=12000, include_details=True)

    return {
        "server_now": time.time(),
        "stale_process": _is_server_code_stale(),
        "dispatch_mode": summary["dispatch_mode"],
        "view_mode": summary["view_mode"],
        "apply_policy": summary.get("apply_policy", "review"),
        "routing": summary.get(
            "routing",
            {
                "cheap": {"backend": "auto", "model": ""},
                "strong": {"backend": "auto", "model": ""},
                "ro": {"backend": "follow_cheap", "model": ""},
            },
        ),
        "limits": summary.get(
            "limits",
            {
                "idle_timeout_sec": 300,
                "default_timeout_sec": 0,
                "max_steps": 0,
                "max_concurrent_jobs": 3,
                "headless_preamble": True,
                "worktree_base": "workspace",
            },
        ),
        "default_backend": summary.get("default_backend", "auto"),
        "backends": summary["backends"],
        "secrets": summary.get("secrets", {}),
        "secret_slots": summary.get("secret_slots", []),
        "supports_secret_slots": True,
        "adapter_schemas": get_adapter_ui_schemas(),
        "secret_specs": get_secret_specs(),
        "jobs": jobs,
        "selected": selected,
        "host_conversation_id": host_cid,
        "active_conversation_id": effective_cid,
        "active_repo_root": active_repo_root,
        "workspaces": workspaces,
        "conversations": conversations,
    }


def handle_tool_call(
    name: str, args: dict[str, Any] | None, meta: dict[str, Any] | None = None
) -> dict[str, Any]:
    if args is None:
        params: dict[str, Any] = {}
    elif isinstance(args, dict):
        params = args
    else:
        return _err_result(TurnoutError("INVALID_ARGUMENT", "arguments 必须为对象。"))
    meta_conv = _extract_meta_conversation_id(meta)
    try:
        if name == "turnout_list":
            res = list_summary()
            res["stale_process"] = _is_server_code_stale()
            return _ok_result(_compact_list_text(res), res)

        if name == "turnout_run":
            cwd = _require_non_empty_str(params, "cwd")
            prompt = _require_non_empty_str(params, "prompt")
            mode = str(params.get("mode", "ro"))
            raw_use_worktree = params.get("use_worktree")
            if raw_use_worktree is None:
                use_worktree = mode == "rw"
            else:
                use_worktree = _parse_bool(
                    raw_use_worktree,
                    "use_worktree",
                    allow_strings=False,
                )
            wait_sec = _parse_int(
                params.get("wait_sec"),
                "wait_sec",
                default=10,
                minimum=0,
                maximum=300,
            )
            session_id = _validate_session_id(params)
            files = params.get("files")
            if files is not None:
                if not isinstance(files, list) or any(not isinstance(f, str) for f in files):
                    raise TurnoutError("INVALID_ARGUMENT", "files 必须为字符串数组。")
            task_type = params.get("task_type")
            if task_type is not None and task_type not in ("edit", "explore", "review", "test"):
                raise TurnoutError(
                    "INVALID_ARGUMENT", "task_type 必须为 edit/explore/review/test 之一。"
                )
            if task_type == "review" and mode != "ro":
                raise TurnoutError(
                    "INVALID_ARGUMENT",
                    "task_type='review' 仅允许只读模式 (mode='ro')，禁止写权限",
                )
            res = start_job(
                cwd=cwd,
                prompt=prompt,
                backend=str(params.get("backend", "auto")),
                tier=str(params.get("tier", "cheap")),
                mode=mode,
                use_worktree=use_worktree,
                session_id=session_id,
                conversation_id=params.get("conversation_id") or meta_conv,
                timeout_sec=None,
                wait_sec=int(wait_sec),
                task_type=task_type,
                files=files,
                context=params.get("context"),
                verify=params.get("verify"),
            )
            return _ok_result(_compact_job_text(res), res)

        if name == "turnout_status":
            job_id = params.get("job_id")
            job_ids = params.get("job_ids")
            wait_sec = int(
                _parse_int(params.get("wait_sec"), "wait_sec", default=0, minimum=0, maximum=300)
            )
            tail_chars = int(
                _parse_int(params.get("tail_chars"), "tail_chars", default=4000, minimum=100, maximum=8000)
            )
            if isinstance(job_ids, list) and job_ids:
                if wait_sec > 0:
                    res = await_jobs(
                        [str(jid) for jid in job_ids],
                        any_mode=False,
                        timeout_sec=wait_sec,
                        tail_chars=tail_chars,
                    )
                    return _ok_result("\n---\n".join(_compact_job_text(j) for j in res["jobs"]), res)
                items = [get_job_status(str(jid), tail_chars=tail_chars) for jid in job_ids]
                res = {
                    "jobs": items,
                    "all_done": all(item.get("status") != "running" for item in items),
                    "any_done": any(item.get("status") != "running" for item in items),
                    "timed_out": False,
                }
                return _ok_result("\n---\n".join(_compact_job_text(j) for j in items), res)
            if job_id:
                if wait_sec > 0:
                    aw = await_jobs(
                        [str(job_id)],
                        any_mode=False,
                        timeout_sec=wait_sec,
                        tail_chars=tail_chars,
                    )
                    res = aw["jobs"][0]
                    return _ok_result(_compact_job_text(res), res)
                res = get_job_status(str(job_id), tail_chars=tail_chars)
                return _ok_result(_compact_job_text(res), res)
            if not job_id:
                state = _ui_state(
                    active_conversation_id=params.get("conversation_id") or meta_conv,
                    host_conversation_id=meta_conv,
                )
                sel = state.get("selected")
                text = _compact_job_text(sel) if sel else "No jobs yet."
                return _ok_result(text, state)

        if name == "turnout_ui_state":
            state = _ui_state(
                params.get("job_id"),
                active_conversation_id=params.get("conversation_id"),
                host_conversation_id=meta_conv,
            )
            return _ok_result("ok", state)

        if name == "turnout_ui_tail":
            offset = _parse_int(params.get("offset"), "offset", default=0, minimum=0)
            limit_bytes = _parse_int(
                params.get("limit_bytes"),
                "limit_bytes",
                default=65536,
                minimum=1,
                maximum=1048576,
            )
            res = tail_log_chunk(
                job_id=str(params.get("job_id", "")),
                offset=int(offset),
                limit_bytes=int(limit_bytes),
            )
            return _ok_result("ok", res)

        if name == "turnout_ui_diff":
            res = diff_job(str(params.get("job_id", "")))
            return _ok_result("ok", res)

        if name == "turnout_ui_stop":
            res = stop_job(str(params.get("job_id", "")))
            return _ok_result("stopped", res)

        if name == "turnout_ui_apply":
            force = _parse_bool(
                params.get("force"), "force", default=False, allow_strings=True
            )
            res = apply_job(str(params.get("job_id", "")), force=force)
            return _ok_result("applied", res)

        if name == "turnout_ui_undo":
            force = _parse_bool(
                params.get("force"), "force", default=False, allow_strings=True
            )
            res = undo_job(str(params.get("job_id", "")), force=force)
            return _ok_result("reverted", res)

        if name == "turnout_ui_discard":
            res = discard_job(str(params.get("job_id", "")))
            return _ok_result("discarded", res)

        if name == "turnout_ui_set_modes":
            res = set_modes(
                dispatch_mode=params.get("dispatch_mode"),
                view_mode=params.get("view_mode"),
                apply_policy=params.get("apply_policy"),
            )
            return _ok_result("ok", res)

        if name == "turnout_ui_models":
            raw_backend = params.get("backend")
            backend = str(raw_backend).strip() if raw_backend else None
            res = list_backend_models(backend or None)
            res["secrets"] = secret_status()
            res["secret_slots"] = list_secret_slots()
            return _ok_result("ok", res)

        if name == "turnout_ui_save_settings":
            secret_action = params.get("secret_action")
            if secret_action is not None and secret_action != "":
                if not isinstance(secret_action, str) or secret_action not in (
                    "add",
                    "update",
                    "activate",
                    "delete",
                ):
                    raise TurnoutError("INVALID_ARGUMENT", f"secret_action 非法：{secret_action}")
            secret_backend = params.get("secret_backend") or params.get("backend")
            from server.secret_vault import secrets_env_path, secrets_vault_path

            rollback_paths = {
                "config": config_path(),
                "vault": secrets_vault_path(),
                "env": secrets_env_path(),
            }
            snapshot = _file_snapshot(rollback_paths)
            secret_result = None
            try:
                res = save_backend_settings(
                    backend=params.get("backend"),
                    enabled=params.get("enabled"),
                    default_backend=params.get("default_backend"),
                    cheap_model=params.get("cheap_model"),
                    strong_model=params.get("strong_model"),
                    default_model=params.get("default_model"),
                    mode_options=params.get("mode_options"),
                    routing=params.get("routing"),
                    limits=params.get("limits"),
                )
                if secret_action == "add":
                    secret_result = add_secret_slot(
                        str(params.get("secret_key") or ""),
                        str(params.get("secret_value") or ""),
                        backend=str(secret_backend) if secret_backend else None,
                        label=str(params.get("secret_label") or ""),
                    )
                elif secret_action == "update":
                    secret_result = update_secret_slot(
                        str(params.get("secret_id") or ""),
                        value=str(params["secret_value"]) if params.get("secret_value") is not None else None,
                        label=str(params["secret_label"]) if params.get("secret_label") is not None else None,
                    )
                elif secret_action == "activate":
                    secret_result = activate_secret_slot(str(params.get("secret_id") or ""))
                elif secret_action == "delete":
                    secret_result = delete_secret_slot(str(params.get("secret_id") or ""))
                elif params.get("clear_secret_key"):
                    secret_result = clear_secret(
                        str(params["clear_secret_key"]),
                        backend=str(secret_backend) if secret_backend else None,
                    )
                elif params.get("secret_key") and params.get("secret_value") is not None:
                    secret_result = set_secret(
                        str(params["secret_key"]),
                        str(params["secret_value"]),
                        backend=str(secret_backend) if secret_backend else None,
                    )
            except Exception:
                _restore_file_snapshot(rollback_paths, snapshot)
                raise
            if secret_result is not None:
                res["secret_update"] = secret_result
                res["secrets"] = secret_status()
                res["secret_slots"] = list_secret_slots()
            return _ok_result("saved", res)

        raise TurnoutError("INVALID_ARGUMENT", f"未知工具：{name}")
    except TurnoutError as exc:
        return _err_result(exc)
    except Exception as exc:
        return _err_result(
            TurnoutError("INTERNAL_ERROR", f"内部错误：{type(exc).__name__}（详情已脱敏）")
        )


def _read_panel_html() -> str:
    html_path = plugin_root() / "ui" / "panel.html"
    if not html_path.exists():
        raise TurnoutError("INTERNAL_ERROR", f"未找到 UI 资源：{html_path}")
    return html_path.read_text(encoding="utf-8")


def _jsonrpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _safe_handle_request(req: Any) -> dict[str, Any] | None:
    try:
        return handle_request(req)
    except Exception:
        req_id = req.get("id") if isinstance(req, dict) else None
        return _jsonrpc_error(req_id, -32603, _INTERNAL_ERROR_MESSAGE)


def handle_request(req: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(req, dict):
        return _jsonrpc_error(None, -32600, "Invalid Request")
    method = req.get("method")
    req_id = req.get("id")

    if method == "notifications/initialized" or req_id is None:
        return None

    raw_params = req.get("params")
    if raw_params is None:
        params: dict[str, Any] = {}
    elif isinstance(raw_params, dict):
        params = raw_params
    else:
        return _jsonrpc_error(req_id, -32602, "Invalid params")

    if not isinstance(method, str) or not method:
        return _jsonrpc_error(req_id, -32600, "Invalid Request")

    if method == "initialize":
        if "protocolVersion" in params:
            requested = params.get("protocolVersion")
            if not isinstance(requested, str):
                return _jsonrpc_error(
                    req_id, -32602, "Invalid params: protocolVersion must be a string"
                )
            proto = (
                requested
                if requested in SUPPORTED_PROTOCOL_VERSIONS
                else LATEST_PROTOCOL_VERSION
            )
        else:
            proto = LATEST_PROTOCOL_VERSION
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": proto,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {"listChanged": False},
                },
                "serverInfo": {"name": "agy-turnout", "version": __version__},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}

    if method == "tools/call":
        tname = params.get("name")
        if not isinstance(tname, str) or not tname.strip():
            return _jsonrpc_error(req_id, -32602, "Invalid params: name must be a string")
        targs = params.get("arguments")
        if targs is None:
            targs = {}
        elif not isinstance(targs, dict):
            return _jsonrpc_error(
                req_id, -32602, "Invalid params: arguments must be an object"
            )
        meta = (
            params.get("_meta")
            if isinstance(params.get("_meta"), dict)
            else (req.get("_meta") if isinstance(req.get("_meta"), dict) else None)
        )
        result = handle_tool_call(tname, targs, meta=meta)
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    if method == "resources/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "resources": [
                    {
                        "uri": APP_URI,
                        "name": "agy-turnout monitor panel",
                        "mimeType": APP_MIME,
                        "_meta": {"ui": {"prefersBorder": False}},
                    }
                ]
            },
        }

    if method == "resources/read":
        uri = params.get("uri")
        if uri != APP_URI:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32002, "message": f"Resource not found: {uri}"},
            }
        try:
            html = _read_panel_html()
        except TurnoutError as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32603,
                    "message": _sanitize_error_message(
                        exc.message, fallback=_INTERNAL_ERROR_MESSAGE
                    ),
                },
            }
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "contents": [
                    {
                        "uri": APP_URI,
                        "mimeType": APP_MIME,
                        "text": html,
                    }
                ]
            },
        }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


_ASYNC_TOOL_NAMES = frozenset({"turnout_run", "turnout_ui_models"})


def _process_tools_call(msg: dict[str, Any]) -> None:
    resp = _safe_handle_request(msg)
    if resp is not None:
        _write_json_line(resp)


def serve_stdio() -> int:
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=16, thread_name_prefix="turnout-mcp")
    try:
        for line in sys.stdin:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                msg = json.loads(stripped)
            except json.JSONDecodeError as exc:
                resp = _jsonrpc_error(None, -32700, f"Parse error: {exc}")
                _write_json_line(resp)
                continue
            if not isinstance(msg, dict):
                _write_json_line(_jsonrpc_error(None, -32600, "Invalid Request"))
                continue
            if msg.get("method") == "tools/call" and msg.get("id") is not None:
                params = msg.get("params")
                tname = str(params.get("name", "")) if isinstance(params, dict) else ""
                async_call = tname in _ASYNC_TOOL_NAMES
                if not async_call and tname == "turnout_status" and isinstance(params, dict):
                    targs = params.get("arguments")
                    if isinstance(targs, dict):
                        try:
                            async_call = int(targs.get("wait_sec") or 0) > 0
                        except (TypeError, ValueError):
                            async_call = False
                if async_call:
                    executor.submit(_process_tools_call, msg)
                    continue
            result_resp = _safe_handle_request(msg)
            if result_resp is not None:
                _write_json_line(result_resp)
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
    return 0


_LIFECYCLE_LOG_MAX_BYTES = 512 * 1024
_LIFECYCLE_HOOKS_INSTALLED = False


def _append_lifecycle_log(event: str, detail: str = "") -> None:
    """Append one lightweight lifecycle line; silently ignore any failure (no secrets/env)."""
    try:
        lpath = logs_dir() / "mcp_lifecycle.log"
        lpath.parent.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())
        line = f"{ts} pid={os.getpid()} event={event}"
        if detail:
            cleaned = _sanitize_error_message(detail, fallback="")[:300]
            if cleaned:
                line += f" detail={cleaned}"
        line += "\n"
        with lpath.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(line)
        try:
            if lpath.stat().st_size > _LIFECYCLE_LOG_MAX_BYTES:
                raw = lpath.read_bytes()
                lpath.write_bytes(raw[-_LIFECYCLE_LOG_MAX_BYTES:])
        except OSError:
            pass
    except Exception:
        pass


def _install_lifecycle_hooks() -> None:
    global _LIFECYCLE_HOOKS_INSTALLED
    if _LIFECYCLE_HOOKS_INSTALLED:
        return
    _LIFECYCLE_HOOKS_INSTALLED = True
    atexit.register(lambda: _append_lifecycle_log("atexit"))
    previous_hook = sys.excepthook

    def _excepthook(exc_type: Any, exc_value: Any, exc_tb: Any) -> None:
        try:
            _append_lifecycle_log(
                "uncaught_exception",
                f"{getattr(exc_type, '__name__', str(exc_type))}: {exc_value}",
            )
        except Exception:
            pass
        previous_hook(exc_type, exc_value, exc_tb)

    sys.excepthook = _excepthook


def main() -> int:
    # Ensure UTF-8 stdio on Windows
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    _install_lifecycle_hooks()
    _append_lifecycle_log("start")
    jobs.enable_monitor_reattach(True)
    try:
        reattached = jobs.reattach_live_jobs()
    except Exception as exc:
        _append_lifecycle_log("reattach_error", str(exc))
        reattached = []
    if reattached:
        _append_lifecycle_log("reattach", f"count={len(reattached)} jobs={','.join(reattached)}")

    def _run_startup_cleanup() -> None:
        try:
            stats = jobs.cleanup_expired()
            if any(stats.values()):
                summary = " ".join(f"{k}={v}" for k, v in stats.items() if v)
                _append_lifecycle_log("cleanup", summary)
        except Exception as exc:
            _append_lifecycle_log("cleanup_error", str(exc))

    threading.Thread(
        target=_run_startup_cleanup,
        name="turnout-startup-cleanup",
        daemon=True,
    ).start()
    try:
        rc = serve_stdio()
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
        _append_lifecycle_log("exit", f"code={code}")
        raise
    except BaseException as exc:
        _append_lifecycle_log("crash", f"{type(exc).__name__}: {exc}")
        raise
    _append_lifecycle_log("exit", f"code={rc}")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
