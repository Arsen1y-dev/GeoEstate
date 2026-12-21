import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

from pipeline.airflow_ops.orchestration.operational_summary import load_quality, publish, summarize


class OperationalSummaryTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 14, 23, 22, tzinfo=timezone.utc)
        self.start = self.now - timedelta(minutes=2)
        self.valid = {
            "schema_version": 1,
            "status": "ok",
            "generated_at": (self.now - timedelta(minutes=1)).isoformat(),
            "window_hours": 24,
            "cities": {key: {"status": "ok", "inspection": "private value",
                             "collection": {"saved": 7, "last_observed_at": self.start.isoformat()},
                             "actuality": {"confirmed": 12, "unknown": 2, "last_observed_at": self.start.isoformat()}}
                       for key in ("moscow", "spb", "saratov", "engels")},
            "raw": "must not appear",
        }

    def test_summarize_successfully_and_redact(self):
        summary = summarize(self.valid, self.now, self.start, "success")
        self.assertEqual(summary["status"], "ok")
        self.assertEqual(summary["quality_checked_at"], self.valid["generated_at"])
        self.assertNotIn("private value", repr(summary))
        self.assertNotIn("must not appear", repr(summary))
        self.assertEqual(summary["cities"]["moscow"]["accepted_cards"], 7)
        self.assertEqual(summary["cities"]["moscow"]["confirmed_rechecks"], 12)
        self.assertEqual(summary["cities"]["moscow"]["unknown_rechecks"], 2)
        self.assertEqual(summary["window_hours"], 24)
        self.assertEqual(summary["cities"]["engels"]["confirmed_rechecks"], 12)

    def test_missing_engels_cannot_publish_ok(self):
        del self.valid['cities']['engels']
        summary = summarize(self.valid, self.now, self.start, "success")
        self.assertEqual(summary['status'], 'degraded')
        self.assertEqual(summary['cities']['engels']['quality'], 'unknown')
        self.assertIsNone(summary['cities']['engels']['confirmed_rechecks'])

    def test_previous_run_cannot_be_republished(self):
        self.valid["generated_at"] = (self.start - timedelta(microseconds=1)).isoformat()
        result = summarize(self.valid, self.now, self.start, "failed")
        self.assertEqual(result["status"], "unknown")
        self.assertIsNone(result["quality_checked_at"])

    def test_fresh_unhealthy_and_failed_task_remain_degraded(self):
        for status in ("ok", "unhealthy", "error"):
            self.valid["status"] = status
            result = summarize(self.valid, self.now, self.start, "failed")
            self.assertEqual(result["status"], "degraded")
            self.assertEqual(result["cities"]["spb"]["confirmed_rechecks"], 12)
        self.valid["cities"]["spb"] = {"status": "unhealthy", "collection": {"saved": -1},
                                       "actuality": {"confirmed": True, "unknown": 4,
                                                     "last_observed_at": "yesterday"}}
        result = summarize(self.valid, self.now, self.start, "failed")
        self.assertEqual(result["cities"]["spb"]["quality"], "unhealthy")
        self.assertIsNone(result["cities"]["spb"]["confirmed_rechecks"])
        self.assertIsNone(result["cities"]["spb"]["last_recheck_at"])
        self.assertEqual(result["cities"]["spb"]["unknown_rechecks"], 4)

    def test_reject_future_or_missing_report(self):
        self.valid["generated_at"] = (self.now + timedelta(seconds=1)).isoformat()
        for malformed in (self.valid, {}, None, []):
            result = summarize(malformed, self.now, self.start, "success")
            self.assertEqual(result["status"], "unknown")

    def test_private_atomic_output_and_no_symlink_input(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "summary.json"
            publish(path, {"test": 1})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            publish(path, {"test": 2})
            self.assertEqual(load_quality(path), {"test": 2})
            target = Path(root) / "link"
            target.symlink_to(path)
            with self.assertRaises(OSError):
                load_quality(target)
            with path.open("wb") as stream:
                stream.truncate(70000)
            with self.assertRaises(ValueError):
                load_quality(path)


if __name__ == "__main__":
    unittest.main()
