"""Pluggable backend CLI adapter registry & dispatcher.

Core services (`config.py`, `jobs.py`, `turnout_mcp.py`, `ctl.py`) interact only
with this registry API. To add a new agent (e.g. Codex, Claude Code, Aider):
1. Create `server/adapters/<agent>.py` subclassing `BackendAdapter`.
2. Register an instance via `register_adapter(...)` below.
Zero changes are required in job orchestration, MCP routing, or the settings UI.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from server.adapters.base import (
    BackendAdapter,
    CommandPlan,
    OptionChoice,
    OptionSpec,
    ParsedOutput,
    SecretSpec,
    StreamSignal,
    _parse_plain_log_events,
)
from server import config as _config
from server.config import TurnoutError, resolve_executable, resolve_executable_argv

_DANGEROUS_RO_FLAGS = frozenset(
    {
        "--auto",
        "--yes",
        "-y",
        "--yolo",
        "--dangerously-skip-permissions",
        "--permission-mode",
        "--approval-policy",
        "--agent",
        "--patch",
        "--add-dir",
    }
)
_REGISTRY: dict[str, BackendAdapter] = {}


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def register_adapter(adapter: BackendAdapter) -> BackendAdapter:
    """Register (or replace) a backend adapter by its normalized adapter_type."""
    key = str(adapter.adapter_type).strip().lower()
    if not key:
        raise ValueError("adapter_type 不能为空")
    _REGISTRY[key] = adapter
    return adapter


def unregister_adapter(adapter_type: str) -> None:
    """Remove an adapter from the registry (primarily for tests)."""
    _REGISTRY.pop(str(adapter_type).strip().lower(), None)


def get_adapter(adapter_type: str) -> BackendAdapter | None:
    return _REGISTRY.get(str(adapter_type).strip().lower())


def list_adapters() -> list[BackendAdapter]:
    return list(_REGISTRY.values())


def registered_adapter_types() -> list[str]:
    return list(_REGISTRY.keys())


def get_allowed_secret_keys() -> frozenset[str]:
    keys: set[str] = set()
    for adapter in _REGISTRY.values():
        for spec in adapter.secret_keys:
            keys.add(spec.key)
    return frozenset(keys)


def get_secret_specs() -> list[dict[str, Any]]:
    seen: set[str] = set()
    specs: list[dict[str, Any]] = []
    for key, adapter in _REGISTRY.items():
        for spec in adapter.secret_keys:
            if spec.key not in seen:
                seen.add(spec.key)
                item = spec.to_dict()
                item["backend"] = key
                specs.append(item)
    return specs


def infer_backend_for_secret_key(env_key: str) -> str:
    """Return the owning adapter_type for a declared secret env_key, or '*' if generic."""
    clean = str(env_key or "").strip().upper()
    if not clean:
        return "*"
    for key, adapter in _REGISTRY.items():
        for spec in adapter.secret_keys:
            if spec.key.upper() == clean:
                return key
    return "*"


def get_allowed_mode_options(adapter_type: str | None = None) -> set[str]:
    if adapter_type:
        adapter = get_adapter(adapter_type)
        if adapter is None:
            return set()
        return adapter.allowed_option_keys()
    opts: set[str] = set()
    for adapter in _REGISTRY.values():
        opts.update(adapter.allowed_option_keys())
    return opts


def get_adapter_ui_schemas() -> dict[str, dict[str, Any]]:
    return {key: adapter.ui_schema() for key, adapter in _REGISTRY.items()}


def get_default_backends_config() -> dict[str, dict[str, Any]]:
    return {key: adapter.default_config() for key, adapter in _REGISTRY.items()}


def _resolve_cmd_argv(cmd: str) -> tuple[list[str] | None, str | None]:
    """Resolve a backend command to an argv prefix, honoring patched legacy resolver."""
    if resolve_executable is not _config.resolve_executable:
        exe, reason = resolve_executable(cmd)
        if not exe:
            return None, reason
        return [exe], None
    return resolve_executable_argv(cmd)


def _norm_route_entry(raw: Any, slot: str) -> dict[str, str]:
    """Normalize one routing slot to a ``{backend, model}`` pair.

    Accepts the legacy string form (``"dsh"`` / ``"auto"`` / ``"follow_cheap"``)
    and the structured dict form (``{"backend": "...", "model": "..."}``).
    A missing/empty ``ro`` slot defaults to ``follow_cheap``.
    """
    if isinstance(raw, dict):
        backend = str(raw.get("backend", "") or "").strip()
        model = str(raw.get("model", "") or "").strip()
        if not backend:
            backend = "auto"
        return {"backend": backend, "model": model}
    value = "" if raw is None else str(raw).strip()
    if not value:
        if slot == "ro":
            return {"backend": "follow_cheap", "model": ""}
        return {"backend": "auto", "model": ""}
    if value == "follow_cheap":
        return {"backend": "follow_cheap", "model": ""}
    if value == "auto":
        return {"backend": "auto", "model": ""}
    return {"backend": value, "model": ""}


def _pick_model(bcfg: dict[str, Any], tier: str) -> str:
    models = _as_dict(bcfg.get("models"))
    value = str(models.get(tier, "") or "").strip()
    if value:
        return value
    default = str(bcfg.get("default_model", "") or "").strip()
    if default:
        return default
    fallback_tier = "cheap" if tier == "strong" else "strong"
    return str(models.get(fallback_tier, "") or "").strip()


def _pick_fallback_model(bcfg: dict[str, Any], tier: str) -> str:
    models = _as_dict(bcfg.get("models"))
    default = str(bcfg.get("default_model", "") or "").strip()
    if default:
        return default
    value = str(models.get(tier, "") or "").strip()
    if value:
        return value
    fallback_tier = "cheap" if tier == "strong" else "strong"
    return str(models.get(fallback_tier, "") or "").strip()


def resolve_route(
    cfg: dict[str, Any],
    requested: str = "auto",
    tier: str = "cheap",
    mode: str = "ro",
    degraded: dict[str, dict[str, Any]] | None = None,
) -> tuple[str, dict[str, Any], str, str | None]:
    """Resolve the ``(backend, model)`` for one delegation.

    Returns ``(backend_name, bcfg, resolved_model, fallback_warning)`` where
    ``fallback_warning`` is ``None`` unless the pinned route had to degrade.
    """
    backends = cfg.get("backends") or {}
    if not isinstance(backends, dict) or not backends:
        raise TurnoutError("NO_BACKEND_AVAILABLE", "配置中未定义任何后端。")

    requested = str(requested or "auto").strip() or "auto"

    routing_raw = _as_dict(cfg.get("routing"))
    routing: dict[str, dict[str, str]] = {
        slot: _norm_route_entry(routing_raw.get(slot), slot)
        for slot in ("cheap", "strong", "ro")
    }
    cheap_entry = routing["cheap"]
    ro_entry = routing["ro"]

    if mode == "ro":
        if ro_entry["backend"] == "follow_cheap":
            active_entry = cheap_entry
            effective_tier = "cheap"
        elif ro_entry["backend"] != "auto" or ro_entry["model"]:
            active_entry = ro_entry
            effective_tier = tier
        else:
            active_entry = routing[tier]
            effective_tier = tier
    else:  # mode == "rw"
        active_entry = routing[tier]
        effective_tier = tier

    if requested != "auto":
        bcfg = backends.get(requested)
        if not isinstance(bcfg, dict):
            raise TurnoutError("NO_BACKEND_AVAILABLE", f"未找到后端配置：{requested}")
        if not bcfg.get("enabled", False):
            raise TurnoutError("NO_BACKEND_AVAILABLE", f"后端未启用：{requested}")
        btype = str(bcfg.get("type", requested)).strip().lower()
        if get_adapter(btype) is None:
            raise TurnoutError(
                "NO_BACKEND_AVAILABLE",
                f"后端 {requested} 适配器未注册：{btype}",
            )
        exe, reason = _resolve_cmd_argv(str(bcfg.get("command", "")))
        if not exe:
            raise TurnoutError("NO_BACKEND_AVAILABLE", f"后端 {requested} 不可用：{reason}")
        if active_entry["backend"] == requested and active_entry["model"]:
            model = active_entry["model"]
        else:
            model = _pick_model(bcfg, effective_tier)
        return requested, bcfg, model, None

    pinned_backend = active_entry["backend"]
    pinned_model = active_entry["model"]

    degraded_map: dict[str, dict[str, Any]] = degraded if isinstance(degraded, dict) else {}

    def _degraded_reason(name: str) -> str | None:
        info = degraded_map.get(name)
        if not isinstance(info, dict):
            return None
        reason = str(info.get("reason") or "degraded").strip()
        rem = info.get("remaining_sec")
        if isinstance(rem, (int, float)) and rem > 0:
            return f"暂时熔断：{reason}，剩余 {int(rem)}s"
        return f"暂时熔断：{reason}"

    def _is_ready(name: str, *, allow_degraded: bool = False) -> tuple[bool, str]:
        bcfg = backends.get(name)
        if not isinstance(bcfg, dict):
            return False, "未配置"
        if not bcfg.get("enabled", False):
            return False, "未启用"
        btype = str(bcfg.get("type", name)).strip().lower()
        if get_adapter(btype) is None:
            return False, "适配器未注册"
        exe, _reason = _resolve_cmd_argv(str(bcfg.get("command", "")))
        if not exe:
            return False, "CLI 不可用"
        if not allow_degraded:
            deg_reason = _degraded_reason(name)
            if deg_reason:
                return False, deg_reason
        return True, ""

    def _degraded_summary() -> list[str]:
        parts: list[str] = []
        for name in _candidate_names():
            deg = _degraded_reason(name)
            if not deg:
                continue
            ok_phys, _ = _is_ready(name, allow_degraded=True)
            if ok_phys:
                parts.append(f"{name}（{deg}）")
        return parts

    def _candidate_names(skip_name: str | None = None) -> list[str]:
        priority = cfg.get("priority")
        priority_items = list(priority) if isinstance(priority, (list, tuple)) else []
        names: list[str] = []
        seen: set[str] = set()
        for raw in [cfg.get("default_backend"), *priority_items, *backends.keys()]:
            name = str(raw or "").strip()
            if not name or name in ("auto", "follow_cheap") or name == skip_name:
                continue
            if name in seen:
                continue
            seen.add(name)
            names.append(name)
        return names

    if pinned_backend != "auto":
        fail_reason: str
        if pinned_backend in backends:
            ok, fail_reason = _is_ready(pinned_backend)
            if ok:
                bcfg = backends[pinned_backend]
                model = pinned_model or _pick_model(bcfg, effective_tier)
                return pinned_backend, bcfg, model, None
        else:
            fail_reason = "未配置"

        for fb_name in _candidate_names(skip_name=pinned_backend):
            ok, _reason = _is_ready(fb_name)
            if not ok:
                continue
            fb_cfg = backends[fb_name]
            fb_model = _pick_fallback_model(fb_cfg, effective_tier)
            warn = f"路由目标 {pinned_backend}（{fail_reason}），已降级至 {fb_name}"
            if fb_model:
                warn += f"（模型：{fb_model}）"
            warn += "。"
            return fb_name, fb_cfg, fb_model, warn

        deg_parts = _degraded_summary()
        if deg_parts:
            raise TurnoutError(
                "SUBAGENT_LIMIT_REACHED",
                f"所有可用后端均处于短暂冷却期（{'; '.join(deg_parts)}），建议由主控直接接管或显式指定 backend 强制重试。",
            )
        supported = " / ".join(registered_adapter_types())
        raise TurnoutError("NO_BACKEND_AVAILABLE", f"没有已启用且本机可用的后端 CLI（已注册：{supported}）。")

    skipped_degraded: list[str] = []
    for name in _candidate_names():
        ok, reason = _is_ready(name)
        if not ok:
            if name in degraded_map and _is_ready(name, allow_degraded=True)[0]:
                skipped_degraded.append(f"{name}（{reason}）")
            continue
        bcfg = backends[name]
        model = pinned_model or _pick_model(bcfg, effective_tier)
        auto_warn: str | None = (
            f"跳过冷却中后端 {'; '.join(skipped_degraded)}，已路由至 {name}。"
            if skipped_degraded
            else None
        )
        return name, bcfg, model, auto_warn

    if skipped_degraded:
        raise TurnoutError(
            "SUBAGENT_LIMIT_REACHED",
            f"所有可用后端均处于短暂冷却期（{'; '.join(skipped_degraded)}），建议由主控直接接管或显式指定 backend 强制重试。",
        )
    supported = " / ".join(registered_adapter_types())
    raise TurnoutError("NO_BACKEND_AVAILABLE", f"没有已启用且本机可用的后端 CLI（已注册：{supported}）。")


def select_backend(
    cfg: dict[str, Any],
    requested: str = "auto",
    tier: str = "cheap",
    mode: str = "ro",
) -> tuple[str, dict[str, Any]]:
    bname, bcfg, _model, _warn = resolve_route(cfg, requested=requested, tier=tier, mode=mode)
    return bname, bcfg


def _filter_extra_args(extra_args: Any, mode: str) -> list[str]:
    if not isinstance(extra_args, list):
        return []
    result: list[str] = []
    for item in extra_args:
        arg = str(item)
        flag = arg.split("=", 1)[0].strip()
        if mode == "ro" and flag in _DANGEROUS_RO_FLAGS:
            raise TurnoutError("ADAPTER_ERROR", f"只读模式（mode='ro'）禁止在 extra_args 中传入写授权标志：{arg}")
        result.append(arg)
    return result


def build_command(
    name: str,
    bcfg: dict[str, Any],
    prompt: str,
    tier: str = "cheap",
    mode: str = "ro",
    session_id: str | None = None,
    data_dir: Path | None = None,
    job_id: str | None = None,
    model_override: str | None = None,
) -> CommandPlan:
    if mode not in ("ro", "rw"):
        raise TurnoutError("INVALID_ARGUMENT", f"不支持的 mode：{mode}")
    if tier not in ("cheap", "strong"):
        raise TurnoutError("INVALID_ARGUMENT", f"不支持的 tier：{tier}")
    if not isinstance(prompt, str) or not prompt.strip():
        raise TurnoutError("INVALID_ARGUMENT", "prompt 不能为空。")

    btype = str(bcfg.get("type", name)).strip().lower()
    raw_cmd = str(bcfg.get("command", "")).strip()
    argv_prefix, reason = _resolve_cmd_argv(raw_cmd)
    if not argv_prefix:
        raise TurnoutError("NO_BACKEND_AVAILABLE", f"后端 {name} 不可用：{reason}")

    adapter = get_adapter(btype)
    if adapter is None:
        supported = " / ".join(registered_adapter_types())
        raise TurnoutError("ADAPTER_ERROR", f"暂不支持适配器类型：{btype}（当前已注册：{supported}）")

    model = str(model_override).strip() if model_override else _pick_model(bcfg, tier)
    extra = _filter_extra_args(bcfg.get("extra_args"), mode)
    return adapter.build_command(
        name=name,
        bcfg=bcfg,
        exe=argv_prefix,
        prompt=prompt,
        model=model,
        mode=mode,
        extra_args=extra,
        session_id=session_id,
        data_dir=data_dir,
        job_id=job_id,
    )


def list_models_for_backend(
    name: str,
    bcfg: dict[str, Any],
    env: dict[str, str],
) -> dict[str, Any]:
    btype = str(bcfg.get("type", name)).strip().lower()
    adapter = get_adapter(btype)
    if adapter is None:
        return {"backend": name, "models": [], "source": "none"}
    exe, _ = _resolve_cmd_argv(str(bcfg.get("command", "")))
    return adapter.list_models(name=name, bcfg=bcfg, exe=exe, env=env)


def inspect_backend_stream_line(backend_type: str, line: str) -> StreamSignal:
    adapter = get_adapter(backend_type)
    if adapter is not None:
        return adapter.inspect_stream_line(line)
    return StreamSignal()


def parse_backend_output(
    backend_type: str,
    raw_text: str,
    raw_tail: str,
    tail_chars: int = 1500,
) -> ParsedOutput:
    adapter = get_adapter(backend_type)
    if adapter is not None:
        return adapter.parse_output(raw_text, raw_tail, tail_chars=tail_chars)
    return ParsedOutput(summary=raw_tail, session_id=None, usage=None)


def parse_backend_log_events(backend_type: str, raw_text: str, limit: int = 200) -> list[dict[str, Any]]:
    adapter = get_adapter(backend_type)
    if adapter is not None:
        return adapter.parse_log_events(raw_text, limit=limit)
    return _parse_plain_log_events(raw_text, limit=limit)


# Auto-register built-in adapters
from server.adapters.dsh import DshAdapter  # noqa: E402
from server.adapters.opencode import OpenCodeAdapter  # noqa: E402

register_adapter(OpenCodeAdapter())
register_adapter(DshAdapter())

__all__ = [
    "BackendAdapter",
    "CommandPlan",
    "DshAdapter",
    "OpenCodeAdapter",
    "OptionChoice",
    "OptionSpec",
    "ParsedOutput",
    "SecretSpec",
    "StreamSignal",
    "build_command",
    "get_adapter",
    "get_adapter_ui_schemas",
    "get_allowed_mode_options",
    "get_allowed_secret_keys",
    "get_default_backends_config",
    "get_secret_specs",
    "infer_backend_for_secret_key",
    "inspect_backend_stream_line",
    "list_adapters",
    "list_models_for_backend",
    "parse_backend_log_events",
    "parse_backend_output",
    "register_adapter",
    "registered_adapter_types",
    "resolve_executable",
    "resolve_route",
    "select_backend",
    "unregister_adapter",
]
