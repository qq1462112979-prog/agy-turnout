"""Zero-dependency MCP stdio JSON-RPC 2.0 server with SEP-1865 MCP Apps support.

Exposes:
- Exactly 3 LLM-visible tools: turnout_list, turnout_run, turnout_status
- 8 App-only tools (`_meta.ui.visibility: ["app"]`): turnout_ui_*
- 1 UI resource: ui://agy-turnout/panel.html (MIME: text/html;profile=mcp-app)
"""

from __future__ import annotations

import concurrent.futures
import json
import sys
import threading
import time
from pathlib import Path
from typing import Any

# Support running directly via `python server/turnout_mcp.py`
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from server import __version__  # noqa: E402
from server.adapters import get_adapter_ui_schemas, get_secret_specs
from server.config import (  # noqa: E402
    TurnoutError,
    activate_secret_slot,
    add_secret_slot,
    clear_secret,
    delete_secret_slot,
    list_backend_models,
    list_secret_slots,
    list_summary,
    plugin_root,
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

APP_URI = "ui://agy-turnout/panel.html"
APP_MIME = "text/html;profile=mcp-app"
SUPPORTED_PROTOCOL_VERSION = "2024-11-05"

APP_ONLY_META = {"ui": {"visibility": ["app"]}}
MONITOR_TOOL_META = {
    "ui": {"resourceUri": APP_URI},
    "com.google.antigravity/ui": {
        "entrypoints": [{"type": "aux_pane", "title": "Turnout", "hideFloatingComposer": True}]
    },
}

TOOLS: list[dict[str, Any]] = [
    # --- 3 LLM-visible tools (keep descriptions compact for token budget <= 430) ---
    {
        "name": "turnout_list",
        "description": "List modes and enabled backends.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "turnout_run",
        "description": "Delegate scoped task to external CLI (ro default; rw=worktree).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "cwd": {"type": "string"},
                "prompt": {"type": "string"},
                "backend": {"type": "string", "default": "auto"},
                "tier": {"type": "string", "enum": ["cheap", "strong"], "default": "cheap"},
                "mode": {"type": "string", "enum": ["ro", "rw"], "default": "ro"},
                "use_worktree": {"type": "boolean", "default": True},
                "session_id": {"type": ["string", "null"]},
                "conversation_id": {"type": ["string", "null"]},
                "timeout_sec": {"type": "integer", "minimum": 10, "maximum": 1800, "default": 300},
                "wait_sec": {"type": "integer", "minimum": 0, "maximum": 300, "default": 10},
                "task_type": {"type": "string", "enum": ["edit", "explore", "review", "test"]},
                "files": {"type": "array", "items": {"type": "string"}},
                "context": {"type": "string"},
                "verify": {"type": "string"},
            },
            "required": ["cwd", "prompt"],
            "additionalProperties": False,
        },
        "_meta": {"ui": {"resourceUri": APP_URI}},
    },
    {
        "name": "turnout_status",
        "description": "Get job status/summary (empty opens panel).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string"},
                "job_ids": {"type": "array", "items": {"type": "string"}},
                "wait_sec": {"type": "integer", "minimum": 0, "maximum": 300, "default": 0},
                "tail_chars": {"type": "integer", "minimum": 100, "maximum": 4000, "default": 1500},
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
                "offset": {"type": "integer", "default": 0},
                "limit_bytes": {"type": "integer", "default": 65536},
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
        "description": "Update dispatch_mode, delegation_level, and/or view_mode in config.json.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dispatch_mode": {"type": "string", "enum": ["auto", "manual"]},
                "delegation_level": {"type": "string", "enum": ["conservative", "balanced", "aggressive", "max"]},
                "view_mode": {"type": "string", "enum": ["minimal", "monitor"]},
                "apply_policy": {"type": "string", "enum": ["review", "auto_apply"]},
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
    level = summary.get("delegation_level", "balanced")
    default_backend = summary.get("default_backend", "auto")
    apply_policy = summary.get("apply_policy", "review")
    lines = [
        f"modes: dispatch={summary['dispatch_mode']} delegation={level} apply={apply_policy} view={summary['view_mode']} default={default_backend}",
        f"ready: {', '.join(ready) if ready else 'none'}",
    ]
    routing = summary.get("routing") if isinstance(summary.get("routing"), dict) else {}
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
    if active_routes:
        lines.append(f"routing: {' '.join(f'{k}={v}' for k, v in active_routes)}")
    if summary.get("delegation_policy"):
        lines.append(f"policy: {summary['delegation_policy']}")
    if off:
        lines.append(f"unavailable_or_disabled: {', '.join(off)}")
    if summary.get("setup_hint"):
        lines.append(f"hint: {summary['setup_hint']}")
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
    usage = result.get("usage")
    if isinstance(usage, dict):
        usage_line = (
            f"usage: in={usage.get('input_tokens', 0)} out={usage.get('output_tokens', 0)} "
            f"reason={usage.get('reasoning_tokens', 0)} cost={usage.get('cost', 0)}"
        )
        if usage.get("output_tps") is not None:
            usage_line += f" tps={usage['output_tps']}"
        parts.append(usage_line)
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


def _err_result(err: TurnoutError) -> dict[str, Any]:
    payload = err.to_dict()
    return {
        "content": [{"type": "text", "text": f"{err.code}: {err.message}"}],
        "structuredContent": {"error": payload},
        "isError": True,
    }


def _parse_bool(value: Any, field: str, default: bool | None = None) -> bool:
    if value is None:
        if default is None:
            raise TurnoutError("INVALID_ARGUMENT", f"{field} 必须为布尔值。")
        return default
    if isinstance(value, bool):
        return value
    raise TurnoutError("INVALID_ARGUMENT", f"{field} 必须为布尔值。")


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


def _extract_meta_conversation_id(meta: Any) -> str | None:
    if isinstance(meta, dict):
        for key in ("conversationId", "conversation_id", "threadId", "thread_id"):
            val = meta.get(key)
            if isinstance(val, str):
                stripped = val.strip()
                if stripped:
                    return stripped[:128]
    return None


def _ui_state(job_id: str | None = None, active_conversation_id: str | None = None) -> dict[str, Any]:
    summary = list_summary()
    jobs = list_jobs(limit=150)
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
            }
        else:
            entry["count"] += 1
            if created >= float(entry.get("last_at") or 0.0):
                entry["last_at"] = created
                entry["repo_root"] = repo or entry.get("repo_root", "")
    conversations = sorted(
        conv_map.values(), key=lambda x: float(x.get("last_at") or 0.0), reverse=True
    )
    selected = None
    if job_id:
        selected = get_job_status(job_id, tail_chars=12000, include_details=True)
    elif jobs:
        preferred = (
            next((j for j in jobs if j.get("conversation_id") == active_conversation_id), jobs[0])
            if active_conversation_id
            else jobs[0]
        )
        selected = get_job_status(preferred["job_id"], tail_chars=12000, include_details=True)
    return {
        "server_now": time.time(),
        "dispatch_mode": summary["dispatch_mode"],
        "delegation_level": summary.get("delegation_level", "balanced"),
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
                "idle_timeout_sec": 90,
                "default_timeout_sec": 300,
                "max_steps": 0,
                "headless_preamble": True,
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
        "active_conversation_id": active_conversation_id,
        "conversations": conversations,
    }


def handle_tool_call(
    name: str, args: dict[str, Any] | None, meta: dict[str, Any] | None = None
) -> dict[str, Any]:
    params = args or {}
    meta_conv = _extract_meta_conversation_id(meta)
    try:
        if name == "turnout_list":
            res = list_summary()
            return _ok_result(_compact_list_text(res), res)

        if name == "turnout_run":
            use_worktree = _parse_bool(params.get("use_worktree"), "use_worktree", default=True)
            timeout_sec = _parse_int(
                params.get("timeout_sec"),
                "timeout_sec",
                minimum=10,
                maximum=1800,
            )
            wait_sec = _parse_int(
                params.get("wait_sec"),
                "wait_sec",
                default=10,
                minimum=0,
                maximum=300,
            )
            res = start_job(
                cwd=str(params.get("cwd", "")),
                prompt=str(params.get("prompt", "")),
                backend=str(params.get("backend", "auto")),
                tier=str(params.get("tier", "cheap")),
                mode=str(params.get("mode", "ro")),
                use_worktree=use_worktree,
                session_id=params.get("session_id"),
                conversation_id=params.get("conversation_id") or meta_conv,
                timeout_sec=timeout_sec,
                wait_sec=int(wait_sec),
                task_type=params.get("task_type"),
                files=params.get("files"),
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
                _parse_int(params.get("tail_chars"), "tail_chars", default=1500, minimum=100, maximum=4000)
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
                state = _ui_state(active_conversation_id=params.get("conversation_id") or meta_conv)
                sel = state.get("selected")
                text = _compact_job_text(sel) if sel else "No jobs yet."
                return _ok_result(text, state)

        if name == "turnout_ui_state":
            state = _ui_state(
                params.get("job_id"),
                active_conversation_id=params.get("conversation_id") or meta_conv,
            )
            return _ok_result("ok", state)

        if name == "turnout_ui_tail":
            res = tail_log_chunk(
                job_id=str(params.get("job_id", "")),
                offset=int(params.get("offset", 0)),
                limit_bytes=int(params.get("limit_bytes", 65536)),
            )
            return _ok_result("ok", res)

        if name == "turnout_ui_diff":
            res = diff_job(str(params.get("job_id", "")))
            return _ok_result("ok", res)

        if name == "turnout_ui_stop":
            res = stop_job(str(params.get("job_id", "")))
            return _ok_result("stopped", res)

        if name == "turnout_ui_apply":
            res = apply_job(str(params.get("job_id", "")), force=bool(params.get("force", False)))
            return _ok_result("applied", res)

        if name == "turnout_ui_undo":
            res = undo_job(str(params.get("job_id", "")), force=bool(params.get("force", False)))
            return _ok_result("reverted", res)

        if name == "turnout_ui_discard":
            res = discard_job(str(params.get("job_id", "")))
            return _ok_result("discarded", res)

        if name == "turnout_ui_set_modes":
            res = set_modes(
                dispatch_mode=params.get("dispatch_mode"),
                view_mode=params.get("view_mode"),
                delegation_level=params.get("delegation_level"),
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
            secret_result = None
            secret_action = params.get("secret_action")
            if secret_action is not None and secret_action != "":
                if secret_action not in ("add", "update", "activate", "delete"):
                    raise TurnoutError("INVALID_ARGUMENT", f"secret_action 非法：{secret_action}")
            secret_backend = params.get("secret_backend") or params.get("backend")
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
            if secret_result is not None:
                res["secret_update"] = secret_result
            return _ok_result("saved", res)

        raise TurnoutError("INVALID_ARGUMENT", f"未知工具：{name}")
    except TurnoutError as exc:
        return _err_result(exc)
    except Exception as exc:
        return _err_result(TurnoutError("INTERNAL_ERROR", f"内部异常：{exc}"))


def _read_panel_html() -> str:
    html_path = plugin_root() / "ui" / "panel.html"
    if not html_path.exists():
        raise TurnoutError("INTERNAL_ERROR", f"未找到 UI 资源：{html_path}")
    return html_path.read_text(encoding="utf-8")


def handle_request(req: dict[str, Any]) -> dict[str, Any] | None:
    method = req.get("method")
    req_id = req.get("id")
    params = req.get("params") or {}

    if method == "notifications/initialized" or req_id is None:
        return None

    if method == "initialize":
        proto = params.get("protocolVersion") or SUPPORTED_PROTOCOL_VERSION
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
        tname = str(params.get("name", ""))
        targs = params.get("arguments")
        meta = (
            params.get("_meta")
            if isinstance(params.get("_meta"), dict)
            else (req.get("_meta") if isinstance(req.get("_meta"), dict) else None)
        )
        result = handle_tool_call(tname, targs if isinstance(targs, dict) else {}, meta=meta)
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
                "error": {"code": -32603, "message": exc.message},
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
    req_id = msg.get("id")
    try:
        resp = handle_request(msg)
    except Exception as exc:
        resp = {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32603, "message": f"Internal error: {exc}"},
        }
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
                resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                _write_json_line(resp)
                continue
            if not isinstance(msg, dict):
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
            resp = handle_request(msg)
            if resp is not None:
                _write_json_line(resp)
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
    return 0


def main() -> int:
    # Ensure UTF-8 stdio on Windows
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    return serve_stdio()


if __name__ == "__main__":
    raise SystemExit(main())
