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

from server.adapters import build_command, select_backend
from server.config import (
    TurnoutError,
    atomic_write_json,
    build_child_env,
    get_data_dir,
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


def list_jobs(limit: int = 30, data_dir: Path | None = None) -> list[dict[str, Any]]:
    jdir = jobs_dir(data_dir)
    if not jdir.exists():
        return []
    items: list[dict[str, Any]] = []
    for p in jdir.glob("job_*.json"):
        try:
            items.append(json.loads(p.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            continue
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

    texts: list[str] = []
    session_id: str | None = None
    in_tok = out_tok = reason_tok = cache_read = cache_write = 0
    total_cost = 0.0
    saw_tokens = False
    saw_json = False

    for line in content.splitlines():
        stripped = line.strip()
        if not stripped.startswith("{"):
            continue
        try:
            evt = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if not isinstance(evt, dict):
            continue
        saw_json = True
        sid = evt.get("sessionID") or evt.get("session_id")
        if isinstance(sid, str) and sid:
            session_id = sid

        etype = evt.get("type")
        part = evt.get("part") if isinstance(evt.get("part"), dict) else {}

        if etype == "text" and isinstance(part.get("text"), str):
            texts.append(part["text"])
        elif etype in ("assistant", "message", "final") and isinstance(evt.get("text"), str):
            texts.append(evt["text"])

        tokens = part.get("tokens") if isinstance(part.get("tokens"), dict) else evt.get("tokens")
        if isinstance(tokens, dict):
            saw_tokens = True
            in_tok += int(tokens.get("input") or 0)
            out_tok += int(tokens.get("output") or 0)
            reason_tok += int(tokens.get("reasoning") or 0)
            cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
            cache_read += int(cache.get("read") or 0)
            cache_write += int(cache.get("write") or 0)
        if isinstance(part.get("cost"), (int, float)):
            total_cost += float(part["cost"])

    usage = None
    if saw_tokens:
        usage = {
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "reasoning_tokens": reason_tok,
            "cache_read_tokens": cache_read,
            "cache_write_tokens": cache_write,
            "total_tokens": in_tok + out_tok + reason_tok,
            "cost": round(total_cost, 6),
        }

    if texts:
        joined = "\n".join(t.strip() for t in texts if t.strip()).strip()
        if len(joined) > tail_chars:
            joined = "... [truncated]\n" + joined[-tail_chars:]
        return {"summary": joined, "session_id": session_id, "usage": usage}

    if saw_json and backend_type == "opencode":
        return {"summary": raw_tail, "session_id": session_id, "usage": usage}

    return {"summary": raw_tail, "session_id": session_id, "usage": usage}


def _format_job_result(job: dict[str, Any], tail_chars: int = 1500, data_dir: Path | None = None) -> dict[str, Any]:
    lpath = Path(job["log_path"])
    summary = job.get("summary") or ""
    if job["status"] == "running" or not summary:
        summary = read_log_tail(lpath, tail_chars=tail_chars)
    elif len(summary) > tail_chars:
        summary = summary[-tail_chars:]
    return {
        "job_id": job["job_id"],
        "status": job["status"],
        "backend": job.get("backend"),
        "model": job.get("model"),
        "mode": job.get("mode"),
        "worktree_path": job.get("worktree_path"),
        "session_id": job.get("session_id"),
        "exit_code": job.get("exit_code"),
        "duration_ms": job.get("duration_ms"),
        "usage": job.get("usage"),
        "changed_files": job.get("changed_files") or [],
        "summary": summary,
        "log_path": job.get("log_path"),
        "ctl_hint": f"turnoutctl watch {job['job_id']}",
        "warning": job.get("warning"),
        "error": job.get("error"),
        "can_apply": bool(job["status"] == "completed" and job.get("worktree_path")),
        "can_undo": bool(job["status"] == "applied"),
        "can_discard": bool(job["status"] in ("completed", "stopped", "failed", "timed_out") and job.get("worktree_path")),
    }


def start_job(
    cwd: str,
    prompt: str,
    backend: str = "auto",
    tier: str = "cheap",
    mode: str = "ro",
    use_worktree: bool = True,
    session_id: str | None = None,
    timeout_sec: int = 300,
    wait_sec: int = 10,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    ddir = data_dir or get_data_dir()
    cfg, _, _ = load_config(ddir)
    target_cwd = validate_cwd(cwd)

    timeout_sec = max(10, min(int(timeout_sec), 1800))
    wait_sec = max(0, min(int(wait_sec), 30))
    max_summary = int(cfg.get("limits", {}).get("max_summary_chars", 1500))

    bname, bcfg = select_backend(cfg, requested=backend)
    plan = build_command(bname, bcfg, prompt=prompt, tier=tier, mode=mode, session_id=session_id)

    job_id = new_job_id()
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
        "cwd": str(target_cwd),
        "run_cwd": str(run_cwd),
        "repo_root": str(repo_root) if repo_root else None,
        "base_commit": base_commit,
        "worktree_path": str(wt_path) if wt_path else None,
        "session_id": session_id,
        "timeout_sec": timeout_sec,
        "created_at": started,
        "finished_at": None,
        "duration_ms": None,
        "exit_code": None,
        "changed_files": [],
        "summary": "",
        "log_path": str(lpath),
        "warning": None,
        "error": None,
        "pid": None,
    }
    save_job(job, ddir)

    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    env = build_child_env(bcfg, data_dir=ddir)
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

    def _pump_stdout() -> None:
        assert proc.stdout is not None
        try:
            with lpath.open("a", encoding="utf-8", newline="\n") as log_fh:
                for raw_line in iter(proc.stdout.readline, b""):
                    text = redact_secrets(raw_line.decode("utf-8", errors="replace"))
                    log_fh.write(text)
                    log_fh.flush()
        finally:
            try:
                proc.stdout.close()
            except OSError:
                pass

    def _monitor() -> None:
        reader = threading.Thread(target=_pump_stdout, daemon=True)
        reader.start()
        timed_out = False
        try:
            exit_code = proc.wait(timeout=timeout_sec)
        except subprocess.TimeoutExpired:
            timed_out = True
            terminate_process_tree(proc)
            exit_code = proc.poll()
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

        parsed = parse_ndjson_summary(lpath, backend_type=plan.backend_type, tail_chars=max_summary)

        if stopped:
            current["status"] = "stopped"
        elif timed_out:
            current["status"] = "timed_out"
            current["error"] = {"code": "TIMEOUT", "message": f"任务超过 {timeout_sec}s 已强杀回收。"}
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
        save_job(current, ddir)
        with _LOCK:
            _MONITOR_THREADS.pop(job_id, None)

    monitor_thread = threading.Thread(target=_monitor, daemon=True)
    with _LOCK:
        _MONITOR_THREADS[job_id] = monitor_thread
    monitor_thread.start()

    if wait_sec > 0:
        deadline = time.monotonic() + wait_sec
        while time.monotonic() < deadline:
            cur = load_job(job_id, ddir)
            if cur["status"] != "running":
                return _format_job_result(cur, tail_chars=max_summary, data_dir=ddir)
            time.sleep(0.05)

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
    if job["status"] != "completed" or not job.get("worktree_path") or not job.get("repo_root"):
        raise TurnoutError("INVALID_STATE", f"任务 {job_id} 状态为 {job['status']}，不允许合入。")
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
    job["snapshot_path"] = res.get("snapshot_path")
    save_job(job, data_dir)
    return {"job_id": job_id, "status": "applied", **res}


def undo_job(job_id: str, force: bool = False, data_dir: Path | None = None) -> dict[str, Any]:
    job = load_job(job_id, data_dir)
    if job["status"] != "applied":
        raise TurnoutError("INVALID_STATE", f"任务 {job_id} 状态为 {job['status']}，无法撤回。")
    res = undo_snapshot(job_id, force=force, data_dir=data_dir)
    job["status"] = "reverted"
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
