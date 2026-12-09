from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from parser.actuality_cycle import run_actuality_cycle


class TestActualityCycle(unittest.TestCase):
    def _fixture(self, root: Path) -> None:
        city_dir = root / "moscow"
        city_dir.mkdir(parents=True)
        records = [
            {
                "offer_id": "1",
                "url": "https://realty.yandex.ru/offer/1/",
                "source": "yandex",
                "city": "moscow",
                "price": 10_000_000,
                "area_total": 50,
                "is_closed": True,
                "parsed_at": "2026-01-01T00:00:00+00:00",
            },
            {
                "offer_id": "2",
                "url": "https://realty.yandex.ru/offer/2/",
                "source": "yandex",
                "city": "moscow",
                "price": 12_000_000,
                "area_total": 60,
                "is_closed": False,
                "parsed_at": "2026-01-02T00:00:00+00:00",
            },
            {
                "offer_id": "3",
                "url": "https://realty.yandex.ru/offer/3/",
                "source": "yandex",
                "city": "moscow",
                "price": 8_000_000,
                "area_total": 40,
                "is_closed": False,
                "parsed_at": "2026-01-03T00:00:00+00:00",
            },
        ]
        (city_dir / "details.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in records), encoding="utf-8"
        )

    def test_includes_closed_and_resumes_after_block(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._fixture(root)
            seen: list[str] = []

            def blocked_fetcher(rec):
                seen.append(rec["offer_id"])
                if rec["offer_id"] == "1":
                    return {"status": "active", "price": 10_500_000}
                return {"status": "unknown", "captcha": True, "message": "test block"}

            first = run_actuality_cycle(
                cities=["moscow"], batch_size=3, raw_root=root, fetcher=blocked_fetcher
            )
            self.assertEqual(seen, ["1", "2"])
            self.assertEqual(len(first["confirmed_active"]), 1)
            self.assertTrue(first["sources"][0]["stopped_on_block"])
            self.assertEqual(first["sources"][0]["block_reason"], "captcha")
            self.assertEqual(len(first["price_changes"]), 1)

            seen.clear()
            second = run_actuality_cycle(
                cities=["moscow"],
                batch_size=1,
                raw_root=root,
                fetcher=lambda rec: (
                    seen.append(rec["offer_id"])
                    or {"status": "active", "price": 12_000_000}
                ),
            )
            self.assertEqual(seen, ["2"])
            self.assertEqual(len(second["confirmed_active"]), 1)

    def test_operator_stop_saves_checkpoint(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._fixture(root)
            seen = []

            def fetch(record):
                seen.append(record["offer_id"])
                return {"status": "active", "price": record["price"]}

            report = run_actuality_cycle(
                cities=["moscow"],
                batch_size=3,
                raw_root=root,
                fetcher=fetch,
                should_stop=lambda: bool(seen),
            )
            self.assertEqual(seen, ["1"])
            self.assertEqual(report["sources"][0]["status"], "stopped")
            state = json.loads((root / "actuality_cycle_state.json").read_text())
            self.assertEqual(state["next_keys"]["moscow:yandex"], "moscow:yandex:2")

    def test_active_queue_excludes_saved_and_newly_closed_cards(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._fixture(root)
            batch = root / "batches" / "yandex_example" / "moscow"
            batch.mkdir(parents=True)
            row = json.loads((root / "moscow" / "details.jsonl").read_text().splitlines()[-1])
            row.update(offer_id="4", url="https://realty.yandex.ru/offer/4/")
            (batch / "details.jsonl").write_text(json.dumps(row) + "\n")
            seen = []

            def fetch(record):
                oid = record["offer_id"]
                seen.append(oid)
                return {"status": "unknown" if oid == "3" else "closed"}

            for expected in (["2", "3", "4"], ["3"]):
                seen.clear()
                run_actuality_cycle(
                    cities=["moscow"], raw_root=root, fetcher=fetch,
                    include_closed=False,
                )
                self.assertEqual(seen, expected)

    def test_stale_log_cannot_reopen_newer_batch_card(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._fixture(root)
            city_dir = root / "moscow"
            batch = root / "batches" / "yandex_example" / "moscow"
            batch.mkdir(parents=True)
            row = json.loads((city_dir / "details.jsonl").read_text().splitlines()[0])
            row.update(
                offer_id="4", url="https://realty.yandex.ru/offer/4/",
                last_checked_at="2026-12-08T02:00:00+00:00",
            )
            (batch / "details.jsonl").write_text(json.dumps(row) + "\n")
            stale = dict(row, is_closed=False, last_checked_at="2026-12-07T10:00:00+00:00")
            (city_dir / "actuality_state.jsonl").write_text(json.dumps(stale) + "\n")
            seen = []
            run_actuality_cycle(
                cities=["moscow"], raw_root=root, include_closed=False, dry_run=True,
                fetcher=lambda rec: seen.append(rec["offer_id"]) or {"status": "unknown"},
            )
            self.assertEqual(seen, ["2", "3"])

    def test_unknown_is_retried_with_cooldown_without_moving_regular_cursor(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._fixture(root)
            state_path = root / "actuality_cycle_state.json"
            seen = []

            def cycle(resolve=False):
                seen.clear()

                def fetch(rec):
                    seen.append(rec["offer_id"])
                    if rec["offer_id"] == "2" and not resolve:
                        return {"status": "unknown"}
                    return {"status": "active", "price": rec["price"]}

                return run_actuality_cycle(
                    cities=["moscow"], raw_root=root, include_closed=False,
                    retry_unknown=True, batch_size=1, fetcher=fetch,
                )["sources"][0]

            self.assertEqual(cycle()["retry_pending"], 1)
            self.assertEqual(seen, ["2"])
            self.assertEqual(cycle()["retry_checked"], 1)
            self.assertEqual(seen, ["2"])
            self.assertEqual(cycle()["retry_checked"], 0)
            self.assertEqual(seen, ["3"])
            state = json.loads(state_path.read_text())
            state["unknown_retries"]["moscow:yandex"]["moscow:yandex:2"]["due_at"] = (
                "2000-01-01T00:00:00+00:00"
            )
            state_path.write_text(json.dumps(state))
            self.assertEqual(cycle(resolve=True)["retry_resolved"], 1)
            self.assertEqual(seen, ["2"])
            self.assertEqual(cycle()["retry_pending"], 0)
            self.assertEqual(seen, ["3"])

    def test_removed_report_marks_previously_closed(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._fixture(root)
            report = run_actuality_cycle(
                cities=["moscow"],
                batch_size=1,
                raw_root=root,
                fetcher=lambda rec: {"status": "closed"},
            )
            self.assertTrue(report["confirmed_removed"][0]["previously_closed"])

    def test_batch_only_card_included_and_block_skips_later_city(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._fixture(root)
            spb = root / "spb"
            spb.mkdir()
            row = {
                "offer_id": "20",
                "url": "https://realty.yandex.ru/offer/20/",
                "source": "yandex",
                "city": "spb",
                "price": 9_000_000,
                "area_total": 45,
                "is_closed": False,
            }
            (spb / "details.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
            batch_dir = root / "batches" / "yandex_20261202" / "moscow"
            batch_dir.mkdir(parents=True)
            row["offer_id"] = "9"
            row["url"] = "https://realty.yandex.ru/offer/9/"
            row["city"] = "moscow"
            (batch_dir / "details.jsonl").write_text(
                json.dumps(row) + "\n", encoding="utf-8"
            )

            seen: list[tuple[str, str]] = []

            def blocked(rec):
                seen.append((rec["city"], rec["offer_id"]))
                return {"status": "unknown", "captcha": True}

            report = run_actuality_cycle(
                cities=["moscow", "spb"], batch_size=1, raw_root=root, fetcher=blocked
            )
            self.assertEqual(seen, [("moscow", "1")])
            moscow_source = next(
                x for x in report["sources"] if x.get("city") == "moscow"
            )
            spb_source = next(x for x in report["sources"] if x.get("city") == "spb")
            self.assertEqual(moscow_source["available"], 4)
            self.assertTrue(spb_source["skipped"])
            self.assertEqual(spb_source["skip_reason"], "blocked_earlier_city")

    def test_skip_source_preserves_cursor(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._fixture(root)
            report = run_actuality_cycle(
                cities=["moscow"],
                raw_root=root,
                skip_sources=["Yandex"],
                fetcher=lambda rec: self.fail("skipped source must not fetch"),
            )
            self.assertTrue(report["sources"][0]["skipped"])
            self.assertEqual(report["sources"][0]["checked"], 0)
            state = json.loads((root / "actuality_cycle_state.json").read_text())
            self.assertEqual(state["next_keys"], {})

    def test_batch_fetch_preserves_cursor_on_rate_limit(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._fixture(root)
            seen = []

            def fetch_batch(records):
                for record in records:
                    seen.append(record["offer_id"])
                    if record["offer_id"] == "2":
                        yield {"status": "unknown", "http_status": 429}
                    else:
                        yield {"status": "active", "price": record["price"]}

            report = run_actuality_cycle(
                cities=["moscow"], raw_root=root, fetch_batch=fetch_batch,
            )
            self.assertEqual(seen, ["1", "2"])
            self.assertTrue(report["sources"][0]["stopped_on_block"])
            cursor = json.loads((root / "actuality_cycle_state.json").read_text())
            self.assertEqual(cursor["next_keys"]["moscow:yandex"], "moscow:yandex:2")

    def test_only_source_checks_yandex_and_preserves_other_cursor(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._fixture(root)
            details = root / "moscow" / "details.jsonl"
            avito = json.loads(details.read_text().splitlines()[0])
            avito.update(source="avito", url="https://www.avito.ru/moskva/kvartiry/1")
            with details.open("a", encoding="utf-8") as file:
                file.write(json.dumps(avito) + "\n")
            state_path = root / "actuality_cycle_state.json"
            state_path.write_text(json.dumps({"next_keys": {"moscow:avito": "saved"}}))
            seen = []

            def fetch(record):
                seen.append(record["source"])
                return {"status": "active", "price": record["price"]}

            report = run_actuality_cycle(
                cities=["moscow"],
                batch_size=2,
                city_batch_sizes={"moscow": 1},
                raw_root=root,
                only_source="yandex",
                fetcher=fetch,
            )
            self.assertEqual(seen, ["yandex"])
            self.assertEqual([row["source"] for row in report["sources"]], ["yandex"])
            state = json.loads(state_path.read_text())
            self.assertEqual(state["next_keys"]["moscow:avito"], "saved")


if __name__ == "__main__":
    unittest.main()
