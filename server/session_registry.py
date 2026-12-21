"""Conversation-to-workspace binding registry persisted under ``${PLUGIN_DATA}/sessions.json``.

Zero third-party dependencies. Hooks record session context (conversation id,
workspace root, cwd, title hint); the MCP server resolves the authoritative
workspace for a conversation strictly by conversation id.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

from server.config import atomic_write_text, get_data_dir
from server.file_lock import interprocess_file_lock, read_json_with_retry

SESSIONS_VERSION = 1
MAX_SESSIONS = 200
MAX_CONVERSATION_ID_LEN = 128
MAX_TITLE_HINT_LEN = 48
THROTTLE_WINDOW_SEC = 15.0
TITLE_CACHE_TTL_SEC = 5.0
MAX_TITLE_CONVERSATION_IDS = 200
MAX_CONVERSATION_TITLE_LEN = 120

_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:/")
_WIN_DRIVE_ROOT_RE = re.compile(r"^[A-Za-z]:/$")
_XML_TAG_RE = re.compile(r"<[^>]*>")

_TITLE_CACHE: dict[tuple[str, int, int, tuple[str, ...]], tuple[float, dict[str, str]]] = {}


def _sessions_path(data_dir: Path | None = None) -> Path:
    return (data_dir or get_data_dir()) / "sessions.json"


def _sessions_lock_path(data_dir: Path | None = None) -> Path:
    return (data_dir or get_data_dir()) / "locks" / "sessions.lock"


def _safe_float(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def normalize_path_key(path: str | None) -> str:
    """Normalize a path for case-insensitive comparison across OS styles."""
    if not isinstance(path, str):
        return ""
    text = path.strip().replace("\\", "/")
    if not text:
        return ""
    while len(text) > 1 and text.endswith("/") and not _WIN_DRIVE_ROOT_RE.match(text):
        text = text[:-1]
    if os.name == "nt" or _DRIVE_PREFIX_RE.match(text):
        text = text.lower()
    return text


def path_basename(path: str | None) -> str:
    """Return the last folder segment preserving original casing."""
    if not isinstance(path, str):
        return ""
    text = path.strip().replace("\\", "/")
    if not text:
        return ""
    if _WIN_DRIVE_ROOT_RE.match(text):
        return text[:2]
    while len(text) > 1 and text.endswith("/"):
        text = text[:-1]
    if not text or text == "/":
        return ""
    return text.rsplit("/", 1)[-1]


def load_sessions(data_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    """Load sessions mapping; returns ``{}`` when missing or corrupt."""
    path = _sessions_path(data_dir)
    try:
        raw = read_json_with_retry(path)
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    raw_sessions = raw.get("sessions")
    if not isinstance(raw_sessions, dict):
        return {}
    sessions: dict[str, dict[str, Any]] = {}
    for cid, entry in raw_sessions.items():
        if isinstance(cid, str) and isinstance(entry, dict):
            sessions[cid] = entry
    return sessions


def _extract_title_hint(raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        return ""
    stripped = _XML_TAG_RE.sub(" ", raw)
    for line in stripped.splitlines():
        collapsed = " ".join(line.split())
        if collapsed:
            return collapsed[:MAX_TITLE_HINT_LEN]
    return ""


def _extract_workspace_root(payload: dict[str, Any]) -> str:
    raw_workspaces = payload.get("workspacePaths")
    candidates: list[Any]
    if isinstance(raw_workspaces, (list, tuple)):
        candidates = list(raw_workspaces)
    elif isinstance(raw_workspaces, str):
        candidates = [raw_workspaces]
    else:
        candidates = []
    for item in candidates:
        if isinstance(item, str) and item.strip():
            return item.strip()
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        return cwd.strip()
    return ""


def record_session_context(
    payload: dict[str, Any],
    data_dir: Path | None = None,
    now: float | None = None,
) -> bool:
    """Record or refresh conversation/workspace context from a hook payload.

    Returns ``True`` when recorded or already fresh, ``False`` on failure or
    when the payload carries no usable conversation id. Never raises.
    """
    try:
        if not isinstance(payload, dict):
            return False
        raw_cid = payload.get("conversationId")
        if not isinstance(raw_cid, str):
            return False
        cid = raw_cid.strip()[:MAX_CONVERSATION_ID_LEN]
        if not cid:
            return False

        ts = float(now) if now is not None else time.time()
        workspace_root = _extract_workspace_root(payload)
        raw_cwd = payload.get("cwd")
        cwd = raw_cwd.strip() if isinstance(raw_cwd, str) else ""
        if not workspace_root and not cwd:
            return False
        title_hint = _extract_title_hint(payload.get("lastUserInput"))

        existing = load_sessions(data_dir).get(cid)
        if isinstance(existing, dict):
            same_ws = normalize_path_key(existing.get("workspace_root")) == normalize_path_key(
                workspace_root
            )
            same_cwd = normalize_path_key(existing.get("cwd")) == normalize_path_key(cwd)
            prev_title = str(existing.get("title_hint") or "").strip()
            title_unchanged = bool(prev_title) or prev_title == title_hint
            last_active = _safe_float(existing.get("last_active_at"))
            if (
                same_ws
                and same_cwd
                and title_unchanged
                and (ts - last_active) < THROTTLE_WINDOW_SEC
            ):
                return True

        lock_path = _sessions_lock_path(data_dir)
        with interprocess_file_lock(lock_path, timeout_sec=1.0) as acquired:
            if not acquired:
                return False
            sessions = load_sessions(data_dir)
            prev = sessions.get(cid)
            prev_dict = prev if isinstance(prev, dict) else {}
            prev_title = str(prev_dict.get("title_hint") or "").strip()
            entry = {
                "conversation_id": cid,
                "workspace_root": workspace_root
                or str(prev_dict.get("workspace_root") or "").strip(),
                "cwd": cwd or str(prev_dict.get("cwd") or "").strip(),
                "title_hint": prev_title or title_hint,
                "last_active_at": ts,
            }
            sessions[cid] = entry
            if len(sessions) > MAX_SESSIONS:
                ordered = sorted(
                    sessions.items(),
                    key=lambda item: _safe_float(
                        item[1].get("last_active_at") if isinstance(item[1], dict) else 0.0
                    ),
                    reverse=True,
                )
                sessions = dict(ordered[:MAX_SESSIONS])
            document = {
                "version": SESSIONS_VERSION,
                "sessions": sessions,
            }
            atomic_write_text(
                _sessions_path(data_dir),
                json.dumps(document, ensure_ascii=False, indent=2) + "\n",
            )
        return True
    except (OSError, ValueError, TypeError):
        return False


def resolve_session_workspace(
    conversation_id: str | None,
    sessions: dict[str, dict[str, Any]],
    jobs: list[dict[str, Any]],
) -> str | None:
    """Resolve workspace for ``conversation_id`` only; never another conversation."""
    if not isinstance(conversation_id, str):
        return None
    cid = conversation_id.strip()[:MAX_CONVERSATION_ID_LEN]
    if not cid:
        return None
    if isinstance(sessions, dict):
        session = sessions.get(cid)
        if isinstance(session, dict):
            for key in ("workspace_root", "cwd"):
                value = session.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
    best_repo: str | None = None
    best_ts: float | None = None
    for job in jobs or []:
        if not isinstance(job, dict):
            continue
        if job.get("conversation_id") != cid:
            continue
        repo = job.get("repo_root") or job.get("cwd")
        if not isinstance(repo, str) or not repo.strip():
            continue
        ts = _safe_float(job.get("created_at"))
        if best_ts is None or ts > best_ts:
            best_ts = ts
            best_repo = repo.strip()
    return best_repo


def _host_title_db_path(data_dir: Path | None = None) -> Path | None:
    ddir = data_dir or get_data_dir()
    if ddir.parent.name != "plugin_data":
        return None
    return ddir.parent.parent / "conversation_summaries.db"


def load_conversation_titles(
    conversation_ids: list[str] | set[str],
    data_dir: Path | None = None,
) -> dict[str, str]:
    """Read-only lookup of host conversation titles from ``conversation_summaries.db``.

    Returns ``{}`` when unavailable, locked, missing, or corrupt. Never raises.
    """
    try:
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in conversation_ids or []:
            if not isinstance(raw, str):
                continue
            cid = raw.strip()
            if not cid or cid in seen:
                continue
            seen.add(cid)
            cleaned.append(cid)
            if len(cleaned) >= MAX_TITLE_CONVERSATION_IDS:
                break
        if not cleaned:
            return {}
        cids = tuple(sorted(cleaned))

        db_path = _host_title_db_path(data_dir)
        if db_path is None or not db_path.is_file():
            return {}

        db_mtime_ns = db_path.stat().st_mtime_ns
        wal_path = db_path.with_name(db_path.name + "-wal")
        try:
            wal_mtime_ns = wal_path.stat().st_mtime_ns
        except OSError:
            wal_mtime_ns = 0

        cache_key = (str(db_path), db_mtime_ns, wal_mtime_ns, cids)
        now = time.time()
        cached = _TITLE_CACHE.get(cache_key)
        if cached is not None and (now - cached[0]) < TITLE_CACHE_TTL_SEC:
            return dict(cached[1])

        if len(_TITLE_CACHE) > 32:
            _TITLE_CACHE.clear()

        placeholders = ", ".join("?" for _ in cids)
        conn = sqlite3.connect(
            f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=0.5
        )
        try:
            rows = conn.execute(
                f"SELECT conversation_id, title FROM conversation_summaries "
                f"WHERE conversation_id IN ({placeholders})",
                cids,
            ).fetchall()
        finally:
            conn.close()

        titles: dict[str, str] = {}
        for row in rows:
            if not isinstance(row, (tuple, list)) or len(row) < 2:
                continue
            cid_raw, title_raw = row[0], row[1]
            if not isinstance(cid_raw, str) or not isinstance(title_raw, str):
                continue
            title = title_raw.strip()
            if not title:
                continue
            titles[cid_raw] = title[:MAX_CONVERSATION_TITLE_LEN]
        _TITLE_CACHE[cache_key] = (now, dict(titles))
        return titles
    except (sqlite3.Error, OSError, ValueError, TypeError):
        return {}
