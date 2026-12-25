"""Scope-guard regression tests for server/jobs.py review fixes."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from server import jobs
from server.config import TurnoutError


def _make_job(
    data_dir: Path,
    repo: Path,
    wt: Path,
    *,
    job_id: str,
    mode: str = "rw",
    status: str = "completed",
    prompt_files: list[str] | None = None,
    **extra: object,
) -> dict:
    job = {
        "job_id": job_id,
        "status": status,
        "mode": mode,
        "repo_root": str(repo),
        "worktree_path": str(wt),
        "base_commit": "0" * 40,
        "prompt_files": prompt_files if prompt_files is not None else ["allowed.txt"],
        "changed_files": [],
        "created_at": 1,
    }
    job.update(extra)
    jobs.save_job(job, data_dir)
    return job


class TestChangeFingerprintScope(unittest.TestCase):
    def test_ro_job_with_prompt_files_gets_no_out_of_scope(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wt = Path(tmp) / "wt"
            wt.mkdir()
            raw_changes = [{"path": "extra.txt", "op": "modified"}]

            ro_job = {
                "job_id": "job_ro",
                "mode": "ro",
                "worktree_path": str(wt),
                "prompt_files": ["allowed.txt"],
            }
            fp = jobs._apply_change_fingerprint(ro_job, raw_changes)
            self.assertIsNotNone(fp)
            self.assertNotIn("out_of_scope_files", ro_job)
            self.assertNotIn("OUT_OF_SCOPE_EDIT", fp["flags"])
            self.assertEqual(fp["out_of_scope_files"], [])

            rw_job = {
                "job_id": "job_rw",
                "mode": "rw",
                "worktree_path": str(wt),
                "prompt_files": ["allowed.txt"],
            }
            fp_rw = jobs._apply_change_fingerprint(rw_job, raw_changes)
            self.assertIsNotNone(fp_rw)
            self.assertEqual(rw_job.get("out_of_scope_files"), ["extra.txt"])
            self.assertIn("OUT_OF_SCOPE_EDIT", fp_rw["flags"])

            handed_job = {
                "job_id": "job_handed",
                "mode": "rw",
                "worktree_path": str(wt),
                "prompt_files": ["allowed.txt"],
                "worktree_handed_off_to": "job_next",
            }
            fp_handed = jobs._apply_change_fingerprint(handed_job, raw_changes)
            self.assertIsNotNone(fp_handed)
            self.assertNotIn("out_of_scope_files", handed_job)

    def test_fingerprint_none_clears_stale_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wt = Path(tmp) / "wt"
            wt.mkdir()
            job = {
                "job_id": "job_stale",
                "mode": "rw",
                "worktree_path": str(wt),
                "worktree_root": tmp,
                "prompt_files": ["allowed.txt"],
                "change_fingerprint": {"files_changed": 1},
                "out_of_scope_files": ["stale.txt"],
            }
            result = jobs._apply_change_fingerprint(job, [])
            self.assertIsNone(result)
            self.assertNotIn("change_fingerprint", job)
            self.assertNotIn("out_of_scope_files", job)


class TestApplyScopeGuard(unittest.TestCase):
    def test_get_changed_files_error_aborts_apply_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data = base / "data"
            repo = base / "repo"
            wt = base / "wt"
            data.mkdir()
            repo.mkdir()
            wt.mkdir()
            job = _make_job(data, repo, wt, job_id="job_fail_closed", prompt_files=["allowed.txt"])
            with (
                mock.patch(
                    "server.jobs.get_changed_files",
                    side_effect=TurnoutError("GIT_ERROR", "diff failed"),
                ) as mocked_changes,
                mock.patch("server.jobs.apply_worktree_changes") as mocked_apply,
            ):
                with self.assertRaises(TurnoutError) as ctx:
                    jobs.apply_job(job["job_id"], force=False, data_dir=data)
                self.assertEqual(ctx.exception.code, "GIT_ERROR")
                mocked_changes.assert_called()
                mocked_apply.assert_not_called()
            saved = jobs.load_job(job["job_id"], data)
            self.assertEqual(saved["status"], "completed")

    def test_forced_apply_clears_out_of_scope_error_code_and_sets_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data = base / "data"
            repo = base / "repo"
            wt = base / "wt"
            data.mkdir()
            repo.mkdir()
            wt.mkdir()
            job = _make_job(
                data,
                repo,
                wt,
                job_id="job_force_apply",
                prompt_files=["allowed.txt"],
                error_code="OUT_OF_SCOPE_EDIT",
                out_of_scope_files=["extra.txt"],
                warning="blocked",
            )
            changes = [
                {"path": "allowed.txt", "op": "modified"},
                {"path": "extra.txt", "op": "created"},
            ]
            snapshot = base / "snap1"
            with (
                mock.patch("server.jobs.get_changed_files", return_value=changes),
                mock.patch(
                    "server.jobs.apply_worktree_changes",
                    return_value={"applied": True, "snapshot_path": str(snapshot)},
                ),
            ):
                result = jobs.apply_job(job["job_id"], force=True, data_dir=data)
            self.assertEqual(result["status"], "applied")
            self.assertIs(result.get("out_of_scope_override"), True)
            self.assertIn("extra.txt", result.get("out_of_scope_files") or [])
            saved = jobs.load_job(job["job_id"], data)
            self.assertNotIn("error_code", saved)
            self.assertIs(saved.get("out_of_scope_override"), True)

            # A later out-of-scope-free forced apply must not keep stale override.
            saved["status"] = "completed"
            saved.pop("out_of_scope_override", None)
            saved["out_of_scope_override"] = True
            jobs.save_job(saved, data)
            in_scope = [{"path": "allowed.txt", "op": "modified"}]
            with (
                mock.patch("server.jobs.get_changed_files", return_value=in_scope),
                mock.patch(
                    "server.jobs.apply_worktree_changes",
                    return_value={"applied": True, "snapshot_path": str(base / "snap2")},
                ),
            ):
                results2 = jobs.apply_job(job["job_id"], force=True, data_dir=data)
            self.assertEqual(results2["status"], "applied")
            self.assertNotIn("out_of_scope_override", results2)
            saved2 = jobs.load_job(job["job_id"], data)
            self.assertNotIn("out_of_scope_override", saved2)

    def test_undo_pops_out_of_scope_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data = base / "data"
            repo = base / "repo"
            wt = base / "wt"
            data.mkdir()
            repo.mkdir()
            wt.mkdir()
            job = _make_job(
                data,
                repo,
                wt,
                job_id="job_undo_override",
                status="applied",
                out_of_scope_override=True,
            )
            with mock.patch(
                "server.jobs.undo_snapshot",
                return_value={"snapshot_path": str(base / "snap")},
            ):
                result = jobs.undo_job(job["job_id"], data_dir=data)
            self.assertEqual(result["status"], "reverted")
            saved = jobs.load_job(job["job_id"], data)
            self.assertEqual(saved["status"], "reverted")
            self.assertNotIn("out_of_scope_override", saved)


if __name__ == "__main__":
    unittest.main()
