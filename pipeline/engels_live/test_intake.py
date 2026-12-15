from contextlib import closing
import csv
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

from pipeline.engels_live.build_index import build
from pipeline.engels_live.exports import export
from pipeline.engels_live.intake import EVIDENCE, ZONE, connect, guard_store, ingest, status
from pipeline.engels_live.registry import PUBLISHER, SOURCES, address_key, load_index

ROOT = Path(__file__).resolve().parents[2]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def dump(path, doc):
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return digest(path)


def xml(path, tag, rows):
    root = ET.Element("ROOT")
    for row in rows:
        ET.SubElement(root, tag, row)
    ET.ElementTree(root).write(path, encoding="utf-8")


class IntakeTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.state = self.root / "engels-intake"
        self.state.mkdir(mode=0o700)
        self.now = datetime.now(timezone.utc)
        self.snapshot = self.now.astimezone(ZONE).date() - timedelta(days=3)
        self.proof = self.root / "proof.json"
        self.index = self.root / "approved-index.json"
        self.policy = self.root / "policy.json"
        self.policy_doc = {"schema": 1, "city": "engels", "source": "yandex", "feed_id": "fixture",
                           "authority": "owner_provided", "approval_reference": "synthetic-only"}
        self.policy_sha = dump(self.policy, self.policy_doc)
        self.counter = 0
        self.make_registry()

    def make_registry(self):
        state = dict(ISACTIVE="1", ISACTUAL="1", STARTDATE="2020-01-01", ENDDATE="2079-01-01")
        subjects = (
            ("100", "г.", "Энгельс"), ("101", "ул.", "Тестовая"), ("102", "р.п.", "Приволжский"),
            ("103", "ул.", "Тестовая"), ("104", "ул.", "Другая"), ("105", "ул.", "Ясная"),
            ("110", "мкр.", "Первый"), ("111", "ул.", "Тестовая"), ("112", "ул.", "Двойная"),
        )
        xml(self.root / "addr_obj.xml", "OBJECT",
            [dict(OBJECTID=oid, TYPENAME=kind, NAME=name, **state) for oid, kind, name in subjects])
        hierarchy = ("1.100", "1.100.101", "1.100.102", "1.100.102.103", "1.100.104", "1.100.105",
                     "1.100.110", "1.100.110.111", "1.100.112", "1.100.101.200", "1.100.102.103.201",
                     "1.100.101.202", "1.100.104.203", "1.100.104.204", "1.100.105.205",
                     "1.100.101.207", "1.100.111.208", "1.100.110.111.209", "1.100.112.210", "1.999.210")
        xml(self.root / "adm_hierarchy.xml", "ITEM",
            [dict(OBJECTID=line.split(".")[-1], PARENTOBJID=line.split(".")[-2], PATH=line, REGIONCODE="64", **state)
             for line in hierarchy])
        houses = [
            ("200", "12", {}, {}), ("201", "21", {}, {}), ("202", "12", {"ADDTYPE1": "11", "ADDNUM1": "2"}, {}),
            ("203", "7", {}, {}), ("204", "7", {}, {}), ("205", "14", {}, {"ENDDATE": self.now.astimezone(ZONE).date().isoformat()}),
            ("207", "19", {}, {"ISACTUAL":"0"}), ("208", "23", {}, {}), ("209", "24", {}, {}),
            ("210", "34", {}, {}),
        ]
        xml(self.root / "houses.xml", "HOUSE", [
            dict(OBJECTID=oid, OBJECTGUID=f"12345678-0000-0000-0000-000000000{oid}", HOUSENUM=num, HOUSETYPE="2",
                 **more, **(state | overr)) for oid, num, more, overr in houses
        ])
        xml(self.root / "house_types.xml", "HOUSETYPE", [dict(ID="2", NAME="Дом", **state)])
        xml(self.root / "addhouse_types.xml", "HOUSETYPE", [
            dict(ID="11", NAME="Корпус", **state), dict(ID="12", NAME="Строение", **state)
        ])
        dump(self.proof, {"snapshot": self.snapshot.isoformat(), "region": "64", "publisher": PUBLISHER,
                          "source_sha256": {name: digest(self.root / name) for name in SOURCES}})
        result = build(self.root, self.proof, self.index)
        self.assertEqual(result["houses"], 4)
        self.index_sha = result["sha256"]

    def row(self, key="123", status="captured", hours=45, **extra):
        data = {"city": "engels", "source": "yandex", "offer_id": key,
                "url": f"https://realty.yandex.ru/offer/{key}/?source=tracking",
                "observed_at": (self.now - timedelta(hours=hours)).isoformat(),
                "status": status, "evidence": EVIDENCE[status]}
        if status in ("captured", "verified"):
            data.update(deal="sale", market="secondary", listing_type="apartment", rights="entire", currency="RUB",
                        address={"street": "Тестовая улица, д. 12", "locality": "г. Энгельс",
                                 "region": "Саратовская область"}, price_rub=4_190_000, area_m2=42, rooms=2, is_studio=False)
        return data | extra

    def bundle(self, rows, **meta):
        self.counter += 1
        path = self.root / f"package-{self.counter}.json"
        sha = dump(path, {"schema": 1, "city": "engels", "source": "yandex", "feed_id": "fixture",
                          "records": rows} | meta)
        return path, sha

    def apply(self, rows, **meta):
        path, sha = self.bundle(rows, **meta)
        return ingest(self.state, path, sha, self.policy, self.policy_sha, self.index, self.index_sha, self.now)

    def cli(self, *args):
        return subprocess.run([sys.executable, "-B", "-m", "pipeline.engels_live", *map(str, args)],
                              cwd=ROOT, capture_output=True, text=True, timeout=10)

    def test_exact_address_and_active_validity(self):
        registry = load_index(self.index, self.index_sha, self.now.astimezone(ZONE).date())
        for street, matches in [("ул. Тестовая, 12", True), ("Тестовая ул., 12, к2", True),
                                ("ул. Тестовая, 24", True), ("ул. Тестовая, 21", False),
                                ("ул. Другая, 7", False), ("ул. Ясная, 14", False),
                                ("ул. Двойная, 34", False), ("ул. Тестовая, 12, с2", False),
                                ("ул. Тестовая, 208", False), ("ул. Тестовая, 23", False),
                                ("пер. Тестовая, 12", False), ("Приволжский, ул. Тестовая, 12", False)]:
            match = registry.lookup(address_key(street, "Энгельс"), self.now.astimezone(ZONE).date())
            self.assertEqual(bool(match), matches, street)
        with self.assertRaisesRegex(ValueError, "stale"):
            load_index(self.index, self.index_sha, self.snapshot + timedelta(days=15))
        with self.assertRaisesRegex(ValueError, "stale"):
            load_index(self.index, self.index_sha, self.snapshot - timedelta(days=1))
        with self.assertRaisesRegex(ValueError, "digest"):
            load_index(self.index, "f" * 64, self.now.astimezone(ZONE).date())

    def test_end_to_end_guards_export_and_dedup(self):
        original = self.row()
        mixed = [original, original, self.row("99", rights="share"),
                 self.row("98", address={"street": "Тестовая ул., 12", "locality": "Саратов"}),
                 self.row("97", url="https://realty.yandex.ru/offer/123/"),
                 self.row("96", address={"street": "Тестовая ул., 12/1", "locality": "Энгельс"}),
                 self.row("95", rooms=0, is_studio=False), self.row("94", price_rub=1),
                 self.row("93", city="saratov"),
                 self.row("92", url="https://realty.yandex.ru@wrong.example/offer/92/"),
                 self.row("91", url="https://realty.yandex.ru/offer/91/another/"),
                 self.row("90", deal="rent"), self.row("89", observed_at="2026-03-05T00:02:00"),
                 self.row("88", currency="USD"), self.row("87", price_rub=True),
                 self.row("86", source="cian")]
        first = self.apply(mixed)
        self.assertEqual(first["counts"]["captured"], 1)
        self.assertEqual(first["counts"]["duplicate_observation"], 1)
        self.assertEqual(first["counts"]["no_exact_gar_house"], 2)
        self.assertEqual(sum(first["counts"].values()), len(mixed))
        self.assertEqual(self.apply(mixed)["status"], "already_ingested")
        second = [self.row(status="verified", hours=24, price_rub=4_090_000),
                  self.row(status="verified", hours=23, price_rub=4_090_000),
                  self.row(status="unknown", hours=22),
                  self.row(status="withdrawn", hours=21, evidence="absent_in_catalog"),
                  self.row(status="verified", hours=20, address={"street": "Тестовая ул., 12, к2", "locality": "Энгельс"}),
                  self.row(status="verified", hours=20, area_m2=52),
                  self.row(status="verified", hours=20, url="https://evil.local/offer/123"),
                  self.row(status="withdrawn", hours=19, address={"street": "ул. Тестовая, 12", "locality": "Саратов"}),
                  self.row(status="withdrawn", hours=18), self.row(status="verified", hours=17, price_rub=4_190_000),
                  self.row(status="verified", hours=17, price_rub=4_590_000), self.row(status="unknown", hours=31),
                  self.row("888", status="withdrawn", hours=14)]
        r = self.apply(second)
        self.assertEqual(r["counts"]["offer_house_or_shape_changed"], 3)
        self.assertEqual(dict(status(self.state)["observation_counts"]), {"captured": 1, "verified": 3, "unknown": 1, "withdrawn": 1})
        out = self.root / "engels-staging"
        report = self.cli("export", "--state", self.state, "--index", self.index, "--index-sha256", self.index_sha, "--out", out)
        self.assertEqual(report.returncode, 0, report.stderr)
        self.assertEqual(json.loads(report.stdout)["price_changes"], 2)
        with (out / "processed/engels/enriched_listings.csv").open() as f:
            record, = csv.DictReader(f)
        self.assertEqual((record["latitude"], record["longitude"], record["last_checked_at"]), ("", "", ""))
        self.assertEqual(record["locality_evidence"], "gar_settlement")
        self.assertEqual(record["city"], "engels")
        self.assertNotIn("tracking", record["url"])
        self.assertNotIn("house_guid", record)
        notes = [json.loads(x) for x in (out / "raw/engels/actuality_state.jsonl").read_text().splitlines()]
        self.assertEqual([x["is_closed"] for x in notes], [False,False,None,True,False])
        self.assertFalse((out / "raw/saratov").exists())

    def test_packages_checks_and_private_paths(self):
        self.assertEqual(self.cli("plan").returncode, 0)
        self.assertFalse(any(self.state.iterdir()))
        with self.assertRaisesRegex(ValueError, "wrong_feed_city"):
            self.apply([self.row()], city="saratov")
        with self.assertRaisesRegex(ValueError, "wrong_feed_city"):
            self.apply([self.row()] * 251)
        path, _ = self.bundle([self.row()])
        with self.assertRaisesRegex(ValueError, "digest"):
            ingest(self.state, path, "7"*64, self.policy, self.policy_sha, self.index, self.index_sha, self.now)
        self.assertFalse(any(self.state.iterdir()))
        args = ["ingest","--state",self.state,"--package",path,"--package-sha256",digest(path),
                "--policy",self.policy,"--policy-sha256",self.policy_sha,"--index",self.index,"--index-sha256",self.index_sha]
        ok = self.cli(*args)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertEqual(json.loads(ok.stdout)["counts"], {"captured": 1})
        duplicate = self.cli(*args)
        self.assertEqual(json.loads(duplicate.stdout)["status"], "already_ingested")
        due = self.root / "engels-due.json"
        self.assertEqual(self.cli("due", "--state", self.state, "--out", due, "--limit", 1).returncode, 0)
        self.assertEqual([row["offer_id"] for row in json.loads(due.read_text())["candidates"]], ["123"])
        unchanged = digest(guard_store(self.state))
        self.assertNotEqual(self.cli("due", "--state", self.state, "--out", due, "--limit", 1).returncode, 0)
        self.assertEqual(digest(guard_store(self.state)), unchanged)
        with closing(connect(guard_store(self.state), read_only=True)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM offers").fetchone()[0], 1)
        changed = self.root / "changed.json"
        changed_sha = dump(changed, self.policy_doc | {"approval_reference": "another-receipt"})
        with self.assertRaisesRegex(ValueError, "different_approved"):
            ingest(self.state, path, digest(path), changed, changed_sha, self.index, self.index_sha, self.now)

    def test_empty_snapshot_does_not_remove_anything(self):
        self.apply([self.row()])
        self.apply([self.row("345")])
        past = status(self.state)
        self.assertEqual((past["offers"], past["observation_counts"]), (2, {"captured": 2}))
        with self.assertRaisesRegex(ValueError, "wrong_feed_city"):
            self.apply([])
        self.assertEqual(status(self.state), past)

    def test_expired_gar_known_same_day_boundary(self):
        local = self.now.astimezone(ZONE)
        when = local.replace(hour=0, minute=0, second=0, microsecond=0)
        captured = self.row(observed_at=(when - timedelta(seconds=1)).isoformat(),
                            address={"street": "Ясная ул., 14", "locality": "Энгельс"})
        verified = self.row(status="verified", observed_at=when.isoformat(),
                            address={"street": "Ясная ул., 14", "locality": "Энгельс"})
        self.assertEqual(self.apply([captured, verified])["counts"], {"captured": 1, "no_exact_gar_house": 1})


    def test_only_tested_source_schema_and_no_saratov_leakage(self):
        for source in ("avito", "cian", "unknown"):
            declined = self.root / f"policy-{source}.json"
            policy_sha = dump(declined, self.policy_doc | {"source": source})
            packages = self.bundle([self.row()], source=source)
            with self.assertRaisesRegex(ValueError, "unsupported_or_unapproved_feed_policy"):
                ingest(self.state, *packages, declined, policy_sha, self.index, self.index_sha, self.now)
        self.assertFalse(any(self.state.iterdir()))
        rows = [
            self.row("913", source="cian", url="https://engels.cian.ru/sale/flat/913/"),
            self.row("914", source="avito", url="https://www.avito.ru/saratov/kvartiry/flat_914"),
            self.row("915", url="https://www.avito.ru/saratov/kvartiry/flat_915"),
            self.row("916", url="https://realty.yandex.ru/saratov/offer/916/"),
            self.row("917", address={"street":"Саратов, Тестовая ул., 12","locality":"Энгельс"}),
            self.row("918", address={"street":"Тестовая ул., 12","locality":"Энгельс","region":"Москва"}),
            self.row("919", city="saratov"),
            self.row("920", address={"street":"Тестовая ул., 12","locality":"р.п. Приволжский"}),
            self.row("921"),
        ]
        result = self.apply(rows)
        self.assertEqual(result["counts"], {"wrong_record_city_or_source":3,"bad_offer_identity":2,
                                            "no_exact_gar_house":3,"captured":1})
        self.assertEqual(status(self.state)["offers"], 1)

    def test_explicit_structured_locality_conflicts_refuse(self):
        valid = dict(street="Тестовая ул., 12", locality="Энгельс")
        rows = [
            self.row("939", address=valid | {"settlement_type": "район"}),
            self.row("940", address=valid | {"municipality": "Саратов"}),
            self.row("941", address=valid | {"localityName": "г. Саратов"}),
            self.row("942", address=valid | {"municipality": ["Энгельс"]}),
            self.row("943", address=valid | {"settlement_type": "городское поселение"}),
            self.row("944", address=valid | {"region":" ", "country":None, "municipality":"", "settlement_type":"г."}),
            self.row("945", address=valid | {"settlement_type":"город", "municipality":"Энгельсский муниципальный район"}),
        ]
        self.assertEqual(self.apply(rows)["counts"], {"no_exact_gar_house":5,"captured":2})
        conflict = self.row("944", status="withdrawn", hours=21, address=valid | {"municipality":"Саратов"})
        self.assertEqual(self.apply([conflict])["counts"], {"offer_house_or_shape_changed":1})

    def test_marker_atomic_hashes_and_private_due(self):
        self.apply([self.row()])
        forbidden = self.root / "raw"
        forbidden.mkdir(mode=0o700)
        wrong = forbidden / "engels-due.json"
        self.assertNotEqual(self.cli("due", "--state", self.state, "--out", wrong).returncode, 0)
        self.assertFalse(wrong.exists())
        wrong = self.root / "unrelated.json"
        self.assertNotEqual(self.cli("due", "--state", self.state, "--out", wrong).returncode, 0)
        self.assertFalse(wrong.exists())
        nonprivate = self.root / "shared"
        nonprivate.mkdir(mode=0o700)
        nonprivate.chmod(0o755)
        wrong = nonprivate / "engels-due.json"
        self.assertNotEqual(self.cli("due", "--state", self.state, "--out", wrong).returncode, 0)
        self.assertFalse(wrong.exists())
        attempt = self.root / "failed-stage"
        attempt.mkdir(mode=0o700)
        target = attempt / "engels-staging"
        with patch("pipeline.engels_live.exports.os.link", side_effect=OSError("synthetic interruption")):
            with self.assertRaises(OSError):
                export(self.state, target, self.index, self.index_sha, self.now)
        self.assertFalse((target / "READY.json").exists())
        good = self.root / "engels-staging"
        export(self.state, good, self.index, self.index_sha, self.now)
        marker = json.loads((good / "READY.json").read_text())
        self.assertEqual(marker["status"], "staged_private")
        self.assertEqual(len(marker["members"]), 3)
        for member in marker["members"]:
            path = good / member["path"]
            self.assertEqual((member["bytes"],member["sha256"]),(path.stat().st_size,digest(path)))

    def test_index_output_private_and_outside_all_production_subtrees(self):
        for name in ("raw", "processed", "monitoring"):
            mixed = self.root / name / "standalone"
            mixed.mkdir(mode=0o700, parents=True)
            target = mixed / "new-registry-index.json"
            with self.assertRaisesRegex(ValueError, "dedicated_private"):
                build(self.root, self.proof, target)
            self.assertFalse(target.exists())
        public = self.root / "owner-but-shared"
        public.mkdir(mode=0o700)
        public.chmod(0o755)
        target = public / "new-registry-index.json"
        result = subprocess.run(
            [sys.executable, "-B", "-m", "pipeline.engels_live.build_index", "--source-root", str(self.root),
             "--proof", str(self.proof), "--out", str(target)], cwd=ROOT, capture_output=True, text=True,
        )
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("dedicated_private", result.stderr)
        self.assertFalse(target.exists())
        private = self.root / "approved-registry-directory"
        private.mkdir(mode=0o700)
        target = private / "operator-index-v20261210.json"
        rebuilt = build(self.root, self.proof, target)
        self.assertEqual(rebuilt["sha256"], self.index_sha)
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(FileExistsError):
            build(self.root, self.proof, target)
        self.assertEqual(digest(target), self.index_sha)
