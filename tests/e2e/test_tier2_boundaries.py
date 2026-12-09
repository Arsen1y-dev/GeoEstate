"""Tier 2: Boundary, Corner-Case & Error-Handling E2E Tests (60 tests across G1–G10)."""

from __future__ import annotations

import json
import math
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.e2e.helpers import (
    AIRFLOW_DOCKERFILE,
    DAG_FILE,
    DOCKER_COMPOSE_FILE,
    PROJECT_ROOT,
    TARGET_CITIES,
    WEB_DIR,
    load_dag_module_with_optional_stubs,
    make_apartment_payload,
    make_synthetic_jsonl,
    make_synthetic_poi_dir,
    open_api_client,
)


# =====================================================================
# G1: Parser Schema & Lifecycle Boundaries
# =====================================================================
class TestTier2G1ParserBoundaries(unittest.TestCase):
    def test_01_same_day_offer_has_zero_days_on_market(self):
        from parser.schema import RealEstateOffer

        ts = "2026-10-10T12:00:00+00:00"
        offer = RealEstateOffer(
            offer_id="b1",
            url="https://realty.yandex.ru/offer/b1/",
            city="moscow",
            first_seen_at=ts,
            last_checked_at=ts,
            days_on_market=0,
        )
        self.assertEqual(offer.days_on_market, 0)
        self.assertIsNone(offer.closed_at)

    def test_02_closed_offer_freezes_days_on_market_at_closed_at(self):
        from datetime import datetime
        from parser.schema import RealEstateOffer

        offer = RealEstateOffer(
            offer_id="b2",
            url="https://realty.yandex.ru/offer/b2/",
            city="moscow",
            is_closed=True,
            first_seen_at="2026-10-01T00:00:00+00:00",
            closed_at="2026-10-20T00:00:00+00:00",
            last_checked_at="2026-11-15T00:00:00+00:00",
            days_on_market=19,
        )
        d0 = datetime.fromisoformat(offer.first_seen_at)
        dc = datetime.fromisoformat(offer.closed_at)
        self.assertEqual((dc - d0).days, offer.days_on_market)

    def test_03_price_old_zero_or_none_does_not_cause_zero_division(self):
        from parser.schema import RealEstateOffer

        o_none = RealEstateOffer(offer_id="b3", url="https://realty.yandex.ru/offer/b3/", city="spb", price=5_000_000.0, price_old=None)
        o_zero = RealEstateOffer(offer_id="b4", url="https://realty.yandex.ru/offer/b4/", city="spb", price=5_000_000.0, price_old=0.0)
        self.assertIsNone(o_none.price_change_pct)
        self.assertIsNone(o_zero.price_change_pct)

    def test_04_audit_inspector_handles_empty_list(self):
        from parser.audit_inspector import AuditInspector

        rep = AuditInspector.inspect([])
        self.assertEqual(rep.total_offers, 0)

    def test_05_schema_flat_dict_handles_special_chars_and_quotes(self):
        from parser.schema import RealEstateOffer

        offer = RealEstateOffer(
            offer_id="b5",
            url="https://realty.yandex.ru/offer/b5/",
            city="saratov",
            address='г. Саратов, ул. "Советская", д. 1/2\nкв. №5',
            description='Уютная квартира; <панорамные окна>, "евроремонт", \\n спецсимволы & % $',
        )
        flat = offer.to_flat_dict()
        self.assertIn("Советская", flat["address"])
        self.assertIn("панорамные", flat["description"])

    def test_06_chrome_driver_handles_missing_custom_binary_gracefully_on_import(self):
        import importlib
        import importlib.util
        import os

        if importlib.util.find_spec("selenium") is not None:
            import parser.chrome_driver as cd

            prev_bin = os.environ.get("CHROME_BIN")
            prev_drv = os.environ.get("CHROMEDRIVER_PATH")
            os.environ["CHROME_BIN"] = "/nonexistent/chromium"
            os.environ["CHROMEDRIVER_PATH"] = "/nonexistent/chromedriver"
            try:
                importlib.reload(cd)
                self.assertTrue(callable(getattr(cd, "create_driver", None)))
            finally:
                if prev_bin is None:
                    os.environ.pop("CHROME_BIN", None)
                else:
                    os.environ["CHROME_BIN"] = prev_bin
                if prev_drv is None:
                    os.environ.pop("CHROMEDRIVER_PATH", None)
                else:
                    os.environ["CHROMEDRIVER_PATH"] = prev_drv
        else:
            venv_py = PROJECT_ROOT / ".venv" / "bin" / "python"
            if not venv_py.exists():
                self.skipTest("selenium not installed in current interpreter and .venv not found")
            env = dict(os.environ, CHROME_BIN="/nonexistent/chromium", CHROMEDRIVER_PATH="/nonexistent/chromedriver")
            proc = subprocess.run(
                [str(venv_py), "-c", "import importlib, parser.chrome_driver as cd; importlib.reload(cd); assert callable(cd.create_driver)"],
                cwd=str(PROJECT_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, f"chrome_driver import failed in .venv: {proc.stderr}")


# =====================================================================
# G2: Actuality Checker Boundaries
# =====================================================================
class TestTier2G2ActualityCheckerBoundaries(unittest.TestCase):
    def test_07_reconcile_links_guards_against_empty_links_wipeout(self):
        from parser.actuality_checker import reconcile_links_actuality

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            details_path = make_synthetic_jsonl(tmp_path / "details.jsonl", city="moscow", n_active=5, n_closed=0)
            empty_links = tmp_path / "yandex_links.txt"
            empty_links.write_text("", encoding="utf-8")
            res = reconcile_links_actuality(
                city="moscow",
                source="yandex",
                dry_run=False,
                raw_dir=tmp_path,
            )
            self.assertEqual(res["status"], "no_links")
            self.assertEqual(res["missing_candidate_count"], 0)
            self.assertIsNone(res["actuality_state_file"])
            self.assertFalse((tmp_path / "actuality_reconcile.jsonl").exists())
            records = [json.loads(l) for l in details_path.read_text(encoding="utf-8").splitlines() if l.strip()]
            # Empty crawl must NOT mass-close all 5 active records silently
            active_after = sum(1 for r in records if not r.get("is_closed"))
            self.assertEqual(active_after, 5, f"Empty links file should guard against false mass-closure; got summary={res}")

    def test_08_reconcile_links_dry_run_does_not_mutate_file(self):
        from parser.actuality_checker import reconcile_links_actuality

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            details_path = make_synthetic_jsonl(tmp_path / "details.jsonl", city="spb", n_active=4, n_closed=0)
            before = details_path.read_text(encoding="utf-8")
            links_path = tmp_path / "yandex_links.txt"
            links_path.write_text("https://realty.yandex.ru/offer/100000/\n", encoding="utf-8")
            res = reconcile_links_actuality(
                city="spb",
                source="yandex",
                dry_run=True,
                raw_dir=tmp_path,
            )
            after = details_path.read_text(encoding="utf-8")
            self.assertEqual(before, after, "dry_run=True must not mutate details.jsonl")
            self.assertIsNone(res["actuality_state_file"])
            self.assertFalse((tmp_path / "actuality_reconcile.jsonl").exists())

    def test_09_reconcile_links_is_idempotent_for_already_closed_offers(self):
        from parser.actuality_checker import reconcile_links_actuality

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            details_path = make_synthetic_jsonl(tmp_path / "details.jsonl", city="moscow", n_active=2, n_closed=2)
            orig_closed_ts = [
                json.loads(l)["closed_at"]
                for l in details_path.read_text(encoding="utf-8").splitlines()
                if json.loads(l).get("is_closed")
            ]
            links_path = tmp_path / "yandex_links.txt"
            links_path.write_text(
                "https://realty.yandex.ru/offer/100000/\nhttps://realty.yandex.ru/offer/100001/\n",
                encoding="utf-8",
            )
            res = reconcile_links_actuality(
                city="moscow",
                source="yandex",
                dry_run=False,
                raw_dir=tmp_path,
            )
            self.assertEqual(res["already_closed_offers"], 2)
            self.assertEqual(res["active_known_offers"], 2)
            self.assertEqual(res["missing_candidate_count"], 0)
            new_closed_ts = [
                json.loads(l)["closed_at"]
                for l in details_path.read_text(encoding="utf-8").splitlines()
                if json.loads(l).get("is_closed")
            ]
            self.assertEqual(orig_closed_ts, new_closed_ts)

    def test_10_check_single_offer_unknown_id_returns_unknown_gracefully(self):
        from unittest.mock import patch
        from parser.actuality_checker import check_single_offer_actuality

        class _CaptchaResp:
            status_code = 200
            url = "https://realty.yandex.ru/showcaptcha"
            text = "Подтвердите, что запросы отправляли вы"

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            make_synthetic_jsonl(tmp_path / "details.jsonl", city="moscow", n_active=1, n_closed=0)
            with patch("parser.actuality_checker.requests.get", return_value=_CaptchaResp()):
                res = check_single_offer_actuality(
                    offer_id="does_not_exist_999",
                    city="moscow",
                    url="",
                    source="yandex",
                    headless=True,
                    raw_dir=tmp_path,
                    use_selenium=False,
                )
            self.assertEqual(res["offer_id"], "does_not_exist_999")
            self.assertEqual(res["status"], "unknown")

    def test_11_priority_batch_with_zero_batch_size_handles_gracefully(self):
        from parser.actuality_checker import run_priority_actuality_batch

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            make_synthetic_jsonl(tmp_path / "details.jsonl", city="saratov", n_active=2, n_closed=0)
            res = run_priority_actuality_batch(
                city="saratov",
                batch_size=0,
                headless=True,
                skip_if_locked=True,
                raw_dir=tmp_path,
            )
            self.assertIsInstance(res, dict)
            self.assertEqual(res.get("selected_count", 0), 0)
            self.assertEqual(res.get("checked_count", 0), 0)

    def test_12_priority_batch_skips_when_collector_lock_present(self):
        import fcntl
        from parser.actuality_checker import run_priority_actuality_batch

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            make_synthetic_jsonl(tmp_path / "details.jsonl", city="moscow", n_active=2, n_closed=0)
            lock_file = tmp_path / ".collector.lock"
            with open(lock_file, "w", encoding="utf-8") as lf:
                fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                try:
                    res = run_priority_actuality_batch(
                        city="moscow",
                        batch_size=5,
                        headless=True,
                        skip_if_locked=True,
                        raw_dir=tmp_path,
                    )
                finally:
                    fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
            self.assertIsInstance(res, dict)
            self.assertEqual(res.get("status"), "skipped_locked")
            self.assertEqual(res.get("checked_count", 0), 0)


# =====================================================================
# G3: OSM & Enricher Boundaries
# =====================================================================
class TestTier2G3OsmAndEnricherBoundaries(unittest.TestCase):
    def test_13_enricher_handles_saratov_without_metro(self):
        from pipeline.feature_engineering.enricher import enrich_dataset

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            jsonl_path = make_synthetic_jsonl(tmp_path / "saratov.jsonl", city="saratov", n_active=4, n_closed=2)
            df = enrich_dataset(input_path=str(jsonl_path), city="saratov", output_dir=str(tmp_path / "out"))
            self.assertEqual(len(df), 6)
            self.assertTrue(df["urban_quality_index"].notna().all())

    def test_14_enricher_handles_missing_nan_coordinates(self):
        from pipeline.feature_engineering.enricher import enrich_dataset

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            jsonl_path = make_synthetic_jsonl(tmp_path / "nan_coords.jsonl", city="moscow", n_active=2, n_closed=0)
            rows = [json.loads(l) for l in jsonl_path.read_text(encoding="utf-8").splitlines() if l.strip()]
            rows[0]["latitude"] = None
            rows[0]["longitude"] = None
            jsonl_path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
            df = enrich_dataset(input_path=str(jsonl_path), city="moscow", output_dir=str(tmp_path / "out"))
            self.assertGreaterEqual(len(df), 1)

    def test_15_enricher_handles_zero_area_without_zero_division(self):
        from pipeline.feature_engineering.enricher import enrich_dataset

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            jsonl_path = make_synthetic_jsonl(tmp_path / "zero_area.jsonl", city="moscow", n_active=2, n_closed=0)
            rows = [json.loads(l) for l in jsonl_path.read_text(encoding="utf-8").splitlines() if l.strip()]
            rows[0]["area_total"] = 0.0
            rows[0]["price_per_m2"] = None
            jsonl_path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
            df = enrich_dataset(input_path=str(jsonl_path), city="moscow", output_dir=str(tmp_path / "out"))
            self.assertGreaterEqual(len(df), 1)

    def test_16_resolve_default_input_path_rejects_unknown_city(self):
        from pipeline.feature_engineering.enricher import resolve_default_input_path

        with self.assertRaises((FileNotFoundError, ValueError)):
            resolve_default_input_path("atlantis", "auto")

    def test_17_enricher_handles_legacy_russian_csv_columns(self):
        import pandas as pd
        from pipeline.feature_engineering.enricher import enrich_dataset

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            csv_path = tmp_path / "legacy_ru.csv"
            pd.DataFrame(
                [
                    {
                        "ID": "ru_1",
                        "Адрес": "Москва, Арбат 1",
                        "Цена": 18_000_000.0,
                        "Количество комнат": 2,
                        "Общая площадь": 55.0,
                        "Широта": 55.752,
                        "Долгота": 37.599,
                        "Описание": "Панорамные окна, тихий двор",
                    }
                ]
            ).to_csv(csv_path, index=False)
            df = enrich_dataset(input_path=str(csv_path), city="moscow", output_dir=str(tmp_path / "out"))
            self.assertEqual(len(df), 1)
            self.assertIn("h3_res8", df.columns)

    def test_18_nlp_extractor_handles_empty_none_and_adversarial_text(self):
        import pandas as pd
        from pipeline.feature_engineering.nlp_extractor import NLPExtractor

        ext = NLPExtractor()
        df = pd.DataFrame(
            [
                {"description": None},
                {"description": ""},
                {"description": "<script>alert(1)</script> \x00 ' OR 1=1 -- панорамные окна"},
            ]
        )
        out = ext.extract_rule_features(df["description"])
        self.assertEqual(len(out), 3)
        self.assertEqual(int(out.loc[0, "nlp_view_panoramic"]), 0)
        self.assertEqual(int(out.loc[1, "nlp_view_panoramic"]), 0)
        self.assertEqual(int(out.loc[2, "nlp_view_panoramic"]), 1)


# =====================================================================
# G4: H3 Liquidity & Slices Boundaries
# =====================================================================
class TestTier2G4H3LiquidityBoundaries(unittest.TestCase):
    def test_19_h3_liquidity_zero_percent_when_all_active(self):
        import pandas as pd
        from pipeline.feature_engineering.spatial_metrics import SpatialMetricsEngine

        engine = SpatialMetricsEngine({})
        df = pd.DataFrame(
            [
                {"latitude": 55.75, "longitude": 37.61, "price_per_m2": 300000.0, "urban_quality_index": 0.7, "is_closed": 0, "days_on_market": 5},
                {"latitude": 55.75, "longitude": 37.61, "price_per_m2": 310000.0, "urban_quality_index": 0.7, "is_closed": 0, "days_on_market": 7},
            ]
        )
        df = engine.assign_h3_indices(df, lat_col="latitude", lon_col="longitude")
        agg = engine.aggregate_h3_statistics(df, h3_col="h3_res8", slice_type="all")
        liq_col = "liquidity_pct" if "liquidity_pct" in agg.columns else "closed_share_pct"
        self.assertEqual(float(agg.loc[0, liq_col]), 0.0)
        self.assertEqual(int(agg.loc[0, "closed_count"]), 0)

    def test_20_h3_liquidity_hundred_percent_when_all_closed_and_active_slice_empty(self):
        import pandas as pd
        from pipeline.feature_engineering.spatial_metrics import SpatialMetricsEngine

        engine = SpatialMetricsEngine({})
        df = pd.DataFrame(
            [
                {"latitude": 55.75, "longitude": 37.61, "price_per_m2": 300000.0, "urban_quality_index": 0.7, "is_closed": 1, "days_on_market": 11},
                {"latitude": 55.75, "longitude": 37.61, "price_per_m2": 310000.0, "urban_quality_index": 0.7, "is_closed": 1, "days_on_market": 19},
            ]
        )
        df = engine.assign_h3_indices(df, lat_col="latitude", lon_col="longitude")
        agg_all = engine.aggregate_h3_statistics(df, h3_col="h3_res8", slice_type="all")
        agg_active = engine.aggregate_h3_statistics(df, h3_col="h3_res8", slice_type="active")
        liq_col = "liquidity_pct" if "liquidity_pct" in agg_all.columns else "closed_share_pct"
        self.assertEqual(float(agg_all.loc[0, liq_col]), 100.0)
        self.assertEqual(len(agg_active), 0)

    def test_21_h3_aggregate_empty_dataframe_returns_empty(self):
        import pandas as pd
        from pipeline.feature_engineering.spatial_metrics import SpatialMetricsEngine

        engine = SpatialMetricsEngine({})
        empty = pd.DataFrame(columns=["h3_res8", "price_per_m2", "urban_quality_index", "is_closed", "days_on_market"])
        agg = engine.aggregate_h3_statistics(empty, h3_col="h3_res8")
        self.assertTrue(agg.empty)

    def test_22_h3_aggregate_invalid_slice_raises_value_error(self):
        import pandas as pd
        from pipeline.feature_engineering.spatial_metrics import SpatialMetricsEngine

        engine = SpatialMetricsEngine({})
        df = pd.DataFrame(
            [{"h3_res8": "8811aa7ad9fffff", "price_per_m2": 300000.0, "urban_quality_index": 0.7, "is_closed": 0, "days_on_market": 5}]
        )
        with self.assertRaises(ValueError):
            engine.aggregate_h3_statistics(df, h3_col="h3_res8", slice_type="invalid_slice")

    def test_23_spatial_metrics_empty_poi_dict_does_not_crash(self):
        import pandas as pd
        from pipeline.feature_engineering.spatial_metrics import SpatialMetricsEngine

        engine = SpatialMetricsEngine({})
        df = pd.DataFrame([{"latitude": 51.53, "longitude": 46.03}])
        df = engine.assign_h3_indices(df, lat_col="latitude", lon_col="longitude")
        df = engine.compute_poi_distances_and_counts(df, lat_col="latitude", lon_col="longitude")
        df = engine.compute_urban_quality_index(df)
        self.assertIn("urban_quality_index", df.columns)

    def test_24_h3_aggregate_extreme_min_listings_returns_empty(self):
        import pandas as pd
        from pipeline.feature_engineering.spatial_metrics import SpatialMetricsEngine

        engine = SpatialMetricsEngine({})
        df = pd.DataFrame(
            [{"h3_res8": "8811aa7ad9fffff", "price_per_m2": 300000.0, "urban_quality_index": 0.7, "is_closed": 0, "days_on_market": 5}]
        )
        agg = engine.aggregate_h3_statistics(df, h3_col="h3_res8", resolution=8, slice_type="all")
        self.assertEqual(len(agg), 1)
        self.assertEqual(len(agg[agg["listings_count"] >= 999_999]), 0)
        agg_closed = engine.aggregate_h3_statistics(df, h3_col="h3_res8", resolution=8, slice_type="closed")
        self.assertTrue(agg_closed.empty)


# =====================================================================
# G5: ClickHouse Storage & Loader Boundaries
# =====================================================================
class TestTier2G5ClickHouseBoundaries(unittest.TestCase):
    def test_25_loader_handles_legacy_russian_csv_in_dry_run(self):
        import pandas as pd
        from storage.clickhouse import loader

        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "ru.csv"
            raw_row = {
                "ID": "legacy_1",
                "Адрес": "Москва, Тверская 2",
                "Ссылка": "https://realty.yandex.ru/offer/2/",
                "Цена": 12_000_000.0,
                "Количество комнат": 1,
                "Общая площадь": 40.0,
                "Широта": 55.76,
                "Долгота": 37.61,
                "Цена за м²": 300_000.0,
                "h3_res8": "8811aa7ad9fffff",
                "h3_res9": "8911aa7ad97ffff",
                "urban_quality_index": 0.8,
            }
            pd.DataFrame([raw_row]).to_csv(csv_path, index=False)
            norm = loader.normalize_enriched_row(raw_row, default_city="Москва")
            self.assertEqual(norm["offer_id"], "legacy_1")
            self.assertEqual(norm["city"], "moscow")
            self.assertEqual(norm["price"], 12_000_000.0)
            n_list, n_hist = loader.load_enriched_listings(
                csv_path=csv_path,
                host="127.0.0.1",
                port=8123,
                database="real_estate",
                city="moscow",
                dry_run=True,
            )
            self.assertEqual(n_list, 1)
            self.assertEqual(n_hist, 1)

    def test_26_loader_handles_nullable_price_old_and_closed_at(self):
        import pandas as pd
        from storage.clickhouse import loader

        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "nullable.csv"
            row = {
                "offer_id": "n1",
                "city": "spb",
                "source": "yandex",
                "price": 8_000_000.0,
                "price_old": None,
                "price_change_pct": None,
                "price_per_m2": 200_000.0,
                "area_total": 40.0,
                "latitude": 59.93,
                "longitude": 30.33,
                "h3_res8": "881106a801fffff",
                "h3_res9": "891106a8013ffff",
                "is_closed": 0,
                "first_seen_at": "2026-10-01T00:00:00Z",
                "last_checked_at": "2026-10-01T00:00:00Z",
                "closed_at": None,
                "days_on_market": 0,
            }
            pd.DataFrame([row]).to_csv(csv_path, index=False)
            norm = loader.normalize_enriched_row(row, default_city="spb")
            self.assertIsNone(norm["price_old"])
            self.assertIsNone(norm["price_change_pct"])
            self.assertIsNone(norm["closed_at"])
            n_list, n_hist = loader.load_enriched_listings(
                csv_path=csv_path,
                host="127.0.0.1",
                port=8123,
                database="real_estate",
                city="spb",
                dry_run=True,
            )
            self.assertEqual(n_list, 1)
            self.assertEqual(n_hist, 1)

    def test_27_loader_prepares_price_history_rows_when_price_changes(self):
        from storage.clickhouse import loader

        src = (PROJECT_ROOT / "storage" / "clickhouse" / "loader.py").read_text(encoding="utf-8")
        self.assertIn("price_history", src)
        self.assertTrue(callable(getattr(loader, "load_price_history_jsonl", None)))
        with tempfile.TemporaryDirectory() as tmp:
            ph_path = Path(tmp) / "price_history.jsonl"
            events = [
                {"offer_id": "10", "city": "moscow", "source": "yandex", "price": 12_000_000.0, "is_closed": 0, "checked_at": "2026-10-01T10:00:00Z"},
                {"offer_id": "10", "city": "moscow", "source": "yandex", "price": 12_000_000.0, "is_closed": 0, "checked_at": "2026-10-01T10:00:00Z"},
                {"offer_id": "10", "city": "moscow", "source": "yandex", "price": 11_400_000.0, "is_closed": 0, "checked_at": "2026-10-05T10:00:00Z"},
            ]
            ph_path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
            cnt = loader.load_price_history_jsonl([ph_path], host="127.0.0.1", port=8123, database="real_estate", city="moscow", dry_run=True)
            self.assertEqual(cnt, 2)

    def test_28_loader_handles_empty_csv_without_crash_in_dry_run(self):
        import pandas as pd
        from storage.clickhouse import loader

        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "empty.csv"
            pd.DataFrame(columns=["offer_id", "city", "price", "latitude", "longitude"]).to_csv(csv_path, index=False)
            n_list, n_hist = loader.load_enriched_listings(
                csv_path=csv_path,
                host="127.0.0.1",
                port=8123,
                database="real_estate",
                city="moscow",
                dry_run=True,
            )
            self.assertEqual((n_list, n_hist), (0, 0))

    def test_29_clickhouse_sql_files_have_balanced_parentheses(self):
        for fname in ("init_db.sql", "schema.sql", "queries.sql"):
            sql = (PROJECT_ROOT / "storage" / "clickhouse" / fname).read_text(encoding="utf-8")
            self.assertEqual(sql.count("("), sql.count(")"), f"Unbalanced parens in {fname}")

    def test_30_loader_rejects_unknown_city_or_missing_input(self):
        from storage.clickhouse import loader

        n_list, n_hist = loader.load_enriched_listings(
            csv_path=Path("/nonexistent/path.csv"),
            host="127.0.0.1",
            port=8123,
            database="real_estate",
            city="moscow",
            dry_run=True,
        )
        self.assertEqual((n_list, n_hist), (0, 0))

        proc = subprocess.run(
            [sys.executable, str(PROJECT_ROOT / "storage" / "clickhouse" / "loader.py"), "--host", "127.0.0.1", "--port", "19999", "--city", "unknown_city_xyz"],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertNotEqual(proc.returncode, 0)


# =====================================================================
# G6: Multi-City ML Training Boundaries
# =====================================================================
class TestTier2G6MLTrainingBoundaries(unittest.TestCase):
    def test_31_trainer_filters_extreme_price_outliers_without_dropping_valid_regional_range(self):
        trainer_src = (PROJECT_ROOT / "ml_service" / "trainer.py").read_text(encoding="utf-8")
        # Must handle regional ranges (Saratov apartments can be < 3M RUB, Moscow > 5M RUB)
        self.assertIn("saratov", trainer_src)
        self.assertIn("price_per_m2", trainer_src)

    def test_32_trainer_handles_saratov_zero_metro_feature_consistently(self):
        models_dir = PROJECT_ROOT / "ml_service" / "models"
        meta_path = models_dir / "evaluation_metrics_saratov.json"
        if not meta_path.exists():
            self.fail("evaluation_metrics_saratov.json missing")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        self.assertGreater(meta.get("n_train_samples", 0), 50)
        all_feats = meta.get("features", {}).get("all_features", [])
        self.assertNotIn("dist_metro_m", all_feats)

    def test_33_spatial_cv_strategy_uses_spatial_groups(self):
        trainer_src = (PROJECT_ROOT / "ml_service" / "trainer.py").read_text(encoding="utf-8")
        self.assertTrue("GroupKFold" in trainer_src or "Spatial" in trainer_src)
        self.assertIn("h3_res8", trainer_src)

    def test_34_anomalies_csv_handles_negative_and_positive_residuals(self):
        import pandas as pd

        models_dir = PROJECT_ROOT / "ml_service" / "models"
        for city in TARGET_CITIES:
            p = models_dir / f"undervalued_anomalies_{city}.csv"
            if p.exists():
                df = pd.read_csv(p)
                if not df.empty and "undervalued_pct" in df.columns:
                    self.assertTrue((df["undervalued_pct"] > 0).all())

    def test_35_trainer_cli_rejects_invalid_city(self):
        trainer_src = (PROJECT_ROOT / "ml_service" / "trainer.py").read_text(encoding="utf-8")
        self.assertIn("argparse", trainer_src)
        self.assertIn("--city", trainer_src)
        proc = subprocess.run(
            [sys.executable, str(PROJECT_ROOT / "ml_service" / "trainer.py"), "--city", "invalid_city_xyz"],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=90,
        )
        self.assertNotEqual(proc.returncode, 0)

    def test_36_all_city_metadata_metrics_are_finite_and_bounded(self):
        models_dir = PROJECT_ROOT / "ml_service" / "models"
        for city in TARGET_CITIES:
            p = models_dir / f"evaluation_metrics_{city}.json"
            self.assertTrue(p.exists(), f"Missing {p}")
            meta = json.loads(p.read_text(encoding="utf-8"))
            metrics = meta.get("metrics", {})
            self.assertGreater(len(metrics), 0)
            for name, m in metrics.items():
                if isinstance(m, dict) and "MAPE_mean_pct" in m:
                    self.assertTrue(0.0 < m["MAPE_mean_pct"] < 100.0, f"{city}/{name} invalid MAPE: {m}")
                    self.assertTrue(math.isfinite(m["MAE_mean"]) and m["MAE_mean"] > 0)
                    self.assertTrue(math.isfinite(m["R2_mean"]) and m["R2_mean"] <= 1.0, f"{city}/{name} invalid R2: {m}")
                    if name in ("CatBoost_Spatial_H3_OSM", "LightGBM_Spatial_H3_OSM", "CatBoost_Tabular", "RandomForest_Tabular"):
                        self.assertGreaterEqual(m["R2_mean"], 0.3, f"{city}/{name} R2 too low: {m}")


# =====================================================================
# G7: FastAPI Boundaries & Error Handling
# =====================================================================
class TestTier2G7FastAPIBoundaries(unittest.TestCase):
    def test_37_predict_rejects_unknown_city_with_4xx(self):
        with open_api_client() as client:
            resp = client.post("/api/v1/predict", json=make_apartment_payload(city="novosibirsk_unknown"))
            self.assertIn(resp.status_code, (400, 422))

    def test_38_predict_rejects_invalid_area_and_rooms_with_422(self):
        with open_api_client() as client:
            resp = client.post("/api/v1/predict", json=make_apartment_payload(area_total=1.5, rooms=-1))
            self.assertEqual(resp.status_code, 422)

    def test_39_anomalies_rejects_unknown_city_with_4xx(self):
        with open_api_client() as client:
            resp = client.get("/api/v1/anomalies?city=unknown_city")
            self.assertIn(resp.status_code, (400, 422))

    def test_40_anomalies_extreme_discount_and_exclude_closed_returns_clean_empty_or_subset(self):
        with open_api_client() as client:
            resp = client.get("/api/v1/anomalies?limit=10&min_undervalued_pct=89.0&city=moscow&include_closed=false")
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertIsInstance(data["items"], list)
            for item in data["items"]:
                self.assertFalse(item["is_closed"])

    def test_41_h3_layers_min_listings_filtering_and_slice_differences(self):
        with open_api_client() as client:
            r1 = client.get("/api/v1/h3-layers?resolution=8&min_listings=1&city=moscow&slice=all")
            r2 = client.get("/api/v1/h3-layers?resolution=8&min_listings=20&city=moscow&slice=all")
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r2.status_code, 200)
            self.assertGreaterEqual(r1.json()["total_hexagons"], r2.json()["total_hexagons"])

    def test_42_h3_layers_rejects_invalid_slice_and_check_actuality_unknown_id_safe(self):
        with open_api_client() as client:
            r_bad_slice = client.get("/api/v1/h3-layers?resolution=8&city=moscow&slice=bogus")
            self.assertIn(r_bad_slice.status_code, (400, 422))
            r_unknown = client.post("/api/v1/check-actuality", json={"offer_id": "nonexistent_999999", "city": "moscow"})
            self.assertIn(r_unknown.status_code, (200, 404))


# =====================================================================
# G8: Airflow DAG & PSI/KS Drift Boundaries
# =====================================================================
class TestTier2G8AirflowAndDriftBoundaries(unittest.TestCase):
    def test_43_drift_check_returns_false_for_identical_distribution(self):
        import numpy as np

        mod, _ = load_dag_module_with_optional_stubs()
        # Look for drift helper function exported by DAG module
        drift_fn = getattr(mod, "evaluate_price_drift", None) or getattr(mod, "compute_psi_and_ks", None)
        self.assertTrue(callable(drift_fn), "DAG must expose testable PSI/KS drift evaluation function")
        ref = np.linspace(150_000, 450_000, 200)
        res = drift_fn(ref, ref.copy())
        triggered = res["drift_detected"] if isinstance(res, dict) else bool(res)
        self.assertFalse(triggered, f"Identical distributions must NOT trigger drift retrain: {res}")

    def test_44_drift_check_returns_true_for_shifted_distribution(self):
        import numpy as np

        mod, _ = load_dag_module_with_optional_stubs()
        drift_fn = getattr(mod, "evaluate_price_drift", None) or getattr(mod, "compute_psi_and_ks", None)
        self.assertTrue(callable(drift_fn))
        rng = np.random.default_rng(42)
        ref = rng.normal(250_000, 30_000, size=300)
        cur = rng.normal(380_000, 35_000, size=300)
        res = drift_fn(ref, cur)
        triggered = res["drift_detected"] if isinstance(res, dict) else bool(res)
        self.assertTrue(triggered, f"Shifted distribution (+50%) MUST trigger drift retrain: {res}")

    def test_45_drift_check_handles_empty_or_tiny_arrays_gracefully(self):
        import numpy as np

        mod, _ = load_dag_module_with_optional_stubs()
        drift_fn = getattr(mod, "evaluate_price_drift", None) or getattr(mod, "compute_psi_and_ks", None)
        self.assertTrue(callable(drift_fn))
        res = drift_fn(np.array([]), np.array([200_000.0]))
        self.assertIsNotNone(res)

    def test_46_dag_crawl_enabled_false_param_supported(self):
        src = DAG_FILE.read_text(encoding="utf-8")
        self.assertIn("crawl_enabled", src)
        _, captured = load_dag_module_with_optional_stubs()
        dag = captured["dags"][0]
        self.assertIn("crawl_enabled", dag.params)

    def test_47_dag_crawl_enabled_true_runs_headless_collector(self):
        _, captured = load_dag_module_with_optional_stubs()
        bash_cmds = " ".join(getattr(t, "bash_command", "") for t in captured["tasks"])
        self.assertIn("--headless", bash_cmds)
        self.assertIn("links_collector", bash_cmds)
        self.assertIn("details_collector", bash_cmds)

    def test_48_dag_validate_raw_data_handles_missing_city_file_safely(self):
        mod, _ = load_dag_module_with_optional_stubs()
        fn = getattr(mod, "task_validate_raw_data", None)
        self.assertTrue(callable(fn))
        with tempfile.TemporaryDirectory() as tmp:
            # Should either return explicit failure status or raise ValueError/FileNotFoundError when pointed to nonexistent path
            try:
                out = fn(city="moscow", raw_path=str(Path(tmp) / "missing.jsonl"))
                self.assertIsNotNone(out)
            except (FileNotFoundError, ValueError, RuntimeError):
                pass


# =====================================================================
# G9: Docker Compose & Container Boundaries
# =====================================================================
class TestTier2G9DockerBoundaries(unittest.TestCase):
    def test_49_dag_and_docker_avoid_localhost_for_cross_container_calls(self):
        src = DAG_FILE.read_text(encoding="utf-8")
        self.assertNotIn("http://localhost:8000", src)
        self.assertIn("http://ml_service:8000", src)

    def test_50_docker_compose_defines_healthchecks(self):
        import yaml

        cfg = yaml.safe_load(DOCKER_COMPOSE_FILE.read_text(encoding="utf-8"))
        for svc in ("clickhouse", "ml_service"):
            self.assertIn("healthcheck", cfg["services"][svc])

    def test_51_airflow_dockerfile_handles_arm64_without_x86_chrome_url(self):
        df = AIRFLOW_DOCKERFILE.read_text(encoding="utf-8")
        self.assertNotIn("google-chrome-stable_current_amd64.deb", df)

    def test_52_airflow_dockerfile_has_non_empty_python_requirements(self):
        df = AIRFLOW_DOCKERFILE.read_text(encoding="utf-8")
        self.assertTrue("pip install" in df or "requirements" in df)

    def test_53_docker_compose_data_and_models_volumes_not_read_only(self):
        import yaml

        cfg = yaml.safe_load(DOCKER_COMPOSE_FILE.read_text(encoding="utf-8"))
        af_vols = cfg["services"]["airflow"].get("volumes", [])
        for v in af_vols:
            if "./data:" in v or "./ml_service/models:" in v:
                self.assertFalse(v.endswith(":ro"), f"Volume {v} must be writable for pipeline output")

    def test_54_docker_compose_airflow_depends_on_clickhouse_and_ml_service(self):
        import yaml

        cfg = yaml.safe_load(DOCKER_COMPOSE_FILE.read_text(encoding="utf-8"))
        deps = cfg["services"]["airflow"].get("depends_on", {})
        self.assertTrue("clickhouse" in deps or "ml_service" in deps)


# =====================================================================
# G10: Web UI & Docs Boundaries
# =====================================================================
class TestTier2G10WebAndDocsBoundaries(unittest.TestCase):
    def test_55_anomalies_radar_handles_empty_or_single_point_price_history(self):
        src = (WEB_DIR / "src" / "components" / "AnomaliesRadar.tsx").read_text(encoding="utf-8")
        self.assertTrue("price_history" in src and ("length" in src or "?.length" in src))

    def test_56_anomalies_radar_hides_closed_by_default_and_shows_count(self):
        src = (WEB_DIR / "src" / "components" / "AnomaliesRadar.tsx").read_text(encoding="utf-8")
        self.assertTrue("useState(false)" in src or "useState<boolean>(false)" in src)
        self.assertIn("Скрывать проданные", src)

    def test_57_h3_map_handles_liquidity_color_scale_and_tooltip(self):
        src = (WEB_DIR / "src" / "components" / "H3Map.tsx").read_text(encoding="utf-8")
        self.assertIn("liquidity_pct", src)
        self.assertIn("median_days_on_market", src)

    def test_58_navbar_and_context_do_not_hardcode_stale_moscow_count(self):
        navbar_src = (WEB_DIR / "src" / "components" / "Navbar.tsx").read_text(encoding="utf-8")
        self.assertNotIn("10 441", navbar_src)
        self.assertNotIn("10,441", navbar_src)

    def test_59_web_types_match_nullable_lifecycle_fields(self):
        types_src = (WEB_DIR / "src" / "types.ts").read_text(encoding="utf-8")
        self.assertIn("closed_at?: string | null", types_src)
        self.assertIn("price_old?: number | null", types_src)
        self.assertIn("price_change_pct?: number | null", types_src)

    def test_60_audit_report_covers_all_three_cities_and_priorities(self):
        report_path = PROJECT_ROOT / "AUDIT_REPORT.md"
        self.assertTrue(report_path.exists())
        text = report_path.read_text(encoding="utf-8").lower()
        for kw in ("москв", "санкт-петербург", "саратов"):
            self.assertIn(kw, text)
