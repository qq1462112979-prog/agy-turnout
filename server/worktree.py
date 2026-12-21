"""Git Worktree isolation, status inspection, diff generation, and cleanup."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from server.config import TurnoutError, worktrees_dir


def _run_git(
    cwd: Path,
    args: list[str],
    check: bool = True,
    text: bool = True,
    env: dict[str, str] | None = None,
    input_data: bytes | str | None = None,
) -> subprocess.CompletedProcess[Any]:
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
            env=env,
            input=input_data,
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


def read_blob_at_commit(repo_root: Path, commit: str, relpath: str) -> bytes | None:
    proc = _run_git(repo_root, ["cat-file", "-p", f"{commit}:{relpath}"], check=False, text=False)
    if proc.returncode == 0:
        return proc.stdout
    return None


def _create_ephemeral_base_commit(
    repo_root: Path,
    job_id: str,
    data_dir: Path | None = None,
    max_file_bytes: int = 10485760,
) -> tuple[str, bool]:
    head_commit = get_head_commit(repo_root)
    dirty = has_uncommitted_changes(repo_root)
    if not dirty:
        return head_commit, False

    wt_root = worktrees_dir(data_dir)
    wt_root.mkdir(parents=True, exist_ok=True)
    tmp_index = wt_root / f".tmp_idx_{job_id}_{os.getpid()}"
    try:
        tmp_index.unlink(missing_ok=True)
    except OSError:
        pass

    git_env = os.environ.copy()
    git_env["GIT_INDEX_FILE"] = str(tmp_index)
    git_env.setdefault("GIT_AUTHOR_NAME", "agy-turnout")
    git_env.setdefault("GIT_COMMITTER_NAME", "agy-turnout")
    git_env.setdefault("GIT_AUTHOR_EMAIL", "turnout@local")
    git_env.setdefault("GIT_COMMITTER_EMAIL", "turnout@local")

    try:
        _run_git(repo_root, ["read-tree", head_commit], env=git_env)

        to_add: list[str] = []
        to_remove: list[str] = []
        for rel in dirty:
            target = repo_root / rel
            if target.is_file():
                try:
                    if target.stat().st_size <= max_file_bytes:
                        to_add.append(rel)
                except OSError:
                    pass
            elif target.is_symlink():
                to_add.append(rel)
            elif not target.exists() and not target.is_symlink():
                to_remove.append(rel)

        if to_add:
            _run_git(
                repo_root,
                [
                    "-c",
                    "core.autocrlf=false",
                    "-c",
                    "core.safecrlf=false",
                    "add",
                    "--pathspec-from-file=-",
                    "--pathspec-file-nul",
                ],
                env=git_env,
                text=False,
                input_data=b"\x00".join(p.encode("utf-8") for p in to_add) + b"\x00",
            )
        if to_remove:
            _run_git(
                repo_root,
                [
                    "rm",
                    "--cached",
                    "--ignore-unmatch",
                    "--pathspec-from-file=-",
                    "--pathspec-file-nul",
                ],
                env=git_env,
                text=False,
                input_data=b"\x00".join(p.encode("utf-8") for p in to_remove) + b"\x00",
            )

        tree_sha = _run_git(repo_root, ["write-tree"], env=git_env).stdout.strip()
        base_commit = _run_git(
            repo_root,
            ["commit-tree", tree_sha, "-p", head_commit, "-m", f"turnout-ephemeral-base:{job_id}"],
            env=git_env,
        ).stdout.strip()
        return base_commit, True
    finally:
        try:
            tmp_index.unlink(missing_ok=True)
        except OSError:
            pass


def create_worktree(
    job_id: str,
    cwd: Path,
    data_dir: Path | None = None,
    worktree_base: str = "workspace",
    max_file_bytes: int = 10485760,
) -> tuple[Path, Path, str]:
    """Create a detached Git Worktree at current HEAD. Returns (worktree_path, repo_root, base_commit)."""
    repo_root = detect_repo_root(cwd)
    if worktree_base == "workspace":
        base_commit, is_ephemeral = _create_ephemeral_base_commit(
            repo_root, job_id, data_dir=data_dir, max_file_bytes=max_file_bytes
        )
    else:
        base_commit, is_ephemeral = get_head_commit(repo_root), False
    wt_root = worktrees_dir(data_dir)
    wt_root.mkdir(parents=True, exist_ok=True)
    wt_path = (wt_root / job_id).resolve()
    if wt_path.exists():
        raise TurnoutError("WORKTREE_ERROR", f"Worktree 目录已存在：{wt_path}")
    if is_ephemeral:
        _run_git(
            repo_root,
            ["-c", "core.autocrlf=false", "worktree", "add", "--detach", str(wt_path), base_commit],
            check=True,
        )
    else:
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
