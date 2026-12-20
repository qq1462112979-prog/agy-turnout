"""Configuration, paths, validation, secret redaction, and executable resolution."""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

VALID_DISPATCH_MODES = ("auto", "manual")
VALID_VIEW_MODES = ("minimal", "monitor")
VALID_DELEGATION_LEVELS = ("conservative", "balanced", "aggressive", "max")
VALID_APPLY_POLICIES = ("review", "auto_apply")
VALID_ROUTING_SLOTS = ("cheap", "strong", "ro")
RECURSION_DEPTH_ENV = "AGY_TURNOUT_DEPTH"
DEFAULT_MAX_RECURSION_DEPTH = 1
DELEGATION_LEVEL_POLICIES: dict[str, str] = {
    "conservative": "skip tiny <40-line edits (~10k CLI base fare); delegate only bounded read-only exploration (4+ files), docs, or isolated medium edits via tier='cheap'; keep core/multi-file edits in main session; trust user cheap/strong config",
    "balanced": "skip trivial 1-file <40-line edits; delegate 4+ file codebase reading (mode='ro', return file+lines+symbols), scoped 1-3 file edits (40-300 lines), tests, and reviews via tier='cheap'/'strong' per user config; keep planning & verification in main session",
    "aggressive": "proactively offload broad code reading/exploration/reviews (mode='ro', return file+lines+symbols) and batch scoped 1-3 file coding/test/doc tasks in parallel via tier='cheap' (routine) or tier='strong' (complex) per user config; skip tiny <30-line edits unless batched; main session coordinates & spot-checks",
    "max": "Tech Lead mode: offload nearly all codebase reading, log triage, dependency tracing (mode='ro', return file+lines+symbols), coding, tests, and reviews via tier='cheap'/'strong' per user config; reserve main session strictly for architecture, task splitting, spot-check verification, and fallback on failure",
}
JOB_ID_RE = re.compile(r"^job_[a-zA-Z0-9_]+$")

SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._\-+/=]{8,}", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}"), "sk-[REDACTED]"),
    (
        re.compile(
            r"((?:API_KEY|ACCESS_TOKEN|AUTH_TOKEN|SECRET|PASSWORD|TOKEN)\s*[=:]\s*['\"]?)([^\s'\",;]{6,})",
            re.IGNORECASE,
        ),
        r"\1[REDACTED]",
    ),
)

DEFAULT_CONFIG: dict[str, Any] = {
    "version": 1,
    "dispatch_mode": "auto",
    "delegation_level": "balanced",
    "view_mode": "minimal",
    "apply_policy": "review",
    "default_backend": "auto",
    "routing": {"cheap": "auto", "strong": "auto", "ro": "auto"},
    "priority": ["opencode", "dsh"],
    "limits": {
        "max_summary_chars": 1500,
        "default_timeout_sec": 300,
        "log_retention_days": 7,
        "snapshot_retention_days": 14,
        "max_diff_ui_bytes": 262144,
        "max_snapshot_file_bytes": 10485760,
        "max_recursion_depth": DEFAULT_MAX_RECURSION_DEPTH,
    },
    "backends": {
        "opencode": {
            "enabled": False,
            "type": "opencode",
            "command": "opencode",
            "standalone": True,
            "models": {"cheap": "", "strong": ""},
            "env_passthrough": [],
            "extra_args": [],
        },
        "dsh": {
            "enabled": False,
            "type": "dsh",
            "command": "dsh",
            "profile": "headless",
            "permission_mode": "workspace-write",
            "approval_policy": "never",
            "provider": "deepseek-official",
            "models": {"cheap": "", "strong": ""},
            "env_passthrough": ["DEEPSEEK_API_KEY"],
            "extra_args": [],
        },
    },
}

_CMD_EXE_RE = re.compile(r'"%(?:dp0|~dp0)%\\([^"]+\.exe)"', re.IGNORECASE)


class TurnoutError(Exception):
    """Structured error carrying an API_SPEC error code."""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details:
            payload["details"] = self.details
        return payload


def plugin_root() -> Path:
    return Path(__file__).resolve().parent.parent


def get_data_dir() -> Path:
    env_dir = os.environ.get("AGY_TURNOUT_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    agy_plugin_data = Path.home() / ".gemini" / "antigravity" / "plugin_data" / "agy-turnout"
    if agy_plugin_data.exists() and agy_plugin_data.is_dir():
        return agy_plugin_data.resolve()
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return (Path(base) / "agy-turnout").resolve()
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        return (Path(xdg) / "agy-turnout").resolve()
    return (Path.home() / ".local" / "share" / "agy-turnout").resolve()


def get_recursion_depth() -> int:
    raw = os.environ.get(RECURSION_DEPTH_ENV, "0")
    try:
        depth = int(str(raw).strip())
    except (TypeError, ValueError):
        return 0
    return depth if depth >= 0 else 0


def config_path(data_dir: Path | None = None) -> Path:
    return (data_dir or get_data_dir()) / "config.json"


def jobs_dir(data_dir: Path | None = None) -> Path:
    return (data_dir or get_data_dir()) / "jobs"


def logs_dir(data_dir: Path | None = None) -> Path:
    return (data_dir or get_data_dir()) / "logs"


def snapshots_dir(data_dir: Path | None = None) -> Path:
    return (data_dir or get_data_dir()) / "snapshots"


def worktrees_dir(data_dir: Path | None = None) -> Path:
    return (data_dir or get_data_dir()) / "worktrees"


def validate_job_id(job_id: str) -> str:
    if not isinstance(job_id, str) or not JOB_ID_RE.match(job_id):
        raise TurnoutError("JOB_NOT_FOUND", f"非法的 job_id 格式：{job_id!r}")
    return job_id


def validate_cwd(cwd: str) -> Path:
    if not isinstance(cwd, str) or not cwd.strip():
        raise TurnoutError("INVALID_CWD", "cwd 不能为空。")
    raw = Path(cwd)
    if not raw.is_absolute():
        raise TurnoutError("INVALID_CWD", f"cwd 必须是绝对路径：{cwd}")
    resolved = raw.resolve()
    if not resolved.exists() or not resolved.is_dir():
        raise TurnoutError("INVALID_CWD", f"cwd 不存在或不是目录：{resolved}")
    return resolved


def redact_secrets(text: str) -> str:
    if not text:
        return text
    out = text
    for pattern, repl in SECRET_PATTERNS:
        out = pattern.sub(repl, out)
    return out


def atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        last_err: Exception | None = None
        for attempt in range(6):
            try:
                os.replace(tmp_name, target)
                last_err = None
                break
            except PermissionError as exc:
                last_err = exc
                time.sleep(0.02 * (attempt + 1))
        if last_err is not None:
            raise last_err
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def atomic_write_json(target: Path, data: Any) -> None:
    atomic_write_text(target, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], val)
        else:
            merged[key] = copy.deepcopy(val)
    return merged


def load_config(data_dir: Path | None = None) -> tuple[dict[str, Any], bool, Path]:
    """Return (config, exists, path). Falls back safely to defaults if missing."""
    path = config_path(data_dir)
    if not path.exists():
        return copy.deepcopy(DEFAULT_CONFIG), False, path
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise TurnoutError("CONFIG_INVALID", f"读取或解析 config.json 失败：{exc}", {"path": str(path)}) from exc
    if not isinstance(raw, dict):
        raise TurnoutError("CONFIG_INVALID", "config.json 顶层必须是 JSON 对象。", {"path": str(path)})
    cfg = _deep_merge(DEFAULT_CONFIG, raw)
    if cfg.get("dispatch_mode") not in VALID_DISPATCH_MODES:
        cfg["dispatch_mode"] = DEFAULT_CONFIG["dispatch_mode"]
    if cfg.get("delegation_level") not in VALID_DELEGATION_LEVELS:
        cfg["delegation_level"] = DEFAULT_CONFIG["delegation_level"]
    if cfg.get("view_mode") not in VALID_VIEW_MODES:
        cfg["view_mode"] = DEFAULT_CONFIG["view_mode"]
    return cfg, True, path


def save_config(cfg: dict[str, Any], data_dir: Path | None = None) -> Path:
    path = config_path(data_dir)
    atomic_write_json(path, cfg)
    return path


def set_modes(
    dispatch_mode: str | None = None,
    view_mode: str | None = None,
    delegation_level: str | None = None,
    apply_policy: str | None = None,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    cfg, _, path = load_config(data_dir)
    if dispatch_mode is not None:
        if dispatch_mode not in VALID_DISPATCH_MODES:
            raise TurnoutError("INVALID_ARGUMENT", f"不支持的 dispatch_mode：{dispatch_mode}")
        cfg["dispatch_mode"] = dispatch_mode
    if view_mode is not None:
        if view_mode not in VALID_VIEW_MODES:
            raise TurnoutError("INVALID_ARGUMENT", f"不支持的 view_mode：{view_mode}")
        cfg["view_mode"] = view_mode
    if delegation_level is not None:
        if delegation_level not in VALID_DELEGATION_LEVELS:
            raise TurnoutError("INVALID_ARGUMENT", f"不支持的 delegation_level：{delegation_level}")
        cfg["delegation_level"] = delegation_level
    if apply_policy is not None:
        if apply_policy not in VALID_APPLY_POLICIES:
            raise TurnoutError("INVALID_ARGUMENT", f"不支持的 apply_policy：{apply_policy}")
        cfg["apply_policy"] = apply_policy
    save_config(cfg, data_dir)
    return {
        "dispatch_mode": cfg["dispatch_mode"],
        "delegation_level": cfg["delegation_level"],
        "view_mode": cfg["view_mode"],
        "apply_policy": cfg.get("apply_policy", "review"),
        "config_path": str(path),
        "rules_sync": "skipped_pending_poc",
    }


def resolve_executable(command: str) -> tuple[str | None, str | None]:
    """Resolve a CLI command cleanly, unwrapping Windows npm .cmd shims to native .exe."""
    if not command or not command.strip():
        return None, "命令未配置"
    found = shutil.which(command)
    if not found:
        return None, f"未在 PATH 中找到命令：{command}"
    resolved = Path(found)
    if os.name == "nt" and resolved.suffix.lower() in (".cmd", ".ps1"):
        cmd_candidate = resolved.with_suffix(".cmd")
        if cmd_candidate.exists():
            try:
                content = cmd_candidate.read_text(encoding="utf-8", errors="ignore")
                match = _CMD_EXE_RE.search(content)
                if match:
                    rel_exe = match.group(1).replace("\\", os.sep)
                    native = (cmd_candidate.parent / rel_exe).resolve()
                    if native.exists():
                        return str(native), None
            except OSError:
                pass
    return str(resolved), None


def save_backend_settings(
    backend: str | None = None,
    enabled: bool | None = None,
    default_backend: str | None = None,
    cheap_model: str | None = None,
    strong_model: str | None = None,
    mode_options: dict[str, Any] | None = None,
    routing: dict[str, Any] | None = None,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Update non-secret backend settings in config.json."""
    cfg, _, path = load_config(data_dir)
    backends = cfg.setdefault("backends", {})

    if default_backend is not None:
        val = str(default_backend).strip()
        if val != "auto" and val not in backends:
            raise TurnoutError("INVALID_ARGUMENT", f"未知默认后端：{val}")
        cfg["default_backend"] = val

    if routing is not None:
        if not isinstance(routing, dict):
            raise TurnoutError("INVALID_ARGUMENT", "routing 必须为对象。")
        cur_routing = cfg.setdefault("routing", {k: "auto" for k in VALID_ROUTING_SLOTS})
        if not isinstance(cur_routing, dict):
            cur_routing = {k: "auto" for k in VALID_ROUTING_SLOTS}
            cfg["routing"] = cur_routing
        for slot, target in routing.items():
            if slot not in VALID_ROUTING_SLOTS:
                raise TurnoutError("INVALID_ARGUMENT", f"不支持的路由槽位：{slot}")
            val = str(target or "auto").strip() or "auto"
            if val != "auto" and val not in backends:
                raise TurnoutError("INVALID_ARGUMENT", f"未知路由后端：{val}")
            cur_routing[slot] = val

    if backend is not None:
        bcfg = backends.get(backend)
        if not isinstance(bcfg, dict):
            raise TurnoutError("INVALID_ARGUMENT", f"未找到后端配置：{backend}")
        if enabled is not None:
            bcfg["enabled"] = bool(enabled)
        models = bcfg.setdefault("models", {"cheap": "", "strong": ""})
        if cheap_model is not None:
            models["cheap"] = str(cheap_model).strip()
        if strong_model is not None:
            models["strong"] = str(strong_model).strip()
        if mode_options:
            from server.adapters import get_allowed_mode_options

            btype = str(bcfg.get("type", backend)).strip().lower()
            allowed_opts = get_allowed_mode_options(btype) or get_allowed_mode_options()
            for k, v in mode_options.items():
                if k not in allowed_opts:
                    raise TurnoutError("INVALID_ARGUMENT", f"不支持的后端模式项：{k}")
                bcfg[k] = v

    save_config(cfg, data_dir)
    return {
        "config_path": str(path),
        "default_backend": cfg.get("default_backend", "auto"),
        "routing": {k: str((cfg.get("routing") or {}).get(k, "auto")) for k in VALID_ROUTING_SLOTS},
        "backends": probe_backends(cfg, data_dir=data_dir),
        "secrets": secret_status(data_dir=data_dir),
        "secret_slots": list_secret_slots(data_dir=data_dir),
    }


def list_backend_models(backend: str = "opencode", data_dir: Path | None = None) -> dict[str, Any]:
    """Discover available models for a backend CLI without exposing secrets."""
    from server.adapters import list_models_for_backend

    cfg, _, _ = load_config(data_dir)
    bcfg = (cfg.get("backends") or {}).get(backend)
    if not isinstance(bcfg, dict):
        raise TurnoutError("NO_BACKEND_AVAILABLE", f"未找到后端配置：{backend}")
    env = build_child_env(bcfg, data_dir=data_dir, backend_name=backend)
    return list_models_for_backend(backend, bcfg, env=env)


def probe_backends(cfg: dict[str, Any], data_dir: Path | None = None) -> list[dict[str, Any]]:
    from server.adapters import get_allowed_mode_options

    backends = cfg.get("backends") or {}
    results: list[dict[str, Any]] = []
    for name, bcfg in backends.items():
        if not isinstance(bcfg, dict):
            continue
        vault = load_secrets(data_dir, backend=name)
        enabled = bool(bcfg.get("enabled", False))
        btype = str(bcfg.get("type", name))
        command = str(bcfg.get("command", "")).strip()
        exe_path, reason = resolve_executable(command)
        available = exe_path is not None
        if not enabled and available:
            reason = "未启用（可在 config.json 中设为 enabled: true）"
        env_keys = list(bcfg.get("env_passthrough") or [])
        for vk in sorted(vault.keys()):
            if vk not in env_keys:
                env_keys.append(vk)
        env_present = {
            str(k): bool(vault.get(str(k)) or os.environ.get(str(k)))
            for k in env_keys
            if str(k).strip()
        }
        models = bcfg.get("models") if isinstance(bcfg.get("models"), dict) else {}
        option_keys = sorted(get_allowed_mode_options(btype) or get_allowed_mode_options())
        results.append(
            {
                "name": name,
                "type": btype,
                "enabled": enabled,
                "available": available,
                "resolved_command": exe_path,
                "models": {
                    "cheap": str(models.get("cheap", "")),
                    "strong": str(models.get("strong", "")),
                },
                "mode_options": {k: bcfg[k] for k in option_keys if k in bcfg},
                "env_present": env_present,
                "reason": reason,
            }
        )
    return results


def build_child_env(
    bcfg: dict[str, Any],
    data_dir: Path | None = None,
    backend_name: str | None = None,
) -> dict[str, str]:
    """Build sanitized env for child CLI process (explicit passthrough extras + backend-scoped active vault slots)."""
    base_keys = [
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "TEMP",
        "TMP",
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
        "LANG",
        "LC_ALL",
        "TERM",
        "COLORTERM",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "no_proxy",
        "SSL_CERT_FILE",
        "NODE_EXTRA_CA_CERTS",
    ]
    env: dict[str, str] = {}
    for key in base_keys:
        if key in os.environ:
            env[key] = os.environ[key]
    scope = str(backend_name or bcfg.get("type") or "").strip().lower() or None
    vault = load_secrets(data_dir, backend=scope)
    # Inject all active vault secrets scoped to this backend (or "*")
    for k, v in vault.items():
        if k not in FORBIDDEN_ENV_KEYS and v:
            env[k] = v
    # Fallback to process environment for declared env_passthrough keys not overridden by vault
    for extra in bcfg.get("env_passthrough") or []:
        k = str(extra).strip()
        if not k or k in env:
            continue
        if k in os.environ:
            env[k] = os.environ[k]
    env[RECURSION_DEPTH_ENV] = str(get_recursion_depth() + 1)
    return env


def list_summary(data_dir: Path | None = None) -> dict[str, Any]:
    cfg, exists, path = load_config(data_dir)
    probed = probe_backends(cfg, data_dir=data_dir)
    any_ready = any(item["enabled"] and item["available"] for item in probed)
    setup_hint = None
    if not exists:
        setup_hint = f"尚未初始化配置文件，请参考 config.example.json 创建 {path}"
    elif not any_ready:
        setup_hint = "当前没有已启用且可用的后端；请编辑 config.json 或运行 turnoutctl doctor 检查。"
    level = cfg.get("delegation_level", "balanced")
    return {
        "dispatch_mode": cfg["dispatch_mode"],
        "delegation_level": level,
        "delegation_policy": DELEGATION_LEVEL_POLICIES.get(level, DELEGATION_LEVEL_POLICIES["balanced"]),
        "view_mode": cfg["view_mode"],
        "apply_policy": cfg.get("apply_policy", "review"),
        "routing": {k: str((cfg.get("routing") or {}).get(k, "auto")) for k in VALID_ROUTING_SLOTS},
        "default_backend": cfg.get("default_backend", "auto"),
        "config_path": str(path),
        "config_exists": exists,
        "backends": probed,
        "secrets": secret_status(data_dir=data_dir),
        "secret_slots": list_secret_slots(data_dir=data_dir),
        "setup_hint": setup_hint,
    }


# Re-export dedicated secret vault module (single SSOT in server/secret_vault.py)
from server.secret_vault import (  # noqa: E402, F401
    ALLOWED_SECRET_KEYS,
    FORBIDDEN_ENV_KEYS,
    activate_secret_slot,
    add_secret_slot,
    clear_secret,
    delete_secret_slot,
    list_secret_slots,
    load_secrets,
    secret_status,
    secrets_env_path,
    secrets_vault_path,
    set_secret,
    update_secret_slot,
)
