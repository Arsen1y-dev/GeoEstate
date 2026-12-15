import csv
from datetime import timedelta
import json
import unittest

from . import test_intake
from .intake import status
from . import test_cycle
from .yandex_pilot import CATALOG, FIELDS, OUT_NAME, _url


class YandexPilotTest(unittest.TestCase):
    def setUp(self):
        # Reuse the legacy-city byte-for-byte proof, not its tests.
        self.handoff = test_cycle.HandoffTest()
        self.handoff.setUp()
        self.addCleanup(self.handoff.doCleanups)
        self.f = self.handoff.fixture

    def catalog(self, paths, **extra):
        return {"phase": "catalog", "requested_url": CATALOG, "url": CATALOG, "http_status": 200,
                "paths": paths, "observed_at": (self.f.now - timedelta(minutes=2)).isoformat(), **extra}

    def card(self, key, **extra):
        row = self.f.row(key)
        return {**{field: row[field] for field in FIELDS}, "offer_id": key, **extra}

    def view(self, key, phase="detail", **extra):
        return {"phase": phase, "offer_id": key, "requested_url": _url(key), "url": _url(key),
                "http_status": 200, "observed_at": (self.f.now - timedelta(minutes=1)).isoformat(),
                "card": self.card(key), **extra}

    def prepare(self, views, name="incoming", **meta):
        f = self.f
        src = f.root / (name + ".json")
        sha = test_intake.dump(src, {"schema": 1, "city": "engels", "source": "yandex", "views": views, **meta})
        drop = f.root / name
        drop.mkdir(mode=0o700)
        output = drop / OUT_NAME
        result = f.cli("yandex-prepare", "--snapshot", src, "--snapshot-sha256", sha,
                       "--policy", f.policy, "--policy-sha256", f.policy_sha,
                       "--index", f.index, "--index-sha256", f.index_sha, "--state", f.state, "--out", output)
        return result, output

    def checked(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_native_cycle_source_keys_and_confirmed_fields_only(self):
        f = self.f
        # Closed and unknown are already due from separate original observations.
        seeded = f.apply([f.row("910"), f.row("911"), f.row("912")])
        self.assertEqual(seeded["counts"], {"captured": 3})
        # 9567 is also in Saratov's queue/old card. Fresh Engels evidence must
        # bind independently to this ID, never copy any legacy address or price.
        views = [
            self.catalog(["/offer/9567/", "/offer/9567", "/offer/995", "/offer/996", "/offer/997",
                          "/offer/910", "https://wrong.test/offer/2/", "/offer/001"]),
            self.view("9567"),
            self.view("995", card=self.card("995", address={"locality": "Саратов", "street": "ул. Тестовая, 12"})),
            self.view("996", card=self.card("996", address={"locality": "Энгельс", "street": "ул. Тестовая, 21"})),
            self.view("997", card=self.card("997", rights="share")),
            self.view("910", "recheck", card=self.card("910", price_rub=4_070_000)),
            self.view("911", "recheck", card=None, offer_status_text="Объявление снято с публикации.", http_status=410),
            self.view("912", "recheck", card=None),
        ]
        pre, output = self.prepare(views)
        report = self.checked(pre)
        self.assertEqual(report["catalog_candidates"], 4)
        self.assertEqual(report["eligible"], 4)
        self.assertEqual(report["view_counts"], {"captured": 1, "verified": 1, "withdrawn": 1, "unknown": 1,
                                                "no_exact_gar_house": 2, "unsupported_property_scope": 1})
        self.assertFalse(report["network"])
        self.assertEqual(status(f.state)["offers"], 3, "view preparation must not write database")
        self.assertEqual(test_intake.digest(output), report["package_sha256"])
        target = self.handoff.output("result")
        handoff = self.checked(self.handoff.command(output, report["package_sha256"], target))
        self.assertEqual(handoff["stage"]["catalog_offers"], 4)
        self.assertEqual(handoff["stage"]["price_changes"], 1)
        staged = target / "engels-staging"
        with (staged / "processed/engels/enriched_listings.csv").open() as f:
            catalog = {row["offer_id"]: row for row in csv.DictReader(f)}
        self.assertEqual(set(catalog), {"9567", "910", "911", "912"})
        self.assertEqual(catalog["9567"]["city"], "engels")
        self.assertEqual(catalog["9567"]["address"], "Энгельс, ул. тестовая, 12")
        self.assertEqual(catalog["9567"]["latitude"], "")
        events = [json.loads(line) for line in (staged / "raw/engels/actuality_state.jsonl").read_text().splitlines()]
        by_id = {row["offer_id"]: row for row in events}
        self.assertEqual((by_id["910"]["is_closed"], by_id["910"]["price"]), (False, 4070000))
        self.assertIs(by_id["911"]["is_closed"], True)
        self.assertIsNone(by_id["912"]["is_closed"])
        self.assertNotIn("9568", catalog)

    def test_block_at_catalog_or_card_publishes_nothing(self):
        for i, response in enumerate((
            [self.catalog(["/offer/910/"], url="https://yandex.ru/showcaptcha")],
            [self.catalog(["/offer/910/"], http_status=429)],
            [self.catalog(["/offer/910/", "/offer/912/", "/offer/9126/"]), self.view("910"),
             self.view("912", http_status=403), self.view("9126")],
            [self.catalog(["/offer/910/"]), self.view("910", preview="Доступ ограничен")],
        )):
            with self.subTest(i=i):
                res, output = self.prepare(response, f"blocked-{i}")
                self.assertEqual(res.returncode, 3)
                self.assertEqual(json.loads(res.stdout)["status"], "source_blocked_no_package")
                self.assertFalse(output.exists())
        self.assertEqual(list(self.f.state.iterdir()), [])

    def test_wrong_catalog_offer_and_ordinary_failure_are_not_closure(self):
        f = self.f
        f.apply([f.row("910"), f.row("911"), f.row("912"), f.row("913")])
        for label, target in (
            ("foreign", CATALOG.replace("/engels/", "/saratov/")),
            ("broad", CATALOG.replace("vtorichniy-rynok/", "")),
            ("unproven_query", CATALOG + "?sort=DATE_DESC"),
        ):
            with self.subTest(catalog=label):
                bad_catalog, output = self.prepare([self.catalog([], url=target)], label)
                self.assertEqual(self.checked(bad_catalog)["status"], "unconfirmed_catalog_no_package")
                self.assertFalse(output.exists())
        res, output = self.prepare([self.catalog([]),
                                    self.view("910", "recheck", url=CATALOG, card=None),
                                    self.view("911", "recheck", card=None, http_status=404),
                                    self.view("912", "recheck", url=_url("911"), card=None,
                                              offer_status_text="Объявление снято"),
                                    self.view("913", "recheck", offer_status_text="Объявление снято")])
        report = self.checked(res)
        self.assertEqual(report["status"], "no_eligible_observations")
        self.assertFalse(output.exists())
        self.assertEqual(report["view_counts"]["conflicting_offer_evidence"], 1)
        self.assertEqual(status(f.state)["observation_counts"], {"captured": 4})

    def test_wrong_freshness_and_unqueued_or_duplicate_ids_refused(self):
        for i, views in enumerate((
            [self.catalog([], observed_at=(self.f.now - timedelta(days=1)).isoformat())],
            [self.catalog(["/offer/910"]), self.view("911")],
            [self.catalog(["/offer/910"]), self.view("910"), self.view("910")],
            [self.catalog(["/offer/910"]), self.view("910", "recheck")],
            [self.catalog([f"/offer/{key}" for key in range(1, 8)]), self.view("7")],
        )):
            with self.subTest(i=i):
                response, output = self.prepare(views, f"bad-{i}")
                self.assertEqual(response.returncode, 2, response.stdout)
                self.assertFalse(output.exists())
        self.assertEqual(list(self.f.state.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
