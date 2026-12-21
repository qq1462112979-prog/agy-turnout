import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import server.snapshot as snapshot_module
from server.config import TurnoutError
from server.snapshot import apply_worktree_changes, sha256_file, undo_snapshot
from server.worktree import create_worktree, remove_worktree


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True, shell=False)


class TestSnapshot(unittest.TestCase):
    def _init_repo(self, root: Path) -> None:
        _git(root, "init")
        _git(root, "config", "user.name", "Test")
        _git(root, "config", "user.email", "test@example.com")
        _git(root, "config", "core.autocrlf", "false")
        (root / "mod.txt").write_bytes(b"line1\r\nline2\r\n")
        (root / "del.txt").write_bytes(b"to be deleted\n")
        (root / "other.txt").write_bytes(b"unrelated\n")
        _git(root, "add", "mod.txt", "del.txt", "other.txt")
        _git(root, "commit", "-m", "init")

    def test_apply_and_undo_roundtrip_preserves_raw_bytes_and_unrelated_dirty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)

            pre_mod_hash = sha256_file(repo / "mod.txt")
            pre_del_hash = sha256_file(repo / "del.txt")

            # Unrelated dirty file in main workspace MUST remain untouched
            (repo / "other.txt").write_bytes(b"user dirty edit\n")

            wt, repo_root, commit = create_worktree("job_snap_1", repo, data_dir=data)
            try:
                (wt / "mod.txt").write_bytes(b"line1\r\nchanged\r\n")
                (wt / "del.txt").unlink()
                (wt / "nested" / "new.txt").parent.mkdir(parents=True)
                (wt / "nested" / "new.txt").write_bytes(b"brand new\n")

                res = apply_worktree_changes("job_snap_1", repo_root, wt, commit, data_dir=data)
                self.assertEqual(res["count"], 3)
                self.assertEqual((repo / "mod.txt").read_bytes(), b"line1\r\nchanged\r\n")
                self.assertFalse((repo / "del.txt").exists())
                self.assertTrue((repo / "nested" / "new.txt").exists())
                self.assertEqual((repo / "other.txt").read_bytes(), b"user dirty edit\n")

                undo_res = undo_snapshot("job_snap_1", data_dir=data)
                self.assertEqual(len(undo_res["restored"]), 2)
                self.assertEqual(undo_res["removed"], ["nested/new.txt"])
                self.assertEqual(sha256_file(repo / "mod.txt"), pre_mod_hash)
                self.assertEqual(sha256_file(repo / "del.txt"), pre_del_hash)
                self.assertFalse((repo / "nested").exists())  # empty parent dir cleaned
                self.assertEqual((repo / "other.txt").read_bytes(), b"user dirty edit\n")
            finally:
                remove_worktree(repo, wt, data_dir=data)

    def test_apply_conflict_and_undo_conflict_protection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)

            wt, repo_root, commit = create_worktree("job_snap_2", repo, data_dir=data)
            try:
                (wt / "mod.txt").write_bytes(b"from worktree\n")
                (repo / "mod.txt").write_bytes(b"manual main edit\n")

                with self.assertRaises(TurnoutError) as ctx:
                    apply_worktree_changes("job_snap_2", repo_root, wt, commit, data_dir=data)
                self.assertEqual(ctx.exception.code, "APPLY_CONFLICT")

                # Force apply succeeds
                apply_worktree_changes("job_snap_2", repo_root, wt, commit, force=True, data_dir=data)

                # Post-apply manual edit triggers UNDO_CONFLICT
                (repo / "mod.txt").write_bytes(b"post apply manual edit\n")
                with self.assertRaises(TurnoutError) as ctx2:
                    undo_snapshot("job_snap_2", data_dir=data)
                self.assertEqual(ctx2.exception.code, "UNDO_CONFLICT")

                # Force undo restores pre-apply manual edit
                undo_snapshot("job_snap_2", force=True, data_dir=data)
                self.assertEqual((repo / "mod.txt").read_bytes(), b"manual main edit\n")
            finally:
                remove_worktree(repo, wt, data_dir=data)

    def test_snapshot_size_limit_blocks_huge_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)

            wt, repo_root, commit = create_worktree("job_snap_3", repo, data_dir=data)
            try:
                (wt / "big.bin").write_bytes(b"x" * 2048)
                with self.assertRaises(TurnoutError) as ctx:
                    apply_worktree_changes("job_snap_3", repo_root, wt, commit, max_file_bytes=1024, data_dir=data)
                self.assertEqual(ctx.exception.code, "SNAPSHOT_LIMIT_EXCEEDED")
            finally:
                remove_worktree(repo, wt, data_dir=data)

    def test_reapply_after_undo_roundtrip(self) -> None:
        from server.jobs import apply_job, list_jobs, save_job, undo_job

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)

            wt, repo_root, commit = create_worktree("job_snap_reapply", repo, data_dir=data)
            try:
                (wt / "reapply_probe.txt").write_bytes(b"hello reapply\n")
                save_job(
                    {
                        "job_id": "job_snap_reapply",
                        "status": "completed",
                        "backend": "opencode",
                        "repo_root": str(repo_root),
                        "base_commit": commit,
                        "worktree_path": str(wt),
                        "log_path": str(data / "logs" / "job_snap_reapply.log"),
                        "created_at": 1000.0,
                        "changed_files": ["reapply_probe.txt"],
                    },
                    data_dir=data,
                )

                # 1. Apply
                apply_job("job_snap_reapply", data_dir=data)
                self.assertTrue((repo / "reapply_probe.txt").exists())

                # 2. Undo (reverted, worktree still alive -> can_apply must be True!)
                undo_job("job_snap_reapply", data_dir=data)
                self.assertFalse((repo / "reapply_probe.txt").exists())
                listed = list_jobs(data_dir=data)
                self.assertEqual(listed[0]["status"], "reverted")
                self.assertTrue(listed[0]["can_apply"])

                # 3. Re-apply (cancel undo / redo)
                apply_job("job_snap_reapply", data_dir=data)
                self.assertEqual((repo / "reapply_probe.txt").read_bytes(), b"hello reapply\n")
                listed2 = list_jobs(data_dir=data)
                self.assertEqual(listed2[0]["status"], "applied")
                self.assertTrue(listed2[0]["can_undo"])
            finally:
                remove_worktree(repo, wt, data_dir=data)

    def test_undo_cleans_empty_parent_dirs_safely(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)
            (repo / "shared_dir").mkdir()
            (repo / "shared_dir" / "keep.txt").write_text("keep\n", encoding="utf-8")
            _git(repo, "add", "shared_dir/keep.txt")
            _git(repo, "commit", "-m", "add shared keep")

            wt, repo_root, commit = create_worktree("job_snap_dirs", repo, data_dir=data)
            try:
                (wt / "nested" / "deep").mkdir(parents=True)
                (wt / "nested" / "deep" / "only_created.txt").write_text("only created\n", encoding="utf-8")
                (wt / "shared_dir" / "sub_empty").mkdir(parents=True)
                (wt / "shared_dir" / "sub_empty" / "created_here.txt").write_text("created here\n", encoding="utf-8")

                apply_worktree_changes("job_snap_dirs", repo_root, wt, commit, data_dir=data)
                self.assertTrue((repo / "nested" / "deep" / "only_created.txt").exists())
                self.assertTrue((repo / "shared_dir" / "sub_empty" / "created_here.txt").exists())

                undo_snapshot("job_snap_dirs", data_dir=data)
                self.assertFalse((repo / "nested" / "deep" / "only_created.txt").exists())
                self.assertFalse((repo / "nested" / "deep").exists())
                self.assertFalse((repo / "nested").exists())
                self.assertFalse((repo / "shared_dir" / "sub_empty").exists())
                self.assertTrue((repo / "shared_dir").is_dir())
                self.assertTrue((repo / "shared_dir" / "keep.txt").is_file())
                self.assertTrue(repo.exists())
            finally:
                remove_worktree(repo, wt, data_dir=data)

    def test_undo_rejects_manifest_missing_post_sha256(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)

            wt, repo_root, commit = create_worktree("job_snap_nosha", repo, data_dir=data)
            try:
                (wt / "mod.txt").write_bytes(b"changed in worktree\n")
                apply_worktree_changes("job_snap_nosha", repo_root, wt, commit, data_dir=data)
                self.assertEqual((repo / "mod.txt").read_bytes(), b"changed in worktree\n")

                manifest_path = data / "snapshots" / "job_snap_nosha" / "manifest.json"
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                for entry in manifest["files"]:
                    if entry["path"] == "mod.txt":
                        entry.pop("post_sha256", None)
                manifest_path.write_text(
                    json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                )

                with self.assertRaises(TurnoutError) as ctx:
                    undo_snapshot("job_snap_nosha", data_dir=data)
                self.assertEqual(ctx.exception.code, "UNDO_CONFLICT")
                # Workspace must stay untouched when a post_sha256 is missing.
                self.assertEqual((repo / "mod.txt").read_bytes(), b"changed in worktree\n")
            finally:
                remove_worktree(repo, wt, data_dir=data)

    def test_undo_missing_backup_does_not_delete_created_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)

            wt, repo_root, commit = create_worktree("job_snap_nobak", repo, data_dir=data)
            try:
                (wt / "mod.txt").write_bytes(b"new mod bytes\n")
                (wt / "created_new.txt").write_bytes(b"brand new file\n")
                apply_worktree_changes("job_snap_nobak", repo_root, wt, commit, data_dir=data)
                self.assertEqual((repo / "created_new.txt").read_bytes(), b"brand new file\n")

                manifest_path = data / "snapshots" / "job_snap_nobak" / "manifest.json"
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                backup_rel = next(
                    entry["backup_relpath"] for entry in manifest["files"] if entry.get("backup_relpath")
                )
                (manifest_path.parent / backup_rel).unlink()

                with self.assertRaises(TurnoutError) as ctx:
                    undo_snapshot("job_snap_nobak", data_dir=data)
                self.assertEqual(ctx.exception.code, "SNAPSHOT_MISSING")
                # No created file deleted and no modified file overwritten on missing backup.
                self.assertTrue((repo / "created_new.txt").exists())
                self.assertEqual((repo / "created_new.txt").read_bytes(), b"brand new file\n")
                self.assertEqual((repo / "mod.txt").read_bytes(), b"new mod bytes\n")
            finally:
                remove_worktree(repo, wt, data_dir=data)

    def test_apply_rejects_directory_target_with_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)

            wt, repo_root, commit = create_worktree("job_snap_dir_target", repo, data_dir=data)
            try:
                (wt / "dir_target").write_bytes(b"from worktree\n")
                (repo / "dir_target").mkdir()

                with self.assertRaises(TurnoutError) as ctx:
                    apply_worktree_changes(
                        "job_snap_dir_target", repo_root, wt, commit, force=True, data_dir=data
                    )
                self.assertEqual(ctx.exception.code, "APPLY_CONFLICT")
                self.assertTrue((repo / "dir_target").is_dir())
            finally:
                remove_worktree(repo, wt, data_dir=data)

    def test_apply_rejects_missing_worktree_file_without_deleting_main(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)

            wt, repo_root, commit = create_worktree("job_snap_missing_wt", repo, data_dir=data)
            try:
                original = (repo / "mod.txt").read_bytes()
                (wt / "mod.txt").unlink()
                fake_changes = [{"path": "mod.txt", "status": " M", "op": "modified"}]
                with patch("server.snapshot.get_changed_files", return_value=fake_changes):
                    with self.assertRaises(TurnoutError) as ctx:
                        apply_worktree_changes(
                            "job_snap_missing_wt", repo_root, wt, commit, force=True, data_dir=data
                        )
                self.assertEqual(ctx.exception.code, "APPLY_CONFLICT")
                self.assertEqual((repo / "mod.txt").read_bytes(), original)
                self.assertFalse((data / "snapshots" / "job_snap_missing_wt").exists())
            finally:
                remove_worktree(repo, wt, data_dir=data)

    def test_apply_rollback_failure_retains_tmp_snap_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)

            wt, repo_root, commit = create_worktree("job_snap_rbfail", repo, data_dir=data)
            try:
                original_mod = (repo / "mod.txt").read_bytes()
                new_mod = b"new mod bytes\n"
                (wt / "mod.txt").write_bytes(new_mod)
                (wt / "zz_new.txt").write_bytes(b"new file\n")
                real_write = snapshot_module._write_bytes_atomic

                def flaky_write(target: Path, data_bytes: bytes) -> None:
                    if target.name == "zz_new.txt":
                        raise OSError("simulated apply write failure")
                    if target.name == "mod.txt" and data_bytes == original_mod:
                        raise OSError("simulated rollback write failure")
                    real_write(target, data_bytes)

                with patch("server.snapshot._write_bytes_atomic", side_effect=flaky_write):
                    with self.assertRaises(TurnoutError) as ctx:
                        apply_worktree_changes(
                            "job_snap_rbfail", repo_root, wt, commit, data_dir=data
                        )
                self.assertEqual(ctx.exception.code, "APPLY_ROLLBACK_FAILED")
                tmp_snap_dir = Path(ctx.exception.details["tmp_snap_dir"])
                self.assertTrue(tmp_snap_dir.is_dir())
                self.assertTrue((tmp_snap_dir / "backups" / "mod.txt").is_file())
                self.assertTrue(
                    any(item["path"] == "mod.txt" for item in ctx.exception.details["rollback_errors"])
                )
                self.assertEqual((repo / "mod.txt").read_bytes(), new_mod)
                self.assertFalse((repo / "zz_new.txt").exists())
            finally:
                remove_worktree(repo, wt, data_dir=data)

    def test_undo_rejects_corrupted_backup_hash_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)

            wt, repo_root, commit = create_worktree("job_snap_corrupt", repo, data_dir=data)
            try:
                (wt / "mod.txt").write_bytes(b"post apply bytes\n")
                (wt / "created_extra.txt").write_bytes(b"created\n")
                apply_worktree_changes("job_snap_corrupt", repo_root, wt, commit, data_dir=data)
                manifest_path = data / "snapshots" / "job_snap_corrupt" / "manifest.json"
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                mod_entry = next(entry for entry in manifest["files"] if entry["path"] == "mod.txt")
                backup_path = manifest_path.parent / mod_entry["backup_relpath"]
                backup_path.write_bytes(b"corrupted backup bytes\n")

                with self.assertRaises(TurnoutError) as ctx:
                    undo_snapshot("job_snap_corrupt", data_dir=data)
                self.assertEqual(ctx.exception.code, "SNAPSHOT_CORRUPT")
                self.assertEqual((repo / "mod.txt").read_bytes(), b"post apply bytes\n")
                self.assertEqual((repo / "created_extra.txt").read_bytes(), b"created\n")
            finally:
                remove_worktree(repo, wt, data_dir=data)

    def test_undo_mid_failure_rolls_back_to_applied_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)

            wt, repo_root, commit = create_worktree("job_snap_undofail", repo, data_dir=data)
            try:
                (wt / "mod.txt").write_bytes(b"post apply mod\n")
                (wt / "del.txt").unlink()
                (wt / "zz_created.txt").write_bytes(b"post apply created\n")
                apply_worktree_changes("job_snap_undofail", repo_root, wt, commit, data_dir=data)
                self.assertFalse((repo / "del.txt").exists())

                real_write = snapshot_module._write_bytes_atomic
                state = {"failed": False}

                def flaky_write(target: Path, data_bytes: bytes) -> None:
                    if (
                        target.name == "mod.txt"
                        and not state["failed"]
                        and data_bytes != b"post apply mod\n"
                    ):
                        state["failed"] = True
                        raise OSError("simulated undo write failure")
                    real_write(target, data_bytes)

                with patch("server.snapshot._write_bytes_atomic", side_effect=flaky_write):
                    with self.assertRaises(OSError):
                        undo_snapshot("job_snap_undofail", data_dir=data)
                self.assertTrue(state["failed"])
                self.assertEqual((repo / "mod.txt").read_bytes(), b"post apply mod\n")
                self.assertFalse((repo / "del.txt").exists())
                self.assertEqual((repo / "zz_created.txt").read_bytes(), b"post apply created\n")
                leftover = [
                    path
                    for path in (data / "snapshots").iterdir()
                    if path.name.startswith(".job_snap_undofail.undo.")
                ]
                self.assertEqual(leftover, [])
            finally:
                remove_worktree(repo, wt, data_dir=data)

    def test_apply_rejects_missing_base_commit_without_force(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)

            wt, repo_root, commit = create_worktree("job_snap_nobase", repo, data_dir=data)
            try:
                original = (repo / "mod.txt").read_bytes()
                (wt / "mod.txt").write_bytes(b"changed\n")

                with self.assertRaises(TurnoutError) as ctx:
                    apply_worktree_changes("job_snap_nobase", repo_root, wt, "", data_dir=data)
                self.assertEqual(ctx.exception.code, "APPLY_CONFLICT")
                self.assertEqual((repo / "mod.txt").read_bytes(), original)
                self.assertFalse((data / "snapshots" / "job_snap_nobase").exists())

                with patch(
                    "server.snapshot.get_head_commit",
                    side_effect=TurnoutError("WORKTREE_ERROR", "no head"),
                ):
                    with self.assertRaises(TurnoutError) as ctx2:
                        apply_worktree_changes("job_snap_nobase", repo_root, wt, commit, data_dir=data)
                self.assertEqual(ctx2.exception.code, "APPLY_CONFLICT")
                self.assertEqual((repo / "mod.txt").read_bytes(), original)

                res = apply_worktree_changes(
                    "job_snap_nobase", repo_root, wt, "", force=True, data_dir=data
                )
                self.assertEqual(res["count"], 1)
                self.assertEqual((repo / "mod.txt").read_bytes(), b"changed\n")
            finally:
                remove_worktree(repo, wt, data_dir=data)


if __name__ == "__main__":
    unittest.main()
