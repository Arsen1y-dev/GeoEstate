"""Exercise the real local operator command using only synthetic offers and old-city sentinels."""
from datetime import timedelta
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from . import test_intake
from .cycle import handoff


class HandoffTest(unittest.TestCase):
    def setUp(self):
        f = self.fixture = test_intake.IntakeTest()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.data = f.root / "legacy-data"
        self.legacy = {
            "raw/saratov/yandex_links.txt": "https://realty.yandex.ru/offer/9567/\n",
            "raw/saratov/details.jsonl": '{"city":"saratov","address":"Энгельс, мусорный архив","offer_id":"9567"}\n',
            "raw/batches/original/engels/details.jsonl": '{"city":"engels","offer_id":"9568","observation_scope":"historical_only"}\n',
            "monitoring/actuality-progress.json": '{"saratov":{"offset":576,"source":"yandex"}}\n',
            "monitoring/runs.jsonl": '{"city":"saratov","success":11}\n',
            "processed/saratov/enriched_listings.csv": "city,offer_id,price\nsaratov,1700,1400000\n",
        }
        for name, value in self.legacy.items():
            path = self.data / name
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.write_text(value, encoding="utf-8")
        self.addCleanup(self.preserved)

    def preserved(self):
        expected = {k: v.encode() for k, v in self.legacy.items()}
        actual = {str(p.relative_to(self.data)): p.read_bytes() for p in self.data.rglob("*") if p.is_file()}
        self.assertEqual(actual, expected)

    def output(self, parent):
        stage = self.fixture.root / parent
        stage.mkdir(mode=0o700)
        return stage / "engels-cycle"

    def command(self, package, sha, target):
        f = self.fixture
        return f.cli("handoff", "--state", f.state, "--package", package, "--package-sha256", sha,
                     "--policy", f.policy, "--policy-sha256", f.policy_sha,
                     "--index", f.index, "--index-sha256", f.index_sha, "--out", target)

    def test_one_complete_engels_cycle_keeps_archive_and_legacy_out(self):
        f = self.fixture
        old = f.row("9567", observation_scope="historical_only")
        foreign = f.row("9568", city="saratov")
        verified = f.row("934", status="verified", hours=5, price_rub=4_020_000, observation_scope="live")
        package, sha = f.bundle([old, foreign, f.row("934"), verified])
        target = self.output("checked")
        result = self.command(package, sha, target)
        self.assertEqual(result.returncode, 0, result.stderr)
        res = json.loads(result.stdout)
        self.assertEqual(res["input"]["counts"], {"captured":1, "verified":1,
                         "wrong_record_city_or_source":1, "historical_or_unsupported_observation_scope":1})
        self.assertEqual(res["stage"]["catalog_offers"], 1)
        self.assertEqual(res["stage"]["recheck_events"], 1)
        self.assertEqual(res["stage"]["price_changes"], 1)
        self.assertFalse(res["network"] or res["deployed"] or res["stage"]["map_pins"])
        self.assertEqual(res, json.loads((target / "CYCLE.json").read_text()))
        stage = target / "engels-staging"
        stored = (stage / "processed/engels/enriched_listings.csv").read_text()
        self.assertTrue("934" in stored and "9567" not in stored and "9568" not in stored)
        self.assertEqual(json.loads(self.command(package, sha, target).stdout)["status"], "already_staged")
        (stage / "raw/engels/price_history.jsonl").write_text("tampered\n")
        retry = self.command(package, sha, target)
        self.assertNotEqual(retry.returncode, 0, retry.stdout)
        self.assertIn("existing_stage_member_mismatch", retry.stderr)

    def test_failed_export_resumes_once_without_moving_original_queue(self):
        f = self.fixture
        package, sha = f.bundle([f.row("933")])
        target = self.output("retry")
        call = (f.state, package, sha, f.policy, f.policy_sha, f.index, f.index_sha, target, f.now)
        with patch("pipeline.engels_live.cycle.export", side_effect=OSError("synthetic failure after commit")):
            with self.assertRaises(OSError):
                handoff(*call)
        self.assertFalse(target.exists())
        replay = handoff(*call)
        self.assertEqual(replay["input"]["status"], "already_ingested")
        self.assertEqual(replay["stage"]["catalog_offers"], 1)

    def test_no_eligible_input_has_no_stage(self):
        f = self.fixture
        package, sha = f.bundle([f.row("932", observation_scope="historical_only")])
        target = self.output("filtered")
        result = self.command(package, sha, target)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"], "no_eligible_observations")
        self.assertFalse(target.exists())
