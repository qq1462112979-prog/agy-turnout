import json
import tempfile
import unittest
from pathlib import Path

from server import backend_health as bh


class TestBackendHealth(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_health_file_path_uses_data_dir(self) -> None:
        self.assertEqual(
            bh.health_file_path(self.data_dir),
            self.data_dir / "backend_health.json",
        )

    def test_rate_limit_trips_cooldown_immediately(self) -> None:
        now = 1000.0
        entry = bh.record_backend_failure(
            "backend-a",
            "rate_limit",
            detail="429 Too Many Requests",
            data_dir=self.data_dir,
            now=now,
        )
        self.assertTrue(entry["degraded"])
        self.assertEqual(entry["reason"], "rate_limit")
        self.assertEqual(entry["until"], now + bh.RATE_LIMIT_COOLDOWN_SEC)
        degraded = bh.get_degraded_backends(self.data_dir, now=now)
        self.assertIn("backend-a", degraded)
        self.assertEqual(degraded["backend-a"]["reason"], "rate_limit")
        self.assertEqual(
            degraded["backend-a"]["remaining_sec"],
            int(bh.RATE_LIMIT_COOLDOWN_SEC),
        )

    def test_auth_error_trips_cooldown_immediately(self) -> None:
        now = 2000.0
        entry = bh.record_backend_failure(
            "backend-b",
            "auth_error",
            detail="401 Unauthorized",
            data_dir=self.data_dir,
            now=now,
        )
        self.assertTrue(entry["degraded"])
        self.assertEqual(entry["reason"], "auth_error")
        self.assertEqual(entry["until"], now + bh.AUTH_ERROR_COOLDOWN_SEC)
        degraded = bh.get_degraded_backends(self.data_dir, now=now)
        self.assertEqual(degraded["backend-b"]["reason"], "auth_error")
        self.assertEqual(
            degraded["backend-b"]["remaining_sec"],
            int(bh.AUTH_ERROR_COOLDOWN_SEC),
        )

    def test_adapter_error_requires_two_consecutive_failures(self) -> None:
        now = 3000.0
        first = bh.record_backend_failure(
            "backend-c",
            "adapter_error",
            detail="transient parse error",
            data_dir=self.data_dir,
            now=now,
        )
        self.assertFalse(first["degraded"])
        self.assertEqual(first["consecutive_failures"], 1)
        self.assertEqual(bh.get_degraded_backends(self.data_dir, now=now), {})

        second = bh.record_backend_failure(
            "backend-c",
            "adapter_error",
            detail="transient parse error",
            data_dir=self.data_dir,
            now=now + 1.0,
        )
        self.assertTrue(second["degraded"])
        self.assertEqual(second["consecutive_failures"], 2)
        self.assertEqual(
            second["until"],
            now + 1.0 + bh.ADAPTER_ERROR_COOLDOWN_SEC,
        )
        degraded = bh.get_degraded_backends(self.data_dir, now=now + 1.0)
        self.assertIn("backend-c", degraded)
        self.assertEqual(degraded["backend-c"]["consecutive_failures"], 2)

    def test_unknown_reason_treated_as_adapter_error(self) -> None:
        now = 3500.0
        first = bh.record_backend_failure(
            "backend-x",
            "something_else",
            data_dir=self.data_dir,
            now=now,
        )
        self.assertEqual(first["reason"], "adapter_error")
        self.assertFalse(first["degraded"])

    def test_cooldown_auto_expires(self) -> None:
        now = 4000.0
        entry = bh.record_backend_failure(
            "backend-d",
            "rate_limit",
            data_dir=self.data_dir,
            now=now,
        )
        until = entry["until"]
        self.assertEqual(
            bh.get_degraded_backends(self.data_dir, now=until - 0.5)["backend-d"][
                "remaining_sec"
            ],
            1,
        )
        self.assertEqual(bh.get_degraded_backends(self.data_dir, now=until), {})
        self.assertEqual(bh.get_degraded_backends(self.data_dir, now=until + 10.0), {})

    def test_record_success_clears_cooldown_and_failures(self) -> None:
        now = 5000.0
        bh.record_backend_failure(
            "backend-e",
            "rate_limit",
            data_dir=self.data_dir,
            now=now,
        )
        self.assertIn("backend-e", bh.get_degraded_backends(self.data_dir, now=now))

        bh.record_backend_success("backend-e", data_dir=self.data_dir, now=now + 1.0)
        self.assertEqual(bh.get_degraded_backends(self.data_dir, now=now + 1.0), {})

        # A single adapter failure after success must not trip (counter reset).
        after = bh.record_backend_failure(
            "backend-e",
            "adapter_error",
            data_dir=self.data_dir,
            now=now + 2.0,
        )
        self.assertEqual(after["consecutive_failures"], 1)
        self.assertFalse(after["degraded"])

    def test_detect_auth_error_positive_cases(self) -> None:
        samples = [
            "HTTP 401 Unauthorized",
            "status code 403",
            "invalid api key provided",
            "invalid_api_key",
            "Invalid API Key",
            "unauthorized access",
            "Authentication failed for user",
            "Permission denied",
        ]
        for sample in samples:
            with self.subTest(sample=sample):
                self.assertIsNotNone(bh.detect_auth_error(sample))

    def test_detect_auth_error_negative_cases(self) -> None:
        samples = [
            "",
            "429 rate limit exceeded",
            "timeout after 30s",
            "model not found",
            "invalid model name",
            "connection reset by peer",
        ]
        for sample in samples:
            with self.subTest(sample=sample):
                self.assertIsNone(bh.detect_auth_error(sample))

    def test_corrupt_json_degrades_safely(self) -> None:
        path = bh.health_file_path(self.data_dir)
        path.write_text("{not valid json!!!", encoding="utf-8")
        self.assertEqual(bh.get_degraded_backends(self.data_dir), {})
        # Writes must recover from corrupt state without raising.
        entry = bh.record_backend_failure(
            "backend-f",
            "rate_limit",
            data_dir=self.data_dir,
            now=6000.0,
        )
        self.assertTrue(entry["degraded"])
        self.assertIn(
            "backend-f",
            bh.get_degraded_backends(self.data_dir, now=6000.0),
        )
        # Non-dict JSON also degrades safely.
        path.write_text(json.dumps(["unexpected", "list"]), encoding="utf-8")
        self.assertEqual(bh.get_degraded_backends(self.data_dir, now=6000.0), {})

    def test_clear_backend_health_single_and_full(self) -> None:
        now = 7000.0
        for name in ("backend-g", "backend-h"):
            bh.record_backend_failure(
                name,
                "rate_limit",
                data_dir=self.data_dir,
                now=now,
            )
        bh.clear_backend_health("backend-g", data_dir=self.data_dir)
        degraded = bh.get_degraded_backends(self.data_dir, now=now)
        self.assertEqual(list(degraded.keys()), ["backend-h"])

        bh.clear_backend_health(data_dir=self.data_dir)
        self.assertEqual(bh.get_degraded_backends(self.data_dir, now=now), {})

    def test_empty_backend_name_is_noop(self) -> None:
        self.assertEqual(
            bh.record_backend_failure("  ", "rate_limit", data_dir=self.data_dir),
            {},
        )
        bh.record_backend_success("", data_dir=self.data_dir)
        self.assertEqual(bh.get_degraded_backends(self.data_dir), {})

    def test_detail_sanitized_and_truncated(self) -> None:
        detail = "line1\nline2 " + ("x" * 500)
        entry = bh.record_backend_failure(
            "backend-i",
            "auth_error",
            detail=detail,
            data_dir=self.data_dir,
            now=8000.0,
        )
        self.assertLessEqual(len(entry["detail"]), 200)
        self.assertNotIn("\n", entry["detail"])


if __name__ == "__main__":
    unittest.main()
