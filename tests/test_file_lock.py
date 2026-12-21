import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from server import file_lock
from server.config import TurnoutError


class TestFileLock(unittest.TestCase):
    def test_same_thread_reentry_does_not_deadlock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            lock_path = Path(td) / "nested" / "repo.lock"
            with file_lock.interprocess_file_lock(lock_path, timeout_sec=1.0) as outer:
                self.assertTrue(outer)
                with file_lock.interprocess_file_lock(lock_path, timeout_sec=1.0) as inner:
                    self.assertTrue(inner)
                with file_lock.require_file_lock(lock_path, timeout_sec=1.0):
                    pass
            # Lock is fully released after outermost exit.
            with file_lock.interprocess_file_lock(lock_path, timeout_sec=1.0) as again:
                self.assertTrue(again)

    def test_multithread_mutual_exclusion(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            lock_path = Path(td) / "repo.lock"
            state = {"active": 0, "max_active": 0}
            guard = threading.Lock()
            acquired_all = []
            errors = []

            def worker() -> None:
                try:
                    with file_lock.interprocess_file_lock(lock_path, timeout_sec=5.0) as ok:
                        acquired_all.append(ok)
                        with guard:
                            state["active"] += 1
                            state["max_active"] = max(state["max_active"], state["active"])
                        time.sleep(0.05)
                        with guard:
                            state["active"] -= 1
                except BaseException as exc:  # pragma: no cover - surfaced below
                    errors.append(exc)

            threads = [threading.Thread(target=worker) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10.0)
                self.assertFalse(t.is_alive())
            self.assertEqual(errors, [])
            self.assertEqual(acquired_all, [True, True, True, True])
            self.assertEqual(state["max_active"], 1)

    def test_thread_timeout_returns_false_and_preserves_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            lock_path = Path(td) / "repo.lock"
            lock_path.write_text("sentinel", encoding="utf-8")
            ready = threading.Event()
            release = threading.Event()

            def holder() -> None:
                with file_lock.interprocess_file_lock(lock_path, timeout_sec=5.0) as ok:
                    self.assertTrue(ok)
                    ready.set()
                    release.wait(timeout=5.0)

            t = threading.Thread(target=holder)
            t.start()
            try:
                self.assertTrue(ready.wait(timeout=5.0))
                with file_lock.interprocess_file_lock(lock_path, timeout_sec=0.15) as ok:
                    self.assertFalse(ok)
                with self.assertRaises(TurnoutError) as ctx:
                    with file_lock.require_file_lock(lock_path, timeout_sec=0.15):
                        self.fail("lock should not be acquired")
                self.assertEqual(ctx.exception.code, "LOCK_TIMEOUT")
            finally:
                release.set()
                t.join(timeout=5.0)
            self.assertEqual(lock_path.read_text(encoding="utf-8"), "sentinel")

    def test_cross_process_mutual_exclusion_and_timeout(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        child_script = (
            "import sys, time\n"
            "from pathlib import Path\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "from server.file_lock import interprocess_file_lock\n"
            "lock = Path(sys.argv[2])\n"
            "ready = Path(sys.argv[3])\n"
            "with interprocess_file_lock(lock, timeout_sec=5.0) as ok:\n"
            "    if not ok:\n"
            "        raise SystemExit(2)\n"
            "    ready.write_text('ready', encoding='utf-8')\n"
            "    time.sleep(1.5)\n"
        )
        with tempfile.TemporaryDirectory() as td:
            lock_path = Path(td) / "locks" / "repo.lock"
            ready_path = Path(td) / "ready.txt"
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    child_script,
                    str(repo_root),
                    str(lock_path),
                    str(ready_path),
                ],
                cwd=str(repo_root),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
            )
            try:
                deadline = time.monotonic() + 10.0
                while not ready_path.exists():
                    if proc.poll() is not None:
                        out, err = proc.communicate(timeout=5.0)
                        self.fail(f"child exited early rc={proc.returncode}: {out} {err}")
                    if time.monotonic() > deadline:
                        self.fail("child did not acquire lock in time")
                    time.sleep(0.02)

                with file_lock.interprocess_file_lock(lock_path, timeout_sec=0.25) as ok:
                    self.assertFalse(ok)
                with self.assertRaises(TurnoutError) as ctx:
                    with file_lock.require_file_lock(
                        lock_path,
                        timeout_sec=0.25,
                        resource_label="repo:/demo",
                    ):
                        self.fail("lock should not be acquired")
                self.assertEqual(ctx.exception.code, "LOCK_TIMEOUT")
                self.assertEqual(ctx.exception.details.get("resource"), "repo:/demo")

                proc.wait(timeout=10.0)
                self.assertEqual(proc.returncode, 0)

                with file_lock.interprocess_file_lock(lock_path, timeout_sec=1.0) as ok:
                    self.assertTrue(ok)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5.0)
                if proc.stdout is not None:
                    proc.stdout.close()
                if proc.stderr is not None:
                    proc.stderr.close()

    def test_read_text_with_retry_recovers_after_permission_errors(self) -> None:
        path = Path("dummy.txt")
        side_effect = [
            PermissionError("busy"),
            PermissionError("busy"),
            "payload",
        ]
        with mock.patch.object(Path, "read_text", side_effect=side_effect) as mocked:
            result = file_lock.read_text_with_retry(path, retries=4, base_delay=0.001)
        self.assertEqual(result, "payload")
        self.assertEqual(mocked.call_count, 3)
        self.assertEqual(mocked.call_args.kwargs.get("encoding"), "utf-8")

    def test_read_text_with_retry_retries_winerror_32(self) -> None:
        path = Path("dummy.txt")
        sharing = OSError(13, "sharing violation")
        sharing.winerror = 32  # type: ignore[attr-defined]
        with mock.patch.object(Path, "read_text", side_effect=[sharing, "ok"]) as mocked:
            result = file_lock.read_text_with_retry(path, retries=2, base_delay=0.001)
        self.assertEqual(result, "ok")
        self.assertEqual(mocked.call_count, 2)

    def test_read_text_with_retry_does_not_retry_non_transient_error(self) -> None:
        path = Path("missing.txt")
        with mock.patch.object(Path, "read_text", side_effect=FileNotFoundError("gone")) as mocked:
            with self.assertRaises(FileNotFoundError):
                file_lock.read_text_with_retry(path, retries=4, base_delay=0.001)
        self.assertEqual(mocked.call_count, 1)

    def test_read_text_with_retry_exhaustion_reraises(self) -> None:
        path = Path("dummy.txt")
        with mock.patch.object(
            Path, "read_text", side_effect=PermissionError("always busy")
        ) as mocked:
            with self.assertRaises(PermissionError):
                file_lock.read_text_with_retry(path, retries=3, base_delay=0.001)
        self.assertEqual(mocked.call_count, 4)

    def test_read_json_with_retry(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "data.json"
            path.write_text('{"ok": true, "n": 3}', encoding="utf-8")
            self.assertEqual(file_lock.read_json_with_retry(path), {"ok": True, "n": 3})

    def test_repo_lock_path_is_stable_and_under_locks_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td) / "data"
            repo_root = Path(td) / "workspace" / "repo"
            repo_root.mkdir(parents=True)
            first = file_lock.repo_lock_path(data_dir, repo_root)
            second = file_lock.repo_lock_path(
                data_dir,
                Path(td) / "workspace" / "other" / ".." / "repo",
            )
            third = file_lock.repo_lock_path(data_dir, Path(td) / "workspace" / "other-repo")
            self.assertEqual(first, second)
            self.assertNotEqual(first, third)
            self.assertEqual(first.parent, data_dir / "locks")
            self.assertRegex(first.name, re.compile(r"^repo_[0-9a-f]{16}\.lock$"))
            self.assertIsInstance(os.fspath(first), str)


if __name__ == "__main__":
    unittest.main()
