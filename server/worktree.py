"""Git Worktree isolation, status inspection, diff generation, and cleanup."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

from server.config import TurnoutError, get_data_dir, validate_job_id, worktrees_dir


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
                    "--literal-pathspecs",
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
                    "--literal-pathspecs",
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


def _assert_no_symlink_components(path: Path, label: str) -> None:
    """Reject any path with a symbolic link component (including the path itself)."""
    chain: list[Path] = []
    current = path
    while True:
        chain.append(current)
        parent = current.parent
        if parent == current:
            break
        current = parent
    for comp in reversed(chain):
        if comp.is_symlink():
            raise TurnoutError("WORKTREE_ERROR", f"{label} 路径段不得为符号链接：{comp}")


def create_worktree(
    job_id: str,
    cwd: Path,
    data_dir: Path | None = None,
    worktree_base: str = "workspace",
    max_file_bytes: int = 10485760,
) -> tuple[Path, Path, str]:
    """Create a detached Git Worktree at current HEAD. Returns (worktree_path, repo_root, base_commit)."""
    validate_job_id(job_id)
    repo_root = detect_repo_root(cwd)
    wt_root = worktrees_dir(data_dir)
    _assert_no_symlink_components(wt_root, "Worktree 根目录")
    raw_wt_path = wt_root / job_id
    _assert_no_symlink_components(raw_wt_path, "Worktree")
    if worktree_base == "workspace":
        base_commit, is_ephemeral = _create_ephemeral_base_commit(
            repo_root, job_id, data_dir=data_dir, max_file_bytes=max_file_bytes
        )
    else:
        base_commit, is_ephemeral = get_head_commit(repo_root), False
    wt_root.mkdir(parents=True, exist_ok=True)
    wt_root_resolved = wt_root.resolve()
    wt_path = raw_wt_path.resolve()
    if wt_path == wt_root_resolved or not wt_path.is_relative_to(wt_root_resolved):
        raise TurnoutError("WORKTREE_ERROR", f"Worktree 路径越界：{wt_path}")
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
    proc = _run_git(
        worktree_path,
        ["--literal-pathspecs", "status", "--porcelain=v1", "-z", "-uall"],
        check=True,
        text=False,
    )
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
    proc = _run_git(
        repo_root,
        ["--literal-pathspecs", "status", "--porcelain=v1", "-z", "-uall"],
        check=True,
        text=False,
    )
    return sorted(_parse_porcelain_z(proc.stdout).keys())


def is_file_dirty_in_repo(repo_root: Path, relpath: str) -> bool:
    proc = _run_git(
        repo_root,
        ["--literal-pathspecs", "status", "--porcelain=v1", "-z", "--", relpath],
        check=False,
        text=False,
    )
    if proc.returncode != 0:
        raw_err = proc.stderr or ""
        err = raw_err if isinstance(raw_err, str) else raw_err.decode("utf-8", errors="replace")
        raise TurnoutError("WORKTREE_ERROR", f"检测主工作区文件状态失败：{relpath}：{err.strip()}")
    return bool(_parse_porcelain_z(proc.stdout))


def generate_diff(worktree_path: Path, max_bytes: int = 262144) -> dict[str, Any]:
    """Generate unified diff (including untracked text files) with hard byte truncation."""
    changes = get_changed_files(worktree_path)
    chunks: list[str] = []
    oversized_untracked = False

    tracked = _run_git(worktree_path, ["diff", "--no-color", "--no-ext-diff", "HEAD"], check=False, text=True)
    if tracked.stdout:
        chunks.append(tracked.stdout)

    for item in changes:
        if item["op"] != "created" or item["status"] != "??":
            continue
        target = worktree_path / item["path"]
        try:
            st = target.lstat()
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode):
            chunks.append(
                f"diff --git a/{item['path']} b/{item['path']}\n"
                f"... [symlink omitted: {item['path']}]\n"
            )
            continue
        if not stat.S_ISREG(st.st_mode):
            chunks.append(
                f"diff --git a/{item['path']} b/{item['path']}\n"
                f"... [non-regular file omitted: {item['path']}]\n"
            )
            continue
        with target.open("rb") as fh:
            raw = fh.read(max_bytes + 1)
        file_truncated = len(raw) > max_bytes
        if file_truncated:
            raw = raw[:max_bytes]
            oversized_untracked = True
        if b"\x00" in raw[:8192]:
            chunks.append(
                f"diff --git a/{item['path']} b/{item['path']}\n"
                f"Binary file {item['path']} added ({st.st_size} bytes)\n"
            )
            continue
        text = raw.decode("utf-8", errors="replace")
        lines = text.splitlines()
        body = "\n".join(f"+{line}" for line in lines)
        chunk = (
            f"diff --git a/{item['path']} b/{item['path']}\n"
            f"new file mode 100644\n"
            f"--- /dev/null\n"
            f"+++ b/{item['path']}\n"
            f"@@ -0,0 +1,{len(lines)} @@\n"
            f"{body}\n"
        )
        if file_truncated:
            chunk += f"... [untracked file truncated at {max_bytes} bytes]\n"
        chunks.append(chunk)

    full = "\n".join(chunks)
    encoded = full.encode("utf-8")
    truncated = oversized_untracked
    if len(encoded) > max_bytes:
        full = encoded[:max_bytes].decode("utf-8", errors="ignore") + "\n... [diff truncated]\n"
        truncated = True
    return {
        "files": changes,
        "diff": full,
        "bytes": len(encoded),
        "truncated": truncated,
    }


def _handle_remove_readonly(func: Any, path: str, exc_info: Any) -> None:
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        pass
    func(path)


def _is_safe_removal_target(repo_resolved: Path, target_resolved: Path, allowed_root: Path) -> bool:
    # Target must live strictly inside the managed worktrees root.
    if target_resolved == allowed_root or not target_resolved.is_relative_to(allowed_root):
        return False
    # Refuse deleting the repository root, any ancestor of it, or anything inside it.
    if target_resolved == repo_resolved:
        return False
    if target_resolved in repo_resolved.parents:
        return False
    if target_resolved.is_relative_to(repo_resolved):
        return False
    # Refuse deleting a filesystem anchor such as "/" or "C:\\".
    if target_resolved == Path(target_resolved.anchor):
        return False
    return True


def remove_worktree(repo_root: Path, worktree_path: Path, data_dir: Path | None = None) -> None:
    ddir = data_dir or get_data_dir()
    if worktree_path.is_symlink():
        raise TurnoutError("WORKTREE_ERROR", f"拒绝删除符号链接指向的 Worktree 路径：{worktree_path}")
    try:
        repo_resolved = repo_root.resolve()
        allowed_root = worktrees_dir(ddir).resolve()
        target_resolved = worktree_path.resolve()
    except OSError as exc:
        raise TurnoutError("WORKTREE_ERROR", f"无法解析 Worktree 路径：{exc}") from exc
    if not _is_safe_removal_target(repo_resolved, target_resolved, allowed_root):
        raise TurnoutError("WORKTREE_ERROR", f"拒绝删除不安全的 Worktree 路径：{worktree_path}")
    if repo_root.exists():
        proc = _run_git(repo_root, ["worktree", "remove", "--force", str(worktree_path)], check=False)
        if proc.returncode == 0:
            _run_git(repo_root, ["worktree", "prune"], check=False)
            return
    if worktree_path.exists():
        try:
            shutil.rmtree(worktree_path, onerror=_handle_remove_readonly)
        except OSError as exc:
            raise TurnoutError("WORKTREE_ERROR", f"删除 Worktree 失败：{worktree_path}：{exc}") from exc
    if repo_root.exists():
        _run_git(repo_root, ["worktree", "prune"], check=False)
