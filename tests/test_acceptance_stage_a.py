"""Stage A acceptance tests: static sanity checks, review guard, ro write-leak guard, swarm summary/rollback."""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import tempfile
import unittest
from http import HTTPStatus
from pathlib import Path
from typing import Iterator
from unittest import mock

from server import adapters, config, jobs, swarm, turnout_mcp, web_bridge
from server.acceptance import format_static_check_compact, run_static_sanity_check
from server.config import TurnoutError
from server.worktree import remove_worktree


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


def _fake_plan(script: str) -> adapters.CommandPlan:
    return adapters.CommandPlan(
        backend="dsh",
        backend_type="dsh",
        model="",
        argv=[sys.executable, "-c", script],
        resolved_command=sys.executable,
    )


def _write_config(data_dir: Path, apply_policy: str = "auto_apply") -> None:
    cfg, _, _ = config.load_config(data_dir)
    cfg["apply_policy"] = apply_policy
    dsh = cfg["backends"]["dsh"]
    dsh["enabled"] = True
    dsh["command"] = sys.executable
    dsh["env_passthrough"] = []
    config.save_config(cfg, data_dir)


def _cleanup_worktrees(repo: Path, data_dir: Path, known_wt: Path | None = None) -> None:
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


def _run_job(
    repo: Path,
    data_dir: Path,
    script: str,
    *,
    mode: str = "rw",
    use_worktree: bool | None = None,
    **kwargs,
) -> dict:
    plan = _fake_plan(script)
    if use_worktree is None:
        use_worktree = mode == "rw"
    with _recursion_depth_unset():
        with mock.patch("server.jobs.build_command", return_value=plan):
            with mock.patch("server.jobs.select_backend", return_value=("dsh", {"env_passthrough": []})):
                return jobs.start_job(
                    str(repo),
                    "edit files",
                    mode=mode,
                    use_worktree=use_worktree,
                    wait_sec=10,
                    data_dir=data_dir,
                    **kwargs,
                )


class TestAcceptanceStaticChecks(unittest.TestCase):
    def test_python_syntax_error_and_valid_py(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "good.py").write_text("x = 1\nprint(x)\n", encoding="utf-8")
            (root / "bad.py").write_text(
                "x = 1\n\ndef broken(:\n    pass\n", encoding="utf-8"
            )
            res = run_static_sanity_check(
                root,
                [
                    {"path": "good.py", "op": "created"},
                    {"path": "bad.py", "op": "created"},
                ],
            )
            self.assertFalse(res["passed"])
            self.assertEqual(res["checked_files"], 2)
            self.assertEqual(res["truncated_issues"], 0)
            issues = res["issues"]
            self.assertEqual(len(issues), 1)
            issue = issues[0]
            self.assertEqual(issue["path"], "bad.py")
            self.assertEqual(issue["kind"], "python_syntax")
            self.assertEqual(issue["line"], 3)
            self.assertIn("Python 语法错误", issue["message"])

            for i in range(3):
                (root / f"bad{i}.py").write_text("def broken(:\n    pass\n", encoding="utf-8")
            truncated = run_static_sanity_check(
                root,
                [{"path": f"bad{i}.py", "op": "created"} for i in range(3)],
                max_issues=2,
            )
            self.assertFalse(truncated["passed"])
            self.assertEqual(len(truncated["issues"]), 2)
            self.assertEqual(truncated["truncated_issues"], 1)

    def test_json_syntax_error_valid_json_and_jsonc_exemptions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "valid.json").write_text('{"a": [1, 2]}\n', encoding="utf-8")
            (root / "broken.json").write_text(
                '{\n  "a": 1\n  "b": 2\n}\n', encoding="utf-8"
            )
            jsonc = (
                "// comment\n"
                "{\n"
                '  "compilerOptions": {\n'
                '    "strict": true,\n'
                "  },\n"
                "}\n"
            )
            for rel in (
                "tsconfig.json",
                "tsconfig.app.json",
                "packages/web/jsconfig.json",
            ):
                target = root / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(jsonc, encoding="utf-8")

            changed = [
                {"path": "valid.json", "op": "modified"},
                {"path": "broken.json", "op": "modified"},
                {"path": "tsconfig.json", "op": "modified"},
                {"path": "tsconfig.app.json", "op": "modified"},
                {"path": "packages/web/jsconfig.json", "op": "modified"},
            ]
            res = run_static_sanity_check(root, changed)
            self.assertFalse(res["passed"])
            self.assertEqual(res["checked_files"], 5)
            self.assertEqual(len(res["issues"]), 1)
            issue = res["issues"][0]
            self.assertEqual(issue["path"], "broken.json")
            self.assertEqual(issue["kind"], "json_syntax")
            self.assertEqual(issue["line"], 3)
            self.assertIn("JSON 格式错误", issue["message"])

            # Only valid json + JSONC configs should pass.
            ok = run_static_sanity_check(root, [c for c in changed if c["path"] != "broken.json"])
            self.assertTrue(ok["passed"], ok)
            self.assertEqual(ok["issues"], [])

    def test_conflict_markers_detected_and_isolated_separator_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "conflict.txt").write_text(
                "line1\n<<<<<<< HEAD\nours\n=======\ntheirs\n>>>>>>> feature\nline7\n",
                encoding="utf-8",
            )
            (root / "separator.txt").write_text(
                "line1\n=======\nline3\n", encoding="utf-8"
            )
            res = run_static_sanity_check(
                root,
                [
                    {"path": "conflict.txt", "op": "modified"},
                    {"path": "separator.txt", "op": "modified"},
                ],
            )
            self.assertFalse(res["passed"])
            self.assertEqual(res["checked_files"], 2)
            self.assertEqual(len(res["issues"]), 1)
            issue = res["issues"][0]
            self.assertEqual(issue["path"], "conflict.txt")
            self.assertEqual(issue["kind"], "conflict_marker")
            self.assertEqual(issue["line"], 2)
            self.assertIn("合并冲突", issue["message"])

    def test_unsafe_binary_oversized_deleted_and_traversal_files_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            wt = base / "worktree"
            wt.mkdir()
            (base / "outside.py").write_text("def broken(:\n    pass\n", encoding="utf-8")
            (wt / "pass.py").write_text("x = 1\n", encoding="utf-8")
            (wt / "binary.bin").write_bytes(b"abc\x00def")
            (wt / "bad_utf8.txt").write_bytes(b"\xff\xfe\xfd")
            (wt / "big.py").write_text("x = 1\n" * 10, encoding="utf-8")
            (wt / "folder").mkdir()
            (wt / "gone.py").write_text("def broken(:\n    pass\n", encoding="utf-8")

            res = run_static_sanity_check(
                wt,
                [
                    {"path": "pass.py", "op": "created"},
                    {"path": "binary.bin", "op": "created"},
                    {"path": "bad_utf8.txt", "op": "created"},
                    {"path": "big.py", "op": "created"},
                    {"path": "folder", "op": "created"},
                    {"path": "gone.py", "op": "deleted"},
                    {"path": "missing.py", "op": "created"},
                    {"path": "../outside.py", "op": "created"},
                    {"path": "..\\outside.py", "op": "modified"},
                ],
                max_file_bytes=16,
            )
            self.assertTrue(res["passed"], res)
            self.assertEqual(res["issues"], [])
            self.assertEqual(res["checked_files"], 1)

    def test_format_static_check_compact_truncation_and_escaping(self) -> None:
        sc = {
            "passed": False,
            "issues": [
                {
                    "path": "a\nb\tc\x1b\x7f.py",
                    "line": 1,
                    "kind": "python_syntax",
                },
                {"path": "ok.py", "line": "bad", "kind": "x\r\n"},
                {"path": "third.py", "line": 3, "kind": "json_syntax"},
                {"path": "fourth.py", "line": 4, "kind": "json_syntax"},
                {"path": "fifth.py", "line": 5, "kind": "json_syntax"},
            ],
        }
        text = format_static_check_compact(sc, max_issues=2)
        self.assertNotIn("\n", text)
        self.assertNotIn("\r", text)
        self.assertNotIn("\t", text)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\x7f", text)
        self.assertTrue(text.startswith("static_check: FAILED (5 issues: "), text)
        self.assertIn("a\\nb\\tc\\x1b\\x7f.py:1 python_syntax", text)
        self.assertIn("ok.py:1 x\\r\\n", text)
        self.assertIn("+3 more", text)

        self.assertEqual(format_static_check_compact(None), "")
        self.assertEqual(format_static_check_compact({"passed": True, "issues": []}), "")
        self.assertEqual(format_static_check_compact({"passed": False, "issues": []}), "")
        zero = format_static_check_compact(sc, max_issues=0)
        self.assertIn("+5 more", zero)


class TestReviewModeArguments(unittest.TestCase):
    def test_start_job_review_with_rw_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cwd = base / "repo"
            data = base / "data"
            cwd.mkdir()
            data.mkdir()
            with _recursion_depth_unset():
                with self.assertRaises(TurnoutError) as ctx:
                    jobs.start_job(
                        str(cwd),
                        "review code",
                        mode="rw",
                        task_type="review",
                        wait_sec=0,
                        data_dir=data,
                    )
            self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")
            self.assertIn("review", ctx.exception.message)

    def test_mcp_turnout_run_review_with_rw_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cwd = base / "repo"
            data = base / "data"
            cwd.mkdir()
            data.mkdir()
            with mock.patch.dict(
                os.environ, {"AGY_TURNOUT_DATA_DIR": str(data)}, clear=False
            ):
                resp = turnout_mcp.handle_tool_call(
                    "turnout_run",
                    {
                        "cwd": str(cwd),
                        "prompt": "review code",
                        "mode": "rw",
                        "task_type": "review",
                    },
                )
            self.assertTrue(resp["isError"], resp)
            err = resp["structuredContent"]["error"]
            self.assertEqual(err["code"], "INVALID_ARGUMENT")
            self.assertIn("review", err["message"])


class TestStaticCheckApplyGate(unittest.TestCase):
    def test_auto_apply_static_failure_apply_force_override(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            data.mkdir()
            _init_repo(repo, {"hello.txt": b"v1\n"})
            _write_config(data, apply_policy="auto_apply")
            script = (
                "from pathlib import Path\n"
                "Path('bad.py').write_text('def broken(:\\n    pass\\n', encoding='utf-8')\n"
                "print('done')\n"
            )
            wt_path: Path | None = None
            try:
                res = _run_job(repo, data, script, files=["bad.py"])
                self.assertEqual(res["status"], "completed", res.get("error"))
                self.assertIs(res["auto_applied"], False)
                self.assertEqual(res.get("error_code"), "STATIC_CHECK_FAILED")
                self.assertIn("STATIC_CHECK_FAILED", res.get("warning") or "")
                self.assertIs(res["can_apply"], True)
                self.assertIs(res["can_discard"], True)
                self.assertIn("STATIC_CHECK_FAILED", res["change_fingerprint"]["flags"])
                self.assertEqual(res["static_check"]["passed"], False)
                self.assertFalse((repo / "bad.py").exists())
                wt_path = Path(str(res["worktree_path"]))
                self.assertTrue(wt_path.exists())

                with self.assertRaises(TurnoutError) as ctx:
                    jobs.apply_job(res["job_id"], force=False, data_dir=data)
                self.assertEqual(ctx.exception.code, "STATIC_CHECK_FAILED")
                issues = ctx.exception.details.get("issues") or []
                self.assertTrue(issues)
                self.assertEqual(issues[0]["path"], "bad.py")
                self.assertEqual(issues[0]["kind"], "python_syntax")
                self.assertFalse((repo / "bad.py").exists())
                self.assertTrue(wt_path.exists())

                forced = jobs.apply_job(res["job_id"], force=True, data_dir=data)
                self.assertEqual(forced["status"], "applied")
                self.assertIs(forced.get("static_check_override"), True)
                self.assertIn("def broken(:", (repo / "bad.py").read_text(encoding="utf-8"))
                saved = jobs.load_job(res["job_id"], data)
                self.assertEqual(saved["status"], "applied")
                self.assertIs(saved.get("static_check_override"), True)
                self.assertNotIn("error_code", saved)
            finally:
                _cleanup_worktrees(repo, data, wt_path)


class TestRoWriteLeakGuard(unittest.TestCase):
    def test_detects_edit_to_already_dirty_file(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            data.mkdir()
            _init_repo(repo, {"dirty.txt": b"base\n"})
            _write_config(data, apply_policy="review")
            (repo / "dirty.txt").write_bytes(b"dirty-v1\n")
            script = (
                "from pathlib import Path\n"
                "Path('dirty.txt').write_bytes(b'dirty-v2\\n')\n"
                "print('done')\n"
            )
            res = _run_job(repo, data, script, mode="ro")
            self.assertEqual(res["status"], "completed", res.get("error"))
            warning = res.get("warning") or ""
            self.assertIn("只读模式下检测到写泄漏", warning)
            self.assertIn("已跟踪文件 diff 内容变化", warning)
            self.assertNotIn("只读模式下检测到工作区出现新未提交改动", warning)
            self.assertEqual((repo / "dirty.txt").read_bytes(), b"dirty-v2\n")

    def test_detects_git_head_change(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            data.mkdir()
            _init_repo(repo, {"a.txt": b"v1\n"})
            _write_config(data, apply_policy="review")
            script = (
                "import subprocess\n"
                "subprocess.run(['git', 'commit', '--allow-empty', '-m', 'ro leak'], "
                "check=True, capture_output=True, shell=False)\n"
                "print('done')\n"
            )
            res = _run_job(repo, data, script, mode="ro")
            self.assertEqual(res["status"], "completed", res.get("error"))
            warning = res.get("warning") or ""
            self.assertIn("只读模式下检测到写泄漏", warning)
            self.assertIn("git HEAD 已变化", warning)


class TestOutOfScopeDeletionAndRename(unittest.TestCase):
    def test_out_of_scope_deletion_blocked(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            data.mkdir()
            _init_repo(repo, {"a.txt": b"base-a\n", "b.txt": b"base-b\n"})
            _write_config(data, apply_policy="auto_apply")
            script = (
                "from pathlib import Path\n"
                "Path('a.txt').write_text('new-a\\n', encoding='utf-8')\n"
                "Path('b.txt').unlink()\n"
                "print('done')\n"
            )
            wt_path: Path | None = None
            try:
                res = _run_job(repo, data, script, files=["a.txt"])
                self.assertEqual(res["status"], "completed", res.get("error"))
                self.assertIs(res["auto_applied"], False)
                self.assertEqual(res.get("error_code"), "OUT_OF_SCOPE_EDIT")
                self.assertIn("b.txt", res.get("out_of_scope_files") or [])
                self.assertIn("b.txt", res["change_fingerprint"]["out_of_scope_files"])
                self.assertIn("OUT_OF_SCOPE_EDIT", res["change_fingerprint"]["flags"])
                self.assertTrue((repo / "b.txt").exists())
                self.assertEqual((repo / "a.txt").read_bytes(), b"base-a\n")
                wt_path = Path(str(res["worktree_path"]))

                with self.assertRaises(TurnoutError) as ctx:
                    jobs.apply_job(res["job_id"], force=False, data_dir=data)
                self.assertEqual(ctx.exception.code, "OUT_OF_SCOPE_EDIT")
                self.assertIn("b.txt", ctx.exception.details.get("out_of_scope_files") or [])
                self.assertTrue((repo / "b.txt").exists())
            finally:
                _cleanup_worktrees(repo, data, wt_path)

    def test_out_of_scope_rename_target_blocked(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            data.mkdir()
            _init_repo(repo, {"a.txt": b"base-a\n", "b.txt": b"base-b\n"})
            _write_config(data, apply_policy="auto_apply")
            script = (
                "from pathlib import Path\n"
                "Path('a.txt').rename('c.txt')\n"
                "print('done')\n"
            )
            wt_path: Path | None = None
            try:
                res = _run_job(repo, data, script, files=["a.txt"])
                self.assertEqual(res["status"], "completed", res.get("error"))
                self.assertIs(res["auto_applied"], False)
                self.assertEqual(res.get("error_code"), "OUT_OF_SCOPE_EDIT")
                oos = res.get("out_of_scope_files") or []
                self.assertIn("c.txt", oos)
                self.assertNotIn("a.txt", oos)
                self.assertIn("c.txt", res["change_fingerprint"]["out_of_scope_files"])
                self.assertTrue((repo / "a.txt").exists())
                self.assertFalse((repo / "c.txt").exists())
                wt_path = Path(str(res["worktree_path"]))

                with self.assertRaises(TurnoutError) as ctx:
                    jobs.apply_job(res["job_id"], force=False, data_dir=data)
                self.assertEqual(ctx.exception.code, "OUT_OF_SCOPE_EDIT")
                self.assertIn("c.txt", ctx.exception.details.get("out_of_scope_files") or [])
                self.assertFalse((repo / "c.txt").exists())
            finally:
                _cleanup_worktrees(repo, data, wt_path)

    def test_snapshot_blocks_traversal_delete_and_rename_targets(self) -> None:
        from server import snapshot

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            wt = base / "wt"
            data = base / "data"
            data.mkdir()
            _init_repo(repo, {"a.txt": b"base\n"})
            wt.mkdir()
            # A real target outside the worktree/repo must never be touched.
            outside = base / "escape.txt"
            outside.write_bytes(b"secret\n")

            for op in ("deleted", "created"):
                with self.subTest(op=op):
                    with mock.patch(
                        "server.snapshot.get_changed_files",
                        return_value=[{"path": "../escape.txt", "op": op}],
                    ):
                        with self.assertRaises(TurnoutError) as ctx:
                            snapshot.apply_worktree_changes(
                                job_id=f"job_traversal_{op}",
                                repo_root=repo,
                                worktree_path=wt,
                                base_commit="",
                                force=True,
                                data_dir=data,
                            )
                    self.assertEqual(ctx.exception.code, "APPLY_CONFLICT")
                    conflicts = ctx.exception.details.get("conflicts") or []
                    self.assertTrue(any("../escape.txt" in c for c in conflicts), conflicts)
                    self.assertEqual(outside.read_bytes(), b"secret\n")


class TestSwarmStageA(unittest.TestCase):
    def test_compute_swarm_summary_aggregates_new_fields(self) -> None:
        record = {"swarm_id": "swm_summary"}
        summary_jobs = [
            {
                "job_id": "j1",
                "status": "completed",
                "mode": "rw",
                "changed_files": ["a.py", "b.py"],
                "change_fingerprint": {
                    "total_added": 5,
                    "total_deleted": 2,
                    "flags": ["TESTS_MODIFIED", "OUT_OF_SCOPE_EDIT"],
                },
                "out_of_scope_files": ["b.py"],
                "static_check": {"passed": True, "issues": []},
            },
            {
                "job_id": "j2",
                "status": "completed",
                "mode": "rw",
                "changed_files": ["c.py"],
                "change_fingerprint": {
                    "total_added": 3,
                    "total_deleted": 1,
                    "flags": ["STATIC_CHECK_FAILED"],
                },
                "static_check": {
                    "passed": False,
                    "issues": [
                        {
                            "path": "c.py",
                            "line": 1,
                            "kind": "python_syntax",
                            "message": "bad",
                        }
                    ],
                },
            },
            {
                "job_id": "j3",
                "status": "failed",
                "mode": "rw",
                "changed_files": ["d.py"],
                "change_fingerprint": {
                    "total_added": 100,
                    "total_deleted": 50,
                    "flags": ["LARGE_DELETION"],
                },
                "error_code": "OUT_OF_SCOPE_EDIT",
            },
            {
                "job_id": "j4",
                "status": "completed",
                "mode": "ro",
                "changed_files": ["e.py"],
                "change_fingerprint": {
                    "total_added": 999,
                    "total_deleted": 999,
                    "flags": ["TESTS_MODIFIED"],
                },
            },
        ]
        summary = swarm.compute_swarm_summary(record, summary_jobs)
        self.assertEqual(summary["total_added"], 108)
        self.assertEqual(summary["total_deleted"], 53)
        self.assertEqual(summary["out_of_scope_count"], 2)
        self.assertEqual(summary["static_check_failed_count"], 1)
        self.assertEqual(summary["changed_files_count"], 4)
        self.assertEqual(
            summary["risk_flags"],
            [
                "OUT_OF_SCOPE_EDIT",
                "STATIC_CHECK_FAILED",
                "TESTS_MODIFIED",
                "LARGE_DELETION",
            ],
        )

    def test_format_swarm_brief_renders_diff_and_static_check_lines(self) -> None:
        brief_jobs = [
            {
                "job_id": "j1",
                "status": "completed",
                "mode": "rw",
                "summary": "fine",
                "changed_files": ["a.py"],
                "change_fingerprint": {
                    "files_changed": 1,
                    "total_added": 2,
                    "total_deleted": 1,
                    "files": [
                        {
                            "path": "a.py",
                            "op": "modified",
                            "added": 2,
                            "deleted": 1,
                        }
                    ],
                    "flags": [],
                    "out_of_scope_files": [],
                },
            },
            {
                "job_id": "j2",
                "status": "completed",
                "mode": "rw",
                "summary": "bad syntax",
                "changed_files": ["bad.py"],
                "static_check": {
                    "passed": False,
                    "issues": [
                        {
                            "path": "bad.py",
                            "line": 1,
                            "kind": "python_syntax",
                            "message": "bad",
                        }
                    ],
                },
            },
        ]
        brief = swarm.format_swarm_brief("swm_brief", brief_jobs, max_total_chars=6000)
        self.assertIn("  diff: +2/-1 (1 files: a.py +2/-1)", brief)
        self.assertIn(
            "  static_check: FAILED (1 issues: bad.py:1 python_syntax)", brief
        )

    def test_apply_swarm_static_check_rolls_back_and_force_allows(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            data.mkdir()
            _init_repo(repo, {"a.txt": b"base-a\n"})
            _write_config(data, apply_policy="review")

            sid = "swm_a_static"
            j1 = _run_job(
                repo,
                data,
                "from pathlib import Path; Path('a.txt').write_text('new-a\\n', encoding='utf-8'); print('done')",
                files=["a.txt"],
                swarm_id=sid,
            )
            j2 = _run_job(
                repo,
                data,
                "from pathlib import Path; Path('bad.py').write_text('def broken(:\\n    pass\\n', encoding='utf-8'); print('done')",
                files=["bad.py"],
                swarm_id=sid,
            )
            self.assertEqual(j1["status"], "completed", j1.get("error"))
            self.assertEqual(j2["status"], "completed", j2.get("error"))
            known: Path | None = None
            wt_raw = j1.get("worktree_path")
            if wt_raw:
                known = Path(str(wt_raw))
            try:
                with self.assertRaises(TurnoutError) as ctx:
                    swarm.apply_swarm(sid, data_dir=data)
                self.assertEqual(ctx.exception.code, "STATIC_CHECK_FAILED")
                details = ctx.exception.details
                self.assertEqual(details["failed_job_id"], j2["job_id"])
                self.assertEqual(details["rolled_back_job_ids"], [j1["job_id"]])
                issues = details.get("issues") or []
                self.assertTrue(
                    any(
                        i.get("path") == "bad.py" and i.get("kind") == "python_syntax"
                        for i in issues
                    ),
                    issues,
                )
                self.assertEqual(
                    (details.get("static_check") or {}).get("passed"), False
                )
                self.assertEqual((repo / "a.txt").read_bytes(), b"base-a\n")
                self.assertFalse((repo / "bad.py").exists())
                self.assertEqual(jobs.load_job(j1["job_id"], data)["status"], "reverted")
                self.assertEqual(jobs.load_job(j2["job_id"], data)["status"], "completed")
            finally:
                _cleanup_worktrees(repo, data, known)

            sid_force = "swm_a_static_force"
            j3 = _run_job(
                repo,
                data,
                "from pathlib import Path; Path('a.txt').write_text('new-a-force\\n', encoding='utf-8'); print('done')",
                files=["a.txt"],
                swarm_id=sid_force,
            )
            j4 = _run_job(
                repo,
                data,
                "from pathlib import Path; Path('bad_force.py').write_text('def broken(:\\n    pass\\n', encoding='utf-8'); print('done')",
                files=["bad_force.py"],
                swarm_id=sid_force,
            )
            self.assertEqual(j3["status"], "completed", j3.get("error"))
            self.assertEqual(j4["status"], "completed", j4.get("error"))
            known_force: Path | None = None
            wt_raw_force = j3.get("worktree_path")
            if wt_raw_force:
                known_force = Path(str(wt_raw_force))
            try:
                applied = swarm.apply_swarm(sid_force, force=True, data_dir=data)
                self.assertEqual(applied["status"], "applied")
                self.assertEqual(
                    applied["applied_job_ids"], [j3["job_id"], j4["job_id"]]
                )
                results = applied["results"]
                self.assertEqual(len(results), 2)
                self.assertIs(results[1].get("static_check_override"), True)
                self.assertEqual(
                    (repo / "a.txt").read_text(encoding="utf-8"), "new-a-force\n"
                )
                self.assertIn(
                    "def broken(:", (repo / "bad_force.py").read_text(encoding="utf-8")
                )
                saved4 = jobs.load_job(j4["job_id"], data)
                self.assertEqual(saved4["status"], "applied")
                self.assertIs(saved4.get("static_check_override"), True)
            finally:
                _cleanup_worktrees(repo, data, known_force)

    def test_web_bridge_static_check_status_is_409(self) -> None:
        self.assertEqual(
            web_bridge._http_status_for_error("STATIC_CHECK_FAILED"),
            HTTPStatus.CONFLICT,
        )
        self.assertEqual(
            int(web_bridge._http_status_for_error("STATIC_CHECK_FAILED")), 409
        )


if __name__ == "__main__":
    unittest.main()
