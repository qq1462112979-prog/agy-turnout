"""Stage B acceptance tests: criteria, impact map, acceptance reports, review linking, surfacing."""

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

from server import adapters, config, ctl, jobs, swarm, turnout_mcp
from server.acceptance import (
    ACCEPTANCE_FAILED_FLAG,
    build_impact_map,
    format_acceptance_compact,
    format_impact_compact,
    normalize_criteria,
    parse_acceptance_report,
)
from server.config import TurnoutError


def _estimate_tokens(text: str) -> int:
    # Matches tests/test_token_budget.py conservative heuristic.
    return max(1, int((len(text) / 3.5) + 0.99))


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        check=True,
        capture_output=True,
        shell=False,
    )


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


def _write_config(data_dir: Path, apply_policy: str = "review") -> None:
    cfg, _, _ = config.load_config(data_dir)
    cfg["apply_policy"] = apply_policy
    dsh = cfg["backends"]["dsh"]
    dsh["enabled"] = True
    dsh["command"] = sys.executable
    dsh["env_passthrough"] = []
    config.save_config(cfg, data_dir)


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


class TestNormalizeCriteria(unittest.TestCase):
    def test_none_cleanup_truncation_and_caps(self) -> None:
        self.assertEqual(normalize_criteria(None), [])
        self.assertEqual(normalize_criteria([]), [])
        self.assertEqual(
            normalize_criteria(["  alpha  ", "", "   ", "\tbeta\t"]),
            ["alpha", "beta"],
        )
        self.assertEqual(
            normalize_criteria(["gamma-delta-extra"], max_item_chars=5),
            ["gamma"],
        )
        self.assertEqual(
            normalize_criteria([f"c{i}" for i in range(10)], max_items=3),
            ["c0", "c1", "c2"],
        )
        self.assertEqual(normalize_criteria(["a", "b"], max_items=0), [])

    def test_rejects_non_list_non_str_and_all_blank_lists(self) -> None:
        for bad in ("not-a-list", 123, {"a": 1}, ("a",)):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    normalize_criteria(bad)
        for bad in ([1], ["ok", None], ["ok", 3]):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    normalize_criteria(bad)
        for bad in ([""], ["   ", "\t\n"], ["", "  "]):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    normalize_criteria(bad)


class TestBuildImpactMap(unittest.TestCase):
    def test_detects_modified_and_created_symbols_and_external_callers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            _init_repo(
                repo,
                {
                    "core/service.py": b"def compute_total(items):\n    return sum(items)\n",
                    "app/caller.py": (
                        b"from core.service import compute_total\n"
                        b"from core.new_module import validate_order\n\n"
                        b"def run(order):\n"
                        b"    return compute_total([1, 2]) + int(validate_order(order))\n"
                    ),
                    "package-lock.json": b'{"name": "compute_total", "symbols": "validate_order"}\n',
                    "ui/panel.html": b"<html><body>compute_total validate_order</body></html>\n",
                },
            )
            (repo / "core" / "service.py").write_text(
                "def compute_total(items, tax=0):\n    return sum(items) + tax\n",
                encoding="utf-8",
            )
            (repo / "core" / "new_module.py").write_text(
                "def validate_order(order):\n    return bool(order)\n",
                encoding="utf-8",
            )
            changed = [
                {"path": "core/service.py", "op": "modified"},
                {"path": "core/new_module.py", "op": "created"},
            ]
            impact = build_impact_map(repo, repo, changed)
            self.assertIn("compute_total", impact["changed_symbols"])
            self.assertIn("validate_order", impact["changed_symbols"])
            impacted_paths = [entry["path"] for entry in impact["impacted_files"]]
            self.assertEqual(impacted_paths, ["app/caller.py"])
            caller = impact["impacted_files"][0]
            self.assertEqual(caller["symbols"], ["compute_total", "validate_order"])
            self.assertGreaterEqual(caller["hits"], 1)
            self.assertEqual(impact["total_impacted_files"], 1)
            self.assertEqual(impact["truncated"], 0)

    def test_fail_soft_outside_git_repo(self) -> None:
        empty = {
            "changed_symbols": [],
            "impacted_files": [],
            "total_impacted_files": 0,
            "truncated": 0,
        }
        with tempfile.TemporaryDirectory() as tmp:
            plain = Path(tmp) / "plain"
            plain.mkdir()
            self.assertEqual(
                build_impact_map(
                    plain, None, [{"path": "core/service.py", "op": "modified"}]
                ),
                empty,
            )
            self.assertEqual(
                build_impact_map(plain, plain, [{"path": "new.py", "op": "created"}]),
                empty,
            )


class TestFormatImpactCompact(unittest.TestCase):
    def test_empty_normal_truncation_and_control_escaping(self) -> None:
        self.assertEqual(format_impact_compact(None), "")
        self.assertEqual(format_impact_compact({}), "")
        self.assertEqual(format_impact_compact({"impacted_files": []}), "")
        normal = {
            "impacted_files": [{"path": "app/a.py"}, {"path": "app/b.py"}],
            "total_impacted_files": 2,
        }
        self.assertEqual(
            format_impact_compact(normal),
            "impact: 2 ext files (app/a.py, app/b.py)",
        )
        truncated = {
            "impacted_files": [
                {"path": "a.py"},
                {"path": "b.py"},
                {"path": "c.py"},
                {"path": "d.py"},
            ],
            "total_impacted_files": 4,
        }
        self.assertEqual(
            format_impact_compact(truncated, max_files=2),
            "impact: 4 ext files (a.py, b.py, +2 more)",
        )
        stale_total = {
            "impacted_files": [{"path": "a.py"}],
            "total_impacted_files": 5,
            "truncated": 4,
        }
        self.assertEqual(
            format_impact_compact(stale_total),
            "impact: 5 ext files (a.py, +4 more)",
        )
        special = {
            "impacted_files": [{"path": "bad\nname\t\x1b\x7f.py"}],
            "total_impacted_files": 1,
        }
        text = format_impact_compact(special)
        self.assertEqual(text, "impact: 1 ext files (bad\\nname\\t\\x1b\\x7f.py)")
        for ch in ("\n", "\r", "\t", "\x1b", "\x7f"):
            self.assertNotIn(ch, text)


class TestParseAcceptanceReportIndependentReview(unittest.TestCase):
    def test_all_pass_yields_pass_and_evidence(self) -> None:
        criteria = ["Route returns 404", "Audit log emitted"]
        summary = (
            "[PASS] #1 | verified by test_route\n"
            "[PASS] #2 | verified by test_audit\n"
        )
        report = parse_acceptance_report(
            summary,
            criteria,
            source="independent_review",
            review_job_id="job_review_1",
        )
        self.assertIsNotNone(report)
        assert report is not None
        self.assertEqual(report["source"], "independent_review")
        self.assertEqual(report["verdict"], "pass")
        self.assertEqual(report["review_job_id"], "job_review_1")
        self.assertEqual(report["total_criteria"], 2)
        self.assertEqual(report["passed_count"], 2)
        self.assertEqual(report["failed_count"], 0)
        self.assertEqual(report["unverified_count"], 0)
        self.assertEqual(report["blocker_count"], 0)
        self.assertEqual(report["minor_count"], 0)
        self.assertEqual(report["blockers"], [])
        self.assertEqual([item["status"] for item in report["items"]], ["pass", "pass"])
        self.assertEqual(report["items"][0]["criterion"], "Route returns 404")
        self.assertEqual(report["items"][0]["evidence"], "verified by test_route")

        alt = parse_acceptance_report("- [PASS] #1 checked without pipe", ["criterion"])
        self.assertIsNotNone(alt)
        assert alt is not None
        self.assertEqual(alt["verdict"], "pass")
        self.assertEqual(alt["items"][0]["evidence"], "checked without pipe")

    def test_fail_and_omitted_criteria_are_fail_closed(self) -> None:
        failed = parse_acceptance_report(
            "[PASS] #1 | ok\n[FAIL] #2 | audit missing",
            ["a", "b"],
            source="independent_review",
        )
        self.assertIsNotNone(failed)
        assert failed is not None
        self.assertEqual(failed["verdict"], "fail")
        self.assertEqual(failed["passed_count"], 1)
        self.assertEqual(failed["failed_count"], 1)
        self.assertEqual([item["status"] for item in failed["items"]], ["pass", "fail"])
        self.assertEqual(failed["items"][1]["evidence"], "audit missing")
        self.assertEqual(failed["blocker_count"], 0)

        omitted = parse_acceptance_report(
            "[PASS] #1 | checked",
            ["first", "second"],
            source="independent_review",
        )
        self.assertIsNotNone(omitted)
        assert omitted is not None
        self.assertEqual(omitted["verdict"], "needs_verify")
        self.assertEqual(omitted["passed_count"], 1)
        self.assertEqual(omitted["unverified_count"], 1)
        self.assertEqual(omitted["items"][1]["status"], "unverified")
        self.assertEqual(omitted["items"][1]["criterion"], "second")
        self.assertIn("未在摘要中给出", omitted["items"][1]["evidence"])

    def test_self_prefixed_markers_fail_closed_to_unverified(self) -> None:
        report = parse_acceptance_report(
            "[SELF_PASS] #1 | wrote test\n"
            "[SELF_FAIL] #2 | self reported failure\n"
            "[SELF_UNVERIFIED] #3 | unknown\n",
            ["a", "b", "c"],
            source="independent_review",
        )
        self.assertIsNotNone(report)
        assert report is not None
        self.assertEqual(report["verdict"], "needs_verify")
        self.assertEqual(report["passed_count"], 0)
        self.assertEqual(report["failed_count"], 0)
        self.assertEqual(report["unverified_count"], 3)
        self.assertEqual(
            [item["status"] for item in report["items"]],
            ["unverified", "unverified", "unverified"],
        )

    def test_blocker_flips_pass_to_fail_and_empty_criteria(self) -> None:
        blocked = parse_acceptance_report(
            "[PASS] #1 | ok\n"
            "[BLOCKER] service.py:12 | breaks callers | return updated shape\n"
            "[MINOR] style.py:3 | nit | tidy",
            ["only criterion"],
            source="independent_review",
        )
        self.assertIsNotNone(blocked)
        assert blocked is not None
        self.assertEqual(blocked["verdict"], "fail")
        self.assertEqual(blocked["passed_count"], 1)
        self.assertEqual(blocked["failed_count"], 0)
        self.assertEqual(blocked["unverified_count"], 0)
        self.assertEqual(blocked["blocker_count"], 1)
        self.assertEqual(blocked["minor_count"], 1)
        self.assertEqual(
            blocked["blockers"],
            ["service.py:12 | breaks callers | return updated shape"],
        )

        empty_blocked = parse_acceptance_report(
            "[BLOCKER] file.py:1 | bad contract",
            [],
            source="independent_review",
        )
        self.assertIsNotNone(empty_blocked)
        assert empty_blocked is not None
        self.assertEqual(empty_blocked["verdict"], "fail")
        self.assertEqual(empty_blocked["total_criteria"], 0)
        self.assertEqual(empty_blocked["blocker_count"], 1)
        self.assertEqual(empty_blocked["items"], [])

        empty_ok = parse_acceptance_report(
            "no issues found", [], source="independent_review"
        )
        self.assertIsNotNone(empty_ok)
        assert empty_ok is not None
        self.assertEqual(empty_ok["verdict"], "pass")
        self.assertEqual(empty_ok["total_criteria"], 0)
        self.assertEqual(empty_ok["blocker_count"], 0)

        empty_none = parse_acceptance_report(
            "no issues found", None, source="independent_review"
        )
        self.assertIsNotNone(empty_none)
        assert empty_none is not None
        self.assertEqual(empty_none["verdict"], "pass")

        with self.assertRaises(ValueError):
            parse_acceptance_report("x", [], source="unsupported_source")


class TestParseAcceptanceReportSelfCheck(unittest.TestCase):
    def test_self_pass_is_self_reported_never_pass(self) -> None:
        criteria = ["criterion one", "criterion two"]
        report = parse_acceptance_report(
            "[SELF_PASS] #1 | wrote test\n[SELF_PASS] #2 | ran test",
            criteria,
            source="self_check",
        )
        self.assertIsNotNone(report)
        assert report is not None
        self.assertEqual(report["source"], "self_check")
        self.assertEqual(report["verdict"], "self_reported")
        self.assertNotEqual(report["verdict"], "pass")
        self.assertEqual(report["passed_count"], 2)
        self.assertEqual(report["total_criteria"], 2)
        self.assertIsNone(report["review_job_id"])

        failed = parse_acceptance_report(
            "[SELF_FAIL] #1 | regressed", ["one"], source="self_check"
        )
        self.assertIsNotNone(failed)
        assert failed is not None
        self.assertEqual(failed["verdict"], "fail")

    def test_plain_markers_are_accepted_only_for_self_check(self) -> None:
        report = parse_acceptance_report(
            "[PASS] #1 | self verified", ["criterion"], source="self_check"
        )
        self.assertIsNotNone(report)
        assert report is not None
        self.assertEqual(report["verdict"], "self_reported")
        self.assertEqual(report["passed_count"], 1)
        self.assertEqual(report["items"][0]["status"], "pass")

        failed = parse_acceptance_report(
            "[FAIL] #1 | self failed", ["criterion"], source="self_check"
        )
        self.assertIsNotNone(failed)
        assert failed is not None
        self.assertEqual(failed["verdict"], "fail")

    def test_missing_criterion_is_needs_verify_and_empty_is_none(self) -> None:
        criteria = ["criterion one", "criterion two"]
        missing = parse_acceptance_report(
            "[SELF_PASS] #1 | only first", criteria, source="self_check"
        )
        self.assertIsNotNone(missing)
        assert missing is not None
        self.assertEqual(missing["verdict"], "needs_verify")
        self.assertEqual(missing["unverified_count"], 1)
        self.assertEqual(missing["items"][1]["status"], "unverified")

        self.assertIsNone(
            parse_acceptance_report("anything", [], source="self_check")
        )
        self.assertIsNone(
            parse_acceptance_report("anything", None, source="self_check")
        )


class TestFormatAcceptanceCompact(unittest.TestCase):
    def test_formats_pass_fail_needs_verify_and_self_check(self) -> None:
        pass_report = parse_acceptance_report(
            "[PASS] #1 | ok\n[PASS] #2 | ok", ["a", "b"]
        )
        self.assertEqual(
            format_acceptance_compact(pass_report),
            "acceptance: PASS [review] (2/2 pass, 0 fail, 0 unverified, 0 blocker, 0 minor)",
        )

        fail_report = parse_acceptance_report(
            "[PASS] #1 | ok\n[FAIL] #2 | missing audit event\n[BLOCKER] x.py:1 | major",
            ["a", "b"],
        )
        self.assertEqual(fail_report["verdict"], "fail")
        self.assertEqual(
            format_acceptance_compact(fail_report),
            "acceptance: FAIL [review] (1/2 pass, 1 fail, 0 unverified, 1 blocker, 0 minor) | missing audit event",
        )

        blocker_only = parse_acceptance_report(
            "[BLOCKER] x.py:1 | major blocker", [], source="independent_review"
        )
        self.assertEqual(
            format_acceptance_compact(blocker_only),
            "acceptance: FAIL [review] (0/0 pass, 0 fail, 0 unverified, 1 blocker, 0 minor) | x.py:1 | major blocker",
        )

        needs = parse_acceptance_report("[PASS] #1 | ok", ["a", "b"])
        needs_text = format_acceptance_compact(needs)
        self.assertTrue(
            needs_text.startswith(
                "acceptance: NEEDS_VERIFY [review] (1/2 pass, 0 fail, 1 unverified, 0 blocker, 0 minor) | "
            ),
            needs_text,
        )
        self.assertIn("未在摘要中给出", needs_text)

        self_report = parse_acceptance_report(
            "[SELF_PASS] #1 | ok", ["a"], source="self_check"
        )
        self.assertEqual(
            format_acceptance_compact(self_report),
            "acceptance: SELF_CHECK [self] (1/1 self-pass; unreviewed)",
        )

    def test_control_char_escaping_and_invalid_inputs(self) -> None:
        escaped = format_acceptance_compact(
            {
                "source": "independent_review",
                "verdict": "fail",
                "total_criteria": 1,
                "passed_count": 0,
                "failed_count": 1,
                "unverified_count": 0,
                "blocker_count": 0,
                "minor_count": 0,
                "items": [
                    {
                        "status": "fail",
                        "evidence": "bad\nline\twith\x1b[31m and\x7f",
                        "criterion": "c",
                    }
                ],
                "blockers": [],
            }
        )
        for ch in ("\n", "\r", "\t", "\x1b", "\x7f"):
            self.assertNotIn(ch, escaped)
        self.assertTrue(
            escaped.startswith(
                "acceptance: FAIL [review] (0/1 pass, 1 fail, 0 unverified, 0 blocker, 0 minor) | "
                "bad\\nline\\twith\\x1b[31m and\\x7f"
            ),
            escaped,
        )
        self.assertIn("\\n", escaped)
        self.assertIn("\\t", escaped)
        self.assertIn("\\x1b", escaped)
        self.assertIn("\\x7f", escaped)

        self.assertEqual(format_acceptance_compact(None), "")
        self.assertEqual(
            format_acceptance_compact({"source": "bogus", "verdict": "pass"}), ""
        )
        self.assertEqual(
            format_acceptance_compact(
                {"source": "independent_review", "verdict": "bogus"}
            ),
            "",
        )
        self.assertEqual(
            format_acceptance_compact(
                {
                    "source": "independent_review",
                    "verdict": "pass",
                    "total_criteria": "bad",
                }
            ),
            "",
        )


class TestAssembleWorkerPrompt(unittest.TestCase):
    def test_review_prompt_uses_business_first_and_review_lines(self) -> None:
        text = jobs.assemble_worker_prompt(
            "Review the change",
            task_type="review",
            files=["app/feature.py"],
            criteria=["Return 404 on missing user", "Audit log emitted"],
            use_preamble=False,
        )
        self.assertIn("Task type: REVIEW (read-only)", text)
        self.assertIn("Business-First", text)
        self.assertIn("[PASS|FAIL|UNVERIFIED]", text)
        self.assertNotIn("[SELF_PASS|SELF_FAIL|SELF_UNVERIFIED]", text)
        self.assertIn("Target files:\n- app/feature.py", text)
        self.assertIn(
            "Acceptance Criteria:\n1. Return 404 on missing user\n2. Audit log emitted",
            text,
        )

    def test_edit_prompt_uses_self_check_lines(self) -> None:
        text = jobs.assemble_worker_prompt(
            "Fix the bug",
            task_type="edit",
            files=["app/feature.py"],
            criteria=["Bug fixed", "Tests pass"],
            use_preamble=False,
        )
        self.assertIn("Task type: EDIT", text)
        self.assertIn("[SELF_PASS|SELF_FAIL|SELF_UNVERIFIED]", text)
        self.assertNotIn("[PASS|FAIL|UNVERIFIED]", text)
        self.assertNotIn("Business-First", text)
        self.assertIn(
            "Acceptance Criteria:\n1. Bug fixed\n2. Tests pass",
            text,
        )
        self.assertIn("Target files:\n- app/feature.py", text)

    def test_default_task_type_with_criteria_still_includes_self_check_lines(self) -> None:
        text = jobs.assemble_worker_prompt(
            "Fix the bug",
            criteria=["Bug fixed"],
            use_preamble=False,
        )
        self.assertIn("[SELF_PASS|SELF_FAIL|SELF_UNVERIFIED]", text)
        self.assertIn("Acceptance Criteria:\n1. Bug fixed", text)
        self.assertNotIn("[PASS|FAIL|UNVERIFIED]", text)

    def test_invalid_criteria_and_task_type_raise_invalid_argument(self) -> None:
        with self.assertRaises(TurnoutError) as ctx:
            jobs.assemble_worker_prompt("x", task_type="edit", criteria=["   "])
        self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")
        with self.assertRaises(TurnoutError) as ctx2:
            jobs.assemble_worker_prompt("x", task_type="bogus", criteria=["c"])
        self.assertEqual(ctx2.exception.code, "INVALID_ARGUMENT")


class TestStartJobValidation(unittest.TestCase):
    def _setup_dirs(self, tmp: str) -> tuple[Path, Path]:
        base = Path(tmp)
        repo = base / "repo"
        data = base / "data"
        repo.mkdir()
        data.mkdir()
        return repo, data

    def test_target_job_id_requires_review_task_type(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo, data = self._setup_dirs(tmp)
            for task_type in (None, "edit", "explore", "test"):
                with self.subTest(task_type=task_type):
                    with _recursion_depth_unset():
                        with self.assertRaises(TurnoutError) as ctx:
                            jobs.start_job(
                                str(repo),
                                "goal",
                                mode="ro",
                                task_type=task_type,
                                target_job_id="job_target_1",
                                wait_sec=0,
                                data_dir=data,
                            )
                    self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")
                    self.assertIn("target_job_id", ctx.exception.message)

    def test_target_job_id_missing_job_raises_job_not_found(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo, data = self._setup_dirs(tmp)
            with _recursion_depth_unset():
                with self.assertRaises(TurnoutError) as ctx:
                    jobs.start_job(
                        str(repo),
                        "review it",
                        mode="ro",
                        task_type="review",
                        target_job_id="job_does_not_exist",
                        wait_sec=0,
                        data_dir=data,
                    )
            self.assertEqual(ctx.exception.code, "JOB_NOT_FOUND")

    def test_invalid_criteria_raises_invalid_argument(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo, data = self._setup_dirs(tmp)
            for bad in ("criterion", [123], ["ok", None], ["   "], ["", "\t"]):
                with self.subTest(bad=bad):
                    with _recursion_depth_unset():
                        with self.assertRaises(TurnoutError) as ctx:
                            jobs.start_job(
                                str(repo),
                                "goal",
                                mode="ro",
                                criteria=bad,
                                wait_sec=0,
                                data_dir=data,
                            )
                    self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")
                    self.assertIn("criteria", ctx.exception.message)


class TestTargetJobLinkAndBacklink(unittest.TestCase):
    def _target_job(
        self,
        job_id: str,
        *,
        criteria: list[str],
        changed: list[str],
        impact: dict,
    ) -> dict:
        return {
            "job_id": job_id,
            "status": "completed",
            "mode": "rw",
            "backend": "dsh",
            "prompt": "Implement 404 behavior",
            "prompt_criteria": list(criteria),
            "changed_files": list(changed),
            "impact_map": impact,
            "change_fingerprint": {
                "total_added": 3,
                "total_deleted": 0,
                "flags": ["TESTS_MODIFIED"],
            },
            "created_at": 1700000000.0,
        }

    def test_review_hydrates_target_context_and_backlinks_report(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            data.mkdir()
            _init_repo(
                repo,
                {"app/feature.py": b"def handler():\n    return 200\n"},
            )
            _write_config(data, apply_policy="review")
            criteria = ["Return 404 on missing user", "Audit log emitted"]
            impact = {
                "changed_symbols": ["handle_request"],
                "impacted_files": [
                    {
                        "path": "app/caller.py",
                        "symbols": ["handle_request"],
                        "hits": 2,
                    }
                ],
                "total_impacted_files": 1,
                "truncated": 0,
            }
            target_id = "job_target_review_001"
            jobs.save_job(
                self._target_job(
                    target_id,
                    criteria=criteria,
                    changed=["app/feature.py"],
                    impact=impact,
                ),
                data,
            )
            script = (
                'print("[PASS] #1 | route returns 404")\n'
                'print("[FAIL] #2 | audit log not emitted")\n'
                'print("[BLOCKER] app/feature.py:12 | audit omission | emit audit event")\n'
            )
            res = _run_job(
                repo,
                data,
                script,
                mode="ro",
                prompt="Review the 404 change",
                task_type="review",
                target_job_id=target_id,
            )
            self.assertEqual(res["status"], "completed", res.get("error"))
            self.assertEqual(res["target_job_id"], target_id)
            self.assertEqual(res["prompt_criteria"], criteria)
            report = res["acceptance_report"]
            self.assertEqual(report["source"], "independent_review")
            self.assertEqual(report["verdict"], "fail")
            self.assertEqual(report["failed_count"], 1)
            self.assertEqual(report["blocker_count"], 1)
            self.assertEqual(report["review_job_id"], res["job_id"])

            raw_review = jobs.load_job(res["job_id"], data)
            self.assertEqual(raw_review["prompt_files"], ["app/feature.py"])
            assembled = raw_review["assembled_prompt"]
            self.assertIn(
                "Acceptance Criteria:\n1. Return 404 on missing user\n2. Audit log emitted",
                assembled,
            )
            self.assertIn("Target files:\n- app/feature.py", assembled)
            self.assertIn("Original Business Goal: Implement 404 behavior", assembled)
            self.assertIn(
                "Impacted External Files (verify cross-file contracts are not broken):",
                assembled,
            )
            self.assertIn("- app/caller.py (symbols: handle_request)", assembled)

            target_job = jobs.load_job(target_id, data)
            self.assertEqual(target_job["review_job_id"], res["job_id"])
            self.assertEqual(target_job["acceptance_report"], report)
            flags = target_job["change_fingerprint"]["flags"]
            self.assertEqual(flags, ["TESTS_MODIFIED", ACCEPTANCE_FAILED_FLAG])
            self.assertEqual(flags[0], "TESTS_MODIFIED")

            target_ok_id = "job_target_review_ok_002"
            jobs.save_job(
                self._target_job(
                    target_ok_id,
                    criteria=["Return 200 on success"],
                    changed=["app/feature.py"],
                    impact=impact,
                ),
                data,
            )
            res_ok = _run_job(
                repo,
                data,
                'print("[PASS] #1 | verified 200")\n',
                mode="ro",
                prompt="Review the happy path",
                task_type="review",
                target_job_id=target_ok_id,
            )
            self.assertEqual(res_ok["status"], "completed", res_ok.get("error"))
            self.assertEqual(res_ok["acceptance_report"]["verdict"], "pass")
            self.assertEqual(res_ok["acceptance_report"]["review_job_id"], res_ok["job_id"])
            target_ok = jobs.load_job(target_ok_id, data)
            self.assertEqual(target_ok["review_job_id"], res_ok["job_id"])
            self.assertEqual(target_ok["acceptance_report"]["verdict"], "pass")
            self.assertEqual(
                target_ok["change_fingerprint"]["flags"], ["TESTS_MODIFIED"]
            )
            self.assertNotIn(
                ACCEPTANCE_FAILED_FLAG, target_ok["change_fingerprint"]["flags"]
            )

    def test_review_verdict_syncs_acceptance_failed_flag_both_ways(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            data = base / "data"
            data.mkdir()
            _init_repo(
                repo,
                {"app/feature.py": b"def handler():\n    return 200\n"},
            )
            _write_config(data, apply_policy="review")
            impact = {
                "changed_symbols": ["handle_request"],
                "impacted_files": [],
                "total_impacted_files": 0,
                "truncated": 0,
            }
            target_id = "job_target_flag_sync_001"
            target = self._target_job(
                target_id,
                criteria=["Return 404 on missing user"],
                changed=["app/feature.py"],
                impact=impact,
            )
            target["change_fingerprint"]["flags"] = [
                "TESTS_MODIFIED",
                ACCEPTANCE_FAILED_FLAG,
            ]
            jobs.save_job(target, data)

            res_pass = _run_job(
                repo,
                data,
                'print("[PASS] #1 | verified")\n',
                mode="ro",
                prompt="Review the passing change",
                task_type="review",
                target_job_id=target_id,
            )
            self.assertEqual(res_pass["status"], "completed", res_pass.get("error"))
            target_after_pass = jobs.load_job(target_id, data)
            self.assertEqual(
                target_after_pass["change_fingerprint"]["flags"], ["TESTS_MODIFIED"]
            )

            target_after_pass["change_fingerprint"]["flags"] = [
                "TESTS_MODIFIED",
                ACCEPTANCE_FAILED_FLAG,
            ]
            jobs.save_job(target_after_pass, data)
            res_fail = _run_job(
                repo,
                data,
                'print("[FAIL] #1 | missing 404")\n',
                mode="ro",
                prompt="Review the failing change",
                task_type="review",
                target_job_id=target_id,
            )
            self.assertEqual(res_fail["status"], "completed", res_fail.get("error"))
            target_after_fail = jobs.load_job(target_id, data)
            self.assertEqual(
                target_after_fail["change_fingerprint"]["flags"],
                ["TESTS_MODIFIED", ACCEPTANCE_FAILED_FLAG],
            )

    def test_applied_target_review_uses_target_repo_root_for_diff_location(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            target_repo = base / "target_repo"
            caller_repo = base / "caller_repo"
            data = base / "data"
            data.mkdir()
            _init_repo(
                target_repo,
                {"app/feature.py": b"def handler():\n    return 200\n"},
            )
            _init_repo(
                caller_repo,
                {"app/other.py": b"def other():\n    return 1\n"},
            )
            _write_config(data, apply_policy="review")
            target_id = "job_target_applied_001"
            target = self._target_job(
                target_id,
                criteria=["Return 404 on missing user"],
                changed=["app/feature.py"],
                impact={
                    "changed_symbols": [],
                    "impacted_files": [],
                    "total_impacted_files": 0,
                    "truncated": 0,
                },
            )
            target["status"] = "applied"
            target["repo_root"] = str(target_repo.resolve())
            jobs.save_job(target, data)

            res = _run_job(
                caller_repo,
                data,
                'print("[PASS] #1 | verified")\n',
                mode="ro",
                prompt="Review applied target from another repo",
                task_type="review",
                target_job_id=target_id,
            )
            self.assertEqual(res["status"], "completed", res.get("error"))
            review_job = jobs.load_job(res["job_id"], data)
            assembled = review_job["assembled_prompt"]
            self.assertIn(
                f"Diff location: inspect `git diff` in {target_repo.resolve()}.",
                assembled,
            )
            self.assertNotIn(
                f"Diff location: inspect `git diff` in {caller_repo.resolve()}.",
                assembled,
            )


class TestMcpAcceptanceSurface(unittest.TestCase):
    def test_compact_job_text_includes_acceptance_and_impact_when_present(self) -> None:
        pass_report = parse_acceptance_report(
            "[PASS] #1 | ok\n[PASS] #2 | ok", ["a", "b"]
        )
        impact = {
            "impacted_files": [{"path": "app/a.py"}, {"path": "app/b.py"}],
            "total_impacted_files": 2,
        }
        base = {
            "job_id": "job_mcp_1",
            "status": "completed",
            "backend": "dsh",
            "mode": "ro",
            "changed_files": [],
            "exit_code": 0,
            "duration_ms": 12,
            "auto_applied": False,
        }
        plain_text = turnout_mcp._compact_job_text(base)
        self.assertNotIn("acceptance:", plain_text)
        self.assertNotIn("impact:", plain_text)

        rich = dict(base, acceptance_report=pass_report, impact_map=impact)
        lines = turnout_mcp._compact_job_text(rich).splitlines()
        self.assertIn(
            "acceptance: PASS [review] (2/2 pass, 0 fail, 0 unverified, 0 blocker, 0 minor)",
            lines,
        )
        self.assertIn("impact: 2 ext files (app/a.py, app/b.py)", lines)

        self_report = parse_acceptance_report(
            "[SELF_PASS] #1 | ok", ["a"], source="self_check"
        )
        self_lines = turnout_mcp._compact_job_text(
            dict(base, acceptance_report=self_report)
        ).splitlines()
        self.assertIn(
            "acceptance: SELF_CHECK [self] (1/1 self-pass; unreviewed)", self_lines
        )

    def test_turnout_run_schema_exposes_criteria_target_and_budget(self) -> None:
        visible = [
            t
            for t in turnout_mcp.TOOLS
            if t.get("_meta", {}).get("ui", {}).get("visibility") != ["app"]
        ]
        self.assertEqual(len(visible), 3)
        run_tool = next(t for t in visible if t["name"] == "turnout_run")
        props = run_tool["inputSchema"]["properties"]
        self.assertEqual(props["criteria"]["type"], "array")
        self.assertEqual(props["criteria"]["items"], {"type": "string"})
        self.assertEqual(props["target_job_id"]["type"], "string")

        model_tools = [
            {
                "name": t["name"],
                "description": t["description"],
                "inputSchema": t["inputSchema"],
            }
            for t in visible
        ]
        schema_text = json.dumps(model_tools, separators=(",", ":"))
        schema_tokens = _estimate_tokens(schema_text)
        self.assertLessEqual(
            schema_tokens, 430, f"tool schema tokens too high: {schema_tokens}"
        )


class TestCtlAcceptanceSurface(unittest.TestCase):
    def test_parser_accepts_repeatable_criteria_and_target_job(self) -> None:
        parser = ctl.build_parser()
        args = parser.parse_args(
            [
                "run",
                "--prompt",
                "do it",
                "--criteria",
                "first",
                "--criteria",
                "second",
                "--target-job",
                "job_target_1",
            ]
        )
        self.assertEqual(args.criteria, ["first", "second"])
        self.assertEqual(args.target_job_id, "job_target_1")
        defaults = parser.parse_args(["run", "--prompt", "do it"])
        self.assertIsNone(defaults.criteria)
        self.assertIsNone(defaults.target_job_id)

    def test_run_passes_criteria_and_target_job_to_start_job(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = io.StringIO()
            captured: dict = {}

            def fake_start_job(**kwargs: object) -> dict:
                captured.update(kwargs)
                return {
                    "job_id": "job_cli_json",
                    "status": "completed",
                    "backend": "dsh",
                    "mode": "ro",
                    "changed_files": [],
                    "exit_code": 0,
                    "duration_ms": 5,
                    "auto_applied": False,
                }

            with mock.patch("server.ctl.start_job", side_effect=fake_start_job):
                with contextlib.redirect_stdout(out):
                    rc = ctl.main(
                        [
                            "run",
                            "--cwd",
                            tmp,
                            "--prompt",
                            "do it",
                            "--criteria",
                            "first",
                            "--criteria",
                            "second",
                            "--target-job",
                            "job_target_1",
                            "--json",
                        ]
                    )
            self.assertEqual(rc, 0)
            self.assertEqual(captured.get("criteria"), ["first", "second"])
            self.assertEqual(captured.get("target_job_id"), "job_target_1")
            self.assertEqual(captured.get("prompt"), "do it")
            self.assertEqual(captured.get("cwd"), str(Path(tmp).resolve()))
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["job_id"], "job_cli_json")

    def test_cmd_run_prints_compact_acceptance_and_impact_in_text_mode(self) -> None:
        report = parse_acceptance_report(
            "[PASS] #1 | ok\n[PASS] #2 | ok", ["a", "b"]
        )
        impact = {
            "impacted_files": [{"path": "app/a.py"}, {"path": "app/b.py"}],
            "total_impacted_files": 2,
        }
        result = {
            "job_id": "job_run_text",
            "status": "completed",
            "backend": "dsh",
            "mode": "ro",
            "changed_files": ["a.py"],
            "exit_code": 0,
            "duration_ms": 10,
            "auto_applied": False,
            "acceptance_report": report,
            "impact_map": impact,
        }
        args = ctl.build_parser().parse_args(["run", "--prompt", "do it"])
        out = io.StringIO()
        with mock.patch("server.ctl.start_job", return_value=result):
            with contextlib.redirect_stdout(out):
                rc = ctl._cmd_run(args)
        self.assertEqual(rc, 0)
        text = out.getvalue()
        self.assertIn(
            "acceptance: PASS [review] (2/2 pass, 0 fail, 0 unverified, 0 blocker, 0 minor)",
            text,
        )
        self.assertIn("impact: 2 ext files (app/a.py, app/b.py)", text)
        self.assertNotIn('"acceptance_report"', text)
        self.assertNotIn('"impact_map"', text)

        json_args = ctl.build_parser().parse_args(
            ["run", "--prompt", "do it", "--json"]
        )
        out_json = io.StringIO()
        with mock.patch("server.ctl.start_job", return_value=result):
            with contextlib.redirect_stdout(out_json):
                rc_json = ctl._cmd_run(json_args)
        self.assertEqual(rc_json, 0)
        self.assertNotIn("acceptance: PASS [review]", out_json.getvalue())
        payload = json.loads(out_json.getvalue())
        self.assertEqual(payload["acceptance_report"]["verdict"], "pass")
        self.assertEqual(payload["impact_map"]["total_impacted_files"], 2)

    def test_cmd_await_prints_compact_acceptance_and_impact_in_text_mode(self) -> None:
        report = parse_acceptance_report(
            "[PASS] #1 | ok\n[PASS] #2 | ok", ["a", "b"]
        )
        impact = {
            "impacted_files": [{"path": "app/a.py"}, {"path": "app/b.py"}],
            "total_impacted_files": 2,
        }
        job = {
            "job_id": "job_wait_1",
            "status": "completed",
            "backend": "dsh",
            "mode": "ro",
            "changed_files": ["app/feature.py"],
            "exit_code": 0,
            "duration_ms": 15,
            "auto_applied": False,
            "acceptance_report": report,
            "impact_map": impact,
            "summary": "done",
        }
        await_res = {"jobs": [job], "timed_out": False}
        for extra in ([], ["--brief"]):
            with self.subTest(extra=extra):
                args = ctl.build_parser().parse_args(
                    ["await", "job_wait_1", *extra]
                )
                out = io.StringIO()
                with mock.patch("server.ctl.await_jobs", return_value=await_res):
                    with contextlib.redirect_stdout(out):
                        rc = ctl._cmd_await(args)
                self.assertEqual(rc, 0)
                text = out.getvalue()
                self.assertIn(
                    "acceptance: PASS [review] (2/2 pass, 0 fail, 0 unverified, 0 blocker, 0 minor)",
                    text,
                )
                self.assertIn("impact: 2 ext files (app/a.py, app/b.py)", text)
                self.assertNotIn('"acceptance_report"', text)
                self.assertNotIn('"impact_map"', text)

        args_json = ctl.build_parser().parse_args(
            ["await", "job_wait_1", "--json"]
        )
        out_json = io.StringIO()
        with mock.patch("server.ctl.await_jobs", return_value=await_res):
            with contextlib.redirect_stdout(out_json):
                rc_json = ctl._cmd_await(args_json)
        self.assertEqual(rc_json, 0)
        self.assertNotIn("acceptance: PASS [review]", out_json.getvalue())
        payload = json.loads(out_json.getvalue())
        self.assertEqual(payload["jobs"][0]["acceptance_report"]["verdict"], "pass")


class TestSwarmAcceptanceAggregation(unittest.TestCase):
    def test_compute_swarm_summary_aggregates_acceptance_and_prioritizes_flag(
        self,
    ) -> None:
        fail_report = parse_acceptance_report(
            "[PASS] #1 | ok\n[FAIL] #2 | missing audit",
            ["a", "b"],
            source="independent_review",
        )
        needs_report = parse_acceptance_report(
            "[PASS] #1 | only one", ["a", "b"], source="independent_review"
        )
        pass_report = parse_acceptance_report(
            "[PASS] #1 | ok", ["a"], source="independent_review"
        )
        self_report = parse_acceptance_report(
            "[SELF_PASS] #1 | ok", ["a"], source="self_check"
        )
        summary_jobs = [
            {
                "job_id": "j1",
                "status": "completed",
                "mode": "rw",
                "changed_files": ["a.py"],
                "change_fingerprint": {
                    "total_added": 5,
                    "total_deleted": 1,
                    "flags": [
                        "TESTS_MODIFIED",
                        "OUT_OF_SCOPE_EDIT",
                        "CUSTOM_FLAG",
                    ],
                },
                "acceptance_report": fail_report,
            },
            {
                "job_id": "j2",
                "status": "completed",
                "mode": "rw",
                "changed_files": ["b.py"],
                "change_fingerprint": {
                    "total_added": 2,
                    "total_deleted": 0,
                    "flags": [
                        "STATIC_CHECK_FAILED",
                        "LARGE_DELETION",
                        "TESTS_MODIFIED",
                    ],
                },
                "static_check": {
                    "passed": False,
                    "issues": [
                        {
                            "path": "b.py",
                            "line": 1,
                            "kind": "python_syntax",
                            "message": "bad",
                        }
                    ],
                },
                "acceptance_report": needs_report,
            },
            {
                "job_id": "j3",
                "status": "completed",
                "mode": "rw",
                "changed_files": ["c.py"],
                "change_fingerprint": {
                    "total_added": 0,
                    "total_deleted": 0,
                    "flags": [],
                },
                "acceptance_report": pass_report,
            },
            {
                "job_id": "j4",
                "status": "completed",
                "mode": "rw",
                "changed_files": ["d.py"],
                "change_fingerprint": {
                    "total_added": 1,
                    "total_deleted": 0,
                    "flags": [],
                },
                "acceptance_report": self_report,
            },
            {
                "job_id": "j5",
                "status": "completed",
                "mode": "ro",
                "changed_files": ["noise.py"],
                "change_fingerprint": {
                    "total_added": 999,
                    "total_deleted": 999,
                    "flags": [
                        "OUT_OF_SCOPE_EDIT",
                        "LARGE_DELETION",
                        "STATIC_CHECK_FAILED",
                    ],
                },
                "static_check": {"passed": False, "issues": [{}]},
                "acceptance_report": fail_report,
            },
        ]
        summary = swarm.compute_swarm_summary(
            {"swarm_id": "swm_stage_b"}, summary_jobs
        )
        self.assertEqual(summary["acceptance_failed_count"], 1)
        self.assertEqual(summary["acceptance_needs_verify_count"], 1)
        self.assertEqual(summary["static_check_failed_count"], 1)
        self.assertEqual(summary["out_of_scope_count"], 1)
        self.assertEqual(
            summary["risk_flags"],
            [
                "ACCEPTANCE_FAILED",
                "OUT_OF_SCOPE_EDIT",
                "STATIC_CHECK_FAILED",
                "TESTS_MODIFIED",
                "LARGE_DELETION",
                "CUSTOM_FLAG",
            ],
        )
        self.assertEqual(summary["risk_flags"][0], "ACCEPTANCE_FAILED")

    def test_format_swarm_brief_prints_acceptance_and_impact_under_members(
        self,
    ) -> None:
        fail_report = parse_acceptance_report(
            "[PASS] #1 | ok\n[FAIL] #2 | missing audit",
            ["a", "b"],
            source="independent_review",
        )
        self_report = parse_acceptance_report(
            "[SELF_PASS] #1 | ok", ["a"], source="self_check"
        )
        brief_jobs = [
            {
                "job_id": "j_ok",
                "status": "completed",
                "mode": "rw",
                "summary": "fine",
                "changed_files": ["a.py"],
                "acceptance_report": fail_report,
                "impact_map": {
                    "impacted_files": [
                        {"path": "app/caller.py"},
                        {"path": "app/other.py"},
                    ],
                    "total_impacted_files": 2,
                },
            },
            {
                "job_id": "j_self",
                "status": "completed",
                "mode": "ro",
                "summary": "self check",
                "acceptance_report": self_report,
                "impact_map": {
                    "impacted_files": [{"path": "lib.py"}],
                    "total_impacted_files": 1,
                },
            },
        ]
        brief = swarm.format_swarm_brief(
            "swm_brief", brief_jobs, max_total_chars=6000
        )
        lines = brief.splitlines()
        expected_fail = "  " + format_acceptance_compact(fail_report)
        expected_impact = "  impact: 2 ext files (app/caller.py, app/other.py)"
        expected_self = "  " + format_acceptance_compact(self_report)
        self.assertIn(expected_fail, lines)
        self.assertIn(expected_impact, lines)
        self.assertIn(expected_self, lines)
        self.assertIn("  impact: 1 ext files (lib.py)", lines)

        j_ok_idx = next(i for i, line in enumerate(lines) if line.startswith("- j_ok "))
        fail_idx = lines.index(expected_fail)
        impact_idx = lines.index(expected_impact)
        j_self_idx = next(
            i for i, line in enumerate(lines) if line.startswith("- j_self ")
        )
        self.assertLess(j_ok_idx, fail_idx)
        self.assertLess(fail_idx, impact_idx)
        self.assertLess(impact_idx, j_self_idx)


if __name__ == "__main__":
    unittest.main()
