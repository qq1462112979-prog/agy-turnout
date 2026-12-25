"""Cross-platform interprocess file locking and retry-safe file reads.

Zero third-party dependencies. Uses an in-process per-path ``threading.RLock``
combined with a same-thread reentry counter to avoid Windows ``msvcrt.locking``
self-deadlock, plus an OS-level file lock (``msvcrt.locking`` on Windows,
``fcntl.flock`` on POSIX).
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

_LOCK_CONTENTION_ERRNOS = frozenset(
    {
        errno.EACCES,
        errno.EAGAIN,
        errno.EWOULDBLOCK,
        errno.EDEADLK,
    }
)
_WINDOWS_SHARING_ERRORS = (5, 32)
_WINDOWS_LOCK_VIOLATION_WINERRORS = (33, 36)


class _LockEntry:
    __slots__ = ("rlock", "depths")

    def __init__(self) -> None:
        self.rlock = threading.RLock()
        self.depths: dict[int, int] = {}


_REGISTRY_GUARD = threading.Lock()
_REGISTRY: dict[str, _LockEntry] = {}


def _get_lock_entry(resolved: Path) -> _LockEntry:
    key = str(resolved)
    with _REGISTRY_GUARD:
        entry = _REGISTRY.get(key)
        if entry is None:
            entry = _LockEntry()
            _REGISTRY[key] = entry
        return entry


def _acquire_thread_lock(entry: _LockEntry, deadline: float) -> bool:
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return entry.rlock.acquire(blocking=False)
        if entry.rlock.acquire(timeout=remaining):
            return True


def _is_lock_contention(exc: OSError) -> bool:
    if exc.errno in _LOCK_CONTENTION_ERRNOS:
        return True
    return getattr(exc, "winerror", None) in _WINDOWS_LOCK_VIOLATION_WINERRORS


def _try_os_lock(handle: Any) -> bool:
    try:
        if sys.platform == "win32":
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError as exc:
        if _is_lock_contention(exc):
            return False
        raise


def _release_os_lock(handle: Any) -> None:
    if sys.platform == "win32":
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextmanager
def interprocess_file_lock(
    lock_path: Path,
    *,
    timeout_sec: float = 10.0,
    poll_interval: float = 0.02,
) -> Iterator[bool]:
    """Try to acquire an interprocess lock on ``lock_path``.

    Yields ``True`` when the lock is held, or ``False`` if acquisition timed out
    (in which case no lock is held and the lock file content is untouched).
    """
    resolved = lock_path.resolve()
    entry = _get_lock_entry(resolved)
    deadline = time.monotonic() + max(0.0, timeout_sec)

    if not _acquire_thread_lock(entry, deadline):
        yield False
        return

    tid = threading.get_ident()
    try:
        depth = entry.depths.get(tid, 0)
        if depth > 0:
            # Same-thread reentry: keep the existing OS lock, only bump depth.
            entry.depths[tid] = depth + 1
            try:
                yield True
            finally:
                entry.depths[tid] -= 1
                if entry.depths[tid] <= 0:
                    del entry.depths[tid]
            return

        lock_path.parent.mkdir(parents=True, exist_ok=True)
        # Binary mode: the lock byte must not undergo text newline translation.
        handle = open(lock_path, "a+b")
        try:
            if sys.platform == "win32":
                handle.seek(0, os.SEEK_END)
                if handle.tell() == 0:
                    handle.write(b"\0")
                    handle.flush()

            acquired = False
            while True:
                if _try_os_lock(handle):
                    acquired = True
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(max(poll_interval, 0.0), remaining))

            if not acquired:
                yield False
                return

            entry.depths[tid] = 1
            try:
                yield True
            finally:
                entry.depths.pop(tid, None)
                _release_os_lock(handle)
        finally:
            handle.close()
    finally:
        entry.rlock.release()


@contextmanager
def require_file_lock(
    lock_path: Path,
    *,
    timeout_sec: float = 10.0,
    poll_interval: float = 0.02,
    error_code: str = "LOCK_TIMEOUT",
    resource_label: str = "",
) -> Iterator[None]:
    """Acquire an interprocess lock or raise ``TurnoutError`` on timeout."""
    with interprocess_file_lock(
        lock_path,
        timeout_sec=timeout_sec,
        poll_interval=poll_interval,
    ) as acquired:
        if not acquired:
            # Lazy import avoids a circular dependency with server.config.
            from server.config import TurnoutError

            label = resource_label or str(lock_path)
            raise TurnoutError(
                error_code,
                f"Timed out waiting for lock on {label}",
                {
                    "lock_path": str(lock_path),
                    "resource": resource_label,
                    "timeout_sec": timeout_sec,
                },
            )
        yield


def repo_lock_path(data_dir: Path, repo_root: Path) -> Path:
    """Return a stable lock path for ``repo_root`` under ``data_dir/locks``."""
    normalized = os.path.normcase(str(Path(repo_root).resolve()))
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
    return Path(data_dir) / "locks" / f"repo_{digest}.lock"


def _is_transient_read_error(exc: OSError) -> bool:
    if isinstance(exc, PermissionError):
        return True
    return getattr(exc, "winerror", None) in _WINDOWS_SHARING_ERRORS


def read_text_with_retry(
    path: Path,
    *,
    encoding: str = "utf-8",
    retries: int = 8,
    base_delay: float = 0.015,
) -> str:
    """Read a text file, retrying transient Windows sharing violations."""
    if retries < 0:
        raise ValueError("retries must be >= 0")
    target = Path(path)
    attempt = 0
    while True:
        try:
            return target.read_text(encoding=encoding)
        except OSError as exc:
            if not _is_transient_read_error(exc) or attempt >= retries:
                raise
            time.sleep(base_delay * (2**attempt))
            attempt += 1


def read_json_with_retry(
    path: Path,
    *,
    retries: int = 8,
    base_delay: float = 0.015,
) -> Any:
    """Read and parse a UTF-8 JSON file with transient-error retries."""
    return json.loads(read_text_with_retry(path, retries=retries, base_delay=base_delay))
