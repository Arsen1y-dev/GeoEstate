"""Tier 1: Feature Coverage E2E Tests (60 tests across G1–G10 covering F1–F17)."""

from __future__ import annotations

import ast
import inspect
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.e2e.helpers import (
    AIRFLOW_DOCKERFILE,
    CITY_SAMPLE_COORDS,
    DAG_FILE,
    DATA_GEO_OSM_DIR,
    DATA_PROCESSED_DIR,
    DATA_RAW_DIR,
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
# G1: Parser Schema, Headless Chrome & Closed-Card Retention (F1, F2, F3)
# =====================================================================
class TestTier1G1ParserLifecycleAndHeadless(unittest.TestCase):
    def test_01_schema_lifecycle_fields_exist_and_serialize(self):
        from parser.schema import RealEstateOffer

        offer = RealEstateOffer(
            offer_id="1001",
            url="https://realty.yandex.ru/offer/1001/",
            city="moscow",
            price=12_000_000.0,
            price_old=13_000_000.0,
            price_change_pct=-7.69,
            is_closed=True,
            first_seen_at="2026-10-01T00:00:00+00:00",
            last_checked_at="2026-10-15T00:00:00+00:00",
            closed_at="2026-10-15T00:00:00+00:00",
            days_on_market=14,
        )
        self.assertTrue(offer.is_closed)
        self.assertEqual(offer.days_on_market, 14)
        self.assertAlmostEqual(offer.price_change_pct, -7.69, places=2)
        self.assertEqual(offer.first_seen_at, "2026-10-01T00:00:00+00:00")
        self.assertEqual(offer.closed_at, "2026-10-15T00:00:00+00:00")

    def test_02_schema_flat_dict_preserves_lifecycle_and_price_old(self):
        from parser.schema import RealEstateOffer

        offer = RealEstateOffer(
            offer_id="1002",
            url="https://realty.yandex.ru/offer/1002/",
            city="spb",
            price=9_500_000.0,
            price_old=10_000_000.0,
            is_closed=False,
            days_on_market=3,
        )
        flat = offer.to_flat_dict()
        for key in ("first_seen_at", "last_checked_at", "closed_at", "days_on_market", "price_change_pct", "price_old", "is_closed"):
            self.assertIn(key, flat)
        self.assertEqual(flat["price_old"], 10_000_000.0)
        self.assertEqual(flat["days_on_market"], 3)

    def test_03_chrome_driver_supports_docker_env_vars_and_headless(self):
        src = (PROJECT_ROOT / "parser" / "chrome_driver.py").read_text(encoding="utf-8")
        self.assertIn("CHROME_BIN", src)
        self.assertIn("CHROMEDRIVER_PATH", src)
        self.assertIn("headless", src)

    def test_04_closed_card_retention_in_yandex_and_details_collector(self):
        yandex_src = (PROJECT_ROOT / "parser" / "extractors" / "yandex.py").read_text(encoding="utf-8")
        collector_src = (PROJECT_ROOT / "parser" / "details_collector.py").read_text(encoding="utf-8")
        self.assertIn("is_closed", yandex_src)
        self.assertIn("closed_at", collector_src)
        self.assertIn(".collector.lock", collector_src)

    def test_05_audit_inspector_validates_synthetic_offers(self):
        from parser.audit_inspector import AuditInspector
        from parser.schema import RealEstateOffer

        offers = [
            RealEstateOffer(
                offer_id="a1",
                url="https://realty.yandex.ru/offer/a1/",
                source="yandex",
                city="saratov",
                price=4_200_000.0,
                area_total=45.0,
                latitude=51.53,
                longitude=46.03,
                description="Хорошая квартира в центре.",
                is_closed=False,
            ),
            RealEstateOffer(
                offer_id="a2",
                url="https://realty.yandex.ru/offer/a2/",
                source="yandex",
                city="saratov",
                price=4_500_000.0,
                area_total=48.0,
                latitude=51.54,
                longitude=46.04,
                description="Архивное закрытое объявление.",
                is_closed=True,
                days_on_market=21,
            ),
        ]
        report = AuditInspector.inspect(offers)
        self.assertEqual(report.total_offers, 2)
        self.assertIn("yandex", report.source_stats)

    def test_06_raw_data_and_legacy_directories_intact(self):
        for city in TARGET_CITIES:
            city_raw = DATA_RAW_DIR / city
            self.assertTrue(city_raw.exists(), f"Missing data/raw/{city}")
            files = list(city_raw.iterdir())
            self.assertGreater(len(files), 0, f"data/raw/{city} must not be empty")
        legacy_dir = PROJECT_ROOT / "legacy"
        self.assertTrue(legacy_dir.exists())
        self.assertGreater(len(list(legacy_dir.iterdir())), 0)


# =====================================================================
# G2: Actuality Checker (F4)
# =====================================================================
class TestTier1G2ActualityChecker(unittest.TestCase):
    def test_07_actuality_checker_exposes_three_contract_functions(self):
        from parser import actuality_checker

        for fn_name in (
            "reconcile_links_actuality",
            "run_priority_actuality_batch",
            "check_single_offer_actuality",
        ):
            self.assertTrue(callable(getattr(actuality_checker, fn_name, None)), f"Missing {fn_name}")

    def test_08_reconcile_links_marks_disappeared_offers_closed_without_deletion(self):
        from parser.actuality_checker import reconcile_links_actuality, run_priority_actuality_batch

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            details_path = make_synthetic_jsonl(tmp_path / "details.jsonl", city="moscow", n_active=4, n_closed=0)
            links_path = tmp_path / "yandex_links.txt"
            links_path.write_text(
                "https://realty.yandex.ru/offer/100000/\n"
                "https://realty.yandex.ru/offer/100001/\n",
                encoding="utf-8",
            )
            summary = reconcile_links_actuality(
                city="moscow",
                source="yandex",
                dry_run=False,
                raw_dir=tmp_path,
            )
            self.assertIsInstance(summary, dict)
            self.assertEqual(summary["status"], "ok")
            self.assertEqual(summary["matched_active_count"], 2)
            self.assertEqual(summary["missing_candidate_count"], 2)
            self.assertEqual(set(summary["missing_offer_ids"]), {"100002", "100003"})

            reconcile_file = tmp_path / "actuality_reconcile.jsonl"
            self.assertTrue(reconcile_file.exists())
            rec_rows = [json.loads(line) for line in reconcile_file.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(len(rec_rows), 4)
            flagged_closed = {r["offer_id"] for r in rec_rows if r.get("potential_closed")}
            self.assertEqual(flagged_closed, {"100002", "100003"})

            missing_set = set(summary["missing_offer_ids"])
            batch_res = run_priority_actuality_batch(
                city="moscow",
                batch_size=10,
                dry_run=False,
                raw_dir=tmp_path,
                fetcher=lambda rec: (
                    {"status": "closed", "price": None, "check_method": "http"}
                    if rec["offer_id"] in missing_set
                    else {"status": "active", "price": rec["price"], "check_method": "http"}
                ),
            )
            self.assertEqual(batch_res["status"], "completed")
            self.assertEqual(batch_res["closed_count"], 2)

            records = [json.loads(line) for line in details_path.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(len(records), 4, "Closed offers must NEVER be deleted")
            closed_ids = {r["offer_id"] for r in records if r.get("is_closed")}
            self.assertEqual(closed_ids, {"100002", "100003"})
            for r in records:
                if r["offer_id"] in closed_ids:
                    self.assertIsNotNone(r.get("closed_at"))
                    self.assertGreaterEqual(int(r.get("days_on_market", 0)), 0)

    def test_09_reconcile_links_keeps_present_offers_active(self):
        from parser.actuality_checker import reconcile_links_actuality

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            details_path = make_synthetic_jsonl(tmp_path / "details.jsonl", city="spb", n_active=3, n_closed=0)
            links_path = tmp_path / "yandex_links.txt"
            links_path.write_text(
                "\n".join(f"https://realty.yandex.ru/offer/{100000 + i}/" for i in range(3)),
                encoding="utf-8",
            )
            summary = reconcile_links_actuality(
                city="spb",
                source="yandex",
                dry_run=False,
                raw_dir=tmp_path,
            )
            self.assertEqual(summary["status"], "ok")
            self.assertEqual(summary["matched_active_count"], 3)
            self.assertEqual(summary["missing_candidate_count"], 0)
            self.assertEqual(summary["missing_offer_ids"], [])
            records = [json.loads(line) for line in details_path.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(len(records), 3)
            self.assertTrue(all(not r.get("is_closed") for r in records))

    def test_10_priority_actuality_batch_respects_lock_and_returns_summary(self):
        import fcntl
        from parser.actuality_checker import run_priority_actuality_batch

        sig = inspect.signature(run_priority_actuality_batch)
        self.assertIn("city", sig.parameters)
        self.assertIn("batch_size", sig.parameters)
        self.assertIn("headless", sig.parameters)
        self.assertIn("skip_if_locked", sig.parameters)
        self.assertIn("raw_dir", sig.parameters)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            make_synthetic_jsonl(tmp_path / "details.jsonl", city="moscow", n_active=2, n_closed=0)
            lock_path = tmp_path / ".collector.lock"
            with open(lock_path, "w", encoding="utf-8") as lf:
                fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                try:
                    locked = run_priority_actuality_batch(
                        city="moscow",
                        batch_size=2,
                        headless=True,
                        skip_if_locked=True,
                        raw_dir=tmp_path,
                    )
                    self.assertEqual(locked["status"], "skipped_locked")
                    self.assertEqual(locked["checked_count"], 0)
                finally:
                    fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

            res = run_priority_actuality_batch(
                city="moscow",
                batch_size=2,
                headless=True,
                skip_if_locked=True,
                raw_dir=tmp_path,
                fetcher=lambda rec: {"status": "active", "price": rec["price"], "check_method": "http"},
            )
            self.assertEqual(res["status"], "completed")
            self.assertEqual(res["checked_count"], 2)

    def test_11_single_offer_actuality_check_contract_keys(self):
        from unittest.mock import patch
        from parser.actuality_checker import check_single_offer_actuality

        class _FakeResp:
            def __init__(self, status_code: int, url: str, text: str):
                self.status_code = status_code
                self.url = url
                self.text = text

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            make_synthetic_jsonl(tmp_path / "details.jsonl", city="saratov", n_active=2, n_closed=1)
            html = (
                '<html><head><title>Квартира</title>'
                '<script type="application/ld+json">{"@type":"Apartment","offers":{"price":4500000}}</script>'
                "</head><body></body></html>"
            )
            with patch(
                "parser.actuality_checker.requests.get",
                return_value=_FakeResp(200, "https://realty.yandex.ru/offer/100000/", html),
            ):
                res = check_single_offer_actuality(
                    offer_id="100000",
                    city="saratov",
                    url="",
                    source="yandex",
                    headless=True,
                    raw_dir=tmp_path,
                    use_selenium=False,
                )
            required_keys = {
                "offer_id",
                "city",
                "source",
                "url",
                "checked_at",
                "is_closed",
                "status",
                "price",
                "price_old",
                "price_change_pct",
                "days_on_market",
                "closed_at",
                "price_changed",
                "check_method",
                "message",
            }
            self.assertTrue(required_keys.issubset(res.keys()), f"Missing keys: {required_keys - set(res.keys())}")
            self.assertEqual(res["status"], "active")
            self.assertEqual(res["check_method"], "http")

    def test_12_price_change_helper_or_update_records_price_old_and_pct(self):
        from unittest.mock import patch
        from parser.actuality_checker import check_single_offer_actuality

        class _FakeResp:
            def __init__(self, status_code: int, url: str, text: str):
                self.status_code = status_code
                self.url = url
                self.text = text

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            details_path = make_synthetic_jsonl(tmp_path / "details.jsonl", city="moscow", n_active=1, n_closed=0)
            raw = json.loads(details_path.read_text(encoding="utf-8").splitlines()[0])
            old_p = float(raw["price"])
            new_p = round(old_p * 0.9, 0)
            html = (
                '<html><head><title>Квартира</title>'
                f'<script type="application/ld+json">{{"@type":"Apartment","offers":{{"price":{int(new_p)}}}}}</script>'
                "</head><body></body></html>"
            )
            with patch(
                "parser.actuality_checker.requests.get",
                return_value=_FakeResp(200, raw["url"], html),
            ):
                res = check_single_offer_actuality(
                    offer_id=raw["offer_id"],
                    city="moscow",
                    url=raw["url"],
                    source="yandex",
                    raw_dir=tmp_path,
                    use_selenium=False,
                    persist=True,
                )
            self.assertTrue(res["price_changed"])
            self.assertEqual(res["price"], new_p)
            self.assertEqual(res["price_old"], old_p)
            self.assertAlmostEqual(res["price_change_pct"], -10.0, places=1)
            self.assertTrue((tmp_path / "actuality_state.jsonl").exists())
            ph_path = tmp_path / "price_history.jsonl"
            self.assertTrue(ph_path.exists())
            ph_rows = [json.loads(l) for l in ph_path.read_text(encoding="utf-8").splitlines() if l.strip()]
            self.assertEqual(len(ph_rows), 1)
            self.assertEqual(ph_rows[0]["price"], new_p)


# =====================================================================
# G3: OSM POI & 3-City Spatial/NLP Enrichment (F5, F6)
# =====================================================================
class TestTier1G3OsmAndEnrichment(unittest.TestCase):
    def test_13_osm_fetcher_city_bboxes_cover_three_agglomerations(self):
        from pipeline.feature_engineering.osm_fetcher import CITY_BBOXES

        for city in TARGET_CITIES:
            self.assertIn(city, CITY_BBOXES)
            min_lat, min_lon, max_lat, max_lon = CITY_BBOXES[city]
            self.assertLess(min_lat, max_lat)
            self.assertLess(min_lon, max_lon)

    def test_14_osm_fetcher_uses_nwr_and_out_center(self):
        from pipeline.feature_engineering.osm_fetcher import POI_QUERIES

        combined = "\n".join(POI_QUERIES.values())
        self.assertIn("nwr", combined)
        src = (PROJECT_ROOT / "pipeline" / "feature_engineering" / "osm_fetcher.py").read_text(encoding="utf-8")
        self.assertIn("out center", src)

    def test_15_osm_poi_caches_exist_for_three_cities(self):
        for city in TARGET_CITIES:
            for cat in ("schools", "parks", "malls", "healthcare"):
                p = DATA_GEO_OSM_DIR / f"{city}_{cat}.csv"
                self.assertTrue(p.exists() and p.stat().st_size > 0, f"Missing OSM POI cache {p}")
        for city in ("moscow", "spb"):
            p = DATA_GEO_OSM_DIR / f"{city}_metro.csv"
            self.assertTrue(p.exists() and p.stat().st_size > 0, f"Missing metro cache {p}")

    def test_16_enricher_resolves_default_input_paths_for_three_cities(self):
        from pipeline.feature_engineering.enricher import resolve_default_input_path

        for city in TARGET_CITIES:
            resolved = resolve_default_input_path(city, "auto")
            self.assertTrue(resolved)
            self.assertIn(city, resolved)

    def test_17_enricher_produces_unified_schema_and_retains_closed_rows(self):
        from pipeline.feature_engineering.enricher import enrich_dataset

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            jsonl_path = make_synthetic_jsonl(tmp_path / "raw" / "spb" / "details.jsonl", city="spb", n_active=5, n_closed=3, include_duplicates=True)
            poi_dir = make_synthetic_poi_dir(tmp_path, city="spb")
            out_dir = tmp_path / "processed"

            # Use local OSM cache if enricher supports cache_dir or existing data/geo_osm
            df = enrich_dataset(
                input_path=str(jsonl_path),
                city="spb",
                output_dir=str(out_dir),
                force_osm_refresh=False,
            )
            self.assertEqual(len(df), 8, "Duplicates should be deduplicated while all 3 closed offers are retained")
            for col in (
                "h3_res8",
                "h3_res9",
                "dist_center_km",
                "urban_quality_index",
                "building_age",
                "floor_relative",
                "is_closed",
                "first_seen_at",
                "last_checked_at",
                "days_on_market",
                "nlp_view_panoramic",
            ):
                self.assertIn(col, df.columns, f"Missing unified enriched column: {col}")
            self.assertEqual(int(df["is_closed"].astype(int).sum()), 3)

    def test_18_processed_enriched_datasets_exist_for_three_cities(self):
        import pandas as pd

        for city in TARGET_CITIES:
            csv_path = DATA_PROCESSED_DIR / city / "enriched_listings.csv"
            self.assertTrue(csv_path.exists() and csv_path.stat().st_size > 0, f"Missing {csv_path}")
            df = pd.read_csv(csv_path, nrows=10)
            self.assertIn("h3_res8", df.columns)
            self.assertIn("h3_res9", df.columns)


# =====================================================================
# G4: H3 Liquidity & Market Slices (F7)
# =====================================================================
class TestTier1G4H3LiquidityAndSlices(unittest.TestCase):
    def test_19_spatial_metrics_assigns_valid_h3_indices(self):
        import h3
        import pandas as pd
        from pipeline.feature_engineering.spatial_metrics import SpatialMetricsEngine

        engine = SpatialMetricsEngine({})
        df = pd.DataFrame([{"latitude": 55.751244, "longitude": 37.618423}])
        out = engine.assign_h3_indices(df, lat_col="latitude", lon_col="longitude")
        self.assertTrue(h3.is_valid_cell(out.loc[0, "h3_res8"]))
        self.assertTrue(h3.is_valid_cell(out.loc[0, "h3_res9"]))
        self.assertEqual(h3.get_resolution(out.loc[0, "h3_res8"]), 8)
        self.assertEqual(h3.get_resolution(out.loc[0, "h3_res9"]), 9)

    def test_20_spatial_metrics_computes_poi_distances_and_urban_quality(self):
        import pandas as pd
        from pipeline.feature_engineering.spatial_metrics import SpatialMetricsEngine

        with tempfile.TemporaryDirectory() as tmp:
            poi_dir = make_synthetic_poi_dir(Path(tmp), city="moscow")
            poi_data = {cat: pd.read_csv(poi_dir / f"moscow_{cat}.csv") for cat in ("metro", "schools", "parks", "malls", "healthcare")}
            engine = SpatialMetricsEngine(poi_data)
            df = pd.DataFrame([{"latitude": 55.751244, "longitude": 37.618423}])
            df = engine.compute_poi_distances_and_counts(df, lat_col="latitude", lon_col="longitude")
            df = engine.compute_urban_quality_index(df)
            self.assertGreaterEqual(float(df.loc[0, "dist_metro_m"]), 0.0)
            self.assertGreaterEqual(float(df.loc[0, "urban_quality_index"]), 0.0)
            self.assertLessEqual(float(df.loc[0, "urban_quality_index"]), 100.0)

    def test_21_aggregate_h3_statistics_includes_liquidity_columns(self):
        import pandas as pd
        from pipeline.feature_engineering.spatial_metrics import SpatialMetricsEngine

        engine = SpatialMetricsEngine({})
        df = pd.DataFrame(
            [
                {"latitude": 55.7512, "longitude": 37.6184, "price_per_m2": 300000.0, "urban_quality_index": 0.8, "is_closed": 0, "days_on_market": 5},
                {"latitude": 55.7513, "longitude": 37.6185, "price_per_m2": 320000.0, "urban_quality_index": 0.82, "is_closed": 1, "days_on_market": 20},
            ]
        )
        df = engine.assign_h3_indices(df, lat_col="latitude", lon_col="longitude")
        agg = engine.aggregate_h3_statistics(df, h3_col="h3_res8")
        self.assertEqual(len(agg), 1)
        cols = set(agg.columns)
        self.assertIn("active_count", cols)
        self.assertIn("closed_count", cols)
        self.assertTrue("closed_share_pct" in cols or "liquidity_pct" in cols)
        self.assertIn("median_days_on_market", cols)

    def test_22_aggregate_h3_statistics_supports_all_active_closed_slices(self):
        import pandas as pd
        from pipeline.feature_engineering.spatial_metrics import SpatialMetricsEngine

        engine = SpatialMetricsEngine({})
        df = pd.DataFrame(
            [
                {"latitude": 55.7512, "longitude": 37.6184, "price_per_m2": 300000.0, "urban_quality_index": 0.8, "is_closed": 0, "days_on_market": 5},
                {"latitude": 55.7513, "longitude": 37.6185, "price_per_m2": 320000.0, "urban_quality_index": 0.82, "is_closed": 1, "days_on_market": 20},
                {"latitude": 55.7900, "longitude": 37.7000, "price_per_m2": 250000.0, "urban_quality_index": 0.6, "is_closed": 0, "days_on_market": 10},
            ]
        )
        df = engine.assign_h3_indices(df, lat_col="latitude", lon_col="longitude")
        agg_all = engine.aggregate_h3_statistics(df, h3_col="h3_res8", slice_type="all")
        agg_active = engine.aggregate_h3_statistics(df, h3_col="h3_res8", slice_type="active")
        agg_closed = engine.aggregate_h3_statistics(df, h3_col="h3_res8", slice_type="closed")
        self.assertEqual(int(agg_all["listings_count"].sum()), 3)
        self.assertEqual(int(agg_active["listings_count"].sum()), 2)
        self.assertEqual(int(agg_closed["listings_count"].sum()), 1)

    def test_23_h3_liquidity_percentage_exact_math(self):
        import pandas as pd
        from pipeline.feature_engineering.spatial_metrics import SpatialMetricsEngine

        engine = SpatialMetricsEngine({})
        df = pd.DataFrame(
            [
                {"latitude": 55.7512, "longitude": 37.6184, "price_per_m2": 300000.0, "urban_quality_index": 0.8, "is_closed": 0, "days_on_market": 4},
                {"latitude": 55.7512, "longitude": 37.6184, "price_per_m2": 310000.0, "urban_quality_index": 0.8, "is_closed": 0, "days_on_market": 6},
                {"latitude": 55.7512, "longitude": 37.6184, "price_per_m2": 320000.0, "urban_quality_index": 0.8, "is_closed": 0, "days_on_market": 8},
                {"latitude": 55.7512, "longitude": 37.6184, "price_per_m2": 330000.0, "urban_quality_index": 0.8, "is_closed": 1, "days_on_market": 12},
            ]
        )
        df = engine.assign_h3_indices(df, lat_col="latitude", lon_col="longitude")
        agg = engine.aggregate_h3_statistics(df, h3_col="h3_res8", slice_type="all")
        liq_col = "liquidity_pct" if "liquidity_pct" in agg.columns else "closed_share_pct"
        self.assertAlmostEqual(float(agg.loc[0, liq_col]), 25.0, places=2)
        self.assertEqual(int(agg.loc[0, "active_count"]), 3)
        self.assertEqual(int(agg.loc[0, "closed_count"]), 1)

    def test_24_h3_analytics_csvs_exist_for_three_cities(self):
        for city in TARGET_CITIES:
            for res in (8, 9):
                p = DATA_PROCESSED_DIR / city / f"h3_res{res}_analytics.csv"
                self.assertTrue(p.exists() and p.stat().st_size > 0, f"Missing {p}")


# =====================================================================
# G5: ClickHouse Lifecycle Schema & Unified Loader (F8, F9)
# =====================================================================
class TestTier1G5ClickHouseStorage(unittest.TestCase):
    def test_25_clickhouse_ddl_defines_price_history_table(self):
        for sql_name in ("init_db.sql", "schema.sql"):
            sql = (PROJECT_ROOT / "storage" / "clickhouse" / sql_name).read_text(encoding="utf-8")
            self.assertIn("price_history", sql, f"Missing price_history in {sql_name}")
            self.assertIn("ReplacingMergeTree", sql)
            for col in ("offer_id", "city", "source", "price", "is_closed", "checked_at"):
                self.assertIn(col, sql, f"Missing {col} in {sql_name}")

    def test_26_clickhouse_ddl_includes_lifecycle_fields(self):
        sql = (PROJECT_ROOT / "storage" / "clickhouse" / "init_db.sql").read_text(encoding="utf-8")
        for col in ("is_closed", "first_seen_at", "last_checked_at", "closed_at", "days_on_market", "price_old"):
            self.assertIn(col, sql, f"Missing lifecycle column {col} in init_db.sql")

    def test_27_clickhouse_ddl_includes_h3_liquidity_and_slice_type(self):
        sql = (PROJECT_ROOT / "storage" / "clickhouse" / "init_db.sql").read_text(encoding="utf-8")
        self.assertIn("h3_hex_analytics", sql)
        self.assertIn("active_count", sql)
        self.assertIn("closed_count", sql)
        self.assertIn("slice_type", sql)
        self.assertIn("median_days_on_market", sql)

    def test_28_clickhouse_queries_sql_covers_lifecycle_and_price_history(self):
        sql = (PROJECT_ROOT / "storage" / "clickhouse" / "queries.sql").read_text(encoding="utf-8")
        self.assertIn("price_history", sql)
        self.assertIn("is_closed", sql)

    def test_29_clickhouse_loader_dry_run_supports_english_schema_and_valid_geojson(self):
        import pandas as pd
        from storage.clickhouse import loader

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            csv_path = tmp_path / "enriched.csv"
            pd.DataFrame(
                [
                    {
                        "offer_id": "moscow_1",
                        "city": "moscow",
                        "source": "yandex",
                        "address": "Москва, Тверская 1",
                        "url": "https://realty.yandex.ru/offer/1/",
                        "price": 15_000_000.0,
                        "price_old": 16_000_000.0,
                        "price_change_pct": -6.25,
                        "price_per_m2": 300_000.0,
                        "rooms": 2,
                        "area_total": 50.0,
                        "latitude": 55.757,
                        "longitude": 37.615,
                        "h3_res8": "8811aa7ad9fffff",
                        "h3_res9": "8911aa7ad97ffff",
                        "urban_quality_index": 0.85,
                        "is_closed": 1,
                        "first_seen_at": "2026-10-01T00:00:00Z",
                        "last_checked_at": "2026-10-10T00:00:00Z",
                        "closed_at": "2026-10-10T00:00:00Z",
                        "days_on_market": 9,
                    }
                ]
            ).to_csv(csv_path, index=False)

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

            coords = json.loads(loader.parse_boundary_to_geojson("((55.75, 37.61), (55.76, 37.62), (55.74, 37.63))"))
            self.assertEqual(len(coords), 4)
            self.assertEqual(coords[0], [37.61, 55.75])
            self.assertEqual(coords[0], coords[-1])

            proc = subprocess.run(
                [sys.executable, str(PROJECT_ROOT / "storage" / "clickhouse" / "loader.py"), "--city", "saratov", "--dry-run"],
                cwd=str(PROJECT_ROOT),
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(proc.returncode, 0, f"loader dry-run failed: {proc.stderr}\n{proc.stdout}")

    def test_30_clickhouse_loader_returns_nonzero_when_unreachable_without_dry_run(self):
        proc = subprocess.run(
            [
                sys.executable,
                str(PROJECT_ROOT / "storage" / "clickhouse" / "loader.py"),
                "--host",
                "127.0.0.1",
                "--port",
                "19999",
                "--city",
                "moscow",
            ],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertNotEqual(proc.returncode, 0, "Loader must fail with non-zero exit code when ClickHouse is unreachable without --dry-run")


# =====================================================================
# G6: Multi-City ML Training (F10)
# =====================================================================
class TestTier1G6MultiCityMLTraining(unittest.TestCase):
    def test_31_trainer_cli_accepts_city_parameter(self):
        trainer_src = (PROJECT_ROOT / "ml_service" / "trainer.py").read_text(encoding="utf-8")
        self.assertIn("argparse", trainer_src)
        self.assertIn("--city", trainer_src)
        proc = subprocess.run(
            [sys.executable, str(PROJECT_ROOT / "ml_service" / "trainer.py"), "--help"],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=90,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertIn("--city", proc.stdout)

    def test_32_trainer_retains_closed_listings_in_training(self):
        trainer_src = (PROJECT_ROOT / "ml_service" / "trainer.py").read_text(encoding="utf-8")
        # Must NOT drop is_closed == 1 rows from training
        self.assertNotRegex(trainer_src, r"\[\s*df\[['\"]is_closed['\"]\]\s*==\s*0\s*\]")
        self.assertNotIn("is_closed == False", trainer_src)
        self.assertIn("is_closed", trainer_src)

    def test_33_model_artifacts_exist_for_all_three_cities(self):
        models_dir = PROJECT_ROOT / "ml_service" / "models"
        for city in TARGET_CITIES:
            cbm_candidates = list(models_dir.glob(f"*{city}*.cbm"))
            if city == "moscow" and not cbm_candidates:
                cbm_candidates = list(models_dir.glob("catboost*.cbm"))
            self.assertGreater(len(cbm_candidates), 0, f"No CatBoost .cbm artifact found for {city} in {models_dir}")

    def test_34_model_metadata_records_spatial_cv_and_lightgbm_for_three_cities(self):
        models_dir = PROJECT_ROOT / "ml_service" / "models"
        for city in TARGET_CITIES:
            meta_candidates = [models_dir / f"evaluation_metrics_{city}.json"]
            meta_path = next((p for p in meta_candidates if p.exists()), None)
            if meta_path is None and (models_dir / "evaluation_metrics.json").exists():
                meta_path = models_dir / "evaluation_metrics.json"
            self.assertIsNotNone(meta_path, f"Missing evaluation_metrics_{city}.json")
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            text = json.dumps(meta, ensure_ascii=False)
            self.assertIn("MAE", text)
            self.assertIn("MAPE", text)
            self.assertIn("R2", text)
            self.assertIn("LightGBM", text)
            self.assertGreater(meta.get("n_train_samples", 0), 0)
            self.assertGreater(meta.get("features_count", 0), 0)
            self.assertGreaterEqual(meta.get("closed_count", 0), 0)

    def test_35_undervalued_anomalies_artifacts_exist_for_three_cities(self):
        models_dir = PROJECT_ROOT / "ml_service" / "models"
        for city in TARGET_CITIES:
            candidates = [
                models_dir / f"undervalued_anomalies_{city}.csv",
                DATA_PROCESSED_DIR / city / "undervalued_anomalies.csv",
            ]
            self.assertTrue(any(p.exists() and p.stat().st_size > 0 for p in candidates), f"Missing anomalies CSV for {city}")

    def test_36_trainer_defines_regional_price_thresholds(self):
        trainer_src = (PROJECT_ROOT / "ml_service" / "trainer.py").read_text(encoding="utf-8")
        self.assertIn("saratov", trainer_src)
        self.assertIn("spb", trainer_src)
        self.assertIn("moscow", trainer_src)


# =====================================================================
# G7: FastAPI Multi-City Inference, XAI, Anomalies, Actuality & H3 (F11)
# =====================================================================
class TestTier1G7FastAPIService(unittest.TestCase):
    def test_37_api_root_and_health_endpoints(self):
        with open_api_client() as client:
            r_root = client.get("/")
            self.assertEqual(r_root.status_code, 200)
            r_health = client.get("/health")
            self.assertEqual(r_health.status_code, 200)
            body = r_health.json()
            self.assertEqual(body["status"], "healthy")
            self.assertTrue(body["model_loaded"])

    def test_38_api_predict_for_moscow_spb_and_saratov(self):
        with open_api_client() as client:
            prices = {}
            for city in TARGET_CITIES:
                resp = client.post("/api/v1/predict", json=make_apartment_payload(city=city))
                self.assertEqual(resp.status_code, 200, f"/predict failed for {city}: {resp.text}")
                data = resp.json()
                self.assertGreater(data["predicted_price"], 1_000_000)
                self.assertGreater(data["predicted_price_per_m2"], 30_000)
                self.assertTrue(data["h3_res8"])
                self.assertTrue(data["h3_res9"])
                self.assertIn("urban_quality_index", data["spatial_metrics"])
                prices[city] = data["predicted_price"]
            # Real multi-city models should predict Saratov cheaper than Moscow for identical apartment specs
            self.assertLess(prices["saratov"], prices["moscow"])

    def test_39_api_explain_treeshap_all_three_cities(self):
        with open_api_client() as client:
            for city in TARGET_CITIES:
                resp = client.post("/api/v1/explain", json=make_apartment_payload(city=city))
                self.assertEqual(resp.status_code, 200, f"/explain failed for {city}: {resp.text}")
                data = resp.json()
                self.assertGreater(data["base_value_rub"], 0)
                self.assertGreater(len(data["shap_contributions"]), 0)
                self.assertIn("top_positive_factors", data)
                self.assertIn("top_negative_factors", data)

    def test_40_api_anomalies_returns_lifecycle_and_price_history(self):
        with open_api_client() as client:
            for city in TARGET_CITIES:
                resp = client.get(f"/api/v1/anomalies?limit=20&min_undervalued_pct=10.0&city={city}&include_closed=true")
                self.assertEqual(resp.status_code, 200, f"/anomalies failed for {city}: {resp.text}")
                data = resp.json()
                self.assertIn("total_found", data)
                self.assertIn("active_count", data)
                self.assertIn("closed_count", data)
                self.assertIsInstance(data["items"], list)
                if data["items"]:
                    item = data["items"][0]
                    for field in ("offer_id", "is_closed", "first_seen_at", "last_checked_at", "days_on_market", "price_history"):
                        self.assertIn(field, item, f"Missing {field} in anomaly item for {city}")

    def test_41_api_h3_layers_returns_liquidity_and_slice_fields(self):
        with open_api_client() as client:
            for city in TARGET_CITIES:
                resp = client.get(f"/api/v1/h3-layers?resolution=8&min_listings=1&city={city}&slice=all")
                self.assertEqual(resp.status_code, 200, f"/h3-layers failed for {city}: {resp.text}")
                geo = resp.json()
                self.assertEqual(geo["type"], "FeatureCollection")
                self.assertGreater(len(geo["features"]), 0, f"No H3 features for {city}")
                props = geo["features"][0]["properties"]
                for field in ("h3_index", "listings_count", "active_count", "closed_count", "liquidity_pct", "median_days_on_market"):
                    self.assertIn(field, props, f"Missing H3 property {field} for {city}")

    def test_42_api_check_actuality_price_history_model_info_and_reload(self):
        with open_api_client() as client:
            # 1. model-info
            r_info = client.get("/api/v1/model-info?city=moscow")
            self.assertEqual(r_info.status_code, 200)
            info = r_info.json()
            self.assertIn("cities", info)
            for city in TARGET_CITIES:
                self.assertIn(city, info["cities"])

            # 2. pick an offer_id from anomalies if available, else fallback id
            r_anom = client.get("/api/v1/anomalies?limit=5&min_undervalued_pct=5.0&city=moscow&include_closed=true")
            items = r_anom.json().get("items", [])
            offer_id = items[0]["offer_id"] if items else "nonexistent_offer_id"

            # 3. price-history
            r_hist = client.get(f"/api/v1/price-history/{offer_id}?city=moscow")
            self.assertEqual(r_hist.status_code, 200)
            hist_data = r_hist.json()
            self.assertEqual(hist_data["offer_id"], offer_id)
            self.assertIsInstance(hist_data["history"], list)

            # 4. check-actuality
            r_act = client.post("/api/v1/check-actuality", json={"offer_id": offer_id, "city": "moscow"})
            self.assertEqual(r_act.status_code, 200, f"/check-actuality failed: {r_act.text}")
            act_data = r_act.json()
            for field in ("offer_id", "city", "is_closed", "status", "last_checked_at", "days_on_market", "price_changed", "price_history", "message"):
                self.assertIn(field, act_data)

            # 5. reload
            r_reload = client.post("/api/v1/reload")
            self.assertEqual(r_reload.status_code, 200)


# =====================================================================
# G8: Airflow DAG Topology, AuditInspector & PSI/KS Drift (F12)
# =====================================================================
class TestTier1G8AirflowDAG(unittest.TestCase):
    def test_43_dag_uses_modern_airflow_schedule_and_start_date(self):
        src = DAG_FILE.read_text(encoding="utf-8")
        ast.parse(src)
        self.assertNotIn("days_ago(", src)
        self.assertNotIn("schedule_interval", src)
        self.assertIn("datetime(2026, 1, 1)", src)
        self.assertIn('schedule="0 3 * * *"', src.replace("'", '"'))

        _, captured = load_dag_module_with_optional_stubs()
        self.assertGreaterEqual(len(captured["dags"]), 1)
        dag = captured["dags"][0]
        self.assertEqual(dag.schedule, "0 3 * * *")

    def test_44_dag_defines_taskgroups_for_three_cities(self):
        _, captured = load_dag_module_with_optional_stubs()
        group_ids = " ".join(g.group_id for g in captured["task_groups"])
        for city in TARGET_CITIES:
            self.assertIn(city, group_ids, f"Missing TaskGroup for city {city}")

    def test_45_dag_uses_headless_docker_host_and_crawl_params(self):
        src = DAG_FILE.read_text(encoding="utf-8")
        self.assertIn("--headless", src)
        self.assertIn("http://ml_service:8000/api/v1/reload", src)
        self.assertIn("--host clickhouse", src)

        _, captured = load_dag_module_with_optional_stubs()
        dag = captured["dags"][0]
        self.assertTrue(dag.params, "DAG must expose configurable runtime params for crawling")

    def test_46_dag_includes_actuality_check_tasks(self):
        _, captured = load_dag_module_with_optional_stubs()
        task_ids = [t.task_id for t in captured["tasks"]]
        joined = " ".join(task_ids).lower()
        self.assertTrue("actual" in joined or "reconcil" in joined, f"Missing actuality task in {task_ids}")

    def test_47_dag_validate_raw_data_calls_audit_inspector(self):
        src = DAG_FILE.read_text(encoding="utf-8")
        self.assertIn("AuditInspector", src)
        mod, _ = load_dag_module_with_optional_stubs()
        self.assertTrue(callable(getattr(mod, "task_validate_raw_data", None)))

    def test_48_dag_drift_check_is_shortcircuit_with_psi_and_ks(self):
        src = DAG_FILE.read_text(encoding="utf-8")
        self.assertIn("ShortCircuitOperator", src)
        self.assertIn("ks_2samp", src)
        self.assertIn("price_per_m2", src)
        _, captured = load_dag_module_with_optional_stubs()
        short_circuits = [t for t in captured["tasks"] if t.operator_type == "ShortCircuitOperator"]
        self.assertGreaterEqual(len(short_circuits), 1, "DAG must contain at least one ShortCircuitOperator for drift check")


# =====================================================================
# G9: Docker Compose & Headless Airflow Container (F13)
# =====================================================================
class TestTier1G9DockerAndAirflowContainer(unittest.TestCase):
    def test_49_docker_compose_has_clickhouse_ml_service_and_airflow(self):
        import yaml

        cfg = yaml.safe_load(DOCKER_COMPOSE_FILE.read_text(encoding="utf-8"))
        services = cfg.get("services", {})
        for svc in ("clickhouse", "ml_service", "airflow"):
            self.assertIn(svc, services, f"Missing service {svc} in docker-compose.yml")

    def test_50_docker_compose_airflow_exposes_8080_and_standalone(self):
        import yaml

        cfg = yaml.safe_load(DOCKER_COMPOSE_FILE.read_text(encoding="utf-8"))
        af = cfg["services"]["airflow"]
        ports_str = " ".join(str(p) for p in af.get("ports", []))
        self.assertIn("8080:8080", ports_str)
        cmd_str = " ".join(af.get("command", [])) if isinstance(af.get("command"), list) else str(af.get("command", ""))
        self.assertIn("standalone", cmd_str)

    def test_51_docker_compose_mounts_shared_data_and_models_volumes(self):
        raw = DOCKER_COMPOSE_FILE.read_text(encoding="utf-8")
        self.assertIn("./data", raw)
        self.assertIn("./ml_service/models", raw)
        self.assertIn("./pipeline/airflow/dags", raw)

    def test_52_airflow_dockerfile_installs_chromium_and_chromedriver(self):
        self.assertTrue(AIRFLOW_DOCKERFILE.exists(), f"Missing {AIRFLOW_DOCKERFILE}")
        content = AIRFLOW_DOCKERFILE.read_text(encoding="utf-8")
        self.assertIn("chromium", content.lower())
        self.assertIn("chromedriver", content.lower())
        self.assertIn("CHROME_BIN", content)

    def test_53_docker_compose_config_validates_with_cli(self):
        if shutil.which("docker") is None:
            self.skipTest("docker CLI not installed in PATH")
        proc = subprocess.run(
            ["docker", "compose", "-p", "geoestate", "config"],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(proc.returncode, 0, f"docker compose config failed: {proc.stderr}")

    def test_54_ml_service_dockerfile_exposes_8000(self):
        df_path = PROJECT_ROOT / "ml_service" / "Dockerfile"
        self.assertTrue(df_path.exists())
        content = df_path.read_text(encoding="utf-8")
        self.assertIn("8000", content)
        self.assertIn("uvicorn", content)


# =====================================================================
# G10: Web Dashboard R3/R2 Contracts, Build & Docs (F14, F15, F16, F17)
# =====================================================================
class TestTier1G10WebDashboardAndDocs(unittest.TestCase):
    def test_55_anomalies_radar_implements_archive_toggle_badge_actuality_and_chart(self):
        src = (WEB_DIR / "src" / "components" / "AnomaliesRadar.tsx").read_text(encoding="utf-8")
        self.assertIn("Показать архив", src)
        self.assertIn("СНЯТО / ПРОДАНО", src)
        self.assertIn("days_on_market", src)
        self.assertIn("Проверить актуальность", src)
        self.assertIn("price_history", src)
        self.assertIn("recharts", src)

    def test_56_h3_map_implements_liquidity_metric_and_slice_selector(self):
        src = (WEB_DIR / "src" / "components" / "H3Map.tsx").read_text(encoding="utf-8")
        self.assertIn("liquidity", src)
        self.assertIn("Все", src)
        self.assertIn("Только активные", src)
        self.assertIn("Архив проданных", src)

    def test_57_web_api_and_about_thesis_support_env_url_and_multicity_metrics(self):
        api_src = (WEB_DIR / "src" / "api.ts").read_text(encoding="utf-8")
        self.assertIn("VITE_API_BASE_URL", api_src)
        self.assertIn("check-actuality", api_src)
        self.assertIn("price-history", api_src)
        self.assertIn("slice", api_src)

        about_src = (WEB_DIR / "src" / "components" / "AboutThesis.tsx").read_text(encoding="utf-8")
        self.assertIn("modelInfo", about_src)
        self.assertIn("cities", about_src)

    def test_58_web_typescript_and_vite_build_succeeds(self):
        if shutil.which("npm") is None:
            self.skipTest("npm not installed")
        if not (WEB_DIR / "node_modules").exists():
            self.skipTest("web/node_modules not installed")
        proc = subprocess.run(
            ["npm", "run", "build"],
            cwd=str(WEB_DIR),
            capture_output=True,
            text=True,
            timeout=240,
        )
        self.assertEqual(proc.returncode, 0, f"Frontend build failed:\n{proc.stdout}\n{proc.stderr}")

    def test_59_audit_report_and_todo_updated(self):
        audit_report = PROJECT_ROOT / "AUDIT_REPORT.md"
        self.assertTrue(audit_report.exists() and audit_report.stat().st_size > 500, "Missing AUDIT_REPORT.md")
        todo = (PROJECT_ROOT / "TODO.md").read_text(encoding="utf-8")
        self.assertGreater(len(todo), 500)

    def test_60_thesis_latex_and_notebooks_exist(self):
        latex_dir = PROJECT_ROOT / "thesis" / "latex"
        notebooks_dir = PROJECT_ROOT / "notebooks"
        self.assertTrue(latex_dir.exists() and len(list(latex_dir.glob("*.tex"))) > 0)
        self.assertTrue(notebooks_dir.exists() and len(list(notebooks_dir.glob("*.ipynb"))) > 0)
