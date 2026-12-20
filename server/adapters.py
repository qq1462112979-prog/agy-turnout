"""Backend CLI adapters (v1.0: opencode + dsh).

All commands are returned as argv lists and MUST be executed with shell=False.
- opencode flags are verified against local `opencode v2.6.6 run --help`.
- opencode flags are verified against local `opencode v2.6.6 run --help`.
- dsh flags are verified against local `@deepseek-ai/dsh@0.3.0-rc.4 headless --help`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from server.config import TurnoutError, resolve_executable


@dataclass(frozen=True)
class CommandPlan:
    backend: str
    backend_type: str
    model: str
    argv: list[str]
    resolved_command: str
    stdin_text: str | None = None


_DANGEROUS_RO_FLAGS = frozenset({"--auto", "--yes", "-y", "--yolo", "--dangerously-skip-permissions"})


def select_backend(cfg: dict[str, Any], requested: str = "auto") -> tuple[str, dict[str, Any]]:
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

    priority = list(cfg.get("priority") or list(backends.keys()))
    for name in backends:
        if name not in priority:
            priority.append(name)

    for name in priority:
        bcfg = backends.get(name)
        if not isinstance(bcfg, dict) or not bcfg.get("enabled", False):
            continue
        exe, _ = resolve_executable(str(bcfg.get("command", "")))
        if exe:
            return name, bcfg

    raise TurnoutError("NO_BACKEND_AVAILABLE", "没有已启用且本机可用的后端 CLI（支持 opencode / dsh）。")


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

    model = _pick_model(bcfg, tier)
    extra = _filter_extra_args(bcfg.get("extra_args"), mode)

    if btype == "opencode":
        # Verified against `opencode v2.6.6 run --help`
        argv = [exe, "run", "--format", "json", "--archived"]
        if bcfg.get("standalone", True):
            argv.append("--standalone")
        if model:
            argv.extend(["--model", model])
        agent = str(bcfg.get("agent", "")).strip()
        if agent:
            argv.extend(["--agent", agent])
        if bcfg.get("thinking") is True:
            argv.append("--thinking")
        if session_id:
            argv.extend(["--session", session_id])
        if mode == "rw":
            argv.append("--auto")
        argv.extend(extra)
        argv.append(prompt)
        return CommandPlan(backend=name, backend_type=btype, model=model, argv=argv, resolved_command=exe)

    if btype == "dsh":
        # Verified against `@deepseek-ai/dsh@0.3.0-rc.4 --profile headless --help`.
        profile = str(bcfg.get("profile", "headless")).strip() or "headless"
        argv = [exe, "--profile", profile, "--json"]
        if profile == "headless":
            perm_mode = "read-only" if mode == "ro" else str(bcfg.get("permission_mode", "workspace-write")).strip()
            if perm_mode:
                argv.extend(["--permission-mode", perm_mode])
            approval = str(bcfg.get("approval_policy", "")).strip()
            if approval in ("ask", "never"):
                argv.extend(["--approval-policy", approval])
            if session_id:
                argv.extend(["--session-id", session_id])
        patch_path = str(bcfg.get("patch_path", "")).strip()
        if patch_path:
            argv.extend(["--patch", patch_path])
        argv.extend(extra)
        # Pass prompt via stdin (`-`) to avoid Windows `.cmd` escaping issues and argv length limits.
        argv.append("-")
        return CommandPlan(
            backend=name,
            backend_type=btype,
            model=model,
            argv=argv,
            resolved_command=exe,
            stdin_text=prompt,
        )

    raise TurnoutError("ADAPTER_ERROR", f"v1.0 暂不支持适配器类型：{btype}（仅支持 opencode / dsh）")
