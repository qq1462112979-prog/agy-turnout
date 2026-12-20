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
)
from server.config import TurnoutError, resolve_executable

_DANGEROUS_RO_FLAGS = frozenset({"--auto", "--yes", "-y", "--yolo", "--dangerously-skip-permissions"})
_REGISTRY: dict[str, BackendAdapter] = {}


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
    for adapter in _REGISTRY.values():
        for spec in adapter.secret_keys:
            if spec.key not in seen:
                seen.add(spec.key)
                specs.append(spec.to_dict())
    return specs


def get_allowed_mode_options(adapter_type: str | None = None) -> set[str]:
    if adapter_type:
        adapter = get_adapter(adapter_type)
        if adapter is not None:
            return adapter.allowed_option_keys()
    opts: set[str] = set()
    for adapter in _REGISTRY.values():
        opts.update(adapter.allowed_option_keys())
    return opts


def get_adapter_ui_schemas() -> dict[str, dict[str, Any]]:
    return {key: adapter.ui_schema() for key, adapter in _REGISTRY.items()}


def get_default_backends_config() -> dict[str, dict[str, Any]]:
    return {key: adapter.default_config() for key, adapter in _REGISTRY.items()}


def select_backend(
    cfg: dict[str, Any],
    requested: str = "auto",
    tier: str = "cheap",
    mode: str = "ro",
) -> tuple[str, dict[str, Any]]:
    backends = cfg.get("backends") or {}
    if not isinstance(backends, dict) or not backends:
        raise TurnoutError("NO_BACKEND_AVAILABLE", "配置中未定义任何后端。")

    if requested and requested != "auto":
        bcfg = backends.get(requested)
        if not isinstance(bcfg, dict):
            raise TurnoutError("NO_BACKEND_AVAILABLE", f"未找到后端配置：{requested}")
        if not bcfg.get("enabled", False):
            raise TurnoutError("NO_BACKEND_AVAILABLE", f"后端未启用：{requested}")
        exe, reason = resolve_executable(str(bcfg.get("command", "")))
        if not exe:
            raise TurnoutError("NO_BACKEND_AVAILABLE", f"后端 {requested} 不可用：{reason}")
        return requested, bcfg

    routing = cfg.get("routing") if isinstance(cfg.get("routing"), dict) else {}
    candidates: list[str] = []

    def _add_candidate(name: Any) -> None:
        value = str(name or "").strip()
        if value and value != "auto" and value in backends and value not in candidates:
            candidates.append(value)

    if mode == "ro":
        _add_candidate(routing.get("ro"))
    _add_candidate(routing.get(tier))
    _add_candidate(cfg.get("default_backend"))

    priority = list(cfg.get("priority") or list(backends.keys()))
    for name in priority:
        _add_candidate(name)
    for name in backends:
        _add_candidate(name)

    for name in candidates:
        bcfg = backends.get(name)
        if not isinstance(bcfg, dict) or not bcfg.get("enabled", False):
            continue
        exe, _ = resolve_executable(str(bcfg.get("command", "")))
        if exe:
            return name, bcfg

    supported = " / ".join(registered_adapter_types())
    raise TurnoutError("NO_BACKEND_AVAILABLE", f"没有已启用且本机可用的后端 CLI（已注册：{supported}）。")


def _pick_model(bcfg: dict[str, Any], tier: str) -> str:
    models = bcfg.get("models") if isinstance(bcfg.get("models"), dict) else {}
    value = str(models.get(tier, "")).strip()
    if value:
        return value
    fallback_tier = "cheap" if tier == "strong" else "strong"
    return str(models.get(fallback_tier, "")).strip()


def _filter_extra_args(extra_args: Any, mode: str) -> list[str]:
    if not isinstance(extra_args, list):
        return []
    result: list[str] = []
    for item in extra_args:
        arg = str(item)
        if mode == "ro" and arg in _DANGEROUS_RO_FLAGS:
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
) -> CommandPlan:
    if mode not in ("ro", "rw"):
        raise TurnoutError("INVALID_ARGUMENT", f"不支持的 mode：{mode}")
    if tier not in ("cheap", "strong"):
        raise TurnoutError("INVALID_ARGUMENT", f"不支持的 tier：{tier}")
    if not isinstance(prompt, str) or not prompt.strip():
        raise TurnoutError("INVALID_ARGUMENT", "prompt 不能为空。")

    btype = str(bcfg.get("type", name)).strip().lower()
    raw_cmd = str(bcfg.get("command", "")).strip()
    exe, reason = resolve_executable(raw_cmd)
    if not exe:
        raise TurnoutError("NO_BACKEND_AVAILABLE", f"后端 {name} 不可用：{reason}")

    adapter = get_adapter(btype)
    if adapter is None:
        supported = " / ".join(registered_adapter_types())
        raise TurnoutError("ADAPTER_ERROR", f"暂不支持适配器类型：{btype}（当前已注册：{supported}）")

    model = _pick_model(bcfg, tier)
    extra = _filter_extra_args(bcfg.get("extra_args"), mode)
    return adapter.build_command(
        name=name,
        bcfg=bcfg,
        exe=exe,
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
    exe, _ = resolve_executable(str(bcfg.get("command", "")))
    return adapter.list_models(name=name, bcfg=bcfg, exe=exe, env=env)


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
    "build_command",
    "get_adapter",
    "get_adapter_ui_schemas",
    "get_allowed_mode_options",
    "get_allowed_secret_keys",
    "get_default_backends_config",
    "get_secret_specs",
    "list_adapters",
    "list_models_for_backend",
    "parse_backend_output",
    "register_adapter",
    "registered_adapter_types",
    "resolve_executable",
    "select_backend",
    "unregister_adapter",
]
