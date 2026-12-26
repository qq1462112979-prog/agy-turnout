"""Post-launch job lifecycle actions: status, stop, diff, apply, undo, discard, cleanup."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from server.config import (
    TurnoutError,
    atomic_write_json,
    get_data_dir,
    load_config,
    snapshots_dir,
    validate_job_id,
)
from server.file_lock import (
    interprocess_file_lock,
    read_json_with_retry,
    repo_lock_path,
    require_file_lock,
)
from server.worktree import prune_worktrees

_APPLIED_DIFF_FILENAME = "applied_diff.json"
_BG_CLEANUP_LOCK = threading.Lock()
_BG_CLEANUP_LAST_MONO: dict[str, float] = {}
_BG_CLEANUP_MIN_INTERVAL_SEC = 1800.0


def _applied_diff_path(job_id: str, data_dir: Path | None = None) -> Path:
    return snapshots_dir(data_dir) / validate_job_id(job_id) / _APPLIED_DIFF_FILENAME


def _cache_applied_diff(
    job_id: str,
    wt_path: Path,
    base_commit: str | None,
    max_bytes: int,
    data_dir: Path | None = None,
) -> Path | None:
    """Best-effort persist a bounded diff beside the undo snapshot so diff_job survives worktree cleanup."""
    import server.jobs as _jobs

    try:
        if not wt_path.exists():
            return None
        diff_kwargs: dict[str, Any] = {"max_bytes": max(1024, int(max_bytes))}
        if _jobs._accepts_keyword_callable(_jobs.generate_diff, "base_commit"):
            diff_kwargs["base_commit"] = base_commit
        diff_data = _jobs.generate_diff(wt_path, **diff_kwargs)
        if not isinstance(diff_data, dict):
            return None
        target = _applied_diff_path(job_id, data_dir)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = dict(diff_data)
        payload["cached_at"] = _jobs.time.time()
        atomic_write_json(target, payload)
        return target
    except Exception:
        return None


def _load_cached_applied_diff(
    job_id: str,
    data_dir: Path | None = None,
) -> dict[str, Any] | None:
    try:
        target = _applied_diff_path(job_id, data_dir)
    except TurnoutError:
        return None
    if not target.is_file():
        return None
    try:
        raw = read_json_with_retry(target)
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    if not isinstance(raw, dict) or "diff" not in raw:
        return None
    result = dict(raw)
    result["from_snapshot_cache"] = True
    return result


def schedule_background_cleanup(
    data_dir: Path | None = None,
    *,
    min_interval_sec: float = _BG_CLEANUP_MIN_INTERVAL_SEC,
) -> bool:
    """Throttled non-blocking cleanup trigger for long-lived MCP processes."""
    ddir = Path(data_dir) if data_dir is not None else get_data_dir()
    key = str(ddir)
    now_mono = time.monotonic()
    with _BG_CLEANUP_LOCK:
        last = _BG_CLEANUP_LAST_MONO.get(key)
        if last is not None and (now_mono - last) < max(0.0, float(min_interval_sec)):
            return False
        _BG_CLEANUP_LAST_MONO[key] = now_mono

    def _run() -> None:
        try:
            cleanup_expired(ddir)
        except Exception:
            pass

    threading.Thread(
        target=_run,
        name="turnout-bg-cleanup",
        daemon=True,
    ).start()
    return True


def get_job_status(
    job_id: str,
    tail_chars: int = 1500,
    data_dir: Path | None = None,
    include_details: bool = False,
) -> dict[str, Any]:
    import server.jobs as _jobs

    safe_tail = max(100, min(int(tail_chars), 12000 if include_details else 8000))
    job = _jobs.load_job(job_id, data_dir)
    return _jobs._format_job_result(job, tail_chars=safe_tail, data_dir=data_dir, include_details=include_details)


def stop_job(job_id: str, data_dir: Path | None = None) -> dict[str, Any]:
    import server.jobs as _jobs

    ddir = data_dir or get_data_dir()
    job = _jobs.load_job(job_id, ddir)
    if job["status"] != "running":
        raise TurnoutError("INVALID_STATE", f"任务当前状态为 {job['status']}，无法停止。")
    with _jobs._LOCK:
        proc = _jobs._ACTIVE_PROCS.get(job_id)
        mon = _jobs._MONITOR_THREADS.get(job_id)
        if proc is not None:
            _jobs._STOP_REQUESTED.add(job_id)
    if proc is not None:
        _jobs.terminate_process_tree(proc)
        if mon is not None:
            mon.join(timeout=5.0)
        return _jobs.get_job_status(job_id, data_dir=ddir)

    child_pid = job.get("pid")
    monitor_pid = job.get("monitor_pid")
    mon_alive = (
        isinstance(monitor_pid, int)
        and not isinstance(monitor_pid, bool)
        and monitor_pid > 0
        and _jobs._is_pid_alive(monitor_pid)
    )

    if mon_alive:
        # Persist stop_requested before signaling the child so the live monitor can never
        # race ahead and finalize the job as completed/failed after the child exits.
        with interprocess_file_lock(_jobs._job_lock_path(job_id, ddir), timeout_sec=10.0) as acquired:
            if not acquired:
                raise TurnoutError("LOCK_TIMEOUT", f"获取任务锁超时：{job_id}")
            latest = _jobs.load_job(job_id, ddir)
            if latest.get("status") != "running":
                raise TurnoutError("INVALID_STATE", f"任务当前状态为 {latest.get('status')}，无法停止。")
            latest["stop_requested"] = True
            _jobs.save_job(latest, ddir)
        _jobs._terminate_external_process(child_pid)
    else:
        # Best-effort external process-tree kill when invoked from turnoutctl CLI.
        _jobs._terminate_external_process(child_pid)
        with interprocess_file_lock(_jobs._job_lock_path(job_id, ddir), timeout_sec=10.0) as acquired:
            if not acquired:
                raise TurnoutError("LOCK_TIMEOUT", f"获取任务锁超时：{job_id}")
            latest = _jobs.load_job(job_id, ddir)
            if latest.get("status") != "running":
                raise TurnoutError("INVALID_STATE", f"任务当前状态为 {latest.get('status')}，无法停止。")
            finished = _jobs.time.time()
            created = float(latest.get("created_at") or finished)
            latest["status"] = "stopped"
            latest["finished_at"] = finished
            latest["duration_ms"] = max(0, int((finished - created) * 1000))
            latest["error"] = None
            latest["termination_reason"] = "stop_requested"
            _jobs._backfill_job_from_log_and_worktree(latest, parse_usage=True, refresh_changes=True)
            _jobs.save_job(latest, ddir)

    if mon_alive and monitor_pid != os.getpid():
        deadline = _jobs.time.monotonic() + 3.0
        while _jobs.time.monotonic() < deadline:
            try:
                cur = _jobs.load_job(job_id, ddir)
            except TurnoutError:
                break
            if cur.get("status") != "running":
                break
            if not _jobs._is_pid_alive(monitor_pid):
                break
            _jobs.time.sleep(0.05)
        try:
            cur = _jobs.load_job(job_id, ddir)
        except TurnoutError:
            cur = {}
        if cur.get("status") == "running" and not _jobs._is_pid_alive(monitor_pid):
            with interprocess_file_lock(_jobs._job_lock_path(job_id, ddir), timeout_sec=10.0) as acquired:
                if acquired:
                    latest = _jobs.load_job(job_id, ddir)
                    if latest.get("status") == "running":
                        finished = _jobs.time.time()
                        created = float(latest.get("created_at") or finished)
                        latest["status"] = "stopped"
                        latest["finished_at"] = finished
                        latest["duration_ms"] = max(0, int((finished - created) * 1000))
                        latest["error"] = None
                        latest["termination_reason"] = "stop_requested"
                        _jobs._backfill_job_from_log_and_worktree(latest, parse_usage=True, refresh_changes=True)
                        _jobs.save_job(latest, ddir)
    return _jobs.get_job_status(job_id, data_dir=ddir)


def diff_job(job_id: str, data_dir: Path | None = None) -> dict[str, Any]:
    import server.jobs as _jobs

    cfg, _, _ = load_config(data_dir)
    job = _jobs.load_job(job_id, data_dir)
    wt = job.get("worktree_path")
    if wt and Path(str(wt)).exists():
        max_bytes = int(cfg.get("limits", {}).get("max_diff_ui_bytes", 262144))
        diff_kwargs: dict[str, Any] = {"max_bytes": max_bytes}
        if _jobs._accepts_keyword_callable(_jobs.generate_diff, "base_commit"):
            diff_kwargs["base_commit"] = job.get("base_commit")
        return _jobs.generate_diff(Path(wt), **diff_kwargs)
    cached = _load_cached_applied_diff(job_id, data_dir)
    if cached is not None:
        return cached
    raise TurnoutError("INVALID_STATE", f"任务 {job_id} 没有关联的 Git Worktree。")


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
    import server.jobs as _jobs

    ddir = data_dir or get_data_dir()
    cfg, _, _ = load_config(ddir)
    job = _jobs.load_job(job_id, ddir)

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
        if force and _jobs._is_orphan_recoverable(candidate):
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
    orphan_recover = bool(force and _jobs._is_orphan_recoverable(job))
    out_of_scope_override = False
    out_of_scope_files: list[str] = []
    with require_file_lock(
        repo_lock_path(ddir, repo_root),
        timeout_sec=30.0,
    ):
        with interprocess_file_lock(_jobs._job_lock_path(job_id, ddir), timeout_sec=10.0) as acquired:
            if not acquired:
                raise TurnoutError("LOCK_TIMEOUT", f"获取任务锁超时：{job_id}")
            job = _jobs.load_job(job_id, ddir)
            _validate_apply_state(job)
            orphan_recover = bool(force and _jobs._is_orphan_recoverable(job))
            if not job.get("worktree_path") or not job.get("repo_root"):
                raise TurnoutError("INVALID_STATE", f"任务 {job_id} 状态为 {job['status']}，不允许合入。")
            wt_path_apply = Path(str(job["worktree_path"]))
            if not wt_path_apply.exists():
                raise TurnoutError("INVALID_STATE", f"任务 {job_id} 关联的隔离工作树已不存在，无法重新应用。")
            apply_changed_kwargs: dict[str, Any] = {}
            if _jobs._accepts_keyword_callable(_jobs.get_changed_files, "base_commit"):
                apply_changed_kwargs["base_commit"] = job.get("base_commit")
            # Fail closed: a TurnoutError from get_changed_files must abort apply,
            # never bypass the out-of-scope whitelist gate.
            pending_changes = _jobs.get_changed_files(wt_path_apply, **apply_changed_kwargs)
            if pending_changes is not None:
                _jobs._apply_change_fingerprint(job, pending_changes)
                out_of_scope_files = _jobs._check_out_of_scope_gate(job, pending_changes)
                if out_of_scope_files:
                    if not force:
                        _jobs.save_job(job, ddir)
                        raise TurnoutError(
                            "OUT_OF_SCOPE_EDIT",
                            f"任务 {job_id} 的待合入改动超出申报 files 范围：{', '.join(out_of_scope_files)}；已中止合入（如确认覆盖请传 force=true）。",
                            {
                                "job_id": job_id,
                                "out_of_scope_files": list(out_of_scope_files),
                            },
                        )
                    out_of_scope_override = True
            res = _jobs.apply_worktree_changes(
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
            max_diff_bytes = int(cfg.get("limits", {}).get("max_diff_ui_bytes", 262144))
            _cache_applied_diff(
                job_id,
                wt_path_apply,
                job.get("base_commit"),
                max_diff_bytes,
                ddir,
            )
            job["status"] = "applied"
            job["applied_at"] = _jobs.time.time()
            job["snapshot_path"] = res.get("snapshot_path")
            job["error"] = None
            job["has_recoverable_changes"] = False
            if out_of_scope_override:
                job["out_of_scope_override"] = True
            else:
                job.pop("out_of_scope_override", None)
            _jobs.save_job(job, ddir)
    schedule_background_cleanup(ddir)
    result: dict[str, Any] = {"job_id": job_id, "status": "applied", **res}
    if out_of_scope_override:
        result["out_of_scope_override"] = True
        result["out_of_scope_files"] = list(out_of_scope_files)
    if orphan_recover:
        result["recovered_from_orphan"] = True
        result["message"] = "ORPHANED_JOB 失联任务已成功恢复并合入改动。"
    return result


def undo_job(job_id: str, force: bool = False, data_dir: Path | None = None) -> dict[str, Any]:
    import server.jobs as _jobs

    ddir = data_dir or get_data_dir()
    job = _jobs.load_job(job_id, ddir)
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
        with interprocess_file_lock(_jobs._job_lock_path(job_id, ddir), timeout_sec=10.0) as acquired:
            if not acquired:
                raise TurnoutError("LOCK_TIMEOUT", f"获取任务锁超时：{job_id}")
            cur = _jobs.load_job(job_id, ddir)
            if cur["status"] != "applied":
                raise TurnoutError("INVALID_STATE", f"任务 {job_id} 状态为 {cur['status']}，无法撤回。")
            res = _jobs.undo_snapshot(job_id, force=force, data_dir=ddir)
            cur["status"] = "reverted"
            cur["reverted_at"] = _jobs.time.time()
            cur.pop("out_of_scope_override", None)
            _jobs.save_job(cur, ddir)
            return {"job_id": job_id, "status": "reverted", **res}

    if repo_root is not None:
        with require_file_lock(
            repo_lock_path(ddir, repo_root),
            timeout_sec=30.0,
        ):
            return _do_undo()
    return _do_undo()


def discard_job(job_id: str, data_dir: Path | None = None) -> dict[str, Any]:
    import server.jobs as _jobs

    ddir = data_dir or get_data_dir()
    job = _jobs.load_job(job_id, ddir)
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
        with interprocess_file_lock(_jobs._job_lock_path(job_id, ddir), timeout_sec=10.0) as acquired:
            if not acquired:
                raise TurnoutError("LOCK_TIMEOUT", f"获取任务锁超时：{job_id}")
            cur = _jobs.load_job(job_id, ddir)
            if cur["status"] == "running":
                raise TurnoutError("INVALID_STATE", "运行中的任务请先执行 stop。")
            if cur["status"] == "applied":
                raise TurnoutError("INVALID_STATE", "已合入的任务请先执行 undo 撤回后再丢弃。")
            if _jobs._usage_is_empty_or_zero(cur.get("usage")) and cur.get("log_path"):
                try:
                    log_file = Path(str(cur["log_path"]))
                except (TypeError, ValueError):
                    log_file = None
                if log_file is not None and log_file.exists():
                    _jobs._backfill_job_from_log_and_worktree(cur, parse_usage=True, refresh_changes=False)
            wt_now = cur.get("worktree_path")
            rr_now = cur.get("repo_root")
            if wt_now and not cur.get("worktree_handed_off_to"):
                _jobs.remove_worktree(
                    Path(rr_now) if rr_now else Path(wt_now).parent,
                    Path(wt_now),
                    data_dir=ddir,
                )
            cur["status"] = "discarded"
            cur["worktree_path"] = None
            _jobs.save_job(cur, ddir)
            return {"job_id": job_id, "status": "discarded"}

    if lock_repo is not None:
        with require_file_lock(
            repo_lock_path(ddir, lock_repo),
            timeout_sec=30.0,
        ):
            result = _do_discard()
    else:
        result = _do_discard()
    return result


def cleanup_expired(data_dir: Path | None = None) -> dict[str, int]:
    """Remove expired logs, snapshots, and stale worktrees safely without deleting active worktrees."""
    import server.jobs as _jobs

    cfg, _, _ = load_config(data_dir)
    limits = cfg.get("limits", {})
    log_days = int(limits.get("log_retention_days", 7))
    snap_days = int(limits.get("snapshot_retention_days", 14))
    now = _jobs.time.time()
    removed_logs = 0
    removed_snaps = 0
    removed_ro_worktrees = 0
    removed_applied_worktrees = 0
    pruned_repos: set[Path] = set()
    all_jobs = _jobs.list_jobs(limit=500, data_dir=data_dir)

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
        if (now - ts_val) <= _jobs.RO_WORKTREE_TTL_SEC:
            continue
        try:
            job = _jobs.load_job(str(item["job_id"]), data_dir)
        except TurnoutError:
            continue
        if job.get("worktree_handed_off_to") or not job.get("worktree_path"):
            continue
        wt_now = Path(str(job["worktree_path"]))
        rr_now = job.get("repo_root")
        try:
            _jobs.remove_worktree(
                Path(str(rr_now)) if rr_now else wt_now.parent,
                wt_now,
                data_dir=data_dir,
            )
        except (OSError, TurnoutError):
            continue
        job["worktree_path"] = None
        _jobs.save_job(job, data_dir)
        removed_ro_worktrees += 1
        if rr_now:
            pruned_repos.add(Path(str(rr_now)))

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

    max_diff_bytes = int(limits.get("max_diff_ui_bytes", 262144))
    applied_wt_ttl = float(getattr(_jobs, "APPLIED_WORKTREE_TTL_SEC", 3600.0))
    for item in all_jobs:
        if item.get("status") != "applied":
            continue
        if not item.get("worktree_path") or item.get("worktree_handed_off_to"):
            continue
        ts_applied = float(
            item.get("applied_at") or item.get("finished_at") or item.get("created_at") or now
        )
        age_sec = now - ts_applied
        snap_exists = False
        snap_path_raw = item.get("snapshot_path")
        if isinstance(snap_path_raw, str) and snap_path_raw.strip():
            snap_exists = Path(snap_path_raw).is_file()
        elif "snapshot_path" not in item:
            try:
                valid_jid = validate_job_id(str(item.get("job_id") or ""))
                snap_exists = (sroot / valid_jid / "manifest.json").is_file()
            except TurnoutError:
                snap_exists = False
        snap_missing = not snap_exists
        if not (age_sec > applied_wt_ttl or snap_missing):
            continue
        try:
            job = _jobs.load_job(str(item["job_id"]), data_dir)
        except TurnoutError:
            continue
        if job.get("status") != "applied":
            continue
        if job.get("worktree_handed_off_to") or not job.get("worktree_path"):
            continue
        wt_now = Path(str(job["worktree_path"]))
        rr_now = job.get("repo_root")
        if snap_exists:
            try:
                cached_target = _applied_diff_path(str(job["job_id"]), data_dir)
                if not cached_target.is_file():
                    _cache_applied_diff(
                        str(job["job_id"]),
                        wt_now,
                        job.get("base_commit"),
                        max_diff_bytes,
                        data_dir,
                    )
            except TurnoutError:
                pass
        try:
            _jobs.remove_worktree(
                Path(str(rr_now)) if rr_now else wt_now.parent,
                wt_now,
                data_dir=data_dir,
            )
        except (OSError, TurnoutError):
            continue
        job["worktree_path"] = None
        _jobs.save_job(job, data_dir)
        removed_applied_worktrees += 1
        if rr_now:
            pruned_repos.add(Path(str(rr_now)))

    for repo in pruned_repos:
        prune_worktrees(repo)

    return {
        "removed_logs": removed_logs,
        "removed_snapshots": removed_snaps,
        "removed_ro_worktrees": removed_ro_worktrees,
        "removed_applied_worktrees": removed_applied_worktrees,
    }
