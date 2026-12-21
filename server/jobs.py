"""Async job execution, process-tree termination, log redaction, and retention cleanup."""

from __future__ import annotations

import json
import inspect
import os
import re
import secrets
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from server.adapters import (
    StreamSignal,
    build_command,
    get_adapter,
    parse_backend_log_events,
    parse_backend_output,
    resolve_route,
    select_backend,
)
from server.adapters.base import _truncate_summary
from server.config import (
    DEFAULT_HEADLESS_PREAMBLE,
    DEFAULT_MAX_RECURSION_DEPTH,
    DEFAULT_WORKTREE_BASE,
    HEADLESS_WORKER_PREAMBLE,
    TASK_TYPE_OUTPUT_PROTOCOLS,
    TurnoutError,
    VALID_TASK_TYPES,
    VALID_WORKTREE_BASES,
    atomic_write_json,
    build_child_env,
    get_data_dir,
    get_recursion_depth,
    jobs_dir,
    load_config,
    logs_dir,
    redact_secrets,
    snapshots_dir,
    validate_cwd,
    validate_job_id,
)
from server.file_lock import (
    interprocess_file_lock,
    read_json_with_retry,
    repo_lock_path,
    require_file_lock,
)
from server.snapshot import apply_worktree_changes, undo_snapshot
from server.worktree import (
    create_worktree,
    detect_repo_root,
    generate_diff,
    get_changed_files,
    has_uncommitted_changes,
    remove_worktree,
)

_ORIG_SELECT_BACKEND = select_backend
_ORIG_CREATE_WORKTREE = create_worktree

TERMINAL_STATUSES = frozenset({"completed", "applied", "reverted", "failed", "timed_out", "stopped", "discarded"})
_AWAIT_WATCHDOG_BUFFER_SEC = 15
_MAX_AWAIT_TIMEOUT_SEC = 3660
_DEFAULT_ORPHAN_GRACE_SEC = 15.0

_ACTIVE_PROCS: dict[str, subprocess.Popen[Any]] = {}
_MONITOR_THREADS: dict[str, threading.Thread] = {}
_STOP_REQUESTED: set[str] = set()
_LOCK = threading.Lock()
_JOB_IO_LOCK = threading.Lock()


def _job_path(job_id: str, data_dir: Path | None = None) -> Path:
    return jobs_dir(data_dir) / f"{validate_job_id(job_id)}.json"


def _log_path(job_id: str, data_dir: Path | None = None) -> Path:
    return logs_dir(data_dir) / f"{validate_job_id(job_id)}.log"


def _job_lock_path(job_id: str, data_dir: Path | None = None) -> Path:
    ddir = data_dir or get_data_dir()
    return Path(ddir) / "locks" / f"job_{validate_job_id(job_id)}.lock"


def _cleanup_plan_files(plan: Any) -> None:
    for temp_file in getattr(plan, "cleanup_files", None) or []:
        try:
            Path(temp_file).unlink(missing_ok=True)
        except OSError:
            pass


def new_job_id() -> str:
    return f"job_{int(time.time())}_{secrets.token_hex(4)}"


def _sanitize_conversation_id(raw: str | None) -> str | None:
    if not isinstance(raw, str):
        return None
    clean = re.sub(r"\s+", "_", raw.strip())
    return clean[:128] if clean else None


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


def _find_latest_job_by_session(session_id: str, data_dir: Path) -> dict[str, Any] | None:
    jdir = jobs_dir(data_dir)
    if not jdir.exists():
        return None
    latest: dict[str, Any] | None = None
    latest_created = float("-inf")
    with _JOB_IO_LOCK:
        for p in jdir.glob("job_*.json"):
            try:
                data = read_json_with_retry(p)
            except (OSError, json.JSONDecodeError, ValueError):
                continue
            if not isinstance(data, dict) or data.get("session_id") != session_id:
                continue
            try:
                created = float(data.get("created_at") or 0.0)
            except (TypeError, ValueError):
                created = 0.0
            if latest is None or created > latest_created:
                latest = data
                latest_created = created
    return latest


def load_job(job_id: str, data_dir: Path | None = None) -> dict[str, Any]:
    path = _job_path(job_id, data_dir)
    with _JOB_IO_LOCK:
        if not path.exists():
            raise TurnoutError("JOB_NOT_FOUND", f"未找到任务：{job_id}")
        return read_json_with_retry(path)


def save_job(job: dict[str, Any], data_dir: Path | None = None) -> Path:
    path = _job_path(job["job_id"], data_dir)
    with _JOB_IO_LOCK:
        atomic_write_json(path, job)
    return path


def list_jobs(
    limit: int = 30,
    data_dir: Path | None = None,
    conversation_id: str | None = None,
    repo_root: str | None = None,
) -> list[dict[str, Any]]:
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
            if isinstance(summary, str) and len(summary) > 1500:
                job["summary"] = summary[-1500:]
            if job.get("status") == "running":
                job["summary"] = ""
            has_full_prompt = bool(job.get("prompt") or job.get("assembled_prompt"))
            job["has_full_prompt"] = has_full_prompt
            for heavy_field in ("prompt", "assembled_prompt", "prompt_files", "prompt_context", "prompt_verify"):
                job.pop(heavy_field, None)
            job["current_activity"] = str(job.get("current_activity") or "")
            job["recent_activities"] = list(job.get("recent_activities") or [])
            job["usage"] = _attach_usage_tps(job.get("usage"), job.get("duration_ms"))
            wt_exists = bool(job.get("worktree_path") and Path(str(job["worktree_path"])).exists())
            has_changes = bool(job.get("changed_files"))
            partial_changes = bool(job["status"] in ("timed_out", "stopped") and wt_exists and has_changes)
            can_apply = bool(wt_exists and (job["status"] in ("completed", "reverted") or partial_changes))
            job["auto_applied"] = bool(job.get("auto_applied", False))
            job["partial_changes"] = partial_changes
            job["steps_count"] = int(job.get("steps_count") or 0)
            job["last_activity_at"] = job.get("last_activity_at")
            job["timeout_reason"] = job.get("timeout_reason")
            job["can_apply"] = can_apply
            job["can_undo"] = bool(job.get("status") == "applied")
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


def tail_log_chunk(job_id: str, offset: int = 0, limit_bytes: int = 65536, data_dir: Path | None = None) -> dict[str, Any]:
    job = load_job(job_id, data_dir)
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
    safe_limit = max(1024, min(int(limit_bytes), 262144))
    with lpath.open("rb") as fh:
        fh.seek(safe_offset)
        raw = fh.read(safe_limit)
    events: list[dict[str, Any]] = []
    try:
        with lpath.open("rb") as efh:
            if size > 524288:
                efh.seek(size - 524288)
            raw_for_events = efh.read().decode("utf-8", errors="replace")
        events = parse_backend_log_events(
            str(job.get("backend_type") or job.get("backend") or ""),
            raw_for_events,
            limit=200,
        )
    except OSError:
        events = []
    return {
        "job_id": job_id,
        "offset": safe_offset,
        "next_offset": safe_offset + len(raw),
        "size": size,
        "eof": (safe_offset + len(raw)) >= size,
        "chunk": raw.decode("utf-8", errors="replace"),
        "status": job["status"],
        "events": events,
    }


def terminate_process_tree(proc: subprocess.Popen[Any], grace_sec: float = 3.0) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            capture_output=True,
            shell=False,
            check=False,
        )
        try:
            proc.wait(timeout=grace_sec)
        except subprocess.TimeoutExpired:
            pass
        return
    if proc.pid <= 0:
        return
    try:
        pgid = os.getpgid(proc.pid)
    except (ProcessLookupError, OSError):
        return
    if pgid <= 0:
        return
    try:
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, OSError):
        return
    deadline = time.monotonic() + grace_sec
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.05)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, OSError):
        pass


def _terminate_external_process(pid: Any, grace_sec: float = 1.0) -> None:
    """Best-effort process-tree kill for a job whose monitor runs in another process."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            shell=False,
            check=False,
        )
        return
    pgid: int | None = None
    try:
        pgid = os.getpgid(pid)
    except (ProcessLookupError, OSError):
        pgid = None
    use_group = pgid is not None and pgid > 0 and pgid != os.getpgrp()
    try:
        if use_group:
            os.killpg(pgid, signal.SIGTERM)  # type: ignore[arg-type]
        else:
            os.kill(pid, signal.SIGTERM)
    except (ProcessLookupError, OSError):
        return
    wait_sec = max(0.5, min(float(grace_sec), 1.5))
    deadline = time.monotonic() + wait_sec
    while time.monotonic() < deadline:
        if not _is_pid_alive(pid):
            return
        time.sleep(0.05)
    try:
        if use_group:
            os.killpg(pgid, signal.SIGKILL)  # type: ignore[arg-type]
        else:
            os.kill(pid, signal.SIGKILL)
    except (ProcessLookupError, OSError):
        pass


def parse_ndjson_summary(
    log_file: Path,
    backend_type: str = "",
    tail_chars: int = 1500,
) -> dict[str, Any]:
    """Extract clean assistant text, session_id, and token usage from CLI NDJSON logs."""
    raw_tail = read_log_tail(log_file, tail_chars=tail_chars)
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

    if not norm_type and not norm_files and not norm_context and not norm_verify:
        if (
            use_preamble
            and not is_resumed
            and not prompt.lstrip().startswith("[Turnout Headless Worker]")
        ):
            return f"{HEADLESS_WORKER_PREAMBLE}\n\n{prompt}"
        return prompt

    sections: list[str] = []
    if use_preamble and not is_resumed:
        header = HEADLESS_WORKER_PREAMBLE
        if norm_type:
            header = f"{header}\n{TASK_TYPE_OUTPUT_PROTOCOLS[norm_type]}"
        sections.append(header)
    elif norm_type:
        sections.append(TASK_TYPE_OUTPUT_PROTOCOLS[norm_type])
    if norm_files:
        sections.append("Target files:\n" + "\n".join(f"- {f}" for f in norm_files))
    sections.append(f"Goal:\n{prompt}")
    if norm_context:
        sections.append(f"Context / Contracts:\n{norm_context}")
    if norm_verify:
        sections.append(f"Verification:\n{norm_verify}")
    return "\n\n".join(s for s in sections if s)


def _attach_usage_tps(usage: dict[str, Any] | None, duration_ms: int | None) -> dict[str, Any] | None:
    """Return a copy of usage with settled output TPS (output + reasoning tokens / duration)."""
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
    return out


def _format_job_result(
    job: dict[str, Any],
    tail_chars: int = 1500,
    data_dir: Path | None = None,
    include_details: bool = False,
) -> dict[str, Any]:
    lpath = Path(job["log_path"])
    summary = job.get("summary") or ""
    if job["status"] == "running":
        summary = ""
    elif not summary:
        summary = read_log_tail(lpath, tail_chars=tail_chars)
    elif tail_chars > 0 and len(summary) > tail_chars:
        summary = _truncate_summary(summary, tail_chars)
    wt_exists = bool(job.get("worktree_path") and Path(str(job["worktree_path"])).exists())
    has_changes = bool(job.get("changed_files"))
    partial_changes = bool(job["status"] in ("timed_out", "stopped") and wt_exists and has_changes)
    can_apply = bool(wt_exists and (job["status"] in ("completed", "reverted") or partial_changes))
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
        "usage": _attach_usage_tps(job.get("usage"), job.get("duration_ms")),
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
        "can_apply": can_apply,
        "can_undo": bool(job["status"] == "applied"),
        "can_discard": bool(
            job["status"] in ("completed", "reverted", "stopped", "failed", "timed_out")
            and job.get("worktree_path")
        ),
    }
    if job.get("task_type"):
        result["task_type"] = job.get("task_type")
    if include_details:
        result["prompt"] = str(job.get("prompt") or "")
        result["assembled_prompt"] = str(job.get("assembled_prompt") or "")
        result["prompt_files"] = list(job.get("prompt_files") or [])
        result["prompt_context"] = str(job.get("prompt_context") or "")
        result["prompt_verify"] = str(job.get("prompt_verify") or "")
    return result


def start_job(
    cwd: str,
    prompt: str,
    backend: str = "auto",
    tier: str = "cheap",
    mode: str = "ro",
    use_worktree: bool = True,
    session_id: str | None = None,
    timeout_sec: int | None = None,
    idle_timeout_sec: int | None = None,
    wait_sec: int = 10,
    data_dir: Path | None = None,
    conversation_id: str | None = None,
    task_type: str | None = None,
    files: list[str] | None = None,
    context: str | None = None,
    verify: str | None = None,
) -> dict[str, Any]:
    ddir = data_dir or get_data_dir()
    cfg, _, _ = load_config(ddir)
    depth = get_recursion_depth()
    limits = cfg.get("limits", {}) if isinstance(cfg.get("limits"), dict) else {}
    max_depth = max(0, int(limits.get("max_recursion_depth", DEFAULT_MAX_RECURSION_DEPTH)))
    if depth >= max_depth:
        raise TurnoutError(
            "RECURSION_LIMIT",
            f"检测到嵌套委派深度 {depth} 已达到上限 {max_depth}，已拦截以防无限递归。",
        )
    target_cwd = validate_cwd(cwd)

    if timeout_sec is None:
        timeout_sec = int(limits.get("default_timeout_sec", 300))
    if int(timeout_sec) <= 0:
        timeout_sec = 0
    else:
        timeout_sec = max(1, min(int(timeout_sec), 3600))
    if idle_timeout_sec is None:
        idle_timeout_sec = int(limits.get("idle_timeout_sec", 90))
    if int(idle_timeout_sec) <= 0:
        idle_timeout_sec = 0
    else:
        idle_timeout_sec = max(1, min(int(idle_timeout_sec), 600))
    max_steps = max(0, int(limits.get("max_steps", 0)))
    wait_sec = max(0, min(int(wait_sec), 300))
    worktree_base = str(limits.get("worktree_base", DEFAULT_WORKTREE_BASE))
    if worktree_base not in VALID_WORKTREE_BASES:
        worktree_base = DEFAULT_WORKTREE_BASE
    max_summary = int(limits.get("max_summary_chars", 1500))

    prior: dict[str, Any] | None = None
    if isinstance(session_id, str) and session_id.strip():
        session_id = session_id.strip()
        prior = _find_latest_job_by_session(session_id, ddir)
    conv_id = _sanitize_conversation_id(conversation_id)
    if conv_id is None and prior and prior.get("conversation_id"):
        conv_id = _sanitize_conversation_id(prior.get("conversation_id"))
    effective_backend = backend
    initial_warning: str | None = None
    if prior:
        prior_backend = str(prior.get("backend") or "").strip()
        if effective_backend and effective_backend != "auto":
            if prior_backend and effective_backend != prior_backend:
                raise TurnoutError(
                    "INVALID_ARGUMENT",
                    f"会话 {session_id} 属于后端 {prior_backend}，不能跨后端在 {effective_backend} 中续接。",
                )
        elif prior_backend:
            effective_backend = prior_backend
        if mode == "rw" and use_worktree and prior.get("mode") == "rw":
            if (
                prior.get("status") == "completed"
                and prior.get("worktree_path")
                and Path(str(prior["worktree_path"])).exists()
                and prior.get("changed_files")
            ):
                raise TurnoutError(
                    "INVALID_STATE",
                    f"会话 {session_id} 的前置写任务 {prior['job_id']} 尚有未合入改动；请先 apply 或 discard 后再续接，或改用新会话。",
                )
            elif prior.get("status") == "applied" and prior.get("changed_files") and worktree_base == "head":
                initial_warning = "注意：续接会话基于最新 Git HEAD 创建隔离 Worktree，未提交的前置改动不会自动带入。"

    job_id = new_job_id()
    resolved_model: str | None = None
    route_warning: str | None = None
    if select_backend is _ORIG_SELECT_BACKEND:
        bname, bcfg, resolved_model, route_warning = resolve_route(
            cfg, requested=effective_backend, tier=tier, mode=mode
        )
    else:
        bname, bcfg = select_backend(cfg, requested=effective_backend, tier=tier, mode=mode)
    if route_warning:
        initial_warning = f"{initial_warning}；{route_warning}" if initial_warning else route_warning
    use_preamble = bool(limits.get("headless_preamble", DEFAULT_HEADLESS_PREAMBLE))
    raw_prompt = prompt if isinstance(prompt, str) else ""
    norm_files = [str(f).strip() for f in (files or []) if isinstance(f, str) and str(f).strip()]
    norm_context = context.strip() if isinstance(context, str) else ""
    norm_verify = verify.strip() if isinstance(verify, str) else ""
    effective_prompt = assemble_worker_prompt(
        prompt,
        task_type=task_type,
        files=files,
        context=context,
        verify=verify,
        use_preamble=use_preamble,
        is_resumed=bool(session_id),
    )
    if resolved_model:
        plan = build_command(
            bname,
            bcfg,
            prompt=effective_prompt,
            tier=tier,
            mode=mode,
            session_id=session_id,
            data_dir=ddir,
            job_id=job_id,
            model_override=resolved_model,
        )
    else:
        plan = build_command(
            bname,
            bcfg,
            prompt=effective_prompt,
            tier=tier,
            mode=mode,
            session_id=session_id,
            data_dir=ddir,
            job_id=job_id,
        )
    wt_path: Path | None = None
    repo_root: Path | None = None
    base_commit: str | None = None
    wt_warnings: list[str] = []
    run_cwd = target_cwd
    ro_pre_dirty: list[str] | None = None
    started = time.time()
    lpath = _log_path(job_id, ddir)
    job: dict[str, Any] = {}
    persisted_job = False
    use_stdin_pipe = plan.stdin_text is not None
    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0

    try:
        if mode == "rw" and use_worktree:
            supports_kwargs = create_worktree is _ORIG_CREATE_WORKTREE
            if supports_kwargs:
                try:
                    params = inspect.signature(create_worktree).parameters
                    supports_kwargs = "worktree_base" in params and "max_file_bytes" in params
                except (TypeError, ValueError):
                    supports_kwargs = False
            if supports_kwargs:
                raw_wt_result = create_worktree(
                    job_id,
                    target_cwd,
                    data_dir=ddir,
                    worktree_base=worktree_base,
                    max_file_bytes=int(limits.get("max_snapshot_file_bytes", 10485760)),
                )
            else:
                raw_wt_result = create_worktree(job_id, target_cwd, data_dir=ddir)
            wt_path, repo_root, base_commit, wt_warnings = _unpack_worktree_result(
                raw_wt_result
            )
            if wt_warnings:
                wt_warning_text = "；".join(wt_warnings)
                initial_warning = (
                    f"{initial_warning}；{wt_warning_text}"
                    if initial_warning
                    else wt_warning_text
                )
            run_cwd = wt_path

        if mode == "ro":
            try:
                rr = detect_repo_root(target_cwd)
                ro_pre_dirty = has_uncommitted_changes(rr)
                repo_root = rr
            except TurnoutError:
                ro_pre_dirty = None

        lpath.parent.mkdir(parents=True, exist_ok=True)
        lpath.write_text("", encoding="utf-8")

        job = {
            "job_id": job_id,
            "status": "running",
            "backend": plan.backend,
            "backend_type": plan.backend_type,
            "model": plan.model,
            "mode": mode,
            "task_type": task_type,
            "worktree_base": worktree_base,
            "prompt_preview": _make_prompt_preview(prompt),
            "prompt": raw_prompt[:65536],
            "assembled_prompt": effective_prompt[:65536],
            "prompt_files": list(norm_files),
            "prompt_context": norm_context[:16384],
            "prompt_verify": norm_verify[:4096],
            "current_activity": "",
            "recent_activities": [],
            "cwd": str(target_cwd),
            "run_cwd": str(run_cwd),
            "repo_root": str(repo_root) if repo_root else None,
            "base_commit": base_commit,
            "worktree_path": str(wt_path) if wt_path else None,
            "session_id": session_id,
            "conversation_id": conv_id,
            "timeout_sec": timeout_sec,
            "idle_timeout_sec": idle_timeout_sec,
            "steps_count": 0,
            "last_activity_at": started,
            "timeout_reason": None,
            "created_at": started,
            "finished_at": None,
            "duration_ms": None,
            "exit_code": None,
            "changed_files": [],
            "summary": "",
            "log_path": str(lpath),
            "warning": initial_warning,
            "worktree_warnings": list(wt_warnings),
            "auto_applied": False,
            "error": None,
            "pid": None,
        }
        env = build_child_env(bcfg, data_dir=ddir, backend_name=str(job.get("backend") or ""))
        save_job(job, ddir)
        persisted_job = True
        proc = subprocess.Popen(
            plan.argv,
            cwd=str(run_cwd),
            stdin=subprocess.PIPE if use_stdin_pipe else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
            shell=False,
            start_new_session=(os.name != "nt"),
            creationflags=creationflags,
        )
    except Exception as exc:
        if persisted_job and job:
            job["status"] = "failed"
            if isinstance(exc, TurnoutError):
                job["error"] = {"code": exc.code, "message": exc.message}
            else:
                job["error"] = {"code": "ADAPTER_ERROR", "message": f"启动外部 CLI 失败：{exc}"}
            job["finished_at"] = time.time()
            try:
                save_job(job, ddir)
            except Exception:
                pass
        _cleanup_plan_files(plan)
        if isinstance(exc, TurnoutError):
            raise
        raise TurnoutError("ADAPTER_ERROR", f"启动外部 CLI 失败：{exc}") from exc

    job["pid"] = proc.pid
    job["monitor_pid"] = os.getpid()
    save_job(job, ddir)
    with _LOCK:
        _ACTIVE_PROCS[job_id] = proc

    last_activity_mono = [time.monotonic()]
    last_activity_wall = [started]
    steps_count = [0]
    last_flush_mono = [time.monotonic()]
    in_llm_step = [False]
    current_activity = [""]
    recent_activities: list[dict[str, Any]] = []
    stream_adapter = get_adapter(plan.backend_type)

    def _pump_stdout() -> None:
        assert proc.stdout is not None
        try:
            with lpath.open("a", encoding="utf-8", newline="\n") as log_fh:
                for raw_line in iter(proc.stdout.readline, b""):
                    text = redact_secrets(raw_line.decode("utf-8", errors="replace"))
                    log_fh.write(text)
                    log_fh.flush()
                    now_mono = time.monotonic()
                    last_activity_mono[0] = now_mono
                    last_activity_wall[0] = time.time()
                    signal = (
                        stream_adapter.inspect_stream_line(text)
                        if stream_adapter is not None
                        else StreamSignal()
                    )
                    if signal.in_llm_step is not None:
                        in_llm_step[0] = signal.in_llm_step
                    if signal.is_step_end:
                        steps_count[0] += 1
                    if signal.activity:
                        current_activity[0] = signal.activity
                        entry = {
                            "step": steps_count[0] + (0 if signal.is_step_end else 1),
                            "kind": signal.event_kind or "status",
                            "title": signal.activity,
                            "detail": (signal.event_detail or "")[:240],
                            "ts": last_activity_wall[0],
                        }
                        dedup_key = (entry["kind"], entry["title"], entry["detail"])
                        prev_key = (
                            (
                                recent_activities[-1].get("kind"),
                                recent_activities[-1].get("title"),
                                recent_activities[-1].get("detail"),
                            )
                            if recent_activities
                            else None
                        )
                        if prev_key != dedup_key:
                            recent_activities.append(entry)
                            if len(recent_activities) > 10:
                                del recent_activities[:-10]
                    if now_mono - last_flush_mono[0] >= 1.5:
                        last_flush_mono[0] = now_mono
                        with interprocess_file_lock(
                            _job_lock_path(job_id, ddir), timeout_sec=10.0
                        ) as acquired:
                            if acquired:
                                try:
                                    cur = load_job(job_id, ddir)
                                except TurnoutError:
                                    cur = None
                                if cur is not None and cur.get("status") == "running":
                                    cur["steps_count"] = steps_count[0]
                                    cur["last_activity_at"] = last_activity_wall[0]
                                    cur["current_activity"] = current_activity[0]
                                    cur["recent_activities"] = list(recent_activities)
                                    save_job(cur, ddir)
        finally:
            try:
                proc.stdout.close()
            except OSError:
                pass

    def _monitor() -> None:
        reader = threading.Thread(target=_pump_stdout, daemon=True)
        reader.start()
        start_mono = time.monotonic()
        timed_out = False
        timeout_reason: str | None = None
        triggered_idle_sec = idle_timeout_sec
        exit_code: int | None = None
        current: dict[str, Any] | None = None

        def _finalization_heartbeat(stop_event: threading.Event, activity: str) -> None:
            while not stop_event.wait(0.8):
                ts = time.time()
                try:
                    with interprocess_file_lock(
                        _job_lock_path(job_id, ddir), timeout_sec=1.0
                    ) as acquired:
                        if not acquired:
                            continue
                        hb_path = _job_path(job_id, ddir)
                        if not hb_path.exists():
                            continue
                        raw_hb = read_json_with_retry(hb_path)
                        if not isinstance(raw_hb, dict):
                            continue
                        hb_status = raw_hb.get("status")
                        hb_error = raw_hb.get("error")
                        premature = (
                            hb_status == "failed"
                            and isinstance(hb_error, dict)
                            and hb_error.get("code") == "ORPHANED_JOB"
                        )
                        if hb_status == "running":
                            raw_hb["last_activity_at"] = ts
                            raw_hb["current_activity"] = activity
                            atomic_write_json(hb_path, raw_hb)
                        elif premature:
                            raw_hb["status"] = "running"
                            raw_hb["error"] = None
                            raw_hb["finished_at"] = None
                            raw_hb["last_activity_at"] = ts
                            raw_hb["current_activity"] = activity
                            atomic_write_json(hb_path, raw_hb)
                except (OSError, json.JSONDecodeError, ValueError):
                    continue

        try:
            while True:
                rc = proc.poll()
                if rc is not None:
                    exit_code = rc
                    break
                now_mono = time.monotonic()
                if timeout_sec > 0 and (now_mono - start_mono) >= timeout_sec:
                    timed_out = True
                    timeout_reason = "hard"
                    terminate_process_tree(proc)
                    exit_code = proc.poll()
                    break
                if idle_timeout_sec > 0:
                    if in_llm_step[0]:
                        relaxed_idle = max(idle_timeout_sec * 2, 150)
                        effective_idle = (
                            min(timeout_sec, relaxed_idle) if timeout_sec > 0 else relaxed_idle
                        )
                    else:
                        effective_idle = idle_timeout_sec
                    if (now_mono - last_activity_mono[0]) >= effective_idle:
                        timed_out = True
                        timeout_reason = "idle"
                        triggered_idle_sec = effective_idle
                        terminate_process_tree(proc)
                        exit_code = proc.poll()
                        break
                if max_steps > 0 and steps_count[0] >= max_steps:
                    timed_out = True
                    timeout_reason = "max_steps"
                    terminate_process_tree(proc)
                    exit_code = proc.poll()
                    break
                time.sleep(0.15)
            reader.join(timeout=2.0)

            with _LOCK:
                stopped = job_id in _STOP_REQUESTED
                _STOP_REQUESTED.discard(job_id)
                _ACTIVE_PROCS.pop(job_id, None)

            finished = time.time()
            # Refresh in-flight finalization state before parsing/applying so external waiters see activity.
            finalize_ts = time.time()
            try:
                with interprocess_file_lock(
                    _job_lock_path(job_id, ddir), timeout_sec=10.0
                ) as acquired:
                    if acquired:
                        touch_path = _job_path(job_id, ddir)
                        if touch_path.exists():
                            raw_touch = read_json_with_retry(touch_path)
                            if isinstance(raw_touch, dict) and raw_touch.get("status") == "running":
                                raw_touch["last_activity_at"] = finalize_ts
                                raw_touch["current_activity"] = "正在解析结果与应用变更…"
                                atomic_write_json(touch_path, raw_touch)
            except (OSError, json.JSONDecodeError, ValueError):
                pass
            last_activity_wall[0] = max(last_activity_wall[0], finalize_ts)
            current = load_job(job_id, ddir)
            current["exit_code"] = exit_code
            current["finished_at"] = finished
            current["duration_ms"] = int((finished - started) * 1000)
            current["steps_count"] = steps_count[0]
            current["last_activity_at"] = last_activity_wall[0]
            current["current_activity"] = current_activity[0]
            current["recent_activities"] = list(recent_activities)
            current["timeout_reason"] = timeout_reason

            parsed = parse_ndjson_summary(lpath, backend_type=plan.backend_type, tail_chars=12000)

            disk_stop_requested = False
            try:
                raw_disk = read_json_with_retry(_job_path(job_id, ddir))
                if isinstance(raw_disk, dict):
                    disk_stop_requested = bool(raw_disk.get("stop_requested"))
            except (OSError, json.JSONDecodeError, ValueError):
                disk_stop_requested = False
            stopped = stopped or disk_stop_requested

            if stopped:
                current["status"] = "stopped"
                current["error"] = None
                if disk_stop_requested:
                    current["stop_requested"] = True
            elif timed_out:
                current["status"] = "timed_out"
                if timeout_reason == "idle":
                    current["error"] = {"code": "TIMEOUT", "message": f"子代理连续 {triggered_idle_sec}s 无任何输出（疑似卡死），已自动终止回收。"}
                elif timeout_reason == "max_steps":
                    current["error"] = {"code": "TIMEOUT", "message": f"子代理执行步数达到上限 {max_steps} 步（疑似陷入循环），已自动终止回收。"}
                else:
                    current["error"] = {"code": "TIMEOUT", "message": f"任务超过总时长上限 {timeout_sec}s，已自动终止回收。"}
            elif exit_code == 0:
                current["status"] = "completed"
                current["error"] = None
            else:
                current["status"] = "failed"
                current["error"] = {"code": "ADAPTER_ERROR", "message": f"外部 CLI 退出码：{exit_code}"}
                if not stopped and not timed_out and exit_code != 0:
                    hit = detect_limit_error(parsed["summary"])
                    if not hit:
                        hit = detect_limit_error(read_log_tail(lpath, tail_chars=2000))
                    if hit:
                        current["error"] = {
                            "code": "SUBAGENT_LIMIT_REACHED",
                            "message": f"子代理触发 Token/配额/限流限制（{hit}），建议由主控 AGY 直接接管。",
                            "fallback_to_host": True,
                        }

            if wt_path and wt_path.exists():
                try:
                    changed_kwargs: dict[str, Any] = {}
                    if _accepts_keyword_callable(get_changed_files, "base_commit"):
                        changed_kwargs["base_commit"] = current.get("base_commit")
                    current["changed_files"] = [
                        item["path"] for item in get_changed_files(wt_path, **changed_kwargs)
                    ]
                except TurnoutError:
                    pass
            elif mode == "ro" and repo_root and ro_pre_dirty is not None:
                try:
                    post_dirty = has_uncommitted_changes(repo_root)
                    new_dirty = sorted(set(post_dirty) - set(ro_pre_dirty))
                    if new_dirty:
                        current["warning"] = f"只读模式下检测到工作区出现新未提交改动：{new_dirty}"
                except TurnoutError:
                    pass

            current["summary"] = parsed["summary"]
            if parsed.get("session_id"):
                current["session_id"] = parsed["session_id"]
            if parsed.get("usage") is not None:
                current["usage"] = _attach_usage_tps(parsed["usage"], current.get("duration_ms"))
            if current.get("status") == "completed":
                latest_cfg, _, _ = load_config(ddir)
                if (
                    latest_cfg.get("apply_policy") == "auto_apply"
                    and mode == "rw"
                    and wt_path
                    and wt_path.exists()
                    and repo_root
                    and current.get("changed_files")
                ):
                    max_snap = int(latest_cfg.get("limits", {}).get("max_snapshot_file_bytes", 10485760))
                    try:
                        with require_file_lock(
                            repo_lock_path(ddir, repo_root),
                            timeout_sec=30.0,
                        ):
                            hb_stop = threading.Event()
                            hb_thread = threading.Thread(
                                target=_finalization_heartbeat,
                                args=(hb_stop, "正在自动应用变更（auto_apply）…"),
                                daemon=True,
                            )
                            hb_thread.start()
                            try:
                                apply_res = apply_worktree_changes(
                                    job_id=job_id,
                                    repo_root=repo_root,
                                    worktree_path=wt_path,
                                    base_commit=str(base_commit or ""),
                                    force=False,
                                    max_file_bytes=max_snap,
                                    data_dir=ddir,
                                )
                            finally:
                                hb_stop.set()
                                hb_thread.join(timeout=2.0)
                        current["status"] = "applied"
                        current["applied_at"] = time.time()
                        current["auto_applied"] = True
                        current["snapshot_path"] = apply_res.get("snapshot_path")
                        current["error"] = None
                    except TurnoutError as exc:
                        current["status"] = "completed"
                        current["error"] = None
                        warn_msg = f"自动合入已跳过（{exc.code}：{exc.message}），请在面板审阅后手动应用。"
                        if current.get("warning"):
                            current["warning"] = f"{current['warning']}；{warn_msg}"
                        else:
                            current["warning"] = warn_msg
                    last_activity_wall[0] = max(last_activity_wall[0], time.time())
                    current["last_activity_at"] = last_activity_wall[0]
        except Exception as exc:
            if current is None:
                try:
                    current = load_job(job_id, ddir)
                except Exception:
                    current = {"job_id": job_id, "status": "failed"}
            current["status"] = "failed"
            if not current.get("finished_at"):
                current["finished_at"] = time.time()
            if current.get("duration_ms") is None:
                current["duration_ms"] = int((time.time() - started) * 1000)
            current["steps_count"] = steps_count[0]
            current["last_activity_at"] = last_activity_wall[0]
            current["current_activity"] = current_activity[0]
            current["recent_activities"] = list(recent_activities)
            if exit_code is not None and current.get("exit_code") is None:
                current["exit_code"] = exit_code
            current["error"] = {
                "code": "INTERNAL_ERROR",
                "message": f"任务监控线程内部异常：{exc}",
            }
        finally:
            if current is None:
                try:
                    current = load_job(job_id, ddir)
                except Exception:
                    current = {"job_id": job_id, "status": "failed"}
            try:
                with interprocess_file_lock(
                    _job_lock_path(job_id, ddir), timeout_sec=10.0
                ) as acquired:
                    if acquired:
                        path = _job_path(job_id, ddir)
                        latest: dict[str, Any] | None = None
                        try:
                            if path.exists():
                                raw_latest = read_json_with_retry(path)
                                if isinstance(raw_latest, dict):
                                    latest = raw_latest
                        except (OSError, json.JSONDecodeError, ValueError):
                            latest = None
                        latest_status = latest.get("status") if latest is not None else None
                        latest_error = latest.get("error") if latest is not None else None
                        premature_orphan = (
                            latest_status == "failed"
                            and isinstance(latest_error, dict)
                            and latest_error.get("code") == "ORPHANED_JOB"
                        )
                        latest_stop_requested = (
                            bool(latest.get("stop_requested")) if latest is not None else False
                        )
                        if latest_stop_requested:
                            current["stop_requested"] = True
                            if current.get("status") not in ("applied",):
                                current["status"] = "stopped"
                                current["error"] = None
                        if latest is not None and (latest_status == "running" or premature_orphan):
                            if current.get("status") in ("completed", "applied", "stopped"):
                                current["error"] = None
                            atomic_write_json(path, current)
            finally:
                _cleanup_plan_files(plan)
                with _LOCK:
                    _MONITOR_THREADS.pop(job_id, None)

    monitor_thread = threading.Thread(target=_monitor, daemon=True)
    with _LOCK:
        _MONITOR_THREADS[job_id] = monitor_thread
    monitor_thread.start()

    if use_stdin_pipe and proc.stdin is not None:
        stdin_data = (plan.stdin_text or "").encode("utf-8")

        def _write_stdin() -> None:
            assert proc.stdin is not None
            try:
                proc.stdin.write(stdin_data)
                proc.stdin.flush()
            except (OSError, ValueError):
                pass
            finally:
                try:
                    proc.stdin.close()
                except (OSError, ValueError):
                    pass

        stdin_thread = threading.Thread(target=_write_stdin, daemon=True)
        stdin_thread.start()

    if wait_sec > 0:
        monitor_thread.join(timeout=wait_sec)

    return _format_job_result(load_job(job_id, ddir), tail_chars=max_summary, data_dir=ddir)


def _is_pid_alive(pid: int | None) -> bool:
    """Return True if OS process `pid` is still running (cross-platform, zero subprocess)."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        SYNCHRONIZE = 0x00100000
        WAIT_TIMEOUT = 0x00000102
        WAIT_OBJECT_0 = 0x00000000
        ERROR_ACCESS_DENIED = 5
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        handle = kernel32.OpenProcess(SYNCHRONIZE, False, pid)
        if not handle:
            return ctypes.get_last_error() == ERROR_ACCESS_DENIED
        try:
            wait_result = kernel32.WaitForSingleObject(handle, 0)
            if wait_result == WAIT_TIMEOUT:
                return True
            if wait_result == WAIT_OBJECT_0:
                return False
            return True
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _resolve_await_timeout(
    initial_jobs: dict[str, dict[str, Any]],
    timeout_sec: int | None,
    data_dir: Path | None = None,
) -> int:
    """Resolve await timeout: explicit value, or max(job.timeout_sec) + watchdog finish buffer."""
    if timeout_sec is not None:
        return max(1, min(int(timeout_sec), _MAX_AWAIT_TIMEOUT_SEC))
    try:
        cfg, _, _ = load_config(data_dir)
        default_hard = int(cfg.get("limits", {}).get("default_timeout_sec", 300))
    except Exception:
        default_hard = 300
    job_timeouts: list[int] = []
    for job in initial_jobs.values():
        raw = job.get("timeout_sec")
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            if int(raw) <= 0:
                return 3600
            job_timeouts.append(int(raw))
        else:
            if default_hard <= 0:
                return 3600
            job_timeouts.append(default_hard)
    if not job_timeouts and default_hard <= 0:
        return 3600
    base_timeout = max(job_timeouts) if job_timeouts else default_hard
    return max(_AWAIT_WATCHDOG_BUFFER_SEC, min(base_timeout + _AWAIT_WATCHDOG_BUFFER_SEC, _MAX_AWAIT_TIMEOUT_SEC))


def _try_reconcile_orphaned_job(
    jid: str,
    job: dict[str, Any],
    dead_since: dict[str, float],
    now_mono: float,
    orphan_grace_sec: float,
    tail_chars: int,
    data_dir: Path | None,
) -> dict[str, Any]:
    """Mark a stuck 'running' job as failed (ORPHANED_JOB) when its PID is dead past grace window."""
    if job.get("status") != "running":
        dead_since.pop(jid, None)
        return job

    raw_pid = job.get("pid")
    if not isinstance(raw_pid, int) or isinstance(raw_pid, bool) or raw_pid <= 0:
        return job

    with _LOCK:
        mon = _MONITOR_THREADS.get(jid)
    if mon is not None and mon.is_alive():
        dead_since.pop(jid, None)
        return job

    if _is_pid_alive(raw_pid):
        dead_since.pop(jid, None)
        return job

    raw_mon_pid = job.get("monitor_pid")
    has_mon_pid = isinstance(raw_mon_pid, int) and not isinstance(raw_mon_pid, bool) and raw_mon_pid > 0
    mon_alive = False
    if has_mon_pid:
        mon_alive = _is_pid_alive(raw_mon_pid)
        required_grace = max(orphan_grace_sec, 120.0) if mon_alive else min(orphan_grace_sec, 0.5)
    else:
        required_grace = orphan_grace_sec

    first_seen = dead_since.get(jid)
    if first_seen is None:
        dead_since[jid] = now_mono
        return job
    if (now_mono - first_seen) < required_grace:
        return job
    if mon_alive:
        # Also require the job's own activity timestamp / file mtime to be quiet for the full grace period,
        # so a monitor actively finalizing (parse + auto_apply) is never falsely marked ORPHANED_JOB.
        try:
            job_mtime = _job_path(jid, data_dir).stat().st_mtime
        except OSError:
            job_mtime = 0.0
        try:
            last_activity = float(job.get("last_activity_at") or 0.0)
        except (TypeError, ValueError):
            last_activity = 0.0
        latest_seen = max(last_activity, job_mtime)
        wall_elapsed = time.time() - latest_seen
        if wall_elapsed < 0 or wall_elapsed > max(required_grace * 10.0, 3600.0):
            # Wall clock rolled back or jumped abnormally: fall back to monotonic elapsed since
            # the child was first observed dead instead of trusting wall-clock deltas.
            if (now_mono - first_seen) < required_grace:
                return job
        elif wall_elapsed < required_grace:
            return job

    finished = time.time()
    # Atomic read-check-write under per-job interprocess lock: only overwrite if disk status is still 'running'.
    with interprocess_file_lock(_job_lock_path(jid, data_dir), timeout_sec=10.0) as acquired:
        if not acquired:
            return job
        path = _job_path(jid, data_dir)
        latest: dict[str, Any] | None = None
        try:
            if path.exists():
                raw_latest = read_json_with_retry(path)
                if isinstance(raw_latest, dict):
                    latest = raw_latest
        except (OSError, json.JSONDecodeError, ValueError):
            latest = None
        if latest is None or latest.get("status") != "running":
            dead_since.pop(jid, None)
            return latest if latest is not None else job

        created = float(latest.get("created_at") or finished)
        latest["status"] = "failed"
        latest["finished_at"] = finished
        latest["duration_ms"] = max(0, int((finished - created) * 1000))
        latest["error"] = {
            "code": "ORPHANED_JOB",
            "message": f"监控连接已中断且子进程（PID {raw_pid}）已退出，任务已自动标记为失联失败。",
        }
        if not latest.get("summary") and latest.get("log_path"):
            try:
                tail = read_log_tail(Path(str(latest["log_path"])), tail_chars=tail_chars)
                if tail:
                    latest["summary"] = tail
            except OSError:
                pass
        atomic_write_json(path, latest)
    dead_since.pop(jid, None)
    return latest


def await_jobs(
    job_ids: list[str],
    any_mode: bool = False,
    timeout_sec: int | None = None,
    poll_interval_sec: float = 0.25,
    tail_chars: int = 1500,
    orphan_grace_sec: float = _DEFAULT_ORPHAN_GRACE_SEC,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Wait for jobs to reach a terminal status (zero-token waiter, watchdog-aligned & orphan-safe)."""
    if not isinstance(job_ids, list) or not job_ids:
        raise TurnoutError("INVALID_ARGUMENT", "job_ids 必须为非空列表。")
    ids: list[str] = []
    seen: set[str] = set()
    for raw_id in job_ids:
        jid = validate_job_id(raw_id)
        if jid not in seen:
            seen.add(jid)
            ids.append(jid)
    poll_interval_sec = max(0.05, min(float(poll_interval_sec), 5.0))
    safe_tail = max(100, min(int(tail_chars), 4000))
    safe_orphan_grace = max(0.0, min(float(orphan_grace_sec), 60.0))

    started = time.monotonic()
    jobs: dict[str, dict[str, Any]] = {jid: load_job(jid, data_dir) for jid in ids}
    effective_timeout = _resolve_await_timeout(jobs, timeout_sec, data_dir=data_dir)
    dead_since: dict[str, float] = {}
    first_pass = True
    all_done = False
    any_done = False
    while True:
        now_mono = time.monotonic()
        all_done = True
        any_done = False
        for jid in ids:
            job = jobs[jid] if first_pass else load_job(jid, data_dir)
            if job.get("status") not in TERMINAL_STATUSES:
                job = _try_reconcile_orphaned_job(
                    jid,
                    job,
                    dead_since,
                    now_mono,
                    safe_orphan_grace,
                    safe_tail,
                    data_dir,
                )
            jobs[jid] = job
            if job.get("status") in TERMINAL_STATUSES:
                any_done = True
            else:
                all_done = False
        first_pass = False
        if any_done if any_mode else all_done:
            break
        elapsed = time.monotonic() - started
        if elapsed >= effective_timeout:
            break
        time.sleep(min(poll_interval_sec, max(0.01, effective_timeout - elapsed)))
    formatted = [_format_job_result(jobs[jid], tail_chars=safe_tail, data_dir=data_dir) for jid in ids]
    return {
        "jobs": formatted,
        "all_done": all_done,
        "any_done": any_done,
        "timed_out": not (any_done if any_mode else all_done),
        "effective_timeout_sec": effective_timeout,
        "elapsed_ms": int((time.monotonic() - started) * 1000),
    }


def get_job_status(
    job_id: str,
    tail_chars: int = 1500,
    data_dir: Path | None = None,
    include_details: bool = False,
) -> dict[str, Any]:
    safe_tail = max(100, min(int(tail_chars), 12000 if include_details else 4000))
    job = load_job(job_id, data_dir)
    return _format_job_result(job, tail_chars=safe_tail, data_dir=data_dir, include_details=include_details)


def stop_job(job_id: str, data_dir: Path | None = None) -> dict[str, Any]:
    ddir = data_dir or get_data_dir()
    job = load_job(job_id, ddir)
    if job["status"] != "running":
        raise TurnoutError("INVALID_STATE", f"任务当前状态为 {job['status']}，无法停止。")
    with _LOCK:
        proc = _ACTIVE_PROCS.get(job_id)
        mon = _MONITOR_THREADS.get(job_id)
        if proc is not None:
            _STOP_REQUESTED.add(job_id)
    if proc is not None:
        terminate_process_tree(proc)
        if mon is not None:
            mon.join(timeout=5.0)
        return get_job_status(job_id, data_dir=ddir)

    child_pid = job.get("pid")
    monitor_pid = job.get("monitor_pid")
    mon_alive = (
        isinstance(monitor_pid, int)
        and not isinstance(monitor_pid, bool)
        and monitor_pid > 0
        and _is_pid_alive(monitor_pid)
    )

    if mon_alive:
        # Persist stop_requested before signaling the child so the live monitor can never
        # race ahead and finalize the job as completed/failed after the child exits.
        with interprocess_file_lock(_job_lock_path(job_id, ddir), timeout_sec=10.0) as acquired:
            if not acquired:
                raise TurnoutError("LOCK_TIMEOUT", f"获取任务锁超时：{job_id}")
            latest = load_job(job_id, ddir)
            if latest.get("status") != "running":
                raise TurnoutError("INVALID_STATE", f"任务当前状态为 {latest.get('status')}，无法停止。")
            latest["stop_requested"] = True
            save_job(latest, ddir)
        _terminate_external_process(child_pid)
    else:
        # Best-effort external process-tree kill when invoked from turnoutctl CLI.
        _terminate_external_process(child_pid)
        with interprocess_file_lock(_job_lock_path(job_id, ddir), timeout_sec=10.0) as acquired:
            if not acquired:
                raise TurnoutError("LOCK_TIMEOUT", f"获取任务锁超时：{job_id}")
            latest = load_job(job_id, ddir)
            if latest.get("status") != "running":
                raise TurnoutError("INVALID_STATE", f"任务当前状态为 {latest.get('status')}，无法停止。")
            finished = time.time()
            created = float(latest.get("created_at") or finished)
            latest["status"] = "stopped"
            latest["finished_at"] = finished
            latest["duration_ms"] = max(0, int((finished - created) * 1000))
            latest["error"] = None
            save_job(latest, ddir)

    if mon_alive and monitor_pid != os.getpid():
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            try:
                cur = load_job(job_id, ddir)
            except TurnoutError:
                break
            if cur.get("status") != "running":
                break
            if not _is_pid_alive(monitor_pid):
                break
            time.sleep(0.05)
        try:
            cur = load_job(job_id, ddir)
        except TurnoutError:
            cur = {}
        if cur.get("status") == "running" and not _is_pid_alive(monitor_pid):
            with interprocess_file_lock(_job_lock_path(job_id, ddir), timeout_sec=10.0) as acquired:
                if acquired:
                    latest = load_job(job_id, ddir)
                    if latest.get("status") == "running":
                        finished = time.time()
                        created = float(latest.get("created_at") or finished)
                        latest["status"] = "stopped"
                        latest["finished_at"] = finished
                        latest["duration_ms"] = max(0, int((finished - created) * 1000))
                        latest["error"] = None
                        save_job(latest, ddir)
    return get_job_status(job_id, data_dir=ddir)


def diff_job(job_id: str, data_dir: Path | None = None) -> dict[str, Any]:
    cfg, _, _ = load_config(data_dir)
    job = load_job(job_id, data_dir)
    wt = job.get("worktree_path")
    if not wt:
        raise TurnoutError("INVALID_STATE", f"任务 {job_id} 没有关联的 Git Worktree。")
    max_bytes = int(cfg.get("limits", {}).get("max_diff_ui_bytes", 262144))
    diff_kwargs: dict[str, Any] = {"max_bytes": max_bytes}
    if _accepts_keyword_callable(generate_diff, "base_commit"):
        diff_kwargs["base_commit"] = job.get("base_commit")
    return generate_diff(Path(wt), **diff_kwargs)


def apply_job(job_id: str, force: bool = False, data_dir: Path | None = None) -> dict[str, Any]:
    ddir = data_dir or get_data_dir()
    cfg, _, _ = load_config(ddir)
    job = load_job(job_id, ddir)
    if job["status"] not in ("completed", "reverted", "timed_out", "stopped"):
        raise TurnoutError("INVALID_STATE", f"任务 {job_id} 状态为 {job['status']}，不允许合入。")
    if job["status"] in ("timed_out", "stopped") and not bool(job.get("changed_files")):
        raise TurnoutError("INVALID_STATE", f"任务 {job_id} 状态为 {job['status']}，不允许合入。")
    if not job.get("worktree_path") or not job.get("repo_root"):
        raise TurnoutError("INVALID_STATE", f"任务 {job_id} 状态为 {job['status']}，不允许合入。")
    if not Path(str(job["worktree_path"])).exists():
        raise TurnoutError("INVALID_STATE", f"任务 {job_id} 关联的隔离工作树已不存在，无法重新应用。")
    repo_root = Path(str(job["repo_root"]))
    max_snap = int(cfg.get("limits", {}).get("max_snapshot_file_bytes", 10485760))
    with require_file_lock(
        repo_lock_path(ddir, repo_root),
        timeout_sec=30.0,
    ):
        with interprocess_file_lock(_job_lock_path(job_id, ddir), timeout_sec=10.0) as acquired:
            if not acquired:
                raise TurnoutError("LOCK_TIMEOUT", f"获取任务锁超时：{job_id}")
            job = load_job(job_id, ddir)
            if job["status"] not in ("completed", "reverted", "timed_out", "stopped"):
                raise TurnoutError("INVALID_STATE", f"任务 {job_id} 状态为 {job['status']}，不允许合入。")
            if job["status"] in ("timed_out", "stopped") and not bool(job.get("changed_files")):
                raise TurnoutError("INVALID_STATE", f"任务 {job_id} 状态为 {job['status']}，不允许合入。")
            if not job.get("worktree_path") or not job.get("repo_root"):
                raise TurnoutError("INVALID_STATE", f"任务 {job_id} 状态为 {job['status']}，不允许合入。")
            if not Path(str(job["worktree_path"])).exists():
                raise TurnoutError("INVALID_STATE", f"任务 {job_id} 关联的隔离工作树已不存在，无法重新应用。")
            res = apply_worktree_changes(
                job_id=job_id,
                repo_root=Path(job["repo_root"]),
                worktree_path=Path(job["worktree_path"]),
                base_commit=str(job.get("base_commit") or ""),
                force=force,
                max_file_bytes=max_snap,
                data_dir=ddir,
            )
            job["status"] = "applied"
            job["applied_at"] = time.time()
            job["snapshot_path"] = res.get("snapshot_path")
            job["error"] = None
            save_job(job, ddir)
    return {"job_id": job_id, "status": "applied", **res}


def undo_job(job_id: str, force: bool = False, data_dir: Path | None = None) -> dict[str, Any]:
    ddir = data_dir or get_data_dir()
    job = load_job(job_id, ddir)
    if job["status"] != "applied":
        raise TurnoutError("INVALID_STATE", f"任务 {job_id} 状态为 {job['status']}，无法撤回。")
    repo_root_raw = job.get("repo_root")
    if not repo_root_raw:
        try:
            manifest = read_json_with_retry(snapshots_dir(ddir) / validate_job_id(job_id) / "manifest.json")
            if isinstance(manifest, dict) and manifest.get("repo_root"):
                repo_root_raw = manifest["repo_root"]
        except (OSError, json.JSONDecodeError, ValueError):
            repo_root_raw = None
    repo_root = Path(str(repo_root_raw)) if repo_root_raw else None

    def _do_undo() -> dict[str, Any]:
        with interprocess_file_lock(_job_lock_path(job_id, ddir), timeout_sec=10.0) as acquired:
            if not acquired:
                raise TurnoutError("LOCK_TIMEOUT", f"获取任务锁超时：{job_id}")
            cur = load_job(job_id, ddir)
            if cur["status"] != "applied":
                raise TurnoutError("INVALID_STATE", f"任务 {job_id} 状态为 {cur['status']}，无法撤回。")
            res = undo_snapshot(job_id, force=force, data_dir=ddir)
            cur["status"] = "reverted"
            cur["reverted_at"] = time.time()
            save_job(cur, ddir)
            return {"job_id": job_id, "status": "reverted", **res}

    if repo_root is not None:
        with require_file_lock(
            repo_lock_path(ddir, repo_root),
            timeout_sec=30.0,
        ):
            return _do_undo()
    return _do_undo()


def discard_job(job_id: str, data_dir: Path | None = None) -> dict[str, Any]:
    ddir = data_dir or get_data_dir()
    job = load_job(job_id, ddir)
    if job["status"] == "running":
        raise TurnoutError("INVALID_STATE", "运行中的任务请先执行 stop。")
    if job["status"] == "applied":
        raise TurnoutError("INVALID_STATE", "已合入的任务请先执行 undo 撤回后再丢弃。")
    wt = job.get("worktree_path")
    rr = job.get("repo_root")
    lock_repo: Path | None = None
    if rr:
        lock_repo = Path(str(rr))
    elif wt:
        lock_repo = Path(str(wt)).parent

    def _do_discard() -> dict[str, Any]:
        with interprocess_file_lock(_job_lock_path(job_id, ddir), timeout_sec=10.0) as acquired:
            if not acquired:
                raise TurnoutError("LOCK_TIMEOUT", f"获取任务锁超时：{job_id}")
            cur = load_job(job_id, ddir)
            if cur["status"] == "running":
                raise TurnoutError("INVALID_STATE", "运行中的任务请先执行 stop。")
            if cur["status"] == "applied":
                raise TurnoutError("INVALID_STATE", "已合入的任务请先执行 undo 撤回后再丢弃。")
            wt_now = cur.get("worktree_path")
            rr_now = cur.get("repo_root")
            if wt_now:
                remove_worktree(
                    Path(rr_now) if rr_now else Path(wt_now).parent,
                    Path(wt_now),
                    data_dir=ddir,
                )
            cur["status"] = "discarded"
            cur["worktree_path"] = None
            save_job(cur, ddir)
            return {"job_id": job_id, "status": "discarded"}

    if lock_repo is not None:
        with require_file_lock(
            repo_lock_path(ddir, lock_repo),
            timeout_sec=30.0,
        ):
            return _do_discard()
    return _do_discard()


def cleanup_expired(data_dir: Path | None = None) -> dict[str, int]:
    """Remove expired logs and snapshots safely without deleting active worktrees."""
    cfg, _, _ = load_config(data_dir)
    limits = cfg.get("limits", {})
    log_days = int(limits.get("log_retention_days", 7))
    snap_days = int(limits.get("snapshot_retention_days", 14))
    now = time.time()
    removed_logs = 0
    removed_snaps = 0

    for item in list_jobs(limit=500, data_dir=data_dir):
        age_days = (now - float(item.get("finished_at") or item.get("created_at") or now)) / 86400.0
        if item.get("status") in ("completed", "failed", "stopped", "timed_out", "discarded", "reverted"):
            if age_days > log_days and not item.get("worktree_path"):
                lp = Path(item["log_path"])
                if lp.exists():
                    lp.unlink(missing_ok=True)
                    removed_logs += 1

    sroot = snapshots_dir(data_dir)
    if sroot.exists():
        for sdir in sroot.iterdir():
            if not sdir.is_dir():
                continue
            age_days = (now - sdir.stat().st_mtime) / 86400.0
            if age_days > snap_days:
                import shutil

                shutil.rmtree(sdir, ignore_errors=True)
                removed_snaps += 1

    return {"removed_logs": removed_logs, "removed_snapshots": removed_snaps}
