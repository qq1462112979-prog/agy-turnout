"""Raw-byte SHA-256 snapshot engine for safe apply and conflict-checked undo."""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import tempfile
import time
from pathlib import Path
from typing import Any

from server.config import (
    TurnoutError,
    atomic_write_json,
    get_data_dir,
    snapshots_dir,
    validate_job_id,
)
from server.file_lock import read_json_with_retry, repo_lock_path, require_file_lock
from server.worktree import (
    get_changed_files,
    get_head_commit,
    is_file_dirty_in_repo,
    is_ignored_worktree_path,
    read_blob_at_commit,
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _safe_join(root: Path, relpath: str) -> Path:
    normalized = relpath.replace("\\", "/").lstrip("/")
    root_resolved = root.resolve()
    raw = root_resolved / normalized
    try:
        parent_resolved = raw.parent.resolve()
    except OSError as exc:
        raise TurnoutError("INVALID_ARGUMENT", f"无法解析路径：{relpath}") from exc
    if parent_resolved != root_resolved and root_resolved not in parent_resolved.parents:
        raise TurnoutError("INVALID_ARGUMENT", f"检测到越界路径：{relpath}")
    name = raw.name
    if not name or name in (".", ".."):
        raise TurnoutError("INVALID_ARGUMENT", f"检测到越界路径：{relpath}")
    # Keep the final component unresolved so callers can detect symlinks instead of following them.
    return parent_resolved / name


def _is_unsafe_target(path: Path) -> bool:
    try:
        if path.is_symlink() or path.is_dir():
            return True
        return path.exists() and not path.is_file()
    except OSError:
        return True


def _handle_remove_readonly(func: Any, path: str, exc_info: Any) -> None:
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        pass
    func(path)


def _remove_tree_quiet(path: Path) -> None:
    try:
        shutil.rmtree(path, onerror=_handle_remove_readonly)
    except OSError:
        pass


def _write_bytes_atomic(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=f".{target.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if target.exists():
            try:
                shutil.copymode(target, tmp)
            except OSError:
                pass
        last_err: Exception | None = None
        for attempt in range(6):
            try:
                os.replace(tmp, target)
                last_err = None
                break
            except PermissionError as exc:
                last_err = exc
                time.sleep(0.02 * (attempt + 1))
        if last_err is not None:
            raise last_err
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _cleanup_empty_parents(path: Path, stop_at: Path) -> None:
    stop_resolved = stop_at.resolve()
    cur = path.parent.resolve()
    while cur != stop_resolved and stop_resolved in cur.parents:
        try:
            cur.rmdir()
        except OSError:
            break
        cur = cur.parent


def _snapshot_dir(job_id: str, data_dir: Path | None = None) -> Path:
    return snapshots_dir(data_dir) / validate_job_id(job_id)


def _manifest_path(job_id: str, data_dir: Path | None = None) -> Path:
    return _snapshot_dir(job_id, data_dir) / "manifest.json"


def _matches_base_blob(
    repo_root: Path,
    base_commit: str,
    rel: str,
    repo_file: Path,
    expected: bytes,
) -> bool:
    """Compare main-workspace file against base_commit blob, handling Git CRLF filter normalization."""
    if sha256_file(repo_file) == hashlib.sha256(expected).hexdigest():
        return True
    import subprocess

    try:
        from server.config import hidden_window_creationflags

        cflags = hidden_window_creationflags()
        rel_posix = rel.replace("\\", "/")
        base_oid = subprocess.run(
            ["git", "rev-parse", f"{base_commit}:{rel_posix}"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            shell=False,
            check=False,
            creationflags=cflags,
        )
        if base_oid.returncode != 0 or not base_oid.stdout.strip():
            return False
        work_oid = subprocess.run(
            ["git", "hash-object", "--path", rel_posix, "--", str(repo_file)],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            shell=False,
            check=False,
            creationflags=cflags,
        )
        return work_oid.returncode == 0 and work_oid.stdout.strip() == base_oid.stdout.strip()
    except OSError:
        return False


def apply_worktree_changes(
    job_id: str,
    repo_root: Path,
    worktree_path: Path,
    base_commit: str,
    force: bool = False,
    max_file_bytes: int = 10485760,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Check conflicts, snapshot raw bytes of main workspace files, and apply worktree edits."""
    ddir = data_dir or get_data_dir()
    with require_file_lock(
        repo_lock_path(ddir, repo_root),
        timeout_sec=30.0,
        resource_label=str(repo_root),
    ):
        return _apply_worktree_changes_locked(
            job_id,
            repo_root,
            worktree_path,
            base_commit,
            force=force,
            max_file_bytes=max_file_bytes,
            data_dir=data_dir,
        )


def _apply_worktree_changes_locked(
    job_id: str,
    repo_root: Path,
    worktree_path: Path,
    base_commit: str,
    force: bool = False,
    max_file_bytes: int = 10485760,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    if not worktree_path.exists():
        raise TurnoutError("WORKTREE_ERROR", f"Worktree 目录不存在：{worktree_path}")

    changes = [
        item for item in get_changed_files(worktree_path)
        if not is_ignored_worktree_path(str(item.get("path", "")))
    ]
    if not changes:
        return {"applied": [], "snapshot_path": None, "message": "Worktree 无任何待合入改动。"}

    try:
        head_commit = get_head_commit(repo_root)
    except TurnoutError:
        head_commit = ""
    if not force and (not base_commit or not head_commit):
        raise TurnoutError(
            "APPLY_CONFLICT",
            "缺少 Worktree 基准 commit 或无法获取当前仓库 HEAD，无法校验主工作区冲突，已中止合入（如确认覆盖请传 --force）。",
            {"base_commit": base_commit, "head_commit": head_commit},
        )
    use_base_blob_check = bool(base_commit and head_commit and base_commit != head_commit)

    conflicts: list[str] = []
    unsafe: list[str] = []
    oversized: list[str] = []
    for item in changes:
        rel = item["path"]
        try:
            wt_file = _safe_join(worktree_path, rel)
            repo_file = _safe_join(repo_root, rel)
        except TurnoutError as exc:
            unsafe.append(f"{rel}（{exc.message}）")
            continue

        if _is_unsafe_target(wt_file):
            unsafe.append(f"{rel}（Worktree 目标不是普通文件）")
            continue
        if item["op"] != "deleted" and (not wt_file.exists() or not wt_file.is_file()):
            unsafe.append(f"{rel}（Worktree 目标文件不存在或不是普通文件）")
            continue
        if _is_unsafe_target(repo_file):
            unsafe.append(f"{rel}（主工作区目标不是普通文件）")
            continue

        if wt_file.exists() and wt_file.is_file() and wt_file.stat().st_size > max_file_bytes:
            oversized.append(rel)
        if repo_file.exists() and repo_file.is_file() and repo_file.stat().st_size > max_file_bytes:
            oversized.append(rel)

        if not force:
            if item["op"] == "created" and repo_file.exists():
                conflicts.append(f"{rel}（主工作区已存在同名文件）")
            elif use_base_blob_check:
                expected = read_blob_at_commit(repo_root, base_commit, rel)
                if expected is None:
                    if repo_file.exists():
                        conflicts.append(f"{rel}（主工作区在任务运行期间已被新增）")
                else:
                    if not repo_file.exists():
                        conflicts.append(f"{rel}（主工作区在任务运行期间已被删除）")
                    elif not _matches_base_blob(repo_root, base_commit, rel, repo_file, expected):
                        conflicts.append(f"{rel}（主工作区在任务运行期间已被修改）")
            elif is_file_dirty_in_repo(repo_root, rel):
                conflicts.append(f"{rel}（主工作区存在未提交改动）")

    if oversized:
        raise TurnoutError(
            "SNAPSHOT_LIMIT_EXCEEDED",
            f"存在超出快照单文件大小上限（{max_file_bytes} 字节）的文件",
            {"files": sorted(set(oversized))},
        )
    if unsafe:
        raise TurnoutError(
            "APPLY_CONFLICT",
            "主工作区或 Worktree 目标路径不是安全的普通文件，已中止合入。",
            {"conflicts": sorted(set(unsafe))},
        )
    if conflicts:
        raise TurnoutError(
            "APPLY_CONFLICT",
            "主工作区目标文件存在冲突改动，已中止合入（如确认覆盖请传 --force）。",
            {"conflicts": conflicts},
        )

    snap_dir = _snapshot_dir(job_id, data_dir)
    snap_root = snap_dir.parent
    snap_root.mkdir(parents=True, exist_ok=True)
    tmp_snap_dir = Path(
        tempfile.mkdtemp(dir=str(snap_root), prefix=f".{snap_dir.name}.", suffix=".tmp")
    )
    backup_root = tmp_snap_dir / "backups"
    backup_root.mkdir(parents=True, exist_ok=True)

    manifest_files: list[dict[str, Any]] = []
    applied_records: list[dict[str, Any]] = []
    old_snap_dir: Path | None = None
    switched = False

    try:
        # Step 1: backup original raw bytes before mutating main workspace
        for item in changes:
            rel = item["path"]
            op = item["op"]
            repo_file = _safe_join(repo_root, rel)
            wt_file = _safe_join(worktree_path, rel)

            if _is_unsafe_target(repo_file):
                raise TurnoutError("APPLY_CONFLICT", f"主工作区目标不是普通文件：{rel}")
            if _is_unsafe_target(wt_file):
                raise TurnoutError("APPLY_CONFLICT", f"Worktree 目标不是普通文件：{rel}")
            if op != "deleted" and (not wt_file.exists() or not wt_file.is_file()):
                raise TurnoutError("APPLY_CONFLICT", f"Worktree 目标文件不存在或不是普通文件：{rel}")

            if op == "created" and not repo_file.exists():
                manifest_files.append({"path": rel, "op": "created", "post_sha256": None})
            elif repo_file.exists() and repo_file.is_file():
                backup_rel = f"backups/{rel}"
                backup_path = _safe_join(tmp_snap_dir, backup_rel)
                backup_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(repo_file, backup_path)
                effective_op = "deleted" if op == "deleted" else "modified"
                manifest_files.append(
                    {
                        "path": rel,
                        "op": effective_op,
                        "pre_sha256": sha256_file(repo_file),
                        "post_sha256": None,
                        "backup_relpath": backup_rel,
                    }
                )
            elif op == "deleted" and not repo_file.exists():
                # Already absent in main workspace; nothing to restore on undo
                continue
            else:
                manifest_files.append({"path": rel, "op": "created", "post_sha256": None})

        # Step 2: apply edits from worktree to main workspace
        for entry in manifest_files:
            rel = entry["path"]
            op = entry["op"]
            repo_file = _safe_join(repo_root, rel)
            wt_file = _safe_join(worktree_path, rel)

            if _is_unsafe_target(repo_file):
                raise TurnoutError("APPLY_CONFLICT", f"主工作区目标不是普通文件：{rel}")
            if op == "deleted":
                applied_records.append(entry)
                if repo_file.exists():
                    repo_file.unlink()
                    _cleanup_empty_parents(repo_file, repo_root)
            else:
                if _is_unsafe_target(wt_file) or not wt_file.is_file():
                    raise TurnoutError("APPLY_CONFLICT", f"Worktree 目标文件不存在或不是普通文件：{rel}")
                raw_bytes = wt_file.read_bytes()
                applied_records.append(entry)
                _write_bytes_atomic(repo_file, raw_bytes)
                entry["post_sha256"] = sha256_file(repo_file)

        manifest = {
            "version": 1,
            "job_id": job_id,
            "repo_root": str(repo_root.resolve()),
            "base_commit": base_commit,
            "applied_at": time.time(),
            "files": manifest_files,
        }
        atomic_write_json(tmp_snap_dir / "manifest.json", manifest)

        # Switch to the fully written snapshot directory only after all backups + manifest exist.
        if snap_dir.exists():
            old_snap_dir = snap_dir.parent / f".{snap_dir.name}.old.{os.getpid()}.{time.time_ns()}.tmp"
            os.replace(snap_dir, old_snap_dir)
        try:
            os.replace(tmp_snap_dir, snap_dir)
        except Exception:
            if old_snap_dir is not None and old_snap_dir.exists() and not snap_dir.exists():
                try:
                    os.replace(old_snap_dir, snap_dir)
                    old_snap_dir = None
                except OSError:
                    pass
            raise
        switched = True
        if old_snap_dir is not None:
            _remove_tree_quiet(old_snap_dir)

        return {
            "applied": [f["path"] for f in manifest_files],
            "snapshot_path": str(_manifest_path(job_id, data_dir)),
            "count": len(manifest_files),
        }
    except Exception as exc:
        if not switched:
            rollback_errors: list[dict[str, str]] = []
            for entry in reversed(applied_records):
                rel = entry.get("path", "")
                try:
                    repo_file = _safe_join(repo_root, rel)
                    backup_rel = entry.get("backup_relpath")
                    if backup_rel:
                        backup_path = _safe_join(tmp_snap_dir, backup_rel)
                        if not backup_path.exists():
                            raise TurnoutError("SNAPSHOT_MISSING", f"回滚备份文件丢失：{rel}")
                        _write_bytes_atomic(repo_file, backup_path.read_bytes())
                    elif entry.get("op") == "created" and not repo_file.is_dir() and not repo_file.is_symlink():
                        if repo_file.exists():
                            repo_file.unlink(missing_ok=True)
                            _cleanup_empty_parents(repo_file, repo_root)
                except Exception as rollback_exc:
                    rollback_errors.append({"path": rel, "error": str(rollback_exc)})
            if rollback_errors:
                raise TurnoutError(
                    "APPLY_ROLLBACK_FAILED",
                    f"合入失败且回滚未完全成功，已保留临时快照目录以供人工抢救：{tmp_snap_dir}",
                    {
                        "original_error": str(exc),
                        "original_code": getattr(exc, "code", None),
                        "rollback_errors": rollback_errors,
                        "tmp_snap_dir": str(tmp_snap_dir),
                    },
                ) from exc
            _remove_tree_quiet(tmp_snap_dir)
        raise


def undo_snapshot(job_id: str, force: bool = False, data_dir: Path | None = None) -> dict[str, Any]:
    """Restore main workspace files from raw-byte snapshot with SHA-256 conflict protection."""
    mpath = _manifest_path(job_id, data_dir)
    if not mpath.exists():
        raise TurnoutError("SNAPSHOT_MISSING", f"未找到任务 {job_id} 的快照清单。")

    manifest = read_json_with_retry(mpath)
    repo_root = Path(manifest["repo_root"]).resolve()
    ddir = data_dir or get_data_dir()
    with require_file_lock(
        repo_lock_path(ddir, repo_root),
        timeout_sec=30.0,
        resource_label=str(repo_root),
    ):
        return _undo_snapshot_locked(job_id, force, mpath, manifest, repo_root)


def _undo_snapshot_locked(
    job_id: str,
    force: bool,
    mpath: Path,
    manifest: dict[str, Any],
    repo_root: Path,
) -> dict[str, Any]:
    snap_dir = mpath.parent
    files = manifest.get("files") or []

    unsafe_conflicts: list[str] = []
    for entry in files:
        rel = entry["path"]
        try:
            repo_file = _safe_join(repo_root, rel)
        except TurnoutError as exc:
            unsafe_conflicts.append(f"{rel}（{exc.message}）")
            continue
        if _is_unsafe_target(repo_file):
            unsafe_conflicts.append(f"{rel}（目标不是普通文件）")
    if unsafe_conflicts:
        raise TurnoutError(
            "UNDO_CONFLICT",
            "撤回目标不是安全的普通文件，已中止撤回。",
            {"conflicts": sorted(set(unsafe_conflicts))},
        )

    if not force:
        conflicts: list[str] = []
        for entry in files:
            rel = entry["path"]
            op = entry["op"]
            repo_file = _safe_join(repo_root, rel)
            if op == "deleted":
                if repo_file.exists():
                    conflicts.append(f"{rel}（合入删除后主工作区已重新创建该文件）")
            elif op in ("modified", "created"):
                expected = entry.get("post_sha256")
                if not expected:
                    conflicts.append(f"{rel}（快照清单缺少 post_sha256 校验值）")
                elif not repo_file.exists():
                    conflicts.append(f"{rel}（合入后已被删除）")
                elif sha256_file(repo_file) != expected:
                    conflicts.append(f"{rel}（合入后已被人工修改）")
        if conflicts:
            raise TurnoutError(
                "UNDO_CONFLICT",
                "合入后目标文件已发生人工改动，已中止撤回（如确认覆盖请传 --force）。",
                {"conflicts": conflicts},
            )

    # Precheck every backup before deleting created files or writing any restore.
    backups: dict[str, Path] = {}
    for entry in files:
        if entry["op"] == "created":
            continue
        rel = entry["path"]
        backup_rel = entry.get("backup_relpath")
        if not backup_rel:
            raise TurnoutError("SNAPSHOT_MISSING", f"快照缺少备份文件：{rel}")
        try:
            backup_path = _safe_join(snap_dir, backup_rel)
        except TurnoutError as exc:
            raise TurnoutError("SNAPSHOT_MISSING", f"快照备份路径无效：{rel}") from exc
        if not backup_path.exists() or not backup_path.is_file():
            raise TurnoutError("SNAPSHOT_MISSING", f"快照备份文件已丢失：{backup_path}")
        try:
            with backup_path.open("rb"):
                pass
        except OSError as exc:
            raise TurnoutError("SNAPSHOT_MISSING", f"快照备份文件不可读：{backup_path}") from exc
        pre_sha256 = entry.get("pre_sha256")
        if pre_sha256:
            try:
                actual_sha256 = sha256_file(backup_path)
            except OSError as exc:
                raise TurnoutError("SNAPSHOT_MISSING", f"快照备份文件不可读：{backup_path}") from exc
            if actual_sha256 != pre_sha256:
                raise TurnoutError(
                    "SNAPSHOT_CORRUPT",
                    f"快照备份文件 SHA-256 校验不匹配，已中止撤回：{rel}",
                    {"path": rel, "expected": pre_sha256, "actual": actual_sha256},
                )
        backups[rel] = backup_path

    rollback_dir = Path(
        tempfile.mkdtemp(dir=str(snap_dir.parent), prefix=f".{snap_dir.name}.undo.", suffix=".tmp")
    )
    stage_root = rollback_dir / "files"
    rollback_records: list[dict[str, Any]] = []
    restored: list[str] = []
    removed: list[str] = []
    try:
        stage_root.mkdir(parents=True, exist_ok=True)
        for idx, entry in enumerate(files):
            rel = entry["path"]
            repo_file = _safe_join(repo_root, rel)
            record: dict[str, Any] = {
                "path": rel,
                "op": entry["op"],
                "existed": False,
                "stage_path": None,
            }
            if repo_file.exists() and repo_file.is_file():
                stage_path = stage_root / f"{idx}.bin"
                shutil.copy2(repo_file, stage_path)
                record["existed"] = True
                record["stage_path"] = stage_path
            rollback_records.append(record)

        for entry in files:
            rel = entry["path"]
            op = entry["op"]
            repo_file = _safe_join(repo_root, rel)
            if op == "created":
                if repo_file.exists():
                    repo_file.unlink()
                    _cleanup_empty_parents(repo_file, repo_root)
                    removed.append(rel)
            else:
                backup_path = backups[rel]
                _write_bytes_atomic(repo_file, backup_path.read_bytes())
                restored.append(rel)
    except Exception as exc:
        rollback_errors: list[dict[str, str]] = []
        for record in reversed(rollback_records):
            rel = record["path"]
            try:
                repo_file = _safe_join(repo_root, rel)
                if record["existed"]:
                    stage_path = record.get("stage_path")
                    if stage_path is None or not Path(stage_path).is_file():
                        raise TurnoutError("SNAPSHOT_MISSING", f"撤回回滚暂存文件丢失：{rel}")
                    _write_bytes_atomic(repo_file, Path(stage_path).read_bytes())
                elif repo_file.exists() and repo_file.is_file() and not repo_file.is_symlink():
                    repo_file.unlink()
                    _cleanup_empty_parents(repo_file, repo_root)
            except Exception as rollback_exc:
                rollback_errors.append({"path": rel, "error": str(rollback_exc)})
        if rollback_errors:
            raise TurnoutError(
                "UNDO_ROLLBACK_FAILED",
                f"撤回失败且自动恢复未完全成功，已保留暂存目录以供人工抢救：{rollback_dir}",
                {
                    "original_error": str(exc),
                    "original_code": getattr(exc, "code", None),
                    "rollback_errors": rollback_errors,
                    "rollback_dir": str(rollback_dir),
                },
            ) from exc
        _remove_tree_quiet(rollback_dir)
        raise
    _remove_tree_quiet(rollback_dir)

    return {
        "job_id": job_id,
        "restored": restored,
        "removed": removed,
    }
