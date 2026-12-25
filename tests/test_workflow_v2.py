"""Workflow v2 tests: acceptance policy risk gating, V2 hook semantics, and integration."""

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
from server.acceptance import (
    ACCEPTANCE_REVIEW_REQUIRED_CODE,
    HIGH_RISK_FINGERPRINT_FLAGS,
    evaluate_acceptance_risk,
    format_acceptance_risk_compact,
    is_peripheral_path,
)
from server.config import (
    DEFAULT_ACCEPTANCE_POLICY,
    VALID_ACCEPTANCE_POLICIES,
    TurnoutError,
)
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


def _write_job_config(
    data_dir: Path,
    *,
    apply_policy: str = "auto_apply",
    acceptance_policy: str = "auto",
) -> None:
    cfg, _, _ = config.load_config(data_dir)
    cfg["apply_policy"] = apply_policy
    cfg["acceptance_policy"] = acceptance_policy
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


class TestConfigAcceptancePolicy(unittest.TestCase):
    def test_constants_and_load_defaults(self) -> None:
        self.assertEqual(
            tuple(VALID_ACCEPTANCE_POLICIES),
            ("fast", "standard", "strict", "auto"),
        )
        self.assertEqual(DEFAULT_ACCEPTANCE_POLICY, "auto")
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            cfg, exists, _ = config.load_config(data)
            self.assertFalse(exists)
            self.assertEqual(cfg["acceptance_policy"], "auto")

            config.config_path(data).write_text(
                json.dumps({"version": 1, "dispatch_mode": "manual"}),
                encoding="utf-8",
            )
            cfg_missing, exists2, _ = config.load_config(data)
            self.assertTrue(exists2)
            self.assertEqual(cfg_missing["acceptance_policy"], "auto")

            config.config_path(data).write_text(
                json.dumps({"acceptance_policy": "yolo"}),
                encoding="utf-8",
            )
            cfg_invalid, _, _ = config.load_config(data)
            self.assertEqual(cfg_invalid["acceptance_policy"], "auto")

            config.config_path(data).write_text(
                json.dumps({"acceptance_policy": "strict"}),
                encoding="utf-8",
            )
            cfg_valid, _, _ = config.load_config(data)
            self.assertEqual(cfg_valid["acceptance_policy"], "strict")

    def test_set_modes_validation_persistence_and_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            for policy in ("fast", "standard", "strict", "auto"):
                with self.subTest(policy=policy):
                    res = config.set_modes(
                        acceptance_policy=policy, data_dir=data
                    )
                    self.assertEqual(res["acceptance_policy"], policy)
                    cfg, _, _ = config.load_config(data)
                    self.assertEqual(cfg["acceptance_policy"], policy)
                    self.assertEqual(
                        config.list_summary(data_dir=data)["acceptance_policy"],
                        policy,
                    )

            config.set_modes(acceptance_policy="strict", data_dir=data)
            config.set_modes(view_mode="monitor", data_dir=data)
            self.assertEqual(
                config.load_config(data)[0]["acceptance_policy"], "strict"
            )

            for bad in ("yolo", "", 123):
                with self.subTest(bad=bad):
                    with self.assertRaises(TurnoutError) as ctx:
                        config.set_modes(
                            acceptance_policy=bad,  # type: ignore[arg-type]
                            data_dir=data,
                        )
                    self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")
            self.assertEqual(
                config.load_config(data)[0]["acceptance_policy"], "strict"
            )
            self.assertEqual(
                config.list_summary(data_dir=data)["acceptance_policy"], "strict"
            )


class TestPeripheralPaths(unittest.TestCase):
    def test_core_vs_peripheral_with_ranges_and_windows_paths(self) -> None:
        cases = (
            ("server/jobs.py", False),
            ("ui-src/src/App.tsx", False),
            ("./server/jobs.py", False),
            ("server/jobs.py:10-20", False),
            ("server/jobs.py:10", False),
            ("server\\jobs.py:1-20", False),
            ("ui-src\\src\\App.tsx:10-20", False),
            ("docs/PRD.md", True),
            ("tests/test_a.py", True),
            ("src/foo.test.ts", True),
            ("README.md", True),
            ("docs/PRD.md:1-5", True),
            ("tests\\test_a.py:10-20", True),
            ("docs\\PRD.md", True),
            ("src\\foo.test.ts:3-9", True),
            ("README.md:1", True),
            ("", True),
        )
        for path, expected in cases:
            with self.subTest(path=path):
                self.assertEqual(is_peripheral_path(path), expected)
        self.assertTrue(is_peripheral_path(None))  # type: ignore[arg-type]


class TestAcceptanceRiskEvaluation(unittest.TestCase):
    def test_low_and_medium_risk_auto_mapping(self) -> None:
        low = evaluate_acceptance_risk(
            {
                "changed_files": ["docs/PRD.md", "tests/test_a.py"],
                "change_fingerprint": {
                    "total_added": 50,
                    "total_deleted": 30,
                    "flags": [],
                },
                "impact_map": {"impacted_files": []},
            },
            "auto",
        )
        self.assertEqual(low["risk_level"], "low")
        self.assertEqual(low["policy"], "auto")
        self.assertEqual(low["effective_policy"], "fast")
        self.assertFalse(low["requires_review_before_apply"])
        self.assertEqual(low["core_files_count"], 0)
        self.assertEqual(low["impact_files_count"], 0)
        self.assertEqual(low["total_changed_lines"], 80)
        self.assertEqual(low["reasons"], [])

        low_over = evaluate_acceptance_risk(
            {
                "changed_files": ["docs/PRD.md"],
                "change_fingerprint": {
                    "total_added": 81,
                    "total_deleted": 0,
                    "flags": [],
                },
            },
            "auto",
        )
        self.assertEqual(low_over["risk_level"], "medium")
        self.assertEqual(low_over["effective_policy"], "standard")
        self.assertFalse(low_over["requires_review_before_apply"])

        medium = evaluate_acceptance_risk(
            {
                "changed_files": ["server/jobs.py"],
                "change_fingerprint": {
                    "total_added": 80,
                    "total_deleted": 40,
                    "flags": [],
                },
                "impact_map": {"impacted_files": []},
            },
            "auto",
        )
        self.assertEqual(medium["risk_level"], "medium")
        self.assertEqual(medium["policy"], "auto")
        self.assertEqual(medium["effective_policy"], "standard")
        self.assertFalse(medium["requires_review_before_apply"])
        self.assertEqual(medium["core_files_count"], 1)
        self.assertEqual(medium["total_changed_lines"], 120)
        self.assertEqual(medium["reasons"], [])

    def test_high_risk_triggers(self) -> None:
        base = {
            "changed_files": ["server/a.py"],
            "change_fingerprint": {
                "total_added": 0,
                "total_deleted": 0,
                "flags": [],
            },
        }
        two_core = evaluate_acceptance_risk(
            dict(base, changed_files=["server/a.py", "server/b.py"])
        )
        self.assertEqual(two_core["risk_level"], "high")
        self.assertEqual(two_core["effective_policy"], "strict")
        self.assertTrue(two_core["requires_review_before_apply"])
        self.assertEqual(two_core["core_files_count"], 2)
        self.assertTrue(any("2 个核心" in r for r in two_core["reasons"]))

        impacted = evaluate_acceptance_risk(
            dict(base, impact_map={"impacted_files": [{"path": "app/x.py"}]})
        )
        self.assertEqual(impacted["risk_level"], "high")
        self.assertEqual(impacted["effective_policy"], "strict")
        self.assertTrue(impacted["requires_review_before_apply"])
        self.assertEqual(impacted["impact_files_count"], 1)

        big = evaluate_acceptance_risk(
            dict(
                base,
                change_fingerprint={
                    "total_added": 121,
                    "total_deleted": 0,
                    "flags": [],
                },
            )
        )
        self.assertEqual(big["risk_level"], "high")
        self.assertEqual(big["effective_policy"], "strict")
        self.assertTrue(big["requires_review_before_apply"])
        self.assertEqual(big["total_changed_lines"], 121)
        self.assertTrue(any(">120" in r for r in big["reasons"]))

        for flag in sorted(HIGH_RISK_FINGERPRINT_FLAGS):
            with self.subTest(flag=flag):
                flagged = evaluate_acceptance_risk(
                    dict(
                        base,
                        change_fingerprint={
                            "total_added": 1,
                            "total_deleted": 0,
                            "flags": [flag],
                        },
                    )
                )
                self.assertEqual(flagged["risk_level"], "high")
                self.assertEqual(flagged["effective_policy"], "strict")
                self.assertTrue(flagged["requires_review_before_apply"])
                self.assertTrue(any(flag in r for r in flagged["reasons"]))

        benign_flag = evaluate_acceptance_risk(
            dict(
                base,
                change_fingerprint={
                    "total_added": 1,
                    "total_deleted": 0,
                    "flags": ["TESTS_MODIFIED"],
                },
            )
        )
        self.assertEqual(benign_flag["risk_level"], "medium")
        self.assertFalse(benign_flag["requires_review_before_apply"])

        criteria = evaluate_acceptance_risk(
            dict(base, prompt_criteria=["Must work"])
        )
        self.assertEqual(criteria["risk_level"], "high")
        self.assertEqual(criteria["effective_policy"], "strict")
        self.assertTrue(criteria["requires_review_before_apply"])
        self.assertTrue(any("验收标准" in r for r in criteria["reasons"]))

        peripheral_criteria = evaluate_acceptance_risk(
            {
                "changed_files": ["docs/PRD.md"],
                "prompt_criteria": ["doc updated"],
            }
        )
        self.assertEqual(peripheral_criteria["risk_level"], "low")
        self.assertFalse(peripheral_criteria["requires_review_before_apply"])

    def test_policy_overrides_strict_and_verified_bypass(self) -> None:
        high_job = {
            "changed_files": ["server/a.py", "server/b.py"],
            "change_fingerprint": {
                "total_added": 0,
                "total_deleted": 0,
                "flags": [],
            },
        }
        fast = evaluate_acceptance_risk(high_job, "fast")
        self.assertEqual(fast["risk_level"], "high")
        self.assertEqual(fast["policy"], "fast")
        self.assertEqual(fast["effective_policy"], "fast")
        self.assertFalse(fast["requires_review_before_apply"])

        standard = evaluate_acceptance_risk(high_job, "standard")
        self.assertEqual(standard["risk_level"], "high")
        self.assertEqual(standard["effective_policy"], "standard")
        self.assertFalse(standard["requires_review_before_apply"])

        medium_job = {
            "changed_files": ["server/a.py"],
            "change_fingerprint": {
                "total_added": 1,
                "total_deleted": 0,
                "flags": [],
            },
        }
        strict_medium = evaluate_acceptance_risk(medium_job, "strict")
        self.assertEqual(strict_medium["risk_level"], "medium")
        self.assertEqual(strict_medium["effective_policy"], "strict")
        self.assertTrue(strict_medium["requires_review_before_apply"])

        strict_empty = evaluate_acceptance_risk({"changed_files": []}, "strict")
        self.assertEqual(strict_empty["effective_policy"], "strict")
        self.assertFalse(strict_empty["requires_review_before_apply"])

        invalid = evaluate_acceptance_risk(high_job, "bogus")
        self.assertEqual(invalid["policy"], "auto")
        self.assertEqual(invalid["effective_policy"], "strict")
        self.assertTrue(invalid["requires_review_before_apply"])

        verified = dict(
            high_job,
            acceptance_report={
                "source": "independent_review",
                "verdict": "pass",
            },
        )
        for policy in ("auto", "strict"):
            with self.subTest(policy=policy):
                res = evaluate_acceptance_risk(verified, policy)
                self.assertEqual(res["risk_level"], "high")
                self.assertEqual(res["effective_policy"], "strict")
                self.assertFalse(res["requires_review_before_apply"])

        for report in (
            {"source": "independent_review", "verdict": "fail"},
            {"source": "independent_review", "verdict": "needs_verify"},
            {"source": "self_check", "verdict": "pass"},
        ):
            with self.subTest(report=report):
                res = evaluate_acceptance_risk(
                    dict(high_job, acceptance_report=report), "auto"
                )
                self.assertTrue(res["requires_review_before_apply"])


class TestFormatAcceptanceRiskCompact(unittest.TestCase):
    def test_format_and_escaping(self) -> None:
        self.assertEqual(format_acceptance_risk_compact(None), "")
        self.assertEqual(format_acceptance_risk_compact("bad"), "")
        self.assertEqual(
            format_acceptance_risk_compact(
                {
                    "risk_level": "low",
                    "policy": "auto",
                    "effective_policy": "fast",
                    "reasons": [],
                }
            ),
            "risk=low policy=auto->fast",
        )
        formatted = format_acceptance_risk_compact(
            {
                "risk_level": "high",
                "policy": "auto",
                "effective_policy": "strict",
                "reasons": [
                    "涉及 2 个核心源码文件",
                    "含风险标记: LARGE_DELETION",
                    "",
                ],
            }
        )
        self.assertEqual(
            formatted,
            "risk=high policy=auto->strict "
            "(涉及 2 个核心源码文件; 含风险标记: LARGE_DELETION)",
        )

        escaped = format_acceptance_risk_compact(
            {
                "risk_level": "high",
                "policy": "strict",
                "effective_policy": "strict",
                "reasons": ["bad\nline\t\x1b\x7f"],
            }
        )
        for ch in ("\n", "\r", "\t", "\x1b", "\x7f"):
            self.assertNotIn(ch, escaped)
        self.assertIn("bad\\nline\\t\\x1b\\x7f", escaped)

        risk = evaluate_acceptance_risk(
            {"changed_files": ["server/a.py", "server/b.py"]}
        )
        self.assertIn("risk=high policy=auto->strict", format_acceptance_risk_compact(risk))


class TestHookRunnerV2(unittest.TestCase):
    @contextlib.contextmanager
    def _ready_gate(
        self, ddir: Path, level: str = "balanced", dispatch: str = "auto"
    ) -> Iterator[None]:
        config.set_modes(
            dispatch_mode=dispatch, delegation_level=level, data_dir=ddir
        )
        config.save_backend_settings(
            backend="opencode", enabled=True, data_dir=ddir
        )
        with mock.patch.object(
            hook_runner,
            "resolve_executable",
            return_value=("C:/fake/opencode.exe", None),
        ):
            yield

    def _payload(
        self,
        ws: Path,
        name: str,
        args: dict,
        *,
        conv: str = "conv-v2",
        user: str = "do the task",
    ) -> dict:
        return {
            "toolCall": {"name": name, "args": args},
            "conversationId": conv,
            "lastUserInput": user,
            "workspacePaths": [str(ws)],
            "cwd": str(ws),
        }

    def test_native_gate_v2_no_complexity_inversion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp) / "data"
            ws = Path(tmp) / "ws"
            ws.mkdir()
            core_path = str(ws / "server" / "jobs.py")
            test_path = str(ws / "tests" / "test_foo.py")

            with self._ready_gate(ddir, level="conservative"):
                res = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "edit_file",
                        {
                            "Path": core_path,
                            "Target": "old",
                            "Replacement": "new\n" * 300,
                        },
                        conv="c-v2-cons-core",
                    ),
                    ddir,
                )
                self.assertEqual(res, {"decision": "allow"})

            with self._ready_gate(ddir, level="balanced"):
                core_res = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "edit_file",
                        {
                            "Path": core_path,
                            "Target": "old",
                            "Replacement": "new\n" * 300,
                        },
                        conv="c-v2-bal-core",
                    ),
                    ddir,
                )
                self.assertEqual(core_res, {"decision": "allow"})

                test_denied = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "edit_file",
                        {
                            "Path": test_path,
                            "Target": "old",
                            "Replacement": "new\n" * 41,
                        },
                        conv="c-v2-bal-test",
                    ),
                    ddir,
                )
                self.assertEqual(test_denied["decision"], "deny")
                self.assertIn("41/40", test_denied["reason"])

                test_boundary = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "edit_file",
                        {
                            "Path": test_path,
                            "Target": "old",
                            "Replacement": "new\n" * 40,
                        },
                        conv="c-v2-bal-test-ok",
                    ),
                    ddir,
                )
                self.assertEqual(test_boundary, {"decision": "allow"})

            with self._ready_gate(ddir, level="max"):
                max_denied = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "edit_file",
                        {
                            "Path": core_path,
                            "Target": "old",
                            "Replacement": "new\n" * 31,
                        },
                        conv="c-v2-max-core",
                    ),
                    ddir,
                )
                self.assertEqual(max_denied["decision"], "deny")
                self.assertIn("31/30", max_denied["reason"])

                max_boundary = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "edit_file",
                        {
                            "Path": core_path,
                            "Target": "old",
                            "Replacement": "new\n" * 30,
                        },
                        conv="c-v2-max-core-ok",
                    ),
                    ddir,
                )
                self.assertEqual(max_boundary, {"decision": "allow"})

    def test_core_multi_file_delegation_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp) / "data"
            ws = Path(tmp) / "ws"
            ws.mkdir()
            three_core = ["server/a.py", "server/b.py", "server/c.py"]

            with self._ready_gate(ddir, level="balanced"):
                ask = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "turnout_run",
                        {"mode": "rw", "files": three_core, "prompt": "edit"},
                        conv="c-core-ask",
                    ),
                    ddir,
                )
                self.assertEqual(ask["decision"], "ask")
                self.assertIn("3 个核心源码文件", ask["reason"])

                two_core_dup_ranges = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "turnout_run",
                        {
                            "mode": "rw",
                            "files": [
                                "server/a.py:1-10",
                                "server/a.py:20-30",
                                "server/b.py",
                            ],
                            "prompt": "edit",
                        },
                        conv="c-core-two",
                    ),
                    ddir,
                )
                self.assertEqual(two_core_dup_ranges["decision"], "allow")

                peripheral = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "turnout_run",
                        {
                            "mode": "rw",
                            "files": [
                                "tests/test_a.py",
                                "tests/test_b.py",
                                "tests/test_c.py",
                            ],
                            "prompt": "edit tests",
                        },
                        conv="c-core-periph",
                    ),
                    ddir,
                )
                self.assertEqual(peripheral["decision"], "allow")

                task_type_test = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "turnout_run",
                        {
                            "mode": "rw",
                            "task_type": "test",
                            "files": three_core,
                            "prompt": "add tests",
                        },
                        conv="c-core-test-type",
                    ),
                    ddir,
                )
                self.assertEqual(task_type_test["decision"], "allow")

                explicitly_authorized = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "turnout_run",
                        {"mode": "rw", "files": three_core, "prompt": "edit"},
                        conv="c-core-auth",
                        user="用 turnout 委派",
                    ),
                    ddir,
                )
                self.assertEqual(explicitly_authorized["decision"], "allow")

                negated = hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "turnout_run",
                        {"mode": "rw", "files": three_core, "prompt": "edit"},
                        conv="c-core-negated",
                        user="不要用 turnout 委派",
                    ),
                    ddir,
                )
                self.assertEqual(negated["decision"], "ask")

    def test_run_command_watchdog_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp) / "data"
            ws = Path(tmp) / "ws"
            ws.mkdir()

            def call(cmd: str, alarm: int | None = None) -> dict:
                args: dict = {"CommandLine": cmd}
                if alarm is not None:
                    args["NotificationTimeoutSeconds"] = alarm
                return hook_runner.handle_pre_tool_use(
                    self._payload(
                        ws,
                        "run_command",
                        args,
                        conv="c-watchdog",
                    ),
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

    def test_pre_invocation_fingerprint_includes_acceptance_policy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp) / "data"
            ddir.mkdir()
            payload = {
                "conversationId": "conv-accept-fp",
                "invocationNum": 0,
                "lastUserInput": "do it",
            }
            first = hook_runner.handle_pre_invocation(payload, ddir)
            self.assertIn("injectSteps", first)
            msg = first["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("accept=auto", msg)
            self.assertEqual(hook_runner.handle_pre_invocation(payload, ddir), {})

            cfg, _, _ = config.load_config(ddir)
            fp_auto = hook_runner._compute_state_fp(cfg, [])
            cfg["acceptance_policy"] = "strict"
            fp_strict = hook_runner._compute_state_fp(cfg, [])
            self.assertNotEqual(fp_auto, fp_strict)

            config.set_modes(acceptance_policy="strict", data_dir=ddir)
            changed = hook_runner.handle_pre_invocation(payload, ddir)
            self.assertIn("injectSteps", changed)
            changed_msg = changed["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("accept=strict", changed_msg)
            self.assertEqual(hook_runner.handle_pre_invocation(payload, ddir), {})


class TestJobsAcceptanceIntegration(unittest.TestCase):
    def _run_job(
        self,
        repo: Path,
        data_dir: Path,
        script: str,
        **kwargs,
    ) -> dict:
        plan = _fake_plan(script)
        with _recursion_depth_unset():
            with mock.patch("server.jobs.build_command", return_value=plan):
                with mock.patch(
                    "server.jobs.select_backend",
                    return_value=("dsh", {"env_passthrough": []}),
                ):
                    return jobs.start_job(
                        str(repo),
                        "edit files",
                        mode="rw",
                        use_worktree=True,
                        wait_sec=10,
                        data_dir=data_dir,
                        **kwargs,
                    )

    def test_auto_apply_acceptance_review_gate_then_manual_apply(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            data.mkdir()
            _init_repo(
                repo,
                {
                    "server/a.py": b"def a():\n    return 1\n",
                    "server/b.py": b"def b():\n    return 2\n",
                },
            )
            _write_job_config(
                data, apply_policy="auto_apply", acceptance_policy="auto"
            )
            script = (
                "from pathlib import Path\n"
                "Path('server/a.py').write_text('def a():\\n    return 10\\n', encoding='utf-8')\n"
                "Path('server/b.py').write_text('def b():\\n    return 20\\n', encoding='utf-8')\n"
                "print('done')\n"
            )
            wt_path: Path | None = None
            try:
                res = self._run_job(
                    repo,
                    data,
                    script,
                    files=["server/a.py", "server/b.py"],
                )
                self.assertEqual(res["status"], "completed", res.get("error"))
                self.assertIs(res["auto_applied"], False)
                self.assertEqual(
                    res.get("error_code"), ACCEPTANCE_REVIEW_REQUIRED_CODE
                )
                self.assertIs(res["can_apply"], True)
                self.assertEqual(res["acceptance_risk"]["risk_level"], "high")
                self.assertTrue(
                    res["acceptance_risk"]["requires_review_before_apply"]
                )
                self.assertEqual(
                    (repo / "server" / "a.py").read_text(encoding="utf-8"),
                    "def a():\n    return 1\n",
                )
                self.assertEqual(
                    (repo / "server" / "b.py").read_text(encoding="utf-8"),
                    "def b():\n    return 2\n",
                )
                wt_path = Path(str(res["worktree_path"]))
                self.assertTrue(wt_path.exists())

                saved = jobs.load_job(res["job_id"], data)
                self.assertEqual(saved["status"], "completed")
                self.assertEqual(
                    saved.get("error_code"), ACCEPTANCE_REVIEW_REQUIRED_CODE
                )

                applied = jobs.apply_job(
                    res["job_id"], force=False, data_dir=data
                )
                self.assertEqual(applied["status"], "applied")
                after = jobs.load_job(res["job_id"], data)
                self.assertEqual(after["status"], "applied")
                self.assertNotIn("error_code", after)
                self.assertEqual(
                    (repo / "server" / "a.py").read_text(encoding="utf-8"),
                    "def a():\n    return 10\n",
                )
                self.assertEqual(
                    (repo / "server" / "b.py").read_text(encoding="utf-8"),
                    "def b():\n    return 20\n",
                )
            finally:
                _cleanup_worktrees(repo, data, wt_path)


class TestMcpAcceptanceIntegration(unittest.TestCase):
    def test_ui_set_modes_and_state_reflect_acceptance_policy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            with mock.patch.dict(
                os.environ, {"AGY_TURNOUT_DATA_DIR": str(data)}, clear=False
            ):
                set_resp = turnout_mcp.handle_tool_call(
                    "turnout_ui_set_modes", {"acceptance_policy": "strict"}
                )
                self.assertFalse(set_resp["isError"], set_resp)
                self.assertEqual(
                    set_resp["structuredContent"]["acceptance_policy"], "strict"
                )

                state_resp = turnout_mcp.handle_tool_call("turnout_ui_state", {})
                self.assertFalse(state_resp["isError"], state_resp)
                self.assertEqual(
                    state_resp["structuredContent"]["acceptance_policy"], "strict"
                )

                bad_resp = turnout_mcp.handle_tool_call(
                    "turnout_ui_set_modes", {"acceptance_policy": "yolo"}
                )
                self.assertTrue(bad_resp["isError"])
                self.assertEqual(
                    bad_resp["structuredContent"]["error"]["code"],
                    "INVALID_ARGUMENT",
                )
            cfg, _, _ = config.load_config(data)
            self.assertEqual(cfg["acceptance_policy"], "strict")

    def test_compact_job_text_gate_only_while_completed(self) -> None:
        risk = {
            "risk_level": "high",
            "policy": "auto",
            "effective_policy": "strict",
            "requires_review_before_apply": True,
            "reasons": ["涉及 2 个核心源码文件"],
        }
        base = {
            "job_id": "job_gate",
            "status": "completed",
            "backend": "dsh",
            "mode": "rw",
            "changed_files": ["server/a.py", "server/b.py"],
            "exit_code": 0,
            "duration_ms": 10,
            "auto_applied": False,
            "error_code": ACCEPTANCE_REVIEW_REQUIRED_CODE,
            "acceptance_risk": risk,
        }
        completed_text = turnout_mcp._compact_job_text(base)
        self.assertIn("gate: ACCEPTANCE_REVIEW_REQUIRED", completed_text)
        self.assertIn("risk=high policy=auto->strict", completed_text)

        risk_only = {
            k: v for k, v in base.items() if k != "error_code"
        }
        self.assertIn(
            "gate: ACCEPTANCE_REVIEW_REQUIRED",
            turnout_mcp._compact_job_text(risk_only),
        )

        applied_with_legacy = dict(
            base, status="applied", auto_applied=True
        )
        self.assertNotIn(
            "gate: ACCEPTANCE_REVIEW_REQUIRED",
            turnout_mcp._compact_job_text(applied_with_legacy),
        )
        applied_clean = {
            k: v
            for k, v in applied_with_legacy.items()
            if k != "error_code"
        }
        self.assertNotIn(
            "gate: ACCEPTANCE_REVIEW_REQUIRED",
            turnout_mcp._compact_job_text(applied_clean),
        )

        plain = {
            k: v
            for k, v in base.items()
            if k not in ("error_code", "acceptance_risk")
        }
        self.assertNotIn(
            "gate: ACCEPTANCE_REVIEW_REQUIRED",
            turnout_mcp._compact_job_text(plain),
        )


if __name__ == "__main__":
    unittest.main()
