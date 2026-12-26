"""Job execution facade: shared runtime state, launch orchestration, and backward-compatible re-exports."""

from __future__ import annotations

import inspect
import json
import os
import re
import subprocess
import threading
import time
from collections import OrderedDict
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path
from typing import Any

from server.acceptance import (
    check_out_of_scope,
    normalize_file_allowlist,
    run_verify_command,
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
from server.backend_health import get_degraded_backends
from server.config import (
    DEFAULT_HEADLESS_PREAMBLE,
    DEFAULT_MAX_CONCURRENT_JOBS,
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
from server.job_actions import (
    _cache_applied_diff,
    _is_orphan_recoverable,
    apply_job,
    cleanup_expired,
    diff_job,
    discard_job,
    get_job_status,
    schedule_background_cleanup,
    stop_job,
    undo_job,
)
from server.job_monitor import (
    _AWAIT_WATCHDOG_BUFFER_SEC,
    _DEFAULT_ORPHAN_GRACE_SEC,
    _MAX_AWAIT_TIMEOUT_SEC,
    _reattach_single_job,
    _resolve_await_timeout,
    _start_monitor_thread,
    _try_reconcile_orphaned_job,
    await_jobs,
    reattach_live_jobs,
)
from server.job_process import (
    _cleanup_plan_files,
    _close_process_handle,
    _is_pid_alive,
    _open_process_handle,
    _poll_process_handle,
    _terminate_external_process,
    terminate_process_tree,
)
from server.job_store import (
    MAX_TAIL_CHUNK_BYTES,
    MAX_TAIL_EVENTS_BUDGET_CHARS,
    MAX_TAIL_EVENTS_CHARS,
    RO_WORKTREE_TTL_SEC,
    TERMINAL_STATUSES,
    _LIMIT_ERROR_PATTERNS,
    _LOG_EVENTS_CACHE_LOCK,
    _LOG_EVENTS_CACHE_MAX,
    _LOG_EVENTS_LIMIT,
    _LOG_EVENTS_READ_MAX_BYTES,
    _accepts_keyword_callable,
    _apply_change_fingerprint,
    _attach_usage_tps,
    _backfill_job_from_log_and_worktree,
    _bound_tail_events,
    _check_out_of_scope_gate,
    _declared_scope_files,
    _effective_worktree_base,
    _find_latest_job_by_session,
    _find_running_job_using_worktree,
    _format_job_result,
    _git_state_fingerprint,
    _invalidate_log_events_cache,
    _job_can_undo,
    _job_has_undo_snapshot,
    _job_lock_path,
    _job_path,
    _load_raw_jobs,
    _log_path,
    _make_prompt_preview,
    _mark_worktree_handed_off,
    _normalize_fs_path,
    _normalize_session_id,
    _release_worktree_handoff,
    _resolve_reused_run_cwd,
    _safe_usage_int,
    _same_path_any,
    _sanitize_conversation_id,
    _sanitize_log_in_place,
    _unpack_worktree_result,
    _usage_is_empty_or_zero,
    assemble_worker_prompt,
    compute_cache_hit_rate,
    detect_limit_error,
    list_active_job_ids,
    list_jobs,
    load_job,
    new_job_id,
    parse_ndjson_summary,
    read_log_tail,
    save_job,
    tail_log_chunk,
)
from server.snapshot import apply_worktree_changes, undo_snapshot
from server.worktree import (
    build_change_fingerprint,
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
APPLIED_WORKTREE_TTL_SEC = 3600

_ACTIVE_PROCS: dict[str, subprocess.Popen[Any]] = {}
_MONITOR_THREADS: dict[str, threading.Thread] = {}
_STOP_REQUESTED: set[str] = set()
_LOCK = threading.Lock()
_JOB_IO_LOCK = threading.Lock()
_DISPATCH_GUARD_LOCK = threading.Lock()
_INFLIGHT_RW_SCOPES: dict[str, tuple[str, tuple[str, ...]]] = {}
_CAN_REATTACH: bool = False
_LOG_EVENTS_CACHE: OrderedDict[tuple[str, int], tuple[int, int, list[dict[str, Any]]]] = OrderedDict()


def _paths_overlap(path_a: str, path_b: str) -> bool:
    a = path_a.rstrip("/")
    b = path_b.rstrip("/")
    if not a or not b:
        return False
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def _find_rw_file_overlaps(
    norm_files: list[str],
    target_repo_key: str,
    existing_jobs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    requested = normalize_file_allowlist(norm_files)
    if not requested:
        return []
    conflicts: list[dict[str, Any]] = []
    seen_job_ids: set[str] = set()

    def _collect(other_id: str, other_repo: Any, other_files: list[str]) -> None:
        if not other_id or other_id in seen_job_ids or not other_files:
            return
        if not _same_path_any(other_repo, target_repo_key):
            return
        other_norm = normalize_file_allowlist(other_files)
        if not other_norm:
            return
        overlaps: list[str] = []
        for req in requested:
            for active in other_norm:
                if _paths_overlap(req, active):
                    label = req if req == active else f"{req} <-> {active}"
                    if label not in overlaps:
                        overlaps.append(label)
        if overlaps:
            seen_job_ids.add(other_id)
            conflicts.append({"job_id": other_id, "files": overlaps})

    for job in existing_jobs:
        if job.get("status") != "running" or job.get("mode") != "rw":
            continue
        raw_other_files = job.get("prompt_files")
        if not isinstance(raw_other_files, list) or not raw_other_files:
            continue
        _collect(
            str(job.get("job_id") or ""),
            job.get("repo_root") or job.get("cwd"),
            [str(f) for f in raw_other_files if isinstance(f, str)],
        )

    for inflight_id, (inflight_repo, inflight_files) in list(_INFLIGHT_RW_SCOPES.items()):
        _collect(inflight_id, inflight_repo, list(inflight_files))

    return conflicts


def enable_monitor_reattach(enabled: bool = True) -> None:
    """Allow this process (MCP server) to re-attach monitors to live detached jobs."""
    global _CAN_REATTACH
    _CAN_REATTACH = bool(enabled)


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
    session_id = _normalize_session_id(session_id)
    prior: dict[str, Any] | None = None
    if session_id:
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
            if prior_status == "running":
                raise TurnoutError(
                    "INVALID_STATE",
                    f"原会话任务 {prior_job_id} 仍在运行中，无法复用其 Worktree。",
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
            if target_repo_root is None or not _same_path_any(
                prior.get("repo_root"), target_repo_root
            ):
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
            ro_prior_wt_raw = prior.get("worktree_path")
            ro_prior_wt = Path(str(ro_prior_wt_raw)) if ro_prior_wt_raw else None
            prior_wt_reusable = bool(
                ro_prior_wt is not None
                and ro_prior_wt.exists()
                and not prior.get("worktree_handed_off_to")
            )
            repo_matches = False
            if ro_prior_wt is not None:
                try:
                    target_repo_root = detect_repo_root(target_cwd)
                except TurnoutError:
                    target_repo_root = None
                repo_matches = bool(
                    target_repo_root is not None
                    and _same_path_any(prior.get("repo_root"), target_repo_root)
                )
            if (
                prior_wt_reusable
                and repo_matches
                and allow_ro_reuse
                and ro_prior_wt is not None
            ):
                if (
                    prior.get("status") == "running"
                    or _find_running_job_using_worktree(ro_prior_wt, ddir) is not None
                ):
                    raise TurnoutError(
                        "INVALID_STATE",
                        "原会话任务仍在运行或 Worktree 正被占用，无法复用其 Worktree。",
                    )
                reuse_prior_job_id = str(prior["job_id"])
                reuse_wt_path = ro_prior_wt
                reuse_base_commit = prior.get("base_commit")
                reuse_repo_root = Path(str(prior.get("repo_root")))
                reuse_run_cwd = _resolve_reused_run_cwd(prior, reuse_wt_path)
            elif effective_use_worktree and ro_prior_wt is None:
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
) -> tuple[dict[str, Any], threading.Thread]:
    """Worktree/command/Popen/monitor launch path."""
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
    norm_session_id = _normalize_session_id(spec.get("session_id"))
    conv_id = _sanitize_conversation_id(spec.get("conversation_id"))
    effective_backend = str(spec.get("backend") or "auto")
    limits = cfg.get("limits", {}) if isinstance(cfg.get("limits"), dict) else {}
    worktree_base = _effective_worktree_base(limits)
    session_reuse: str | None = None
    if reuse_info is not None:
        raw_reuse = reuse_info.get("session_reuse")
        session_reuse = "explicit" if raw_reuse == "explicit" else None
    else:
        reuse_info = _resolve_session_reuse(
            norm_session_id,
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
        if norm_session_id:
            session_reuse = "explicit"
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
        degraded_backends = get_degraded_backends(ddir)
        if _accepts_keyword_callable(resolve_route, "degraded"):
            bname, bcfg, resolved_model, route_warning = resolve_route(
                cfg,
                requested=effective_backend,
                tier=tier,
                mode=mode,
                degraded=degraded_backends,
            )
        else:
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
    effective_context = raw_context if isinstance(raw_context, str) else ""
    norm_context = effective_context.strip() if isinstance(effective_context, str) else ""
    norm_verify = verify.strip() if isinstance(verify, str) else ""
    effective_prompt = assemble_worker_prompt(
        raw_prompt,
        task_type=task_type,
        files=files,
        context=effective_context if effective_context else None,
        verify=verify,
        use_preamble=use_preamble,
        is_resumed=bool(session_id),
        mode=mode,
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
    launch_started = time.time()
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
            if wt_path is None:
                raise TurnoutError("WORKTREE_ERROR", "创建 Worktree 未返回有效路径。")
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

        reuse_lock: AbstractContextManager[None] = nullcontext()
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
                    reuse_wt_path is None
                    or _normalize_fs_path(latest_prior.get("worktree_path"))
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
        }
        if reuse_prior_job_id is not None:
            job["reused_worktree_from"] = reuse_prior_job_id
        if session_reuse:
            job["session_reuse"] = session_reuse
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

    if timeout_sec is None:
        timeout_sec = int(limits.get("default_timeout_sec", 0))
    if int(timeout_sec) <= 0:
        timeout_sec = 0
    else:
        timeout_sec = max(1, min(int(timeout_sec), 3600))
    if idle_timeout_sec is None:
        idle_timeout_sec = int(limits.get("idle_timeout_sec", 300))
    if int(idle_timeout_sec) <= 0:
        idle_timeout_sec = 0
    else:
        idle_timeout_sec = max(1, min(int(idle_timeout_sec), 600))
    wait_sec = max(0, min(int(wait_sec), 300))
    worktree_base = _effective_worktree_base(limits)
    max_summary = int(limits.get("max_summary_chars", 4000))
    effective_use_worktree = (mode == "rw") if use_worktree is None else bool(use_worktree)

    norm_session_id = _normalize_session_id(session_id)
    session_reuse: str | None = "explicit" if norm_session_id else None
    session_info = _resolve_session_reuse(
        norm_session_id,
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
    prior = session_info["prior"]
    session_id = session_info["session_id"]
    conv_id = _sanitize_conversation_id(conversation_id)
    if conv_id is None and prior and prior.get("conversation_id"):
        conv_id = _sanitize_conversation_id(prior.get("conversation_id"))
    effective_backend = session_info["effective_backend"]

    raw_prompt = prompt if isinstance(prompt, str) else ""
    norm_files = [
        str(f).strip() for f in (files or []) if isinstance(f, str) and str(f).strip()
    ]

    job_id = new_job_id()
    target_repo_key = str(target_cwd)
    if mode == "rw" and norm_files:
        try:
            target_repo_key = str(detect_repo_root(target_cwd))
        except TurnoutError:
            target_repo_key = str(target_cwd)

    registered_inflight = False
    with _DISPATCH_GUARD_LOCK:
        existing_jobs = _load_raw_jobs(ddir)
        try:
            max_concurrent = int(
                limits.get("max_concurrent_jobs", DEFAULT_MAX_CONCURRENT_JOBS)
            )
        except (TypeError, ValueError):
            max_concurrent = DEFAULT_MAX_CONCURRENT_JOBS
        if max_concurrent <= 0:
            max_concurrent = DEFAULT_MAX_CONCURRENT_JOBS
        active_ids = {
            str(job.get("job_id") or "")
            for job in existing_jobs
            if job.get("status") == "running" and job.get("job_id")
        }
        active_count = len(active_ids | set(_INFLIGHT_RW_SCOPES.keys()))
        if active_count >= max_concurrent:
            raise TurnoutError(
                "SUBAGENT_LIMIT_REACHED",
                f"活跃子代理任务数已达并发上限 {max_concurrent}（当前 {active_count}），请等待现有任务完成后再委派。",
            )
        if mode == "rw" and norm_files:
            conflicts = _find_rw_file_overlaps(norm_files, target_repo_key, existing_jobs)
            if conflicts:
                summary_parts = [
                    f"{c['job_id']}({', '.join(c['files'])})" for c in conflicts
                ]
                raise TurnoutError(
                    "FILE_CONFLICT_WITH_ACTIVE_JOB",
                    "并行写任务文件范围冲突，存在活跃任务正占用相同路径："
                    + "；".join(summary_parts)
                    + "。请拆分为互不重叠的文件边界或等待占用任务完成后再委派。",
                    {"conflicts": conflicts},
                )
            _INFLIGHT_RW_SCOPES[job_id] = (target_repo_key, tuple(norm_files))
            registered_inflight = True

    launch_spec: dict[str, Any] = {
        "cwd": str(target_cwd),
        "prompt": raw_prompt,
        "backend": effective_backend,
        "tier": tier,
        "mode": mode,
        "use_worktree": use_worktree,
        "session_id": session_id,
        "timeout_sec": timeout_sec,
        "idle_timeout_sec": idle_timeout_sec,
        "conversation_id": conv_id,
        "task_type": task_type,
        "files": list(norm_files),
        "context": context if isinstance(context, str) else None,
        "verify": verify,
        "session_reuse": session_reuse,
    }

    try:
        job, monitor_thread = _launch_job_process(
            job_id,
            launch_spec,
            cfg,
            ddir,
            reuse_info=session_info,
        )
    finally:
        if registered_inflight:
            with _DISPATCH_GUARD_LOCK:
                _INFLIGHT_RW_SCOPES.pop(job_id, None)
    if wait_sec > 0:
        monitor_thread.join(timeout=wait_sec)
    return _format_job_result(load_job(job_id, ddir), tail_chars=max_summary, data_dir=ddir)
