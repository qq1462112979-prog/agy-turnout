"""Job persistence, path/ID helpers, log reading/caching, prompt assembly, usage math, and result formatting."""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import re
import secrets
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

from server.acceptance import check_out_of_scope
from server.adapters import parse_backend_log_events, parse_backend_output
from server.adapters.base import _truncate_summary
from server.config import (
    DEFAULT_WORKTREE_BASE,
    HEADLESS_WORKER_PREAMBLE,
    TASK_TYPE_OUTPUT_PROTOCOLS,
    TurnoutError,
    VALID_TASK_TYPES,
    VALID_WORKTREE_BASES,
    atomic_write_json,
    get_data_dir,
    jobs_dir,
    logs_dir,
    redact_secrets,
    validate_job_id,
)
from server.file_lock import interprocess_file_lock, read_json_with_retry

TERMINAL_STATUSES = frozenset({"completed", "applied", "reverted", "failed", "timed_out", "stopped", "discarded"})
RO_WORKTREE_TTL_SEC = 24 * 3600

_LOG_EVENTS_CACHE_LOCK = threading.Lock()
_LOG_EVENTS_CACHE_MAX = 32
_LOG_EVENTS_READ_MAX_BYTES = 8 * 1024 * 1024
_LOG_EVENTS_LIMIT = 2000
MAX_TAIL_EVENTS_CHARS = 12000
MAX_TAIL_EVENTS_BUDGET_CHARS = 384000
MAX_TAIL_CHUNK_BYTES = 262144


def _job_path(job_id: str, data_dir: Path | None = None) -> Path:
    return jobs_dir(data_dir) / f"{validate_job_id(job_id)}.json"


def _log_path(job_id: str, data_dir: Path | None = None) -> Path:
    return logs_dir(data_dir) / f"{validate_job_id(job_id)}.log"


def _job_lock_path(job_id: str, data_dir: Path | None = None) -> Path:
    ddir = data_dir or get_data_dir()
    return Path(ddir) / "locks" / f"job_{validate_job_id(job_id)}.lock"


def new_job_id() -> str:
    import server.jobs as _jobs

    return f"job_{int(_jobs.time.time())}_{secrets.token_hex(4)}"


def _sanitize_conversation_id(raw: str | None) -> str | None:
    if not isinstance(raw, str):
        return None
    clean = re.sub(r"\s+", "_", raw.strip())
    return clean[:128] if clean else None


def _normalize_session_id(raw: Any) -> str | None:
    """Normalize session_id; empty and legacy 'auto' become None (fresh session)."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or text.lower() == "auto":
        return None
    return text


def _accepts_keyword_callable(fn: Any, keyword: str) -> bool:
    """Return True when `fn` accepts `keyword` (or has **kwargs / mock signature)."""
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return True
    for param in params:
        if param.kind == inspect.Parameter.VAR_KEYWORD:
            return True
        if param.name == keyword and param.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        ):
            return True
    return False


def _unpack_worktree_result(
    result: Any,
) -> tuple[Path | None, Path | None, str | None, list[str]]:
    """Normalize create_worktree return across 3/4-tuple, dict, or result object."""
    warnings: list[str] = []

    def _extract_warnings(raw: Any) -> list[str]:
        if isinstance(raw, (list, tuple)):
            return [str(item).strip() for item in raw if str(item).strip()]
        if isinstance(raw, dict):
            nested = raw.get("warnings")
            if isinstance(nested, (list, tuple)):
                return [str(item).strip() for item in nested if str(item).strip()]
        if hasattr(raw, "warnings"):
            nested = getattr(raw, "warnings", None)
            if isinstance(nested, (list, tuple)):
                return [str(item).strip() for item in nested if str(item).strip()]
        return []

    if isinstance(result, dict):
        wt_raw = result.get("worktree_path") or result.get("path") or result.get("wt_path")
        repo_raw = result.get("repo_root") or result.get("repo")
        base_raw = result.get("base_commit") or result.get("commit")
        warnings = _extract_warnings(result.get("warnings"))
        return (
            Path(str(wt_raw)) if wt_raw else None,
            Path(str(repo_raw)) if repo_raw else None,
            str(base_raw) if base_raw else None,
            warnings,
        )
    if isinstance(result, (tuple, list)):
        if len(result) < 3:
            raise TurnoutError("WORKTREE_ERROR", "create_worktree 返回值格式无效。")
        wt_raw, repo_raw, base_raw = result[0], result[1], result[2]
        if len(result) >= 4:
            warnings = _extract_warnings(result[3])
        return (
            Path(str(wt_raw)) if wt_raw else None,
            Path(str(repo_raw)) if repo_raw else None,
            str(base_raw) if base_raw else None,
            warnings,
        )
    wt_raw = getattr(result, "worktree_path", None)
    repo_raw = getattr(result, "repo_root", None)
    base_raw = getattr(result, "base_commit", None)
    warnings = _extract_warnings(result)
    return (
        Path(str(wt_raw)) if wt_raw else None,
        Path(str(repo_raw)) if repo_raw else None,
        str(base_raw) if base_raw else None,
        warnings,
    )


def list_active_job_ids(
    conversation_id: str | None = None,
    data_dir: Path | None = None,
) -> list[str]:
    """Return IDs of currently running jobs sorted by created_at ascending."""
    filter_raw = conversation_id
    if filter_raw is None:
        env_conv = os.environ.get("AGY_CONVERSATION_ID")
        if env_conv and env_conv.strip():
            filter_raw = env_conv
    filter_conv = _sanitize_conversation_id(filter_raw) if filter_raw else None
    jdir = jobs_dir(data_dir)
    if not jdir.exists():
        return []
    active: list[tuple[float, str]] = []
    for p in jdir.glob("job_*.json"):
        try:
            job = read_json_with_retry(p)
        except (OSError, json.JSONDecodeError, ValueError):
            continue
        if not isinstance(job, dict) or job.get("status") != "running":
            continue
        if filter_conv is not None and job.get("conversation_id") != filter_conv:
            continue
        jid = str(job.get("job_id") or p.stem)
        try:
            created = float(job.get("created_at") or 0.0)
        except (TypeError, ValueError):
            created = 0.0
        active.append((created, jid))
    active.sort(key=lambda item: (item[0], item[1]))
    return [jid for _, jid in active]


def _find_latest_job_by_session(
    session_id: str,
    data_dir: Path,
    exclude_job_id: str | None = None,
) -> dict[str, Any] | None:
    import server.jobs as _jobs

    jdir = jobs_dir(data_dir)
    if not jdir.exists():
        return None
    latest: dict[str, Any] | None = None
    latest_created = float("-inf")
    with _jobs._JOB_IO_LOCK:
        for p in jdir.glob("job_*.json"):
            try:
                data = read_json_with_retry(p)
            except (OSError, json.JSONDecodeError, ValueError):
                continue
            if not isinstance(data, dict) or data.get("session_id") != session_id:
                continue
            if exclude_job_id and str(data.get("job_id") or "") == exclude_job_id:
                continue
            try:
                created = float(data.get("created_at") or 0.0)
            except (TypeError, ValueError):
                created = 0.0
            if latest is None or created > latest_created:
                latest = data
                latest_created = created
    return latest


def _job_has_undo_snapshot(job: dict[str, Any]) -> bool:
    """Return whether an applied job has a usable snapshot reference."""
    if "snapshot_path" not in job:
        return True
    return bool(job.get("snapshot_path"))


def _job_can_undo(job: dict[str, Any]) -> bool:
    if job.get("status") != "applied":
        return False
    if job.get("mode") == "ro":
        return False
    return _job_has_undo_snapshot(job)


def _normalize_fs_path(raw: Any) -> str | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        text = str(Path(text).resolve())
    except (OSError, ValueError):
        pass
    return os.path.normcase(os.path.normpath(text))


def _same_path_any(raw_a: Any, raw_b: Any) -> bool:
    key_a = _normalize_fs_path(raw_a)
    key_b = _normalize_fs_path(raw_b)
    return bool(key_a and key_b and key_a == key_b)


def _find_running_job_using_worktree(
    wt_path: str | Path, data_dir: Path | None = None
) -> dict[str, Any] | None:
    import server.jobs as _jobs

    target = _normalize_fs_path(wt_path)
    if target is None:
        return None
    jdir = jobs_dir(data_dir)
    if not jdir.exists():
        return None
    with _jobs._JOB_IO_LOCK:
        for p in jdir.glob("job_*.json"):
            try:
                data = read_json_with_retry(p)
            except (OSError, json.JSONDecodeError, ValueError):
                continue
            if not isinstance(data, dict) or data.get("status") != "running":
                continue
            if _normalize_fs_path(data.get("worktree_path")) == target:
                return data
    return None


def _resolve_reused_run_cwd(prior: dict[str, Any], wt_path: Path) -> Path:
    raw = prior.get("run_cwd")
    if isinstance(raw, str) and raw.strip():
        try:
            candidate = Path(raw).resolve()
            wt_resolved = wt_path.resolve()
            if candidate.exists() and candidate.is_relative_to(wt_resolved):
                return candidate
        except (OSError, ValueError):
            pass
    return wt_path


def _mark_worktree_handed_off(prior_job_id: str, new_job_id: str, data_dir: Path) -> None:
    import server.jobs as _jobs

    with interprocess_file_lock(_jobs._job_lock_path(prior_job_id, data_dir), timeout_sec=10.0) as acquired:
        if not acquired:
            raise TurnoutError("LOCK_TIMEOUT", f"获取任务锁超时：{prior_job_id}")
        latest = _jobs.load_job(prior_job_id, data_dir)
        if latest.get("worktree_handed_off_to"):
            raise TurnoutError("INVALID_STATE", "原会话关联的 Worktree 已移交，无法复用。")
        latest["worktree_handed_off_to"] = new_job_id
        _jobs.save_job(latest, data_dir)


def _release_worktree_handoff(prior_job_id: str, new_job_id: str, data_dir: Path) -> None:
    import server.jobs as _jobs

    try:
        with interprocess_file_lock(_jobs._job_lock_path(prior_job_id, data_dir), timeout_sec=5.0) as acquired:
            if not acquired:
                return
            latest = _jobs.load_job(prior_job_id, data_dir)
            if latest.get("worktree_handed_off_to") == new_job_id:
                latest.pop("worktree_handed_off_to", None)
                _jobs.save_job(latest, data_dir)
    except (TurnoutError, OSError):
        pass


def load_job(job_id: str, data_dir: Path | None = None) -> dict[str, Any]:
    import server.jobs as _jobs

    path = _jobs._job_path(job_id, data_dir)
    with _jobs._JOB_IO_LOCK:
        if not path.exists():
            raise TurnoutError("JOB_NOT_FOUND", f"未找到任务：{job_id}")
        return read_json_with_retry(path)


def save_job(job: dict[str, Any], data_dir: Path | None = None) -> Path:
    import server.jobs as _jobs

    path = _jobs._job_path(job["job_id"], data_dir)
    with _jobs._JOB_IO_LOCK:
        atomic_write_json(path, job)
    return path


def list_jobs(
    limit: int = 30,
    data_dir: Path | None = None,
    conversation_id: str | None = None,
    repo_root: str | None = None,
) -> list[dict[str, Any]]:
    import server.jobs as _jobs

    jdir = jobs_dir(data_dir)
    if not jdir.exists():
        return []
    filter_conv = _sanitize_conversation_id(conversation_id)
    filter_repo = (
        str(Path(repo_root).resolve()).lower()
        if (os.name == "nt" and repo_root)
        else (str(Path(repo_root).resolve()) if repo_root else None)
    )
    items: list[dict[str, Any]] = []
    for p in jdir.glob("job_*.json"):
        try:
            job = read_json_with_retry(p)
        except (OSError, json.JSONDecodeError, ValueError):
            continue
        if isinstance(job, dict):
            job["conversation_id"] = job.get("conversation_id")
            job["repo_root"] = job.get("repo_root")
            if filter_conv is not None and job.get("conversation_id") != filter_conv:
                continue
            if filter_repo is not None:
                raw_repo = job.get("repo_root") or job.get("cwd")
                norm_repo = str(Path(str(raw_repo)).resolve()) if raw_repo else None
                if os.name == "nt" and norm_repo is not None:
                    norm_repo = norm_repo.lower()
                if norm_repo != filter_repo:
                    continue
            summary = job.get("summary")
            if isinstance(summary, str) and len(summary) > 4000:
                job["summary"] = _truncate_summary(summary, 4000)
            if job.get("status") == "running":
                job["summary"] = ""
            has_full_prompt = bool(job.get("prompt") or job.get("assembled_prompt"))
            job["has_full_prompt"] = has_full_prompt
            for heavy_field in (
                "prompt",
                "assembled_prompt",
                "prompt_files",
                "prompt_context",
                "prompt_verify",
            ):
                job.pop(heavy_field, None)
            job["task_type"] = job.get("task_type")
            job["current_activity"] = str(job.get("current_activity") or "")
            job["recent_activities"] = list(job.get("recent_activities") or [])
            job["usage"] = _jobs._attach_usage_tps(job.get("usage"), job.get("duration_ms"))
            job["cache_hit_rate"] = _jobs.compute_cache_hit_rate(job.get("usage"))
            wt_exists = bool(job.get("worktree_path") and Path(str(job["worktree_path"])).exists())
            has_changes = bool(job.get("changed_files"))
            is_read_only = job.get("mode") == "ro"
            handed_off = bool(job.get("worktree_handed_off_to"))
            partial_changes = bool(job["status"] in ("timed_out", "stopped") and wt_exists and has_changes)
            can_apply = bool(
                not is_read_only
                and not handed_off
                and wt_exists
                and has_changes
                and (job["status"] in ("completed", "reverted") or partial_changes)
            )
            job["auto_applied"] = bool(job.get("auto_applied", False))
            job["partial_changes"] = partial_changes
            job["steps_count"] = int(job.get("steps_count") or 0)
            job["last_activity_at"] = job.get("last_activity_at")
            job["timeout_reason"] = job.get("timeout_reason")
            job["termination_reason"] = job.get("termination_reason")
            job["has_recoverable_changes"] = bool(job.get("has_recoverable_changes", False))
            job["can_apply"] = can_apply
            job["can_undo"] = _jobs._job_can_undo(job)
            job["can_discard"] = bool(
                job.get("status") in ("completed", "reverted", "stopped", "failed", "timed_out")
                and job.get("worktree_path")
            )
            items.append(job)
    items.sort(key=lambda x: float(x.get("created_at", 0.0)), reverse=True)
    return items[:limit]


_LIMIT_ERROR_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("rate limit", re.compile(r"rate[\s_-]?limit", re.IGNORECASE)),
    ("too many requests", re.compile(r"too many requests", re.IGNORECASE)),
    ("429", re.compile(r"\b429\b", re.IGNORECASE)),
    ("insufficient quota", re.compile(r"insufficient[_\s]?quota", re.IGNORECASE)),
    ("quota exceeded", re.compile(r"quota exceeded", re.IGNORECASE)),
    ("token limit", re.compile(r"token limit", re.IGNORECASE)),
    ("context length exceeded", re.compile(r"context[_\s]?length[_\s]?exceeded", re.IGNORECASE)),
    ("maximum context length", re.compile(r"maximum context length", re.IGNORECASE)),
    ("credit balance", re.compile(r"credit balance", re.IGNORECASE)),
    ("usage limit", re.compile(r"usage limit", re.IGNORECASE)),
)


def detect_limit_error(text: str) -> str | None:
    """Return the matched short keyword if text indicates a token/quota/rate limit error."""
    if not text:
        return None
    for keyword, pattern in _LIMIT_ERROR_PATTERNS:
        match = pattern.search(text)
        if match:
            return match.group(0) or keyword
    return None


def read_log_tail(log_file: Path, tail_chars: int = 1500) -> str:
    if not log_file.exists():
        return ""
    max_bytes = max(tail_chars * 4, 4096)
    size = log_file.stat().st_size
    with log_file.open("rb") as fh:
        if size > max_bytes:
            fh.seek(size - max_bytes)
        raw = fh.read()
    text = raw.decode("utf-8", errors="replace")
    if len(text) > tail_chars:
        return "... [truncated]\n" + text[-tail_chars:]
    return text


def _bound_tail_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the newest events within the response payload budget."""
    if not events:
        return []
    kept_rev: list[dict[str, Any]] = []
    used = 0
    for event in reversed(events):
        title = str(event.get("title") or "")
        detail = str(event.get("detail") or "")
        cost = len(title) + len(detail) + 160
        if kept_rev and used + cost > MAX_TAIL_EVENTS_BUDGET_CHARS:
            break
        if not kept_rev and cost > MAX_TAIL_EVENTS_BUDGET_CHARS:
            if len(detail) > MAX_TAIL_EVENTS_CHARS:
                event["detail"] = detail[:MAX_TAIL_EVENTS_CHARS]
                detail = str(event["detail"])
                cost = len(title) + len(detail) + 160
        kept_rev.append(event)
        used += cost
    kept = list(reversed(kept_rev))
    if len(kept) < len(events):
        for idx, event in enumerate(kept, start=1):
            event["index"] = idx
    return kept


def _invalidate_log_events_cache(lpath: Path) -> None:
    import server.jobs as _jobs

    key_path = str(lpath)
    with _LOG_EVENTS_CACHE_LOCK:
        stale_keys = [key for key in _jobs._LOG_EVENTS_CACHE if key[0] == key_path]
        for key in stale_keys:
            _jobs._LOG_EVENTS_CACHE.pop(key, None)


def tail_log_chunk(job_id: str, offset: int = 0, limit_bytes: int = 65536, data_dir: Path | None = None) -> dict[str, Any]:
    import server.jobs as _jobs

    job = _jobs.load_job(job_id, data_dir)
    lpath = Path(job["log_path"])
    if not lpath.exists():
        return {
            "job_id": job_id,
            "offset": 0,
            "next_offset": 0,
            "size": 0,
            "chunk": "",
            "status": job["status"],
            "events": [],
        }
    size = lpath.stat().st_size
    safe_offset = max(0, min(int(offset), size))
    safe_limit = max(1024, min(int(limit_bytes), MAX_TAIL_CHUNK_BYTES))
    with lpath.open("rb") as fh:
        fh.seek(safe_offset)
        raw = fh.read(safe_limit)
    events: list[dict[str, Any]] = []
    try:
        st = lpath.stat()
        cache_key = (str(lpath), _LOG_EVENTS_LIMIT)
        cached = None
        with _LOG_EVENTS_CACHE_LOCK:
            entry = _jobs._LOG_EVENTS_CACHE.get(cache_key)
            if entry is not None and entry[0] == size and entry[1] == st.st_mtime_ns:
                cached = entry[2]
                _jobs._LOG_EVENTS_CACHE.move_to_end(cache_key)
        if cached is not None:
            events = [dict(ev) for ev in cached]
        else:
            with lpath.open("rb") as efh:
                if st.st_size > _LOG_EVENTS_READ_MAX_BYTES:
                    efh.seek(st.st_size - _LOG_EVENTS_READ_MAX_BYTES)
                    efh.readline()
                raw_for_events = redact_secrets(efh.read().decode("utf-8", errors="replace"))
            parsed = parse_backend_log_events(
                str(job.get("backend_type") or job.get("backend") or ""),
                raw_for_events,
                limit=_LOG_EVENTS_LIMIT,
            )
            with _LOG_EVENTS_CACHE_LOCK:
                _jobs._LOG_EVENTS_CACHE[cache_key] = (size, st.st_mtime_ns, [dict(ev) for ev in parsed])
                _jobs._LOG_EVENTS_CACHE.move_to_end(cache_key)
                while len(_jobs._LOG_EVENTS_CACHE) > _LOG_EVENTS_CACHE_MAX:
                    _jobs._LOG_EVENTS_CACHE.popitem(last=False)
            events = [dict(ev) for ev in parsed]
    except OSError:
        events = []
    events = _jobs._bound_tail_events(events)
    return {
        "job_id": job_id,
        "offset": safe_offset,
        "next_offset": safe_offset + len(raw),
        "size": size,
        "eof": (safe_offset + len(raw)) >= size,
        "chunk": redact_secrets(raw.decode("utf-8", errors="replace")),
        "status": job["status"],
        "events": events,
    }


def _sanitize_log_in_place(lpath: Path) -> None:
    """Redact secrets from a finalized log file only when redaction changes content."""
    import server.jobs as _jobs

    try:
        if not lpath.exists():
            return
        text = lpath.read_text(encoding="utf-8", errors="replace")
        redacted = redact_secrets(text)
        if redacted != text:
            with lpath.open("w", encoding="utf-8", newline="") as fh:
                fh.write(redacted)
            _jobs._invalidate_log_events_cache(lpath)
    except OSError:
        pass


def parse_ndjson_summary(
    log_file: Path,
    backend_type: str = "",
    tail_chars: int = 1500,
) -> dict[str, Any]:
    """Extract clean assistant text, session_id, and token usage from CLI NDJSON logs."""
    import server.jobs as _jobs

    raw_tail = _jobs.read_log_tail(log_file, tail_chars=tail_chars)
    if not log_file.exists():
        return {"summary": "", "session_id": None, "usage": None}
    try:
        content = log_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {"summary": raw_tail, "session_id": None, "usage": None}

    parsed = parse_backend_output(backend_type, content, raw_tail, tail_chars=tail_chars)
    return {
        "summary": parsed.summary,
        "session_id": parsed.session_id,
        "usage": parsed.usage,
    }


def _make_prompt_preview(prompt: str, max_chars: int = 120) -> str:
    """Return a single-line sanitized preview of the delegated prompt for UI cards."""
    safe = redact_secrets(prompt or "")
    for line in safe.splitlines():
        cleaned = " ".join(line.strip().split())
        if cleaned:
            return cleaned if len(cleaned) <= max_chars else cleaned[: max_chars - 1] + "…"
    return ""


def assemble_worker_prompt(
    prompt: str,
    task_type: str | None = None,
    files: list[str] | None = None,
    context: str | None = None,
    verify: str | None = None,
    use_preamble: bool = True,
    is_resumed: bool = False,
    mode: str | None = None,
) -> str:
    """Assemble the worker prompt with optional structured brief sections."""
    norm_type: str | None = None
    if isinstance(task_type, str) and task_type.strip():
        norm_type = task_type.strip().lower()
        if norm_type not in VALID_TASK_TYPES:
            raise TurnoutError("INVALID_ARGUMENT", f"不支持的 task_type：{task_type}")
    norm_files = [str(f).strip() for f in (files or []) if isinstance(f, str) and str(f).strip()]
    norm_context = context.strip() if isinstance(context, str) else ""
    norm_verify = verify.strip() if isinstance(verify, str) else ""

    if (
        not norm_type
        and not norm_files
        and not norm_context
        and not norm_verify
    ):
        if (
            use_preamble
            and not is_resumed
            and not prompt.lstrip().startswith("[Turnout Headless Worker]")
        ):
            return f"{HEADLESS_WORKER_PREAMBLE}\n\n{prompt}"
        return prompt

    protocol: str | None = TASK_TYPE_OUTPUT_PROTOCOLS[norm_type] if norm_type else None

    sections: list[str] = []
    if use_preamble and not is_resumed:
        header = HEADLESS_WORKER_PREAMBLE
        if protocol:
            header = f"{header}\n{protocol}"
        sections.append(header)
    elif protocol:
        sections.append(protocol)
    if norm_files:
        sections.append("Target files:\n" + "\n".join(f"- {f}" for f in norm_files))
    sections.append(f"Goal:\n{prompt}")
    if norm_context:
        sections.append(f"Context / Contracts:\n{norm_context}")
    if norm_verify:
        verify_section = f"Verification:\n{norm_verify}"
        if str(mode or "").strip().lower() == "rw":
            verify_section += (
                "\nBefore finishing, you MUST run the verification command above inside your worktree, "
                "fix any failures, and ensure it passes."
            )
        sections.append(verify_section)
    return "\n\n".join(s for s in sections if s)


def _safe_usage_int(value: Any) -> int:
    if value is None or isinstance(value, bool):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        try:
            return int(float(str(value).strip()))
        except (TypeError, ValueError, OverflowError):
            return 0


def compute_cache_hit_rate(usage: dict[str, Any] | None) -> float | None:
    """Derive cache hit rate = cache_read / (input + cache_read), rounded to 4 decimals."""
    if not isinstance(usage, dict):
        return None
    cache_read = _safe_usage_int(
        usage.get("cache_read_tokens", usage.get("cache_read"))
    )
    input_tokens = _safe_usage_int(usage.get("input_tokens", usage.get("input")))
    denominator = input_tokens + cache_read
    if denominator <= 0:
        return None
    return round(cache_read / denominator, 4)


def _usage_is_empty_or_zero(usage: Any) -> bool:
    if not isinstance(usage, dict) or not usage:
        return True
    total = 0
    for key in (
        "input_tokens",
        "output_tokens",
        "reasoning_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
        "total_tokens",
    ):
        total += max(0, _safe_usage_int(usage.get(key)))
    return total <= 0


def _attach_usage_tps(usage: dict[str, Any] | None, duration_ms: int | None) -> dict[str, Any] | None:
    """Return a copy of usage with settled output TPS (output + reasoning tokens / duration)."""
    import server.jobs as _jobs

    if not isinstance(usage, dict):
        return None
    out = dict(usage)
    try:
        gen_tokens = int(usage.get("output_tokens") or 0) + int(usage.get("reasoning_tokens") or 0)
    except (TypeError, ValueError):
        gen_tokens = 0
    if duration_ms and duration_ms > 0 and gen_tokens > 0:
        out["output_tps"] = round(gen_tokens / (duration_ms / 1000.0), 1)
    else:
        out["output_tps"] = None
    out["cache_hit_rate"] = _jobs.compute_cache_hit_rate(out)
    return out


def _declared_scope_files(job: dict[str, Any]) -> Any:
    """Return prompt_files only for rw jobs whose worktree was not handed off."""
    if job.get("mode") != "rw" or job.get("worktree_handed_off_to"):
        return None
    return job.get("prompt_files")


def _check_out_of_scope_gate(
    job: dict[str, Any],
    pending_changes: list[dict[str, Any]] | list[str],
) -> list[str]:
    """Return pending changes outside declared scope (no gate for ro/handed-off jobs)."""
    declared = _declared_scope_files(job)
    if declared is None:
        return []
    return check_out_of_scope(
        pending_changes,
        declared,
        repo_root=job.get("repo_root"),
    )


def _git_state_fingerprint(repo_root: Path) -> tuple[str | None, str | None]:
    """Best-effort (HEAD oid, sha256 of git diff) for ro write-leak detection."""
    import server.jobs as _jobs

    def _run(args: list[str]) -> bytes | None:
        from server.config import hidden_window_creationflags

        try:
            proc = _jobs.subprocess.run(
                ["git", "-C", str(repo_root), *args],
                capture_output=True,
                timeout=15,
                check=False,
                shell=False,
                creationflags=hidden_window_creationflags(),
            )
        except (OSError, _jobs.subprocess.SubprocessError):
            return None
        if proc.returncode != 0:
            return None
        return proc.stdout

    head_raw = _run(["rev-parse", "--verify", "--no-ext-diff", "HEAD"])
    if head_raw is None:
        return None, None
    head = head_raw.decode("utf-8", errors="replace").strip() or None
    diff_raw = _run(["diff", "--no-ext-diff"])
    diff_hash = hashlib.sha256(diff_raw).hexdigest() if diff_raw is not None else None
    return head, diff_hash


def _apply_change_fingerprint(
    job: dict[str, Any],
    raw_changes: list[dict[str, Any]] | None,
) -> dict[str, Any] | None:
    """Compute and persist compact diff stat (change_fingerprint) + out_of_scope_files on a job."""
    import server.jobs as _jobs

    wt_raw = job.get("worktree_path")
    if not wt_raw:
        return None
    if raw_changes is None:
        return None
    fingerprint = _jobs.build_change_fingerprint(
        str(wt_raw),
        raw_changes,
        base_commit=job.get("base_commit"),
    )
    if fingerprint is None:
        job.pop("change_fingerprint", None)
        job.pop("out_of_scope_files", None)
        return None
    job["change_fingerprint"] = fingerprint
    out_of_scope = _jobs._check_out_of_scope_gate(job, raw_changes)
    if out_of_scope:
        job["out_of_scope_files"] = out_of_scope
    else:
        job.pop("out_of_scope_files", None)
    return fingerprint


def _backfill_job_from_log_and_worktree(
    job: dict[str, Any],
    *,
    parse_usage: bool = True,
    refresh_changes: bool = True,
) -> dict[str, Any]:
    """Fill summary/usage/session_id from the job log and refresh changed_files from its worktree."""
    import server.jobs as _jobs

    if not isinstance(job, dict):
        return job
    if parse_usage:
        log_raw = job.get("log_path")
        lpath = Path(str(log_raw)) if log_raw else None
        if lpath is not None and lpath.exists() and lpath.stat().st_size > 0:
            try:
                parsed = _jobs.parse_ndjson_summary(
                    lpath,
                    backend_type=str(job.get("backend_type") or job.get("backend") or ""),
                    tail_chars=12000,
                )
            except Exception:
                parsed = None
            if isinstance(parsed, dict):
                parsed_summary = parsed.get("summary")
                if isinstance(parsed_summary, str) and parsed_summary:
                    job["summary"] = parsed_summary
                if parsed.get("session_id"):
                    job["session_id"] = parsed.get("session_id")
                if parsed.get("usage") is not None:
                    job["usage"] = _jobs._attach_usage_tps(parsed["usage"], job.get("duration_ms"))
    if refresh_changes and job.get("mode") != "ro" and not job.get("worktree_handed_off_to"):
        wt_raw = job.get("worktree_path")
        if wt_raw:
            wt_path = Path(str(wt_raw))
            if wt_path.exists():
                try:
                    changed_kwargs: dict[str, Any] = {}
                    if _jobs._accepts_keyword_callable(_jobs.get_changed_files, "base_commit"):
                        changed_kwargs["base_commit"] = job.get("base_commit")
                    raw_changes = _jobs.get_changed_files(wt_path, **changed_kwargs)
                    job["changed_files"] = [item["path"] for item in raw_changes]
                    _jobs._apply_change_fingerprint(job, raw_changes)
                except TurnoutError:
                    pass
    return job


def _format_job_result(
    job: dict[str, Any],
    tail_chars: int = 1500,
    data_dir: Path | None = None,
    include_details: bool = False,
) -> dict[str, Any]:
    import server.jobs as _jobs

    lpath = Path(job["log_path"])
    summary = job.get("summary") or ""
    if job["status"] == "running":
        summary = ""
    elif not summary:
        summary = _jobs.read_log_tail(lpath, tail_chars=tail_chars)
    elif tail_chars > 0 and len(summary) > tail_chars:
        summary = _truncate_summary(summary, tail_chars)
    wt_exists = bool(job.get("worktree_path") and Path(str(job["worktree_path"])).exists())
    has_changes = bool(job.get("changed_files"))
    is_read_only = job.get("mode") == "ro"
    handed_off = bool(job.get("worktree_handed_off_to"))
    partial_changes = bool(job["status"] in ("timed_out", "stopped") and wt_exists and has_changes)
    can_apply = bool(
        not is_read_only
        and not handed_off
        and wt_exists
        and has_changes
        and (job["status"] in ("completed", "reverted") or partial_changes)
    )
    result = {
        "job_id": job["job_id"],
        "status": job["status"],
        "backend": job.get("backend"),
        "model": job.get("model"),
        "mode": job.get("mode"),
        "prompt_preview": job.get("prompt_preview") or "",
        "has_full_prompt": bool(job.get("prompt") or job.get("assembled_prompt")),
        "current_activity": str(job.get("current_activity") or ""),
        "recent_activities": list(job.get("recent_activities") or []),
        "worktree_path": job.get("worktree_path"),
        "session_id": job.get("session_id"),
        "conversation_id": job.get("conversation_id"),
        "repo_root": job.get("repo_root"),
        "created_at": job.get("created_at"),
        "finished_at": job.get("finished_at"),
        "exit_code": job.get("exit_code"),
        "duration_ms": job.get("duration_ms"),
        "usage": _jobs._attach_usage_tps(job.get("usage"), job.get("duration_ms")),
        "cache_hit_rate": _jobs.compute_cache_hit_rate(job.get("usage")),
        "changed_files": job.get("changed_files") or [],
        "summary": summary,
        "log_path": job.get("log_path"),
        "ctl_hint": f"turnoutctl watch {job['job_id']}",
        "warning": job.get("warning"),
        "worktree_warnings": list(job.get("worktree_warnings") or []),
        "auto_applied": bool(job.get("auto_applied", False)),
        "error": job.get("error"),
        "partial_changes": partial_changes,
        "steps_count": int(job.get("steps_count") or 0),
        "last_activity_at": job.get("last_activity_at"),
        "timeout_reason": job.get("timeout_reason"),
        "termination_reason": job.get("termination_reason"),
        "has_recoverable_changes": bool(job.get("has_recoverable_changes", False)),
        "can_apply": can_apply,
        "can_undo": _jobs._job_can_undo(job),
        "can_discard": bool(
            job["status"] in ("completed", "reverted", "stopped", "failed", "timed_out")
            and job.get("worktree_path")
        ),
    }
    if job.get("task_type"):
        result["task_type"] = job.get("task_type")
    if job.get("reused_worktree_from"):
        result["reused_worktree_from"] = job.get("reused_worktree_from")
    if job.get("session_reuse"):
        result["session_reuse"] = job.get("session_reuse")
    if job.get("change_fingerprint"):
        result["change_fingerprint"] = job.get("change_fingerprint")
    if job.get("out_of_scope_files"):
        result["out_of_scope_files"] = list(job.get("out_of_scope_files") or [])
    if job.get("out_of_scope_override"):
        result["out_of_scope_override"] = True
    if job.get("verify_result") is not None:
        result["verify_result"] = job.get("verify_result")
    if isinstance(job.get("verify_auto_fix"), dict):
        result["verify_auto_fix"] = job.get("verify_auto_fix")
    if include_details:
        result["prompt"] = str(job.get("prompt") or "")
        result["assembled_prompt"] = str(job.get("assembled_prompt") or "")
        result["prompt_files"] = list(job.get("prompt_files") or [])
        result["prompt_context"] = str(job.get("prompt_context") or "")
        result["prompt_verify"] = str(job.get("prompt_verify") or "")
    return result


def _load_raw_jobs(data_dir: Path) -> list[dict[str, Any]]:
    import server.jobs as _jobs

    jdir = jobs_dir(data_dir)
    if not jdir.exists():
        return []
    items: list[dict[str, Any]] = []
    with _jobs._JOB_IO_LOCK:
        for p in jdir.glob("job_*.json"):
            try:
                job = read_json_with_retry(p)
            except (OSError, json.JSONDecodeError, ValueError):
                continue
            if isinstance(job, dict):
                items.append(job)
    return items


def _effective_worktree_base(limits: dict[str, Any]) -> str:
    worktree_base = str(limits.get("worktree_base", DEFAULT_WORKTREE_BASE))
    if worktree_base not in VALID_WORKTREE_BASES:
        worktree_base = DEFAULT_WORKTREE_BASE
    return worktree_base
