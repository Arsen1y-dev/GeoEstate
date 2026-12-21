"""Aggregate diagnostics must not confuse activity with new or authorized data."""
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

from .diagnostics import report


class DiagnosticsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.now = datetime(2026, 12, 21, 19, tzinfo=timezone.utc)
        self.home = self.root / "raw/engels"
        self.batch = self.root / "raw/batches/a/engels"
        self.journal = self.root / "monitoring/runs.jsonl"
        (self.root / "engels-feed/inbox").mkdir(parents=True)
        for directory in (self.home, self.batch, self.journal.parent):
            directory.mkdir(parents=True)
        self.save(self.home / "details.jsonl", [{"source": "yandex", "offer_id": "111"}])
        self.save(self.batch / "details.jsonl", [self.card("222"), self.card("222"), self.card("111")])
        self.save(self.batch / "details_out_of_region.jsonl", [{"source": "yandex", "offer_id": "333"}])
        self.save(self.home / "actuality_state.jsonl", [
            {"source": "yandex", "offer_id": "222", "last_checked_at": self.stamp(-20), "is_closed": False},
            # A prior timestamp is not evidence that the new card was rechecked.
            {"source": "yandex", "offer_id": "222", "last_checked_at": self.stamp(-100), "is_closed": False}])
        (self.home / "yandex_monitoring_links.txt").write_text(
            "".join(f"https://realty.yandex.ru/offer/{oid}/\n" for oid in ("111", "222", "333")))
        self.save(self.journal, [self.event("1", -30, 2), self.event("2", -5, 0)])

    def stamp(self, minutes):
        return (self.now + timedelta(minutes=minutes)).isoformat()

    def save(self, path, rows):
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))

    def card(self, oid):
        return {"source": "yandex", "offer_id": oid, "city": "engels",
                "parsed_at": self.stamp(-40), "address": "private text"}

    def event(self, run, end, pending):
        c = dict(city="engels", source="yandex", pending_before=pending,
                 status="completed" if pending else "empty_queue")
        if pending:
            c.update(success=2, out_of_region=0, closed_skipped=0, errors=0)
            c["link_discovery"] = dict(status="ok", attempted_at=self.stamp(end - 4),
                                        found=4, new=2, duplicates=2, rejected=8, deferred=0)
        return dict(run=run, started_at=self.stamp(end - 5), finished_at=self.stamp(end),
                    collection=[c], actuality=[dict(city="engels", source="yandex", checked=4,
                                                       confirmed_active=3, confirmed_removed=1, unknown=0)],
                    engels=dict(city="engels", source="approved_file", network=False,
                                 status="awaiting_approved_feed", pending_before=0))

    def hashes(self):
        return {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in self.root.rglob("*") if p.is_file()}

    def test_native_operations_distinct_from_unique_ids_and_feed(self):
        before = self.hashes()
        doc = report(self.root, now=self.now)
        self.assertTrue(doc["complete_read"])
        self.assertEqual(doc["summary"]["native_collection_operations"]["accepted"], 2)
        self.assertEqual(doc["summary"]["native_recheck_operations"]["checked"], 8)
        self.assertEqual(doc["inventory"]["saved_batch_observations"], 3)
        self.assertEqual(doc["inventory"]["saved_batch_unique_new_over_archive"], 1)
        self.assertEqual(doc["inventory"]["saved_new_ids_with_later_native_state"], 1)
        self.assertEqual(doc["inventory"]["native_queue_out_of_region_ids"], 1)
        self.assertEqual(doc["native_empty_queue_reason"], "all_queued_ids_saved_or_rejected")
        self.assertEqual(doc["approved_file_configuration"], "not_configured")
        self.assertFalse(doc["source_use_verified"])
        self.assertEqual(doc["summary"]["approved_file_statuses"], {"awaiting_approved_feed": 2})
        self.assertNotIn("private text", json.dumps(doc))
        self.assertEqual(self.hashes(), before)

    def test_partial_or_duplicate_does_not_claim_complete_or_reason(self):
        with self.journal.open("a") as f:
            f.write(json.dumps(self.event("2", -5, 0)) + "\n{")
        doc = report(self.root, now=self.now)
        self.assertFalse(doc["complete_read"])
        self.assertEqual(doc["summary"]["cycles_observed"], 2)
        self.assertEqual(doc["native_empty_queue_reason"], "unknown")

    def test_missing_and_stale_are_not_empty_market(self):
        (self.home / "yandex_monitoring_links.txt").unlink()
        doc = report(self.root, now=self.now + timedelta(hours=2))
        self.assertTrue(doc["summary"]["last_queue"]["stale"])
        self.assertFalse(doc["inventory"]["queue_input_present"])
        self.assertEqual(doc["native_empty_queue_reason"], "unknown")
        self.assertFalse(doc["market_coverage_verified"])

    def test_bad_counter_not_sum_and_mark_unmeasured(self):
        event = self.event("3", -1, 0)
        event["actuality"][0]["unknown"] = 2
        event["collection"][0]["link_discovery"] = dict(status="ok", found=4, new=1, duplicates=1, rejected=3, deferred=0)
        with self.journal.open("a") as f:
            f.write(json.dumps(event) + "\n")
        doc = report(self.root, now=self.now)
        self.assertEqual(doc["summary"]["native_recheck_operations"]["checked"], 8)
        self.assertEqual(doc["summary"]["native_recheck_unmeasured"], 1)
        self.assertEqual(doc["summary"]["native_discovery_unmeasured"], 1)

    def test_config_present_is_not_permission(self):
        for name in ("pins.json", "policy.json", "approved-index.json"):
            (self.root / "engels-feed" / name).write_text("{}")
        doc = report(self.root, now=self.now)
        self.assertEqual(doc["approved_file_configuration"], "configured_not_validated")
        self.assertFalse(doc["source_use_verified"])
