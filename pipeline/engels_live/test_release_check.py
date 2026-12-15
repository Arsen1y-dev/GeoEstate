from datetime import timedelta
import json
import unittest

from . import test_cycle, test_intake
from .cycle import handoff
from .yandex_pilot import CATALOG, FIELDS, OUT_NAME, _url, prepare


class ReleaseCheckTest(unittest.TestCase):
    def setUp(self):
        scratch = self.scratch = test_cycle.HandoffTest()
        scratch.setUp()
        self.addCleanup(scratch.doCleanups)
        self.f = scratch.fixture
        self.first_at = self.f.now - timedelta(hours=29)
        self.visits = 0

    def make_view_cycle(self, subject, now, *, phase="detail"):
        f = self.f
        self.visits += 1
        root = f.root / f"capture{self.visits}"
        root.mkdir(mode=0o700)
        public = root / "observed-views.json"
        public_digest = test_intake.dump(public, {"schema": 1, "city": "engels", "source": "yandex", "views": [
            {"phase": "catalog", "requested_url": CATALOG, "url": CATALOG, "http_status": 200,
             "paths": [f"/offer/{subject}/"] if phase == "detail" else [],
             "observed_at": (now - timedelta(minutes=2)).isoformat()},
            {"phase": phase, "offer_id": subject, "requested_url": _url(subject), "url": _url(subject), "http_status": 200,
             "observed_at": (now - timedelta(minutes=1)).isoformat(),
             "card": {"offer_id": subject, **{field: f.row(subject)[field] for field in FIELDS}}}
        ]})
        package = root / OUT_NAME
        report = prepare(public, public_digest, f.state, f.policy, f.policy_sha, f.index, f.index_sha, package, now)
        self.assertEqual(report["eligible"], 1)
        cycle = root / "engels-cycle"
        handoff(f.state, package, report["package_sha256"], f.policy, f.policy_sha, f.index, f.index_sha, cycle, now)
        return (cycle, test_intake.digest(cycle / "CYCLE.json"), package)

    def verify(self, first, last):
        return self.f.cli("release-check", "--capture-cycle", first[0], "--capture-cycle-sha256", first[1],
                          "--capture-package", first[2], "--recheck-cycle", last[0],
                          "--recheck-cycle-sha256", last[1], "--recheck-package", last[2])

    def test_one_offer_discovered_captured_and_later_due_checked(self):
        first = self.make_view_cycle("9567", self.first_at)
        last = self.make_view_cycle("9567", self.f.now, phase="recheck")
        files_before = {p: test_intake.digest(p) for p in self.f.root.rglob("*") if p.is_file()}
        proof = self.verify(first, last)
        self.assertEqual(proof.returncode, 0, proof.stderr)
        doc = json.loads(proof.stdout)
        self.assertEqual((doc["status"], doc["same_offer_confirmed"]), ("paired_stage_verified", 1))
        self.assertFalse(any(doc[key] for key in ("writes", "network", "deployed", "live_source_verified")))
        self.assertEqual({p: test_intake.digest(p) for p in self.f.root.rglob("*") if p.is_file()}, files_before)
        (last[0] / "engels-staging/raw/engels/price_history.jsonl").write_text("changed")
        self.assertIn("existing_stage_member_mismatch", self.verify(first, last).stderr)

    def test_unrelated_offer_recheck_is_not_a_completed_cycle(self):
        first = self.make_view_cycle("9567", self.first_at)
        self.make_view_cycle("9569", self.first_at + timedelta(minutes=1))
        last = self.make_view_cycle("9569", self.f.now, phase="recheck")
        proof = self.verify(first, last)
        self.assertEqual(proof.returncode, 3, proof.stderr)
        self.assertEqual(json.loads(proof.stdout)["status"], "no_confirmed_same_offer")

    def test_recheck_package_is_pinned_independently_to_stage(self):
        first = self.make_view_cycle("9567", self.first_at)
        last = self.make_view_cycle("9567", self.f.now, phase="recheck")
        proof = self.verify(first, (last[0], last[1], first[2]))
        self.assertEqual(proof.returncode, 2)
        self.assertIn("size_or_digest_mismatch", proof.stderr)
