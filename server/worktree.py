"""Git Worktree isolation, status inspection, diff generation, and cleanup."""

from __future__ import annotations

import logging
import os
import posixpath
import re
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

from server.config import (
    TurnoutError,
    get_data_dir,
    hidden_window_creationflags,
    validate_job_id,
    worktrees_dir,
)


logger = logging.getLogger(__name__)

FINGERPRINT_MAX_FILES = 20
_UNTRACKED_BINARY_MAX_BYTES = 2 * 1024 * 1024


def get_worktree_numstat(
    worktree_path: str,
    base_commit: str | None = None,
    changed_files: list[dict] | None = None,
) -> dict[str, dict]:
    """Return per-file added/deleted line counts for a worktree (best-effort)."""
    entries: dict[str, dict] = {}
    wt = str(worktree_path)
    resolved_base: str | None = None
    try:
        resolved_base = _resolve_base_commit(Path(wt), base_commit)
    except TurnoutError as exc:
        logger.debug("resolve base_commit %r failed in %s: %s", base_commit, wt, exc)
    if isinstance(base_commit, str) and base_commit.strip() and resolved_base is None:
        logger.debug(
            "base_commit %r does not resolve in %s; falling back to HEAD", base_commit, wt
        )
    ref = resolved_base or "HEAD"
    try:
        proc = subprocess.run(
            ["git", "diff", "--numstat", "-z", ref],
            cwd=wt,
            capture_output=True,
            text=False,
            shell=False,
            check=False,
            creationflags=hidden_window_creationflags(),
        )
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        logger.debug("git diff --numstat failed in %s: %s", wt, exc)
        proc = None
    if proc is not None and proc.returncode == 0 and proc.stdout:
        tokens = proc.stdout.split(b"\x00")
        idx = 0
        while idx < len(tokens):
            tok = tokens[idx]
            idx += 1
            if not tok:
                continue
            parts = tok.split(b"\t", 2)
            if len(parts) < 3:
                continue
            added_raw, deleted_raw, path_raw = parts
            if path_raw == b"":
                if idx + 1 >= len(tokens):
                    break
                path_raw = tokens[idx + 1]
                idx += 2
            if not path_raw:
                continue
            rel = path_raw.decode("utf-8", errors="surrogateescape").replace("\\", "/")
            if added_raw == b"-" or deleted_raw == b"-":
                entries[rel] = {"added": 0, "deleted": 0, "binary": True}
            else:
                try:
                    added = int(added_raw.decode("ascii", errors="ignore") or "0")
                    deleted = int(deleted_raw.decode("ascii", errors="ignore") or "0")
                except ValueError:
                    added, deleted = 0, 0
                entries[rel] = {"added": added, "deleted": deleted, "binary": False}

    wt_root_real = os.path.realpath(wt)
    wt_root_key = os.path.normcase(wt_root_real)
    for item in changed_files or []:
        if not isinstance(item, dict):
            continue
        rel_raw = item.get("path")
        if not isinstance(rel_raw, str) or not rel_raw.strip():
            continue
        op = item.get("op") or item.get("status") or "modified"
        if op != "created":
            continue
        try:
            rel = posixpath.normpath(rel_raw.strip().replace("\\", "/"))
        except Exception:
            rel = rel_raw.strip().replace("\\", "/")
        if (
            not rel
            or rel in (".", "..")
            or rel.startswith("../")
            or rel.startswith("/")
            or re.match(r"^[A-Za-z]:", rel)
            or os.path.isabs(rel)
        ):
            continue
        if rel in entries:
            continue
        if _is_linked_node_modules_path(Path(wt_root_real), rel):
            continue
        target = os.path.join(wt_root_real, rel)
        try:
            st = os.lstat(target)
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            continue
        target_real = os.path.realpath(target)
        target_key = os.path.normcase(target_real)
        try:
            inside_root = (
                target_key != wt_root_key
                and os.path.commonpath([wt_root_key, target_key]) == wt_root_key
            )
        except ValueError:
            inside_root = False
        if not inside_root:
            continue
        try:
            with open(target_real, "rb") as fh:
                data = fh.read(_UNTRACKED_BINARY_MAX_BYTES + 1)
        except OSError:
            continue
        if len(data) > _UNTRACKED_BINARY_MAX_BYTES or b"\x00" in data:
            entries[rel] = {"added": 0, "deleted": 0, "binary": True}
        else:
            entries[rel] = {
                "added": len(data.splitlines()),
                "deleted": 0,
                "binary": False,
            }
    return entries


def build_change_fingerprint(
    worktree_path: str | None,
    changed_files: list[dict] | None,
    base_commit: str | None = None,
) -> dict | None:
    """Build a compact per-file diff stat summary (files_changed, total_added/deleted, files)."""
    normalized: list[dict[str, str]] = []
    for item in changed_files or []:
        if isinstance(item, dict):
            rel_raw = item.get("path")
            if not isinstance(rel_raw, str) or not rel_raw.strip():
                continue
            op = str(item.get("op") or item.get("status") or "modified")
        elif isinstance(item, str) and item.strip():
            rel_raw = item
            op = "modified"
        else:
            continue
        try:
            rel = posixpath.normpath(rel_raw.strip().replace("\\", "/"))
        except Exception:
            rel = rel_raw.strip().replace("\\", "/")
        if not rel or rel == ".":
            continue
        normalized.append({"path": rel, "op": op})
    if not normalized:
        return None

    numstat: dict[str, dict] = {}
    if worktree_path and Path(str(worktree_path)).is_dir():
        numstat = get_worktree_numstat(
            str(worktree_path),
            base_commit=base_commit,
            changed_files=normalized,
        )
    numstat_folded = (
        {k.casefold(): v for k, v in numstat.items()} if os.name == "nt" else {}
    )

    all_items: list[dict[str, Any]] = []
    total_added = 0
    total_deleted = 0
    for entry in normalized:
        rel = entry["path"]
        op = entry["op"]
        stats = numstat.get(rel)
        if stats is None and numstat_folded:
            stats = numstat_folded.get(rel.casefold())
        stats = stats or {"added": 0, "deleted": 0, "binary": False}
        added = int(stats.get("added") or 0)
        deleted = int(stats.get("deleted") or 0)
        binary = bool(stats.get("binary"))
        total_added += added
        total_deleted += deleted
        file_entry: dict[str, Any] = {
            "path": rel,
            "op": op,
            "added": added,
            "deleted": deleted,
        }
        if binary:
            file_entry["binary"] = True
        all_items.append(file_entry)

    files_changed = len(all_items)
    truncated = files_changed > FINGERPRINT_MAX_FILES
    kept_items = all_items[:FINGERPRINT_MAX_FILES] if truncated else all_items

    result: dict[str, Any] = {
        "files_changed": files_changed,
        "total_added": total_added,
        "total_deleted": total_deleted,
        "files": kept_items,
    }
    if truncated:
        result["truncated_files"] = files_changed - FINGERPRINT_MAX_FILES
    return result


def _escape_path_for_display(path: str) -> str:
    """Escape control characters so paths render safely on a single line."""
    chars: list[str] = []
    for ch in path:
        code = ord(ch)
        if code < 0x20 or code == 0x7F:
            if ch == "\n":
                chars.append("\\n")
            elif ch == "\r":
                chars.append("\\r")
            elif ch == "\t":
                chars.append("\\t")
            else:
                chars.append(f"\\x{code:02x}")
        else:
            chars.append(ch)
    return "".join(chars)


def format_change_fingerprint_compact(
    fingerprint: dict | None,
    *,
    max_files: int = 8,
) -> str:
    """Render a compact one-line diff stat summary."""
    if not isinstance(fingerprint, dict):
        return ""
    try:
        files_changed = int(fingerprint.get("files_changed") or 0)
    except (TypeError, ValueError):
        files_changed = 0
    if files_changed <= 0:
        return ""
    try:
        total_added = int(fingerprint.get("total_added") or 0)
    except (TypeError, ValueError):
        total_added = 0
    try:
        total_deleted = int(fingerprint.get("total_deleted") or 0)
    except (TypeError, ValueError):
        total_deleted = 0
    try:
        limit = max(0, int(max_files))
    except (TypeError, ValueError):
        limit = 8

    files = [item for item in (fingerprint.get("files") or []) if isinstance(item, dict)]
    shown = files[:limit] if limit > 0 else []
    parts: list[str] = []
    for item in shown:
        path = _escape_path_for_display(str(item.get("path") or ""))
        if item.get("binary"):
            parts.append(f"{path} (bin)")
        else:
            try:
                added = int(item.get("added") or 0)
            except (TypeError, ValueError):
                added = 0
            try:
                deleted = int(item.get("deleted") or 0)
            except (TypeError, ValueError):
                deleted = 0
            parts.append(f"{path} +{added}/-{deleted}")
    body = ", ".join(parts)
    remaining = files_changed - len(shown)
    if remaining > 0:
        body = f"{body}, +{remaining} more" if body else f"+{remaining} more"

    return f"diff: +{total_added}/-{total_deleted} ({files_changed} files: {body})"


def is_ignored_worktree_path(rel_path: str) -> bool:
    """Return True for Windows literal %SystemDrive% pollution paths (never expandable in child env)."""
    if not isinstance(rel_path, str):
        return False
    normalized = rel_path.replace("\\", "/").strip().lower()
    if not normalized:
        return False
    return normalized == "%systemdrive%" or normalized.startswith("%systemdrive%/")


class WorktreeCreateResult(dict):
    """Mapping-style create_worktree result that remains unpackable as a 3-tuple.

    Supports ``result["worktree_path"|"repo_root"|"base_commit"|"warnings"]``
    while ``wt, repo_root, base = result`` keeps working for legacy callers.
    """

    def __init__(
        self,
        worktree_path: Path,
        repo_root: Path,
        base_commit: str,
        warnings: list[str] | None = None,
    ) -> None:
        super().__init__(
            {
                "worktree_path": worktree_path,
                "repo_root": repo_root,
                "base_commit": base_commit,
                "warnings": list(warnings or []),
            }
        )

    def __iter__(self):
        yield self["worktree_path"]
        yield self["repo_root"]
        yield self["base_commit"]

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, int):
            return (self["worktree_path"], self["repo_root"], self["base_commit"])[key]
        return super().__getitem__(key)

    @property
    def worktree_path(self) -> Path:
        return self["worktree_path"]

    @property
    def repo_root(self) -> Path:
        return self["repo_root"]

    @property
    def base_commit(self) -> str:
        return self["base_commit"]

    @property
    def warnings(self) -> list[str]:
        return self["warnings"]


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
            creationflags=hidden_window_creationflags(),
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
) -> tuple[str, bool, list[str]]:
    head_commit = get_head_commit(repo_root)
    dirty = has_uncommitted_changes(repo_root)
    if not dirty:
        return head_commit, False, []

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
        warnings: list[str] = []
        for rel in dirty:
            target = repo_root / rel
            try:
                st = target.lstat()
            except FileNotFoundError:
                to_remove.append(rel)
                continue
            except OSError as exc:
                warnings.append(f"跳过无法读取的工作区条目：{rel}（{exc}）")
                continue

            if stat.S_ISLNK(st.st_mode):
                try:
                    target_st = target.stat()
                except FileNotFoundError:
                    # Broken symlink: git stores the link target itself.
                    to_add.append(rel)
                    continue
                except OSError as exc:
                    warnings.append(f"跳过无法读取符号链接目标：{rel}（{exc}）")
                    continue
                if stat.S_ISREG(target_st.st_mode) and target_st.st_size > max_file_bytes:
                    warnings.append(
                        f"跳过符号链接：{rel}（指向 {target_st.st_size} 字节文件，"
                        f"超过 max_file_bytes={max_file_bytes} 字节）"
                    )
                    continue
                to_add.append(rel)
            elif stat.S_ISREG(st.st_mode):
                if st.st_size > max_file_bytes:
                    warnings.append(
                        f"跳过超大文件：{rel}（{st.st_size} 字节 > "
                        f"max_file_bytes={max_file_bytes} 字节）"
                    )
                    continue
                to_add.append(rel)
            elif stat.S_ISDIR(st.st_mode):
                warnings.append(f"跳过目录或子模块：{rel}（未纳入临时索引）")
            else:
                warnings.append(f"跳过不支持的条目：{rel}（不是普通文件或符号链接）")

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
        return base_commit, True, warnings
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


def _is_junction_entry(path: str | Path) -> bool:
    """Return True when path is a Windows junction (directory reparse point)."""
    if os.name != "nt":
        return False
    isjunction = getattr(os.path, "isjunction", None)
    if callable(isjunction):
        try:
            return bool(isjunction(path))
        except OSError:
            return False
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return False
    attrs = getattr(st, "st_file_attributes", 0)
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return bool(reparse and (attrs & reparse))


def _is_link_entry(path: str | Path) -> bool:
    """Return True for symlinks and Windows junctions (never follows the link)."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    if os.name == "nt":
        if _is_junction_entry(path):
            return True
        attrs = getattr(st, "st_file_attributes", 0)
        reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        if reparse and (attrs & reparse):
            return True
    return False


def _is_linked_node_modules_path(root: Path, rel_path: str) -> bool:
    """Return True when a path lives under a linked/junctioned node_modules dir."""
    if not isinstance(rel_path, str):
        return False
    parts = [p for p in rel_path.replace("\\", "/").split("/") if p and p != "."]
    for idx, part in enumerate(parts):
        if part != "node_modules":
            continue
        candidate = root.joinpath(*parts[: idx + 1])
        if _is_link_entry(candidate):
            return True
    return False


def _link_node_modules(repo_root: Path, worktree_dir: Path) -> list[str]:
    """Best-effort zero-copy link of repo node_modules dirs into a worktree."""
    sources: list[tuple[Path, Path]] = []
    top_src = repo_root / "node_modules"
    if top_src.is_dir():
        sources.append((worktree_dir, top_src))
    try:
        children = sorted(repo_root.iterdir(), key=lambda p: p.name)
    except OSError:
        children = []
    for child in children:
        name = child.name
        if name == "node_modules" or name.startswith("."):
            continue
        if _is_link_entry(child):
            continue
        try:
            if not child.is_dir():
                continue
        except OSError:
            continue
        sub_src = child / "node_modules"
        if sub_src.is_dir():
            sources.append((worktree_dir / name, sub_src))

    linked: list[str] = []
    for parent, src in sources:
        try:
            if not parent.is_dir() or _is_link_entry(parent):
                continue
        except OSError:
            continue
        dst = parent / "node_modules"
        if os.path.lexists(dst):
            continue
        try:
            if os.name == "nt":
                import _winapi

                _winapi.CreateJunction(str(src), str(dst))
            else:
                os.symlink(str(src), str(dst), target_is_directory=True)
        except (OSError, ImportError) as exc:
            logger.debug("link node_modules %s -> %s failed: %s", dst, src, exc)
            continue
        try:
            linked.append(dst.relative_to(worktree_dir).as_posix())
        except ValueError:
            linked.append(str(dst))
    return linked


def _unlink_node_modules(worktree_dir: Path) -> None:
    """Remove node_modules junctions/symlinks without touching repo contents."""
    candidates: list[Path] = [worktree_dir / "node_modules"]
    try:
        children = sorted(worktree_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        children = []
    for child in children:
        name = child.name
        if name == "node_modules" or name.startswith("."):
            continue
        if _is_link_entry(child):
            continue
        try:
            if not child.is_dir():
                continue
        except OSError:
            continue
        candidates.append(child / "node_modules")
    for path in candidates:
        if not _is_link_entry(path):
            continue
        try:
            if _is_junction_entry(path):
                os.rmdir(path)
            else:
                os.unlink(path)
        except OSError as exc:
            logger.debug("unlink node_modules %s failed: %s", path, exc)


def create_worktree(
    job_id: str,
    cwd: Path,
    data_dir: Path | None = None,
    worktree_base: str = "workspace",
    max_file_bytes: int = 10485760,
) -> WorktreeCreateResult:
    """Create a detached Git Worktree at current HEAD. Returns (worktree_path, repo_root, base_commit)."""
    validate_job_id(job_id)
    repo_root = detect_repo_root(cwd)
    wt_root = worktrees_dir(data_dir)
    _assert_no_symlink_components(wt_root, "Worktree 根目录")
    raw_wt_path = wt_root / job_id
    _assert_no_symlink_components(raw_wt_path, "Worktree")
    if worktree_base == "workspace":
        base_commit, is_ephemeral, warnings = _create_ephemeral_base_commit(
            repo_root, job_id, data_dir=data_dir, max_file_bytes=max_file_bytes
        )
    else:
        base_commit, is_ephemeral = get_head_commit(repo_root), False
        warnings = []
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
    _link_node_modules(repo_root, wt_path)
    return WorktreeCreateResult(wt_path, repo_root, base_commit, warnings)


def _git_common_dir(path: Path) -> Path:
    proc = _run_git(path, ["rev-parse", "--git-common-dir"])
    raw = proc.stdout.strip()
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = path / candidate
    return candidate.resolve()


def sync_worktree_to_base(
    worktree_path: str | Path,
    repo_root: str | Path,
    worktree_base: str = "workspace",
    *,
    data_dir: Path | None = None,
    job_id: str | None = None,
    max_file_bytes: int = 10485760,
) -> str:
    """Reset an existing managed worktree in place to a fresh main baseline."""
    raw_wt = Path(worktree_path)
    repo = Path(repo_root).resolve()
    _assert_no_symlink_components(raw_wt, "Worktree")
    if raw_wt.is_symlink():
        raise TurnoutError("WORKTREE_ERROR", f"拒绝同步符号链接 Worktree：{raw_wt}")
    if not raw_wt.exists() or not raw_wt.is_dir():
        raise TurnoutError("WORKTREE_ERROR", f"Worktree 目录不存在：{raw_wt}")
    wt_resolved = raw_wt.resolve()
    allowed_root = worktrees_dir(data_dir).resolve()
    if not _is_safe_removal_target(repo, wt_resolved, allowed_root):
        raise TurnoutError("WORKTREE_ERROR", f"拒绝同步不安全的 Worktree 路径：{raw_wt}")
    if not repo.exists() or not repo.is_dir():
        raise TurnoutError("WORKTREE_ERROR", f"仓库根目录不存在：{repo_root}")
    repo_common = _git_common_dir(repo)
    wt_common = _git_common_dir(wt_resolved)
    if os.path.normcase(os.path.normpath(str(repo_common))) != os.path.normcase(
        os.path.normpath(str(wt_common))
    ):
        raise TurnoutError(
            "WORKTREE_ERROR",
            f"Worktree 不属于当前仓库，拒绝同步：{raw_wt}",
        )
    if worktree_base == "workspace":
        sync_job_id = job_id or f"sync_{wt_resolved.name}_{os.getpid()}_{os.urandom(4).hex()}"
        base_commit, _is_ephemeral, _warnings = _create_ephemeral_base_commit(
            repo,
            sync_job_id,
            data_dir=data_dir,
            max_file_bytes=max_file_bytes,
        )
    else:
        base_commit = get_head_commit(repo)
    # Re-check after baseline creation in case the worktree path was swapped or removed.
    if raw_wt.is_symlink() or not raw_wt.exists() or raw_wt.resolve() != wt_resolved:
        raise TurnoutError("WORKTREE_ERROR", f"Worktree 路径在同步期间发生变化：{raw_wt}")
    _unlink_node_modules(wt_resolved)
    _run_git(repo, ["-C", str(wt_resolved), "reset", "--hard", base_commit])
    _run_git(repo, ["-C", str(wt_resolved), "clean", "-fdx"])
    _link_node_modules(repo, wt_resolved)
    return base_commit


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


def _resolve_base_commit(worktree_path: Path, base_commit: str | None) -> str | None:
    """Return a verified commit SHA for base_commit, or None when absent/invalid."""
    if not isinstance(base_commit, str):
        return None
    ref = base_commit.strip()
    if not ref or ref.startswith("-"):
        return None
    proc = _run_git(
        worktree_path,
        ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
        check=False,
        text=True,
    )
    if proc.returncode != 0:
        return None
    resolved = proc.stdout.strip()
    return resolved or None


def _list_untracked(worktree_path: Path) -> set[str]:
    proc = _run_git(
        worktree_path,
        ["--literal-pathspecs", "ls-files", "--others", "--exclude-standard", "-z"],
        check=False,
        text=False,
    )
    if proc.returncode != 0:
        return set()
    paths: set[str] = set()
    for token in proc.stdout.split(b"\x00"):
        if not token:
            continue
        rel = token.decode("utf-8", errors="surrogateescape").replace("\\", "/")
        if _is_linked_node_modules_path(worktree_path, rel):
            continue
        paths.add(rel)
    return paths


def _parse_name_status_z(raw: bytes) -> dict[str, str]:
    """Parse `git diff --name-status -z` output into {relpath: semantic_op}."""
    entries: dict[str, str] = {}
    tokens = [tok for tok in raw.split(b"\x00") if tok]
    idx = 0
    while idx < len(tokens):
        status = tokens[idx].decode("utf-8", errors="replace").strip()
        idx += 1
        if not status:
            continue
        code = status[0]
        if code in ("R", "C"):
            if idx + 1 >= len(tokens):
                break
            old_rel = tokens[idx].decode("utf-8", errors="surrogateescape").replace("\\", "/")
            new_rel = tokens[idx + 1].decode("utf-8", errors="surrogateescape").replace("\\", "/")
            idx += 2
            if code == "R":
                entries[old_rel] = "deleted"
            entries[new_rel] = "created"
            continue
        if idx >= len(tokens):
            break
        rel = tokens[idx].decode("utf-8", errors="surrogateescape").replace("\\", "/")
        idx += 1
        if code == "A":
            entries[rel] = "created"
        elif code == "D":
            entries[rel] = "deleted"
        else:
            entries[rel] = "modified"
    return entries


def _build_change_items(entries: dict[str, str]) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    for rel in sorted(entries):
        op = entries[rel]
        if op not in ("modified", "created", "deleted"):
            op = "modified"
        items.append({"path": rel, "status": op, "op": op})
    return items


def get_changed_files(
    worktree_path: Path,
    base_commit: str | None = None,
) -> list[dict[str, str]]:
    """List modified/created/deleted files inside a worktree.

    When base_commit is provided (and resolves to a commit in this repo), changes
    are computed relative to that commit, covering committed + uncommitted
    modifications, deletions, and untracked files. Otherwise falls back to HEAD.
    """
    resolved = _resolve_base_commit(worktree_path, base_commit)
    if resolved is not None:
        proc = _run_git(
            worktree_path,
            [
                "--literal-pathspecs",
                "diff",
                "--name-status",
                "-z",
                "--no-color",
                "--no-ext-diff",
                resolved,
            ],
            check=False,
            text=False,
        )
        if proc.returncode == 0:
            entries = {
                rel: op
                for rel, op in _parse_name_status_z(proc.stdout).items()
                if not is_ignored_worktree_path(rel)
                and not _is_linked_node_modules_path(worktree_path, rel)
            }
            for rel in _list_untracked(worktree_path):
                if is_ignored_worktree_path(rel):
                    continue
                if _is_linked_node_modules_path(worktree_path, rel):
                    continue
                if rel not in entries:
                    entries[rel] = "created"
                elif entries[rel] == "deleted":
                    entries[rel] = "modified"
            return _build_change_items(entries)

    proc = _run_git(
        worktree_path,
        ["--literal-pathspecs", "status", "--porcelain=v1", "-z", "-uall"],
        check=True,
        text=False,
    )
    parsed = _parse_porcelain_z(proc.stdout)
    entries = {}
    for rel, code in parsed.items():
        if is_ignored_worktree_path(rel):
            continue
        if _is_linked_node_modules_path(worktree_path, rel):
            continue
        if code == "??" or ("A" in code and "D" not in code):
            op = "created"
        elif "D" in code:
            op = "deleted"
        else:
            op = "modified"
        entries[rel] = op
    return _build_change_items(entries)


def has_uncommitted_changes(repo_root: Path) -> list[str]:
    proc = _run_git(
        repo_root,
        ["--literal-pathspecs", "status", "--porcelain=v1", "-z", "-uall"],
        check=True,
        text=False,
    )
    return sorted(
        rel
        for rel in _parse_porcelain_z(proc.stdout).keys()
        if not is_ignored_worktree_path(rel)
        and not _is_linked_node_modules_path(repo_root, rel)
    )


def is_file_dirty_in_repo(repo_root: Path, relpath: str) -> bool:
    if is_ignored_worktree_path(relpath):
        return False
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


_MINIFIED_DIFF_LINE_THRESHOLD = 4000
_MINIFIED_DIFF_LINE_PREVIEW = 2000


def _compact_minified_diff_sections(raw_diff: str) -> str:
    """Place minified single-line file sections last and cap ultra-long lines so source diffs stay readable."""
    if not raw_diff:
        return raw_diff
    parts = re.split(r"(?m)(?=^diff --git )", raw_diff)
    normal: list[str] = []
    minified: list[str] = []
    for part in parts:
        if not part:
            continue
        lines = part.splitlines(keepends=True)
        has_huge_line = any(len(line) > _MINIFIED_DIFF_LINE_THRESHOLD for line in lines)
        if not has_huge_line:
            normal.append(part)
            continue
        capped: list[str] = []
        for line in lines:
            if len(line) > _MINIFIED_DIFF_LINE_THRESHOLD:
                suffix = "\n" if line.endswith("\n") else ""
                body = line.rstrip("\r\n")
                capped.append(
                    f"{body[:_MINIFIED_DIFF_LINE_PREVIEW]} ... [minified line truncated, {len(body)} chars total]{suffix}"
                )
            else:
                capped.append(line)
        minified.append("".join(capped))
    return "".join(normal + minified)


def generate_diff(
    worktree_path: Path,
    max_bytes: int = 262144,
    base_commit: str | None = None,
) -> dict[str, Any]:
    """Generate unified diff (including untracked text files) with hard byte truncation."""
    changes = get_changed_files(worktree_path, base_commit=base_commit)
    resolved_base = _resolve_base_commit(worktree_path, base_commit)
    diff_ref = resolved_base or "HEAD"
    untracked = _list_untracked(worktree_path)
    chunks: list[str] = []
    oversized_untracked = False

    tracked = _run_git(
        worktree_path,
        ["diff", "--no-color", "--no-ext-diff", diff_ref],
        check=False,
        text=True,
    )
    if tracked.stdout:
        chunks.append(_compact_minified_diff_sections(tracked.stdout))

    for item in changes:
        if item["op"] != "created" or item["path"] not in untracked:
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


def prune_worktrees(repo_root: Path) -> None:
    """Best-effort `git worktree prune` for a repository that may no longer exist."""
    try:
        _run_git(repo_root, ["worktree", "prune"], check=False)
    except (OSError, TurnoutError):
        pass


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
    if worktree_path.exists():
        _unlink_node_modules(worktree_path)
    if repo_root.exists():
        proc = _run_git(repo_root, ["worktree", "remove", "--force", str(worktree_path)], check=False)
        if proc.returncode == 0:
            _run_git(repo_root, ["worktree", "prune"], check=False)
            return
    if worktree_path.exists():
        _unlink_node_modules(worktree_path)
        try:
            shutil.rmtree(worktree_path, onerror=_handle_remove_readonly)
        except OSError as exc:
            raise TurnoutError("WORKTREE_ERROR", f"删除 Worktree 失败：{worktree_path}：{exc}") from exc
    if repo_root.exists():
        _run_git(repo_root, ["worktree", "prune"], check=False)
