"""Raw-byte SHA-256 snapshot engine for safe apply and conflict-checked undo."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from pathlib import Path
from typing import Any

from server.config import TurnoutError, atomic_write_json, snapshots_dir, validate_job_id
from server.worktree import get_changed_files, get_head_commit, is_file_dirty_in_repo, read_blob_at_commit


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
    target = (root / normalized).resolve()
    root_resolved = root.resolve()
    if target != root_resolved and root_resolved not in target.parents:
        raise TurnoutError("INVALID_ARGUMENT", f"检测到越界路径：{relpath}")
    return target


def _write_bytes_atomic(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".{target.name}.{os.getpid()}.tmp"
    try:
        tmp.write_bytes(data)
        os.replace(tmp, target)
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
    if not worktree_path.exists():
        raise TurnoutError("WORKTREE_ERROR", f"Worktree 目录不存在：{worktree_path}")

    changes = get_changed_files(worktree_path)
    if not changes:
        return {"applied": [], "snapshot_path": None, "message": "Worktree 无任何待合入改动。"}

    try:
        head_commit = get_head_commit(repo_root)
    except TurnoutError:
        head_commit = ""
    use_base_blob_check = bool(base_commit and head_commit and base_commit != head_commit)

    conflicts: list[str] = []
    oversized: list[str] = []
    for item in changes:
        rel = item["path"]
        wt_file = _safe_join(worktree_path, rel)
        repo_file = _safe_join(repo_root, rel)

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
                    elif sha256_file(repo_file) != hashlib.sha256(expected).hexdigest():
                        conflicts.append(f"{rel}（主工作区在任务运行期间已被修改）")
            elif is_file_dirty_in_repo(repo_root, rel):
                conflicts.append(f"{rel}（主工作区存在未提交改动）")

    if oversized:
        raise TurnoutError(
            "SNAPSHOT_LIMIT_EXCEEDED",
            f"存在超出快照单文件大小上限（{max_file_bytes} 字节）的文件",
            {"files": sorted(set(oversized))},
        )
    if conflicts:
        raise TurnoutError(
            "APPLY_CONFLICT",
            "主工作区目标文件存在冲突改动，已中止合入（如确认覆盖请传 --force）。",
            {"conflicts": conflicts},
        )

    snap_dir = _snapshot_dir(job_id, data_dir)
    backup_root = snap_dir / "backups"
    if snap_dir.exists():
        shutil.rmtree(snap_dir)
    backup_root.mkdir(parents=True, exist_ok=True)

    manifest_files: list[dict[str, Any]] = []
    applied_records: list[dict[str, Any]] = []

    try:
        # Step 1: backup original raw bytes before mutating main workspace
        for item in changes:
            rel = item["path"]
            op = item["op"]
            repo_file = _safe_join(repo_root, rel)
            wt_file = _safe_join(worktree_path, rel)

            if op == "created" and not repo_file.exists():
                manifest_files.append({"path": rel, "op": "created", "post_sha256": None})
            elif repo_file.exists() and repo_file.is_file():
                backup_rel = f"backups/{rel}"
                backup_path = _safe_join(snap_dir, backup_rel)
                backup_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(repo_file, backup_path)
                effective_op = "deleted" if op == "deleted" or not wt_file.exists() else "modified"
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

            if op == "deleted":
                if repo_file.exists():
                    repo_file.unlink()
                    _cleanup_empty_parents(repo_file, repo_root)
            else:
                raw_bytes = wt_file.read_bytes()
                _write_bytes_atomic(repo_file, raw_bytes)
                entry["post_sha256"] = sha256_file(repo_file)
            applied_records.append(entry)

        manifest = {
            "version": 1,
            "job_id": job_id,
            "repo_root": str(repo_root.resolve()),
            "base_commit": base_commit,
            "applied_at": time.time(),
            "files": manifest_files,
        }
        atomic_write_json(_manifest_path(job_id, data_dir), manifest)
        return {
            "applied": [f["path"] for f in manifest_files],
            "snapshot_path": str(_manifest_path(job_id, data_dir)),
            "count": len(manifest_files),
        }
    except Exception:
        # Best-effort rollback for partial apply
        for entry in reversed(applied_records):
            rel = entry["path"]
            repo_file = _safe_join(repo_root, rel)
            backup_rel = entry.get("backup_relpath")
            if backup_rel:
                backup_path = _safe_join(snap_dir, backup_rel)
                if backup_path.exists():
                    _write_bytes_atomic(repo_file, backup_path.read_bytes())
            elif entry["op"] == "created" and repo_file.exists():
                repo_file.unlink(missing_ok=True)
                _cleanup_empty_parents(repo_file, repo_root)
        raise


def undo_snapshot(job_id: str, force: bool = False, data_dir: Path | None = None) -> dict[str, Any]:
    """Restore main workspace files from raw-byte snapshot with SHA-256 conflict protection."""
    mpath = _manifest_path(job_id, data_dir)
    if not mpath.exists():
        raise TurnoutError("SNAPSHOT_MISSING", f"未找到任务 {job_id} 的快照清单。")

    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    repo_root = Path(manifest["repo_root"]).resolve()
    snap_dir = mpath.parent
    files = manifest.get("files") or []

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
                if not repo_file.exists():
                    conflicts.append(f"{rel}（合入后已被删除）")
                elif expected and sha256_file(repo_file) != expected:
                    conflicts.append(f"{rel}（合入后已被人工修改）")
        if conflicts:
            raise TurnoutError(
                "UNDO_CONFLICT",
                "合入后目标文件已发生人工改动，已中止撤回（如确认覆盖请传 --force）。",
                {"conflicts": conflicts},
            )

    restored: list[str] = []
    removed: list[str] = []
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
            backup_rel = entry.get("backup_relpath")
            if not backup_rel:
                raise TurnoutError("SNAPSHOT_MISSING", f"快照缺少备份文件：{rel}")
            backup_path = _safe_join(snap_dir, backup_rel)
            if not backup_path.exists():
                raise TurnoutError("SNAPSHOT_MISSING", f"快照备份文件已丢失：{backup_path}")
            _write_bytes_atomic(repo_file, backup_path.read_bytes())
            restored.append(rel)

    return {
        "job_id": job_id,
        "restored": restored,
        "removed": removed,
    }
