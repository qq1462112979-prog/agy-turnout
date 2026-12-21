import hashlib
import subprocess
import tempfile
import unittest
from pathlib import Path

from server.config import TurnoutError
from server.snapshot import apply_worktree_changes, sha256_file, undo_snapshot
from server.worktree import (
    create_worktree,
    generate_diff,
    get_changed_files,
    get_head_commit,
    has_uncommitted_changes,
    remove_worktree,
)


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        check=True,
        capture_output=True,
        shell=False,
    )
    return proc.stdout.decode("utf-8", errors="replace").strip()


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class TestWorktreeEphemeral(unittest.TestCase):
    def _init_repo(self, root: Path) -> None:
        _git(root, "init")
        _git(root, "config", "user.name", "Test")
        _git(root, "config", "user.email", "test@example.com")
        _git(root, "config", "core.autocrlf", "false")
        (root / "mod.txt").write_bytes(b"head mod\r\n")
        (root / "del.txt").write_bytes(b"head del\n")
        (root / "keep.txt").write_bytes(b"keep\n")
        _git(root, "add", "mod.txt", "del.txt", "keep.txt")
        _git(root, "commit", "-m", "init")

    def _make_dirty_wave1(self, repo: Path) -> None:
        (repo / "mod.txt").write_bytes(b"wave1 mod\r\n")
        (repo / "wave1_new.txt").write_bytes(b"wave1 untracked\n")
        (repo / "del.txt").unlink()

    def test_clean_repo_uses_head_directly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)
            head = get_head_commit(repo)

            wt, repo_root, commit = create_worktree("job_clean_1", repo, data_dir=data)
            try:
                self.assertEqual(commit, head)
                self.assertEqual(repo_root, repo.resolve())
                self.assertEqual((wt / "mod.txt").read_bytes(), b"head mod\r\n")
            finally:
                remove_worktree(repo, wt)

            # No temp index leftovers
            wt_root = data / "worktrees"
            leftovers = [p for p in wt_root.iterdir() if p.name.startswith(".tmp_idx_")]
            self.assertEqual(leftovers, [])

    def test_dirty_wave1_visible_to_wave2_incrementally(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)
            head_before = get_head_commit(repo)
            self._make_dirty_wave1(repo)
            # Warm git status so the main index stat cache is already refreshed.
            has_uncommitted_changes(repo)
            index_path = repo / ".git" / "index"
            index_hash_before = _file_hash(index_path)
            stashes_before = _git(repo, "stash", "list")

            wt, repo_root, commit = create_worktree("job_wave2", repo, data_dir=data)
            try:
                self.assertNotEqual(commit, head_before)
                # Wave 2 worktree sees all uncommitted Wave 1 changes
                self.assertEqual((wt / "mod.txt").read_bytes(), b"wave1 mod\r\n")
                self.assertEqual((wt / "wave1_new.txt").read_bytes(), b"wave1 untracked\n")
                self.assertFalse((wt / "del.txt").exists())

                # Wave 2 makes incremental edits
                (wt / "mod.txt").write_bytes(b"wave2 mod\r\n")
                (wt / "wave2_new.txt").write_bytes(b"wave2 untracked\n")
                (wt / "wave1_new.txt").write_bytes(b"wave1 updated by wave2\n")

                changes = get_changed_files(wt)
                paths = [c["path"] for c in changes]
                self.assertEqual(sorted(paths), ["mod.txt", "wave1_new.txt", "wave2_new.txt"])
                self.assertNotIn("del.txt", paths)

                diff = generate_diff(wt)
                self.assertIn("wave2 mod", diff["diff"])
                self.assertNotIn("head mod", diff["diff"])
                self.assertNotIn("new file mode 100644\n--- /dev/null\n+++ b/wave1_new.txt", diff["diff"])
                self.assertIn("wave2 untracked", diff["diff"])

                # Main branch HEAD, real index and stash untouched
                self.assertEqual(get_head_commit(repo), head_before)
                self.assertEqual(_file_hash(index_path), index_hash_before)
                self.assertEqual(_git(repo, "stash", "list"), stashes_before)
                self.assertEqual(_git(repo, "rev-parse", "--abbrev-ref", "HEAD"), _git(repo, "branch", "--show-current"))
                # Main workspace still holds uncommitted Wave 1 changes
                self.assertEqual((repo / "mod.txt").read_bytes(), b"wave1 mod\r\n")
                self.assertTrue((repo / "wave1_new.txt").exists())
                self.assertFalse((repo / "del.txt").exists())
            finally:
                remove_worktree(repo, wt)

    def test_apply_and_undo_on_top_of_uncommitted_wave1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)
            self._make_dirty_wave1(repo)
            wave1_mod = (repo / "mod.txt").read_bytes()
            wave1_new = (repo / "wave1_new.txt").read_bytes()

            wt, repo_root, commit = create_worktree("job_wave2_apply", repo, data_dir=data)
            try:
                (wt / "mod.txt").write_bytes(b"wave2 mod\r\n")
                (wt / "wave2_new.txt").write_bytes(b"wave2 untracked\n")

                res = apply_worktree_changes("job_wave2_apply", repo_root, wt, commit, data_dir=data)
                self.assertEqual(sorted(res["applied"]), ["mod.txt", "wave2_new.txt"])
                self.assertEqual((repo / "mod.txt").read_bytes(), b"wave2 mod\r\n")
                self.assertEqual((repo / "wave2_new.txt").read_bytes(), b"wave2 untracked\n")

                undo_res = undo_snapshot("job_wave2_apply", data_dir=data)
                self.assertEqual(undo_res["restored"], ["mod.txt"])
                self.assertEqual(undo_res["removed"], ["wave2_new.txt"])
                # Restores Wave 1 exact bytes, NOT old HEAD
                self.assertEqual((repo / "mod.txt").read_bytes(), wave1_mod)
                self.assertEqual((repo / "wave1_new.txt").read_bytes(), wave1_new)
                self.assertFalse((repo / "del.txt").exists())
                self.assertFalse((repo / "wave2_new.txt").exists())
            finally:
                remove_worktree(repo, wt)

    def test_concurrent_main_modification_triggers_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)
            self._make_dirty_wave1(repo)

            wt, repo_root, commit = create_worktree("job_wave2_conflict", repo, data_dir=data)
            try:
                (wt / "mod.txt").write_bytes(b"wave2 mod\r\n")
                # Main workspace changes during Wave 2
                (repo / "mod.txt").write_bytes(b"manual concurrent edit\r\n")

                with self.assertRaises(TurnoutError) as ctx:
                    apply_worktree_changes("job_wave2_conflict", repo_root, wt, commit, data_dir=data)
                self.assertEqual(ctx.exception.code, "APPLY_CONFLICT")
                self.assertIn("mod.txt", str(ctx.exception.details.get("conflicts")))

                # File newly added in main during Wave 2 also conflicts
                (wt / "wave2_new.txt").write_bytes(b"wave2 untracked\n")
                (repo / "wave2_new.txt").write_bytes(b"appeared concurrently\n")
                with self.assertRaises(TurnoutError) as ctx2:
                    apply_worktree_changes("job_wave2_conflict", repo_root, wt, commit, data_dir=data)
                self.assertEqual(ctx2.exception.code, "APPLY_CONFLICT")
            finally:
                remove_worktree(repo, wt)

    def test_head_base_preserves_legacy_behavior(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)
            head = get_head_commit(repo)
            self._make_dirty_wave1(repo)

            wt, repo_root, commit = create_worktree(
                "job_head_base", repo, data_dir=data, worktree_base="head"
            )
            try:
                self.assertEqual(commit, head)
                self.assertEqual((wt / "mod.txt").read_bytes(), b"head mod\r\n")
                self.assertTrue((wt / "del.txt").exists())
                self.assertFalse((wt / "wave1_new.txt").exists())
                self.assertEqual(get_changed_files(wt), [])
            finally:
                remove_worktree(repo, wt)

    def test_oversized_untracked_file_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)
            head = get_head_commit(repo)
            (repo / "small.txt").write_bytes(b"small\n")
            (repo / "big.bin").write_bytes(b"x" * 4096)

            wt, repo_root, commit = create_worktree(
                "job_oversize", repo, data_dir=data, max_file_bytes=1024
            )
            try:
                self.assertNotEqual(commit, head)
                self.assertEqual((wt / "small.txt").read_bytes(), b"small\n")
                self.assertFalse((wt / "big.bin").exists())
                self.assertEqual(get_changed_files(wt), [])
            finally:
                remove_worktree(repo, wt)


if __name__ == "__main__":
    unittest.main()
