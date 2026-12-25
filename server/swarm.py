"""Deterministic Swarm runtime layer: grouping, file conflict guards, persistence, and batch control."""

from __future__ import annotations

import json
import os
import posixpath
import re
import secrets
import time
from pathlib import Path
from typing import Any

from server.acceptance import (
    ACCEPTANCE_FAILED_FLAG,
    format_acceptance_compact,
    format_impact_compact,
    format_static_check_compact,
)
from server.config import TurnoutError, atomic_write_text, get_data_dir, validate_job_id
from server.file_lock import (
    interprocess_file_lock,
    read_json_with_retry,
    read_text_with_retry,
)
from server.worktree import format_change_fingerprint_compact

SWARM_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{1,47}$")
SWARM_STATUSES: tuple[str, ...] = (
    "queued",
    "running",
    "completed",
    "applied",
    "failed",
    "timed_out",
    "stopped",
    "reverted",
    "discarded",
)
_ACTIVE_STATUSES = frozenset({"running", "queued"})
_APPLY_READY_STATUSES = frozenset({"completed"})
_DISCARDABLE_STATUSES = frozenset(
    {"completed", "reverted", "stopped", "failed", "timed_out"}
)
_LINE_SUFFIX_RE = re.compile(r":\d+(?:-\d+)?$")
_DEFAULT_MAX_CONCURRENCY = 4


# ---------------------------------------------------------------------------
# Constants & ID validation
# ---------------------------------------------------------------------------


def validate_swarm_id(swarm_id: str) -> str:
    """Validate and return a swarm_id, raising INVALID_ARGUMENT when malformed."""
    if not isinstance(swarm_id, str) or not SWARM_ID_RE.match(swarm_id):
        raise TurnoutError(
            "INVALID_ARGUMENT",
            f"非法的 swarm_id 格式：{swarm_id!r}",
            {"swarm_id": swarm_id if isinstance(swarm_id, str) else None},
        )
    return swarm_id


def generate_swarm_id() -> str:
    """Generate a unique swarm_id."""
    return f"swm_{int(time.time())}_{secrets.token_hex(3)}"


# ---------------------------------------------------------------------------
# Path normalization & conflict detection
# ---------------------------------------------------------------------------


def _resolve_data_dir(data_dir: Path | None = None) -> Path:
    return Path(data_dir) if data_dir is not None else get_data_dir()


def swarms_dir(data_dir: Path | None = None) -> Path:
    """Return the directory holding swarm records and shared context files."""
    return _resolve_data_dir(data_dir) / "swarms"


def _swarm_record_path(swarm_id: str, data_dir: Path | None = None) -> Path:
    return swarms_dir(data_dir) / f"{validate_swarm_id(swarm_id)}.json"


def _swarm_context_path(swarm_id: str, data_dir: Path | None = None) -> Path:
    return swarms_dir(data_dir) / f"{validate_swarm_id(swarm_id)}_context.md"


def _swarm_lock_path(swarm_id: str, data_dir: Path | None = None) -> Path:
    ddir = _resolve_data_dir(data_dir)
    return ddir / "locks" / f"swarm_{validate_swarm_id(swarm_id)}.lock"


def _norm_repo_key(raw: Any) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        resolved = str(Path(raw.strip()).resolve())
    except (OSError, ValueError):
        resolved = raw.strip().replace("\\", "/")
    return os.path.normcase(resolved).replace("\\", "/")


def normalize_target_files(
    files: list[str] | None,
    repo_root: str | None = None,
) -> list[str]:
    """Normalize target file paths for overlap checks, preserving first-seen order."""
    if files is None:
        return []
    if isinstance(files, str):
        items: list[Any] = [files]
    elif isinstance(files, (list, tuple)):
        items = list(files)
    else:
        return []

    repo_resolved: Path | None = None
    repo_key: str | None = None
    if isinstance(repo_root, str) and repo_root.strip():
        try:
            repo_resolved = Path(repo_root.strip()).resolve()
            repo_key = os.path.normcase(str(repo_resolved)).rstrip("\\/")
        except (OSError, ValueError):
            repo_resolved = None
            repo_key = None

    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, str):
            continue
        raw = item.strip()
        if not raw:
            continue
        raw = _LINE_SUFFIX_RE.sub("", raw).strip()
        if not raw:
            continue
        raw = raw.replace("\\", "/")

        if repo_resolved is not None and repo_key is not None:
            try:
                candidate = Path(raw)
                if candidate.is_absolute():
                    resolved = candidate.resolve()
                    path_key = os.path.normcase(str(resolved))
                    if path_key == repo_key:
                        raw = "."
                    elif path_key.startswith(repo_key + os.sep):
                        raw = os.path.relpath(str(resolved), str(repo_resolved)).replace("\\", "/")
                    else:
                        raw = resolved.as_posix()
            except (OSError, ValueError):
                pass

        norm = posixpath.normpath(raw)
        while norm.startswith("./"):
            norm = norm[2:]
        if not norm or norm == ".":
            continue
        dedup_key = norm.casefold() if os.name == "nt" else norm
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        result.append(norm)
    return result


def _clean_overlap_path(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    path = raw.strip().replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path.rstrip("/")


def _overlap_key(path: str) -> str:
    return path.casefold() if os.name == "nt" else path


def paths_overlap(paths_a: list[str], paths_b: list[str]) -> list[str]:
    """Return sorted conflicting paths between two path sets (exact or directory prefix)."""
    cleaned_a = [p for p in (_clean_overlap_path(p) for p in (paths_a or [])) if p]
    cleaned_b = [p for p in (_clean_overlap_path(p) for p in (paths_b or [])) if p]
    conflicts: dict[str, str] = {}
    for a in cleaned_a:
        key_a = _overlap_key(a)
        for b in cleaned_b:
            key_b = _overlap_key(b)
            if (
                key_a == key_b
                or key_b.startswith(key_a + "/")
                or key_a.startswith(key_b + "/")
            ):
                conflicts.setdefault(key_a, a)
                conflicts.setdefault(key_b, b)
    return sorted(conflicts.values())


def _swarm_config(cfg: Any) -> dict[str, Any]:
    if not isinstance(cfg, dict):
        return {}
    raw = cfg.get("swarm")
    return raw if isinstance(raw, dict) else {}


def _swarm_intensity(cfg: Any) -> str:
    raw = _swarm_config(cfg).get("intensity", "off")
    if raw is None:
        return "off"
    return str(raw).strip().lower()


def check_write_file_conflicts(
    files: list[str] | None,
    repo_root: str | None,
    swarm_id: str | None,
    existing_jobs: list[dict],
    cfg: dict,
) -> None:
    """Reject parallel rw jobs whose target files conflict under strict swarm locking."""
    swarm_cfg = _swarm_config(cfg)
    if _swarm_intensity(cfg) == "off":
        return
    if swarm_cfg.get("strict_file_lock", True) is not True:
        return

    current_repo_key = _norm_repo_key(repo_root)
    current_swarm = str(swarm_id) if swarm_id else ""
    blockers: list[dict] = []
    for job in existing_jobs or []:
        if not isinstance(job, dict):
            continue
        if job.get("mode") != "rw":
            continue
        status = job.get("status")
        same_repo_active = bool(
            current_repo_key
            and status in _ACTIVE_STATUSES
            and _norm_repo_key(job.get("repo_root") or job.get("cwd")) == current_repo_key
        )
        same_swarm_completed = bool(
            current_swarm
            and status == "completed"
            and str(job.get("swarm_id") or "") == current_swarm
        )
        if same_repo_active or same_swarm_completed:
            blockers.append(job)

    if not blockers:
        return

    target_files = normalize_target_files(files, repo_root=repo_root)
    if not target_files:
        blocking_ids = [str(j.get("job_id")) for j in blockers if j.get("job_id")]
        raise TurnoutError(
            "SWARM_FILE_CONFLICT",
            "并行写任务必须声明目标 files 白名单以避免同文件冲突",
            {"blocking_job_ids": blocking_ids},
        )

    conflicts: set[str] = set()
    blocking_ids: list[str] = []
    for other in blockers:
        other_repo = other.get("repo_root") or repo_root
        raw_other_files: list[Any] = []
        if isinstance(other.get("prompt_files"), (list, tuple)):
            raw_other_files.extend(other.get("prompt_files") or [])
        if isinstance(other.get("changed_files"), (list, tuple)):
            raw_other_files.extend(other.get("changed_files") or [])
        other_files = normalize_target_files(raw_other_files, repo_root=other_repo)
        overlap = paths_overlap(target_files, other_files)
        if not overlap:
            continue
        conflicts.update(overlap)
        other_id = other.get("job_id")
        if other_id and str(other_id) not in blocking_ids:
            blocking_ids.append(str(other_id))

    if not conflicts:
        return
    sorted_conflicts = sorted(conflicts)
    raise TurnoutError(
        "SWARM_FILE_CONFLICT",
        f"目标文件与进行中的写任务冲突: {', '.join(sorted_conflicts)}",
        {"conflicts": sorted_conflicts, "blocking_job_ids": blocking_ids},
    )


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------


def _new_swarm_record(
    swarm_id: str,
    *,
    conversation_id: str | None = None,
    repo_root: str | None = None,
    job_ids: list[str] | None = None,
) -> dict[str, Any]:
    now = time.time()
    return {
        "swarm_id": swarm_id,
        "created_at": now,
        "updated_at": now,
        "conversation_id": conversation_id,
        "repo_root": repo_root,
        "job_ids": list(job_ids or []),
        "applied_job_ids": [],
        "shared_context_path": None,
    }


def load_swarm(swarm_id: str, data_dir: Path | None = None) -> dict:
    """Load a swarm record, raising SWARM_NOT_FOUND when absent or unreadable."""
    validate_swarm_id(swarm_id)
    path = _swarm_record_path(swarm_id, data_dir)
    if not path.exists():
        raise TurnoutError("SWARM_NOT_FOUND", f"未找到 Swarm：{swarm_id}", {"swarm_id": swarm_id})
    try:
        raw = read_json_with_retry(path)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        raise TurnoutError(
            "SWARM_NOT_FOUND",
            f"读取 Swarm 记录失败：{swarm_id}",
            {"swarm_id": swarm_id, "path": str(path)},
        ) from exc
    if not isinstance(raw, dict):
        raise TurnoutError(
            "SWARM_NOT_FOUND",
            f"Swarm 记录格式非法：{swarm_id}",
            {"swarm_id": swarm_id, "path": str(path)},
        )
    record = dict(raw)
    record["swarm_id"] = swarm_id
    if not isinstance(record.get("job_ids"), list):
        record["job_ids"] = []
    if not isinstance(record.get("applied_job_ids"), list):
        record["applied_job_ids"] = []
    return record


def save_swarm(record: dict, data_dir: Path | None = None) -> Path:
    """Persist a swarm record under an interprocess lock using atomic writes."""
    if not isinstance(record, dict):
        raise TurnoutError("INVALID_ARGUMENT", "Swarm 记录必须为对象。")
    swarm_id = validate_swarm_id(str(record.get("swarm_id") or ""))
    ddir = _resolve_data_dir(data_dir)
    path = _swarm_record_path(swarm_id, ddir)
    payload = dict(record)
    payload["swarm_id"] = swarm_id
    now = time.time()
    payload.setdefault("created_at", now)
    payload["updated_at"] = now
    if not isinstance(payload.get("job_ids"), list):
        payload["job_ids"] = []
    if not isinstance(payload.get("applied_job_ids"), list):
        payload["applied_job_ids"] = []
    with interprocess_file_lock(_swarm_lock_path(swarm_id, ddir), timeout_sec=10.0) as acquired:
        if not acquired:
            raise TurnoutError("LOCK_TIMEOUT", f"获取 Swarm 锁超时：{swarm_id}")
        atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return path


def list_swarms(
    limit: int = 50,
    data_dir: Path | None = None,
    conversation_id: str | None = None,
    repo_root: str | None = None,
) -> list[dict]:
    """List persisted swarm records, newest first, with optional filters."""
    try:
        max_items = int(limit)
    except (TypeError, ValueError):
        max_items = 50
    if max_items <= 0:
        return []
    sdir = swarms_dir(data_dir)
    if not sdir.exists():
        return []
    filter_conv = _sanitize_conversation_id(conversation_id)
    filter_repo = _norm_repo_key(repo_root)
    items: list[dict] = []
    for path in sdir.glob("*.json"):
        if path.name.endswith("_context.json"):
            continue
        try:
            raw = read_json_with_retry(path)
        except (OSError, json.JSONDecodeError, ValueError):
            continue
        if not isinstance(raw, dict):
            continue
        if filter_conv is not None and _sanitize_conversation_id(raw.get("conversation_id")) != filter_conv:
            continue
        if filter_repo is not None and _norm_repo_key(raw.get("repo_root")) != filter_repo:
            continue
        items.append(raw)
    items.sort(
        key=lambda item: float(item.get("updated_at") or item.get("created_at") or 0.0),
        reverse=True,
    )
    return items[:max_items]


def save_shared_context(
    swarm_id: str,
    context: str,
    data_dir: Path | None = None,
) -> Path | None:
    """Persist shared context once; returns None when empty or already saved."""
    validate_swarm_id(swarm_id)
    if not isinstance(context, str) or not context.strip():
        return None
    ddir = _resolve_data_dir(data_dir)
    path = _swarm_context_path(swarm_id, ddir)
    with interprocess_file_lock(_swarm_lock_path(swarm_id, ddir), timeout_sec=10.0) as acquired:
        if not acquired:
            raise TurnoutError("LOCK_TIMEOUT", f"获取 Swarm 锁超时：{swarm_id}")
        if path.exists():
            return None
        atomic_write_text(path, context if context.endswith("\n") else context + "\n")
        record_path = _swarm_record_path(swarm_id, ddir)
        if record_path.exists():
            try:
                record = load_swarm(swarm_id, ddir)
            except TurnoutError:
                record = None
            if record is not None:
                record["shared_context_path"] = str(path)
                save_swarm(record, ddir)
    return path


def load_shared_context(swarm_id: str, data_dir: Path | None = None) -> str | None:
    """Return saved shared context text, or None if not present."""
    validate_swarm_id(swarm_id)
    path = _swarm_context_path(swarm_id, data_dir)
    if not path.exists():
        return None
    try:
        return read_text_with_retry(path, encoding="utf-8")
    except OSError:
        return None


# ---------------------------------------------------------------------------
# Auto-grouping for spontaneous parallel dispatch
# ---------------------------------------------------------------------------


def _sanitize_conversation_id(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    clean = re.sub(r"\s+", "_", raw.strip())
    return clean[:128] if clean else None


def resolve_or_create_swarm_id(
    explicit_swarm_id: str | None,
    cfg: dict,
    conversation_id: str | None,
    repo_root: str | None,
    active_jobs: list[dict],
    data_dir: Path | None = None,
) -> tuple[str | None, list[str]]:
    """Resolve an explicit/merged swarm_id or create one for matching active jobs."""
    if explicit_swarm_id:
        return validate_swarm_id(explicit_swarm_id), []

    if _swarm_intensity(cfg) == "off":
        return None, []

    conv_norm = _sanitize_conversation_id(conversation_id)
    repo_norm = _norm_repo_key(repo_root)
    if conv_norm is None and repo_norm is None:
        return None, []

    matches: list[dict] = []
    for job in active_jobs or []:
        if not isinstance(job, dict) or job.get("status") not in _ACTIVE_STATUSES:
            continue
        conv_match = bool(
            conv_norm is not None
            and _sanitize_conversation_id(job.get("conversation_id")) == conv_norm
        )
        repo_match = bool(
            repo_norm is not None
            and _norm_repo_key(job.get("repo_root") or job.get("cwd")) == repo_norm
        )
        if conv_match or repo_match:
            matches.append(job)

    if not matches:
        return None, []

    for job in matches:
        raw_sid = job.get("swarm_id")
        if not isinstance(raw_sid, str) or not raw_sid.strip():
            continue
        try:
            existing_id = validate_swarm_id(raw_sid.strip())
        except TurnoutError:
            continue
        ddir = _resolve_data_dir(data_dir)
        if not _swarm_record_path(existing_id, ddir).exists():
            member_ids = [
                str(j.get("job_id"))
                for j in matches
                if str(j.get("swarm_id") or "") == existing_id and j.get("job_id")
            ]
            record = _new_swarm_record(
                existing_id,
                conversation_id=conv_norm or _sanitize_conversation_id(job.get("conversation_id")),
                repo_root=repo_root or job.get("repo_root"),
                job_ids=member_ids,
            )
            save_swarm(record, ddir)
        return existing_id, []

    new_id = generate_swarm_id()
    backfill_ids = [str(j["job_id"]) for j in matches if j.get("job_id")]
    ddir = _resolve_data_dir(data_dir)
    record = _new_swarm_record(
        new_id,
        conversation_id=conv_norm or _sanitize_conversation_id(matches[0].get("conversation_id")),
        repo_root=repo_root or matches[0].get("repo_root"),
        job_ids=backfill_ids,
    )
    save_swarm(record, ddir)
    return new_id, backfill_ids


def register_job_in_swarm(
    swarm_id: str,
    job: dict,
    cfg: dict,
    data_dir: Path | None = None,
) -> dict:
    """Attach a job to a swarm record (creating it if needed) and persist the association."""
    validate_swarm_id(swarm_id)
    if not isinstance(job, dict):
        raise TurnoutError("INVALID_ARGUMENT", "job 必须为对象。")
    job_id = str(job.get("job_id") or "").strip()
    if not job_id:
        raise TurnoutError("INVALID_ARGUMENT", "job 缺少 job_id。")
    ddir = _resolve_data_dir(data_dir)
    job["swarm_id"] = swarm_id
    with interprocess_file_lock(_swarm_lock_path(swarm_id, ddir), timeout_sec=10.0) as acquired:
        if not acquired:
            raise TurnoutError("LOCK_TIMEOUT", f"获取 Swarm 锁超时：{swarm_id}")
        if _swarm_record_path(swarm_id, ddir).exists():
            record = load_swarm(swarm_id, ddir)
        else:
            record = _new_swarm_record(
                swarm_id,
                conversation_id=_sanitize_conversation_id(job.get("conversation_id")),
                repo_root=job.get("repo_root"),
            )
        job_ids = list(record.get("job_ids") or [])
        if job_id not in job_ids:
            job_ids.append(job_id)
        record["job_ids"] = job_ids
        if not record.get("conversation_id") and job.get("conversation_id"):
            record["conversation_id"] = _sanitize_conversation_id(job.get("conversation_id"))
        if not record.get("repo_root") and job.get("repo_root"):
            record["repo_root"] = job.get("repo_root")
        save_swarm(record, ddir)

    # Persist the swarm_id onto an already-saved job record without clobbering newer fields.
    from server import jobs as jobs_module

    try:
        existing_job = jobs_module.load_job(job_id, ddir)
    except TurnoutError as exc:
        if exc.code != "JOB_NOT_FOUND":
            raise
        existing_job = None
    if existing_job is not None and existing_job.get("swarm_id") != swarm_id:
        existing_job["swarm_id"] = swarm_id
        jobs_module.save_job(existing_job, ddir)
    return record


def effective_max_concurrency(cfg: dict) -> int:
    """Return swarm concurrency cap (0 disables/means unlimited; otherwise 1..8)."""
    if _swarm_intensity(cfg) == "off":
        return 0
    raw = _swarm_config(cfg).get("max_concurrency", _DEFAULT_MAX_CONCURRENCY)
    value = _DEFAULT_MAX_CONCURRENCY
    if not isinstance(raw, bool):
        try:
            value = int(raw)
        except (TypeError, ValueError, OverflowError):
            value = _DEFAULT_MAX_CONCURRENCY
    return max(1, min(8, value))


# ---------------------------------------------------------------------------
# Summary & Adaptive Brief Formatting
# ---------------------------------------------------------------------------


def _safe_int(value: Any) -> int:
    if value is None or isinstance(value, bool):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        try:
            return int(float(str(value).strip()))
        except (TypeError, ValueError, OverflowError):
            return 0


def _job_tokens(job: dict) -> tuple[int, int]:
    usage = job.get("usage")
    if not isinstance(usage, dict):
        return 0, 0
    cache_read = max(0, _safe_int(usage.get("cache_read_tokens", usage.get("cache_read"))))
    if usage.get("total_tokens") is not None:
        non_cache = _safe_int(usage.get("total_tokens"))
    else:
        input_tokens = _safe_int(usage.get("input_tokens", usage.get("input")))
        output_tokens = _safe_int(usage.get("output_tokens", usage.get("output")))
        reasoning_tokens = _safe_int(usage.get("reasoning_tokens", usage.get("reasoning")))
        non_cache = input_tokens + output_tokens + reasoning_tokens
    return max(0, non_cache), cache_read


def _aggregate_status(counts: dict[str, int], total: int) -> str:
    if counts["running"] > 0:
        return "running"
    if counts["queued"] > 0:
        return "queued"
    if total <= 0:
        return "completed"
    if counts["applied"] == total:
        return "applied"
    if counts["discarded"] == total:
        return "discarded"
    if counts["reverted"] == total:
        return "reverted"
    if counts["completed"] == total:
        return "completed"
    failures = counts["failed"] + counts["timed_out"]
    if failures == total:
        return "failed"
    if counts["stopped"] == total:
        return "stopped"
    return "partial"


def _is_apply_candidate(job: dict) -> bool:
    if job.get("mode") != "rw" or job.get("status") != "completed":
        return False
    if job.get("worktree_handed_off_to"):
        return False
    changed_files = job.get("changed_files")
    if isinstance(changed_files, list):
        return len(changed_files) > 0 or bool(job.get("partial_changes"))
    if changed_files is not None:
        return bool(changed_files) or bool(job.get("partial_changes"))
    return job.get("can_apply") is True


def compute_swarm_summary(swarm_record: dict, jobs: list[dict]) -> dict:
    """Compute status counts, token/file aggregates, overall status, and action flags."""
    job_list = [j for j in (jobs or []) if isinstance(j, dict)]
    counts: dict[str, int] = {status: 0 for status in SWARM_STATUSES}
    non_cache_tokens = 0
    cache_read_tokens = 0
    changed_files: set[str] = set()
    total_added = 0
    total_deleted = 0
    out_of_scope_count = 0
    static_check_failed_count = 0
    acceptance_failed_count = 0
    acceptance_needs_verify_count = 0
    seen_flags: list[str] = []

    def _add_flag(flag: Any) -> None:
        if isinstance(flag, str) and flag and flag not in seen_flags:
            seen_flags.append(flag)

    for job in job_list:
        status = str(job.get("status") or "")
        if status in counts:
            counts[status] += 1
        non_cache, cache_read = _job_tokens(job)
        non_cache_tokens += non_cache
        cache_read_tokens += cache_read
        if job.get("mode") != "ro":
            for raw_file in job.get("changed_files") or []:
                if isinstance(raw_file, str) and raw_file.strip():
                    norm = raw_file.strip().replace("\\", "/")
                    changed_files.add(norm.casefold() if os.name == "nt" else norm)
            fp = job.get("change_fingerprint")
            if isinstance(fp, dict):
                total_added += _safe_int(fp.get("total_added"))
                total_deleted += _safe_int(fp.get("total_deleted"))
                for flag in fp.get("flags") or []:
                    _add_flag(flag)
            oos_files = job.get("out_of_scope_files")
            fp_flags = fp.get("flags") if isinstance(fp, dict) else None
            has_oos = (
                bool(isinstance(oos_files, list) and any(oos_files))
                or job.get("error_code") == "OUT_OF_SCOPE_EDIT"
                or (isinstance(fp_flags, list) and "OUT_OF_SCOPE_EDIT" in fp_flags)
            )
            if has_oos:
                out_of_scope_count += 1
                _add_flag("OUT_OF_SCOPE_EDIT")
            static_check = job.get("static_check")
            if isinstance(static_check, dict) and static_check.get("passed") is False:
                static_check_failed_count += 1
                _add_flag("STATIC_CHECK_FAILED")
            acceptance_report = job.get("acceptance_report")
            if isinstance(acceptance_report, dict):
                verdict = acceptance_report.get("verdict")
                if verdict == "fail":
                    acceptance_failed_count += 1
                    _add_flag(ACCEPTANCE_FAILED_FLAG)
                elif verdict == "needs_verify":
                    acceptance_needs_verify_count += 1

    priority_flags = (
        ACCEPTANCE_FAILED_FLAG,
        "OUT_OF_SCOPE_EDIT",
        "STATIC_CHECK_FAILED",
        "TESTS_MODIFIED",
        "LARGE_DELETION",
    )
    risk_flags = [flag for flag in priority_flags if flag in seen_flags]
    risk_flags.extend(flag for flag in seen_flags if flag not in risk_flags)

    total = len(job_list)
    has_active = counts["running"] > 0 or counts["queued"] > 0
    can_apply = bool(
        not has_active and any(_is_apply_candidate(job) for job in job_list)
    )
    can_undo = any(
        job.get("mode") == "rw" and job.get("status") == "applied"
        for job in job_list
    )
    can_discard = any(
        str(job.get("status") or "") in (_DISCARDABLE_STATUSES | _ACTIVE_STATUSES)
        for job in job_list
    )
    summary: dict[str, Any] = {
        "swarm_id": swarm_record.get("swarm_id") if isinstance(swarm_record, dict) else None,
        "status": _aggregate_status(counts, total),
        "total_jobs": total,
        **counts,
        "counts": dict(counts),
        "non_cache_tokens": non_cache_tokens,
        "cache_read_tokens": cache_read_tokens,
        "changed_files_count": len(changed_files),
        "total_added": total_added,
        "total_deleted": total_deleted,
        "out_of_scope_count": out_of_scope_count,
        "static_check_failed_count": static_check_failed_count,
        "acceptance_failed_count": acceptance_failed_count,
        "acceptance_needs_verify_count": acceptance_needs_verify_count,
        "risk_flags": risk_flags,
        "can_stop": has_active,
        "can_apply": can_apply,
        "can_undo": can_undo,
        "can_discard": can_discard,
    }
    return summary


def _truncate_text(text: str, max_chars: int) -> str:
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    if max_chars <= 3:
        return text[:max_chars]
    return text[: max_chars - 3].rstrip() + "..."


def format_swarm_brief(
    swarm_id: str,
    jobs: list[dict],
    max_total_chars: int = 6000,
) -> str:
    """Format a compact swarm brief with an adaptive per-job summary budget."""
    job_list = [j for j in (jobs or []) if isinstance(j, dict)]
    summary = compute_swarm_summary({"swarm_id": swarm_id}, job_list)
    budget = max(400, min(1600, int(max_total_chars) // max(1, len(job_list))))
    counts_line = " ".join(f"{status}={summary[status]}" for status in SWARM_STATUSES)
    lines = [
        f"Swarm {swarm_id} | status={summary['status']} | total={summary['total_jobs']} | {counts_line}",
        (
            f"tokens: non_cache={summary['non_cache_tokens']} cache_read={summary['cache_read_tokens']} "
            f"| changed_files={summary['changed_files_count']} "
            f"| actions: stop={int(summary['can_stop'])} apply={int(summary['can_apply'])} "
            f"undo={int(summary['can_undo'])} discard={int(summary['can_discard'])}"
        ),
    ]
    for job in job_list:
        job_id = str(job.get("job_id") or "?")
        status = str(job.get("status") or "?")
        mode = str(job.get("mode") or "?")
        raw_summary = str(job.get("summary") or "").strip()
        body = _truncate_text(raw_summary, budget) if raw_summary else "(no summary)"
        line = f"- {job_id} [{status}/{mode}] {body}"
        changed = [str(f) for f in (job.get("changed_files") or []) if isinstance(f, str)]
        if changed:
            shown = ", ".join(changed[:8])
            if len(changed) > 8:
                shown += f", +{len(changed) - 8} more"
            line += f" | files: {shown}"
        error = job.get("error")
        if isinstance(error, dict) and error:
            err_code = str(error.get("code") or "ERROR")
            err_msg = str(error.get("message") or "")
            line += f" | error: {err_code}" + (f": {_truncate_text(err_msg, 160)}" if err_msg else "")
        lines.append(line)
        fp = job.get("change_fingerprint")
        if isinstance(fp, dict):
            fp_line = format_change_fingerprint_compact(fp)
            if fp_line:
                lines.append(f"  {fp_line}")
        static_check = job.get("static_check")
        if isinstance(static_check, dict) and static_check.get("passed") is False:
            sc_line = format_static_check_compact(static_check)
            if sc_line:
                lines.append(f"  {sc_line}")
        acceptance_line = format_acceptance_compact(job.get("acceptance_report"))
        if acceptance_line:
            lines.append(f"  {acceptance_line}")
        impact_line = format_impact_compact(job.get("impact_map"))
        if impact_line:
            lines.append(f"  {impact_line}")
    text = "\n".join(lines)
    if max_total_chars <= 0:
        return ""
    if len(text) > max_total_chars:
        text = _truncate_text(text, int(max_total_chars))
    return text


# ---------------------------------------------------------------------------
# Zero-Token Batch Control
# ---------------------------------------------------------------------------


def _load_swarm_jobs(record: dict, data_dir: Path, jobs_module: Any) -> list[dict]:
    items: list[dict] = []
    seen: set[str] = set()
    for raw_id in record.get("job_ids") or []:
        if not isinstance(raw_id, str) or raw_id in seen:
            continue
        seen.add(raw_id)
        try:
            job = jobs_module.load_job(raw_id, data_dir)
        except TurnoutError:
            continue
        if isinstance(job, dict):
            items.append(job)
    return items


def _stop_queued_job(job_id: str, data_dir: Path, jobs_module: Any) -> bool:
    validate_job_id(job_id)
    lock_path = data_dir / "locks" / f"job_{job_id}.lock"
    with interprocess_file_lock(lock_path, timeout_sec=10.0) as acquired:
        if not acquired:
            raise TurnoutError("LOCK_TIMEOUT", f"获取任务锁超时：{job_id}")
        latest = jobs_module.load_job(job_id, data_dir)
        if latest.get("status") != "queued":
            return False
        latest["status"] = "stopped"
        latest["finished_at"] = time.time()
        latest["error"] = None
        latest["termination_reason"] = "stop_requested"
        jobs_module.save_job(latest, data_dir)
        return True


def stop_swarm(swarm_id: str, data_dir: Path | None = None) -> dict:
    """Stop all running and queued jobs in a swarm."""
    from server import jobs as jobs_module

    ddir = _resolve_data_dir(data_dir)
    record = load_swarm(swarm_id, ddir)
    stopped: list[str] = []
    skipped: list[str] = []
    errors: list[dict[str, Any]] = []
    for job in _load_swarm_jobs(record, ddir, jobs_module):
        job_id = str(job.get("job_id") or "")
        if not job_id:
            continue
        status = job.get("status")
        if status == "running":
            try:
                jobs_module.stop_job(job_id, ddir)
                stopped.append(job_id)
            except TurnoutError as exc:
                try:
                    latest = jobs_module.load_job(job_id, ddir)
                    latest_status = latest.get("status")
                except TurnoutError:
                    latest_status = None
                if latest_status not in _ACTIVE_STATUSES:
                    skipped.append(job_id)
                else:
                    errors.append({"job_id": job_id, "error": exc.to_dict()})
            except Exception as exc:  # pragma: no cover - defensive process boundary
                errors.append({"job_id": job_id, "error": {"message": str(exc)}})
        elif status == "queued":
            try:
                if _stop_queued_job(job_id, ddir, jobs_module):
                    stopped.append(job_id)
                else:
                    skipped.append(job_id)
            except TurnoutError as exc:
                errors.append({"job_id": job_id, "error": exc.to_dict()})
        else:
            skipped.append(job_id)
    return {
        "swarm_id": swarm_id,
        "stopped_job_ids": stopped,
        "skipped_job_ids": skipped,
        "errors": errors,
    }


def _find_apply_conflicts(jobs_to_apply: list[dict], record: dict) -> list[str]:
    per_job: list[tuple[str, list[str]]] = []
    for job in jobs_to_apply:
        repo_root = job.get("repo_root") or (record.get("repo_root") if isinstance(record, dict) else None)
        files = normalize_target_files(job.get("changed_files") or [], repo_root=repo_root)
        per_job.append((str(job.get("job_id") or ""), files))
    conflicts: set[str] = set()
    for i in range(len(per_job)):
        for j in range(i + 1, len(per_job)):
            conflicts.update(paths_overlap(per_job[i][1], per_job[j][1]))
    return sorted(conflicts)


def apply_swarm(
    swarm_id: str,
    force: bool = False,
    data_dir: Path | None = None,
) -> dict:
    """Apply applicable completed rw jobs in a swarm sequentially with rollback on failure."""
    from server import jobs as jobs_module

    ddir = _resolve_data_dir(data_dir)
    record = load_swarm(swarm_id, ddir)
    swarm_jobs = _load_swarm_jobs(record, ddir, jobs_module)
    if any(job.get("status") in _ACTIVE_STATUSES for job in swarm_jobs):
        raise TurnoutError(
            "INVALID_STATE",
            "Swarm 内仍有运行中或排队中的任务，无法合入。",
            {"swarm_id": swarm_id},
        )

    candidates = [job for job in swarm_jobs if _is_apply_candidate(job)]
    if not candidates:
        raise TurnoutError(
            "INVALID_STATE",
            "Swarm 内没有可合入的已完成写任务。",
            {"swarm_id": swarm_id},
        )

    conflicts = _find_apply_conflicts(candidates, record)
    if conflicts and not force:
        raise TurnoutError(
            "SWARM_APPLY_CONFLICT",
            f"Swarm 内多个任务的改动文件重叠: {', '.join(conflicts)}",
            {"conflicts": conflicts},
        )

    applied_ids = list(record.get("applied_job_ids") or [])
    newly_applied: list[str] = []
    results: list[dict[str, Any]] = []

    def _persist_applied() -> None:
        record["applied_job_ids"] = list(applied_ids)
        save_swarm(record, ddir)

    for job in candidates:
        job_id = str(job.get("job_id") or "")
        if not job_id:
            continue
        try:
            result = jobs_module.apply_job(job_id, force=force, data_dir=ddir)
        except Exception as exc:
            rolled_back: list[str] = []
            rollback_failed: list[str] = []
            rollback_errors: list[dict[str, Any]] = []
            for applied_id in reversed(newly_applied):
                try:
                    jobs_module.undo_job(applied_id, force=True, data_dir=ddir)
                except Exception as undo_exc:
                    rollback_failed.append(applied_id)
                    rollback_errors.append(
                        {
                            "job_id": applied_id,
                            "error": (
                                undo_exc.to_dict()
                                if isinstance(undo_exc, TurnoutError)
                                else {"message": str(undo_exc)}
                            ),
                        }
                    )
                else:
                    rolled_back.append(applied_id)
                    if applied_id in applied_ids:
                        applied_ids.remove(applied_id)
            if rolled_back:
                try:
                    _persist_applied()
                except TurnoutError as persist_exc:
                    rollback_errors.append(
                        {"job_id": "", "error": persist_exc.to_dict()}
                    )
            rollback_info: dict[str, Any] = {
                "swarm_id": swarm_id,
                "failed_job_id": job_id,
                "applied_before_failure": list(newly_applied),
                "rolled_back_job_ids": rolled_back,
                "rollback_failed_job_ids": rollback_failed,
                "rollback_errors": rollback_errors,
            }
            if isinstance(exc, TurnoutError):
                oos = exc.details.get("out_of_scope_files")
                if isinstance(oos, list):
                    rollback_info.setdefault("out_of_scope_files", list(oos))
                if exc.code == "STATIC_CHECK_FAILED":
                    if "issues" in exc.details:
                        rollback_info["issues"] = exc.details.get("issues")
                    if "static_check" in exc.details:
                        rollback_info["static_check"] = exc.details.get("static_check")
                exc.details.update(rollback_info)
            else:
                setattr(exc, "rollback_info", rollback_info)
            raise

        results.append(result)
        newly_applied.append(job_id)
        if job_id not in applied_ids:
            applied_ids.append(job_id)
        _persist_applied()

    record["applied_job_ids"] = list(applied_ids)
    refreshed_jobs = _load_swarm_jobs(record, ddir, jobs_module)
    return {
        "swarm_id": swarm_id,
        "status": "applied",
        "applied_job_ids": newly_applied,
        "results": results,
        "summary": compute_swarm_summary(record, refreshed_jobs),
    }


def undo_swarm(
    swarm_id: str,
    force: bool = False,
    data_dir: Path | None = None,
) -> dict:
    """Undo a swarm's applied jobs in reverse order and update the swarm record."""
    from server import jobs as jobs_module

    ddir = _resolve_data_dir(data_dir)
    record = load_swarm(swarm_id, ddir)
    swarm_jobs = _load_swarm_jobs(record, ddir, jobs_module)
    jobs_by_id = {str(job.get("job_id")): job for job in swarm_jobs if job.get("job_id")}

    ordered_ids: list[str] = []
    for raw_id in record.get("applied_job_ids") or []:
        if isinstance(raw_id, str) and raw_id not in ordered_ids:
            job = jobs_by_id.get(raw_id)
            if job and job.get("mode") == "rw":
                ordered_ids.append(raw_id)
    for job in swarm_jobs:
        jid = str(job.get("job_id") or "")
        if (
            jid
            and job.get("mode") == "rw"
            and job.get("status") == "applied"
            and jid not in ordered_ids
        ):
            ordered_ids.append(jid)

    undo_ids = [
        jid
        for jid in reversed(ordered_ids)
        if jobs_by_id.get(jid, {}).get("status") == "applied"
    ]
    if not undo_ids:
        raise TurnoutError(
            "INVALID_STATE",
            "Swarm 内没有已合入的任务，无法撤回。",
            {"swarm_id": swarm_id},
        )

    remaining_ids = list(ordered_ids)
    undone_ids: list[str] = []
    results: list[dict[str, Any]] = []
    for job_id in undo_ids:
        try:
            result = jobs_module.undo_job(job_id, force=force, data_dir=ddir)
        except Exception as exc:
            if isinstance(exc, TurnoutError):
                exc.details.setdefault("swarm_id", swarm_id)
                exc.details.setdefault("undone_job_ids", list(undone_ids))
                exc.details.setdefault("remaining_applied_job_ids", list(remaining_ids))
            raise
        results.append(result)
        undone_ids.append(job_id)
        if job_id in remaining_ids:
            remaining_ids.remove(job_id)
        record["applied_job_ids"] = list(remaining_ids)
        save_swarm(record, ddir)

    record["applied_job_ids"] = list(remaining_ids)
    save_swarm(record, ddir)
    refreshed_jobs = _load_swarm_jobs(record, ddir, jobs_module)
    return {
        "swarm_id": swarm_id,
        "status": "reverted",
        "undone_job_ids": undone_ids,
        "results": results,
        "summary": compute_swarm_summary(record, refreshed_jobs),
    }


def discard_swarm(swarm_id: str, data_dir: Path | None = None) -> dict:
    """Stop active jobs then discard all discardable jobs in a swarm."""
    from server import jobs as jobs_module

    ddir = _resolve_data_dir(data_dir)
    stop_result = stop_swarm(swarm_id, ddir)
    record = load_swarm(swarm_id, ddir)
    swarm_jobs = _load_swarm_jobs(record, ddir, jobs_module)

    discarded_ids: list[str] = []
    skipped_ids: list[str] = []
    errors: list[dict[str, Any]] = []
    for job in swarm_jobs:
        job_id = str(job.get("job_id") or "")
        if not job_id:
            continue
        status = job.get("status")
        if status == "discarded":
            skipped_ids.append(job_id)
            continue
        if status not in _DISCARDABLE_STATUSES:
            skipped_ids.append(job_id)
            continue
        try:
            jobs_module.discard_job(job_id, ddir)
        except TurnoutError as exc:
            errors.append({"job_id": job_id, "error": exc.to_dict()})
        except Exception as exc:  # pragma: no cover - defensive process boundary
            errors.append({"job_id": job_id, "error": {"message": str(exc)}})
        else:
            discarded_ids.append(job_id)

    return {
        "swarm_id": swarm_id,
        "status": "discarded",
        "stopped_job_ids": stop_result.get("stopped_job_ids", []),
        "discarded_job_ids": discarded_ids,
        "skipped_job_ids": skipped_ids,
        "errors": errors,
    }
