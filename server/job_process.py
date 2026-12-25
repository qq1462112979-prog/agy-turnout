"""OS process-tree & Windows handle utilities for background jobs."""

from __future__ import annotations

import os
import signal
import sys
from pathlib import Path
from typing import Any


def terminate_process_tree(proc: Any, grace_sec: float = 3.0) -> None:
    import server.jobs as _jobs

    if proc.poll() is not None:
        return
    if sys.platform == "win32":
        from server.config import hidden_window_creationflags

        _jobs.subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            capture_output=True,
            shell=False,
            check=False,
            creationflags=hidden_window_creationflags(),
        )
        try:
            proc.wait(timeout=grace_sec)
        except _jobs.subprocess.TimeoutExpired:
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
    deadline = _jobs.time.monotonic() + grace_sec
    while _jobs.time.monotonic() < deadline:
        if proc.poll() is not None:
            return
        _jobs.time.sleep(0.05)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, OSError):
        pass


def _terminate_external_process(pid: Any, grace_sec: float = 1.0) -> None:
    """Best-effort process-tree kill for a job whose monitor runs in another process."""
    import server.jobs as _jobs

    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return
    if sys.platform == "win32":
        from server.config import hidden_window_creationflags

        _jobs.subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            shell=False,
            check=False,
            creationflags=hidden_window_creationflags(),
        )
        return
    pgid: int | None = None
    try:
        pgid = os.getpgid(pid)
    except (ProcessLookupError, OSError):
        pgid = None
    group_id = pgid if pgid is not None and pgid > 0 and pgid != os.getpgrp() else None
    try:
        if group_id is not None:
            os.killpg(group_id, signal.SIGTERM)
        else:
            os.kill(pid, signal.SIGTERM)
    except (ProcessLookupError, OSError):
        return
    wait_sec = max(0.5, min(float(grace_sec), 1.5))
    deadline = _jobs.time.monotonic() + wait_sec
    while _jobs.time.monotonic() < deadline:
        if not _jobs._is_pid_alive(pid):
            return
        _jobs.time.sleep(0.05)
    try:
        if group_id is not None:
            os.killpg(group_id, signal.SIGKILL)
        else:
            os.kill(pid, signal.SIGKILL)
    except (ProcessLookupError, OSError):
        pass


def _open_process_handle(pid: int) -> Any | None:
    """Open a Windows process handle allowing liveness + exact exit-code queries."""
    if sys.platform != "win32":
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
    if handle is None or sys.platform != "win32":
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
    if handle is None or sys.platform != "win32":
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


def _is_pid_alive(pid: int | None) -> bool:
    """Return True if OS process `pid` is still running (cross-platform, zero subprocess)."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if sys.platform == "win32":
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


def _cleanup_plan_files(plan: Any) -> None:
    for temp_file in getattr(plan, "cleanup_files", None) or []:
        try:
            Path(temp_file).unlink(missing_ok=True)
        except OSError:
            pass
