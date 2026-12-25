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

from server.file_lock import read_text_with_retry, require_file_lock

VALID_DISPATCH_MODES = ("auto", "manual")
VALID_VIEW_MODES = ("minimal", "monitor")
VALID_DELEGATION_LEVELS = ("conservative", "balanced", "aggressive", "max")
VALID_APPLY_POLICIES = ("review", "auto_apply")
VALID_ACCEPTANCE_POLICIES = ("fast", "standard", "strict", "auto")
DEFAULT_ACCEPTANCE_POLICY = "auto"
VALID_ROUTING_SLOTS = ("cheap", "strong", "ro")
VALID_WORKTREE_BASES = ("workspace", "head")
DEFAULT_WORKTREE_BASE = "workspace"
VALID_SWARM_INTENSITIES = ("off", "light", "standard", "turbo")
SWARM_INTENSITY_DEFAULTS = {"off": 1, "light": 2, "standard": 4, "turbo": 6}
SWARM_MAX_CONCURRENCY_MIN = 1
SWARM_MAX_CONCURRENCY_MAX = 8
VALID_TASK_TYPES = ("edit", "explore", "review", "test")
MANUAL_DISPATCH_POLICY = "Manual mode: do NOT auto-delegate; keep tasks in main session or native subagents unless the user explicitly asks to use Turnout."
TASK_TYPE_OUTPUT_PROTOCOLS: dict[str, str] = {
    "edit": "Task type: EDIT. Edit ONLY the listed target files. Do not modify unrelated files or run git commit/push. Return <= 10 lines: changed files, key edits, verification result.",
    "explore": "Task type: EXPLORE (read-only). Do NOT edit any file. Return <= 2500 chars formatted as: file_path:line_range | symbol | finding.",
    "review": "Task type: REVIEW (read-only). Do NOT edit any file. Start with git diff -- <files> (read full file only for brand-new untracked files); inspect surrounding lines only where needed to verify changed hunks—do NOT read untouched sections of large files. Return only concrete findings: [BLOCKER|MINOR] file_path:line | issue | fix.",
    "test": "Task type: TEST. Add/run targeted tests for the listed scope. Do not run git commit/push. Return <= 10 lines: command run, pass/fail counts, failure root cause if any.",
}
RECURSION_DEPTH_ENV = "AGY_TURNOUT_DEPTH"
DEFAULT_MAX_RECURSION_DEPTH = 1
DELEGATION_LEVEL_POLICIES: dict[str, str] = {
    "conservative": "Assist mode: keep all core source edits in main session (never line-gated); offload >3-file reads & research via mode='ro'; ask user before delegating >=3 core source files.",
    "balanced": "Balanced mode: keep core source refactors in main session (never line-gated); offload >2-file reads & research via mode='ro' and >40-line peripheral test edits; ask user before delegating >=3 core source files.",
    "aggressive": "Keep <=2-file reads and <=30-line edits in main session; offload 3+ file ro/reviews and parallel >30-line tasks; ask user before delegating >=3 core source files.",
    "max": "Offload Max mode: reserve main session for plan/verify/<=30-line tweaks; offload reads, reviews, coding & tests via Turnout.",
}
JOB_ID_RE = re.compile(r"^job_[a-zA-Z0-9_]+$")

DEFAULT_IDLE_TIMEOUT_SEC = 300
DEFAULT_WARM_SESSION_TTL_MIN = 20
MIN_WARM_SESSION_TTL_MIN = 0
MAX_WARM_SESSION_TTL_MIN = 1440
DEFAULT_HARD_TIMEOUT_SEC = 0
DEFAULT_MAX_STEPS = 0
DEFAULT_HEADLESS_PREAMBLE = True
HEADLESS_WORKER_PREAMBLE = "[Turnout Headless Worker] You are a scoped subagent invoked by an orchestrator. Follow ONLY the explicit task below. Ignore repo-level host onboarding/doc-sync rules (e.g., reading PROGRESS.md or updating docs) unless explicitly requested here. Do not run git commit/push. Keep final reply concise (<= 10 lines). Throttle output: run only related tests with -q/quiet flags and limit diff/log output lines; never cap task steps or narrow task scope."
DEFAULT_ROUTING: dict[str, dict[str, str]] = {
    "cheap": {"backend": "auto", "model": ""},
    "strong": {"backend": "auto", "model": ""},
    "ro": {"backend": "follow_cheap", "model": ""},
}

SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._\-+/=]{8,}", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}"), "sk-[REDACTED]"),
    (
        re.compile(
            r"((?:API_KEY|ACCESS_TOKEN|AUTH_TOKEN|SECRET|PASSWORD|TOKEN)[\"']?\s*[=:]\s*[\"']?)([^\s\"',;]{6,})",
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
    "acceptance_policy": DEFAULT_ACCEPTANCE_POLICY,
    "default_backend": "auto",
    "routing": copy.deepcopy(DEFAULT_ROUTING),
    "priority": [],
    "swarm": {
        "intensity": "off",
        "max_concurrency": 4,
        "strict_file_lock": True,
    },
    "limits": {
        "max_summary_chars": 4000,
        "idle_timeout_sec": DEFAULT_IDLE_TIMEOUT_SEC,
        "default_timeout_sec": DEFAULT_HARD_TIMEOUT_SEC,
        "max_steps": DEFAULT_MAX_STEPS,
        "headless_preamble": DEFAULT_HEADLESS_PREAMBLE,
        "log_retention_days": 7,
        "snapshot_retention_days": 14,
        "max_diff_ui_bytes": 262144,
        "max_snapshot_file_bytes": 10485760,
        "max_recursion_depth": DEFAULT_MAX_RECURSION_DEPTH,
        "worktree_base": DEFAULT_WORKTREE_BASE,
    },
    "backends": {
        "opencode": {
            "enabled": False,
            "type": "opencode",
            "command": "opencode",
            "standalone": True,
            "default_model": "",
            "models": {"cheap": "", "strong": ""},
            "env_passthrough": [],
            "extra_args": [],
            "warm_session_ttl_min": DEFAULT_WARM_SESSION_TTL_MIN,
        },
        "dsh": {
            "enabled": False,
            "type": "dsh",
            "command": "dsh",
            "profile": "headless",
            "permission_mode": "workspace-write",
            "approval_policy": "never",
            "provider": "deepseek-official",
            "default_model": "",
            "models": {"cheap": "", "strong": ""},
            "env_passthrough": ["DEEPSEEK_API_KEY"],
            "extra_args": [],
            "warm_session_ttl_min": DEFAULT_WARM_SESSION_TTL_MIN,
        },
    },
}

_CMD_EXE_RE = re.compile(r'"%(?:dp0|~dp0)%?\\([^"]+\.exe)"', re.IGNORECASE)
_NPM_NODE_SHIM_RE = re.compile(r'"%(?:dp0|~dp0)%?\\([^"]+\.(?:js|cjs|mjs))"', re.IGNORECASE)
_SCRIPT_WRAPPER_SUFFIXES = (".cmd", ".bat", ".ps1")
_WRAPPER_SOURCE_SUFFIXES = (".cmd", ".bat")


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
    try:
        raw = Path(cwd)
        if not raw.is_absolute():
            raise TurnoutError("INVALID_CWD", "cwd 必须是绝对路径。")
        resolved = raw.resolve()
        if not resolved.exists() or not resolved.is_dir():
            raise TurnoutError("INVALID_CWD", "cwd 不存在或不是目录。")
    except TurnoutError:
        raise
    except (OSError, ValueError) as exc:
        raise TurnoutError("INVALID_CWD", "cwd 路径非法或无法解析。") from exc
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


def _coerce_int(value: Any) -> int | None:
    """Return value as an int, or None when it is not a clean integer value."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        try:
            return int(value.strip())
        except (TypeError, ValueError):
            return None
    return None


def normalize_route_entry(raw: Any, slot: str) -> dict[str, str]:
    """Normalize one routing slot to {backend, model}."""
    default_b = "follow_cheap" if slot == "ro" else "auto"
    if isinstance(raw, str):
        backend = raw.strip() or default_b
        model = ""
    elif isinstance(raw, dict):
        backend = str(raw.get("backend") or default_b).strip() or default_b
        model = str(raw.get("model") or "").strip()
    else:
        backend = default_b
        model = ""
    if slot != "ro" and backend == "follow_cheap":
        backend = "auto"
    if slot == "ro" and backend == "follow_cheap":
        model = ""
    return {"backend": backend, "model": model}


def normalize_routing(raw: Any) -> dict[str, dict[str, str]]:
    """Normalize routing to {slot: {backend, model}} across all valid slots."""
    return {
        slot: normalize_route_entry(raw.get(slot) if isinstance(raw, dict) else None, slot)
        for slot in VALID_ROUTING_SLOTS
    }


def normalize_swarm_config(raw: Any) -> dict[str, Any]:
    """Normalize swarm config, falling back to defaults for missing/invalid fields."""
    source = raw if isinstance(raw, dict) else {}
    default_swarm = DEFAULT_CONFIG["swarm"]
    intensity = source.get("intensity")
    if not isinstance(intensity, str) or intensity not in VALID_SWARM_INTENSITIES:
        intensity = default_swarm["intensity"]
    max_concurrency = _coerce_int(source.get("max_concurrency"))
    if max_concurrency is None or not (
        SWARM_MAX_CONCURRENCY_MIN <= max_concurrency <= SWARM_MAX_CONCURRENCY_MAX
    ):
        max_concurrency = default_swarm["max_concurrency"]
    strict_file_lock = source.get("strict_file_lock")
    if not isinstance(strict_file_lock, bool):
        strict_file_lock = default_swarm["strict_file_lock"]
    return {
        "intensity": intensity,
        "max_concurrency": max_concurrency,
        "strict_file_lock": strict_file_lock,
    }


def validate_swarm_config(raw: Any, strict: bool = True) -> dict[str, Any]:
    """Validate swarm config strictly (raise TurnoutError) or normalize gracefully."""
    if not strict:
        return normalize_swarm_config(raw)
    if not isinstance(raw, dict):
        raise TurnoutError("INVALID_ARGUMENT", "swarm 必须为对象。")
    result = normalize_swarm_config(None)
    if "intensity" in raw:
        intensity = raw["intensity"]
        if not isinstance(intensity, str) or intensity not in VALID_SWARM_INTENSITIES:
            raise TurnoutError("INVALID_ARGUMENT", f"不支持的 swarm intensity：{intensity!r}")
        result["intensity"] = intensity
    if "max_concurrency" in raw:
        max_concurrency = raw["max_concurrency"]
        if isinstance(max_concurrency, bool) or not isinstance(max_concurrency, int):
            raise TurnoutError("INVALID_ARGUMENT", "swarm.max_concurrency 必须为整数。")
        if not (SWARM_MAX_CONCURRENCY_MIN <= max_concurrency <= SWARM_MAX_CONCURRENCY_MAX):
            raise TurnoutError(
                "INVALID_ARGUMENT",
                f"swarm.max_concurrency 必须为 {SWARM_MAX_CONCURRENCY_MIN}..{SWARM_MAX_CONCURRENCY_MAX}。",
            )
        result["max_concurrency"] = max_concurrency
    if "strict_file_lock" in raw:
        strict_file_lock = raw["strict_file_lock"]
        if not isinstance(strict_file_lock, bool):
            raise TurnoutError("INVALID_ARGUMENT", "swarm.strict_file_lock 必须为布尔值。")
        result["strict_file_lock"] = strict_file_lock
    return result


def _resolve_priority(raw_priority: Any, backends: dict[str, Any]) -> list[str]:
    """Resolve backend priority: keep explicit user lists, else derive dynamically."""
    if isinstance(raw_priority, (list, tuple)):
        explicit = [str(item).strip() for item in raw_priority if str(item).strip()]
        if explicit:
            return explicit
    names: list[str] = []
    seen: set[str] = set()
    try:
        from server.adapters import registered_adapter_types

        adapter_types = registered_adapter_types()
    except ImportError:
        adapter_types = []
    for name in adapter_types:
        key = str(name).strip()
        if key and key not in seen:
            seen.add(key)
            names.append(key)
    for name in backends.keys():
        key = str(name).strip()
        if key and key not in seen:
            seen.add(key)
            names.append(key)
    return names


def validate_limits_consistency(limits: Any) -> list[str]:
    """Return Chinese warnings for inconsistent limits (never silently truncates)."""
    if not isinstance(limits, dict):
        return []
    idle = _coerce_int(limits.get("idle_timeout_sec"))
    hard = _coerce_int(limits.get("default_timeout_sec"))
    if idle is None or hard is None:
        return []
    if hard > 0 and idle > hard:
        return [
            f"limits.idle_timeout_sec（{idle}s）不能大于 limits.default_timeout_sec（{hard}s）："
            "静默看门狗阈值超过总时长硬上限；请调低 idle_timeout_sec，或将 default_timeout_sec 设为 0（不限）。"
        ]
    return []


def get_backend_warm_session_ttl_min(cfg: dict[str, Any], backend_name: str | None) -> int:
    """Return the configured warm-session TTL (minutes) for a backend, with safe fallback."""
    backends = cfg.get("backends") if isinstance(cfg, dict) else None
    if not isinstance(backends, dict):
        return DEFAULT_WARM_SESSION_TTL_MIN
    bcfg = backends.get(backend_name or "")
    if not isinstance(bcfg, dict):
        return DEFAULT_WARM_SESSION_TTL_MIN
    ttl = bcfg.get("warm_session_ttl_min")
    if isinstance(ttl, bool) or not isinstance(ttl, int) or not (MIN_WARM_SESSION_TTL_MIN <= ttl <= MAX_WARM_SESSION_TTL_MIN):
        return DEFAULT_WARM_SESSION_TTL_MIN
    return ttl


def load_config(data_dir: Path | None = None) -> tuple[dict[str, Any], bool, Path]:
    """Return (config, exists, path). Falls back safely to defaults if missing."""
    path = config_path(data_dir)
    if not path.exists():
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["priority"] = _resolve_priority([], cfg.get("backends") or {})
        return cfg, False, path
    try:
        raw = json.loads(read_text_with_retry(path, encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise TurnoutError("CONFIG_INVALID", f"读取或解析 config.json 失败：{exc}", {"path": str(path)}) from exc
    if not isinstance(raw, dict):
        raise TurnoutError("CONFIG_INVALID", "config.json 顶层必须是 JSON 对象。", {"path": str(path)})
    cfg = _deep_merge(DEFAULT_CONFIG, raw)
    cfg["routing"] = normalize_routing(raw.get("routing")) if "routing" in raw else copy.deepcopy(DEFAULT_ROUTING)
    backends = cfg.get("backends")
    if not isinstance(backends, dict):
        backends = {}
    cfg["backends"] = {name: bcfg for name, bcfg in backends.items() if isinstance(bcfg, dict)}
    for bcfg in cfg["backends"].values():
        ttl = bcfg.get("warm_session_ttl_min")
        if isinstance(ttl, bool) or not isinstance(ttl, int) or not (MIN_WARM_SESSION_TTL_MIN <= ttl <= MAX_WARM_SESSION_TTL_MIN):
            ttl = DEFAULT_WARM_SESSION_TTL_MIN
        bcfg["warm_session_ttl_min"] = ttl
    cfg["priority"] = _resolve_priority(raw.get("priority"), cfg["backends"])
    limits = cfg.get("limits")
    if not isinstance(limits, dict):
        limits = {}
        cfg["limits"] = limits

    idle = _coerce_int(limits.get("idle_timeout_sec"))
    if idle is None or (idle != 0 and not (15 <= idle <= 600)):
        idle = DEFAULT_IDLE_TIMEOUT_SEC
    limits["idle_timeout_sec"] = idle

    hard = _coerce_int(limits.get("default_timeout_sec"))
    raw_limits = raw.get("limits") if isinstance(raw.get("limits"), dict) else {}
    if "default_timeout_sec" in raw_limits and (
        hard is None or not (hard == 0 or 30 <= hard <= 3600)
    ):
        raise TurnoutError(
            "CONFIG_INVALID",
            "config.json 中 limits.default_timeout_sec 必须为 0 或 30..3600。",
            {"path": str(path)},
        )
    if hard is None or not (hard == 0 or 30 <= hard <= 3600):
        hard = DEFAULT_HARD_TIMEOUT_SEC
    limits["default_timeout_sec"] = hard

    steps = _coerce_int(limits.get("max_steps"))
    if steps is None or not (0 <= steps <= 500):
        steps = DEFAULT_MAX_STEPS
    limits["max_steps"] = steps
    preamble = limits.get("headless_preamble")
    limits["headless_preamble"] = preamble if isinstance(preamble, bool) else DEFAULT_HEADLESS_PREAMBLE
    worktree_base = limits.get("worktree_base")
    limits["worktree_base"] = worktree_base if worktree_base in VALID_WORKTREE_BASES else DEFAULT_WORKTREE_BASE

    if cfg.get("dispatch_mode") not in VALID_DISPATCH_MODES:
        cfg["dispatch_mode"] = DEFAULT_CONFIG["dispatch_mode"]
    if cfg.get("delegation_level") not in VALID_DELEGATION_LEVELS:
        cfg["delegation_level"] = DEFAULT_CONFIG["delegation_level"]
    if cfg.get("view_mode") not in VALID_VIEW_MODES:
        cfg["view_mode"] = DEFAULT_CONFIG["view_mode"]
    if cfg.get("apply_policy") not in VALID_APPLY_POLICIES:
        cfg["apply_policy"] = DEFAULT_CONFIG["apply_policy"]
    if cfg.get("acceptance_policy") not in VALID_ACCEPTANCE_POLICIES:
        cfg["acceptance_policy"] = DEFAULT_ACCEPTANCE_POLICY
    cfg["swarm"] = normalize_swarm_config(raw.get("swarm"))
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
    swarm_intensity: str | None = None,
    acceptance_policy: str | None = None,
) -> dict[str, Any]:
    ddir = data_dir or get_data_dir()
    with require_file_lock(ddir / "locks" / "config.lock", timeout_sec=10.0, resource_label="config.json"):
        cfg, _, path = load_config(ddir)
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
        if swarm_intensity is not None:
            if not isinstance(swarm_intensity, str) or swarm_intensity not in VALID_SWARM_INTENSITIES:
                raise TurnoutError("INVALID_ARGUMENT", f"不支持的 swarm_intensity：{swarm_intensity}")
            cur_swarm = normalize_swarm_config(cfg.get("swarm"))
            cur_swarm["intensity"] = swarm_intensity
            if swarm_intensity != "off":
                cur_swarm["max_concurrency"] = SWARM_INTENSITY_DEFAULTS[swarm_intensity]
            cfg["swarm"] = cur_swarm
        if acceptance_policy is not None:
            if not isinstance(acceptance_policy, str) or acceptance_policy not in VALID_ACCEPTANCE_POLICIES:
                raise TurnoutError("INVALID_ARGUMENT", f"不支持的 acceptance_policy：{acceptance_policy}")
            cfg["acceptance_policy"] = acceptance_policy
        save_config(cfg, ddir)
        return {
            "dispatch_mode": cfg["dispatch_mode"],
            "delegation_level": cfg["delegation_level"],
            "view_mode": cfg["view_mode"],
            "apply_policy": cfg.get("apply_policy", "review"),
            "acceptance_policy": cfg.get("acceptance_policy", DEFAULT_ACCEPTANCE_POLICY),
            "swarm": cfg["swarm"],
            "config_path": str(path),
            "rules_sync": "skipped_pending_poc",
        }


def _wrapper_source_candidates(resolved: Path) -> list[Path]:
    candidates: list[Path] = []
    if resolved.suffix.lower() in _WRAPPER_SOURCE_SUFFIXES:
        candidates.append(resolved)
    for suffix in _WRAPPER_SOURCE_SUFFIXES:
        sibling = resolved.with_suffix(suffix)
        if sibling not in candidates:
            candidates.append(sibling)
    return candidates


def _find_native_node(wrapper_dir: Path) -> Path | None:
    local_node = wrapper_dir / "node.exe"
    if local_node.exists():
        return local_node
    found = shutil.which("node")
    if not found:
        return None
    node_path = Path(found)
    if node_path.suffix.lower() in _SCRIPT_WRAPPER_SUFFIXES:
        return None
    if not node_path.exists():
        return None
    return node_path


def resolve_executable_argv(command: str) -> tuple[list[str] | None, str | None]:
    """Resolve a CLI command to a native argv prefix, safely unwrapping Windows shims."""
    if not command or not command.strip():
        return None, "命令未配置"
    found = shutil.which(command)
    if not found:
        return None, f"未在 PATH 中找到命令：{command}"
    resolved = Path(found)
    if os.name == "nt" and resolved.suffix.lower() in _SCRIPT_WRAPPER_SUFFIXES:
        for source in _wrapper_source_candidates(resolved):
            if not source.exists():
                continue
            try:
                content = source.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            exe_match = _CMD_EXE_RE.search(content)
            if exe_match:
                rel_exe = exe_match.group(1).replace("\\", os.sep)
                native_exe = (source.parent / rel_exe).resolve()
                if native_exe.exists():
                    return [str(native_exe)], None
            node_match = _NPM_NODE_SHIM_RE.search(content)
            if node_match:
                rel_js = node_match.group(1).replace("\\", os.sep)
                entry_js = (source.parent / rel_js).resolve()
                node_exe = _find_native_node(source.parent)
                if entry_js.exists() and node_exe is not None:
                    return [str(node_exe.resolve()), str(entry_js)], None
        return None, f"拒绝执行无法安全解包的 Windows 脚本包装器：{resolved}"
    return [str(resolved)], None


def resolve_executable(command: str) -> tuple[str | None, str | None]:
    """Resolve a CLI command cleanly, unwrapping Windows npm .cmd shims to native .exe."""
    argv, reason = resolve_executable_argv(command)
    if argv is None:
        return None, reason
    return argv[0], None


def save_backend_settings(
    backend: str | None = None,
    enabled: bool | None = None,
    default_backend: str | None = None,
    cheap_model: str | None = None,
    strong_model: str | None = None,
    mode_options: dict[str, Any] | None = None,
    routing: dict[str, Any] | None = None,
    data_dir: Path | None = None,
    default_model: str | None = None,
    limits: dict[str, Any] | None = None,
    swarm: dict[str, Any] | None = None,
    warm_session_ttl_min: int | None = None,
) -> dict[str, Any]:
    """Update non-secret backend settings in config.json under the config lock."""
    ddir = data_dir or get_data_dir()
    with require_file_lock(ddir / "locks" / "config.lock", timeout_sec=10.0, resource_label="config.json"):
        return _save_backend_settings_locked(
            backend=backend,
            enabled=enabled,
            default_backend=default_backend,
            cheap_model=cheap_model,
            strong_model=strong_model,
            mode_options=mode_options,
            routing=routing,
            data_dir=ddir,
            default_model=default_model,
            limits=limits,
            swarm=swarm,
            warm_session_ttl_min=warm_session_ttl_min,
        )


def _save_backend_settings_locked(
    backend: str | None = None,
    enabled: bool | None = None,
    default_backend: str | None = None,
    cheap_model: str | None = None,
    strong_model: str | None = None,
    mode_options: dict[str, Any] | None = None,
    routing: dict[str, Any] | None = None,
    data_dir: Path | None = None,
    default_model: str | None = None,
    limits: dict[str, Any] | None = None,
    swarm: dict[str, Any] | None = None,
    warm_session_ttl_min: int | None = None,
) -> dict[str, Any]:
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
        cur_routing = cfg.setdefault("routing", copy.deepcopy(DEFAULT_ROUTING))
        if not isinstance(cur_routing, dict):
            cur_routing = copy.deepcopy(DEFAULT_ROUTING)
            cfg["routing"] = cur_routing
        for slot, target in routing.items():
            if slot not in VALID_ROUTING_SLOTS:
                raise TurnoutError("INVALID_ARGUMENT", f"不支持的路由槽位：{slot}")
            default_b = "follow_cheap" if slot == "ro" else "auto"
            if isinstance(target, dict):
                bval = str(target.get("backend") or default_b).strip() or default_b
                mval = str(target.get("model") or "").strip()
            elif isinstance(target, str):
                bval = target.strip() or default_b
                mval = ""
            else:
                raise TurnoutError("INVALID_ARGUMENT", f"不支持的路由值：{slot}={target!r}")
            valid_specials = ("auto", "follow_cheap") if slot == "ro" else ("auto",)
            if bval not in valid_specials and bval not in backends:
                raise TurnoutError("INVALID_ARGUMENT", f"未知路由后端：{bval}")
            if slot == "ro" and bval == "follow_cheap":
                mval = ""
            cur_routing[slot] = {"backend": bval, "model": mval}

    if limits is not None:
        if not isinstance(limits, dict):
            raise TurnoutError("INVALID_ARGUMENT", "limits 必须为对象。")
        allowed = {"idle_timeout_sec", "default_timeout_sec", "max_steps", "headless_preamble", "worktree_base"}
        for key in limits:
            if key not in allowed:
                raise TurnoutError("INVALID_ARGUMENT", f"不支持的 limits 项：{key}")
        cur_limits = cfg.setdefault("limits", {})
        if not isinstance(cur_limits, dict):
            cur_limits = {}
            cfg["limits"] = cur_limits
        if "idle_timeout_sec" in limits:
            val = limits["idle_timeout_sec"]
            if isinstance(val, bool) or not isinstance(val, int):
                raise TurnoutError("INVALID_ARGUMENT", "idle_timeout_sec 必须为整数。")
            if val != 0 and not (15 <= val <= 600):
                raise TurnoutError("INVALID_ARGUMENT", "idle_timeout_sec 必须为 0 或 15..600。")
            cur_limits["idle_timeout_sec"] = val
        if "default_timeout_sec" in limits:
            val = limits["default_timeout_sec"]
            if isinstance(val, bool) or not isinstance(val, int):
                raise TurnoutError("CONFIG_INVALID", "default_timeout_sec 必须为整数。")
            if val != 0 and not (30 <= val <= 3600):
                raise TurnoutError("CONFIG_INVALID", "default_timeout_sec 必须为 0 或 30..3600。")
            cur_limits["default_timeout_sec"] = val
        if "max_steps" in limits:
            val = limits["max_steps"]
            if isinstance(val, bool) or not isinstance(val, int):
                raise TurnoutError("INVALID_ARGUMENT", "max_steps 必须为整数。")
            if not (0 <= val <= 500):
                raise TurnoutError("INVALID_ARGUMENT", "max_steps 必须为 0..500。")
            cur_limits["max_steps"] = val
        if "headless_preamble" in limits:
            val = limits["headless_preamble"]
            if not isinstance(val, bool):
                raise TurnoutError("INVALID_ARGUMENT", "headless_preamble 必须为布尔值。")
            cur_limits["headless_preamble"] = val
        if "worktree_base" in limits:
            val = limits["worktree_base"]
            if not isinstance(val, str) or val not in VALID_WORKTREE_BASES:
                raise TurnoutError("INVALID_ARGUMENT", f"不支持的 worktree_base：{val}")
            cur_limits["worktree_base"] = val
        consistency_warnings = validate_limits_consistency(cur_limits)
        if consistency_warnings:
            raise TurnoutError("CONFIG_INVALID", consistency_warnings[0])

    if swarm is not None:
        if not isinstance(swarm, dict):
            raise TurnoutError("INVALID_ARGUMENT", "swarm 必须为对象。")
        allowed_swarm = {"intensity", "max_concurrency", "strict_file_lock"}
        for key in swarm:
            if key not in allowed_swarm:
                raise TurnoutError("INVALID_ARGUMENT", f"不支持的 swarm 项：{key}")
        cur_swarm = normalize_swarm_config(cfg.get("swarm"))
        previous_intensity = cur_swarm["intensity"]
        merged_swarm = {**cur_swarm, **swarm}
        cfg["swarm"] = validate_swarm_config(merged_swarm, strict=True)
        if (
            "intensity" in swarm
            and cfg["swarm"]["intensity"] != previous_intensity
            and cfg["swarm"]["intensity"] != "off"
            and "max_concurrency" not in swarm
        ):
            cfg["swarm"]["max_concurrency"] = SWARM_INTENSITY_DEFAULTS[cfg["swarm"]["intensity"]]

    if backend is not None:
        bcfg = backends.get(backend)
        if not isinstance(bcfg, dict):
            raise TurnoutError("INVALID_ARGUMENT", f"未找到后端配置：{backend}")
        if enabled is not None:
            bcfg["enabled"] = bool(enabled)
        if default_model is not None:
            bcfg["default_model"] = str(default_model).strip()
        models = bcfg.setdefault("models", {"cheap": "", "strong": ""})
        if cheap_model is not None:
            models["cheap"] = str(cheap_model).strip()
        if strong_model is not None:
            models["strong"] = str(strong_model).strip()
        if warm_session_ttl_min is not None:
            if (
                isinstance(warm_session_ttl_min, bool)
                or not isinstance(warm_session_ttl_min, int)
                or not (MIN_WARM_SESSION_TTL_MIN <= warm_session_ttl_min <= MAX_WARM_SESSION_TTL_MIN)
            ):
                raise TurnoutError(
                    "INVALID_ARGUMENT",
                    f"warm_session_ttl_min must be an integer between {MIN_WARM_SESSION_TTL_MIN} and {MAX_WARM_SESSION_TTL_MIN}",
                )
            bcfg["warm_session_ttl_min"] = int(warm_session_ttl_min)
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
        "routing": normalize_routing(cfg.get("routing")),
        "limits": {
            "idle_timeout_sec": int(cfg.get("limits", {}).get("idle_timeout_sec", DEFAULT_IDLE_TIMEOUT_SEC)),
            "default_timeout_sec": int(cfg.get("limits", {}).get("default_timeout_sec", DEFAULT_HARD_TIMEOUT_SEC)),
            "max_steps": int(cfg.get("limits", {}).get("max_steps", DEFAULT_MAX_STEPS)),
            "headless_preamble": bool(cfg.get("limits", {}).get("headless_preamble", DEFAULT_HEADLESS_PREAMBLE)),
            "worktree_base": str(cfg.get("limits", {}).get("worktree_base", DEFAULT_WORKTREE_BASE)),
        },
        "swarm": cfg["swarm"],
        "backends": probe_backends(cfg, data_dir=data_dir),
        "secrets": secret_status(data_dir=data_dir),
        "secret_slots": list_secret_slots(data_dir=data_dir),
    }


def resolve_default_models_backend(cfg: dict[str, Any] | None = None) -> str:
    """Resolve the backend used for model discovery without hardcoding a backend name."""
    if cfg is None:
        cfg, _, _ = load_config()
    backends = cfg.get("backends") if isinstance(cfg, dict) else None
    if not isinstance(backends, dict):
        backends = {}
    default = str(cfg.get("default_backend") or "").strip() if isinstance(cfg, dict) else ""
    if default and default.lower() != "auto" and isinstance(backends.get(default), dict):
        return default
    for name, bcfg in backends.items():
        if not isinstance(bcfg, dict) or not bool(bcfg.get("enabled", False)):
            continue
        exe_path, _ = resolve_executable(str(bcfg.get("command", "") or "").strip())
        if exe_path is None:
            continue
        return str(name)
    for name, bcfg in backends.items():
        if not isinstance(bcfg, dict):
            continue
        exe_path, _ = resolve_executable(str(bcfg.get("command", "") or "").strip())
        if exe_path is not None:
            return str(name)
    for name in backends.keys():
        return str(name)
    try:
        from server.adapters import registered_adapter_types

        adapter_types = registered_adapter_types()
        if adapter_types:
            return str(adapter_types[0])
    except Exception:
        pass
    raise TurnoutError("NO_BACKEND_AVAILABLE", "未找到可用后端配置。")


def list_backend_models(backend: str | None = None, data_dir: Path | None = None) -> dict[str, Any]:
    """Discover available models for a backend CLI without exposing secrets."""
    from server.adapters import list_models_for_backend

    cfg, _, _ = load_config(data_dir)
    raw_backend = str(backend).strip() if backend is not None else ""
    if not raw_backend or raw_backend.lower() == "auto":
        raw_backend = resolve_default_models_backend(cfg)
    backend = raw_backend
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
                "default_model": str(bcfg.get("default_model") or models.get("cheap") or models.get("strong") or "").strip(),
                "mode_options": {k: bcfg[k] for k in option_keys if k in bcfg},
                "warm_session_ttl_min": get_backend_warm_session_ttl_min(cfg, name),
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
        "SYSTEMDRIVE",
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
        if not is_forbidden_env_key(k) and v:
            env[k] = v
    # Fallback to process environment for declared env_passthrough keys not overridden by vault
    for k in _normalize_env_passthrough(bcfg.get("env_passthrough")):
        if k in env or is_forbidden_env_key(k):
            continue
        if k in os.environ:
            env[k] = os.environ[k]
    env[RECURSION_DEPTH_ENV] = str(get_recursion_depth() + 1)
    return env


def _normalize_env_passthrough(raw: Any) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
        raise TurnoutError("CONFIG_INVALID", "env_passthrough 必须为字符串列表。")
    return [item.strip() for item in raw if item.strip()]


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
    lim = cfg.get("limits") or {}
    policy = (
        MANUAL_DISPATCH_POLICY
        if cfg["dispatch_mode"] == "manual"
        else DELEGATION_LEVEL_POLICIES.get(level, DELEGATION_LEVEL_POLICIES["balanced"])
    )
    return {
        "dispatch_mode": cfg["dispatch_mode"],
        "delegation_level": level,
        "delegation_policy": policy,
        "view_mode": cfg["view_mode"],
        "apply_policy": cfg.get("apply_policy", "review"),
        "acceptance_policy": cfg.get("acceptance_policy", DEFAULT_ACCEPTANCE_POLICY),
        "routing": normalize_routing(cfg.get("routing")),
        "swarm": normalize_swarm_config(cfg.get("swarm")),
        "limits": {
            "idle_timeout_sec": int(lim.get("idle_timeout_sec", DEFAULT_IDLE_TIMEOUT_SEC)),
            "default_timeout_sec": int(lim.get("default_timeout_sec", DEFAULT_HARD_TIMEOUT_SEC)),
            "max_steps": int(lim.get("max_steps", DEFAULT_MAX_STEPS)),
            "headless_preamble": bool(lim.get("headless_preamble", DEFAULT_HEADLESS_PREAMBLE)),
            "worktree_base": str(lim.get("worktree_base", DEFAULT_WORKTREE_BASE)),
        },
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
    FORBIDDEN_ENV_KEYS,
    FORBIDDEN_ENV_PREFIXES,
    activate_secret_slot,
    add_secret_slot,
    clear_secret,
    delete_secret_slot,
    is_forbidden_env_key,
    list_secret_slots,
    load_secrets,
    secret_status,
    secrets_env_path,
    secrets_vault_path,
    set_secret,
    update_secret_slot,
)
