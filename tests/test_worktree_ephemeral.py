import hashlib
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from server import jobs
from server.config import TurnoutError, snapshots_dir, worktrees_dir
from server.snapshot import apply_worktree_changes, sha256_file, undo_snapshot
from server.worktree import (
    create_worktree,
    generate_diff,
    get_changed_files,
    get_head_commit,
    has_uncommitted_changes,
    is_file_dirty_in_repo,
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
                remove_worktree(repo, wt, data_dir=data)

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
                remove_worktree(repo, wt, data_dir=data)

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
                remove_worktree(repo, wt, data_dir=data)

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
                remove_worktree(repo, wt, data_dir=data)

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
                remove_worktree(repo, wt, data_dir=data)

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
                remove_worktree(repo, wt, data_dir=data)

    def test_oversized_dirty_file_warns_in_workspace_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)

            clean_res = create_worktree("job_warn_clean", repo, data_dir=data)
            clean_wt = clean_res[0]
            try:
                self.assertEqual(clean_res["warnings"], [])
            finally:
                remove_worktree(repo, clean_wt, data_dir=data)

            (repo / "big.bin").write_bytes(b"x" * 4096)
            res = create_worktree("job_warn_oversize", repo, data_dir=data, max_file_bytes=1024)
            wt, repo_root, commit = res
            try:
                self.assertIn("warnings", res)
                warnings = res["warnings"]
                self.assertTrue(warnings)
                self.assertTrue(any("big.bin" in w for w in warnings))
                self.assertFalse((wt / "big.bin").exists())
            finally:
                remove_worktree(repo, wt, data_dir=data)

    def test_base_commit_detects_committed_and_uncommitted_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)

            wt, repo_root, base_commit = create_worktree("job_commit_base", repo, data_dir=data)
            try:
                # Subagent creates/modifies/deletes files and commits inside the worktree.
                (wt / "mod.txt").write_bytes(b"committed mod\n")
                (wt / "del.txt").unlink()
                (wt / "committed_new.txt").write_bytes(b"committed new\n")
                _git(wt, "add", "-A")
                _git(wt, "commit", "-m", "subagent commit")

                # Then makes uncommitted modifications/deletions/untracked files.
                (wt / "mod.txt").write_bytes(b"uncommitted final mod\n")
                (wt / "keep.txt").unlink()
                (wt / "uncommitted_new.txt").write_bytes(b"uncommitted new\n")

                changes = get_changed_files(wt, base_commit=base_commit)
                by_path = {c["path"]: c for c in changes}
                self.assertEqual(
                    sorted(by_path),
                    [
                        "committed_new.txt",
                        "del.txt",
                        "keep.txt",
                        "mod.txt",
                        "uncommitted_new.txt",
                    ],
                )
                self.assertEqual(by_path["mod.txt"]["op"], "modified")
                self.assertEqual(by_path["del.txt"]["op"], "deleted")
                self.assertEqual(by_path["keep.txt"]["op"], "deleted")
                self.assertEqual(by_path["committed_new.txt"]["op"], "created")
                self.assertEqual(by_path["uncommitted_new.txt"]["op"], "created")
                for item in changes:
                    self.assertIn(item["status"], {"modified", "created", "deleted"})
                    self.assertIn(item["op"], {"modified", "created", "deleted"})

                diff = generate_diff(wt, base_commit=base_commit)
                self.assertEqual(
                    [f["path"] for f in diff["files"]],
                    [c["path"] for c in changes],
                )
                text = diff["diff"]
                self.assertIn("+committed new", text)
                self.assertIn("+uncommitted final mod", text)
                self.assertIn("+uncommitted new", text)
                self.assertIn("-head del", text)
                self.assertIn("-keep", text)

                # Invalid/unreachable base_commit falls back to HEAD without crashing.
                fallback = get_changed_files(wt, base_commit="0" * 40)
                self.assertEqual(
                    sorted(c["path"] for c in fallback),
                    ["keep.txt", "mod.txt", "uncommitted_new.txt"],
                )
            finally:
                remove_worktree(repo, wt, data_dir=data)

    def test_is_file_dirty_in_repo_git_failure_is_not_fail_open(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)

            failed = subprocess.CompletedProcess(
                args=["git"], returncode=128, stdout=b"", stderr=b"fatal: simulated git failure"
            )
            with mock.patch("server.worktree._run_git", return_value=failed):
                with self.assertRaises(TurnoutError) as ctx:
                    is_file_dirty_in_repo(repo, "mod.txt")
            self.assertEqual(ctx.exception.code, "WORKTREE_ERROR")

            # A real non-repository directory also raises instead of returning False.
            not_repo = base / "not_repo"
            not_repo.mkdir()
            with self.assertRaises(TurnoutError) as ctx2:
                is_file_dirty_in_repo(not_repo, "anything.txt")
            self.assertEqual(ctx2.exception.code, "WORKTREE_ERROR")

    def test_generate_diff_bounds_large_untracked_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)

            wt, repo_root, commit = create_worktree("job_diff_big", repo, data_dir=data)
            try:
                (wt / "big_untracked.txt").write_bytes(b"A" * 5000 + b"\n")
                diff = generate_diff(wt, max_bytes=1024)
                self.assertTrue(diff["truncated"])
                self.assertIn("big_untracked.txt", diff["diff"])
                self.assertNotIn("A" * 2000, diff["diff"])
                self.assertLessEqual(
                    len(diff["diff"].encode("utf-8")),
                    1024 + len("\n... [diff truncated]\n"),
                )
            finally:
                remove_worktree(repo, wt, data_dir=data)

    def test_generate_diff_does_not_follow_untracked_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)
            secret = base / "secret.txt"
            secret.write_bytes(b"SECRET_SYMLINK_TARGET_CONTENT\n")

            wt, repo_root, commit = create_worktree("job_diff_link", repo, data_dir=data)
            try:
                link = wt / "leak_link.txt"
                try:
                    link.symlink_to(secret)
                except (OSError, NotImplementedError):
                    self.skipTest("当前环境不支持创建符号链接")
                diff = generate_diff(wt)
                self.assertIn("symlink omitted", diff["diff"])
                self.assertNotIn("SECRET_SYMLINK_TARGET_CONTENT", diff["diff"])
            finally:
                remove_worktree(repo, wt, data_dir=data)

    def test_remove_worktree_refuses_repo_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)

            with self.assertRaises(TurnoutError) as ctx:
                remove_worktree(repo, repo, data_dir=data)
            self.assertEqual(ctx.exception.code, "WORKTREE_ERROR")
            self.assertTrue((repo / "mod.txt").exists())

    def test_remove_worktree_refuses_repo_src_and_external_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            src = repo / "src"
            outside = base / "outside"
            repo.mkdir()
            data.mkdir()
            src.mkdir()
            outside.mkdir()
            (src / "app.py").write_text("keep\n", encoding="utf-8")
            (outside / "keep.txt").write_text("keep\n", encoding="utf-8")
            self._init_repo(repo)
            # Even if an attacker points worktree_path at an external dir or repo/src,
            # removal must be rejected and not delete anything.
            for target in (src, outside, data, worktrees_dir(data)):
                with self.assertRaises(TurnoutError) as ctx:
                    remove_worktree(repo, target, data_dir=data)
                self.assertEqual(ctx.exception.code, "WORKTREE_ERROR")
            self.assertTrue((src / "app.py").exists())
            self.assertTrue((outside / "keep.txt").exists())
            self.assertTrue((repo / "mod.txt").exists())

    def test_create_worktree_rejects_invalid_job_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)

            for bad_id in ("../escape", "job_ok/../../escape", "bad id", "job_name\\..\\x", ""):
                with self.assertRaises(TurnoutError):
                    create_worktree(bad_id, repo, data_dir=data)
            self.assertFalse((data / "worktrees").exists() and any((data / "worktrees").glob("job_*")))

    def test_create_worktree_rejects_symlinked_root_or_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            outside = base / "outside"
            repo.mkdir()
            data.mkdir()
            outside.mkdir()
            self._init_repo(repo)

            nested_link = data / "worktrees" / "job_link_escape"
            nested_link.parent.mkdir(parents=True, exist_ok=True)
            try:
                nested_link.symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("当前环境不支持创建目录符号链接")
            try:
                with self.assertRaises(TurnoutError) as ctx:
                    create_worktree("job_link_escape", repo, data_dir=data)
                self.assertEqual(ctx.exception.code, "WORKTREE_ERROR")
                self.assertEqual(list(outside.iterdir()), [])
            finally:
                if nested_link.is_symlink():
                    nested_link.unlink()

            # Symlinked worktrees root must also be rejected.
            data2 = base / "data2"
            data2.mkdir()
            (data2 / "worktrees").symlink_to(outside, target_is_directory=True)
            with self.assertRaises(TurnoutError) as ctx2:
                create_worktree("job_link_root", repo, data_dir=data2)
            self.assertEqual(ctx2.exception.code, "WORKTREE_ERROR")
            self.assertEqual(list(outside.iterdir()), [])

    def test_remove_worktree_refuses_symlinked_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            outside = base / "outside"
            repo.mkdir()
            data.mkdir()
            outside.mkdir()
            self._init_repo(repo)
            (outside / "keep.txt").write_text("keep\n", encoding="utf-8")
            (data / "worktrees").mkdir(parents=True, exist_ok=True)
            link = data / "worktrees" / "job_symlink_target"
            try:
                link.symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("当前环境不支持创建目录符号链接")
            with self.assertRaises(TurnoutError) as ctx:
                remove_worktree(repo, link, data_dir=data)
            self.assertEqual(ctx.exception.code, "WORKTREE_ERROR")
            self.assertTrue((outside / "keep.txt").exists())


    def _prepare_node_modules_repo(self, repo: Path) -> None:
        self._init_repo(repo)
        (repo / "node_modules" / "pkg").mkdir(parents=True)
        (repo / "node_modules" / "pkg" / "index.js").write_text(
            "export const x = 1;\n", encoding="utf-8"
        )
        (repo / "ui-src").mkdir()
        (repo / "ui-src" / "app.ts").write_text("console.log('app');\n", encoding="utf-8")
        _git(repo, "add", "ui-src/app.ts")
        _git(repo, "commit", "-m", "add ui-src")
        (repo / "ui-src" / "node_modules" / "dep").mkdir(parents=True)
        (repo / "ui-src" / "node_modules" / "dep" / "index.js").write_text(
            "module.exports = 1;\n", encoding="utf-8"
        )
        # Untracked parent: its node_modules must not be linked or created in the worktree.
        (repo / "untracked_dir" / "node_modules" / "pkg").mkdir(parents=True)
        (repo / "untracked_dir" / "node_modules" / "pkg" / "index.js").write_text(
            "nope\n", encoding="utf-8"
        )

    def test_node_modules_linked_into_worktree_and_excluded_from_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._prepare_node_modules_repo(repo)

            wt, repo_root, commit = create_worktree(
                "job_node_modules", repo, data_dir=data, worktree_base="head"
            )
            try:
                top_link = wt / "node_modules"
                sub_link = wt / "ui-src" / "node_modules"
                self.assertTrue(top_link.is_dir())
                self.assertTrue(sub_link.is_dir())
                self.assertEqual(
                    (top_link / "pkg" / "index.js").read_text(encoding="utf-8"),
                    "export const x = 1;\n",
                )
                self.assertEqual(
                    (sub_link / "dep" / "index.js").read_text(encoding="utf-8"),
                    "module.exports = 1;\n",
                )
                self.assertFalse((wt / "untracked_dir").exists())

                # node_modules was intentionally not gitignored; linked entries must still
                # never surface as changed/untracked files or diff content.
                self.assertEqual(get_changed_files(wt), [])
                diff = generate_diff(wt)
                self.assertEqual(diff["files"], [])
                self.assertEqual(diff["diff"], "")
            finally:
                remove_worktree(repo, wt, data_dir=data)

    def test_remove_worktree_unlinks_node_modules_preserving_repo_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._prepare_node_modules_repo(repo)

            wt, repo_root, commit = create_worktree(
                "job_node_modules_cleanup", repo, data_dir=data, worktree_base="head"
            )
            self.assertTrue((wt / "node_modules").is_dir())
            self.assertTrue((wt / "ui-src" / "node_modules").is_dir())

            remove_worktree(repo, wt, data_dir=data)
            self.assertFalse(wt.exists())
            self.assertEqual(
                (repo / "node_modules" / "pkg" / "index.js").read_text(encoding="utf-8"),
                "export const x = 1;\n",
            )
            self.assertEqual(
                (repo / "ui-src" / "node_modules" / "dep" / "index.js").read_text(
                    encoding="utf-8"
                ),
                "module.exports = 1;\n",
            )
            self.assertEqual(
                (repo / "untracked_dir" / "node_modules" / "pkg" / "index.js").read_text(
                    encoding="utf-8"
                ),
                "nope\n",
            )

    def _create_applied_job(
        self,
        data: Path,
        repo: Path,
        job_id: str,
        *,
        age_seconds: float = 0.0,
        with_snapshot: bool = True,
        handed_off_to: str | None = None,
        omit_snapshot_path_field: bool = False,
    ) -> tuple[Path, dict]:
        wt, _repo_root, _commit = create_worktree(job_id, repo, data_dir=data, worktree_base="head")
        manifest_path: Path | None = None
        if with_snapshot:
            sdir = snapshots_dir(data) / job_id
            sdir.mkdir(parents=True, exist_ok=True)
            manifest_path = sdir / "manifest.json"
            manifest_path.write_text('{"job_id": "%s", "entries": []}\n' % job_id, encoding="utf-8")
        ts = time.time() - age_seconds
        job: dict[str, object] = {
            "job_id": job_id,
            "status": "applied",
            "mode": "rw",
            "backend": "dsh",
            "changed_files": [],
            "repo_root": str(repo.resolve()),
            "worktree_path": str(wt),
            "created_at": ts,
            "finished_at": ts,
            "log_path": str(data / "logs" / f"{job_id}.log"),
        }
        if not omit_snapshot_path_field:
            job["snapshot_path"] = str(manifest_path) if manifest_path else None
        if handed_off_to is not None:
            job["worktree_handed_off_to"] = handed_off_to
        jobs.save_job(job, data_dir=data)
        return wt, job

    def test_cleanup_expired_keeps_fresh_applied_worktree_with_snapshot(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)
            wt, _ = self._create_applied_job(data, repo, "job_applied_fresh")
            try:
                result = jobs.cleanup_expired(data_dir=data)
                self.assertEqual(result["removed_applied_worktrees"], 0)
                self.assertTrue(wt.exists())
                stored = jobs.load_job("job_applied_fresh", data_dir=data)
                self.assertEqual(Path(str(stored["worktree_path"])).resolve(), wt.resolve())
            finally:
                remove_worktree(repo, wt, data_dir=data)

    def test_cleanup_expired_keeps_legacy_applied_job_using_job_id_manifest(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)
            wt, _ = self._create_applied_job(
                data,
                repo,
                "job_applied_legacy",
                with_snapshot=True,
                omit_snapshot_path_field=True,
            )
            try:
                result = jobs.cleanup_expired(data_dir=data)
                self.assertEqual(result["removed_applied_worktrees"], 0)
                self.assertTrue(wt.exists())
            finally:
                remove_worktree(repo, wt, data_dir=data)

    def test_cleanup_expired_removes_old_applied_worktree(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)
            wt, _ = self._create_applied_job(
                data, repo, "job_applied_old", age_seconds=30 * 86400
            )
            result = jobs.cleanup_expired(data_dir=data)
            self.assertEqual(result["removed_applied_worktrees"], 1)
            self.assertFalse(wt.exists())
            stored = jobs.load_job("job_applied_old", data_dir=data)
            self.assertIsNone(stored.get("worktree_path"))

    def test_cleanup_expired_removes_applied_worktree_with_missing_snapshot(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)
            wt, _ = self._create_applied_job(
                data, repo, "job_applied_nosnap", with_snapshot=False
            )
            result = jobs.cleanup_expired(data_dir=data)
            self.assertEqual(result["removed_applied_worktrees"], 1)
            self.assertFalse(wt.exists())
            stored = jobs.load_job("job_applied_nosnap", data_dir=data)
            self.assertIsNone(stored.get("worktree_path"))

    def test_cleanup_expired_preserves_handed_off_applied_worktree(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            self._init_repo(repo)
            wt, _ = self._create_applied_job(
                data,
                repo,
                "job_applied_handed",
                age_seconds=30 * 86400,
                with_snapshot=False,
                handed_off_to="job_successor",
            )
            try:
                result = jobs.cleanup_expired(data_dir=data)
                self.assertEqual(result["removed_applied_worktrees"], 0)
                self.assertTrue(wt.exists())
                stored = jobs.load_job("job_applied_handed", data_dir=data)
                self.assertEqual(Path(str(stored["worktree_path"])).resolve(), wt.resolve())
            finally:
                remove_worktree(repo, wt, data_dir=data)


if __name__ == "__main__":
    unittest.main()
