"""Git Worktree isolation, status inspection, diff generation, and cleanup."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

from server.config import TurnoutError, worktrees_dir


def _run_git(cwd: Path, args: list[str], check: bool = True, text: bool = True) -> subprocess.CompletedProcess[Any]:
    cmd = ["git", *args]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=text,
            encoding="utf-8" if text else None,
            errors="replace" if text else None,
            shell=False,
            check=False,
        )
    except OSError as exc:
        raise TurnoutError("WORKTREE_ERROR", f"执行 git 失败：{exc}") from exc
    if check and proc.returncode != 0:
        err = proc.stderr if isinstance(proc.stderr, str) else proc.stderr.decode("utf-8", errors="replace")
        raise TurnoutError("WORKTREE_ERROR", f"git {' '.join(args)} 失败：{err.strip()}")
    return proc


def detect_repo_root(cwd: Path) -> Path:
    proc = _run_git(cwd, ["rev-parse", "--show-toplevel"], check=False)
    if proc.returncode != 0:
        raise TurnoutError("WORKTREE_ERROR", f"目标目录不是 Git 仓库：{cwd}")
    return Path(proc.stdout.strip()).resolve()


def get_head_commit(repo_root: Path) -> str:
    proc = _run_git(repo_root, ["rev-parse", "HEAD"], check=False)
    if proc.returncode != 0:
        raise TurnoutError("WORKTREE_ERROR", f"仓库尚无初始提交（无法创建 Worktree）：{repo_root}")
    return proc.stdout.strip()


def create_worktree(job_id: str, cwd: Path, data_dir: Path | None = None) -> tuple[Path, Path, str]:
    """Create a detached Git Worktree at current HEAD. Returns (worktree_path, repo_root, base_commit)."""
    repo_root = detect_repo_root(cwd)
    base_commit = get_head_commit(repo_root)
    wt_root = worktrees_dir(data_dir)
    wt_root.mkdir(parents=True, exist_ok=True)
    wt_path = (wt_root / job_id).resolve()
    if wt_path.exists():
        raise TurnoutError("WORKTREE_ERROR", f"Worktree 目录已存在：{wt_path}")
    _run_git(repo_root, ["worktree", "add", "--detach", str(wt_path), base_commit], check=True)
    return wt_path, repo_root, base_commit


def _parse_porcelain_z(raw: bytes) -> dict[str, str]:
    """Parse `git status --porcelain=v1 -z -uall` output into {relpath: status_code}."""
    entries: dict[str, str] = {}
    tokens = raw.split(b"\x00")
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        idx += 1
        if not tok:
            continue
        decoded = tok.decode("utf-8", errors="surrogateescape")
        if len(decoded) < 4:
            continue
        xy = decoded[:2]
        rel = decoded[3:].replace("\\", "/")
        if "R" in xy or "C" in xy:
            if idx < len(tokens) and tokens[idx]:
                old_rel = tokens[idx].decode("utf-8", errors="surrogateescape").replace("\\", "/")
                idx += 1
                if "R" in xy:
                    entries[old_rel] = "D"
            entries[rel] = "A"
        else:
            entries[rel] = xy
    return entries


def get_changed_files(worktree_path: Path) -> list[dict[str, str]]:
    """List modified/created/deleted files inside a worktree relative to its HEAD."""
    proc = _run_git(worktree_path, ["status", "--porcelain=v1", "-z", "-uall"], check=True, text=False)
    parsed = _parse_porcelain_z(proc.stdout)
    items: list[dict[str, str]] = []
    for rel, code in sorted(parsed.items()):
        if code == "??" or ("A" in code and "D" not in code):
            op = "created"
        elif "D" in code:
            op = "deleted"
        else:
            op = "modified"
        items.append({"path": rel, "status": code, "op": op})
    return items


def has_uncommitted_changes(repo_root: Path) -> list[str]:
    proc = _run_git(repo_root, ["status", "--porcelain=v1", "-z", "-uall"], check=True, text=False)
    return sorted(_parse_porcelain_z(proc.stdout).keys())


def is_file_dirty_in_repo(repo_root: Path, relpath: str) -> bool:
    proc = _run_git(repo_root, ["status", "--porcelain=v1", "-z", "--", relpath], check=False, text=False)
    if proc.returncode != 0:
        return False
    return bool(_parse_porcelain_z(proc.stdout))


def generate_diff(worktree_path: Path, max_bytes: int = 262144) -> dict[str, Any]:
    """Generate unified diff (including untracked text files) with hard byte truncation."""
    changes = get_changed_files(worktree_path)
    chunks: list[str] = []

    tracked = _run_git(worktree_path, ["diff", "--no-color", "--no-ext-diff", "HEAD"], check=False, text=True)
    if tracked.stdout:
        chunks.append(tracked.stdout)

    for item in changes:
        if item["op"] != "created" or item["status"] != "??":
            continue
        target = worktree_path / item["path"]
        if not target.is_file():
            continue
        raw = target.read_bytes()
        if b"\x00" in raw[:8192]:
            chunks.append(f"diff --git a/{item['path']} b/{item['path']}\nBinary file {item['path']} added ({len(raw)} bytes)\n")
            continue
        text = raw.decode("utf-8", errors="replace")
        lines = text.splitlines()
        body = "\n".join(f"+{line}" for line in lines)
        chunks.append(
            f"diff --git a/{item['path']} b/{item['path']}\n"
            f"new file mode 100644\n"
            f"--- /dev/null\n"
            f"+++ b/{item['path']}\n"
            f"@@ -0,0 +1,{len(lines)} @@\n"
            f"{body}\n"
        )

    full = "\n".join(chunks)
    encoded = full.encode("utf-8")
    truncated = False
    if len(encoded) > max_bytes:
        full = encoded[:max_bytes].decode("utf-8", errors="ignore") + "\n... [diff truncated]\n"
        truncated = True
    return {
        "files": changes,
        "diff": full,
        "bytes": len(encoded),
        "truncated": truncated,
    }


def remove_worktree(repo_root: Path, worktree_path: Path) -> None:
    if repo_root.exists():
        proc = _run_git(repo_root, ["worktree", "remove", "--force", str(worktree_path)], check=False)
        if proc.returncode == 0:
            _run_git(repo_root, ["worktree", "prune"], check=False)
            return
    if worktree_path.exists():
        shutil.rmtree(worktree_path, ignore_errors=False)
    if repo_root.exists():
        _run_git(repo_root, ["worktree", "prune"], check=False)
