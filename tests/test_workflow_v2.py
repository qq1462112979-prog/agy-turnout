"""v2 workflow tests: 2-state apply_policy, Orchestrator-Worker verify loop, limits, hooks, MCP."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Iterator
from unittest import mock

from server import adapters, config, hook_runner, jobs, turnout_mcp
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


def _init_repo(root: Path, files: dict[str, bytes]) -> None:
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


@contextlib.contextmanager
def _recursion_depth_unset() -> Iterator[None]:
    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("AGY_TURNOUT_DEPTH", None)
        yield


def _fake_plan(script: str) -> adapters.CommandPlan:
    return adapters.CommandPlan(
        backend="dsh",
        backend_type="dsh",
        model="",
        argv=[sys.executable, "-c", script],
        resolved_command=sys.executable,
    )


def _write_config(data_dir: Path, *, apply_policy: str = "auto") -> None:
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
    prompt: str = "edit files",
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
                    prompt,
                    mode=mode,
                    use_worktree=use_worktree,
                    wait_sec=10,
                    data_dir=data_dir,
                    **kwargs,
                )


class TestConfigApplyPolicyV2(unittest.TestCase):
    def test_two_state_policy_defaults_migration_and_validation(self) -> None:
        self.assertEqual(tuple(config.VALID_APPLY_POLICIES), ("review", "auto"))
        self.assertEqual(config.DEFAULT_CONFIG["apply_policy"], "review")
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            cfg, exists, _ = config.load_config(data)
            self.assertFalse(exists)
            self.assertEqual(cfg["apply_policy"], "review")

            res = config.set_modes(apply_policy="auto", data_dir=data)
            self.assertEqual(res["apply_policy"], "auto")
            self.assertEqual(config.list_summary(data_dir=data)["apply_policy"], "auto")

            alias = config.set_modes(apply_policy="auto_apply", data_dir=data)
            self.assertEqual(alias["apply_policy"], "auto")
            self.assertEqual(config.load_config(data)[0]["apply_policy"], "auto")

            review = config.set_modes(apply_policy="review", data_dir=data)
            self.assertEqual(review["apply_policy"], "review")
            self.assertEqual(config.load_config(data)[0]["apply_policy"], "review")

            for bad in ("yolo", "", 123):
                with self.subTest(bad=bad):
                    with self.assertRaises(TurnoutError) as ctx:
                        config.set_modes(
                            apply_policy=bad,  # type: ignore[arg-type]
                            data_dir=data,
                        )
                    self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")

            for raw, expected in (
                ({"apply_policy": "auto_apply"}, "auto"),
                ({"apply_policy": "yolo"}, "review"),
                ({"acceptance_policy": "fast"}, "auto"),
                ({"acceptance_policy": "strict"}, "review"),
            ):
                with self.subTest(raw=raw):
                    raw_dir = Path(tmp) / f"raw_{len(str(raw))}_{list(raw.values())[0]}"
                    raw_dir.mkdir()
                    config.config_path(raw_dir).write_text(
                        json.dumps(raw), encoding="utf-8"
                    )
                    loaded, _, _ = config.load_config(raw_dir)
                    self.assertEqual(loaded["apply_policy"], expected)
                    self.assertNotIn("acceptance_policy", loaded)


class TestHookRunnerV2(unittest.TestCase):
    def _payload(
        self,
        ws: Path,
        name: str,
        args: dict,
        *,
        conv: str = "conv-v2",
        user: str = "do the task",
        invocation: int = 0,
    ) -> dict:
        return {
            "toolCall": {"name": name, "args": args},
            "conversationId": conv,
            "invocationNum": invocation,
            "lastUserInput": user,
            "workspacePaths": [str(ws)],
            "cwd": str(ws),
        }

    def test_pre_invocation_fingerprint_includes_apply_policy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp) / "data"
            ddir.mkdir()
            payload = {
                "conversationId": "conv-apply-fp",
                "invocationNum": 0,
                "lastUserInput": "do it",
            }
            first = hook_runner.handle_pre_invocation(payload, ddir)
            self.assertIn("injectSteps", first)
            msg = first["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("apply=review", msg)
            self.assertIn("Orchestrator-Worker", msg)
            self.assertEqual(hook_runner.handle_pre_invocation(payload, ddir), {})

            cfg, _, _ = config.load_config(ddir)
            fp_review = hook_runner._compute_state_fp(cfg, [])
            cfg["apply_policy"] = "auto"
            fp_auto = hook_runner._compute_state_fp(cfg, [])
            self.assertNotEqual(fp_review, fp_auto)

            config.set_modes(apply_policy="auto", data_dir=ddir)
            changed = hook_runner.handle_pre_invocation(payload, ddir)
            self.assertIn("injectSteps", changed)
            changed_msg = changed["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("apply=auto", changed_msg)
            self.assertEqual(hook_runner.handle_pre_invocation(payload, ddir), {})

            config.set_modes(dispatch_mode="manual", data_dir=ddir)
            manual_payload = {
                "conversationId": "conv-manual-msg",
                "invocationNum": 0,
                "lastUserInput": "do it",
            }
            manual = hook_runner.handle_pre_invocation(manual_payload, ddir)
            self.assertIn("injectSteps", manual)
            manual_msg = manual["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("dispatch=manual", manual_msg)
            self.assertIn("Do NOT auto-delegate", manual_msg)

    def test_manual_dispatch_override_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp) / "data"
            ws = Path(tmp) / "ws"
            ddir.mkdir()
            ws.mkdir()
            args = {"mode": "rw", "files": ["a.py"], "prompt": "edit"}

            config.set_modes(dispatch_mode="manual", data_dir=ddir)
            for user, expected in (
                ("do the task", "ask"),
                ("不要用 turnout 委派", "ask"),
                ("do not use turnout", "ask"),
                ("用 turnout 委派", "allow"),
            ):
                with self.subTest(user=user):
                    res = hook_runner.handle_pre_tool_use(
                        self._payload(
                            ws,
                            "turnout_run",
                            args,
                            conv="c-manual",
                            user=user,
                        ),
                        ddir,
                    )
                    self.assertEqual(res["decision"], expected, res)

            config.set_modes(dispatch_mode="auto", data_dir=ddir)
            auto_res = hook_runner.handle_pre_tool_use(
                self._payload(ws, "turnout_run", args, conv="c-auto"),
                ddir,
            )
            self.assertEqual(auto_res["decision"], "allow")

            overwrite_res = hook_runner.handle_pre_tool_use(
                {
                    "toolCall": {"name": "turnout_run", "args": args},
                    "conversationId": "conv-direct",
                    "lastUserInput": "do it",
                },
                ddir,
            )
            self.assertEqual(overwrite_res["decision"], "allow")
            self.assertEqual(
                overwrite_res.get("overwrite"),
                {"conversation_id": "conv-direct"},
            )

    def test_run_command_watchdog_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp) / "data"
            ws = Path(tmp) / "ws"
            ddir.mkdir()
            ws.mkdir()

            def call(cmd: str, alarm: int | None = None) -> dict:
                args: dict = {"CommandLine": cmd}
                if alarm is not None:
                    args["NotificationTimeoutSeconds"] = alarm
                return hook_runner.handle_pre_tool_use(
                    self._payload(ws, "run_command", args, conv="c-watchdog"),
                    ddir,
                )

            denied = call("turnoutctl await job_1", 300)
            self.assertEqual(denied["decision"], "deny")
            self.assertIn("NotificationTimeoutSeconds", denied["reason"])

            allowed_await = call("turnoutctl await job_1")
            self.assertEqual(allowed_await, {"decision": "allow"})

            for cmd in (
                "turnoutctl stop job_1",
                "turnoutctl discard job_1",
                "python -m server.ctl stop job_1",
                "python server/ctl.py discard job_1",
                "echo ok; turnoutctl stop job_1",
            ):
                with self.subTest(cmd=cmd):
                    self.assertEqual(call(cmd)["decision"], "ask")

            self.assertEqual(call("git status"), {"decision": "allow"})


class TestJobsV2VerificationLoop(unittest.TestCase):
    def _setup_repo(self, tmp: str) -> tuple[Path, Path]:
        base = Path(tmp)
        repo = base / "repo"
        data = base / "data"
        data.mkdir()
        _init_repo(repo, {"hello.txt": b"v1\n"})
        return repo, data

    def test_verify_pass_with_auto_policy_auto_applies(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            repo, data = self._setup_repo(tmp)
            _write_config(data, apply_policy="auto")
            script = (
                "from pathlib import Path\n"
                "Path('hello.txt').write_text('v2\\n', encoding='utf-8')\n"
                "print('done')\n"
            )
            wt_path: Path | None = None
            try:
                res = _run_job(
                    repo,
                    data,
                    script,
                    files=["hello.txt"],
                    verify="git --version",
                )
                self.assertEqual(res["status"], "applied", res.get("error"))
                self.assertIs(res["auto_applied"], True)
                self.assertIs(res["verify_result"]["passed"], True)
                self.assertEqual(res["verify_result"]["exit_code"], 0)
                self.assertEqual(res["changed_files"], ["hello.txt"])
                self.assertIsNone(res.get("warning"))
                self.assertEqual(
                    (repo / "hello.txt").read_text(encoding="utf-8"), "v2\n"
                )
                if res.get("worktree_path"):
                    wt_path = Path(str(res["worktree_path"]))
            finally:
                _cleanup_worktrees(repo, data, wt_path)

    def test_verify_fail_with_auto_policy_skips_apply_and_warns(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            repo, data = self._setup_repo(tmp)
            _write_config(data, apply_policy="auto")
            script = (
                "from pathlib import Path\n"
                "Path('hello.txt').write_text('v2\\n', encoding='utf-8')\n"
                "print('done')\n"
            )
            wt_path: Path | None = None
            try:
                res = _run_job(
                    repo,
                    data,
                    script,
                    files=["hello.txt"],
                    verify="git rev-parse --verify --quiet refs/heads/no-such-verify-ref-xyz",
                )
                self.assertEqual(res["status"], "completed", res.get("error"))
                self.assertIs(res["auto_applied"], False)
                self.assertIs(res["verify_result"]["passed"], False)
                self.assertNotEqual(res["verify_result"]["exit_code"], 0)
                warning = res.get("warning") or ""
                self.assertIn("独立验证命令（verify）未通过", warning)
                self.assertIn("git rev-parse", warning)
                self.assertNotIn("out_of_scope_files", res)
                self.assertIs(res["can_apply"], True)
                self.assertEqual(
                    (repo / "hello.txt").read_text(encoding="utf-8"), "v1\n"
                )
                wt_path = Path(str(res["worktree_path"]))
                self.assertTrue(wt_path.exists())
            finally:
                _cleanup_worktrees(repo, data, wt_path)

    def test_out_of_scope_write_with_auto_policy_skips_apply(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            repo, data = self._setup_repo(tmp)
            _write_config(data, apply_policy="auto")
            script = (
                "from pathlib import Path\n"
                "Path('hello.txt').write_text('v2\\n', encoding='utf-8')\n"
                "Path('extra.txt').write_text('extra\\n', encoding='utf-8')\n"
                "print('done')\n"
            )
            wt_path: Path | None = None
            try:
                res = _run_job(repo, data, script, files=["hello.txt"])
                self.assertEqual(res["status"], "completed", res.get("error"))
                self.assertIs(res["auto_applied"], False)
                self.assertEqual(res.get("out_of_scope_files"), ["extra.txt"])
                warning = res.get("warning") or ""
                self.assertIn("OUT_OF_SCOPE_EDIT", warning)
                self.assertIn("extra.txt", warning)
                self.assertEqual(
                    (repo / "hello.txt").read_text(encoding="utf-8"), "v1\n"
                )
                self.assertFalse((repo / "extra.txt").exists())
                wt_path = Path(str(res["worktree_path"]))
                self.assertTrue(wt_path.exists())
            finally:
                _cleanup_worktrees(repo, data, wt_path)

    def test_review_policy_with_verify_pass_preserves_worktree_quietly(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            repo, data = self._setup_repo(tmp)
            _write_config(data, apply_policy="review")
            script = (
                "from pathlib import Path\n"
                "Path('hello.txt').write_text('v2\\n', encoding='utf-8')\n"
                "print('done')\n"
            )
            wt_path: Path | None = None
            try:
                res = _run_job(
                    repo,
                    data,
                    script,
                    files=["hello.txt"],
                    verify="git --version",
                )
                self.assertEqual(res["status"], "completed", res.get("error"))
                self.assertIs(res["auto_applied"], False)
                self.assertIs(res["verify_result"]["passed"], True)
                self.assertIsNone(res.get("warning"))
                self.assertIsNone(res.get("error"))
                self.assertNotIn("error_code", res)
                self.assertIs(res["can_apply"], True)
                self.assertEqual(
                    (repo / "hello.txt").read_text(encoding="utf-8"), "v1\n"
                )
                wt_path = Path(str(res["worktree_path"]))
                self.assertTrue(wt_path.exists())

                applied = jobs.apply_job(res["job_id"], force=False, data_dir=data)
                self.assertEqual(applied["status"], "applied")
                self.assertEqual(
                    (repo / "hello.txt").read_text(encoding="utf-8"), "v2\n"
                )
            finally:
                _cleanup_worktrees(repo, data, wt_path)

    def test_max_concurrent_jobs_enforced_raises_subagent_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            repo.mkdir()
            data.mkdir()
            config.save_backend_settings(
                limits={"max_concurrent_jobs": 1}, data_dir=data
            )
            jobs.save_job(
                {
                    "job_id": "job_active_limit",
                    "status": "running",
                    "created_at": 1.0,
                },
                data,
            )
            with _recursion_depth_unset():
                with self.assertRaises(TurnoutError) as ctx:
                    jobs.start_job(
                        str(repo),
                        "do work",
                        mode="ro",
                        wait_sec=0,
                        data_dir=data,
                    )
            self.assertEqual(ctx.exception.code, "SUBAGENT_LIMIT_REACHED")
            self.assertIn("1", ctx.exception.message)


class TestMcpV2Modes(unittest.TestCase):
    def test_ui_set_modes_and_state_reflect_apply_policy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            with mock.patch.dict(
                os.environ, {"AGY_TURNOUT_DATA_DIR": str(data)}, clear=False
            ):
                set_resp = turnout_mcp.handle_tool_call(
                    "turnout_ui_set_modes", {"apply_policy": "auto"}
                )
                self.assertFalse(set_resp["isError"], set_resp)
                self.assertEqual(
                    set_resp["structuredContent"]["apply_policy"], "auto"
                )

                state_resp = turnout_mcp.handle_tool_call("turnout_ui_state", {})
                self.assertFalse(state_resp["isError"], state_resp)
                self.assertEqual(
                    state_resp["structuredContent"]["apply_policy"], "auto"
                )

                alias_resp = turnout_mcp.handle_tool_call(
                    "turnout_ui_set_modes", {"apply_policy": "auto_apply"}
                )
                self.assertFalse(alias_resp["isError"], alias_resp)
                self.assertEqual(
                    alias_resp["structuredContent"]["apply_policy"], "auto"
                )

                bad_resp = turnout_mcp.handle_tool_call(
                    "turnout_ui_set_modes", {"apply_policy": "yolo"}
                )
                self.assertTrue(bad_resp["isError"])
                self.assertEqual(
                    bad_resp["structuredContent"]["error"]["code"],
                    "INVALID_ARGUMENT",
                )
            cfg, _, _ = config.load_config(data)
            self.assertEqual(cfg["apply_policy"], "auto")


if __name__ == "__main__":
    unittest.main()
