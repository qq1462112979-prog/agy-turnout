"""Local multi-slot & custom-env secret vault (zero-echo, thread-safe, auto-synced to .env).

Single Source of Truth: `${PLUGIN_DATA}/secrets_vault.json`.
- Supports multiple relay slots per `(backend, env_key)` with instant active-slot switching.
- Supports custom uppercase API-key environment variable names (with strict OS-env denylist).
- Auto-migrates legacy `${PLUGIN_DATA}/.env` on first read and keeps `.env` synced with active values.
- Never echoes raw secret values in any public summary, error message, or log.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from server.file_lock import read_text_with_retry, require_file_lock

FORBIDDEN_ENV_KEYS = frozenset(
    {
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
        "PYTHONPATH",
        "PYTHONHOME",
        "PYTHONSTARTUP",
        "PYTHONWARNINGS",
        "NODE_OPTIONS",
        "NODE_PATH",
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
        "DYLD_INSERT_LIBRARIES",
        "DYLD_LIBRARY_PATH",
        "BASH_ENV",
        "ENV",
        "GIT_SSH_COMMAND",
        "GIT_SSH",
        "GIT_ASKPASS",
        "GIT_CONFIG_GLOBAL",
        "GIT_CONFIG_SYSTEM",
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_PARAMETERS",
        "GIT_EXTERNAL_DIFF",
        "GIT_PROXY_COMMAND",
        "GIT_PAGER",
        "GIT_EDITOR",
        "GIT_SEQUENCE_EDITOR",
        "GIT_EXEC_PATH",
        "GIT_TEMPLATE_DIR",
        "GIT_SSL_CAINFO",
        "PAGER",
        "EDITOR",
        "VISUAL",
        "SSH_ASKPASS",
        "SSL_CERT_DIR",
        "CURL_CA_BUNDLE",
        "REQUESTS_CA_BUNDLE",
        "SSLKEYLOGFILE",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
        "SSL_CERT_FILE",
        "NODE_EXTRA_CA_CERTS",
        "TURNOUT_DATA_DIR",
        "TURNOUT_PLUGIN_DATA",
        "CLAUDE_PLUGIN_DATA",
        "AGY_PLUGIN_DATA",
        "SHELL",
        "TERM",
        "LANG",
        "LC_ALL",
    }
)
FORBIDDEN_ENV_PREFIXES = (
    "AGY_TURNOUT_",
    "TURNOUT_",
    "LD_",
    "DYLD_",
    "GIT_CONFIG_",
    "GIT_CONFIG_KEY_",
    "GIT_CONFIG_VALUE_",
)

_ENV_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
_BACKEND_SCOPE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_SLOT_ID_RE = re.compile(r"^sec_[a-f0-9]{8,16}$")
_VAULT_LOCK = threading.RLock()


def _config():
    """Lazy import server.config to avoid a circular import at module load time."""
    from server import config as config_module

    return config_module


def _resolve_data_dir(data_dir: Path | None) -> Path:
    return Path(data_dir) if data_dir is not None else Path(_config().get_data_dir())


@contextmanager
def _vault_guard(data_dir: Path | None = None):
    """Serialize vault mutations across processes and threads."""
    ddir = _resolve_data_dir(data_dir)
    with require_file_lock(
        ddir / "locks" / "secrets.lock",
        timeout_sec=10.0,
        resource_label="secrets_vault",
    ):
        with _VAULT_LOCK:
            yield


def is_forbidden_env_key(key: str) -> bool:
    clean = str(key or "").strip().upper()
    if not clean:
        return False
    if clean in FORBIDDEN_ENV_KEYS:
        return True
    return any(clean.startswith(prefix) for prefix in FORBIDDEN_ENV_PREFIXES)


def secrets_env_path(data_dir: Path | None = None) -> Path:
    return (data_dir or _config().get_data_dir()) / ".env"


def secrets_vault_path(data_dir: Path | None = None) -> Path:
    return (data_dir or _config().get_data_dir()) / "secrets_vault.json"


def allowed_secret_keys() -> frozenset[str]:
    try:
        from server.adapters import get_allowed_secret_keys
    except (ImportError, AttributeError) as exc:
        sys.stderr.write(f"[agy-turnout] 无法加载适配器注册表，允许的凭据键集合降级为空：{exc}\n")
        return frozenset()
    return get_allowed_secret_keys()


def _infer_backend_for_env_key(env_key: str) -> str:
    try:
        from server.adapters import infer_backend_for_secret_key
    except (ImportError, AttributeError) as exc:
        raise _config().TurnoutError(
            "ADAPTER_ERROR",
            f"无法加载适配器注册表以推断凭据 {env_key} 的后端作用域：{exc}",
        ) from exc
    try:
        inferred = infer_backend_for_secret_key(env_key)
    except Exception as exc:
        raise _config().TurnoutError(
            "ADAPTER_ERROR",
            f"推断凭据 {env_key} 的后端作用域失败：{exc}",
        ) from exc
    clean = str(inferred or "").strip().lower()
    return clean or "*"


def validate_secret_key(key: str, *, allow_custom: bool = True) -> str:
    clean = str(key or "").strip().upper()
    if not _ENV_KEY_RE.match(clean):
        raise _config().TurnoutError(
            "INVALID_ARGUMENT",
            f"凭据环境变量名格式不合法：{key}（仅限大写字母、数字与下划线，如 OPENAI_API_KEY）",
        )
    if is_forbidden_env_key(clean):
        raise _config().TurnoutError("INVALID_ARGUMENT", f"禁止将系统/宿主关键环境变量用作凭据键名：{clean}")
    if not allow_custom:
        allowed = allowed_secret_keys()
        if clean not in allowed:
            raise _config().TurnoutError(
                "INVALID_ARGUMENT",
                f"不支持的凭据键名：{key}（目前支持：{', '.join(sorted(allowed))}）",
            )
    return clean


def validate_env_key(key: str, *, allow_custom: bool = True) -> str:
    """Validate a credential/vault environment variable key against the OS-env denylist."""
    return validate_secret_key(key, allow_custom=allow_custom)


def _normalize_backend_scope(backend: str | None, env_key: str) -> str:
    raw = str(backend or "").strip().lower()
    if not raw:
        return _infer_backend_for_env_key(env_key)
    if raw == "*":
        return "*"
    if not _BACKEND_SCOPE_RE.match(raw):
        raise _config().TurnoutError("INVALID_ARGUMENT", f"非法的后端作用域：{backend}")
    return raw


def _validate_secret_value(value: str, *, empty_msg: str = "密钥值不能为空。") -> str:
    clean_val = str(value or "").strip()
    if not clean_val:
        raise _config().TurnoutError("INVALID_ARGUMENT", empty_msg)
    if "\n" in clean_val or "\r" in clean_val:
        raise _config().TurnoutError("INVALID_ARGUMENT", "密钥值不能包含换行符。")
    return clean_val


def _read_legacy_env(data_dir: Path | None = None) -> dict[str, str]:
    path = secrets_env_path(data_dir)
    if not path.exists():
        return {}
    secrets_map: dict[str, str] = {}
    try:
        raw_text = read_text_with_retry(path)
    except (OSError, UnicodeDecodeError):
        return {}
    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        key = k.strip().upper()
        if not _ENV_KEY_RE.match(key) or is_forbidden_env_key(key):
            continue
        val = v.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if val:
            secrets_map[key] = val
    return secrets_map


def _write_env_file(secrets_map: dict[str, str], data_dir: Path | None = None) -> Path:
    path = secrets_env_path(data_dir)
    lines = ["# Managed by agy-turnout (local only; never commit or share)"]
    for k in sorted(secrets_map):
        val = secrets_map[k].replace("\r", "").replace("\n", "")
        if val:
            lines.append(f"{k}={val}")
    _config().atomic_write_text(path, "\n".join(lines) + "\n")
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return path


def _parse_slot_timestamp(item: dict[str, Any], field: str, fallback: float) -> float:
    if field not in item or item.get(field) is None:
        return fallback
    raw_ts = item.get(field)
    if raw_ts is None:
        return fallback
    if isinstance(raw_ts, bool):
        raise ValueError("boolean timestamp is invalid")
    ts = float(raw_ts)
    if not math.isfinite(ts):
        raise ValueError("non-finite timestamp is invalid")
    return ts


def _load_vault_slots(data_dir: Path | None = None) -> list[dict[str, Any]]:
    vpath = secrets_vault_path(data_dir)
    if vpath.exists():
        try:
            raw = json.loads(read_text_with_retry(vpath))
        except (OSError, ValueError) as exc:
            backup = _backup_corrupt_vault(vpath)
            raise _config().TurnoutError(
                "CONFIG_INVALID",
                f"secrets_vault.json 解析失败，已保留备份以避免覆盖丢失槽位：{exc}",
                {"path": str(vpath), "backup": str(backup)},
            ) from exc
        if not isinstance(raw, dict) or not isinstance(raw.get("slots"), list):
            backup = _backup_corrupt_vault(vpath)
            raise _config().TurnoutError(
                "CONFIG_INVALID",
                "secrets_vault.json 结构无效（需为包含 slots 列表的 JSON 对象），已保留备份以避免覆盖丢失槽位。",
                {"path": str(vpath), "backup": str(backup)},
            )
        cleaned: list[dict[str, Any]] = []
        now_default = time.time()
        try:
            for index, item in enumerate(raw["slots"], start=1):
                if not isinstance(item, dict):
                    raise ValueError(f"slot #{index} is not an object")
                sid_raw = item.get("id")
                env_raw = item.get("env_key")
                val_raw = item.get("value")
                sid = str(sid_raw).strip() if sid_raw is not None else ""
                env_key = str(env_raw).strip().upper() if env_raw is not None else ""
                val = str(val_raw).strip() if val_raw is not None else ""
                if not sid or not env_key or not val:
                    raise ValueError(f"slot #{index} is missing required fields")
                if not _ENV_KEY_RE.match(env_key) or is_forbidden_env_key(env_key):
                    continue
                active_raw = item.get("active", False)
                if not isinstance(active_raw, bool):
                    raise ValueError(f"slot #{index} has invalid active flag")
                created_at = _parse_slot_timestamp(item, "created_at", now_default)
                updated_at = _parse_slot_timestamp(item, "updated_at", now_default)
                cleaned.append(
                    {
                        "id": sid,
                        "backend": str(item.get("backend") or _infer_backend_for_env_key(env_key)).strip().lower()
                        or "*",
                        "env_key": env_key,
                        "label": str(item.get("label") or "密钥 1").strip()[:40] or "密钥 1",
                        "value": val,
                        "active": active_raw,
                        "created_at": created_at,
                        "updated_at": updated_at,
                    }
                )
        except (TypeError, ValueError, OverflowError) as exc:
            backup = _backup_corrupt_vault(vpath)
            raise _config().TurnoutError(
                "CONFIG_INVALID",
                "secrets_vault.json 槽位字段语义无效，已保留备份以避免覆盖丢失槽位。",
                {"path": str(vpath), "backup": str(backup)},
            ) from exc
        return cleaned

    legacy = _read_legacy_env(data_dir)
    if not legacy:
        return []
    now = time.time()
    migrated: list[dict[str, Any]] = []
    for k, v in sorted(legacy.items()):
        try:
            backend = _infer_backend_for_env_key(k)
        except _config().TurnoutError as exc:
            raise _config().TurnoutError(
                "ADAPTER_ERROR",
                f"旧版 .env 凭据迁移中止：无法推断凭据 {k} 的后端作用域（{exc}）；"
                "未修改 .env 或 vault，将在下次读取时重试迁移。",
            ) from exc
        migrated.append(
            {
                "id": f"sec_{uuid.uuid4().hex[:8]}",
                "backend": backend,
                "env_key": k,
                "label": "密钥 1",
                "value": v,
                "active": True,
                "created_at": now,
                "updated_at": now,
            }
        )
    _save_vault_slots(migrated, data_dir)
    return migrated


def _backup_corrupt_vault(vpath: Path) -> Path:
    stamp = f"{time.strftime('%Y%m%dT%H%M%S', time.gmtime())}-{time.time_ns()}"
    backup = vpath.with_name(f"{vpath.name}.corrupt.{stamp}")
    counter = 1
    while backup.exists():
        backup = vpath.with_name(f"{vpath.name}.corrupt.{stamp}-{counter}")
        counter += 1
    try:
        shutil.copyfile(vpath, backup)
        if os.name != "nt":
            try:
                os.chmod(backup, 0o600)
            except OSError:
                pass
    except OSError:
        pass
    return backup


def _save_vault_slots(slots: list[dict[str, Any]], data_dir: Path | None = None) -> Path:
    vpath = secrets_vault_path(data_dir)
    previously_existed = vpath.exists()
    previous_text: str | None = None
    if previously_existed:
        try:
            previous_text = read_text_with_retry(vpath)
        except OSError as exc:
            raise _config().TurnoutError(
                "IO_ERROR",
                f"读取 secrets_vault.json 快照失败，已中止保存：{exc}",
                {"path": str(vpath)},
            ) from exc
    _config().atomic_write_json(vpath, {"version": 1, "slots": slots})
    if os.name != "nt":
        try:
            os.chmod(vpath, 0o600)
        except OSError:
            pass
    active_env: dict[str, str] = {}
    for s in slots:
        if s.get("active") and s.get("env_key") and s.get("value"):
            active_env[str(s["env_key"])] = str(s["value"])
    try:
        _write_env_file(active_env, data_dir)
    except Exception as exc:
        try:
            if previously_existed and previous_text is not None:
                _config().atomic_write_text(vpath, previous_text)
                if os.name != "nt":
                    try:
                        os.chmod(vpath, 0o600)
                    except OSError:
                        pass
            elif not previously_existed:
                try:
                    vpath.unlink()
                except OSError:
                    pass
        except OSError:
            pass
        raise _config().TurnoutError(
            "IO_ERROR",
            f"同步 .env 失败，已回滚 secrets_vault.json：{exc}",
            {"path": str(vpath)},
        ) from exc
    return vpath


def _public_slot(slot: dict[str, Any]) -> dict[str, Any]:
    """Return safe, zero-echo slot metadata (never exposes secret value characters)."""
    return {
        "id": slot["id"],
        "backend": slot["backend"],
        "env_key": slot["env_key"],
        "label": slot["label"],
        "active": bool(slot["active"]),
        "configured": True,
        "source": "vault",
        "updated_at": slot.get("updated_at"),
    }


def _slots_configure_key(slots: list[dict[str, Any]], env_key: str, backend: str | None = None) -> bool:
    target = str(backend or "").strip().lower()
    for slot in slots:
        if not slot.get("active") or slot.get("env_key") != env_key:
            continue
        slot_backend = str(slot.get("backend") or "")
        if not target or slot_backend in (target, "*"):
            return True
    return False


def load_secrets(data_dir: Path | None = None, backend: str | None = None) -> dict[str, str]:
    with _vault_guard(data_dir):
        vault_exists = secrets_vault_path(data_dir).exists()
        slots = _load_vault_slots(data_dir)
        if not slots:
            if vault_exists:
                return {}
            return _read_legacy_env(data_dir)
    target_backend = str(backend or "").strip().lower()
    secrets_map: dict[str, str] = {}
    if target_backend:
        for s in slots:
            if s.get("active") and s.get("backend") == "*":
                secrets_map[s["env_key"]] = s["value"]
        for s in slots:
            if s.get("active") and s.get("backend") == target_backend:
                secrets_map[s["env_key"]] = s["value"]
    else:
        for s in slots:
            if s.get("active"):
                secrets_map[s["env_key"]] = s["value"]
    return secrets_map


def list_secret_slots(backend: str | None = None, data_dir: Path | None = None) -> list[dict[str, Any]]:
    with _vault_guard(data_dir):
        slots = _load_vault_slots(data_dir)
    target_backend = str(backend or "").strip().lower()
    return [
        _public_slot(s)
        for s in slots
        if not target_backend or s["backend"] in (target_backend, "*")
    ]


def add_secret_slot(
    env_key: str,
    value: str,
    *,
    backend: str | None = None,
    label: str = "",
    activate: bool = True,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    clean_key = validate_secret_key(env_key, allow_custom=True)
    clean_val = _validate_secret_value(value)
    scope = _normalize_backend_scope(backend, clean_key)
    with _vault_guard(data_dir):
        slots = _load_vault_slots(data_dir)
        siblings = [s for s in slots if s["backend"] == scope and s["env_key"] == clean_key]
        clean_label = str(label or "").strip()[:40] or f"密钥 {len(siblings) + 1}"
        should_activate = bool(activate) or not any(s.get("active") for s in siblings)
        if should_activate:
            for s in siblings:
                s["active"] = False
        now = time.time()
        new_slot: dict[str, Any] = {
            "id": f"sec_{uuid.uuid4().hex[:8]}",
            "backend": scope,
            "env_key": clean_key,
            "label": clean_label,
            "value": clean_val,
            "active": should_activate,
            "created_at": now,
            "updated_at": now,
        }
        slots.append(new_slot)
        _save_vault_slots(slots, data_dir)
        return _public_slot(new_slot)


def update_secret_slot(
    slot_id: str,
    *,
    value: str | None = None,
    label: str | None = None,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    sid = str(slot_id or "").strip()
    if not _SLOT_ID_RE.match(sid):
        raise _config().TurnoutError("INVALID_ARGUMENT", f"非法的凭据槽位 ID：{slot_id}")
    with _vault_guard(data_dir):
        slots = _load_vault_slots(data_dir)
        target = next((s for s in slots if s["id"] == sid), None)
        if target is None:
            raise _config().TurnoutError("INVALID_ARGUMENT", f"未找到凭据槽位：{sid}")
        if value is not None:
            target["value"] = _validate_secret_value(value, empty_msg="密钥值不能为空；如需删除请使用删除操作。")
        if label is not None:
            clean_label = str(label).strip()[:40]
            if clean_label:
                target["label"] = clean_label
        target["updated_at"] = time.time()
        _save_vault_slots(slots, data_dir)
        return _public_slot(target)


def activate_secret_slot(slot_id: str, data_dir: Path | None = None) -> dict[str, Any]:
    sid = str(slot_id or "").strip()
    if not _SLOT_ID_RE.match(sid):
        raise _config().TurnoutError("INVALID_ARGUMENT", f"非法的凭据槽位 ID：{slot_id}")
    with _vault_guard(data_dir):
        slots = _load_vault_slots(data_dir)
        target = next((s for s in slots if s["id"] == sid), None)
        if target is None:
            raise _config().TurnoutError("INVALID_ARGUMENT", f"未找到凭据槽位：{sid}")
        for s in slots:
            if s["backend"] == target["backend"] and s["env_key"] == target["env_key"]:
                s["active"] = s["id"] == sid
        target["updated_at"] = time.time()
        _save_vault_slots(slots, data_dir)
        return _public_slot(target)


def delete_secret_slot(slot_id: str, data_dir: Path | None = None) -> dict[str, Any]:
    sid = str(slot_id or "").strip()
    if not _SLOT_ID_RE.match(sid):
        raise _config().TurnoutError("INVALID_ARGUMENT", f"非法的凭据槽位 ID：{slot_id}")
    with _vault_guard(data_dir):
        slots = _load_vault_slots(data_dir)
        target = next((s for s in slots if s["id"] == sid), None)
        if target is None:
            raise _config().TurnoutError("INVALID_ARGUMENT", f"未找到凭据槽位：{sid}")
        was_active = bool(target.get("active"))
        remaining = [s for s in slots if s["id"] != sid]
        if was_active:
            siblings = [
                s
                for s in remaining
                if s["backend"] == target["backend"] and s["env_key"] == target["env_key"]
            ]
            if siblings:
                siblings[-1]["active"] = True
        _save_vault_slots(remaining, data_dir)
        still_active = _slots_configure_key(remaining, target["env_key"], target["backend"])
        return {
            "deleted_id": sid,
            "env_key": target["env_key"],
            "backend": target["backend"],
            "configured": bool(still_active or os.environ.get(target["env_key"])),
        }


def set_secret(key: str, value: str, data_dir: Path | None = None, backend: str | None = None) -> dict[str, Any]:
    clean_key = validate_secret_key(key, allow_custom=True)
    clean_val = _validate_secret_value(value, empty_msg="密钥值不能为空；如需清空请使用 clear_secret。")
    scope = _normalize_backend_scope(backend, clean_key)
    with _vault_guard(data_dir):
        slots = _load_vault_slots(data_dir)
        active_slot = next(
            (s for s in slots if s["env_key"] == clean_key and s["backend"] == scope and s.get("active")),
            None,
        )
        if active_slot is not None:
            active_slot["value"] = clean_val
            active_slot["updated_at"] = time.time()
            _save_vault_slots(slots, data_dir)
        else:
            add_secret_slot(clean_key, clean_val, backend=scope, activate=True, data_dir=data_dir)
    return {"key": clean_key, "configured": True, "source": "vault", "path": str(secrets_env_path(data_dir))}


def clear_secret(key: str, data_dir: Path | None = None, backend: str | None = None) -> dict[str, Any]:
    clean_key = validate_secret_key(key, allow_custom=True)
    scope = _normalize_backend_scope(backend, clean_key) if backend else ""
    with _vault_guard(data_dir):
        slots = _load_vault_slots(data_dir)
        if scope:
            remaining = [s for s in slots if not (s["env_key"] == clean_key and s["backend"] == scope)]
        else:
            remaining = [s for s in slots if s["env_key"] != clean_key]
        _save_vault_slots(remaining, data_dir)
    vault_configured = _slots_configure_key(remaining, clean_key, scope or None)
    env_configured = bool(os.environ.get(clean_key))
    return {
        "key": clean_key,
        "configured": bool(vault_configured or env_configured),
        "source": "vault" if vault_configured else ("env" if env_configured else "none"),
        "path": str(secrets_env_path(data_dir)),
    }


def secret_status(keys: list[str] | None = None, data_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    vault = load_secrets(data_dir)
    all_keys = set(allowed_secret_keys()) | set(vault.keys())
    target_keys = sorted(all_keys) if keys is None else sorted(set(keys))
    out: dict[str, dict[str, Any]] = {}
    for k in target_keys:
        if k in vault:
            out[k] = {"configured": True, "source": "vault"}
        elif os.environ.get(k):
            out[k] = {"configured": True, "source": "env"}
        else:
            out[k] = {"configured": False, "source": "none"}
    return out
