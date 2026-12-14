"""Offline checks for continuous, single-source monitoring (no browser or network)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, PropertyMock, patch

from parser.actuality_checker import _normalize_offer_record
from parser.actuality_cycle import run_actuality_cycle
from parser.browser_actuality import check_offer_page
from parser.collection_cycle import DISCOVERY_FILE, _prepare_city
from parser.monitoring_index import yandex_candidates

DATE = "2026-01-02T00:00:00+00:00"
NOW = "2026-02-01T12:00:00+00:00"


def offer(oid, **overrides):
    return {
        "offer_id": str(oid), "source": "yandex", "city": "moscow",
        "url": f"https://realty.yandex.ru/offer/{oid}/",
        "price": 7_000_000 + int(oid), "area_total": 55,
        "is_closed": False, "parsed_at": DATE, **overrides,
    }


def write(path: Path, *rows: dict, mode="w") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open(mode, encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")


def update(oid, price=8000000, **overrides):
    return {
        "offer_id": str(oid), "source": "yandex", "last_checked_at": NOW,
        "price": price, "is_closed": False, **overrides,
    }


class TestIndex(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.city = self.root / "moscow"
        self.details = self.city / "details.jsonl"
        self.state = self.city / "actuality_state.jsonl"

    def test_exact_parity_with_full_scan_including_resume_and_retries(self):
        # The all-source fallback on this Yandex-only fixture is the full-scan oracle.
        def replay(root, source):
            city = root / "moscow"
            write(city / "details.jsonl", offer(1), offer(2), offer(1, price=9500000),
                  offer(3), offer(4), offer(5, is_closed=True))
            archive = root / "batches" / "old" / "moscow"
            write(archive / "details.jsonl", offer(1), offer(6), offer(6, price=9900000))
            write(city / "actuality_state.jsonl", update(1, price=9700000),
                  update(1, last_checked_at=DATE), update(6, last_checked_at=DATE),
                  update(6, price=3000000, last_checked_at="2025-01-01T01:00:00+00:00"))
            calls = []
            reports = []

            def fetch(row):
                calls.append(row)
                if len(calls) == 1:
                    return {"status": "unknown"}
                if len(calls) == 2:
                    return {"status": "closed"}
                if len(calls) == 3:
                    return {"status": "unknown", "http_status": 429}
                return {"status": "active", "price": row["price"] + 20}

            with patch("parser.actuality_cycle.utc_now_iso", return_value=NOW):
                for i in range(4):
                    if i == 2:
                        write(root / "batches" / "z" / "moscow" / "details.jsonl", offer(7))
                    report = run_actuality_cycle(
                        raw_root=root, cities=["moscow"], batch_size=4, fetcher=fetch,
                        only_source=source, retry_unknown=True, include_closed=False,
                    )
                    report.pop("progress_file")
                    reports.append(report)
            self.assertEqual([x["offer_id"] for x in calls[:5]], ["1", "2", "3", "1", "3"])
            self.assertEqual(calls[0]["price"], 9700000)
            self.assertTrue(reports[0]["sources"][0]["stopped_on_block"])
            self.assertEqual(reports[1]["sources"][0]["retry_resolved"], 1)
            self.assertNotIn("5", [x["offer_id"] for x in calls])
            return (calls, reports, (city / "actuality_state.jsonl").read_bytes(),
                    (city / "price_history.jsonl").read_bytes(),
                    (root / "actuality_cycle_state.json").read_bytes())

        self.assertEqual(replay(self.root / "idx", "yandex"), replay(self.root / "full", None))

    def test_no_checkpoint_advance_after_operator_stop_or_block(self):
        write(self.details, offer(1), offer(2), offer(3))
        seen = []

        def check(row):
            seen.append(row["offer_id"])
            return {"status": "active", "price": row["price"]}

        def cycle(**kwargs):
            return run_actuality_cycle(raw_root=self.root, cities=["moscow"],
                                       batch_size=3, only_source="yandex", **kwargs)

        cycle(fetcher=check, should_stop=lambda: bool(seen))
        self.assertEqual(seen, ["1"])
        cycle(fetcher=lambda row: {"captcha": True, "status": "unknown"})
        seen.clear()
        cycle(fetcher=check, should_stop=lambda: bool(seen))
        self.assertEqual(seen, ["2"])

    def test_csv_fallback_and_mixed_source(self):
        self.city.mkdir()
        (self.city / "details.csv").write_text(
            "source,offer_id,url,parsed_at,price\n"
            f"yandex,9,{offer(9)['url']},{DATE},8000000\n", encoding="utf-8"
        )
        self.details.touch()
        seen = []
        def check(row):
            seen.append(row["offer_id"])
            return {"status": "unknown"}
        for n in range(2):
            run_actuality_cycle(raw_root=self.root, cities=["moscow"], only_source="yandex",
                                fetcher=check, dry_run=True)
            if n == 0:
                write(self.details, offer(1), offer(2, source="cian"))
        self.assertEqual(seen, ["9", "1"])

    def test_no_cached_clock_for_legacy_rows(self):
        write(self.details, offer(1, parsed_at=None))
        with patch("parser.monitoring_index.utc_now_iso", side_effect=[DATE, NOW]):
            for stamp in (DATE, NOW):
                rows, _ = yandex_candidates(self.root, "moscow")
                self.assertEqual(rows["moscow:yandex:1"]["last_checked_at"], stamp)

    def test_only_selected_cards_are_normalized(self):
        write(self.details, *(offer(i) for i in range(1, 200)))
        with patch("parser.monitoring_index._normalize_offer_record",
                   wraps=_normalize_offer_record) as normalize:
            for _ in range(2):
                run_actuality_cycle(raw_root=self.root, cities=["moscow"], batch_size=3,
                                    only_source="yandex", fetcher=lambda row: {"status": "unknown"})
            self.assertEqual(normalize.call_count, 6)

    def test_repair_truncate_and_partial_tail(self):
        write(self.details, offer(1), offer(2))
        write(self.state, update(1, 8100000))
        def prices():
            rows, refs = yandex_candidates(self.root, "moscow")
            return [refs[k].read("moscow", k.split(":")[-1], rows[k])["price"] for k in sorted(rows)]
        self.assertEqual(prices(), [8100000, 7000002])
        write(self.state, update(1, 8200000), update(2, 8300000))
        self.assertEqual(prices(), [8200000, 8300000])
        self.state.write_text(json.dumps(update(2, 8400000))[:-1], encoding="utf-8")
        self.assertEqual(prices(), [7000001, 7000002])
        with self.state.open("a", encoding="utf-8") as f:
            f.write("}\n")
        self.assertEqual(prices(), [7000001, 8400000])
        self.state.unlink()
        self.assertEqual(prices(), [7000001, 7000002])

    def test_batch_appears_after_state_and_disappears(self):
        write(self.details, offer(1))
        write(self.state, update(2, is_closed=True))
        self.assertEqual(len(yandex_candidates(self.root, "moscow")[0]), 1)
        batch = self.root / "batches" / "new" / "moscow" / "details.jsonl"
        write(batch, offer(2))
        self.assertTrue(yandex_candidates(self.root, "moscow")[0]["moscow:yandex:2"]["is_closed"])
        batch.unlink()
        self.assertEqual(len(yandex_candidates(self.root, "moscow")[0]), 1)

    def test_atomic_replacement_never_reuses_old_offset(self):
        write(self.details, offer(1))
        rows, refs = yandex_candidates(self.root, "moscow")
        replacement = self.details.with_suffix(".tmp")
        write(replacement, offer(2))
        replacement.replace(self.details)
        with self.assertRaises(RuntimeError):
            refs["moscow:yandex:1"].read("moscow", "1", rows["moscow:yandex:1"])
        self.assertEqual(list(yandex_candidates(self.root, "moscow")[0]), ["moscow:yandex:2"])

    def test_queue_order_dedup_skips_and_refresh(self):
        write(self.details, offer(1))
        write(self.city / "details_closed_skipped.jsonl", offer(2))
        write(self.city / "details_out_of_region.jsonl", offer(3))
        queue = self.city / "yandex_links.txt"
        queue.write_text("\n".join(offer(i)["url"] for i in range(1, 8)) +
                         "\nhttp://realty.yandex.ru/offer/8/\nhttps://invalid.test/offer/9/\n",
                         encoding="utf-8")
        discovery = self.city / DISCOVERY_FILE
        discovery.write_text(offer(5)["url"] + "?first=1\n" + offer(5)["url"], encoding="utf-8")
        out = self.root / "queue"
        self.assertEqual(_prepare_city(self.root, out, "moscow", 2), 4)
        self.assertEqual((out / queue.name).read_text().splitlines(),
                         [offer(5)["url"] + "?first=1", offer(4)["url"]])
        write(self.root / "batches" / "a" / "moscow" / "details.jsonl", offer(5))
        discovery.write_text(offer(7)["url"] + "\n", encoding="utf-8")
        self.assertEqual(_prepare_city(self.root, out, "moscow", 2), 3)
        self.assertEqual((out / queue.name).read_text().splitlines(), [offer(7)["url"], offer(4)["url"]])


class TestBrowserPrice(unittest.TestCase):
    def test_structured_price_without_copying_page(self):
        driver = Mock(current_url=offer(1)["url"], title="Flat")
        type(driver).page_source = PropertyMock(side_effect=AssertionError("full page not needed"))
        driver.execute_script.return_value = {
            "status": 200, "preview": "", "jsonLd": ["broken", '{"offers":{"price":7500000}}']
        }
        self.assertEqual(check_offer_page(driver, offer(1), delay=0)["price"], 7500000)
        driver.get.assert_called_once_with(offer(1)["url"])
        self.assertEqual(driver.execute_script.call_count, 1)
        driver.execute_script.return_value["status"] = 429
        self.assertTrue(check_offer_page(driver, offer(1), delay=0)["captcha"])
        driver.execute_script.return_value["status"] = 200
        driver.current_url = offer(2)["url"]
        self.assertEqual(check_offer_page(driver, offer(1), delay=0)["status"], "unknown")

    def test_malformed_structure_falls_back_to_html(self):
        driver = Mock(current_url=offer(1)["url"], title="Flat",
                      page_source='<meta itemprop="price" content="7500000">')
        driver.execute_script.return_value = {"status": 200, "preview": "", "jsonLd": ["invalid"]}
        self.assertEqual(check_offer_page(driver, offer(1), delay=0)["price"], 7500000)


if __name__ == "__main__":
    unittest.main()
