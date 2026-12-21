"""Antigravity lifecycle hooks: PreInvocation state injection and PreToolUse gating."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from server.config import (
    DELEGATION_LEVEL_POLICIES,
    atomic_write_json,
    get_data_dir,
    load_config,
    normalize_routing,
    resolve_executable,
)

MANUAL_OVERRIDE_KEYWORDS = ("turnout", "子代理", "opencode", "dsh", "委派", "外包", "subagent", "delegate")
_STATE_FILENAME = ".turnout_hook_state.json"
_MAX_STATE_ENTRIES = 200


def _build_state_fingerprint(cfg: dict[str, Any]) -> tuple[str, str]:
    dispatch_mode = str(cfg.get("dispatch_mode") or "auto")
    delegation_level = str(cfg.get("delegation_level") or "balanced")
    apply_policy = str(cfg.get("apply_policy") or "review")
    default_backend = str(cfg.get("default_backend") or "auto")
    routing = normalize_routing(cfg.get("routing"))

    ready_backends: list[str] = []
    backends = cfg.get("backends")
    if isinstance(backends, dict):
        for name in sorted(backends):
            bcfg = backends.get(name)
            if not isinstance(bcfg, dict) or not bcfg.get("enabled"):
                continue
            resolved, err = resolve_executable(str(bcfg.get("command", "")))
            if resolved and not err:
                ready_backends.append(str(name))

    fp = json.dumps(
        {
            "dispatch_mode": dispatch_mode,
            "delegation_level": delegation_level,
            "apply_policy": apply_policy,
            "default_backend": default_backend,
            "routing": routing,
            "ready": ready_backends,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )

    if dispatch_mode == "manual":
        system_msg = (
            f"[Turnout State] dispatch=manual apply={apply_policy}. "
            "Do NOT auto-delegate to Turnout; handle tasks in main session or native subagents "
            "unless the user explicitly requests Turnout."
        )
    else:
        ready_str = ",".join(ready_backends) if ready_backends else "none"
        route_parts: list[str] = []
        for slot in ("cheap", "strong", "ro"):
            entry = routing.get(slot) or {}
            backend = str(entry.get("backend") or "").strip()
            if backend:
                route_parts.append(f"{slot}={backend}")
        routing_str = ",".join(route_parts) if route_parts else "none"
        policy = DELEGATION_LEVEL_POLICIES.get(delegation_level, "").strip()
        if policy and not policy.endswith("."):
            policy = f"{policy}."
        policy_sep = f" {policy}" if policy else ""
        system_msg = (
            f"[Turnout State] dispatch=auto delegation={delegation_level} apply={apply_policy} "
            f"ready={ready_str} routing={routing_str}.{policy_sep} "
            "Prefer structured task_type/files on turnout_run; for parallel batches pass wait_sec=0 "
            "then run_command 'turnoutctl await <ids>' (WaitMsBeforeAsync=500) to wake automatically."
        )
    return fp, system_msg


def _state_file_path(payload: dict[str, Any], data_dir: Path | None) -> Path:
    artifact = payload.get("artifactDirectoryPath")
    if isinstance(artifact, str) and artifact.strip():
        return Path(artifact) / "scratch" / _STATE_FILENAME
    return (data_dir or get_data_dir()) / _STATE_FILENAME


def _load_state(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def handle_pre_invocation(payload: dict[str, Any], data_dir: Path | None = None) -> dict[str, Any]:
    cfg, _, _ = load_config(data_dir)
    fp, system_msg = _build_state_fingerprint(cfg)
    state_path = _state_file_path(payload, data_dir)
    conv_id = str(payload.get("conversationId") or "default")

    state = _load_state(state_path)
    if state.get(conv_id) == fp:
        return {}

    state.pop(conv_id, None)
    state[conv_id] = fp
    while len(state) > _MAX_STATE_ENTRIES:
        del state[next(iter(state))]
    try:
        atomic_write_json(state_path, state)
    except OSError:
        pass

    return {"injectSteps": [{"systemMessage": {"systemMessage": system_msg}}]}


def _extract_turnout_run_call(tool_call: Any) -> tuple[bool, bool, dict[str, Any]]:
    if not isinstance(tool_call, dict):
        return False, False, {}
    tname = str(tool_call.get("name") or "")
    raw_args = tool_call.get("args")
    targs: dict[str, Any] = raw_args if isinstance(raw_args, dict) else {}

    if tname == "turnout_run" or tname.endswith("__turnout_run") or tname.endswith(":turnout_run"):
        return True, False, targs

    if tname == "call_mcp_tool" and str(targs.get("ToolName") or "") == "turnout_run":
        raw_inner = targs.get("Arguments")
        inner: dict[str, Any] = raw_inner if isinstance(raw_inner, dict) else {}
        return True, True, inner

    return False, False, {}


def handle_pre_tool_use(payload: dict[str, Any], data_dir: Path | None = None) -> dict[str, Any]:
    is_run, is_wrapped, run_args = _extract_turnout_run_call(payload.get("toolCall"))
    if not is_run:
        return {"decision": "allow"}

    cfg, _, _ = load_config(data_dir)

    overwrite: dict[str, Any] | None = None
    conv_id = str(payload.get("conversationId") or "").strip()
    if conv_id and not run_args.get("conversation_id"):
        if is_wrapped:
            new_inner = dict(run_args)
            new_inner["conversation_id"] = conv_id
            overwrite = {"Arguments": new_inner}
        else:
            overwrite = {"conversation_id": conv_id}

    if cfg.get("dispatch_mode") == "manual":
        last_input = str(payload.get("lastUserInput") or "").lower()
        if not any(kw in last_input for kw in MANUAL_OVERRIDE_KEYWORDS):
            res: dict[str, Any] = {
                "decision": "ask",
                "reason": "Turnout 当前处于手动模式（dispatch=manual），请确认是否允许派发外部子代理任务。",
            }
            if overwrite:
                res["overwrite"] = overwrite
            return res

    res = {"decision": "allow"}
    if overwrite:
        res["overwrite"] = overwrite
    return res


def _reconfigure_stdio() -> None:
    for stream, kwargs in (
        (sys.stdin, {"encoding": "utf-8", "errors": "replace"}),
        (sys.stdout, {"encoding": "utf-8", "errors": "replace"}),
    ):
        try:
            stream.reconfigure(**kwargs)  # type: ignore[union-attr]
        except (AttributeError, ValueError, OSError):
            pass


def main(argv: list[str] | None = None) -> int:
    _reconfigure_stdio()
    args = sys.argv[1:] if argv is None else argv
    event = args[0] if args else ""

    fallback: dict[str, Any] = {"decision": "allow"} if event == "pre-tool-use" else {}
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {}
        if event == "pre-invocation":
            result = handle_pre_invocation(payload)
        elif event == "pre-tool-use":
            result = handle_pre_tool_use(payload)
        else:
            result = fallback
    except Exception:
        result = fallback

    try:
        sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
