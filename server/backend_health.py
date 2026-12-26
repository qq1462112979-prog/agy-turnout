"""Transient backend health tracking with circuit-breaker cooldowns.

Zero-dependency, stdlib-only module that persists per-backend cooldown state in
``${data_dir}/backend_health.json`` guarded by an interprocess file lock.

All file reads degrade gracefully: a missing, unreadable, or corrupt JSON file
is treated as an empty health store so callers never crash on health state.
"""

from __future__ import annotations

import json
import math
import re
import time
from pathlib import Path
from typing import Any

from server.config import atomic_write_json, get_data_dir, redact_secrets
from server.file_lock import interprocess_file_lock, read_json_with_retry

RATE_LIMIT_COOLDOWN_SEC: float = 180.0
AUTH_ERROR_COOLDOWN_SEC: float = 300.0
ADAPTER_ERROR_COOLDOWN_SEC: float = 90.0
ADAPTER_ERROR_THRESHOLD: int = 2

AUTH_ERROR_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("401", re.compile(r"\b401\b", re.IGNORECASE)),
    ("403", re.compile(r"\b403\b", re.IGNORECASE)),
    ("invalid_api_key", re.compile(r"invalid[\s_-]+api[\s_-]+key", re.IGNORECASE)),
    ("unauthorized", re.compile(r"\bunauthorized\b", re.IGNORECASE)),
    ("authentication_failed", re.compile(r"authentication[\s_-]+failed", re.IGNORECASE)),
    ("permission_denied", re.compile(r"permission[\s_-]+denied", re.IGNORECASE)),
)

_VALID_REASONS: tuple[str, ...] = ("rate_limit", "auth_error", "adapter_error")
_DETAIL_MAX_LEN: int = 200


def health_file_path(data_dir: Path | None = None) -> Path:
    """Return the JSON path storing backend health/circuit-breaker state."""
    base = Path(data_dir) if data_dir is not None else get_data_dir()
    return base / "backend_health.json"


def _health_lock_path(data_dir: Path | None = None) -> Path:
    base = Path(data_dir) if data_dir is not None else get_data_dir()
    return base / "backend_health.lock"


def detect_auth_error(text: str) -> str | None:
    """Return the matched auth-error label when ``text`` looks like auth failure."""
    if not text:
        return None
    for label, pattern in AUTH_ERROR_PATTERNS:
        if pattern.search(text):
            return label
    return None


def _sanitize_detail(detail: Any) -> str:
    raw = str(detail or "")
    cleaned = redact_secrets(raw)
    cleaned = " ".join(cleaned.split())
    return cleaned[:_DETAIL_MAX_LEN]


def _coerce_float(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _coerce_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _load_health(data_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    path = health_file_path(data_dir)
    try:
        raw = read_json_with_retry(path)
    except (OSError, ValueError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    store: dict[str, dict[str, Any]] = {}
    for key, value in raw.items():
        name = str(key or "").strip()
        if name and isinstance(value, dict):
            store[name] = value
    return store


def _save_health(store: dict[str, dict[str, Any]], data_dir: Path | None = None) -> None:
    path = health_file_path(data_dir)
    try:
        atomic_write_json(path, store)
    except OSError:
        return


def _entry_is_active(entry: dict[str, Any], ts: float) -> bool:
    return _coerce_float(entry.get("until"), 0.0) > ts


def record_backend_success(
    backend_name: str,
    data_dir: Path | None = None,
    now: float | None = None,
) -> None:
    """Clear cooldown and consecutive failure count for ``backend_name``."""
    del now  # Success removes all state; timestamp is accepted for API symmetry.
    name = str(backend_name or "").strip()
    if not name:
        return
    lock_path = _health_lock_path(data_dir)
    with interprocess_file_lock(lock_path) as _acquired:
        store = _load_health(data_dir)
        if name in store:
            store.pop(name, None)
            _save_health(store, data_dir)


def record_backend_failure(
    backend_name: str,
    reason: str,
    detail: str = "",
    data_dir: Path | None = None,
    now: float | None = None,
    cooldown_sec: float | None = None,
) -> dict[str, Any]:
    """Record a backend failure and update its circuit-breaker cooldown state."""
    name = str(backend_name or "").strip()
    if not name:
        return {}

    normalized_reason = str(reason or "").strip()
    if normalized_reason not in _VALID_REASONS:
        normalized_reason = "adapter_error"

    ts = time.time() if now is None else float(now)

    if cooldown_sec is not None:
        cooldown = max(0.0, _coerce_float(cooldown_sec, 0.0))
    elif normalized_reason == "rate_limit":
        cooldown = RATE_LIMIT_COOLDOWN_SEC
    elif normalized_reason == "auth_error":
        cooldown = AUTH_ERROR_COOLDOWN_SEC
    else:
        cooldown = ADAPTER_ERROR_COOLDOWN_SEC

    lock_path = _health_lock_path(data_dir)
    with interprocess_file_lock(lock_path) as _acquired:
        store = _load_health(data_dir)
        previous = store.get(name, {})
        failures = _coerce_int(previous.get("consecutive_failures"), 0) + 1
        previous_until = _coerce_float(previous.get("until"), 0.0)

        if normalized_reason in ("rate_limit", "auth_error"):
            until = ts + cooldown
        elif failures >= ADAPTER_ERROR_THRESHOLD:
            until = ts + cooldown
        else:
            until = previous_until

        degraded = until > ts
        entry: dict[str, Any] = {
            "reason": normalized_reason,
            "until": until,
            "detail": _sanitize_detail(detail),
            "consecutive_failures": failures,
            "last_failure_at": ts,
            "degraded": degraded,
        }
        store[name] = entry
        _save_health(store, data_dir)
        return dict(entry)


def get_degraded_backends(
    data_dir: Path | None = None,
    now: float | None = None,
) -> dict[str, dict[str, Any]]:
    """Return only backends whose cooldown is still active at ``now``."""
    ts = time.time() if now is None else float(now)
    store = _load_health(data_dir)
    active: dict[str, dict[str, Any]] = {}
    for name, entry in store.items():
        until = _coerce_float(entry.get("until"), 0.0)
        if until <= ts:
            continue
        remaining = max(1, int(math.ceil(until - ts)))
        reason = str(entry.get("reason") or "adapter_error")
        active[name] = {
            "reason": reason,
            "until": until,
            "remaining_sec": remaining,
            "detail": str(entry.get("detail") or ""),
            "consecutive_failures": _coerce_int(entry.get("consecutive_failures"), 0),
        }
    return active


def clear_backend_health(
    backend_name: str | None = None,
    data_dir: Path | None = None,
) -> None:
    """Clear health state for one backend, or all backends when name is omitted."""
    name = str(backend_name or "").strip()
    lock_path = _health_lock_path(data_dir)
    with interprocess_file_lock(lock_path) as _acquired:
        if not name:
            _save_health({}, data_dir)
            return
        store = _load_health(data_dir)
        if name in store:
            store.pop(name, None)
            _save_health(store, data_dir)
