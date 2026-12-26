"""Detached job monitoring, watchdog, reattach, orphan reconciliation, and await loop."""

from __future__ import annotations

import json
import os
import subprocess
import threading
from pathlib import Path
from typing import Any

from server.acceptance import is_verify_command_error, run_verify_command
from server.adapters import StreamSignal, get_adapter
from server.backend_health import (
    detect_auth_error,
    record_backend_failure,
    record_backend_success,
)
from server.config import (
    TurnoutError,
    atomic_write_json,
    get_data_dir,
    hidden_window_creationflags,
    jobs_dir,
    load_config,
    redact_secrets,
    validate_job_id,
)
from server.file_lock import (
    interprocess_file_lock,
    read_json_with_retry,
    repo_lock_path,
    require_file_lock,
)

_AWAIT_WATCHDOG_BUFFER_SEC = 15
_MAX_AWAIT_TIMEOUT_SEC = 3660
_DEFAULT_ORPHAN_GRACE_SEC = 15.0
MAX_VERIFY_AUTO_FIX = 1
_VERIFY_AUTO_FIX_MAX_TIMEOUT_SEC = 300.0
_VERIFY_AUTO_FIX_OUTPUT_TAIL_CHARS = 1500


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
    import server.jobs as _jobs

    ddir = Path(data_dir)
    try:
        job_snapshot = _jobs.load_job(job_id, ddir)
    except TurnoutError:
        job_snapshot = {"job_id": job_id}
    limits = cfg.get("limits", {}) if isinstance(cfg.get("limits"), dict) else {}

    raw_timeout = job_snapshot.get("timeout_sec")
    if raw_timeout is None:
        raw_timeout = limits.get("default_timeout_sec", 0)
    try:
        timeout_sec = int(raw_timeout)
    except (TypeError, ValueError):
        timeout_sec = 0
    timeout_sec = 0 if timeout_sec <= 0 else max(1, min(timeout_sec, 3600))

    raw_idle = job_snapshot.get("idle_timeout_sec")
    if raw_idle is None:
        raw_idle = limits.get("idle_timeout_sec", 300)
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
        started = float(job_snapshot.get("created_at") or _jobs.time.time())
    except (TypeError, ValueError):
        started = _jobs.time.time()
    mode = str(job_snapshot.get("mode") or "ro")
    wt_raw = job_snapshot.get("worktree_path")
    wt_path = Path(str(wt_raw)) if wt_raw else None
    repo_raw = job_snapshot.get("repo_root")
    repo_root = Path(str(repo_raw)) if repo_raw else None
    run_cwd_raw = job_snapshot.get("run_cwd") or job_snapshot.get("cwd")
    run_cwd = Path(str(run_cwd_raw)) if run_cwd_raw else (wt_path or repo_root or Path.cwd())
    base_commit = job_snapshot.get("base_commit")
    log_raw = job_snapshot.get("log_path")
    lpath = Path(str(log_raw)) if log_raw else _jobs._log_path(job_id, ddir)
    backend_type = str(getattr(plan, "backend_type", "") or "") if plan is not None else ""
    if not backend_type:
        backend_type = str(job_snapshot.get("backend_type") or job_snapshot.get("backend") or "")
    stream_adapter = adapter
    if stream_adapter is None and backend_type:
        stream_adapter = get_adapter(backend_type)

    now_mono_init = _jobs.time.monotonic()
    now_wall_init = _jobs.time.time()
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
    last_flush_mono = [_jobs.time.monotonic()]
    in_llm_step = [False]
    current_activity = [""]
    recent_activities: list[dict[str, Any]] = []
    turn_stopped_at: list[float | None] = [None]
    bg_wait_since: list[float | None] = [None]
    saw_error_event = [False]
    usage_parse_mono = [_jobs.time.monotonic()]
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
            now_mono = _jobs.time.monotonic()
            now_wall = _jobs.time.time()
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
                    live_parsed = _jobs.parse_ndjson_summary(
                        lpath, backend_type=backend_type, tail_chars=1500
                    )
                    live_usage = live_parsed.get("usage")
                    live_session = live_parsed.get("session_id")
                except Exception:
                    live_usage = None
            with interprocess_file_lock(
                _jobs._job_lock_path(job_id, ddir), timeout_sec=10.0
            ) as acquired:
                if acquired:
                    try:
                        cur = _jobs.load_job(job_id, ddir)
                    except TurnoutError:
                        cur = None
                    if cur is not None and cur.get("status") == "running":
                        cur["steps_count"] = steps_count[0]
                        cur["last_activity_at"] = last_activity_wall[0]
                        cur["current_activity"] = current_activity[0]
                        cur["recent_activities"] = list(recent_activities)
                        if live_usage is not None:
                            live_elapsed_ms = int((_jobs.time.time() - started) * 1000)
                            cur["usage"] = _jobs._attach_usage_tps(live_usage, live_elapsed_ms)
                        if live_session:
                            cur["session_id"] = live_session
                        _jobs.save_job(cur, ddir)

    def _monitor() -> None:
        timed_out = False
        timeout_reason: str | None = None
        triggered_idle_sec = idle_timeout_sec
        exit_code: int | None = None
        current: dict[str, Any] | None = None
        handle: Any = None
        fallback_exit = False
        if reattached and pid is not None and os.name == "nt":
            handle = _jobs._open_process_handle(pid)

        def _finalization_heartbeat(stop_event: threading.Event, activity: str) -> None:
            while not stop_event.wait(0.8):
                ts = _jobs.time.time()
                try:
                    with interprocess_file_lock(
                        _jobs._job_lock_path(job_id, ddir), timeout_sec=1.0
                    ) as acquired:
                        if not acquired:
                            continue
                        hb_path = _jobs._job_path(job_id, ddir)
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
                _jobs.terminate_process_tree(proc)
                return proc.poll()
            _jobs._terminate_external_process(pid)
            if handle is not None:
                deadline = _jobs.time.monotonic() + 1.0
                while _jobs.time.monotonic() < deadline:
                    code = _jobs._poll_process_handle(handle)
                    if code is not None:
                        return code
                    _jobs.time.sleep(0.05)
                return _jobs._poll_process_handle(handle)
            deadline = _jobs.time.monotonic() + 1.0
            while _jobs.time.monotonic() < deadline and _jobs._is_pid_alive(pid):
                _jobs.time.sleep(0.05)
            if not _jobs._is_pid_alive(pid):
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
                        polled = _jobs._poll_process_handle(handle)
                        if polled is not None:
                            exit_code = polled
                            break
                    elif not _jobs._is_pid_alive(pid):
                        fallback_exit = True
                        break
                for new_line in _read_tail_lines(final=False):
                    _handle_line(new_line)
                now_mono = _jobs.time.monotonic()
                # Model already produced its final reply and only a background shell lingers:
                # gracefully reap the residual process after 20s instead of marking TIMEOUT.
                if (
                    not bg_grace_exit
                    and turn_stopped_at[0] is not None
                    and bg_wait_since[0] is not None
                    and (now_mono - max(turn_stopped_at[0], bg_wait_since[0])) >= 20.0
                ):
                    if proc is not None:
                        _jobs.terminate_process_tree(proc)
                        try:
                            proc.wait(timeout=1.0)
                        except Exception:
                            pass
                    else:
                        _jobs._terminate_external_process(pid)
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
                _jobs.time.sleep(0.12)

            for tail_line in _read_tail_lines(final=True):
                _handle_line(tail_line)
            if fallback_exit:
                inferred = 0 if turn_stopped_at[0] is not None else 1
                if inferred != 0 and not saw_error_event[0]:
                    try:
                        parsed_inf = _jobs.parse_ndjson_summary(
                            lpath, backend_type=backend_type, tail_chars=1500
                        )
                        inferred_summary = str(parsed_inf.get("summary") or "").strip()
                    except Exception:
                        inferred_summary = ""
                    if inferred_summary and _jobs.detect_limit_error(inferred_summary) is None:
                        inferred = 0
                exit_code = inferred
            _jobs._sanitize_log_in_place(lpath)

            with _jobs._LOCK:
                stopped = job_id in _jobs._STOP_REQUESTED
                _jobs._STOP_REQUESTED.discard(job_id)
                _jobs._ACTIVE_PROCS.pop(job_id, None)

            finished = _jobs.time.time()
            # Refresh in-flight finalization state before parsing/applying so external waiters see activity.
            finalize_ts = _jobs.time.time()
            try:
                with interprocess_file_lock(
                    _jobs._job_lock_path(job_id, ddir), timeout_sec=10.0
                ) as acquired:
                    if acquired:
                        touch_path = _jobs._job_path(job_id, ddir)
                        if touch_path.exists():
                            raw_touch = read_json_with_retry(touch_path)
                            if isinstance(raw_touch, dict) and raw_touch.get("status") == "running":
                                raw_touch["last_activity_at"] = finalize_ts
                                raw_touch["current_activity"] = "正在解析结果与应用变更…"
                                atomic_write_json(touch_path, raw_touch)
            except (OSError, json.JSONDecodeError, ValueError):
                pass
            last_activity_wall[0] = max(last_activity_wall[0], finalize_ts)
            current = _jobs.load_job(job_id, ddir)
            current["exit_code"] = exit_code
            current["finished_at"] = finished
            current["duration_ms"] = int((finished - started) * 1000)
            current["steps_count"] = steps_count[0]
            current["last_activity_at"] = last_activity_wall[0]
            current["current_activity"] = current_activity[0]
            current["recent_activities"] = list(recent_activities)
            current["timeout_reason"] = timeout_reason

            parsed = _jobs.parse_ndjson_summary(lpath, backend_type=backend_type, tail_chars=12000)

            disk_stop_requested = False
            try:
                raw_disk = read_json_with_retry(_jobs._job_path(job_id, ddir))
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
                _jobs._backfill_job_from_log_and_worktree(current, parse_usage=True, refresh_changes=True)
            elif exit_code == 0:
                current["status"] = "completed"
                current["error"] = None
            else:
                current["status"] = "failed"
                current["error"] = {"code": "ADAPTER_ERROR", "message": f"外部 CLI 退出码：{exit_code}"}
                if not stopped and not timed_out and exit_code != 0:
                    hit = _jobs.detect_limit_error(parsed["summary"])
                    if not hit:
                        hit = _jobs.detect_limit_error(_jobs.read_log_tail(lpath, tail_chars=2000))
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
                    if _jobs._accepts_keyword_callable(_jobs.get_changed_files, "base_commit"):
                        changed_kwargs["base_commit"] = current.get("base_commit")
                    raw_changes = _jobs.get_changed_files(wt_path, **changed_kwargs)
                    current["changed_files"] = [item["path"] for item in raw_changes]
                    _jobs._apply_change_fingerprint(current, raw_changes)
                except TurnoutError:
                    pass
            if mode == "ro" and ro_pre_dirty is not None:
                ro_check_root: Path | None = None
                if wt_path and wt_path.exists():
                    try:
                        ro_check_root = _jobs.detect_repo_root(run_cwd)
                    except TurnoutError:
                        ro_check_root = wt_path
                elif repo_root:
                    ro_check_root = repo_root
                if ro_check_root is not None:
                    try:
                        post_dirty = _jobs.has_uncommitted_changes(ro_check_root)
                        new_dirty = sorted(set(post_dirty) - set(ro_pre_dirty))
                        ro_warns: list[str] = []
                        if new_dirty:
                            ro_warns.append(
                                f"只读模式下检测到工作区出现新未提交改动：{new_dirty}"
                            )
                        if ro_pre_head is not None or ro_pre_diff_hash is not None:
                            post_head, post_diff_hash = _jobs._git_state_fingerprint(ro_check_root)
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
                current["usage"] = _jobs._attach_usage_tps(parsed["usage"], current.get("duration_ms"))
            if current.get("status") == "completed":
                latest_cfg, _, _ = load_config(ddir)
                raw_policy = latest_cfg.get("apply_policy")
                apply_policy = "auto" if raw_policy == "auto_apply" else str(raw_policy or "review")
                if (
                    mode == "rw"
                    and wt_path
                    and wt_path.exists()
                    and current.get("changed_files")
                ):
                    changed_paths = [
                        str(path)
                        for path in (current.get("changed_files") or [])
                        if isinstance(path, str) and path.strip()
                    ]
                    out_of_scope = _jobs._check_out_of_scope_gate(current, changed_paths)
                    if out_of_scope:
                        current["out_of_scope_files"] = list(out_of_scope)
                        oos_warn = (
                            "检测到超出任务申报 files 范围的改动（OUT_OF_SCOPE_EDIT）："
                            + ", ".join(out_of_scope)
                            + "；已跳过自动合入并保留 Worktree，请人工审阅后手动应用或使用 apply --force。"
                        )
                        if current.get("warning"):
                            current["warning"] = f"{current['warning']}；{oos_warn}"
                        else:
                            current["warning"] = oos_warn
                    verify_cmd = str(current.get("prompt_verify") or "").strip()
                    verify_res: dict[str, Any] | None = None

                    def _touch_activity_msg(activity_text: str) -> None:
                        ts = _jobs.time.time()
                        last_activity_wall[0] = max(last_activity_wall[0], ts)
                        try:
                            with interprocess_file_lock(
                                _jobs._job_lock_path(job_id, ddir), timeout_sec=5.0
                            ) as acquired:
                                if not acquired:
                                    return
                                touch_path = _jobs._job_path(job_id, ddir)
                                if not touch_path.exists():
                                    return
                                raw_touch = read_json_with_retry(touch_path)
                                if (
                                    isinstance(raw_touch, dict)
                                    and raw_touch.get("status") == "running"
                                ):
                                    raw_touch["last_activity_at"] = ts
                                    raw_touch["current_activity"] = activity_text
                                    atomic_write_json(touch_path, raw_touch)
                        except (OSError, json.JSONDecodeError, ValueError):
                            pass

                    def _run_verify_checked(activity_label: str) -> dict[str, Any]:
                        verify_hb_stop = threading.Event()

                        def _verify_hb_loop() -> None:
                            while not verify_hb_stop.wait(15.0):
                                _touch_activity_msg(activity_label)

                        _touch_activity_msg(activity_label)
                        verify_hb_thread = threading.Thread(
                            target=_verify_hb_loop,
                            name=f"turnout-verify-hb-{job_id}",
                            daemon=True,
                        )
                        verify_hb_thread.start()
                        try:
                            return run_verify_command(wt_path, verify_cmd)
                        finally:
                            verify_hb_stop.set()
                            verify_hb_thread.join(timeout=2.0)
                            last_activity_wall[0] = max(
                                last_activity_wall[0], _jobs.time.time()
                            )

                    def _stop_flag_set() -> bool:
                        with _jobs._LOCK:
                            if job_id in _jobs._STOP_REQUESTED:
                                return True
                        try:
                            raw_cur = read_json_with_retry(_jobs._job_path(job_id, ddir))
                            return isinstance(raw_cur, dict) and bool(
                                raw_cur.get("stop_requested")
                            )
                        except (OSError, json.JSONDecodeError, ValueError):
                            return False

                    def _run_verify_auto_fix_once(
                        cur_job: dict[str, Any],
                        failed_verify: dict[str, Any],
                    ) -> tuple[bool, int | None, bool]:
                        """Single-shot same-worktree session_id self-heal when verify fails."""
                        sid = str(cur_job.get("session_id") or "").strip()
                        bname_fix = str(
                            cur_job.get("backend") or job_snapshot.get("backend") or ""
                        ).strip()
                        backends_map = latest_cfg.get("backends") or {}
                        bcfg_fix = (
                            backends_map.get(bname_fix)
                            if isinstance(backends_map, dict)
                            else None
                        )
                        if not sid or not bname_fix or not isinstance(bcfg_fix, dict):
                            return False, None, False
                        if _stop_flag_set():
                            return False, None, False
                        raw_tail = str(failed_verify.get("output") or "")
                        if len(raw_tail) > _VERIFY_AUTO_FIX_OUTPUT_TAIL_CHARS:
                            raw_tail = raw_tail[-_VERIFY_AUTO_FIX_OUTPUT_TAIL_CHARS:]
                        tail_clean = redact_secrets(raw_tail).strip()
                        files_hint = cur_job.get("prompt_files") or []
                        scope_line = ""
                        if isinstance(files_hint, list) and files_hint:
                            scope_line = (
                                "\nStay strictly within declared files: "
                                + ", ".join(str(x) for x in files_hint)
                            )
                        fix_prompt = (
                            f"Independent verification command failed inside this worktree.\n"
                            f"Command: {verify_cmd}\n"
                            f"Exit code: {failed_verify.get('exit_code')}\n"
                            f"Output tail:\n{tail_clean or '(no output)'}\n"
                            f"Fix the failure in this worktree, re-run the verify command until it passes, "
                            f"and summarize what you fixed.{scope_line}"
                        )
                        tier_fix = str(cur_job.get("tier") or "cheap")
                        model_fix = str(cur_job.get("model") or "").strip()
                        fix_plan: Any = None
                        fix_proc: subprocess.Popen[Any] | None = None
                        fix_exit: int | None = None
                        fix_timed_out = False
                        fix_hb_stop = threading.Event()
                        fix_hb_thread: threading.Thread | None = None
                        try:
                            build_kwargs: dict[str, Any] = {
                                "prompt": fix_prompt,
                                "tier": tier_fix,
                                "mode": "rw",
                                "session_id": sid,
                                "data_dir": ddir,
                                "job_id": f"{job_id}_fix1",
                            }
                            if model_fix:
                                build_kwargs["model_override"] = model_fix
                            fix_plan = _jobs.build_command(
                                bname_fix, bcfg_fix, **build_kwargs
                            )
                            fix_env = _jobs.build_child_env(
                                bcfg_fix, ddir, backend_name=bname_fix
                            )
                            if getattr(fix_plan, "env_updates", None):
                                fix_env.update(fix_plan.env_updates)
                            try:
                                with lpath.open("ab") as log_marker:
                                    marker = (
                                        f"\n[turnout] verify failed (exit_code={failed_verify.get('exit_code')}); "
                                        "starting auto-fix attempt 1/1 in same worktree\n"
                                    )
                                    log_marker.write(marker.encode("utf-8", errors="replace"))
                            except OSError:
                                pass

                            def _fix_hb_loop() -> None:
                                while not fix_hb_stop.wait(15.0):
                                    _touch_activity_msg(
                                        "verify 未通过，正在同 Worktree 自动修复（1/1）…"
                                    )

                            _touch_activity_msg(
                                "verify 未通过，正在同 Worktree 自动修复（1/1）…"
                            )
                            fix_hb_thread = threading.Thread(
                                target=_fix_hb_loop,
                                name=f"turnout-autofix-hb-{job_id}",
                                daemon=True,
                            )
                            fix_hb_thread.start()

                            fix_stdin_text = getattr(fix_plan, "stdin_text", None)
                            fix_stdin_pipe = (
                                subprocess.PIPE
                                if fix_stdin_text is not None
                                else subprocess.DEVNULL
                            )
                            log_fh = lpath.open("ab")
                            try:
                                fix_proc = subprocess.Popen(
                                    fix_plan.argv,
                                    cwd=str(run_cwd),
                                    env=fix_env,
                                    stdin=fix_stdin_pipe,
                                    stdout=log_fh,
                                    stderr=subprocess.STDOUT,
                                    shell=False,
                                    creationflags=hidden_window_creationflags(),
                                )
                            finally:
                                log_fh.close()
                            if fix_stdin_text is not None and fix_proc.stdin is not None:
                                try:
                                    fix_proc.stdin.write(
                                        str(fix_stdin_text).encode("utf-8", errors="replace")
                                    )
                                    fix_proc.stdin.close()
                                except OSError:
                                    pass
                            fix_budget = float(
                                min(
                                    idle_timeout_sec if idle_timeout_sec > 0 else _VERIFY_AUTO_FIX_MAX_TIMEOUT_SEC,
                                    _VERIFY_AUTO_FIX_MAX_TIMEOUT_SEC,
                                )
                            )
                            fix_deadline = _jobs.time.monotonic() + max(10.0, fix_budget)
                            while True:
                                polled = fix_proc.poll()
                                if polled is not None:
                                    fix_exit = polled
                                    break
                                if _stop_flag_set():
                                    _jobs.terminate_process_tree(fix_proc)
                                    fix_exit = fix_proc.poll()
                                    break
                                if _jobs.time.monotonic() >= fix_deadline:
                                    fix_timed_out = True
                                    _jobs.terminate_process_tree(fix_proc)
                                    fix_exit = fix_proc.poll()
                                    break
                                _jobs.time.sleep(0.1)
                            return True, fix_exit, fix_timed_out
                        except Exception:
                            if fix_proc is not None and fix_proc.poll() is None:
                                try:
                                    _jobs.terminate_process_tree(fix_proc)
                                except Exception:
                                    pass
                            return True, fix_exit, fix_timed_out
                        finally:
                            fix_hb_stop.set()
                            if fix_hb_thread is not None:
                                fix_hb_thread.join(timeout=2.0)
                            _jobs._cleanup_plan_files(fix_plan)
                            last_activity_wall[0] = max(
                                last_activity_wall[0], _jobs.time.time()
                            )

                    if verify_cmd:
                        verify_res = _run_verify_checked("正在运行 verify 独立验证…")
                        current["verify_result"] = verify_res
                        if is_verify_command_error(verify_res):
                            current["verify_auto_fix"] = {
                                "attempted": False,
                                "initial_exit_code": verify_res.get("exit_code"),
                                "exit_code": None,
                                "timed_out": False,
                                "recovered": False,
                                "skipped_reason": "verify_command_error",
                            }
                        elif (
                            MAX_VERIFY_AUTO_FIX > 0
                            and not verify_res.get("passed")
                            and not verify_res.get("timed_out")
                            and not out_of_scope
                            and not current.get("worktree_handed_off_to")
                            and str(current.get("session_id") or "").strip()
                        ):
                            initial_exit_code = verify_res.get("exit_code")
                            attempted, fix_exit, fix_timed_out = _run_verify_auto_fix_once(
                                current, verify_res
                            )
                            if attempted:
                                auto_fix_info: dict[str, Any] = {
                                    "attempted": True,
                                    "initial_exit_code": initial_exit_code,
                                    "exit_code": fix_exit,
                                    "timed_out": fix_timed_out,
                                    "recovered": False,
                                }
                                try:
                                    _jobs._sanitize_log_in_place(lpath)
                                    re_max_summary = int(
                                        latest_cfg.get("limits", {}).get(
                                            "max_summary_chars", 4000
                                        )
                                    )
                                    re_parsed = _jobs.parse_ndjson_summary(
                                        lpath,
                                        backend_type=backend_type,
                                        tail_chars=re_max_summary,
                                    )
                                    if re_parsed.get("summary"):
                                        current["summary"] = re_parsed["summary"]
                                    if re_parsed.get("session_id"):
                                        current["session_id"] = re_parsed["session_id"]
                                    if re_parsed.get("usage") is not None:
                                        elapsed_now = int(
                                            (_jobs.time.time() - started) * 1000
                                        )
                                        current["duration_ms"] = max(0, elapsed_now)
                                        current["usage"] = _jobs._attach_usage_tps(
                                            re_parsed["usage"], current["duration_ms"]
                                        )
                                except Exception:
                                    pass
                                if wt_path.exists():
                                    try:
                                        re_changed_kwargs: dict[str, Any] = {}
                                        if _jobs._accepts_keyword_callable(
                                            _jobs.get_changed_files, "base_commit"
                                        ):
                                            re_changed_kwargs["base_commit"] = current.get(
                                                "base_commit"
                                            )
                                        re_changes = _jobs.get_changed_files(
                                            wt_path, **re_changed_kwargs
                                        )
                                        current["changed_files"] = [
                                            item["path"] for item in re_changes
                                        ]
                                        _jobs._apply_change_fingerprint(
                                            current, re_changes
                                        )
                                        re_paths = [
                                            str(p)
                                            for p in (current.get("changed_files") or [])
                                            if isinstance(p, str) and p.strip()
                                        ]
                                        out_of_scope = _jobs._check_out_of_scope_gate(
                                            current, re_paths
                                        )
                                        if out_of_scope:
                                            current["out_of_scope_files"] = list(
                                                out_of_scope
                                            )
                                            oos_warn = (
                                                "自动修复后检测到超出任务申报 files 范围的改动（OUT_OF_SCOPE_EDIT）："
                                                + ", ".join(out_of_scope)
                                                + "；已跳过自动合入并保留 Worktree。"
                                            )
                                            if current.get("warning"):
                                                current["warning"] = (
                                                    f"{current['warning']}；{oos_warn}"
                                                )
                                            else:
                                                current["warning"] = oos_warn
                                    except TurnoutError:
                                        pass
                                if (
                                    fix_exit == 0
                                    and not fix_timed_out
                                    and not out_of_scope
                                    and not _stop_flag_set()
                                ):
                                    verify_res = _run_verify_checked(
                                        "自动修复完成，正在复跑 verify 独立验证…"
                                    )
                                    current["verify_result"] = verify_res
                                    auto_fix_info["recovered"] = bool(
                                        verify_res.get("passed")
                                    )
                                current["verify_auto_fix"] = auto_fix_info
                        if not verify_res.get("passed"):
                            if verify_res.get("timed_out"):
                                fail_detail = "timeout（超时）"
                            else:
                                fail_detail = f"exit_code={verify_res.get('exit_code')}"
                            auto_fix_dict = (
                                current.get("verify_auto_fix")
                                if isinstance(current.get("verify_auto_fix"), dict)
                                else None
                            )
                            if auto_fix_dict and auto_fix_dict.get("attempted"):
                                auto_fix_note = "（已尝试 1 次同 Worktree 自动修复仍未通过）"
                            elif (
                                auto_fix_dict
                                and auto_fix_dict.get("skipped_reason")
                                == "verify_command_error"
                            ):
                                auto_fix_note = "（疑似验证命令本身错误，已跳过自动修复）"
                            else:
                                auto_fix_note = ""
                            verify_warn = (
                                f"独立验证命令（verify）未通过（{fail_detail}：{verify_cmd}）{auto_fix_note}，"
                                "已跳过自动合入并保留 Worktree。"
                            )
                            if current.get("warning"):
                                current["warning"] = f"{current['warning']}；{verify_warn}"
                            else:
                                current["warning"] = verify_warn
                    verify_ok = (not verify_cmd) or bool(
                        verify_res and verify_res.get("passed")
                    )
                    can_auto_apply = bool(
                        apply_policy == "auto"
                        and not out_of_scope
                        and verify_ok
                        and not current.get("worktree_handed_off_to")
                        and repo_root
                    )
                    if can_auto_apply and repo_root is not None:
                        max_snap = int(
                            latest_cfg.get("limits", {}).get(
                                "max_snapshot_file_bytes", 10485760
                            )
                        )
                        try:
                            with require_file_lock(
                                repo_lock_path(ddir, repo_root),
                                timeout_sec=30.0,
                            ):
                                hb_stop = threading.Event()
                                hb_thread = threading.Thread(
                                    target=_finalization_heartbeat,
                                    args=(hb_stop, "正在自动应用变更（auto）…"),
                                    daemon=True,
                                )
                                hb_thread.start()
                                try:
                                    apply_res = _jobs.apply_worktree_changes(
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
                                if (
                                    not apply_res.get("applied")
                                    and apply_res.get("snapshot_path") is None
                                ):
                                    current["status"] = "completed"
                                    current["error"] = None
                                    no_change_warn = "自动合入已跳过：Worktree 无任何待合入改动。"
                                    if current.get("warning"):
                                        current["warning"] = f"{current['warning']}；{no_change_warn}"
                                    else:
                                        current["warning"] = no_change_warn
                                else:
                                    max_diff_bytes = int(
                                        latest_cfg.get("limits", {}).get(
                                            "max_diff_ui_bytes", 262144
                                        )
                                    )
                                    _jobs._cache_applied_diff(
                                        job_id,
                                        wt_path,
                                        str(base_commit or "") or None,
                                        max_diff_bytes,
                                        ddir,
                                    )
                                    current["status"] = "applied"
                                    current["applied_at"] = _jobs.time.time()
                                    current["auto_applied"] = True
                                    current["snapshot_path"] = apply_res.get("snapshot_path")
                                    current["error"] = None
                                    _jobs.schedule_background_cleanup(ddir)
                        except TurnoutError as exc:
                            current["status"] = "completed"
                            current["error"] = None
                            warn_msg = (
                                f"自动合入已跳过（{exc.code}：{exc.message}），"
                                "请在面板审阅后手动应用。"
                            )
                            if current.get("warning"):
                                current["warning"] = f"{current['warning']}；{warn_msg}"
                            else:
                                current["warning"] = warn_msg
                    last_activity_wall[0] = max(last_activity_wall[0], _jobs.time.time())
                    current["last_activity_at"] = last_activity_wall[0]

            bname_health = str(
                current.get("backend") or job_snapshot.get("backend") or ""
            ).strip()
            if bname_health:
                try:
                    final_status = current.get("status")
                    if final_status in ("completed", "applied"):
                        record_backend_success(bname_health, ddir)
                    elif final_status == "failed" and not stopped and not timed_out:
                        err_obj = current.get("error")
                        err_code = (
                            str(err_obj.get("code") or "")
                            if isinstance(err_obj, dict)
                            else ""
                        )
                        if current.get("termination_reason") == "rate_limit" or err_code == "SUBAGENT_LIMIT_REACHED":
                            record_backend_failure(
                                bname_health,
                                "rate_limit",
                                detail=str(
                                    err_obj.get("message") if isinstance(err_obj, dict) else ""
                                ),
                                data_dir=ddir,
                            )
                        else:
                            auth_hit = detect_auth_error(str(parsed.get("summary") or ""))
                            if not auth_hit:
                                auth_hit = detect_auth_error(
                                    _jobs.read_log_tail(lpath, tail_chars=2000)
                                )
                            if auth_hit:
                                record_backend_failure(
                                    bname_health,
                                    "auth_error",
                                    detail=auth_hit,
                                    data_dir=ddir,
                                )
                            elif err_code == "ADAPTER_ERROR":
                                record_backend_failure(
                                    bname_health,
                                    "adapter_error",
                                    detail=str(
                                        err_obj.get("message")
                                        if isinstance(err_obj, dict)
                                        else ""
                                    ),
                                    data_dir=ddir,
                                )
                except Exception:
                    pass
        except Exception as exc:
            if current is None:
                try:
                    current = _jobs.load_job(job_id, ddir)
                except Exception:
                    current = {"job_id": job_id, "status": "failed"}
            current["status"] = "failed"
            if not current.get("finished_at"):
                current["finished_at"] = _jobs.time.time()
            if current.get("duration_ms") is None:
                current["duration_ms"] = int((_jobs.time.time() - started) * 1000)
            current["steps_count"] = steps_count[0]
            current["last_activity_at"] = last_activity_wall[0]
            current["current_activity"] = current_activity[0]
            current["recent_activities"] = list(recent_activities)
            if exit_code is not None and current.get("exit_code") is None:
                current["exit_code"] = exit_code
            _jobs._backfill_job_from_log_and_worktree(current, parse_usage=True, refresh_changes=True)
            current["error"] = {
                "code": "INTERNAL_ERROR",
                "message": f"任务监控线程内部异常：{exc}",
            }
        finally:
            if current is None:
                try:
                    current = _jobs.load_job(job_id, ddir)
                except Exception:
                    current = {"job_id": job_id, "status": "failed"}
            try:
                with interprocess_file_lock(
                    _jobs._job_lock_path(job_id, ddir), timeout_sec=10.0
                ) as acquired:
                    if acquired:
                        path = _jobs._job_path(job_id, ddir)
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
                _jobs._cleanup_plan_files(plan)
                with _jobs._LOCK:
                    _jobs._MONITOR_THREADS.pop(job_id, None)
                _jobs._close_process_handle(handle)

    monitor_thread = threading.Thread(target=_monitor, daemon=True)
    with _jobs._LOCK:
        _jobs._MONITOR_THREADS[job_id] = monitor_thread
    monitor_thread.start()
    return monitor_thread


def _reattach_single_job(
    job_id: str,
    data_dir: Path,
    cfg: dict[str, Any] | None = None,
) -> bool:
    """Atomically claim a live-but-unmonitored job and start a re-attached monitor."""
    import server.jobs as _jobs

    ddir = Path(data_dir)
    try:
        with interprocess_file_lock(_jobs._job_lock_path(job_id, ddir), timeout_sec=10.0) as acquired:
            if not acquired:
                return False
            path = _jobs._job_path(job_id, ddir)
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
            if not _jobs._is_pid_alive(pid):
                return False
            raw_mon = job.get("monitor_pid")
            if (
                isinstance(raw_mon, int)
                and not isinstance(raw_mon, bool)
                and raw_mon > 0
                and raw_mon != os.getpid()
                and _jobs._is_pid_alive(raw_mon)
            ):
                return False
            with _jobs._LOCK:
                existing_thread = _jobs._MONITOR_THREADS.get(job_id)
            if existing_thread is not None and existing_thread.is_alive():
                return False
            if cfg is None:
                cfg, _, _ = load_config(ddir)
            job["monitor_pid"] = os.getpid()
            _jobs.save_job(job, ddir)
            adapter = get_adapter(str(job.get("backend_type") or job.get("backend") or ""))
            _jobs._start_monitor_thread(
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
    import server.jobs as _jobs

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
        with _jobs._LOCK:
            mon = _jobs._MONITOR_THREADS.get(jid)
        if mon is not None and mon.is_alive():
            continue
        raw_pid = job.get("pid")
        if not isinstance(raw_pid, int) or isinstance(raw_pid, bool) or raw_pid <= 0:
            continue
        if not _jobs._is_pid_alive(raw_pid):
            continue
        raw_mon = job.get("monitor_pid")
        if (
            isinstance(raw_mon, int)
            and not isinstance(raw_mon, bool)
            and raw_mon > 0
            and raw_mon != os.getpid()
            and _jobs._is_pid_alive(raw_mon)
        ):
            continue
        if _jobs._reattach_single_job(jid, ddir, cfg=cfg):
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
    import server.jobs as _jobs

    if job.get("status") != "running":
        dead_since.pop(jid, None)
        return job

    raw_pid = job.get("pid")
    if not isinstance(raw_pid, int) or isinstance(raw_pid, bool) or raw_pid <= 0:
        return job

    with _jobs._LOCK:
        mon = _jobs._MONITOR_THREADS.get(jid)
    if mon is not None and mon.is_alive():
        dead_since.pop(jid, None)
        return job

    raw_mon_pid = job.get("monitor_pid")
    has_mon_pid = isinstance(raw_mon_pid, int) and not isinstance(raw_mon_pid, bool) and raw_mon_pid > 0
    mon_alive = False
    if has_mon_pid:
        mon_alive = _jobs._is_pid_alive(raw_mon_pid)

    if _jobs._is_pid_alive(raw_pid):
        dead_since.pop(jid, None)
        if not mon_alive and _jobs._CAN_REATTACH:
            try:
                if _jobs._reattach_single_job(jid, data_dir or get_data_dir()):
                    try:
                        return _jobs.load_job(jid, data_dir)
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
        # so a monitor actively finalizing (parse + auto apply) is never falsely marked ORPHANED_JOB.
        try:
            job_mtime = _jobs._job_path(jid, data_dir).stat().st_mtime
        except OSError:
            job_mtime = 0.0
        try:
            last_activity = float(job.get("last_activity_at") or 0.0)
        except (TypeError, ValueError):
            last_activity = 0.0
        latest_seen = max(last_activity, job_mtime)
        wall_elapsed = _jobs.time.time() - latest_seen
        if wall_elapsed < 0 or wall_elapsed > max(required_grace * 10.0, 3600.0):
            # Wall clock rolled back or jumped abnormally: fall back to monotonic elapsed since
            # the child was first observed dead instead of trusting wall-clock deltas.
            if (now_mono - first_seen) < required_grace:
                return job
        elif wall_elapsed < required_grace:
            return job

    finished = _jobs.time.time()
    # Atomic read-check-write under per-job interprocess lock: only overwrite if disk status is still 'running'.
    with interprocess_file_lock(_jobs._job_lock_path(jid, data_dir), timeout_sec=10.0) as acquired:
        if not acquired:
            return job
        path = _jobs._job_path(jid, data_dir)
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
        _jobs._backfill_job_from_log_and_worktree(latest, parse_usage=True, refresh_changes=True)
        wt_raw = latest.get("worktree_path")
        wt_exists = bool(wt_raw and Path(str(wt_raw)).exists())
        latest["has_recoverable_changes"] = bool(latest.get("changed_files") and wt_exists)
        if not latest.get("summary") and latest.get("log_path"):
            try:
                tail = _jobs.read_log_tail(Path(str(latest["log_path"])), tail_chars=tail_chars)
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
    import server.jobs as _jobs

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

    started = _jobs.time.monotonic()
    jobs: dict[str, dict[str, Any]] = {jid: _jobs.load_job(jid, data_dir) for jid in ids}
    effective_timeout = _jobs._resolve_await_timeout(jobs, timeout_sec, data_dir=data_dir)
    dead_since: dict[str, float] = {}
    first_pass = True
    all_done = False
    any_done = False
    while True:
        now_mono = _jobs.time.monotonic()
        all_done = True
        any_done = False
        for jid in ids:
            job = jobs[jid] if first_pass else _jobs.load_job(jid, data_dir)
            if job.get("status") not in _jobs.TERMINAL_STATUSES:
                job = _jobs._try_reconcile_orphaned_job(
                    jid,
                    job,
                    dead_since,
                    now_mono,
                    safe_orphan_grace,
                    safe_tail,
                    data_dir,
                )
            jobs[jid] = job
            if job.get("status") in _jobs.TERMINAL_STATUSES:
                any_done = True
            else:
                all_done = False
        first_pass = False
        if any_done if any_mode else all_done:
            break
        elapsed = _jobs.time.monotonic() - started
        if elapsed >= effective_timeout:
            break
        _jobs.time.sleep(min(poll_interval_sec, max(0.01, effective_timeout - elapsed)))
    formatted = [_jobs._format_job_result(jobs[jid], tail_chars=safe_tail, data_dir=data_dir) for jid in ids]
    return {
        "jobs": formatted,
        "all_done": all_done,
        "any_done": any_done,
        "timed_out": not (any_done if any_mode else all_done),
        "effective_timeout_sec": effective_timeout,
        "elapsed_ms": int((_jobs.time.monotonic() - started) * 1000),
    }
