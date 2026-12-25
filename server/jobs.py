"""Async job execution, process-tree termination, log redaction, and retention cleanup."""

from __future__ import annotations

import hashlib
import json
import inspect
import os
import posixpath
import re
import secrets
import signal
import subprocess
import threading
import time
from collections import OrderedDict
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from server import swarm
from server.acceptance import (
    ACCEPTANCE_FAILED_FLAG,
    ACCEPTANCE_REVIEW_REQUIRED_CODE,
    STATIC_CHECK_FLAG,
    build_impact_map,
    evaluate_acceptance_risk,
    format_acceptance_risk_compact,
    format_static_check_compact,
    normalize_criteria,
    parse_acceptance_report,
    run_static_sanity_check,
)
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
    JOB_ID_RE,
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
    worktrees_dir,
)
from server.file_lock import (
    interprocess_file_lock,
    read_json_with_retry,
    repo_lock_path,
    require_file_lock,
)
from server.snapshot import apply_worktree_changes, undo_snapshot
from server.worktree import (
    build_change_fingerprint,
    check_files_out_of_scope,
    create_worktree,
    detect_repo_root,
    generate_diff,
    get_changed_files,
    has_uncommitted_changes,
    remove_worktree,
    sync_worktree_to_base,
)

_ORIG_SELECT_BACKEND = select_backend
_ORIG_CREATE_WORKTREE = create_worktree

TERMINAL_STATUSES = frozenset({"completed", "applied", "reverted", "failed", "timed_out", "stopped", "discarded"})
_AWAIT_WATCHDOG_BUFFER_SEC = 15
_MAX_AWAIT_TIMEOUT_SEC = 3660
_DEFAULT_ORPHAN_GRACE_SEC = 15.0
RO_WORKTREE_TTL_SEC = 24 * 3600
DEFAULT_WARM_SESSION_TTL_SEC = 1200
DEFAULT_WARM_SESSION_MAX_STEPS = 25
DEFAULT_WARM_SESSION_MAX_OUTPUT_TOKENS = 60000

_ACTIVE_PROCS: dict[str, subprocess.Popen[Any]] = {}
_MONITOR_THREADS: dict[str, threading.Thread] = {}
_STOP_REQUESTED: set[str] = set()
_LOCK = threading.Lock()
_QUEUE_LOCK = threading.RLock()
_JOB_IO_LOCK = threading.Lock()
_CAN_REATTACH: bool = False


def enable_monitor_reattach(enabled: bool = True) -> None:
    """Allow this process (MCP server) to re-attach monitors to live detached jobs."""
    global _CAN_REATTACH
    _CAN_REATTACH = bool(enabled)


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
    """Return IDs of currently running/queued jobs sorted by created_at ascending."""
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
        if not isinstance(job, dict) or job.get("status") not in ("running", "queued"):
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


def _normalize_rel_files(
    files: list[str] | None,
    repo_root: str | None,
) -> set[str]:
    """Normalize file paths for overlap comparison (relativized to repo root when possible)."""
    if not files:
        return set()
    repo_norm = ""
    if repo_root:
        repo_text = str(repo_root).strip()
        if repo_text:
            try:
                repo_text = str(Path(repo_text).resolve())
            except (OSError, ValueError):
                pass
            repo_norm = posixpath.normpath(repo_text.replace("\\", "/"))
            if os.name == "nt":
                repo_norm = repo_norm.lower()
    normalized: set[str] = set()
    for raw in files:
        if not isinstance(raw, str):
            continue
        text = raw.strip().replace("\\", "/")
        if not text:
            continue
        is_abs = text.startswith("/") or bool(re.match(r"^[A-Za-z]:/", text))
        if is_abs:
            try:
                text = str(Path(raw.strip()).resolve()).replace("\\", "/")
            except (OSError, ValueError):
                pass
        text = posixpath.normpath(text)
        if os.name == "nt":
            text = text.lower()
        if is_abs and repo_norm:
            prefix = repo_norm.rstrip("/") + "/"
            if text.startswith(prefix):
                text = text[len(prefix):]
            elif text == repo_norm:
                continue
        while text.startswith("./"):
            text = text[2:]
        if not text or text == ".":
            continue
        normalized.add(text)
    return normalized


def _resolve_auto_target_route(
    cfg: dict[str, Any],
    backend: str,
    tier: str,
    mode: str,
) -> tuple[str, str | None]:
    """Resolve target backend/model for auto session selection without launching."""
    requested = str(backend or "auto").strip() or "auto"
    if select_backend is _ORIG_SELECT_BACKEND:
        try:
            bname, _bcfg, route_model, _warn = resolve_route(
                cfg, requested=requested, tier=tier, mode=mode
            )
        except TurnoutError:
            return requested, None
        return str(bname or requested), (str(route_model).strip() or None if route_model else None)
    try:
        selected = select_backend(cfg, requested=requested, tier=tier, mode=mode)
    except TurnoutError:
        return requested, None
    if selected and selected[0]:
        return str(selected[0]), None
    return requested, None


def _backend_warm_ttl_sec(cfg: dict[str, Any], backend_name: str | None) -> int:
    backends = cfg.get("backends") if isinstance(cfg, dict) else None
    bcfg = backends.get(backend_name or "") if isinstance(backends, dict) else None
    raw = bcfg.get("warm_session_ttl_min") if isinstance(bcfg, dict) else None
    if isinstance(raw, int) and not isinstance(raw, bool) and 0 <= raw <= 1440:
        return raw * 60
    return DEFAULT_WARM_SESSION_TTL_SEC


def _resolve_auto_session_candidate(
    data_dir: Path,
    conversation_id: str | None,
    repo_root: str | None,
    target_files: list[str] | None,
    target_backend: str | None,
    target_model: str | None,
    mode: str,
    use_worktree: bool,
    now_ts: float | None = None,
    ttl_sec: float = DEFAULT_WARM_SESSION_TTL_SEC,
) -> str | None:
    """Pick the best deterministic warm session candidate for session_id='auto'."""
    if ttl_sec <= 0:
        return None
    target_set = _normalize_rel_files(target_files, repo_root)
    if not target_set:
        return None
    jdir = jobs_dir(data_dir)
    if not jdir.exists():
        return None
    all_jobs: list[dict[str, Any]] = []
    with _JOB_IO_LOCK:
        for p in jdir.glob("job_*.json"):
            try:
                raw = read_json_with_retry(p)
            except (OSError, json.JSONDecodeError, ValueError):
                continue
            if isinstance(raw, dict):
                all_jobs.append(raw)
    if not all_jobs:
        return None
    busy_sessions: set[str] = set()
    for job in all_jobs:
        if job.get("status") not in ("running", "queued"):
            continue
        raw_sids: list[Any] = [job.get("session_id")]
        spec = job.get("launch_spec")
        if isinstance(spec, dict):
            raw_sids.append(spec.get("session_id"))
        for raw_sid in raw_sids:
            if isinstance(raw_sid, str) and raw_sid.strip():
                busy_sessions.add(raw_sid.strip())
    now = time.time() if now_ts is None else float(now_ts)
    conv_filter = (
        _sanitize_conversation_id(conversation_id)
        if isinstance(conversation_id, str) and conversation_id.strip()
        else None
    )
    target_backend_clean = str(target_backend or "").strip()
    backend_filter = (
        target_backend_clean
        if target_backend_clean and target_backend_clean.lower() != "auto"
        else None
    )
    target_model_clean = str(target_model or "").strip()
    target_repo_norm = _normalize_fs_path(repo_root) if repo_root else None
    best: tuple[tuple[int, float, float], str] | None = None
    for cand in all_jobs:
        cand_session = str(cand.get("session_id") or "").strip()
        if (
            not cand_session
            or cand_session.lower() == "auto"
            or cand_session in busy_sessions
        ):
            continue
        if cand.get("status") not in ("completed", "applied"):
            continue
        if cand.get("worktree_handed_off_to"):
            continue
        if conv_filter is not None:
            if _sanitize_conversation_id(cand.get("conversation_id")) != conv_filter:
                continue
        if target_repo_norm is not None:
            if _normalize_fs_path(cand.get("repo_root")) != target_repo_norm:
                continue
        if backend_filter:
            if str(cand.get("backend") or "").strip() != backend_filter:
                continue
        if target_model_clean:
            cand_model = str(cand.get("model") or "").strip()
            if cand_model and cand_model != target_model_clean:
                continue
        cand_mode = str(cand.get("mode") or "").strip()
        if mode == "ro":
            if cand_mode != "ro":
                continue
            if not use_worktree and str(cand.get("worktree_path") or "").strip():
                continue
        elif mode == "rw" and use_worktree:
            if not str(cand.get("worktree_path") or "").strip():
                continue
            if cand_mode == "ro":
                pass
            elif not (cand_mode == "rw" and cand.get("status") == "applied"):
                continue
        fin_raw = cand.get("finished_at") or cand.get("created_at")
        if fin_raw is None:
            continue
        try:
            fin = float(fin_raw)
        except (TypeError, ValueError):
            continue
        if (now - fin) > float(ttl_sec):
            continue
        try:
            steps = float(cand.get("steps_count") or 0)
        except (TypeError, ValueError):
            steps = 0.0
        if steps > DEFAULT_WARM_SESSION_MAX_STEPS:
            continue
        usage = cand.get("usage")
        if not isinstance(usage, dict):
            usage = {}
        try:
            output_tokens = float(usage.get("output_tokens") or 0)
        except (TypeError, ValueError):
            output_tokens = 0.0
        try:
            reasoning_tokens = float(usage.get("reasoning_tokens") or 0)
        except (TypeError, ValueError):
            reasoning_tokens = 0.0
        if (output_tokens + reasoning_tokens) > DEFAULT_WARM_SESSION_MAX_OUTPUT_TOKENS:
            continue
        raw_cand_files: list[Any] = []
        for raw_field in (cand.get("prompt_files"), cand.get("changed_files")):
            if isinstance(raw_field, (list, tuple, set)):
                raw_cand_files.extend(raw_field)
        cand_files = _normalize_rel_files(raw_cand_files, repo_root)
        overlap = target_set & cand_files
        if not overlap:
            continue
        overlap_ratio = len(overlap) / len(target_set)
        if overlap_ratio < 0.5:
            continue
        is_subset = 1 if target_set <= cand_files else 0
        key = (is_subset, overlap_ratio, fin)
        if best is None or key > best[0]:
            best = (key, cand_session)
    return best[1] if best is not None else None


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
    target = _normalize_fs_path(wt_path)
    if target is None:
        return None
    jdir = jobs_dir(data_dir)
    if not jdir.exists():
        return None
    with _JOB_IO_LOCK:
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
    with interprocess_file_lock(_job_lock_path(prior_job_id, data_dir), timeout_sec=10.0) as acquired:
        if not acquired:
            raise TurnoutError("LOCK_TIMEOUT", f"获取任务锁超时：{prior_job_id}")
        latest = load_job(prior_job_id, data_dir)
        if latest.get("worktree_handed_off_to"):
            raise TurnoutError("INVALID_STATE", "原会话关联的 Worktree 已移交，无法复用。")
        latest["worktree_handed_off_to"] = new_job_id
        save_job(latest, data_dir)


def _release_worktree_handoff(prior_job_id: str, new_job_id: str, data_dir: Path) -> None:
    try:
        with interprocess_file_lock(_job_lock_path(prior_job_id, data_dir), timeout_sec=5.0) as acquired:
            if not acquired:
                return
            latest = load_job(prior_job_id, data_dir)
            if latest.get("worktree_handed_off_to") == new_job_id:
                latest.pop("worktree_handed_off_to", None)
                save_job(latest, data_dir)
    except (TurnoutError, OSError):
        pass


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
            if isinstance(summary, str) and len(summary) > 4000:
                job["summary"] = _truncate_summary(summary, 4000)
            if job.get("status") in ("running", "queued"):
                job["summary"] = ""
            has_full_prompt = bool(job.get("prompt") or job.get("assembled_prompt"))
            job["has_full_prompt"] = has_full_prompt
            for heavy_field in (
                "prompt",
                "assembled_prompt",
                "prompt_files",
                "prompt_context",
                "prompt_verify",
                "launch_spec",
            ):
                job.pop(heavy_field, None)
            job["swarm_id"] = job.get("swarm_id")
            job["task_type"] = job.get("task_type")
            job["current_activity"] = str(job.get("current_activity") or "")
            job["recent_activities"] = list(job.get("recent_activities") or [])
            job["usage"] = _attach_usage_tps(job.get("usage"), job.get("duration_ms"))
            job["cache_hit_rate"] = compute_cache_hit_rate(job.get("usage"))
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
            job["can_undo"] = _job_can_undo(job)
            job["can_discard"] = bool(
                job.get("status") in ("completed", "reverted", "stopped", "failed", "timed_out")
                and job.get("worktree_path")
            )
            items.append(job)
    items.sort(key=lambda x: float(x.get("created_at", 0.0)), reverse=True)
    return items[:limit]


def list_swarm_jobs(swarm_id: str, data_dir: Path | None = None) -> list[dict[str, Any]]:
    """Return public job dicts belonging to a swarm, stripping internal launch_spec."""
    ddir = Path(data_dir) if data_dir is not None else get_data_dir()
    record = swarm.load_swarm(swarm_id, ddir)
    record_ids = [
        str(job_id)
        for job_id in (record.get("job_ids") or [])
        if isinstance(job_id, str) and job_id
    ]
    all_public = list_jobs(limit=100000, data_dir=ddir)
    by_id = {str(job.get("job_id")): job for job in all_public if job.get("job_id")}
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for job_id in record_ids:
        job = by_id.get(job_id)
        if job is not None and job_id not in seen:
            items.append(job)
            seen.add(job_id)
    for job in all_public:
        job_id = str(job.get("job_id") or "")
        if job.get("swarm_id") == swarm_id and job_id not in seen:
            items.append(job)
            seen.add(job_id)
    items.sort(key=lambda item: float(item.get("created_at") or 0.0), reverse=True)
    return items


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


_LOG_EVENTS_CACHE: OrderedDict[tuple[str, int], tuple[int, int, list[dict[str, Any]]]] = OrderedDict()
_LOG_EVENTS_CACHE_LOCK = threading.Lock()
_LOG_EVENTS_CACHE_MAX = 32
_LOG_EVENTS_READ_MAX_BYTES = 8 * 1024 * 1024
_LOG_EVENTS_LIMIT = 2000
MAX_TAIL_EVENTS_CHARS = 12000
MAX_TAIL_EVENTS_BUDGET_CHARS = 384000
MAX_TAIL_CHUNK_BYTES = 262144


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
    key_path = str(lpath)
    with _LOG_EVENTS_CACHE_LOCK:
        stale_keys = [key for key in _LOG_EVENTS_CACHE if key[0] == key_path]
        for key in stale_keys:
            _LOG_EVENTS_CACHE.pop(key, None)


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
            entry = _LOG_EVENTS_CACHE.get(cache_key)
            if entry is not None and entry[0] == size and entry[1] == st.st_mtime_ns:
                cached = entry[2]
                _LOG_EVENTS_CACHE.move_to_end(cache_key)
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
                _LOG_EVENTS_CACHE[cache_key] = (size, st.st_mtime_ns, [dict(ev) for ev in parsed])
                _LOG_EVENTS_CACHE.move_to_end(cache_key)
                while len(_LOG_EVENTS_CACHE) > _LOG_EVENTS_CACHE_MAX:
                    _LOG_EVENTS_CACHE.popitem(last=False)
            events = [dict(ev) for ev in parsed]
    except OSError:
        events = []
    events = _bound_tail_events(events)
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
    try:
        if not lpath.exists():
            return
        text = lpath.read_text(encoding="utf-8", errors="replace")
        redacted = redact_secrets(text)
        if redacted != text:
            with lpath.open("w", encoding="utf-8", newline="") as fh:
                fh.write(redacted)
            _invalidate_log_events_cache(lpath)
    except OSError:
        pass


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
    criteria: list[str] | None = None,
) -> str:
    """Assemble the worker prompt with optional structured brief sections."""
    norm_type: str | None = None
    if isinstance(task_type, str) and task_type.strip():
        norm_type = task_type.strip().lower()
        if norm_type not in VALID_TASK_TYPES:
            raise TurnoutError("INVALID_ARGUMENT", f"不支持的 task_type：{task_type}")
    try:
        norm_criteria = normalize_criteria(criteria)
    except ValueError as exc:
        raise TurnoutError("INVALID_ARGUMENT", f"criteria 参数非法：{exc}") from exc
    norm_files = [str(f).strip() for f in (files or []) if isinstance(f, str) and str(f).strip()]
    norm_context = context.strip() if isinstance(context, str) else ""
    norm_verify = verify.strip() if isinstance(verify, str) else ""

    if (
        not norm_type
        and not norm_files
        and not norm_context
        and not norm_verify
        and not norm_criteria
    ):
        if (
            use_preamble
            and not is_resumed
            and not prompt.lstrip().startswith("[Turnout Headless Worker]")
        ):
            return f"{HEADLESS_WORKER_PREAMBLE}\n\n{prompt}"
        return prompt

    protocol: str | None = TASK_TYPE_OUTPUT_PROTOCOLS[norm_type] if norm_type else None
    if norm_type == "review" and norm_criteria:
        protocol = (
            "Task type: REVIEW (read-only). Do NOT edit any file. "
            "Business-First + Diff-First: verify each Acceptance Criterion FIRST against the diff, "
            "emitting exact lines `[PASS|FAIL|UNVERIFIED] #N <criterion> | <code/runtime evidence or gap>` "
            "(one per criterion); do NOT treat formatting or passing tests as proof of business satisfaction, "
            "and honestly mark runtime/UI/untestable criteria as UNVERIFIED. "
            "Then inspect the diff (start with `git diff -- <files>`; read full file only for brand-new untracked files; "
            "inspect surrounding lines only where needed to verify changed hunks—do NOT read untouched sections of large files) "
            "and list real code/cross-file contract defects as `[BLOCKER|MINOR] file_path:line | issue | fix`."
        )
    elif norm_criteria:
        base_protocol = TASK_TYPE_OUTPUT_PROTOCOLS[norm_type] if norm_type else ""
        self_check_protocol = (
            "End your final summary with self-check lines "
            "`[SELF_PASS|SELF_FAIL|SELF_UNVERIFIED] #N | <concrete evidence>` for each Acceptance Criterion listed below "
            "(self-reported only; do NOT claim independent review)."
        )
        protocol = (
            f"{base_protocol} {self_check_protocol}" if base_protocol else self_check_protocol
        )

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
    if norm_criteria:
        sections.append(
            "Acceptance Criteria:\n"
            + "\n".join(f"{idx}. {item}" for idx, item in enumerate(norm_criteria, start=1))
        )
    if norm_context:
        sections.append(f"Context / Contracts:\n{norm_context}")
    if norm_verify:
        sections.append(f"Verification:\n{norm_verify}")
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
    out["cache_hit_rate"] = compute_cache_hit_rate(out)
    return out


def _declared_scope_files(job: dict[str, Any]) -> Any:
    """Return prompt_files only for rw jobs whose worktree was not handed off."""
    if job.get("mode") != "rw" or job.get("worktree_handed_off_to"):
        return None
    return job.get("prompt_files")


def _check_out_of_scope_gate(
    job: dict[str, Any],
    pending_changes: list[dict[str, Any]],
) -> list[str]:
    """Return pending changes outside declared scope (no gate for ro/handed-off jobs)."""
    declared = _declared_scope_files(job)
    if declared is None:
        return []
    return check_files_out_of_scope(
        pending_changes,
        declared,
        repo_root=job.get("repo_root"),
    )


def _git_state_fingerprint(repo_root: Path) -> tuple[str | None, str | None]:
    """Best-effort (HEAD oid, sha256 of git diff) for ro write-leak detection."""

    def _run(args: list[str]) -> bytes | None:
        try:
            proc = subprocess.run(
                ["git", "-C", str(repo_root), *args],
                capture_output=True,
                timeout=15,
                check=False,
                shell=False,
            )
        except (OSError, subprocess.SubprocessError):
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
    """Compute and persist change_fingerprint + out_of_scope_files on a job."""
    wt_raw = job.get("worktree_path")
    if not wt_raw:
        return None
    if not raw_changes:
        job.pop("static_check", None)
        job.pop("impact_map", None)
        if raw_changes is None:
            return None
    static_res: dict[str, Any] | None = None
    if raw_changes:
        try:
            static_res = run_static_sanity_check(Path(str(wt_raw)), raw_changes)
            job["static_check"] = static_res
        except Exception as exc:
            static_res = {
                "passed": False,
                "checked_files": 0,
                "issues": [
                    {
                        "path": "<static_check>",
                        "kind": "internal_error",
                        "line": 0,
                        "message": f"静态体检执行异常: {type(exc).__name__}",
                    }
                ],
                "truncated_issues": 0,
            }
            job["static_check"] = static_res
    fp_kwargs: dict[str, Any] = {
        "declared_files": _declared_scope_files(job),
        "repo_root": job.get("repo_root"),
        "base_commit": job.get("base_commit"),
    }
    if static_res and not static_res.get("passed"):
        fp_kwargs["extra_flags"] = [STATIC_CHECK_FLAG]
    fingerprint = build_change_fingerprint(str(wt_raw), raw_changes, **fp_kwargs)
    if fingerprint is None:
        job.pop("change_fingerprint", None)
        job.pop("out_of_scope_files", None)
        return None
    job["change_fingerprint"] = fingerprint
    out_of_scope = list(fingerprint.get("out_of_scope_files") or [])
    if out_of_scope:
        job["out_of_scope_files"] = out_of_scope
    else:
        job.pop("out_of_scope_files", None)
    repo_root_raw = job.get("repo_root")
    if raw_changes and repo_root_raw:
        try:
            repo_root_path = Path(str(repo_root_raw))
            if repo_root_path.exists():
                impact_map = build_impact_map(
                    repo_root_path,
                    Path(str(wt_raw)) if wt_raw else None,
                    raw_changes,
                    base_commit=job.get("base_commit"),
                )
                if isinstance(impact_map, dict) and (
                    impact_map.get("impacted_files") or impact_map.get("changed_symbols")
                ):
                    job["impact_map"] = impact_map
                else:
                    job.pop("impact_map", None)
            else:
                job.pop("impact_map", None)
        except Exception:
            job.pop("impact_map", None)
    return fingerprint


def _backfill_job_from_log_and_worktree(
    job: dict[str, Any],
    *,
    parse_usage: bool = True,
    refresh_changes: bool = True,
) -> dict[str, Any]:
    """Fill summary/usage/session_id from the job log and refresh changed_files from its worktree."""
    if not isinstance(job, dict):
        return job
    if parse_usage:
        log_raw = job.get("log_path")
        lpath = Path(str(log_raw)) if log_raw else None
        if lpath is not None and lpath.exists() and lpath.stat().st_size > 0:
            try:
                parsed = parse_ndjson_summary(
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
                    job["usage"] = _attach_usage_tps(parsed["usage"], job.get("duration_ms"))
    if refresh_changes and job.get("mode") != "ro" and not job.get("worktree_handed_off_to"):
        wt_raw = job.get("worktree_path")
        if wt_raw:
            wt_path = Path(str(wt_raw))
            if wt_path.exists():
                try:
                    changed_kwargs: dict[str, Any] = {}
                    if _accepts_keyword_callable(get_changed_files, "base_commit"):
                        changed_kwargs["base_commit"] = job.get("base_commit")
                    raw_changes = get_changed_files(wt_path, **changed_kwargs)
                    job["changed_files"] = [item["path"] for item in raw_changes]
                    _apply_change_fingerprint(job, raw_changes)
                except TurnoutError:
                    pass
    return job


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
        "swarm_id": job.get("swarm_id"),
        "repo_root": job.get("repo_root"),
        "created_at": job.get("created_at"),
        "finished_at": job.get("finished_at"),
        "exit_code": job.get("exit_code"),
        "duration_ms": job.get("duration_ms"),
        "usage": _attach_usage_tps(job.get("usage"), job.get("duration_ms")),
        "cache_hit_rate": compute_cache_hit_rate(job.get("usage")),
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
        "can_undo": _job_can_undo(job),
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
    static_check = job.get("static_check")
    if isinstance(static_check, dict) and static_check:
        result["static_check"] = static_check
    if job.get("static_check_override"):
        result["static_check_override"] = True
    if job.get("out_of_scope_override"):
        result["out_of_scope_override"] = True
    if job.get("error_code"):
        result["error_code"] = job.get("error_code")
    if job.get("prompt_criteria"):
        result["prompt_criteria"] = list(job.get("prompt_criteria") or [])
    if job.get("target_job_id"):
        result["target_job_id"] = job.get("target_job_id")
    if job.get("review_job_id"):
        result["review_job_id"] = job.get("review_job_id")
    if job.get("impact_map"):
        result["impact_map"] = job.get("impact_map")
    if job.get("acceptance_report"):
        result["acceptance_report"] = job.get("acceptance_report")
    if job.get("acceptance_risk"):
        result["acceptance_risk"] = job.get("acceptance_risk")
    if include_details:
        result["prompt"] = str(job.get("prompt") or "")
        result["assembled_prompt"] = str(job.get("assembled_prompt") or "")
        result["prompt_files"] = list(job.get("prompt_files") or [])
        result["prompt_context"] = str(job.get("prompt_context") or "")
        result["prompt_verify"] = str(job.get("prompt_verify") or "")
    return result


def _load_raw_jobs(data_dir: Path) -> list[dict[str, Any]]:
    jdir = jobs_dir(data_dir)
    if not jdir.exists():
        return []
    items: list[dict[str, Any]] = []
    with _JOB_IO_LOCK:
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


def _backfill_swarm_jobs(
    resolved_swarm_id: str,
    backfill_job_ids: list[str],
    cfg: dict[str, Any],
    existing_jobs: list[dict[str, Any]],
    data_dir: Path,
) -> None:
    """Atomically assign swarm_id to existing active jobs and register them in the swarm."""
    for jid in backfill_job_ids:
        if not isinstance(jid, str) or not jid:
            continue
        latest: dict[str, Any] | None = None
        with interprocess_file_lock(_job_lock_path(jid, data_dir), timeout_sec=10.0) as acquired:
            if not acquired:
                raise TurnoutError("LOCK_TIMEOUT", f"获取任务锁超时：{jid}")
            try:
                latest = load_job(jid, data_dir)
            except TurnoutError as exc:
                if exc.code == "JOB_NOT_FOUND":
                    continue
                raise
            latest["swarm_id"] = resolved_swarm_id
            save_job(latest, data_dir)
        for item in existing_jobs:
            if isinstance(item, dict) and str(item.get("job_id") or "") == jid:
                item["swarm_id"] = resolved_swarm_id
        swarm.register_job_in_swarm(resolved_swarm_id, latest, cfg, data_dir=data_dir)


def _resolve_session_reuse(
    session_id: str | None,
    *,
    target_cwd: Path,
    mode: str,
    effective_use_worktree: bool,
    worktree_base: str,
    effective_backend: str,
    initial_warning: str | None,
    ddir: Path,
    exclude_job_id: str | None = None,
    allow_ro_reuse: bool = True,
) -> dict[str, Any]:
    prior: dict[str, Any] | None = None
    if isinstance(session_id, str) and session_id.strip():
        session_id = session_id.strip()
        prior = _find_latest_job_by_session(session_id, ddir, exclude_job_id=exclude_job_id)
    reuse_prior_job_id: str | None = None
    reuse_wt_path: Path | None = None
    reuse_base_commit: str | None = None
    reuse_repo_root: Path | None = None
    reuse_run_cwd: Path | None = None
    sync_needed = False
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
        if mode == "rw" and effective_use_worktree:
            prior_job_id = str(prior.get("job_id") or "")
            prior_mode = str(prior.get("mode") or "")
            prior_status = str(prior.get("status") or "")
            if prior_status in ("running", "queued"):
                raise TurnoutError(
                    "INVALID_STATE",
                    f"原会话任务 {prior_job_id} 仍在运行或排队中，无法复用其 Worktree。",
                )
            prior_wt_raw = prior.get("worktree_path")
            if not prior_wt_raw:
                if prior_mode == "ro":
                    raise TurnoutError(
                        "INVALID_STATE",
                        "无法将无 Worktree 的 RO 会话续接到 RW Worktree；请先以 use_worktree=True 运行 RO，或不传 session_id 新建 RW 任务。",
                    )
                raise TurnoutError(
                    "INVALID_STATE",
                    f"原会话任务 {prior_job_id} 没有可用 Worktree（可能已丢弃或未启用隔离），无法安全续接 RW 任务；请不传 session_id 新建 RW 任务。",
                )
            prior_wt = Path(str(prior_wt_raw))
            if prior.get("worktree_handed_off_to"):
                raise TurnoutError(
                    "INVALID_STATE",
                    f"原会话关联的 Worktree 已移交（{prior['worktree_handed_off_to']}），无法复用；请不传 session_id 新建 RW 任务。",
                )
            if not prior_wt.exists() or not prior_wt.is_dir():
                raise TurnoutError(
                    "INVALID_STATE",
                    f"原会话关联的 Worktree 已清理或不存在：{prior_wt}，无法续接该 session_id；请不传 session_id 新建 RW 任务。",
                )
            target_repo_root: Path | None
            try:
                target_repo_root = detect_repo_root(target_cwd)
            except TurnoutError:
                target_repo_root = None
            repo_matches = bool(
                target_repo_root is not None
                and _same_path_any(prior.get("repo_root"), target_repo_root)
            )
            if not repo_matches:
                raise TurnoutError(
                    "INVALID_STATE",
                    "原会话关联的 Worktree 不属于当前仓库，无法复用；请不传 session_id 新建 RW 任务。",
                )
            try:
                allowed_wt_root = worktrees_dir(ddir).resolve()
                prior_wt_resolved = prior_wt.resolve()
                target_repo_resolved = target_repo_root.resolve()
            except OSError as exc:
                raise TurnoutError(
                    "INVALID_STATE", f"无法解析原会话 Worktree 路径，拒绝复用：{exc}"
                ) from exc
            if (
                prior_wt.is_symlink()
                or prior_wt_resolved == allowed_wt_root
                or not prior_wt_resolved.is_relative_to(allowed_wt_root)
                or prior_wt_resolved == target_repo_resolved
                or prior_wt_resolved.is_relative_to(target_repo_resolved)
                or target_repo_resolved.is_relative_to(prior_wt_resolved)
            ):
                raise TurnoutError(
                    "INVALID_STATE",
                    f"原会话关联的 Worktree 路径不在受管隔离目录内或不安全：{prior_wt}，无法复用。",
                )
            busy = _find_running_job_using_worktree(prior_wt, ddir)
            if busy is not None:
                raise TurnoutError(
                    "INVALID_STATE",
                    f"原会话关联的 Worktree 正被运行中的任务 {busy.get('job_id')} 占用，无法复用。",
                )
            if prior_mode not in ("ro", "rw"):
                raise TurnoutError(
                    "INVALID_STATE",
                    f"原会话任务 {prior_job_id} 的模式为 {prior_mode or '未知'}，无法安全复用其 Worktree；请新建会话。",
                )
            if prior_mode == "rw":
                try:
                    actual_changes = get_changed_files(
                        prior_wt, base_commit=prior.get("base_commit")
                    )
                except TurnoutError as exc:
                    raise TurnoutError(
                        "INVALID_STATE",
                        f"无法检查原会话 Worktree 状态，拒绝复用：{exc.message}",
                    ) from exc
                recorded_changes = bool(prior.get("changed_files"))
                prior_error = prior.get("error")
                orphaned = isinstance(prior_error, dict) and prior_error.get("code") == "ORPHANED_JOB"
                if prior_status == "completed" and (recorded_changes or actual_changes):
                    raw_base = prior.get("base_commit")
                    if not isinstance(raw_base, str) or not raw_base.strip():
                        raise TurnoutError(
                            "INVALID_STATE",
                            f"原会话任务 {prior_job_id} 缺少基准 commit，无法保留其未合入改动续接；请先 apply 或 discard。",
                        )
                    sync_needed = False
                elif prior_status in ("applied", "reverted"):
                    sync_needed = True
                elif prior_status == "completed" and not recorded_changes and not actual_changes:
                    sync_needed = True
                elif (
                    prior_status in ("failed", "stopped", "timed_out")
                    and not recorded_changes
                    and not actual_changes
                    and not orphaned
                ):
                    sync_needed = True
                else:
                    raise TurnoutError(
                        "INVALID_STATE",
                        f"原会话任务 {prior_job_id} 状态为 {prior_status} 且仍有未处理改动或异常，无法安全复用其 Worktree；请先 apply 或 discard 后再续接，或改用新会话。",
                    )
            reuse_prior_job_id = prior_job_id
            reuse_wt_path = prior_wt
            reuse_base_commit = prior.get("base_commit")
            reuse_repo_root = Path(str(prior.get("repo_root")))
            reuse_run_cwd = _resolve_reused_run_cwd(prior, prior_wt)
        elif mode == "ro":
            prior_wt = prior.get("worktree_path")
            prior_wt_reusable = bool(
                prior_wt
                and Path(str(prior_wt)).exists()
                and not prior.get("worktree_handed_off_to")
            )
            repo_matches = False
            if prior_wt:
                try:
                    target_repo_root = detect_repo_root(target_cwd)
                except TurnoutError:
                    target_repo_root = None
                repo_matches = bool(
                    target_repo_root is not None
                    and _same_path_any(prior.get("repo_root"), target_repo_root)
                )
            if prior_wt_reusable and repo_matches and allow_ro_reuse:
                if (
                    prior.get("status") == "running"
                    or _find_running_job_using_worktree(prior_wt, ddir) is not None
                ):
                    raise TurnoutError(
                        "INVALID_STATE",
                        "原会话任务仍在运行或 Worktree 正被占用，无法复用其 Worktree。",
                    )
                reuse_prior_job_id = str(prior["job_id"])
                reuse_wt_path = Path(str(prior_wt))
                reuse_base_commit = prior.get("base_commit")
                reuse_repo_root = Path(str(prior.get("repo_root")))
                reuse_run_cwd = _resolve_reused_run_cwd(prior, reuse_wt_path)
            elif effective_use_worktree and not prior_wt:
                raise TurnoutError(
                    "INVALID_STATE",
                    "无法将无 Worktree 的会话续接到新 Worktree；请保持同目录或新开会话。",
                )
    return {
        "session_id": session_id,
        "prior": prior,
        "effective_backend": effective_backend,
        "initial_warning": initial_warning,
        "reuse_prior_job_id": reuse_prior_job_id,
        "reuse_wt_path": reuse_wt_path,
        "reuse_base_commit": reuse_base_commit,
        "reuse_repo_root": reuse_repo_root,
        "reuse_run_cwd": reuse_run_cwd,
        "sync_needed": sync_needed,
    }


def _launch_job_process(
    job_id: str,
    spec: dict[str, Any],
    cfg: dict[str, Any],
    ddir: Path,
    *,
    reuse_info: dict[str, Any] | None = None,
    base_job: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], threading.Thread]:
    """Shared worktree/command/Popen/monitor launch path for fresh and queued jobs."""
    ddir = Path(ddir)
    target_cwd = validate_cwd(str(spec.get("cwd") or ""))
    prompt = spec.get("prompt")
    tier = str(spec.get("tier") or "cheap")
    mode = str(spec.get("mode") or "ro")
    raw_use_worktree = spec.get("use_worktree")
    effective_use_worktree = (mode == "rw") if raw_use_worktree is None else bool(raw_use_worktree)
    allow_ro_reuse = raw_use_worktree is not False
    timeout_sec = int(spec.get("timeout_sec") or 0)
    idle_timeout_sec = int(spec.get("idle_timeout_sec") or 0)
    raw_context = spec.get("context")
    verify = spec.get("verify")
    task_type = spec.get("task_type")
    files = spec.get("files")
    raw_spec_criteria = spec.get("criteria", spec.get("prompt_criteria"))
    try:
        norm_criteria = normalize_criteria(raw_spec_criteria)
    except ValueError as exc:
        raise TurnoutError("INVALID_ARGUMENT", f"criteria 参数非法：{exc}") from exc
    raw_target_job_id = spec.get("target_job_id")
    target_job_id: str | None = (
        raw_target_job_id.strip()
        if isinstance(raw_target_job_id, str) and raw_target_job_id.strip()
        else None
    )
    raw_session_id = spec.get("session_id")
    auto_session_requested = (
        isinstance(raw_session_id, str) and raw_session_id.strip().lower() == "auto"
    )
    spec_session_reuse = spec.get("session_reuse")
    conv_id = _sanitize_conversation_id(spec.get("conversation_id"))
    effective_backend = str(spec.get("backend") or "auto")
    resolved_swarm_id = spec.get("swarm_id")
    limits = cfg.get("limits", {}) if isinstance(cfg.get("limits"), dict) else {}
    worktree_base = _effective_worktree_base(limits)
    session_reuse: str | None = None
    if reuse_info is not None:
        raw_reuse = reuse_info.get("session_reuse")
        session_reuse = raw_reuse if raw_reuse in ("auto", "explicit") else None
    else:
        def _fresh_reuse_info() -> dict[str, Any]:
            return _resolve_session_reuse(
                None,
                target_cwd=target_cwd,
                mode=mode,
                effective_use_worktree=effective_use_worktree,
                worktree_base=worktree_base,
                effective_backend=effective_backend,
                initial_warning=None,
                ddir=ddir,
                exclude_job_id=job_id,
                allow_ro_reuse=allow_ro_reuse,
            )

        if auto_session_requested:
            target_backend, target_model = _resolve_auto_target_route(
                cfg, effective_backend, tier, mode
            )
            ttl_sec = _backend_warm_ttl_sec(cfg, target_backend)
            try:
                launch_repo_root: str | None = str(detect_repo_root(target_cwd))
            except TurnoutError:
                launch_repo_root = None
            auto_candidate = _resolve_auto_session_candidate(
                ddir,
                conversation_id=conv_id,
                repo_root=launch_repo_root,
                target_files=files if isinstance(files, list) else None,
                target_backend=target_backend,
                target_model=target_model,
                mode=mode,
                use_worktree=effective_use_worktree,
                ttl_sec=ttl_sec,
            )
            if auto_candidate:
                try:
                    reuse_info = _resolve_session_reuse(
                        auto_candidate,
                        target_cwd=target_cwd,
                        mode=mode,
                        effective_use_worktree=effective_use_worktree,
                        worktree_base=worktree_base,
                        effective_backend=effective_backend,
                        initial_warning=None,
                        ddir=ddir,
                        exclude_job_id=job_id,
                        allow_ro_reuse=allow_ro_reuse,
                    )
                    session_reuse = "auto"
                except TurnoutError:
                    reuse_info = None
            if reuse_info is None:
                reuse_info = _fresh_reuse_info()
        else:
            try:
                reuse_info = _resolve_session_reuse(
                    raw_session_id if isinstance(raw_session_id, str) else None,
                    target_cwd=target_cwd,
                    mode=mode,
                    effective_use_worktree=effective_use_worktree,
                    worktree_base=worktree_base,
                    effective_backend=effective_backend,
                    initial_warning=None,
                    ddir=ddir,
                    exclude_job_id=job_id,
                    allow_ro_reuse=allow_ro_reuse,
                )
                if isinstance(raw_session_id, str) and raw_session_id.strip():
                    session_reuse = "auto" if spec_session_reuse == "auto" else "explicit"
            except TurnoutError:
                if (
                    spec_session_reuse == "auto"
                    and isinstance(raw_session_id, str)
                    and raw_session_id.strip()
                ):
                    reuse_info = _fresh_reuse_info()
                    session_reuse = None
                else:
                    raise
    session_id = reuse_info.get("session_id")
    effective_backend = str(reuse_info.get("effective_backend") or effective_backend)
    initial_warning = reuse_info.get("initial_warning")
    reuse_prior_job_id = reuse_info.get("reuse_prior_job_id")
    reuse_wt_path = reuse_info.get("reuse_wt_path")
    reuse_base_commit = reuse_info.get("reuse_base_commit")
    reuse_repo_root = reuse_info.get("reuse_repo_root")
    reuse_run_cwd = reuse_info.get("reuse_run_cwd")
    sync_needed = bool(reuse_info.get("sync_needed"))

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
    raw_context_str = raw_context if isinstance(raw_context, str) else ""
    effective_context = raw_context_str
    if resolved_swarm_id:
        if raw_context_str.strip():
            swarm.save_shared_context(str(resolved_swarm_id), raw_context_str, data_dir=ddir)
        else:
            shared_ctx = swarm.load_shared_context(str(resolved_swarm_id), data_dir=ddir)
            if isinstance(shared_ctx, str) and shared_ctx.strip():
                effective_context = shared_ctx
    norm_context = effective_context.strip() if isinstance(effective_context, str) else ""
    norm_verify = verify.strip() if isinstance(verify, str) else ""
    effective_prompt = assemble_worker_prompt(
        prompt,
        task_type=task_type,
        files=files,
        context=effective_context if effective_context else None,
        verify=verify,
        use_preamble=use_preamble,
        is_resumed=bool(session_id),
        criteria=norm_criteria or None,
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
    launch_started = time.time()
    created_at = launch_started
    if base_job is not None:
        try:
            created_at = float(base_job.get("created_at") or launch_started)
        except (TypeError, ValueError):
            created_at = launch_started
    lpath = _log_path(job_id, ddir)
    job: dict[str, Any] = {}
    persisted_job = False
    sync_attempted = False
    use_stdin_pipe = plan.stdin_text is not None
    if os.name == "nt":
        creationflags = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        )
    else:
        creationflags = 0

    try:
        if reuse_wt_path is not None:
            wt_path = reuse_wt_path
            repo_root = reuse_repo_root
            base_commit = reuse_base_commit
            run_cwd = reuse_run_cwd or reuse_wt_path
        elif effective_use_worktree and mode in ("ro", "rw"):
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

        ro_pre_dirty: list[str] | None = None
        ro_pre_head: str | None = None
        ro_pre_diff_hash: str | None = None
        if mode == "ro":
            try:
                rr = detect_repo_root(run_cwd)
                ro_pre_dirty = has_uncommitted_changes(rr)
                ro_pre_head, ro_pre_diff_hash = _git_state_fingerprint(rr)
                if repo_root is None:
                    repo_root = rr
            except TurnoutError:
                ro_pre_dirty = None

        reuse_lock = nullcontext()
        if reuse_wt_path is not None and (sync_needed or reuse_prior_job_id is not None):
            if repo_root is None:
                raise TurnoutError("INVALID_STATE", "复用 Worktree 缺少仓库根目录，无法安全续接。")
            reuse_lock = require_file_lock(
                repo_lock_path(ddir, repo_root),
                timeout_sec=30.0,
                resource_label=str(repo_root),
            )
        with reuse_lock:
            if reuse_prior_job_id is not None:
                latest_prior = load_job(reuse_prior_job_id, ddir)
                if (
                    _normalize_fs_path(latest_prior.get("worktree_path"))
                    != _normalize_fs_path(reuse_wt_path)
                    or not reuse_wt_path.exists()
                ):
                    raise TurnoutError(
                        "INVALID_STATE",
                        "原会话关联的 Worktree 已变化，无法复用；请重试或新建会话。",
                    )
                latest_status = str(latest_prior.get("status") or "")
                if (
                    not sync_needed
                    and latest_prior.get("mode") == "rw"
                    and latest_status != "completed"
                ):
                    raise TurnoutError(
                        "INVALID_STATE",
                        f"原会话任务 {reuse_prior_job_id} 状态已变为 {latest_status}，无法直接移交 Worktree；请重试。",
                    )
                if sync_needed and latest_status not in (
                    "applied",
                    "reverted",
                    "completed",
                    "failed",
                    "stopped",
                    "timed_out",
                ):
                    raise TurnoutError(
                        "INVALID_STATE",
                        f"原会话任务 {reuse_prior_job_id} 状态已变为 {latest_status}，无法安全同步复用其 Worktree；请重试。",
                    )
                _mark_worktree_handed_off(reuse_prior_job_id, job_id, ddir)
            if sync_needed:
                if wt_path is None or repo_root is None:
                    raise TurnoutError("INVALID_STATE", "缺少待同步的 Worktree 或仓库根目录。")
                sync_attempted = True
                sync_kwargs: dict[str, Any] = {}
                if (
                    _accepts_keyword_callable(sync_worktree_to_base, "data_dir")
                    and _accepts_keyword_callable(sync_worktree_to_base, "job_id")
                    and _accepts_keyword_callable(sync_worktree_to_base, "max_file_bytes")
                ):
                    sync_kwargs = {
                        "data_dir": ddir,
                        "job_id": job_id,
                        "max_file_bytes": int(limits.get("max_snapshot_file_bytes", 10485760)),
                    }
                base_commit = sync_worktree_to_base(
                    wt_path, repo_root, worktree_base, **sync_kwargs
                )
                try:
                    wt_resolved = wt_path.resolve()
                    candidate_cwd = Path(str(run_cwd or wt_path)).resolve()
                    if (
                        not candidate_cwd.exists()
                        or not candidate_cwd.is_relative_to(wt_resolved)
                    ):
                        run_cwd = wt_path
                except (OSError, ValueError):
                    run_cwd = wt_path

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
            "prompt_preview": _make_prompt_preview(raw_prompt),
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
            "last_activity_at": launch_started,
            "timeout_reason": None,
            "termination_reason": None,
            "has_recoverable_changes": False,
            "created_at": created_at,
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
            "monitor_pid": None,
            "swarm_id": resolved_swarm_id,
        }
        if reuse_prior_job_id is not None:
            job["reused_worktree_from"] = reuse_prior_job_id
        if session_reuse:
            job["session_reuse"] = session_reuse
        if norm_criteria:
            job["prompt_criteria"] = list(norm_criteria)
        if target_job_id:
            job["target_job_id"] = target_job_id
        env = build_child_env(bcfg, data_dir=ddir, backend_name=str(job.get("backend") or ""))
        save_job(job, ddir)
        persisted_job = True
        # File-backed stdout: the detached child owns the write handle so jobs survive
        # MCP server restarts without relying on an in-memory pipe.
        log_fh = lpath.open("ab")
        try:
            proc = subprocess.Popen(
                plan.argv,
                cwd=str(run_cwd),
                stdin=subprocess.PIPE if use_stdin_pipe else subprocess.DEVNULL,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                env=env,
                shell=False,
                start_new_session=(os.name != "nt"),
                creationflags=creationflags,
            )
        finally:
            try:
                log_fh.close()
            except OSError:
                pass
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
        if not persisted_job and reuse_prior_job_id is not None:
            _release_worktree_handoff(reuse_prior_job_id, job_id, ddir)
        _cleanup_plan_files(plan)
        if isinstance(exc, TurnoutError):
            raise
        raise TurnoutError("ADAPTER_ERROR", f"启动外部 CLI 失败：{exc}") from exc

    job["pid"] = proc.pid
    job["monitor_pid"] = os.getpid()
    save_job(job, ddir)
    with _LOCK:
        _ACTIVE_PROCS[job_id] = proc

    stream_adapter = get_adapter(plan.backend_type)
    monitor_thread = _start_monitor_thread(
        job_id,
        proc,
        proc.pid,
        stream_adapter,
        cfg,
        ddir,
        plan=plan,
        reattached=False,
        ro_pre_dirty=ro_pre_dirty,
        ro_pre_head=ro_pre_head,
        ro_pre_diff_hash=ro_pre_diff_hash,
    )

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

    return job, monitor_thread


def _mark_queued_job_failed(job_id: str, data_dir: Path, error: dict[str, Any]) -> None:
    try:
        with interprocess_file_lock(_job_lock_path(job_id, data_dir), timeout_sec=10.0) as acquired:
            if not acquired:
                return
            latest = load_job(job_id, data_dir)
            if latest.get("status") != "queued":
                return
            latest["status"] = "failed"
            latest["error"] = error
            latest["launch_spec"] = None
            finished = time.time()
            latest["finished_at"] = finished
            try:
                created = float(latest.get("created_at") or finished)
            except (TypeError, ValueError):
                created = finished
            latest["duration_ms"] = max(0, int((finished - created) * 1000))
            latest["pid"] = None
            latest["monitor_pid"] = None
            save_job(latest, data_dir)
    except (OSError, TurnoutError):
        pass


def _launch_queued_job(job_id: str, data_dir: Path) -> bool:
    """Launch a single queued job, re-checking rw file conflicts first."""
    ddir = Path(data_dir)
    with _QUEUE_LOCK:
        try:
            job = load_job(job_id, ddir)
        except TurnoutError:
            return False
        if job.get("status") != "queued":
            return False
        spec = job.get("launch_spec")
        if not isinstance(spec, dict):
            _mark_queued_job_failed(
                job_id,
                ddir,
                {"code": "INVALID_STATE", "message": "排队任务缺少 launch_spec，无法启动。"},
            )
            return False
        try:
            cfg, _, _ = load_config(ddir)
        except Exception:
            cfg = {}
        if str(spec.get("mode") or "ro") == "rw":
            other_jobs = [
                item
                for item in _load_raw_jobs(ddir)
                if str(item.get("job_id") or "") != job_id
            ]
            repo_root = str(job.get("repo_root") or spec.get("cwd") or "")
            try:
                swarm.check_write_file_conflicts(
                    spec.get("files"),
                    repo_root,
                    spec.get("swarm_id"),
                    other_jobs,
                    cfg,
                )
            except TurnoutError as err:
                _mark_queued_job_failed(job_id, ddir, err.to_dict())
                return False
        try:
            launched_job, _monitor_thread = _launch_job_process(
                job_id,
                spec,
                cfg,
                ddir,
                reuse_info=None,
                base_job=job,
            )
        except Exception as exc:
            if isinstance(exc, TurnoutError):
                error = exc.to_dict()
            else:
                error = {"code": "ADAPTER_ERROR", "message": f"启动外部 CLI 失败：{exc}"}
            _mark_queued_job_failed(job_id, ddir, error)
            return False
        resolved_swarm_id = spec.get("swarm_id")
        if resolved_swarm_id:
            try:
                swarm.register_job_in_swarm(
                    str(resolved_swarm_id), launched_job, cfg, data_dir=ddir
                )
            except TurnoutError:
                pass
        return True


def dispatch_next_queued_jobs(data_dir: Path | None = None) -> list[str]:
    """Launch oldest queued jobs while swarm concurrency slots are available."""
    ddir = Path(data_dir) if data_dir is not None else get_data_dir()
    with _QUEUE_LOCK:
        try:
            cfg, _, _ = load_config(ddir)
        except Exception:
            cfg = {}
        max_conc = swarm.effective_max_concurrency(cfg)
        raw_jobs = _load_raw_jobs(ddir)
        running_count = sum(1 for job in raw_jobs if job.get("status") == "running")
        if max_conc > 0:
            slots: int | None = max_conc - running_count
            if slots <= 0:
                return []
        else:
            slots = None
        queued = [
            job
            for job in raw_jobs
            if job.get("status") == "queued" and job.get("job_id")
        ]

        def _created_key(item: dict[str, Any]) -> tuple[float, str]:
            try:
                created = float(item.get("created_at") or 0.0)
            except (TypeError, ValueError):
                created = 0.0
            return created, str(item.get("job_id") or "")

        queued.sort(key=_created_key)
        launched: list[str] = []
        for job in queued:
            if slots is not None and slots <= 0:
                break
            jid = str(job["job_id"])
            if _launch_queued_job(jid, ddir):
                launched.append(jid)
                if slots is not None:
                    slots -= 1
        return launched


def start_job(
    cwd: str,
    prompt: str,
    backend: str = "auto",
    tier: str = "cheap",
    mode: str = "ro",
    use_worktree: bool | None = None,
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
    swarm_id: str | None = None,
    criteria: list[str] | None = None,
    target_job_id: str | None = None,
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
    if task_type == "review" and mode != "ro":
        raise TurnoutError(
            "INVALID_ARGUMENT",
            "task_type='review' 仅允许只读模式 (mode='ro')，禁止写权限",
        )
    try:
        normalized_criteria = normalize_criteria(criteria)
    except ValueError as exc:
        raise TurnoutError("INVALID_ARGUMENT", f"criteria 参数非法：{exc}") from exc
    norm_target_job_id: str | None = None
    if target_job_id is not None:
        if not isinstance(target_job_id, str):
            raise TurnoutError("INVALID_ARGUMENT", "target_job_id 必须是字符串")
        stripped_target = target_job_id.strip()
        if stripped_target:
            norm_target_job_id = stripped_target
    target_job: dict[str, Any] | None = None
    if norm_target_job_id is not None:
        if task_type != "review":
            raise TurnoutError(
                "INVALID_ARGUMENT", "target_job_id 仅允许用于 task_type='review'"
            )
        if not JOB_ID_RE.match(norm_target_job_id):
            raise TurnoutError(
                "INVALID_ARGUMENT", f"非法的 target_job_id：{norm_target_job_id!r}"
            )
        target_job = load_job(norm_target_job_id, ddir)
        if not normalized_criteria:
            inherited_criteria = target_job.get("prompt_criteria")
            if isinstance(inherited_criteria, list):
                try:
                    normalized_criteria = normalize_criteria(inherited_criteria)
                except ValueError:
                    normalized_criteria = []
        if not files:
            inherited_files: list[str] = []
            for key in ("changed_files", "prompt_files"):
                candidate = target_job.get(key)
                if isinstance(candidate, list):
                    inherited_files = [
                        str(item).strip()
                        for item in candidate
                        if isinstance(item, str) and str(item).strip()
                    ]
                if inherited_files:
                    break
            if inherited_files:
                files = inherited_files
        review_parts: list[str] = []
        original_goal = target_job.get("prompt")
        if isinstance(original_goal, str) and original_goal.strip():
            review_parts.append(f"Original Business Goal: {original_goal.strip()[:1200]}")
        target_wt_raw = target_job.get("worktree_path")
        target_wt_exists = False
        if isinstance(target_wt_raw, str) and target_wt_raw.strip():
            try:
                target_wt_exists = Path(target_wt_raw.strip()).is_dir()
            except (OSError, ValueError):
                target_wt_exists = False
        if target_wt_exists and target_job.get("status") != "applied":
            wt_note = target_wt_raw.strip()
            review_parts.append(
                f"Diff location: unapplied changes live in worktree {wt_note}; "
                f'inspect them with `git -C "{wt_note}" diff`.'
            )
        else:
            target_repo_raw = target_job.get("repo_root")
            applied_repo = (
                target_repo_raw.strip()
                if target_job.get("status") == "applied"
                and isinstance(target_repo_raw, str)
                and target_repo_raw.strip()
                else ""
            )
            diff_location = applied_repo or str(target_cwd)
            review_parts.append(f"Diff location: inspect `git diff` in {diff_location}.")
        target_impact_map = target_job.get("impact_map")
        if isinstance(target_impact_map, dict):
            impacted = target_impact_map.get("impacted_files")
            if isinstance(impacted, list) and impacted:
                impact_lines: list[str] = []
                for entry in impacted[:10]:
                    if not isinstance(entry, dict):
                        continue
                    entry_path = entry.get("path")
                    if not isinstance(entry_path, str) or not entry_path:
                        continue
                    syms = entry.get("symbols")
                    sym_text = ""
                    if isinstance(syms, list) and syms:
                        joined = ", ".join(str(s) for s in syms if s)
                        if joined:
                            sym_text = f" (symbols: {joined})"
                    impact_lines.append(f"- {entry_path}{sym_text}")
                if impact_lines:
                    review_parts.append(
                        "Impacted External Files (verify cross-file contracts are not broken):\n"
                        + "\n".join(impact_lines)
                    )
        if review_parts:
            review_block = "Business-First Acceptance Context:\n" + "\n".join(review_parts)
            caller_ctx = context.strip() if isinstance(context, str) else ""
            context = f"{review_block}\n\n{caller_ctx}" if caller_ctx else review_block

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
    wait_sec = max(0, min(int(wait_sec), 300))
    worktree_base = _effective_worktree_base(limits)
    max_summary = int(limits.get("max_summary_chars", 4000))
    effective_use_worktree = (mode == "rw") if use_worktree is None else bool(use_worktree)

    auto_requested = (
        isinstance(session_id, str) and session_id.strip().lower() == "auto"
    )
    explicit_session_requested = (
        isinstance(session_id, str) and bool(session_id.strip()) and not auto_requested
    )
    session_reuse: str | None = None
    if auto_requested:
        target_backend, target_model = _resolve_auto_target_route(
            cfg, backend, tier, mode
        )
        ttl_sec = _backend_warm_ttl_sec(cfg, target_backend)
        try:
            auto_repo_root: str | None = str(detect_repo_root(target_cwd))
        except TurnoutError:
            auto_repo_root = None
        auto_candidate = _resolve_auto_session_candidate(
            ddir,
            conversation_id=conversation_id,
            repo_root=auto_repo_root,
            target_files=files,
            target_backend=target_backend,
            target_model=target_model,
            mode=mode,
            use_worktree=effective_use_worktree,
            ttl_sec=ttl_sec,
        )
        session_info: dict[str, Any] | None = None
        if auto_candidate:
            try:
                session_info = _resolve_session_reuse(
                    auto_candidate,
                    target_cwd=target_cwd,
                    mode=mode,
                    effective_use_worktree=effective_use_worktree,
                    worktree_base=worktree_base,
                    effective_backend=backend,
                    initial_warning=None,
                    ddir=ddir,
                    allow_ro_reuse=(use_worktree is not False),
                )
            except TurnoutError:
                session_info = None
        if session_info is not None:
            session_reuse = "auto"
        else:
            session_info = _resolve_session_reuse(
                None,
                target_cwd=target_cwd,
                mode=mode,
                effective_use_worktree=effective_use_worktree,
                worktree_base=worktree_base,
                effective_backend=backend,
                initial_warning=None,
                ddir=ddir,
                allow_ro_reuse=(use_worktree is not False),
            )
        session_info["session_reuse"] = session_reuse
    else:
        session_info = _resolve_session_reuse(
            session_id,
            target_cwd=target_cwd,
            mode=mode,
            effective_use_worktree=effective_use_worktree,
            worktree_base=worktree_base,
            effective_backend=backend,
            initial_warning=None,
            ddir=ddir,
            allow_ro_reuse=(use_worktree is not False),
        )
        if explicit_session_requested:
            session_reuse = "explicit"
        session_info["session_reuse"] = session_reuse
    prior = session_info["prior"]
    session_id = session_info["session_id"]
    conv_id = _sanitize_conversation_id(conversation_id)
    if conv_id is None and prior and prior.get("conversation_id"):
        conv_id = _sanitize_conversation_id(prior.get("conversation_id"))
    effective_backend = session_info["effective_backend"]
    initial_warning = session_info["initial_warning"]

    try:
        swarm_repo_root: str | None = str(detect_repo_root(target_cwd))
    except TurnoutError:
        swarm_repo_root = str(target_cwd)
    existing_jobs = _load_raw_jobs(ddir)
    active_jobs = [
        job for job in existing_jobs if job.get("status") in ("running", "queued")
    ]
    resolved_swarm_id, backfill_job_ids = swarm.resolve_or_create_swarm_id(
        swarm_id,
        cfg,
        conv_id,
        swarm_repo_root,
        active_jobs,
        data_dir=ddir,
    )
    if backfill_job_ids and resolved_swarm_id:
        _backfill_swarm_jobs(
            resolved_swarm_id, backfill_job_ids, cfg, existing_jobs, ddir
        )
    if mode == "rw":
        swarm.check_write_file_conflicts(
            files,
            swarm_repo_root,
            resolved_swarm_id,
            existing_jobs,
            cfg,
        )

    raw_prompt = prompt if isinstance(prompt, str) else ""
    raw_context = context if isinstance(context, str) else ""
    if resolved_swarm_id and raw_context.strip():
        swarm.save_shared_context(resolved_swarm_id, raw_context, data_dir=ddir)
    effective_context = raw_context
    if resolved_swarm_id and not raw_context.strip():
        shared_ctx = swarm.load_shared_context(resolved_swarm_id, data_dir=ddir)
        if isinstance(shared_ctx, str) and shared_ctx.strip():
            effective_context = shared_ctx
    norm_files = [
        str(f).strip() for f in (files or []) if isinstance(f, str) and str(f).strip()
    ]
    norm_context = effective_context.strip() if isinstance(effective_context, str) else ""
    norm_verify = verify.strip() if isinstance(verify, str) else ""

    job_id = new_job_id()
    launch_spec: dict[str, Any] = {
        "cwd": str(target_cwd),
        "prompt": raw_prompt,
        "backend": effective_backend,
        "tier": tier,
        "mode": mode,
        "use_worktree": use_worktree,
        "session_id": "auto" if auto_requested else session_id,
        "timeout_sec": timeout_sec,
        "idle_timeout_sec": idle_timeout_sec,
        "conversation_id": conv_id,
        "task_type": task_type,
        "files": list(norm_files),
        "context": context if isinstance(context, str) else None,
        "verify": verify,
        "swarm_id": resolved_swarm_id,
        "session_reuse": session_reuse,
        "criteria": list(normalized_criteria),
        "target_job_id": norm_target_job_id,
    }

    max_conc = swarm.effective_max_concurrency(cfg)
    running_count = sum(1 for job in existing_jobs if job.get("status") == "running")
    if max_conc > 0 and running_count >= max_conc:
        started = time.time()
        lpath = _log_path(job_id, ddir)
        queued_job: dict[str, Any] = {
            "job_id": job_id,
            "status": "queued",
            "backend": None,
            "backend_type": None,
            "model": None,
            "mode": mode,
            "task_type": task_type,
            "worktree_base": worktree_base,
            "prompt_preview": _make_prompt_preview(raw_prompt),
            "prompt": raw_prompt[:65536],
            "assembled_prompt": "",
            "prompt_files": list(norm_files),
            "prompt_context": norm_context[:16384],
            "prompt_verify": norm_verify[:4096],
            "current_activity": "",
            "recent_activities": [],
            "cwd": str(target_cwd),
            "run_cwd": str(target_cwd),
            "repo_root": swarm_repo_root,
            "base_commit": None,
            "worktree_path": None,
            "session_id": "auto" if auto_requested else session_id,
            "conversation_id": conv_id,
            "timeout_sec": timeout_sec,
            "idle_timeout_sec": idle_timeout_sec,
            "steps_count": 0,
            "last_activity_at": started,
            "timeout_reason": None,
            "termination_reason": None,
            "has_recoverable_changes": False,
            "created_at": started,
            "finished_at": None,
            "duration_ms": None,
            "exit_code": None,
            "changed_files": [],
            "summary": "",
            "log_path": str(lpath),
            "warning": initial_warning,
            "worktree_warnings": [],
            "auto_applied": False,
            "error": None,
            "pid": None,
            "monitor_pid": None,
            "swarm_id": resolved_swarm_id,
            "launch_spec": launch_spec,
        }
        if session_reuse:
            queued_job["session_reuse"] = session_reuse
        if normalized_criteria:
            queued_job["prompt_criteria"] = list(normalized_criteria)
        if norm_target_job_id:
            queued_job["target_job_id"] = norm_target_job_id
        save_job(queued_job, ddir)
        if resolved_swarm_id:
            swarm.register_job_in_swarm(
                resolved_swarm_id, queued_job, cfg, data_dir=ddir
            )
        if wait_sec > 0:
            await_jobs([job_id], timeout_sec=wait_sec, data_dir=ddir)
            return _format_job_result(
                load_job(job_id, ddir), tail_chars=max_summary, data_dir=ddir
            )
        return _format_job_result(
            queued_job, tail_chars=max_summary, data_dir=ddir
        )

    job, monitor_thread = _launch_job_process(
        job_id,
        launch_spec,
        cfg,
        ddir,
        reuse_info=session_info,
    )
    if resolved_swarm_id:
        swarm.register_job_in_swarm(resolved_swarm_id, job, cfg, data_dir=ddir)
    if wait_sec > 0:
        monitor_thread.join(timeout=wait_sec)
    return _format_job_result(load_job(job_id, ddir), tail_chars=max_summary, data_dir=ddir)


def _open_process_handle(pid: int) -> Any | None:
    """Open a Windows process handle allowing liveness + exact exit-code queries."""
    if os.name != "nt":
        return None
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    import ctypes
    from ctypes import wintypes

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    SYNCHRONIZE = 0x00100000
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    handle = kernel32.OpenProcess(
        PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, pid
    )
    return handle or None


def _poll_process_handle(handle: Any) -> int | None:
    """Return None while running (WAIT_TIMEOUT), or exact int exit code when exited."""
    if handle is None or os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    WAIT_TIMEOUT = 0x00000102
    WAIT_OBJECT_0 = 0x00000000
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    wait_result = kernel32.WaitForSingleObject(handle, 0)
    if wait_result == WAIT_TIMEOUT:
        return None
    if wait_result == WAIT_OBJECT_0:
        code = wintypes.DWORD(0)
        if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return int(code.value)
        return -1
    return None


def _close_process_handle(handle: Any) -> None:
    """Close a previously opened Windows process handle; safe no-op elsewhere."""
    if handle is None or os.name != "nt":
        return
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    try:
        kernel32.CloseHandle(handle)
    except OSError:
        pass


def _start_monitor_thread(
    job_id: str,
    proc: subprocess.Popen[Any] | None,
    pid: int | None,
    adapter: Any,
    cfg: dict[str, Any],
    data_dir: Path,
    plan: Any = None,
    reattached: bool = False,
    ro_pre_dirty: list[str] | None = None,
    ro_pre_head: str | None = None,
    ro_pre_diff_hash: str | None = None,
) -> threading.Thread:
    """Start a unified job monitor for a fresh child or a re-attached detached child."""
    ddir = Path(data_dir)
    try:
        job_snapshot = load_job(job_id, ddir)
    except TurnoutError:
        job_snapshot = {"job_id": job_id}
    limits = cfg.get("limits", {}) if isinstance(cfg.get("limits"), dict) else {}

    raw_timeout = job_snapshot.get("timeout_sec")
    if raw_timeout is None:
        raw_timeout = limits.get("default_timeout_sec", 300)
    try:
        timeout_sec = int(raw_timeout)
    except (TypeError, ValueError):
        timeout_sec = 0
    timeout_sec = 0 if timeout_sec <= 0 else max(1, min(timeout_sec, 3600))

    raw_idle = job_snapshot.get("idle_timeout_sec")
    if raw_idle is None:
        raw_idle = limits.get("idle_timeout_sec", 90)
    try:
        idle_timeout_sec = int(raw_idle)
    except (TypeError, ValueError):
        idle_timeout_sec = 0
    idle_timeout_sec = 0 if idle_timeout_sec <= 0 else max(1, min(idle_timeout_sec, 600))

    try:
        max_steps = max(0, int(limits.get("max_steps", 0)))
    except (TypeError, ValueError):
        max_steps = 0
    try:
        started = float(job_snapshot.get("created_at") or time.time())
    except (TypeError, ValueError):
        started = time.time()
    mode = str(job_snapshot.get("mode") or "ro")
    wt_raw = job_snapshot.get("worktree_path")
    wt_path = Path(str(wt_raw)) if wt_raw else None
    repo_raw = job_snapshot.get("repo_root")
    repo_root = Path(str(repo_raw)) if repo_raw else None
    run_cwd_raw = job_snapshot.get("run_cwd") or job_snapshot.get("cwd")
    run_cwd = Path(str(run_cwd_raw)) if run_cwd_raw else (wt_path or repo_root or Path.cwd())
    base_commit = job_snapshot.get("base_commit")
    log_raw = job_snapshot.get("log_path")
    lpath = Path(str(log_raw)) if log_raw else _log_path(job_id, ddir)
    backend_type = str(getattr(plan, "backend_type", "") or "") if plan is not None else ""
    if not backend_type:
        backend_type = str(job_snapshot.get("backend_type") or job_snapshot.get("backend") or "")
    stream_adapter = adapter
    if stream_adapter is None and backend_type:
        stream_adapter = get_adapter(backend_type)

    now_mono_init = time.monotonic()
    now_wall_init = time.time()
    if reattached:
        try:
            if lpath.exists():
                mtime_wall = float(lpath.stat().st_mtime)
            else:
                raw_act = job_snapshot.get("last_activity_at")
                mtime_wall = float(raw_act) if raw_act is not None else started
        except (OSError, TypeError, ValueError):
            mtime_wall = now_wall_init
        if mtime_wall > now_wall_init:
            mtime_wall = now_wall_init
        activity_mono_init = now_mono_init - max(0.0, now_wall_init - mtime_wall)
        elapsed_since_created = max(0.0, now_wall_init - started)
        start_mono = now_mono_init - elapsed_since_created
        last_activity_mono = [activity_mono_init]
        last_activity_wall = [mtime_wall]
    else:
        start_mono = now_mono_init
        last_activity_mono = [now_mono_init]
        last_activity_wall = [started]

    steps_count = [0]
    last_flush_mono = [time.monotonic()]
    in_llm_step = [False]
    current_activity = [""]
    recent_activities: list[dict[str, Any]] = []
    turn_stopped_at: list[float | None] = [None]
    bg_wait_since: list[float | None] = [None]
    saw_error_event = [False]
    usage_parse_mono = [time.monotonic()]
    new_output_since_usage = [False]
    pending_step_end = [False]

    offset = 0
    partial = b""

    def _read_tail_lines(final: bool = False) -> list[str]:
        nonlocal offset, partial
        if not lpath.exists():
            return []
        try:
            with lpath.open("rb") as fh:
                fh.seek(offset)
                data = fh.read()
        except OSError:
            return []
        if not data:
            if final and partial:
                raw_line = partial
                partial = b""
                if raw_line.endswith(b"\r"):
                    raw_line = raw_line[:-1]
                return [raw_line.decode("utf-8", errors="replace")]
            return []
        offset += len(data)
        chunks = (partial + data).split(b"\n")
        if final:
            remainder = chunks.pop()
            raw_lines = chunks
            if remainder:
                raw_lines.append(remainder)
            partial = b""
        else:
            partial = chunks.pop()
            raw_lines = chunks
        lines: list[str] = []
        for raw_line in raw_lines:
            if raw_line.endswith(b"\r"):
                raw_line = raw_line[:-1]
            lines.append(raw_line.decode("utf-8", errors="replace"))
        return lines

    def _handle_line(line: str, replay: bool = False) -> None:
        safe_line = redact_secrets(line)
        if replay:
            now_mono = last_activity_mono[0]
            now_wall = last_activity_wall[0]
        else:
            now_mono = time.monotonic()
            now_wall = time.time()
            last_activity_mono[0] = now_mono
            last_activity_wall[0] = now_wall
        new_output_since_usage[0] = True
        signal = (
            stream_adapter.inspect_stream_line(safe_line)
            if stream_adapter is not None
            else StreamSignal()
        )
        if signal.turn_stopped:
            turn_stopped_at[0] = now_mono
        if signal.event_kind == "error":
            saw_error_event[0] = True
        if signal.awaiting_background:
            if bg_wait_since[0] is None:
                bg_wait_since[0] = now_mono
        elif signal.in_llm_step is True or (
            signal.is_step_end and not signal.turn_stopped
        ):
            bg_wait_since[0] = None
        if signal.in_llm_step is not None:
            in_llm_step[0] = signal.in_llm_step
        if signal.is_step_end:
            steps_count[0] += 1
            pending_step_end[0] = True
        if signal.activity:
            current_activity[0] = signal.activity
            entry = {
                "step": steps_count[0] + (0 if signal.is_step_end else 1),
                "kind": signal.event_kind or "status",
                "title": signal.activity,
                "detail": (signal.event_detail or "")[:400],
                "ts": now_wall,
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
                if len(recent_activities) > 20:
                    del recent_activities[:-20]
        if now_mono - last_flush_mono[0] >= 1.5:
            last_flush_mono[0] = now_mono
            live_usage: dict[str, Any] | None = None
            live_session: str | None = None
            if new_output_since_usage[0] and (
                pending_step_end[0] or (now_mono - usage_parse_mono[0] >= 3.0)
            ):
                usage_parse_mono[0] = now_mono
                new_output_since_usage[0] = False
                pending_step_end[0] = False
                try:
                    live_parsed = parse_ndjson_summary(
                        lpath, backend_type=backend_type, tail_chars=1500
                    )
                    live_usage = live_parsed.get("usage")
                    live_session = live_parsed.get("session_id")
                except Exception:
                    live_usage = None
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
                        if live_usage is not None:
                            live_elapsed_ms = int((time.time() - started) * 1000)
                            cur["usage"] = _attach_usage_tps(live_usage, live_elapsed_ms)
                        if live_session:
                            cur["session_id"] = live_session
                        save_job(cur, ddir)

    def _monitor() -> None:
        timed_out = False
        timeout_reason: str | None = None
        triggered_idle_sec = idle_timeout_sec
        exit_code: int | None = None
        current: dict[str, Any] | None = None
        handle: Any = None
        fallback_exit = False
        if reattached and os.name == "nt":
            handle = _open_process_handle(pid)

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

        def _terminate_and_poll() -> int | None:
            nonlocal fallback_exit
            if proc is not None:
                terminate_process_tree(proc)
                return proc.poll()
            _terminate_external_process(pid)
            if handle is not None:
                deadline = time.monotonic() + 1.0
                while time.monotonic() < deadline:
                    code = _poll_process_handle(handle)
                    if code is not None:
                        return code
                    time.sleep(0.05)
                return _poll_process_handle(handle)
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and _is_pid_alive(pid):
                time.sleep(0.05)
            if not _is_pid_alive(pid):
                fallback_exit = True
            return None

        bg_grace_exit = False
        try:
            if reattached:
                for replay_line in _read_tail_lines(final=False):
                    _handle_line(replay_line, replay=True)
            while True:
                if proc is not None:
                    rc = proc.poll()
                    if rc is not None:
                        exit_code = rc
                        break
                else:
                    if handle is not None:
                        polled = _poll_process_handle(handle)
                        if polled is not None:
                            exit_code = polled
                            break
                    elif not _is_pid_alive(pid):
                        fallback_exit = True
                        break
                for new_line in _read_tail_lines(final=False):
                    _handle_line(new_line)
                now_mono = time.monotonic()
                # Model already produced its final reply and only a background shell lingers:
                # gracefully reap the residual process after 20s instead of marking TIMEOUT.
                if (
                    not bg_grace_exit
                    and turn_stopped_at[0] is not None
                    and bg_wait_since[0] is not None
                    and (now_mono - max(turn_stopped_at[0], bg_wait_since[0])) >= 20.0
                ):
                    if proc is not None:
                        terminate_process_tree(proc)
                        try:
                            proc.wait(timeout=1.0)
                        except Exception:
                            pass
                    else:
                        _terminate_external_process(pid)
                    exit_code = 0
                    bg_grace_exit = True
                    break
                if timeout_sec > 0 and (now_mono - start_mono) >= timeout_sec:
                    timed_out = True
                    timeout_reason = "hard"
                    exit_code = _terminate_and_poll()
                    break
                # idle_timeout_sec <= 0 completely disables silent-timeout checks (including LLM-step relaxation).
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
                        exit_code = _terminate_and_poll()
                        break
                if max_steps > 0 and steps_count[0] >= max_steps:
                    timed_out = True
                    timeout_reason = "max_steps"
                    exit_code = _terminate_and_poll()
                    break
                time.sleep(0.12)

            for tail_line in _read_tail_lines(final=True):
                _handle_line(tail_line)
            if fallback_exit:
                inferred = 0 if turn_stopped_at[0] is not None else 1
                if inferred != 0 and not saw_error_event[0]:
                    try:
                        parsed_inf = parse_ndjson_summary(
                            lpath, backend_type=backend_type, tail_chars=1500
                        )
                        inferred_summary = str(parsed_inf.get("summary") or "").strip()
                    except Exception:
                        inferred_summary = ""
                    if inferred_summary and detect_limit_error(inferred_summary) is None:
                        inferred = 0
                exit_code = inferred
            _sanitize_log_in_place(lpath)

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

            parsed = parse_ndjson_summary(lpath, backend_type=backend_type, tail_chars=12000)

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
                current["termination_reason"] = "stop_requested"
                if disk_stop_requested:
                    current["stop_requested"] = True
            elif bg_grace_exit:
                current["status"] = "completed"
                current["exit_code"] = 0
                current["error"] = None
                current["termination_reason"] = "background_wait_grace_exit"
                bg_warn = "模型已输出最终回复，后台残留任务超 20s 已自动收口。"
                if current.get("warning"):
                    current["warning"] = f"{current['warning']}；{bg_warn}"
                else:
                    current["warning"] = bg_warn
            elif timed_out:
                current["status"] = "timed_out"
                if timeout_reason == "idle":
                    current["error"] = {"code": "TIMEOUT", "message": f"子代理连续 {triggered_idle_sec}s 无任何输出（疑似卡死），已自动终止回收。"}
                    current["termination_reason"] = "idle_timeout"
                elif timeout_reason == "max_steps":
                    current["error"] = {"code": "TIMEOUT", "message": f"子代理执行步数达到上限 {max_steps} 步（疑似陷入循环），已自动终止回收。"}
                    current["termination_reason"] = "max_steps"
                else:
                    current["error"] = {"code": "TIMEOUT", "message": f"任务超过总时长上限 {timeout_sec}s，已自动终止回收。"}
                    current["termination_reason"] = "hard_timeout"
                _backfill_job_from_log_and_worktree(current, parse_usage=True, refresh_changes=True)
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
                        current["termination_reason"] = "rate_limit"

            if wt_path and wt_path.exists():
                try:
                    changed_kwargs: dict[str, Any] = {}
                    if _accepts_keyword_callable(get_changed_files, "base_commit"):
                        changed_kwargs["base_commit"] = current.get("base_commit")
                    raw_changes = get_changed_files(wt_path, **changed_kwargs)
                    current["changed_files"] = [item["path"] for item in raw_changes]
                    _apply_change_fingerprint(current, raw_changes)
                except TurnoutError:
                    pass
            if mode == "ro" and ro_pre_dirty is not None:
                ro_check_root: Path | None = None
                if wt_path and wt_path.exists():
                    try:
                        ro_check_root = detect_repo_root(run_cwd)
                    except TurnoutError:
                        ro_check_root = wt_path
                elif repo_root:
                    ro_check_root = repo_root
                if ro_check_root is not None:
                    try:
                        post_dirty = has_uncommitted_changes(ro_check_root)
                        new_dirty = sorted(set(post_dirty) - set(ro_pre_dirty))
                        ro_warns: list[str] = []
                        if new_dirty:
                            ro_warns.append(
                                f"只读模式下检测到工作区出现新未提交改动：{new_dirty}"
                            )
                        if ro_pre_head is not None or ro_pre_diff_hash is not None:
                            post_head, post_diff_hash = _git_state_fingerprint(ro_check_root)
                            head_changed = (
                                ro_pre_head is not None
                                and post_head is not None
                                and post_head != ro_pre_head
                            )
                            diff_changed = (
                                ro_pre_diff_hash is not None
                                and post_diff_hash is not None
                                and post_diff_hash != ro_pre_diff_hash
                            )
                            if head_changed or diff_changed:
                                leak_parts: list[str] = []
                                if head_changed:
                                    leak_parts.append("git HEAD 已变化")
                                if diff_changed:
                                    leak_parts.append("已跟踪文件 diff 内容变化")
                                ro_warns.append(
                                    "只读模式下检测到写泄漏（"
                                    + "、".join(leak_parts)
                                    + "）"
                                )
                        for ro_warn in ro_warns:
                            if current.get("warning"):
                                current["warning"] = f"{current.get('warning')}；{ro_warn}"
                            else:
                                current["warning"] = ro_warn
                    except TurnoutError:
                        pass

            current["summary"] = parsed["summary"]
            if parsed.get("session_id"):
                current["session_id"] = parsed["session_id"]
            if parsed.get("usage") is not None:
                current["usage"] = _attach_usage_tps(parsed["usage"], current.get("duration_ms"))
            if current.get("status") == "completed":
                if current.get("task_type") == "review":
                    try:
                        review_report = parse_acceptance_report(
                            current.get("summary") or "",
                            current.get("prompt_criteria"),
                            source="independent_review",
                            review_job_id=job_id,
                        )
                    except Exception:
                        review_report = None
                    if isinstance(review_report, dict):
                        current["acceptance_report"] = review_report
                        target_tid_raw = current.get("target_job_id")
                        if isinstance(target_tid_raw, str) and target_tid_raw.strip():
                            target_tid = target_tid_raw.strip()
                            try:
                                with interprocess_file_lock(
                                    _job_lock_path(target_tid, ddir), timeout_sec=10.0
                                ) as acquired:
                                    if not acquired:
                                        raise TimeoutError("target job lock timeout")
                                    target_job_rec = load_job(target_tid, ddir)
                                    target_job_rec["acceptance_report"] = review_report
                                    target_job_rec["review_job_id"] = job_id
                                    fp_rec = target_job_rec.get("change_fingerprint")
                                    if review_report.get("verdict") == "fail":
                                        if isinstance(fp_rec, dict):
                                            flags_rec = list(fp_rec.get("flags") or [])
                                            if ACCEPTANCE_FAILED_FLAG not in flags_rec:
                                                flags_rec.append(ACCEPTANCE_FAILED_FLAG)
                                            fp_rec["flags"] = flags_rec
                                            target_job_rec["change_fingerprint"] = fp_rec
                                    elif isinstance(fp_rec, dict):
                                        flags_rec = list(fp_rec.get("flags") or [])
                                        if ACCEPTANCE_FAILED_FLAG in flags_rec:
                                            fp_rec["flags"] = [
                                                flag
                                                for flag in flags_rec
                                                if flag != ACCEPTANCE_FAILED_FLAG
                                            ]
                                            target_job_rec["change_fingerprint"] = fp_rec
                                    save_job(target_job_rec, ddir)
                            except Exception as exc:
                                acc_warn = (
                                    f"回写目标任务 {target_tid} 验收结论失败："
                                    f"{type(exc).__name__}: {exc}"
                                )
                                if current.get("warning"):
                                    current["warning"] = f"{current['warning']}；{acc_warn}"
                                else:
                                    current["warning"] = acc_warn
                elif (
                    current.get("mode") == "rw"
                    and current.get("prompt_criteria")
                    and not (
                        isinstance(current.get("acceptance_report"), dict)
                        and current["acceptance_report"].get("source") == "independent_review"
                    )
                ):
                    try:
                        self_report = parse_acceptance_report(
                            current.get("summary") or "",
                            current.get("prompt_criteria"),
                            source="self_check",
                            review_job_id=None,
                        )
                    except Exception:
                        self_report = None
                    if isinstance(self_report, dict):
                        current["acceptance_report"] = self_report
            if current.get("status") == "completed":
                latest_cfg, _, _ = load_config(ddir)
                if mode == "rw" and current.get("changed_files"):
                    acc_policy = str(latest_cfg.get("acceptance_policy") or "auto")
                    current["acceptance_risk"] = evaluate_acceptance_risk(
                        current, acceptance_policy=acc_policy
                    )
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
                                gate_kwargs: dict[str, Any] = {}
                                if _accepts_keyword_callable(get_changed_files, "base_commit"):
                                    gate_kwargs["base_commit"] = current.get("base_commit")
                                pending_changes = get_changed_files(wt_path, **gate_kwargs)
                                oos_now = _check_out_of_scope_gate(current, pending_changes)
                                if oos_now:
                                    current["out_of_scope_files"] = oos_now
                                    current["status"] = "completed"
                                    current["auto_applied"] = False
                                    current["error_code"] = "OUT_OF_SCOPE_EDIT"
                                    oos_warn = (
                                        "自动合入已阻断（OUT_OF_SCOPE_EDIT：变更超出任务申报 files 范围："
                                        f"{', '.join(oos_now)}），已保留 Worktree，请人工审阅后手动应用或使用 apply --force 强制合入。"
                                    )
                                    if current.get("warning"):
                                        current["warning"] = f"{current['warning']}；{oos_warn}"
                                    else:
                                        current["warning"] = oos_warn
                                    apply_res: dict[str, Any] | None = None
                                elif (
                                    not current.get("worktree_handed_off_to")
                                    and isinstance(current.get("static_check"), dict)
                                    and current["static_check"].get("passed") is False
                                ):
                                    sc_now = current["static_check"]
                                    current["status"] = "completed"
                                    current["auto_applied"] = False
                                    if current.get("error_code") != "OUT_OF_SCOPE_EDIT":
                                        current["error_code"] = "STATIC_CHECK_FAILED"
                                    sc_issue_count = len(sc_now.get("issues") or [])
                                    sc_compact = format_static_check_compact(sc_now)
                                    static_warn = (
                                        "自动合入已阻断（STATIC_CHECK_FAILED：静态体检未通过，"
                                        f"共 {sc_issue_count} 项问题"
                                        + (f"：{sc_compact}" if sc_compact else "")
                                        + "），已保留 Worktree，请修复后重新合入，"
                                        "或确认无误后使用 apply --force / 面板强制合入。"
                                    )
                                    if current.get("warning"):
                                        current["warning"] = f"{current['warning']}；{static_warn}"
                                    else:
                                        current["warning"] = static_warn
                                    apply_res = None
                                elif (
                                    isinstance(current.get("acceptance_risk"), dict)
                                    and current["acceptance_risk"].get("requires_review_before_apply")
                                ):
                                    acc_compact = format_acceptance_risk_compact(
                                        current["acceptance_risk"]
                                    )
                                    current["status"] = "completed"
                                    current["auto_applied"] = False
                                    current["error_code"] = ACCEPTANCE_REVIEW_REQUIRED_CODE
                                    review_warn = (
                                        "自动合入已暂停（ACCEPTANCE_REVIEW_REQUIRED：命中高风险先审后合规则，"
                                        + acc_compact
                                        + f"），已保留 Worktree 未写入主工作区。请审阅 diff 与影响面后执行 turnoutctl apply {job_id} 或在面板点击应用。"
                                    )
                                    if current.get("warning"):
                                        current["warning"] = f"{current['warning']}；{review_warn}"
                                    else:
                                        current["warning"] = review_warn
                                    apply_res = None
                                else:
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
                        if apply_res is not None:
                            if not apply_res.get("applied") and apply_res.get("snapshot_path") is None:
                                current["status"] = "completed"
                                current["error"] = None
                                no_change_warn = "自动合入已跳过：Worktree 无任何待合入改动。"
                                if current.get("warning"):
                                    current["warning"] = f"{current['warning']}；{no_change_warn}"
                                else:
                                    current["warning"] = no_change_warn
                            else:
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
            _backfill_job_from_log_and_worktree(current, parse_usage=True, refresh_changes=True)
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
                                current["termination_reason"] = "stop_requested"
                        if latest is not None and (latest_status == "running" or premature_orphan):
                            if current.get("status") in ("completed", "applied", "stopped"):
                                current["error"] = None
                            atomic_write_json(path, current)
            finally:
                _cleanup_plan_files(plan)
                with _LOCK:
                    _MONITOR_THREADS.pop(job_id, None)
                _close_process_handle(handle)
                try:
                    dispatch_next_queued_jobs(ddir)
                except Exception:
                    pass

    monitor_thread = threading.Thread(target=_monitor, daemon=True)
    with _LOCK:
        _MONITOR_THREADS[job_id] = monitor_thread
    monitor_thread.start()
    return monitor_thread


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


def _reattach_single_job(
    job_id: str,
    data_dir: Path,
    cfg: dict[str, Any] | None = None,
) -> bool:
    """Atomically claim a live-but-unmonitored job and start a re-attached monitor."""
    ddir = Path(data_dir)
    try:
        with interprocess_file_lock(_job_lock_path(job_id, ddir), timeout_sec=10.0) as acquired:
            if not acquired:
                return False
            path = _job_path(job_id, ddir)
            try:
                if not path.exists():
                    return False
                job = read_json_with_retry(path)
            except (OSError, json.JSONDecodeError, ValueError):
                return False
            if not isinstance(job, dict) or job.get("status") != "running":
                return False
            pid = job.get("pid")
            if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
                return False
            if not _is_pid_alive(pid):
                return False
            raw_mon = job.get("monitor_pid")
            if (
                isinstance(raw_mon, int)
                and not isinstance(raw_mon, bool)
                and raw_mon > 0
                and raw_mon != os.getpid()
                and _is_pid_alive(raw_mon)
            ):
                return False
            with _LOCK:
                existing_thread = _MONITOR_THREADS.get(job_id)
            if existing_thread is not None and existing_thread.is_alive():
                return False
            if cfg is None:
                cfg, _, _ = load_config(ddir)
            job["monitor_pid"] = os.getpid()
            save_job(job, ddir)
            adapter = get_adapter(str(job.get("backend_type") or job.get("backend") or ""))
            _start_monitor_thread(
                job_id,
                None,
                int(pid),
                adapter,
                cfg,
                ddir,
                plan=None,
                reattached=True,
            )
            return True
    except (OSError, TurnoutError):
        return False


def reattach_live_jobs(data_dir: Path | None = None) -> list[str]:
    """Scan running jobs and re-attach monitors for detached children whose monitor died."""
    ddir = data_dir or get_data_dir()
    jdir = jobs_dir(ddir)
    if not jdir.exists():
        return []
    try:
        cfg, _, _ = load_config(ddir)
    except Exception:
        cfg = {}
    reattached: list[str] = []
    for p in sorted(jdir.glob("job_*.json")):
        try:
            job = read_json_with_retry(p)
        except (OSError, json.JSONDecodeError, ValueError):
            continue
        if not isinstance(job, dict) or job.get("status") != "running":
            continue
        jid = str(job.get("job_id") or p.stem)
        try:
            validate_job_id(jid)
        except TurnoutError:
            continue
        with _LOCK:
            mon = _MONITOR_THREADS.get(jid)
        if mon is not None and mon.is_alive():
            continue
        raw_pid = job.get("pid")
        if not isinstance(raw_pid, int) or isinstance(raw_pid, bool) or raw_pid <= 0:
            continue
        if not _is_pid_alive(raw_pid):
            continue
        raw_mon = job.get("monitor_pid")
        if (
            isinstance(raw_mon, int)
            and not isinstance(raw_mon, bool)
            and raw_mon > 0
            and raw_mon != os.getpid()
            and _is_pid_alive(raw_mon)
        ):
            continue
        if _reattach_single_job(jid, ddir, cfg=cfg):
            reattached.append(jid)
    return reattached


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
    if job.get("status") == "queued":
        dead_since.pop(jid, None)
        return job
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

    raw_mon_pid = job.get("monitor_pid")
    has_mon_pid = isinstance(raw_mon_pid, int) and not isinstance(raw_mon_pid, bool) and raw_mon_pid > 0
    mon_alive = False
    if has_mon_pid:
        mon_alive = _is_pid_alive(raw_mon_pid)

    if _is_pid_alive(raw_pid):
        dead_since.pop(jid, None)
        if not mon_alive and _CAN_REATTACH:
            try:
                if _reattach_single_job(jid, data_dir or get_data_dir()):
                    try:
                        return load_job(jid, data_dir)
                    except TurnoutError:
                        return job
            except Exception:
                pass
        return job

    if has_mon_pid:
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
        latest["termination_reason"] = "monitor_restart"
        _backfill_job_from_log_and_worktree(latest, parse_usage=True, refresh_changes=True)
        wt_raw = latest.get("worktree_path")
        wt_exists = bool(wt_raw and Path(str(wt_raw)).exists())
        latest["has_recoverable_changes"] = bool(latest.get("changed_files") and wt_exists)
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
        if _CAN_REATTACH and any(jobs[jid].get("status") == "queued" for jid in ids):
            try:
                dispatch_next_queued_jobs(data_dir)
            except Exception:
                pass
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
    safe_tail = max(100, min(int(tail_chars), 12000 if include_details else 8000))
    job = load_job(job_id, data_dir)
    return _format_job_result(job, tail_chars=safe_tail, data_dir=data_dir, include_details=include_details)


def stop_job(job_id: str, data_dir: Path | None = None) -> dict[str, Any]:
    ddir = data_dir or get_data_dir()
    job = load_job(job_id, ddir)
    if job["status"] == "queued":
        with interprocess_file_lock(_job_lock_path(job_id, ddir), timeout_sec=10.0) as acquired:
            if not acquired:
                raise TurnoutError("LOCK_TIMEOUT", f"获取任务锁超时：{job_id}")
            latest = load_job(job_id, ddir)
            if latest.get("status") != "queued":
                raise TurnoutError(
                    "INVALID_STATE", f"任务当前状态为 {latest.get('status')}，无法停止。"
                )
            finished = time.time()
            try:
                created = float(latest.get("created_at") or finished)
            except (TypeError, ValueError):
                created = finished
            latest["status"] = "stopped"
            latest["finished_at"] = finished
            latest["duration_ms"] = max(0, int((finished - created) * 1000))
            latest["error"] = None
            latest["termination_reason"] = "stop_requested"
            latest["launch_spec"] = None
            latest["pid"] = None
            latest["monitor_pid"] = None
            save_job(latest, ddir)
        dispatch_next_queued_jobs(ddir)
        return _format_job_result(load_job(job_id, ddir), data_dir=ddir)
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
        dispatch_next_queued_jobs(ddir)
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
            latest["termination_reason"] = "stop_requested"
            _backfill_job_from_log_and_worktree(latest, parse_usage=True, refresh_changes=True)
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
                        latest["termination_reason"] = "stop_requested"
                        _backfill_job_from_log_and_worktree(latest, parse_usage=True, refresh_changes=True)
                        save_job(latest, ddir)
    dispatch_next_queued_jobs(ddir)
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


def _is_orphan_recoverable(job: dict[str, Any]) -> bool:
    if job.get("status") != "failed":
        return False
    err = job.get("error")
    if not isinstance(err, dict) or err.get("code") != "ORPHANED_JOB":
        return False
    if job.get("has_recoverable_changes"):
        return True
    wt_raw = job.get("worktree_path")
    wt_exists = bool(wt_raw and Path(str(wt_raw)).exists())
    return bool(wt_exists and job.get("changed_files"))


def apply_job(job_id: str, force: bool = False, data_dir: Path | None = None) -> dict[str, Any]:
    ddir = data_dir or get_data_dir()
    cfg, _, _ = load_config(ddir)
    job = load_job(job_id, ddir)

    def _validate_apply_state(candidate: dict[str, Any]) -> None:
        if candidate.get("mode") == "ro":
            raise TurnoutError("INVALID_STATE", f"任务 {job_id} 为只读任务，不允许合入。")
        if candidate.get("worktree_handed_off_to"):
            raise TurnoutError(
                "INVALID_STATE",
                f"任务 {job_id} 的 Worktree 已移交或复用给后续任务 {candidate['worktree_handed_off_to']}，不允许再次合入。",
            )
        status = candidate.get("status")
        if status in ("completed", "reverted", "timed_out", "stopped"):
            if status in ("timed_out", "stopped") and not bool(candidate.get("changed_files")):
                raise TurnoutError("INVALID_STATE", f"任务 {job_id} 状态为 {status}，不允许合入。")
            return
        if force and _is_orphan_recoverable(candidate):
            return
        if status == "failed" and isinstance(candidate.get("error"), dict) and candidate["error"].get("code") == "ORPHANED_JOB":
            raise TurnoutError(
                "INVALID_STATE",
                f"任务 {job_id} 为失联失败（ORPHANED_JOB），仅支持 force=true 且存在可恢复改动时恢复合入。",
            )
        raise TurnoutError("INVALID_STATE", f"任务 {job_id} 状态为 {status}，不允许合入。")

    _validate_apply_state(job)
    if not job.get("worktree_path") or not job.get("repo_root"):
        raise TurnoutError("INVALID_STATE", f"任务 {job_id} 状态为 {job['status']}，不允许合入。")
    if not Path(str(job["worktree_path"])).exists():
        raise TurnoutError("INVALID_STATE", f"任务 {job_id} 关联的隔离工作树已不存在，无法重新应用。")
    repo_root = Path(str(job["repo_root"]))
    max_snap = int(cfg.get("limits", {}).get("max_snapshot_file_bytes", 10485760))
    orphan_recover = bool(force and _is_orphan_recoverable(job))
    out_of_scope_override = False
    out_of_scope_files: list[str] = []
    static_check_override = False
    with require_file_lock(
        repo_lock_path(ddir, repo_root),
        timeout_sec=30.0,
    ):
        with interprocess_file_lock(_job_lock_path(job_id, ddir), timeout_sec=10.0) as acquired:
            if not acquired:
                raise TurnoutError("LOCK_TIMEOUT", f"获取任务锁超时：{job_id}")
            job = load_job(job_id, ddir)
            _validate_apply_state(job)
            orphan_recover = bool(force and _is_orphan_recoverable(job))
            if not job.get("worktree_path") or not job.get("repo_root"):
                raise TurnoutError("INVALID_STATE", f"任务 {job_id} 状态为 {job['status']}，不允许合入。")
            wt_path_apply = Path(str(job["worktree_path"]))
            if not wt_path_apply.exists():
                raise TurnoutError("INVALID_STATE", f"任务 {job_id} 关联的隔离工作树已不存在，无法重新应用。")
            apply_changed_kwargs: dict[str, Any] = {}
            if _accepts_keyword_callable(get_changed_files, "base_commit"):
                apply_changed_kwargs["base_commit"] = job.get("base_commit")
            # Fail closed: a TurnoutError from get_changed_files must abort apply,
            # never bypass the out-of-scope whitelist gate.
            pending_changes = get_changed_files(wt_path_apply, **apply_changed_kwargs)
            if pending_changes is not None:
                _apply_change_fingerprint(job, pending_changes)
                out_of_scope_files = _check_out_of_scope_gate(job, pending_changes)
                if out_of_scope_files:
                    if not force:
                        save_job(job, ddir)
                        raise TurnoutError(
                            "OUT_OF_SCOPE_EDIT",
                            f"任务 {job_id} 的待合入改动超出申报 files 范围：{', '.join(out_of_scope_files)}；已中止合入（如确认覆盖请传 force=true）。",
                            {
                                "job_id": job_id,
                                "out_of_scope_files": list(out_of_scope_files),
                            },
                        )
                    out_of_scope_override = True
                if job.get("mode") == "rw" and not job.get("worktree_handed_off_to"):
                    static_res = run_static_sanity_check(wt_path_apply, pending_changes)
                    job["static_check"] = static_res
                    if not static_res.get("passed"):
                        if not force:
                            save_job(job, ddir)
                            raise TurnoutError(
                                "STATIC_CHECK_FAILED",
                                f"静态体检未通过（共 {len(static_res.get('issues') or [])} 项问题），拒绝合入。请修复或传 force=true 强制放行。",
                                {
                                    "job_id": job_id,
                                    "issues": static_res.get("issues") or [],
                                    "static_check": static_res,
                                },
                            )
                        static_check_override = True
            res = apply_worktree_changes(
                job_id=job_id,
                repo_root=Path(job["repo_root"]),
                worktree_path=wt_path_apply,
                base_commit=str(job.get("base_commit") or ""),
                force=bool(force or orphan_recover),
                max_file_bytes=max_snap,
                data_dir=ddir,
            )
            if not res.get("applied") and res.get("snapshot_path") is None:
                raise TurnoutError(
                    "INVALID_STATE",
                    f"任务 {job_id} 的隔离工作树没有可合入的改动。",
                )
            job["status"] = "applied"
            job["applied_at"] = time.time()
            job["snapshot_path"] = res.get("snapshot_path")
            job["error"] = None
            job["has_recoverable_changes"] = False
            if job.get("error_code") in (
                "OUT_OF_SCOPE_EDIT",
                "STATIC_CHECK_FAILED",
                ACCEPTANCE_REVIEW_REQUIRED_CODE,
            ):
                job.pop("error_code", None)
            if out_of_scope_override:
                job["out_of_scope_override"] = True
            else:
                job.pop("out_of_scope_override", None)
            if static_check_override:
                job["static_check_override"] = True
            else:
                job.pop("static_check_override", None)
            save_job(job, ddir)
    result: dict[str, Any] = {"job_id": job_id, "status": "applied", **res}
    if out_of_scope_override:
        result["out_of_scope_override"] = True
        result["out_of_scope_files"] = list(out_of_scope_files)
    if static_check_override:
        result["static_check_override"] = True
    if orphan_recover:
        result["recovered_from_orphan"] = True
        result["message"] = "ORPHANED_JOB 失联任务已成功恢复并合入改动。"
    return result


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
            cur.pop("out_of_scope_override", None)
            cur.pop("static_check_override", None)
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
            if _usage_is_empty_or_zero(cur.get("usage")) and cur.get("log_path"):
                try:
                    log_file = Path(str(cur["log_path"]))
                except (TypeError, ValueError):
                    log_file = None
                if log_file is not None and log_file.exists():
                    _backfill_job_from_log_and_worktree(cur, parse_usage=True, refresh_changes=False)
            wt_now = cur.get("worktree_path")
            rr_now = cur.get("repo_root")
            if wt_now and not cur.get("worktree_handed_off_to"):
                remove_worktree(
                    Path(rr_now) if rr_now else Path(wt_now).parent,
                    Path(wt_now),
                    data_dir=ddir,
                )
            was_queued = cur.get("status") == "queued"
            cur["status"] = "discarded"
            cur["worktree_path"] = None
            if was_queued:
                cur["launch_spec"] = None
            save_job(cur, ddir)
            return {"job_id": job_id, "status": "discarded"}

    if lock_repo is not None:
        with require_file_lock(
            repo_lock_path(ddir, lock_repo),
            timeout_sec=30.0,
        ):
            result = _do_discard()
    else:
        result = _do_discard()
    dispatch_next_queued_jobs(ddir)
    return result


def cleanup_expired(data_dir: Path | None = None) -> dict[str, int]:
    """Remove expired logs and snapshots safely without deleting active worktrees."""
    cfg, _, _ = load_config(data_dir)
    limits = cfg.get("limits", {})
    log_days = int(limits.get("log_retention_days", 7))
    snap_days = int(limits.get("snapshot_retention_days", 14))
    now = time.time()
    removed_logs = 0
    removed_snaps = 0
    removed_ro_worktrees = 0
    all_jobs = list_jobs(limit=500, data_dir=data_dir)

    for item in all_jobs:
        age_days = (now - float(item.get("finished_at") or item.get("created_at") or now)) / 86400.0
        if item.get("status") in ("completed", "failed", "stopped", "timed_out", "discarded", "reverted"):
            if age_days > log_days and not item.get("worktree_path"):
                lp = Path(item["log_path"])
                if lp.exists():
                    lp.unlink(missing_ok=True)
                    removed_logs += 1

    for item in all_jobs:
        if item.get("mode") != "ro":
            continue
        if item.get("status") not in ("completed", "failed", "timed_out", "stopped", "discarded"):
            continue
        if not item.get("worktree_path") or item.get("worktree_handed_off_to"):
            continue
        try:
            ts_raw = item.get("finished_at") or item.get("created_at")
            ts_val = float(ts_raw) if ts_raw is not None else now
        except (TypeError, ValueError):
            ts_val = now
        if (now - ts_val) <= RO_WORKTREE_TTL_SEC:
            continue
        try:
            job = load_job(str(item["job_id"]), data_dir)
        except TurnoutError:
            continue
        if job.get("worktree_handed_off_to") or not job.get("worktree_path"):
            continue
        wt_now = Path(str(job["worktree_path"]))
        rr_now = job.get("repo_root")
        try:
            remove_worktree(
                Path(str(rr_now)) if rr_now else wt_now.parent,
                wt_now,
                data_dir=data_dir,
            )
        except (OSError, TurnoutError):
            continue
        job["worktree_path"] = None
        save_job(job, data_dir)
        removed_ro_worktrees += 1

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

    return {
        "removed_logs": removed_logs,
        "removed_snapshots": removed_snaps,
        "removed_ro_worktrees": removed_ro_worktrees,
    }
