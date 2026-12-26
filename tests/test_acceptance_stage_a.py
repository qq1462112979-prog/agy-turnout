"""v2 acceptance tests: scope allowlist primitives, ro leak guard, out-of-scope apply guard."""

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

from server import adapters, config, jobs, turnout_mcp, web_bridge
from server.acceptance import (
    check_out_of_scope,
    normalize_file_allowlist,
    run_verify_command,
)
from server.config import TurnoutError
from server.worktree import (
    build_change_fingerprint,
    format_change_fingerprint_compact,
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


def _fake_plan(script: str) -> adapters.CommandPlan:
    return adapters.CommandPlan(
        backend="dsh",
        backend_type="dsh",
        model="",
        argv=[sys.executable, "-c", script],
        resolved_command=sys.executable,
    )


def _write_config(data_dir: Path, apply_policy: str = "auto") -> None:
    cfg, _, _ = config.load_config(data_dir)
    cfg["apply_policy"] = apply_policy
    dsh = cfg["backends"]["dsh"]
    dsh["enabled"] = True
    dsh["command"] = sys.executable
    dsh["env_passthrough"] = []
    config.save_config(cfg, data_dir)


def _cleanup_worktrees(
    repo: Path, data_dir: Path, known_wt: Path | None = None
) -> None:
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
            with mock.patch(
                "server.jobs.select_backend",
                return_value=("dsh", {"env_passthrough": []}),
            ):
                return jobs.start_job(
                    str(repo),
                    "edit files",
                    mode=mode,
                    use_worktree=use_worktree,
                    wait_sec=10,
                    data_dir=data_dir,
                    **kwargs,
                )


class TestAcceptancePrimitives(unittest.TestCase):
    def test_normalize_file_allowlist(self) -> None:
        self.assertEqual(normalize_file_allowlist(None), [])
        self.assertEqual(normalize_file_allowlist([]), [])
        self.assertEqual(
            normalize_file_allowlist(
                [
                    "server/jobs.py:10-20",
                    "server/jobs.py:5",
                    "server\\adapters\\",
                    "./docs/README.md",
                    "a/../b.py",
                    "   ",
                    123,  # type: ignore[list-item]
                ]
            ),
            [
                "server/jobs.py",
                "server/adapters/",
                "docs/README.md",
                "b.py",
            ],
        )

    def test_check_out_of_scope_exact_and_dir_prefixes(self) -> None:
        self.assertEqual(check_out_of_scope(["server/jobs.py"], None), [])
        self.assertEqual(check_out_of_scope(["server/jobs.py"], []), [])
        changed = [
            "server/jobs.py",
            "server/adapters/base.py",
            "server\\adapters\\shim.py",
            "tests/test_a.py",
            "extra.py",
        ]
        self.assertEqual(
            check_out_of_scope(changed, ["server/jobs.py:10-20", "server/adapters/"]),
            ["extra.py", "tests/test_a.py"],
        )
        # Strict directory boundary: "server/job" must not cover "server/jobs.py".
        self.assertEqual(
            check_out_of_scope(["server/jobs.py"], ["server/job"]),
            ["server/jobs.py"],
        )
        # Directory without trailing slash covers nested files.
        self.assertEqual(
            check_out_of_scope(["server/adapters/base.py"], ["server/adapters"]),
            [],
        )
        # '.' covers the whole repo.
        self.assertEqual(check_out_of_scope(["a.py", "b/c.py"], ["."]), [])
        # Non-empty allowlist where every entry is invalid/outside fails closed.
        self.assertEqual(
            check_out_of_scope(["a.py"], ["../escape.py"]),
            ["a.py"],
        )
        # Repo-local absolute paths normalize when repo_root is provided.
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            inside = str(repo / "server" / "jobs.py")
            outside = str(Path(tmp) / "other" / "x.py")
            self.assertEqual(
                normalize_file_allowlist([inside + ":1-5", outside], repo_root=str(repo)),
                ["server/jobs.py"],
            )

    def test_slim_diff_stat_fingerprint_and_compact_format(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            repo = Path(tmp) / "repo"
            _init_repo(repo, {"a.txt": b"line1\nline2\n"})
            (repo / "a.txt").write_bytes(b"line1\nline2\nline3\n")
            (repo / "b.txt").write_bytes(b"hello\nworld\n")
            fp = build_change_fingerprint(
                str(repo),
                [
                    {"path": "a.txt", "op": "modified"},
                    {"path": "b.txt", "op": "created"},
                ],
            )
            self.assertIsNotNone(fp)
            assert fp is not None
            self.assertEqual(fp["files_changed"], 2)
            self.assertEqual(fp["total_added"], 3)
            self.assertEqual(fp["total_deleted"], 0)
            self.assertNotIn("flags", fp)
            self.assertNotIn("out_of_scope_files", fp)
            compact = format_change_fingerprint_compact(fp)
            self.assertIn("diff: +3/-0 (2 files:", compact)
            self.assertNotIn("flags=", compact)

    def test_run_verify_command_pass_fail_and_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ok = run_verify_command(root, "git --version")
            self.assertTrue(ok["passed"], ok)
            self.assertEqual(ok["exit_code"], 0)
            self.assertFalse(ok["timed_out"])
            self.assertIn("git version", ok["output"].lower())

            fail = run_verify_command(
                root, "git rev-parse --verify --quiet refs/heads/no-such-ref-xyz"
            )
            self.assertFalse(fail["passed"], fail)
            self.assertNotEqual(fail["exit_code"], 0)

            empty = run_verify_command(root, "   ")
            self.assertFalse(empty["passed"])
            self.assertIsNone(empty["exit_code"])
            self.assertEqual(empty["output"], "empty verify command")

    def test_verify_and_child_env_disable_bytecode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            probe = root / "probe.py"
            probe.write_text(
                "import os\n"
                "from pathlib import Path\n"
                "Path('probe_out.txt').write_text("
                "os.environ.get('PYTHONDONTWRITEBYTECODE', ''), encoding='utf-8')\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("PYTHONDONTWRITEBYTECODE", None)
                cmd = f"{sys.executable} probe.py"
                if " " in sys.executable:
                    cmd = f'"{sys.executable}" probe.py'
                    if os.name == "nt":
                        cmd = f'"{cmd}"'
                res = run_verify_command(root, cmd)
                self.assertTrue(res["passed"], res)
                self.assertEqual(
                    (root / "probe_out.txt").read_text(encoding="utf-8"), "1"
                )
                child_env = config.build_child_env(
                    {"type": "dsh", "env_passthrough": []},
                    data_dir=root,
                    backend_name="dsh",
                )
                self.assertEqual(child_env.get("PYTHONDONTWRITEBYTECODE"), "1")

            with mock.patch.dict(
                os.environ, {"PYTHONDONTWRITEBYTECODE": "0"}, clear=False
            ):
                explicit_env = config.build_child_env(
                    {
                        "type": "dsh",
                        "env_passthrough": ["PYTHONDONTWRITEBYTECODE"],
                    },
                    data_dir=root,
                    backend_name="dsh",
                )
                self.assertEqual(explicit_env.get("PYTHONDONTWRITEBYTECODE"), "0")

    def test_verify_timeout_kills_child_tree_promptly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sleeper = root / "sleep_forever.py"
            sleeper.write_text(
                "import sys, time\n"
                "print('started', flush=True)\n"
                "time.sleep(30)\n",
                encoding="utf-8",
            )
            cmd = f"{sys.executable} sleep_forever.py"
            if " " in sys.executable:
                cmd = f'"{sys.executable}" sleep_forever.py'
                if os.name == "nt":
                    cmd = f'"{cmd}"'
            res = run_verify_command(root, cmd, timeout_sec=0.4)
            self.assertFalse(res["passed"], res)
            self.assertTrue(res["timed_out"], res)
            self.assertLess(res["duration_ms"], 8000, res)

    def test_windows_verify_shell_routing_matrix(self) -> None:
        from server.acceptance import _build_verify_argv

        ps_cases = [
            "py -m unittest tests/a.py -q; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; py -m pyrefly check",
            "cd frontend; npm run typecheck; npm run build",
            "Push-Location frontend; npm test; Pop-Location",
            "$env:NODE_ENV='test'; npm test",
            "pytest -q;if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }",
        ]
        for cmd in ps_cases:
            argv = _build_verify_argv(cmd, is_windows=True)
            self.assertEqual(argv[0], "powershell.exe", cmd)
            self.assertEqual(argv[-2:], ["-Command", cmd], cmd)

        cmd_cases = [
            "python -m unittest -q && python -m mypy server",
            'python -c "import sys; print(1)"',
            "python -c 'import os; print(2)'",
            "set PYTHONPATH=src;lib && pytest -q",
            "cd frontend && npm run typecheck && npm run build",
        ]
        for cmd in cmd_cases:
            argv = _build_verify_argv(cmd, is_windows=True)
            self.assertEqual(argv, ["cmd.exe", "/d", "/s", "/c", cmd], cmd)

        self.assertEqual(
            _build_verify_argv(ps_cases[0], is_windows=False),
            ["/bin/sh", "-c", ps_cases[0]],
        )

    def test_is_verify_command_error_deterministic(self) -> None:
        from server.acceptance import is_verify_command_error

        self.assertFalse(
            is_verify_command_error(
                {"passed": True, "timed_out": False, "exit_code": 0, "output": ""}
            )
        )
        self.assertFalse(
            is_verify_command_error(
                {"passed": False, "timed_out": True, "exit_code": None, "output": ""}
            )
        )
        self.assertFalse(
            is_verify_command_error(
                {
                    "passed": False,
                    "timed_out": False,
                    "exit_code": 1,
                    "output": "AssertionError: expected 1 == 2",
                },
                is_windows=True,
            )
        )
        self.assertTrue(
            is_verify_command_error(
                {"passed": False, "timed_out": False, "exit_code": None, "output": "OSError"},
                is_windows=True,
            )
        )
        self.assertTrue(
            is_verify_command_error(
                {"passed": False, "timed_out": False, "exit_code": 9009, "output": ""},
                is_windows=True,
            )
        )
        self.assertTrue(
            is_verify_command_error(
                {"passed": False, "timed_out": False, "exit_code": 127, "output": ""},
                is_windows=False,
            )
        )
        self.assertTrue(
            is_verify_command_error(
                {
                    "passed": False,
                    "timed_out": False,
                    "exit_code": 1,
                    "output": "FullyQualifiedErrorId : CommandNotFoundException",
                },
                is_windows=True,
            )
        )
        self.assertTrue(
            is_verify_command_error(
                {
                    "passed": False,
                    "timed_out": False,
                    "exit_code": 1,
                    "output": "CategoryInfo : ParserError: (:) []",
                },
                is_windows=True,
            )
        )
        self.assertTrue(
            is_verify_command_error(
                {
                    "passed": False,
                    "timed_out": False,
                    "exit_code": 1,
                    "output": "'foo' 不是内部或外部命令，也不是可运行的程序",
                },
                is_windows=True,
            )
        )

    def test_decode_verify_output_utf8_and_fallback(self) -> None:
        from server.acceptance import _decode_verify_output

        self.assertEqual(_decode_verify_output("中文utf8\n".encode("utf-8")), "中文utf8\n")
        mixed = "第一行UTF8\n".encode("utf-8") + "第二行GBK\n".encode("gbk")
        with mock.patch("server.acceptance._console_fallback_encoding", return_value="cp936"):
            decoded = _decode_verify_output(mixed)
        self.assertIn("第一行UTF8", decoded)
        self.assertIn("第二行GBK", decoded)

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell routing test")
    def test_windows_powershell_verify_cases_a_and_b_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sub = root / "frontend"
            sub.mkdir()
            (sub / "ok.py").write_text("print('frontend_ok')\n", encoding="utf-8")
            py_exe = f'& "{sys.executable}"' if " " in sys.executable else sys.executable

            # Case A pass: chained with PowerShell $LASTEXITCODE guard
            cmd_a_pass = (
                f"{py_exe} -c \"import sys; sys.exit(0)\"; "
                "if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; "
                f"{py_exe} -c \"print('step2_ok')\""
            )
            res_a_pass = run_verify_command(root, cmd_a_pass, timeout_sec=30)
            self.assertTrue(res_a_pass["passed"], res_a_pass)
            self.assertIn("step2_ok", res_a_pass["output"])

            # Case A fail-fast: step 1 exits 2 and short-circuits step 2
            cmd_a_fail = (
                f"{py_exe} -c \"import sys; sys.exit(2)\"; "
                "if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; "
                f"{py_exe} -c \"print('should_not_run')\""
            )
            res_a_fail = run_verify_command(root, cmd_a_fail, timeout_sec=30)
            self.assertFalse(res_a_fail["passed"], res_a_fail)
            self.assertEqual(res_a_fail["exit_code"], 2, res_a_fail)
            self.assertNotIn("should_not_run", res_a_fail["output"])

            # Case B: cd persists across semicolon-separated statements in PowerShell
            cmd_b = f"cd frontend; {py_exe} ok.py"
            res_b = run_verify_command(root, cmd_b, timeout_sec=30)
            self.assertTrue(res_b["passed"], res_b)
            self.assertIn("frontend_ok", res_b["output"])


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


class TestOutOfScopeApplyGuard(unittest.TestCase):
    def test_out_of_scope_deletion_skips_auto_apply(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            data.mkdir()
            _init_repo(repo, {"a.txt": b"base-a\n", "b.txt": b"base-b\n"})
            _write_config(data, apply_policy="auto")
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
                self.assertIn("b.txt", res.get("out_of_scope_files") or [])
                self.assertIn("OUT_OF_SCOPE_EDIT", res.get("warning") or "")
                self.assertIn("b.txt", res["warning"])
                self.assertIs(res["can_apply"], True)
                self.assertTrue((repo / "b.txt").exists())
                self.assertEqual((repo / "a.txt").read_bytes(), b"base-a\n")
                wt_path = Path(str(res["worktree_path"]))
                self.assertTrue(wt_path.exists())

                with self.assertRaises(TurnoutError) as ctx:
                    jobs.apply_job(res["job_id"], force=False, data_dir=data)
                self.assertEqual(ctx.exception.code, "OUT_OF_SCOPE_EDIT")
                self.assertIn(
                    "b.txt", ctx.exception.details.get("out_of_scope_files") or []
                )
                self.assertTrue((repo / "b.txt").exists())
            finally:
                _cleanup_worktrees(repo, data, wt_path)

    def test_out_of_scope_rename_target_skips_auto_apply(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            data.mkdir()
            _init_repo(repo, {"a.txt": b"base-a\n", "b.txt": b"base-b\n"})
            _write_config(data, apply_policy="auto")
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
                oos = res.get("out_of_scope_files") or []
                self.assertIn("c.txt", oos)
                self.assertNotIn("a.txt", oos)
                self.assertIn("OUT_OF_SCOPE_EDIT", res.get("warning") or "")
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


class TestWebBridgeErrorStatusMapping(unittest.TestCase):
    def test_out_of_scope_and_state_errors_map_to_409(self) -> None:
        for code in ("OUT_OF_SCOPE_EDIT", "INVALID_STATE", "APPLY_CONFLICT"):
            with self.subTest(code=code):
                self.assertEqual(
                    web_bridge._http_status_for_error(code), HTTPStatus.CONFLICT
                )
        self.assertEqual(
            web_bridge._http_status_for_error("JOB_NOT_FOUND"),
            HTTPStatus.NOT_FOUND,
        )
        self.assertEqual(
            web_bridge._http_status_for_error("LOCK_TIMEOUT"),
            HTTPStatus.SERVICE_UNAVAILABLE,
        )


if __name__ == "__main__":
    unittest.main()
