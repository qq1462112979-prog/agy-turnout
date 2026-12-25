"""Deterministic verification primitives for acceptance checks (stdlib only)."""

from __future__ import annotations

import os
import posixpath
import re
import subprocess
import time
from pathlib import Path
from typing import Any

MAX_VERIFY_OUTPUT_CHARS = 4000
_LINE_RANGE_RE = re.compile(r":\d+(?:-\d+)?$")
_WIN_ABS_DRIVE_RE = re.compile(r"^[A-Za-z]:/")


def _path_key(path: str) -> str:
    return path.casefold() if os.name == "nt" else path


def _clean_rel_path(raw: Any, repo_root_norm: str | None = None) -> str | None:
    if not isinstance(raw, str):
        return None
    text = _LINE_RANGE_RE.sub("", raw.strip().replace("\\", "/")).strip()
    if not text:
        return None
    is_dir = text.endswith("/")
    is_abs = text.startswith("/") or bool(_WIN_ABS_DRIVE_RE.match(text))
    if is_abs:
        if repo_root_norm is None:
            return None
        try:
            cand = posixpath.normpath(text)
        except Exception:
            return None
        root_key = _path_key(repo_root_norm)
        cand_key = _path_key(cand)
        if cand_key == root_key:
            return "."
        if cand_key.startswith(root_key + "/"):
            normalized = posixpath.normpath(cand[len(repo_root_norm) + 1 :])
        else:
            return None
    else:
        while text.startswith("./"):
            text = text[2:].strip()
        if not text:
            return None
        try:
            normalized = posixpath.normpath(text)
        except Exception:
            return None
    if normalized == ".":
        return "."
    while normalized.startswith("./"):
        normalized = normalized[2:]
    if not normalized or normalized == ".." or normalized.startswith("../") or normalized.startswith("/"):
        return None
    if is_dir and not normalized.endswith("/"):
        normalized += "/"
    return normalized


def normalize_file_allowlist(
    files: list[str] | None,
    repo_root: str | None = None,
) -> list[str]:
    """Normalize allowlist paths: strip :line ranges, use '/', resolve repo-local abs paths, dedupe."""
    if files is None:
        return []
    if isinstance(files, str):
        items: list[Any] = [files]
    elif isinstance(files, (list, tuple, set)):
        items = list(files)
    else:
        return []

    root_norm: str | None = None
    if repo_root is not None and str(repo_root).strip():
        try:
            root_norm = posixpath.normpath(str(repo_root).replace("\\", "/").rstrip("/"))
        except Exception:
            root_norm = None

    cleaned: list[str] = []
    seen: set[str] = set()
    for item in items:
        value = _clean_rel_path(item, root_norm)
        if value is None:
            continue
        key = _path_key(value.rstrip("/") or ".")
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(value)
    return cleaned


def check_out_of_scope(
    changed_files: list[dict[str, Any]] | list[str] | None,
    allowlist: list[str] | None,
    repo_root: str | None = None,
) -> list[str]:
    """Return sorted changed paths not covered by exact entries or directory prefixes.

    Empty/None allowlist or '.' means unrestricted. A non-empty allowlist whose entries
    all normalize to invalid/external paths fails closed (marks all changed files out of scope).
    """
    if allowlist is None:
        return []
    if isinstance(allowlist, str):
        if not allowlist.strip():
            return []
    elif isinstance(allowlist, (list, tuple, set)):
        if len(allowlist) == 0:
            return []

    patterns = normalize_file_allowlist(allowlist, repo_root=repo_root)
    allowed_keys = [_path_key(entry.rstrip("/") or ".") for entry in patterns]
    if "." in allowed_keys:
        return []

    out_of_scope: list[str] = []
    seen: set[str] = set()
    for item in changed_files or []:
        raw: Any = item.get("path") if isinstance(item, dict) else item
        if not isinstance(raw, str) or not raw.strip():
            continue
        cleaned = _clean_rel_path(raw)
        if cleaned is None or cleaned == ".":
            continue
        rel = cleaned.rstrip("/")
        rel_key = _path_key(rel)
        if allowed_keys:
            in_scope = any(
                rel_key == ak or rel_key.startswith(ak + "/")
                for ak in allowed_keys
            )
            if in_scope:
                continue
        if rel_key not in seen:
            seen.add(rel_key)
            out_of_scope.append(rel)
    return sorted(out_of_scope)


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _truncate_tail(text: str, max_chars: int = MAX_VERIFY_OUTPUT_CHARS) -> str:
    if len(text) <= max_chars:
        return text
    return text[-max_chars:]


def run_verify_command(worktree_dir: Path, command: str, timeout_sec: int = 180) -> dict[str, Any]:
    """Run a deterministic verification command (shell=False) inside worktree_dir."""
    started = time.monotonic()
    if not isinstance(command, str) or not command.strip():
        return {
            "command": command if isinstance(command, str) else "",
            "exit_code": None,
            "passed": False,
            "output": "empty verify command",
            "timed_out": False,
            "duration_ms": 0,
        }

    if os.name == "nt":
        argv = ["cmd.exe", "/d", "/s", "/c", command]
    else:
        argv = ["/bin/sh", "-c", command]

    try:
        timeout = float(timeout_sec)
    except (TypeError, ValueError):
        timeout = 180.0
    if timeout <= 0:
        timeout = 0.05

    output = ""
    exit_code: int | None = None
    timed_out = False
    proc: subprocess.Popen[str] | None = None
    try:
        env = dict(os.environ)
        env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
        from server.config import hidden_window_creationflags

        creationflags = hidden_window_creationflags(
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            if os.name == "nt"
            else 0
        )
        proc = subprocess.Popen(
            argv,
            cwd=str(Path(worktree_dir)),
            shell=False,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            start_new_session=(os.name != "nt"),
            creationflags=creationflags,
        )
        try:
            stdout_data, _ = proc.communicate(timeout=timeout)
            exit_code = proc.returncode
            output = _as_text(stdout_data)
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            partial = getattr(exc, "stdout", None)
            if partial is None:
                partial = getattr(exc, "output", None)
            output = _as_text(partial)
            from server.job_process import terminate_process_tree

            terminate_process_tree(proc)
            try:
                rest, _ = proc.communicate(timeout=5)
                if rest:
                    output += _as_text(rest)
            except (subprocess.TimeoutExpired, OSError, ValueError):
                pass
    except (OSError, ValueError) as exc:
        output = f"{type(exc).__name__}: {exc}"
    finally:
        if proc is not None and proc.stdout is not None:
            try:
                proc.stdout.close()
            except OSError:
                pass

    duration_ms = max(0, int(round((time.monotonic() - started) * 1000)))
    return {
        "command": command,
        "exit_code": exit_code,
        "passed": bool(not timed_out and exit_code == 0),
        "output": _truncate_tail(output, MAX_VERIFY_OUTPUT_CHARS),
        "timed_out": timed_out,
        "duration_ms": duration_ms,
    }
