"""v1.6 review-loop guard tests: scope whitelist, change fingerprint, auto_apply blocking, swarm rollback."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Iterator
from unittest import mock

from server import adapters, config, jobs, swarm
from server.config import TurnoutError
from server.worktree import (
    build_change_fingerprint,
    check_files_out_of_scope,
    format_change_fingerprint_compact,
    get_changed_files,
    get_worktree_numstat,
    is_test_file_path,
    normalize_scope_paths,
    remove_worktree,
)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        check=True,
        capture_output=True,
        shell=False,
    )


@contextlib.contextmanager
def _recursion_depth_unset() -> Iterator[None]:
    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("AGY_TURNOUT_DEPTH", None)
        yield


def _init_repo(root: Path, files: dict[str, bytes]) -> str:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init")
    _git(root, "config", "user.name", "Turnout Test")
    _git(root, "config", "user.email", "turnout-test@example.com")
    _git(root, "config", "core.autocrlf", "false")
    for rel, data in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    _git(root, "add", ".")
    _git(root, "commit", "-m", "init")
    return subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=str(root),
        check=True,
        capture_output=True,
        text=True,
        shell=False,
    ).stdout.strip()


class TestScopeAndPathPureFunctions(unittest.TestCase):
    def test_normalize_scope_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            inside = str(repo / "server" / "jobs.py")
            outside = str(Path(tmp) / "other" / "x.py")
            normalized = normalize_scope_paths(
                [
                    "server/jobs.py:10-20",
                    "server/jobs.py:5",
                    "server\\adapters\\",
                    "./docs/README.md",
                    "../secret.py",
                    "a/../../escape.py",
                    "server\\jobs.py",
                    inside + ":1-2",
                    outside,
                    "",
                    123,
                ],
                repo_root=str(repo),
            )
            self.assertEqual(
                normalized,
                ["server/jobs.py", "server/adapters", "docs/README.md"],
            )

        self.assertEqual(normalize_scope_paths(None), [])
        self.assertEqual(normalize_scope_paths(["server/adapters/"]), ["server/adapters"])
        self.assertEqual(normalize_scope_paths(["."], repo_root="/tmp/repo"), ["."])

    def test_check_files_out_of_scope(self) -> None:
        self.assertEqual(check_files_out_of_scope(["a.py"], None), [])
        self.assertEqual(check_files_out_of_scope(["a.py"], []), [])
        self.assertEqual(check_files_out_of_scope([{"path": "a.py"}], ["."]), [])
        self.assertEqual(check_files_out_of_scope([{"path": "server/jobs.py"}], ["server/jobs.py:10-20"]), [])
        self.assertEqual(
            check_files_out_of_scope(
                ["server/adapters/base.py", {"path": "server/adapters/shim.py"}],
                ["server/adapters/"],
            ),
            [],
        )
        # Strict directory boundary: server/job must NOT match server/jobs.py.
        self.assertEqual(
            check_files_out_of_scope(["server/jobs.py"], ["server/job"]),
            ["server/jobs.py"],
        )
        oos = check_files_out_of_scope(
            [
                {"path": "server/jobs.py"},
                "tests/test_jobs.py",
                "server\\jobs.py",
                "extra.py",
            ],
            ["server/jobs.py"],
        )
        self.assertEqual(oos, ["tests/test_jobs.py", "extra.py"])

    def test_check_files_out_of_scope_invalid_declared_marks_all_oos(self) -> None:
        changed = ["server/jobs.py", {"path": "tests/test_jobs.py"}, "extra.py"]
        for declared in (["../x"], ["/outside"], [123], [""], ["a/../../escape.py"]):
            self.assertEqual(
                check_files_out_of_scope(changed, declared),  # type: ignore[arg-type]
                ["server/jobs.py", "tests/test_jobs.py", "extra.py"],
                declared,
            )
        self.assertEqual(check_files_out_of_scope(changed, None), [])
        self.assertEqual(check_files_out_of_scope(changed, []), [])

    def test_is_test_file_path(self) -> None:
        for path in (
            "tests/test_a.py",
            "server/tests/helpers.py",
            "test/foo.js",
            "src/__tests__/foo.js",
            "test_foo.py",
            "pkg/foo_test.py",
            "pkg/foo.test.ts",
            "pkg/foo.test.tsx",
            "pkg/foo.test.js",
            "pkg/foo.test.jsx",
            "pkg/foo.spec.ts",
            "pkg/foo.spec.tsx",
            "pkg/foo.spec.js",
            "pkg/foo.spec.jsx",
            "tests\\win\\test_x.py",
        ):
            self.assertTrue(is_test_file_path(path), path)
        for path in ("server/jobs.py", "src/latest/foo.py", "contest.py", ""):
            self.assertFalse(is_test_file_path(path), path)


class TestChangeFingerprint(unittest.TestCase):
    def test_numstat_fingerprint_and_format(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            base = _init_repo(
                repo,
                {
                    "server/jobs.py": b"line1\nline2\nline3\n",
                    "tests/test_jobs.py": b"t1\n",
                },
            )
            (repo / "server" / "jobs.py").write_bytes(
                b"line1\nline2 changed\nline3\nline4\nline5\n"
            )
            (repo / "tests" / "test_jobs.py").write_bytes(b"t1\nt2\n")
            (repo / "new.txt").write_bytes(b"n1\nn2\nn3\n")
            (repo / "bin.dat").write_bytes(b"\x00\x01\x02binary")

            changes = get_changed_files(repo, base_commit=base)
            numstat = get_worktree_numstat(str(repo), base_commit=base, changed_files=changes)
            self.assertEqual(numstat["server/jobs.py"], {"added": 3, "deleted": 1, "binary": False})
            self.assertEqual(numstat["tests/test_jobs.py"], {"added": 1, "deleted": 0, "binary": False})
            self.assertEqual(numstat["new.txt"], {"added": 3, "deleted": 0, "binary": False})
            self.assertEqual(numstat["bin.dat"], {"added": 0, "deleted": 0, "binary": True})

            declared = ["server/jobs.py", "tests/test_jobs.py", "new.txt", "bin.dat"]
            fp = build_change_fingerprint(
                str(repo),
                changes,
                declared_files=declared,
                repo_root=str(repo),
                base_commit=base,
            )
            self.assertIsNotNone(fp)
            assert fp is not None
            self.assertEqual(fp["files_changed"], 4)
            self.assertEqual(fp["total_added"], 7)
            self.assertEqual(fp["total_deleted"], 1)
            self.assertEqual(fp["flags"], ["TESTS_MODIFIED"])
            self.assertEqual(fp["out_of_scope_files"], [])
            by_path = {item["path"]: item for item in fp["files"]}
            self.assertEqual(by_path["new.txt"], {"path": "new.txt", "op": "created", "added": 3, "deleted": 0})
            self.assertTrue(by_path["bin.dat"].get("binary"))

            compact = format_change_fingerprint_compact(fp)
            self.assertIn("diff: +7/-1 (4 files:", compact)
            self.assertIn("server/jobs.py +3/-1", compact)
            self.assertIn("new.txt +3/-0", compact)
            self.assertIn("bin.dat (bin)", compact)
            self.assertIn("flags=TESTS_MODIFIED", compact)

            oos_fp = build_change_fingerprint(
                str(repo),
                changes,
                declared_files=["server/jobs.py"],
                repo_root=str(repo),
                base_commit=base,
            )
            assert oos_fp is not None
            self.assertEqual(oos_fp["flags"], ["OUT_OF_SCOPE_EDIT", "TESTS_MODIFIED"])
            self.assertIn("tests/test_jobs.py", oos_fp["out_of_scope_files"])
            self.assertIn("oos=", format_change_fingerprint_compact(oos_fp))

    def test_large_deletion_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            base = _init_repo(repo, {"del.txt": "".join(f"l{i}\n" for i in range(40)).encode()})
            (repo / "del.txt").unlink()
            changes = get_changed_files(repo, base_commit=base)
            fp = build_change_fingerprint(str(repo), changes, declared_files=["del.txt"], base_commit=base)
            assert fp is not None
            self.assertEqual(fp["total_deleted"], 40)
            self.assertIn("LARGE_DELETION", fp["flags"])

            parent = Path(tmp) / "repo2"
            base2 = _init_repo(
                parent,
                {
                    "a.txt": "".join(f"a{i}\n" for i in range(25)).encode(),
                    "b.txt": "".join(f"b{i}\n" for i in range(25)).encode(),
                },
            )
            (parent / "a.txt").write_bytes(b"")
            (parent / "b.txt").write_bytes(b"")
            changes2 = get_changed_files(parent, base_commit=base2)
            fp2 = build_change_fingerprint(
                str(parent),
                changes2,
                declared_files=["a.txt", "b.txt"],
                base_commit=base2,
            )
            assert fp2 is not None
            self.assertEqual(fp2["total_deleted"], 50)
            self.assertIn("LARGE_DELETION", fp2["flags"])

    def test_fingerprint_truncates_to_20_and_keeps_oos(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            base = _init_repo(repo, {"seed.txt": b"seed\n"})
            declared: list[str] = []
            for i in range(20):
                name = f"f{i:02d}.txt"
                declared.append(name)
                (repo / name).write_bytes(b"x\n")
            (repo / "zz_oos.txt").write_bytes(b"oos\n")
            changes = get_changed_files(repo, base_commit=base)
            fp = build_change_fingerprint(
                str(repo),
                changes,
                declared_files=declared,
                repo_root=str(repo),
                base_commit=base,
            )
            assert fp is not None
            self.assertEqual(fp["files_changed"], 21)
            self.assertEqual(len(fp["files"]), 20)
            self.assertEqual(fp.get("truncated_files"), 1)
            kept = [item["path"] for item in fp["files"]]
            self.assertIn("zz_oos.txt", kept)
            self.assertNotIn("f19.txt", kept)
            self.assertEqual(fp["out_of_scope_files"], ["zz_oos.txt"])
            self.assertEqual(fp["flags"], ["OUT_OF_SCOPE_EDIT"])

    def test_format_compact_max_files_and_oos_limit(self) -> None:
        fp = {
            "files_changed": 10,
            "total_added": 100,
            "total_deleted": 5,
            "files": [
                {"path": f"f{i}.py", "op": "modified", "added": 10, "deleted": 0}
                for i in range(10)
            ],
            "flags": ["OUT_OF_SCOPE_EDIT", "TESTS_MODIFIED"],
            "out_of_scope_files": [f"a{i}.py" for i in range(7)],
        }
        text = format_change_fingerprint_compact(fp, max_files=3)
        self.assertIn("diff: +100/-5 (10 files: f0.py +10/-0, f1.py +10/-0, f2.py +10/-0, +7 more)", text)
        self.assertIn("flags=OUT_OF_SCOPE_EDIT,TESTS_MODIFIED", text)
        self.assertIn("oos=a0.py,a1.py,a2.py,a3.py,a4.py,+2", text)
        self.assertEqual(format_change_fingerprint_compact(None), "")
        self.assertEqual(format_change_fingerprint_compact({"files_changed": 0}), "")

    def test_format_compact_escapes_control_chars_in_paths(self) -> None:
        fp = {
            "files_changed": 2,
            "total_added": 2,
            "total_deleted": 0,
            "files": [
                {"path": "a\nb\tc\x1b\x7f.py", "op": "modified", "added": 1, "deleted": 0},
                {"path": "ok.py", "op": "modified", "added": 1, "deleted": 0},
            ],
            "flags": ["OUT_OF_SCOPE_EDIT"],
            "out_of_scope_files": ["oos\nline.py", "ok.py"],
        }
        text = format_change_fingerprint_compact(fp)
        self.assertNotIn("\n", text)
        self.assertNotIn("\r", text)
        self.assertNotIn("\t", text)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\x7f", text)
        self.assertIn("a\\nb\\tc\\x1b\\x7f.py +1/-0", text)
        self.assertIn("oos\\nline.py", text)

    def test_numstat_invalid_base_commit_falls_back_to_head(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            _init_repo(repo, {"a.txt": b"line1\nline2\n"})
            (repo / "a.txt").write_bytes(b"line1\nline2 changed\nline3\n")
            changes = get_changed_files(repo, base_commit="no-such-ref-1234567890")
            numstat = get_worktree_numstat(
                str(repo),
                base_commit="no-such-ref-1234567890",
                changed_files=changes,
            )
            self.assertEqual(numstat.get("a.txt"), {"added": 2, "deleted": 1, "binary": False})

    def test_numstat_skips_symlink_untracked_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            _init_repo(repo, {"keep.txt": b"keep\n"})
            outside = Path(tmp) / "outside.txt"
            outside.write_bytes(b"secret1\nsecret2\n")
            link = repo / "link.txt"
            try:
                os.symlink(outside, link)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"symlinks unavailable: {exc}")
            (repo / "new.txt").write_bytes(b"n1\nn2\n")
            changes = [
                {"path": "link.txt", "op": "created"},
                {"path": "new.txt", "op": "created"},
                {"path": "../outside.txt", "op": "created"},
            ]
            numstat = get_worktree_numstat(str(repo), changed_files=changes)
            self.assertNotIn("link.txt", numstat)
            self.assertNotIn("../outside.txt", numstat)
            self.assertEqual(numstat.get("new.txt"), {"added": 2, "deleted": 0, "binary": False})

    def test_numstat_respects_core_autocrlf_true(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            _git(repo, "init")
            _git(repo, "config", "user.name", "Turnout Test")
            _git(repo, "config", "user.email", "turnout-test@example.com")
            _git(repo, "config", "core.autocrlf", "true")
            lines = [f"line{i}\r\n" for i in range(60)]
            (repo / "a.txt").write_bytes("".join(lines).encode("ascii"))
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "init")
            base = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=str(repo),
                check=True,
                capture_output=True,
                text=True,
                shell=False,
            ).stdout.strip()
            lines[10] = "line10 changed\r\n"
            (repo / "a.txt").write_bytes("".join(lines).encode("ascii"))
            changes = get_changed_files(repo, base_commit=base)
            numstat = get_worktree_numstat(str(repo), base_commit=base, changed_files=changes)
            self.assertEqual(numstat.get("a.txt"), {"added": 1, "deleted": 1, "binary": False})
            fp = build_change_fingerprint(
                str(repo), changes, declared_files=["a.txt"], base_commit=base
            )
            assert fp is not None
            self.assertNotIn("LARGE_DELETION", fp["flags"])


class TestReviewGuardEndToEnd(unittest.TestCase):
    def _fake_plan(self, script: str) -> adapters.CommandPlan:
        return adapters.CommandPlan(
            backend="dsh",
            backend_type="dsh",
            model="",
            argv=[sys.executable, "-c", script],
            resolved_command=sys.executable,
        )

    def _write_config(self, data_dir: Path, apply_policy: str = "auto_apply") -> None:
        cfg, _, _ = config.load_config(data_dir)
        cfg["apply_policy"] = apply_policy
        dsh = cfg["backends"]["dsh"]
        dsh["enabled"] = True
        dsh["command"] = sys.executable
        dsh["env_passthrough"] = []
        config.save_config(cfg, data_dir)

    def _cleanup_worktrees(self, repo: Path, data_dir: Path, known_wt: Path | None) -> None:
        candidates: list[Path] = []
        if known_wt is not None:
            candidates.append(known_wt)
        wt_root = config.worktrees_dir(data_dir)
        if wt_root.exists():
            for child in wt_root.iterdir():
                if child.is_dir() and child not in candidates:
                    candidates.append(child)
        for wt in candidates:
            if wt.exists():
                remove_worktree(repo, wt, data_dir=data_dir)

    def _run_job(self, repo: Path, data_dir: Path, script: str, **kwargs) -> dict:
        plan = self._fake_plan(script)
        with _recursion_depth_unset():
            with mock.patch("server.jobs.build_command", return_value=plan):
                with mock.patch("server.jobs.select_backend", return_value=("dsh", {"env_passthrough": []})):
                    return jobs.start_job(
                        str(repo),
                        "edit files",
                        mode="rw",
                        use_worktree=True,
                        wait_sec=10,
                        data_dir=data_dir,
                        **kwargs,
                    )

    def test_auto_apply_blocks_oos_then_manual_apply_force_override(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            data.mkdir()
            _init_repo(repo, {"hello.txt": b"v1\n"})
            self._write_config(data)

            script = (
                "from pathlib import Path; "
                "Path('hello.txt').write_text('v2\\n', encoding='utf-8'); "
                "Path('extra.txt').write_text('extra\\n', encoding='utf-8'); "
                "print('done')"
            )
            wt_path: Path | None = None
            try:
                res = self._run_job(repo, data, script, files=["hello.txt"])
                self.assertEqual(res["status"], "completed")
                self.assertIs(res["auto_applied"], False)
                self.assertEqual(res.get("error_code"), "OUT_OF_SCOPE_EDIT")
                self.assertIn("OUT_OF_SCOPE_EDIT", res.get("warning") or "")
                self.assertIn("extra.txt", res.get("warning") or "")
                self.assertIn("extra.txt", res.get("out_of_scope_files") or [])
                self.assertIn("change_fingerprint", res)
                self.assertIs(res["can_apply"], True)
                self.assertIs(res["can_discard"], True)
                self.assertEqual((repo / "hello.txt").read_bytes(), b"v1\n")
                self.assertFalse((repo / "extra.txt").exists())
                wt_path = Path(str(res["worktree_path"]))
                self.assertTrue(wt_path.exists())

                with self.assertRaises(TurnoutError) as ctx:
                    jobs.apply_job(res["job_id"], force=False, data_dir=data)
                self.assertEqual(ctx.exception.code, "OUT_OF_SCOPE_EDIT")
                self.assertIn("extra.txt", ctx.exception.details.get("out_of_scope_files") or [])
                self.assertEqual((repo / "hello.txt").read_bytes(), b"v1\n")
                self.assertFalse((repo / "extra.txt").exists())
                self.assertTrue(wt_path.exists())

                forced = jobs.apply_job(res["job_id"], force=True, data_dir=data)
                self.assertEqual(forced["status"], "applied")
                self.assertIs(forced.get("out_of_scope_override"), True)
                self.assertIn("extra.txt", forced.get("out_of_scope_files") or [])
                self.assertEqual((repo / "hello.txt").read_text(encoding="utf-8"), "v2\n")
                self.assertEqual((repo / "extra.txt").read_text(encoding="utf-8"), "extra\n")
            finally:
                self._cleanup_worktrees(repo, data, wt_path)

    def test_auto_apply_allows_when_files_empty(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            data.mkdir()
            _init_repo(repo, {"hello.txt": b"v1\n"})
            self._write_config(data)
            script = (
                "from pathlib import Path; "
                "Path('hello.txt').write_text('v2\\n', encoding='utf-8'); "
                "print('done')"
            )
            wt_path: Path | None = None
            try:
                res = self._run_job(repo, data, script, files=[])
                self.assertEqual(res["status"], "applied")
                self.assertIs(res["auto_applied"], True)
                self.assertEqual((repo / "hello.txt").read_text(encoding="utf-8"), "v2\n")
                if res.get("worktree_path"):
                    wt_path = Path(str(res["worktree_path"]))
            finally:
                self._cleanup_worktrees(repo, data, wt_path)

    def test_swarm_apply_blocks_oos_and_rolls_back_prior_jobs(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            data.mkdir()
            _init_repo(repo, {"a.txt": b"base-a\n", "b.txt": b"base-b\n"})
            self._write_config(data, apply_policy="review")

            def _start(script: str, files: list[str], swarm_id: str) -> dict:
                return self._run_job(
                    repo,
                    data,
                    script,
                    files=files,
                    swarm_id=swarm_id,
                )

            sid = "swm_v16_oos"
            j1 = _start(
                "from pathlib import Path; Path('a.txt').write_text('new-a\\n', encoding='utf-8'); print('done')",
                ["a.txt"],
                sid,
            )
            j2 = _start(
                "from pathlib import Path; Path('b.txt').write_text('new-b\\n', encoding='utf-8'); "
                "Path('oops.txt').write_text('oops\\n', encoding='utf-8'); print('done')",
                ["b.txt"],
                sid,
            )
            self.assertEqual(j1["status"], "completed", j1.get("error"))
            self.assertEqual(j2["status"], "completed", j2.get("error"))
            try:
                with self.assertRaises(TurnoutError) as ctx:
                    swarm.apply_swarm(sid, data_dir=data)
                self.assertEqual(ctx.exception.code, "OUT_OF_SCOPE_EDIT")
                details = ctx.exception.details
                self.assertEqual(details["failed_job_id"], j2["job_id"])
                self.assertEqual(details["rolled_back_job_ids"], [j1["job_id"]])
                self.assertIn("oops.txt", details.get("out_of_scope_files") or [])
                self.assertEqual((repo / "a.txt").read_bytes(), b"base-a\n")
                self.assertEqual((repo / "b.txt").read_bytes(), b"base-b\n")
                self.assertEqual(jobs.load_job(j1["job_id"], data)["status"], "reverted")
                self.assertEqual(jobs.load_job(j2["job_id"], data)["status"], "completed")
            finally:
                for job in (j1, j2):
                    wt_raw = job.get("worktree_path")
                    if wt_raw and Path(str(wt_raw)).exists():
                        try:
                            jobs.discard_job(job["job_id"], data_dir=data)
                        except TurnoutError:
                            remove_worktree(repo, Path(str(wt_raw)), data_dir=data)

            # force=True passes through and records out_of_scope_override.
            sid_force = "swm_v16_oos_force"
            j3 = _start(
                "from pathlib import Path; Path('b.txt').write_text('new-b-force\\n', encoding='utf-8'); "
                "Path('oops.txt').write_text('oops-force\\n', encoding='utf-8'); print('done')",
                ["b.txt"],
                sid_force,
            )
            try:
                applied = swarm.apply_swarm(sid_force, force=True, data_dir=data)
                self.assertEqual(applied["status"], "applied")
                result0 = applied["results"][0]
                self.assertIs(result0.get("out_of_scope_override"), True)
                self.assertIn("oops.txt", result0.get("out_of_scope_files") or [])
                self.assertEqual((repo / "b.txt").read_text(encoding="utf-8"), "new-b-force\n")
            finally:
                wt_raw = j3.get("worktree_path")
                if wt_raw and Path(str(wt_raw)).exists():
                    try:
                        jobs.discard_job(j3["job_id"], data_dir=data)
                    except TurnoutError:
                        remove_worktree(repo, Path(str(wt_raw)), data_dir=data)


    def test_mcp_status_and_ui_apply_surface_fingerprint_and_oos(self) -> None:
        from server import turnout_mcp

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            data.mkdir()
            _init_repo(repo, {"hello.txt": b"v1\n"})
            self._write_config(data, apply_policy="review")
            oos_script = (
                "from pathlib import Path; "
                "Path('hello.txt').write_text('v2\\n', encoding='utf-8'); "
                "Path('extra.txt').write_text('extra\\n', encoding='utf-8'); "
                "print('done')"
            )
            clean_script = "print('no changes')"
            sid = "swm_v16_mcp_oos"
            oos_job = self._run_job(
                repo, data, oos_script, files=["hello.txt"], swarm_id=sid
            )
            clean_job = self._run_job(repo, data, clean_script, files=["hello.txt"])
            self.assertEqual(oos_job["status"], "completed", oos_job.get("error"))
            self.assertEqual(clean_job["status"], "completed", clean_job.get("error"))
            try:
                with mock.patch.dict(
                    os.environ, {"AGY_TURNOUT_DATA_DIR": str(data)}, clear=False
                ):
                    resp = turnout_mcp.handle_tool_call(
                        "turnout_status", {"job_id": oos_job["job_id"]}
                    )
                    self.assertFalse(resp["isError"], resp)
                    text = resp["content"][0]["text"]
                    self.assertIn("diff:", text)
                    self.assertIn("flags=OUT_OF_SCOPE_EDIT", text)
                    self.assertIn("oos=extra.txt", text)
                    sc = resp["structuredContent"]
                    self.assertIn("change_fingerprint", sc)
                    self.assertEqual(sc["change_fingerprint"]["files_changed"], 2)
                    self.assertIn("extra.txt", sc.get("out_of_scope_files") or [])

                    clean_resp = turnout_mcp.handle_tool_call(
                        "turnout_status", {"job_id": clean_job["job_id"]}
                    )
                    self.assertFalse(clean_resp["isError"], clean_resp)
                    clean_text = clean_resp["content"][0]["text"]
                    self.assertNotIn("diff:", clean_text)
                    self.assertNotIn(
                        "change_fingerprint", clean_resp["structuredContent"]
                    )

                    swarm_resp = turnout_mcp.handle_tool_call(
                        "turnout_ui_swarm_action",
                        {"swarm_id": sid, "action": "apply"},
                    )
                    self.assertTrue(swarm_resp["isError"])
                    swarm_err = swarm_resp["structuredContent"]["error"]
                    self.assertEqual(swarm_err["code"], "OUT_OF_SCOPE_EDIT")
                    self.assertIn(
                        "extra.txt",
                        (swarm_err.get("details") or {}).get("out_of_scope_files")
                        or [],
                    )

                    apply_resp = turnout_mcp.handle_tool_call(
                        "turnout_ui_apply", {"job_id": oos_job["job_id"]}
                    )
                    self.assertTrue(apply_resp["isError"])
                    apply_err = apply_resp["structuredContent"]["error"]
                    self.assertEqual(apply_err["code"], "OUT_OF_SCOPE_EDIT")
                    self.assertIn(
                        "extra.txt",
                        (apply_err.get("details") or {}).get("out_of_scope_files")
                        or [],
                    )
                    self.assertFalse((repo / "extra.txt").exists())

                    forced_resp = turnout_mcp.handle_tool_call(
                        "turnout_ui_apply",
                        {"job_id": oos_job["job_id"], "force": True},
                    )
                    self.assertFalse(forced_resp["isError"], forced_resp)
                    forced = forced_resp["structuredContent"]
                    self.assertEqual(forced["status"], "applied")
                    self.assertIs(forced.get("out_of_scope_override"), True)
                    self.assertIn("extra.txt", forced.get("out_of_scope_files") or [])
                    self.assertEqual(
                        (repo / "extra.txt").read_text(encoding="utf-8"), "extra\n"
                    )
            finally:
                wt_raw = oos_job.get("worktree_path") or clean_job.get("worktree_path")
                known = Path(str(wt_raw)) if wt_raw else None
                self._cleanup_worktrees(repo, data, known)

    def test_cli_await_status_and_apply_report_fingerprint_and_oos(self) -> None:
        from server import ctl

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            data.mkdir()
            _init_repo(repo, {"hello.txt": b"v1\n"})
            self._write_config(data, apply_policy="review")
            script = (
                "from pathlib import Path; "
                "Path('hello.txt').write_text('v2\\n', encoding='utf-8'); "
                "Path('extra.txt').write_text('extra\\n', encoding='utf-8'); "
                "print('done')"
            )
            clean_script = "print('no changes')"
            job = self._run_job(repo, data, script, files=["hello.txt"])
            clean_job = self._run_job(repo, data, clean_script, files=["hello.txt"])
            self.assertEqual(job["status"], "completed", job.get("error"))
            self.assertEqual(clean_job["status"], "completed", clean_job.get("error"))
            job_id = job["job_id"]
            try:
                with mock.patch.dict(
                    os.environ, {"AGY_TURNOUT_DATA_DIR": str(data)}, clear=False
                ):
                    for extra_args in ([], ["--brief"]):
                        buf = io.StringIO()
                        with contextlib.redirect_stdout(buf):
                            rc = ctl.main(
                                ["await", job_id, "--timeout", "1", *extra_args]
                            )
                        self.assertEqual(rc, 0)
                        out = buf.getvalue()
                        lines = [line for line in out.splitlines() if line.strip()]
                        self.assertTrue(lines[0].startswith(f"job={job_id}"), out)
                        diff_lines = [line for line in lines if line.startswith("diff:")]
                        self.assertEqual(len(diff_lines), 1, out)
                        self.assertIn("flags=OUT_OF_SCOPE_EDIT", diff_lines[0])
                        self.assertIn("oos=extra.txt", diff_lines[0])
                        if extra_args:
                            self.assertIn("files=", out)
                            self.assertIn("hello.txt", out)
                            self.assertIn("extra.txt", out)

                    clean_buf = io.StringIO()
                    with contextlib.redirect_stdout(clean_buf):
                        rc_clean = ctl.main(
                            ["await", clean_job["job_id"], "--timeout", "1"]
                        )
                    self.assertEqual(rc_clean, 0)
                    self.assertNotIn("diff:", clean_buf.getvalue())

                    status_buf = io.StringIO()
                    with contextlib.redirect_stdout(status_buf):
                        rc_status = ctl.main(["status", job_id])
                    self.assertEqual(rc_status, 0)
                    status_payload = json.loads(status_buf.getvalue())
                    self.assertIn("change_fingerprint", status_payload)
                    self.assertIn(
                        "extra.txt", status_payload.get("out_of_scope_files") or []
                    )

                    out_buf = io.StringIO()
                    err_buf = io.StringIO()
                    with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(
                        err_buf
                    ):
                        rc_apply = ctl.main(["apply", job_id])
                    self.assertNotEqual(rc_apply, 0)
                    combined = out_buf.getvalue() + err_buf.getvalue()
                    self.assertIn("OUT_OF_SCOPE_EDIT", combined)
                    self.assertIn("extra.txt", combined)
                    self.assertIn("--force", combined)
                    self.assertFalse((repo / "extra.txt").exists())

                    force_buf = io.StringIO()
                    with contextlib.redirect_stdout(force_buf):
                        rc_force = ctl.main(["apply", job_id, "--force"])
                    self.assertEqual(rc_force, 0)
                    forced = json.loads(force_buf.getvalue())
                    self.assertEqual(forced["status"], "applied")
                    self.assertIs(forced.get("out_of_scope_override"), True)
                    self.assertIn("extra.txt", forced.get("out_of_scope_files") or [])
                    self.assertEqual(
                        (repo / "extra.txt").read_text(encoding="utf-8"), "extra\n"
                    )
            finally:
                wt_raw = job.get("worktree_path") or clean_job.get("worktree_path")
                known = Path(str(wt_raw)) if wt_raw else None
                self._cleanup_worktrees(repo, data, known)


if __name__ == "__main__":
    unittest.main()
