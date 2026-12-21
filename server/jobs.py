"""Async job execution, process-tree termination, log redaction, and retention cleanup."""

from __future__ import annotations

import json
import os
import re
import secrets
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from server.adapters import build_command, parse_backend_output, resolve_route, select_backend
from server.config import (
    DEFAULT_HEADLESS_PREAMBLE,
    DEFAULT_MAX_RECURSION_DEPTH,
    HEADLESS_WORKER_PREAMBLE,
    TurnoutError,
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

_ACTIVE_PROCS: dict[str, subprocess.Popen[Any]] = {}
_MONITOR_THREADS: dict[str, threading.Thread] = {}
_STOP_REQUESTED: set[str] = set()
_LOCK = threading.Lock()
_JOB_IO_LOCK = threading.Lock()


def _job_path(job_id: str, data_dir: Path | None = None) -> Path:
    return jobs_dir(data_dir) / f"{validate_job_id(job_id)}.json"


def _log_path(job_id: str, data_dir: Path | None = None) -> Path:
    return logs_dir(data_dir) / f"{validate_job_id(job_id)}.log"


def new_job_id() -> str:
    return f"job_{int(time.time())}_{secrets.token_hex(4)}"


def _sanitize_conversation_id(raw: str | None) -> str | None:
    if not isinstance(raw, str):
        return None
    clean = re.sub(r"\s+", "_", raw.strip())
    return clean[:128] if clean else None


def _find_latest_job_by_session(session_id: str, data_dir: Path) -> dict[str, Any] | None:
    jdir = jobs_dir(data_dir)
    if not jdir.exists():
        return None
    latest: dict[str, Any] | None = None
    latest_created = float("-inf")
    with _JOB_IO_LOCK:
        for p in jdir.glob("job_*.json"):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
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
        return json.loads(path.read_text(encoding="utf-8"))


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
            job = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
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
        return {"job_id": job_id, "offset": 0, "next_offset": 0, "size": 0, "chunk": "", "status": job["status"]}
    size = lpath.stat().st_size
    safe_offset = max(0, min(int(offset), size))
    safe_limit = max(1024, min(int(limit_bytes), 262144))
    with lpath.open("rb") as fh:
        fh.seek(safe_offset)
        raw = fh.read(safe_limit)
    return {
        "job_id": job_id,
        "offset": safe_offset,
        "next_offset": safe_offset + len(raw),
        "size": size,
        "eof": (safe_offset + len(raw)) >= size,
        "chunk": raw.decode("utf-8", errors="replace"),
        "status": job["status"],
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
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except (ProcessLookupError, OSError):
        return
    deadline = time.monotonic() + grace_sec
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.05)
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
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


def _format_job_result(job: dict[str, Any], tail_chars: int = 1500, data_dir: Path | None = None) -> dict[str, Any]:
    lpath = Path(job["log_path"])
    summary = job.get("summary") or ""
    if job["status"] == "running" or not summary:
        summary = read_log_tail(lpath, tail_chars=tail_chars)
    elif len(summary) > tail_chars:
        summary = summary[-tail_chars:]
    wt_exists = bool(job.get("worktree_path") and Path(str(job["worktree_path"])).exists())
    has_changes = bool(job.get("changed_files"))
    partial_changes = bool(job["status"] in ("timed_out", "stopped") and wt_exists and has_changes)
    can_apply = bool(wt_exists and (job["status"] in ("completed", "reverted") or partial_changes))
    return {
        "job_id": job["job_id"],
        "status": job["status"],
        "backend": job.get("backend"),
        "model": job.get("model"),
        "mode": job.get("mode"),
        "prompt_preview": job.get("prompt_preview") or "",
        "worktree_path": job.get("worktree_path"),
        "session_id": job.get("session_id"),
        "conversation_id": job.get("conversation_id"),
        "repo_root": job.get("repo_root"),
        "created_at": job.get("created_at"),
        "finished_at": job.get("finished_at"),
        "exit_code": job.get("exit_code"),
        "duration_ms": job.get("duration_ms"),
        "usage": job.get("usage"),
        "changed_files": job.get("changed_files") or [],
        "summary": summary,
        "log_path": job.get("log_path"),
        "ctl_hint": f"turnoutctl watch {job['job_id']}",
        "warning": job.get("warning"),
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
    timeout_sec = max(1, min(int(timeout_sec), 1800))
    if idle_timeout_sec is None:
        idle_timeout_sec = int(limits.get("idle_timeout_sec", 90))
    if int(idle_timeout_sec) <= 0:
        idle_timeout_sec = 0
    else:
        idle_timeout_sec = max(1, min(int(idle_timeout_sec), 600))
    max_steps = max(0, int(limits.get("max_steps", 0)))
    wait_sec = max(0, min(int(wait_sec), 30))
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
            elif prior.get("status") == "applied" and prior.get("changed_files"):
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
    effective_prompt = (
        f"{HEADLESS_WORKER_PREAMBLE}\n\n{prompt}"
        if (use_preamble and not session_id and not prompt.lstrip().startswith("[Turnout Headless Worker]"))
        else prompt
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
    run_cwd = target_cwd

    if mode == "rw" and use_worktree:
        wt_path, repo_root, base_commit = create_worktree(job_id, target_cwd, data_dir=ddir)
        run_cwd = wt_path

    ro_pre_dirty: list[str] | None = None
    if mode == "ro":
        try:
            rr = detect_repo_root(target_cwd)
            ro_pre_dirty = has_uncommitted_changes(rr)
            repo_root = rr
        except TurnoutError:
            ro_pre_dirty = None

    lpath = _log_path(job_id, ddir)
    lpath.parent.mkdir(parents=True, exist_ok=True)
    lpath.write_text("", encoding="utf-8")

    started = time.time()
    job: dict[str, Any] = {
        "job_id": job_id,
        "status": "running",
        "backend": plan.backend,
        "backend_type": plan.backend_type,
        "model": plan.model,
        "mode": mode,
        "prompt_preview": _make_prompt_preview(prompt),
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
        "auto_applied": False,
        "error": None,
        "pid": None,
    }
    save_job(job, ddir)

    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    env = build_child_env(bcfg, data_dir=ddir, backend_name=str(job.get("backend") or ""))
    use_stdin_pipe = plan.stdin_text is not None

    try:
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
    except OSError as exc:
        job["status"] = "failed"
        job["error"] = {"code": "ADAPTER_ERROR", "message": f"启动外部 CLI 失败：{exc}"}
        job["finished_at"] = time.time()
        save_job(job, ddir)
        raise TurnoutError("ADAPTER_ERROR", f"启动外部 CLI 失败：{exc}") from exc

    if use_stdin_pipe and proc.stdin is not None:
        try:
            proc.stdin.write((plan.stdin_text or "").encode("utf-8"))
            proc.stdin.flush()
        except OSError:
            pass
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    job["pid"] = proc.pid
    save_job(job, ddir)
    with _LOCK:
        _ACTIVE_PROCS[job_id] = proc

    last_activity_mono = [time.monotonic()]
    last_activity_wall = [started]
    steps_count = [0]
    last_flush_mono = [time.monotonic()]

    def _inspect_stream_line(text: str) -> bool:
        line = text.strip()
        if line.startswith("{"):
            try:
                obj = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                return False
            if isinstance(obj, dict):
                ev_type = str(obj.get("type") or "")
                return ev_type in ("step_finish", "step_end", "turn_end")
        return False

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
                    if _inspect_stream_line(text):
                        steps_count[0] += 1
                    if now_mono - last_flush_mono[0] >= 1.5:
                        last_flush_mono[0] = now_mono
                        try:
                            cur = load_job(job_id, ddir)
                        except TurnoutError:
                            cur = None
                        if cur is not None and cur.get("status") == "running":
                            cur["steps_count"] = steps_count[0]
                            cur["last_activity_at"] = last_activity_wall[0]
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
        exit_code: int | None = None
        while True:
            rc = proc.poll()
            if rc is not None:
                exit_code = rc
                break
            now_mono = time.monotonic()
            if (now_mono - start_mono) >= timeout_sec:
                timed_out = True
                timeout_reason = "hard"
                terminate_process_tree(proc)
                exit_code = proc.poll()
                break
            if idle_timeout_sec > 0 and (now_mono - last_activity_mono[0]) >= idle_timeout_sec:
                timed_out = True
                timeout_reason = "idle"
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
        current = load_job(job_id, ddir)
        current["exit_code"] = exit_code
        current["finished_at"] = finished
        current["duration_ms"] = int((finished - started) * 1000)
        current["steps_count"] = steps_count[0]
        current["last_activity_at"] = last_activity_wall[0]
        current["timeout_reason"] = timeout_reason

        parsed = parse_ndjson_summary(lpath, backend_type=plan.backend_type, tail_chars=max_summary)

        if stopped:
            current["status"] = "stopped"
        elif timed_out:
            current["status"] = "timed_out"
            if timeout_reason == "idle":
                current["error"] = {"code": "TIMEOUT", "message": f"子代理连续 {idle_timeout_sec}s 无任何输出（疑似卡死），已自动终止回收。"}
            elif timeout_reason == "max_steps":
                current["error"] = {"code": "TIMEOUT", "message": f"子代理执行步数达到上限 {max_steps} 步（疑似陷入循环），已自动终止回收。"}
            else:
                current["error"] = {"code": "TIMEOUT", "message": f"任务超过总时长上限 {timeout_sec}s，已自动终止回收。"}
        elif exit_code == 0:
            current["status"] = "completed"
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
                current["changed_files"] = [item["path"] for item in get_changed_files(wt_path)]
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
            current["usage"] = parsed["usage"]
        try:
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
                        apply_res = apply_worktree_changes(
                            job_id=job_id,
                            repo_root=repo_root,
                            worktree_path=wt_path,
                            base_commit=str(base_commit or ""),
                            force=False,
                            max_file_bytes=max_snap,
                            data_dir=ddir,
                        )
                        current["status"] = "applied"
                        current["applied_at"] = time.time()
                        current["auto_applied"] = True
                        current["snapshot_path"] = apply_res.get("snapshot_path")
                    except TurnoutError as exc:
                        current["status"] = "completed"
                        warn_msg = f"自动合入已跳过（{exc.code}：{exc.message}），请在面板审阅后手动应用。"
                        if current.get("warning"):
                            current["warning"] = f"{current['warning']}；{warn_msg}"
                        else:
                            current["warning"] = warn_msg
        finally:
            save_job(current, ddir)
            for temp_file in plan.cleanup_files:
                try:
                    Path(temp_file).unlink(missing_ok=True)
                except OSError:
                    pass
            with _LOCK:
                _MONITOR_THREADS.pop(job_id, None)

    monitor_thread = threading.Thread(target=_monitor, daemon=True)
    with _LOCK:
        _MONITOR_THREADS[job_id] = monitor_thread
    monitor_thread.start()

    if wait_sec > 0:
        monitor_thread.join(timeout=wait_sec)

    return _format_job_result(load_job(job_id, ddir), tail_chars=max_summary, data_dir=ddir)


def get_job_status(job_id: str, tail_chars: int = 1500, data_dir: Path | None = None) -> dict[str, Any]:
    safe_tail = max(100, min(int(tail_chars), 4000))
    job = load_job(job_id, data_dir)
    return _format_job_result(job, tail_chars=safe_tail, data_dir=data_dir)


def stop_job(job_id: str, data_dir: Path | None = None) -> dict[str, Any]:
    job = load_job(job_id, data_dir)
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
    elif job.get("pid"):
        # Best-effort external process-tree kill when invoked from turnoutctl CLI
        pid = int(job["pid"])
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, shell=False, check=False)
        else:
            try:
                os.killpg(os.getpgid(pid), signal.SIGTERM)
            except OSError:
                pass
        job["status"] = "stopped"
        job["finished_at"] = time.time()
        save_job(job, data_dir)
    return get_job_status(job_id, data_dir=data_dir)


def diff_job(job_id: str, data_dir: Path | None = None) -> dict[str, Any]:
    cfg, _, _ = load_config(data_dir)
    job = load_job(job_id, data_dir)
    wt = job.get("worktree_path")
    if not wt:
        raise TurnoutError("INVALID_STATE", f"任务 {job_id} 没有关联的 Git Worktree。")
    max_bytes = int(cfg.get("limits", {}).get("max_diff_ui_bytes", 262144))
    return generate_diff(Path(wt), max_bytes=max_bytes)


def apply_job(job_id: str, force: bool = False, data_dir: Path | None = None) -> dict[str, Any]:
    cfg, _, _ = load_config(data_dir)
    job = load_job(job_id, data_dir)
    if job["status"] not in ("completed", "reverted", "timed_out", "stopped"):
        raise TurnoutError("INVALID_STATE", f"任务 {job_id} 状态为 {job['status']}，不允许合入。")
    if job["status"] in ("timed_out", "stopped") and not bool(job.get("changed_files")):
        raise TurnoutError("INVALID_STATE", f"任务 {job_id} 状态为 {job['status']}，不允许合入。")
    if not job.get("worktree_path") or not job.get("repo_root"):
        raise TurnoutError("INVALID_STATE", f"任务 {job_id} 状态为 {job['status']}，不允许合入。")
    if not Path(str(job["worktree_path"])).exists():
        raise TurnoutError("INVALID_STATE", f"任务 {job_id} 关联的隔离工作树已不存在，无法重新应用。")
    max_snap = int(cfg.get("limits", {}).get("max_snapshot_file_bytes", 10485760))
    res = apply_worktree_changes(
        job_id=job_id,
        repo_root=Path(job["repo_root"]),
        worktree_path=Path(job["worktree_path"]),
        base_commit=str(job.get("base_commit") or ""),
        force=force,
        max_file_bytes=max_snap,
        data_dir=data_dir,
    )
    job["status"] = "applied"
    job["applied_at"] = time.time()
    job["snapshot_path"] = res.get("snapshot_path")
    save_job(job, data_dir)
    return {"job_id": job_id, "status": "applied", **res}


def undo_job(job_id: str, force: bool = False, data_dir: Path | None = None) -> dict[str, Any]:
    job = load_job(job_id, data_dir)
    if job["status"] != "applied":
        raise TurnoutError("INVALID_STATE", f"任务 {job_id} 状态为 {job['status']}，无法撤回。")
    res = undo_snapshot(job_id, force=force, data_dir=data_dir)
    job["status"] = "reverted"
    job["reverted_at"] = time.time()
    save_job(job, data_dir)
    return {"job_id": job_id, "status": "reverted", **res}


def discard_job(job_id: str, data_dir: Path | None = None) -> dict[str, Any]:
    job = load_job(job_id, data_dir)
    if job["status"] == "running":
        raise TurnoutError("INVALID_STATE", "运行中的任务请先执行 stop。")
    wt = job.get("worktree_path")
    rr = job.get("repo_root")
    if wt:
        remove_worktree(Path(rr) if rr else Path(wt).parent, Path(wt))
    job["status"] = "discarded"
    job["worktree_path"] = None
    save_job(job, data_dir)
    return {"job_id": job_id, "status": "discarded"}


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
