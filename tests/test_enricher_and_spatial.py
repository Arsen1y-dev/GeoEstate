import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from pipeline.feature_engineering.enricher import (
    _load_jsonl_defensively,
    enrich_dataset,
    resolve_default_input_path,
)
from pipeline.feature_engineering.nlp_extractor import (
    DOMAIN_PATTERNS,
    NLPExtractor,
    build_unified_text_series,
)
from pipeline.feature_engineering.osm_fetcher import CITY_BBOXES, POI_QUERIES
from pipeline.feature_engineering.spatial_metrics import SpatialMetricsEngine


class TestOSMAndSpatialMetrics(unittest.TestCase):
    def test_osm_agglomeration_bboxes_and_nwr_queries(self):
        # Moscow covers Khimki (55.89, 37.43) and Podolsk (55.43, 37.55)
        s, w, n, e = CITY_BBOXES["moscow"]
        self.assertTrue(s <= 55.43 <= n and w <= 37.43 <= e)
        # SPb covers Murino (60.05, 30.44) and Pushkin (59.71, 30.40)
        s, w, n, e = CITY_BBOXES["spb"]
        self.assertTrue(s <= 59.71 <= n and w <= 30.40 <= e)
        self.assertTrue(s <= 60.05 <= n and w <= 30.44 <= e)
        # Saratov covers Engels (51.48, 46.12)
        s, w, n, e = CITY_BBOXES["saratov"]
        self.assertTrue(s <= 51.48 <= n and w <= 46.12 <= e)

        for cat in ("schools", "parks", "malls", "healthcare"):
            self.assertIn("nwr[", POI_QUERIES[cat])

    def test_aggregate_h3_statistics_liquidity_and_slices(self):
        poi = {"schools": pd.DataFrame([{"lat": 55.75, "lon": 37.62}])}
        engine = SpatialMetricsEngine(poi)

        # Two listings in same hex (identical coords) + 1 active listing in another hex
        df = pd.DataFrame(
            [
                {
                    "offer_id": "1",
                    "latitude": 55.751,
                    "longitude": 37.618,
                    "price_per_m2": 300_000.0,
                    "is_closed": 0,
                    "days_on_market": 10,
                    "urban_quality_index": 80.0,
                },
                {
                    "offer_id": "2",
                    "latitude": 55.751,
                    "longitude": 37.618,
                    "price_per_m2": 350_000.0,
                    "is_closed": 1,
                    "days_on_market": 30,
                    "urban_quality_index": 80.0,
                },
                {
                    "offer_id": "3",
                    "latitude": 55.751,
                    "longitude": 37.618,
                    "price_per_m2": 400_000.0,
                    "is_closed": 1,
                    "days_on_market": 50,
                    "urban_quality_index": 80.0,
                },
                {
                    "offer_id": "4",
                    "latitude": 55.820,
                    "longitude": 37.650,
                    "price_per_m2": 200_000.0,
                    "is_closed": 0,
                    "days_on_market": 5,
                    "urban_quality_index": 60.0,
                },
            ]
        )
        df = engine.assign_h3_indices(df, lat_col="latitude", lon_col="longitude", resolutions=(8, 9))
        hex_shared = df.loc[0, "h3_res8"]
        hex_active_only = df.loc[3, "h3_res8"]
        self.assertNotEqual(hex_shared, hex_active_only)

        # Slice: all
        res_all = engine.aggregate_h3_statistics(df, resolution=8, slice_type="all")
        row_shared = res_all[res_all["h3_res8"] == hex_shared].iloc[0]
        self.assertEqual(int(row_shared["listings_count"]), 3)
        self.assertEqual(int(row_shared["active_count"]), 1)
        self.assertEqual(int(row_shared["closed_count"]), 2)
        self.assertAlmostEqual(float(row_shared["liquidity_pct"]), 66.67, places=2)
        self.assertAlmostEqual(float(row_shared["price_per_m2_median"]), 350_000.0)
        self.assertAlmostEqual(float(row_shared["median_days_on_market"]), 30.0)
        self.assertAlmostEqual(float(row_shared["avg_days_on_market"]), 30.0)
        self.assertEqual(row_shared["slice_type"], "all")

        # Slice: active (only active listings counted in listings_count & price median, liquidity_pct preserved!)
        res_active = engine.aggregate_h3_statistics(df, resolution=8, slice_type="active")
        self.assertEqual(len(res_active), 2)
        row_shared_act = res_active[res_active["h3_res8"] == hex_shared].iloc[0]
        self.assertEqual(int(row_shared_act["listings_count"]), 1)
        self.assertEqual(int(row_shared_act["active_count"]), 1)
        self.assertEqual(int(row_shared_act["closed_count"]), 2)
        self.assertAlmostEqual(float(row_shared_act["liquidity_pct"]), 66.67, places=2)
        self.assertAlmostEqual(float(row_shared_act["price_per_m2_median"]), 300_000.0)
        self.assertEqual(row_shared_act["slice_type"], "active")

        # Slice: closed (only hexes with closed listings appear)
        res_closed = engine.aggregate_h3_statistics(df, resolution=8, slice_type="closed")
        self.assertEqual(len(res_closed), 1)
        row_shared_cls = res_closed.iloc[0]
        self.assertEqual(row_shared_cls["h3_res8"], hex_shared)
        self.assertEqual(int(row_shared_cls["listings_count"]), 2)
        self.assertAlmostEqual(float(row_shared_cls["price_per_m2_median"]), 375_000.0)
        self.assertAlmostEqual(float(row_shared_cls["median_days_on_market"]), 40.0)
        self.assertEqual(row_shared_cls["slice_type"], "closed")

        with self.assertRaises(ValueError):
            engine.aggregate_h3_statistics(df, resolution=8, slice_type="invalid")


class TestEnricherAndNLP(unittest.TestCase):
    def test_resolve_default_input_path_uses_raw_not_legacy(self):
        for city in ("moscow", "spb", "saratov"):
            resolved = resolve_default_input_path(city, "auto")
            self.assertTrue(
                resolved.startswith(os.path.join("data", "raw", city)),
                f"Expected raw path for {city}, got {resolved}",
            )
            self.assertNotIn("legacy", resolved)

    def test_defensive_jsonl_loader_skips_corrupted_line(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            p = Path(tmpdir) / "details.jsonl"
            p.write_text(
                '{"offer_id": "1", "price": 10000000}\n'
                '{"offer_id": "2", "price": 12000000}\n'
                '{"offer_id": "3", "price": ',  # simulated partial trailing write
                encoding="utf-8",
            )
            df = _load_jsonl_defensively(str(p))
            self.assertEqual(len(df), 2)
            self.assertEqual(list(df["offer_id"]), ["1", "2"])

    def test_nlp_city_aware_text_and_regex_features(self):
        df = pd.DataFrame(
            [
                {"offer_id": "1", "city": "spb", "title": "", "description": ""},
                {
                    "offer_id": "2",
                    "city": "saratov",
                    "title": "Просторная 2-к квартира",
                    "description": "Дизайнерский ремонт, панорамное остекление, консьерж, свободная продажа.",
                },
            ]
        )
        texts = build_unified_text_series(df, city="spb")
        self.assertEqual(texts.iloc[0], "Квартира в Санкт-Петербурге")
        self.assertNotIn("Москве", texts.iloc[0])

        flags = NLPExtractor.extract_regex_features(texts)
        self.assertEqual(set(flags.columns), set(DOMAIN_PATTERNS.keys()))
        self.assertEqual(int(flags.loc[1, "nlp_view_panoramic"]), 1)
        self.assertEqual(int(flags.loc[1, "nlp_renov_designer_luxury"]), 1)
        self.assertEqual(int(flags.loc[1, "nlp_security_concierge"]), 1)
        self.assertEqual(int(flags.loc[1, "nlp_deal_free_sale"]), 1)

    def test_enrich_dataset_dedup_lifecycle_backfill_and_derived_columns(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            raw_file = tmp_path / "details.jsonl"
            out_dir = tmp_path / "processed"

            records = [
                # Duplicate cian offer (older active)
                {
                    "offer_id": "c_100",
                    "source": "cian",
                    "city": "spb",
                    "url": "https://spb.cian.ru/sale/flat/100/",
                    "title": "1-к кв",
                    "address": "Невский проспект, 1",
                    "price": 12_000_000.0,
                    "price_old": 13_000_000.0,
                    "area_total": 40.0,
                    "rooms": 1,
                    "floor": 1,
                    "floors_total": 10,
                    "building_year": 2016,
                    "renovation": "Евроремонт",
                    "bathroom_type": "раздельный",
                    "windows_view": "во двор",
                    "building_type": "монолитный",
                    "yard_type": "закрытая территория",
                    "parking_type": "подземная",
                    "deal_type": "прямая продажа",
                    "sale_method": "свободная продажа",
                    "elevator_passenger_count": 1,
                    "elevator_cargo_count": 1,
                    "latitude": 59.934,
                    "longitude": 30.335,
                    "is_closed": False,
                    "parsed_at": "2026-11-18T10:00:00+00:00",
                    "completeness_score": 0.7,
                },
                # Newer cian duplicate (closed, with first_seen_at -> 5 days on market)
                {
                    "offer_id": "c_100",
                    "source": "cian",
                    "city": "spb",
                    "url": "https://spb.cian.ru/sale/flat/100/",
                    "title": "1-к кв",
                    "address": "Невский проспект, 1",
                    "price": 11_700_000.0,
                    "price_old": 12_000_000.0,
                    "area_total": 40.0,
                    "rooms": 1,
                    "floor": 1,
                    "floors_total": 10,
                    "building_year": 2016,
                    "renovation": "Евроремонт",
                    "bathroom_type": "раздельный",
                    "windows_view": "во двор",
                    "building_type": "монолитный",
                    "yard_type": "закрытая территория",
                    "parking_type": "подземная",
                    "deal_type": "прямая продажа",
                    "sale_method": "свободная продажа",
                    "elevator_passenger_count": 1,
                    "elevator_cargo_count": 1,
                    "latitude": 59.934,
                    "longitude": 30.335,
                    "is_closed": True,
                    "first_seen_at": "2026-11-18T10:00:00+00:00",
                    "last_checked_at": "2026-11-23T10:00:00+00:00",
                    "parsed_at": "2026-11-23T10:00:00+00:00",
                    "completeness_score": 0.9,
                },
                # Active yandex offer without first_seen_at (should backfill from parsed_at)
                {
                    "offer_id": "y_200",
                    "source": "yandex",
                    "city": "spb",
                    "url": "https://realty.yandex.ru/offer/200/",
                    "title": "Студия у парка",
                    "description": "Вид на парк, окна на улицу, косметический ремонт.",
                    "address": "Московский проспект, 10",
                    "price": 8_000_000.0,
                    "area_total": 25.0,
                    "rooms": 0,
                    "floor": 9,
                    "floors_total": 9,
                    "building_year": 1986,
                    "renovation": "косметический ремонт",
                    "bathroom_type": "совмещенный",
                    "windows_view": "на улицу",
                    "building_type": "панельный",
                    "latitude": 59.920,
                    "longitude": 30.318,
                    "is_closed": False,
                    "parsed_at": "2026-11-20T12:00:00+00:00",
                },
            ]
            with open(raw_file, "w", encoding="utf-8") as f:
                for rec in records:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")

            dummy_poi = {
                cat: pd.DataFrame([{"lat": 59.934, "lon": 30.335}])
                for cat in ("metro", "schools", "parks", "malls", "healthcare")
            }

            with patch(
                "pipeline.feature_engineering.enricher.OSMCollector.fetch_all_for_city",
                return_value=dummy_poi,
            ):
                df_out = enrich_dataset(
                    input_path=str(raw_file),
                    city="spb",
                    output_dir=str(out_dir),
                    force_osm_refresh=False,
                )

            # Deduplicated 3 -> 2, closed row retained!
            self.assertEqual(len(df_out), 2)
            self.assertEqual(int((df_out["is_closed"] == 1).sum()), 1)

            row_c = df_out[df_out["offer_id"] == "c_100"].iloc[0]
            self.assertEqual(int(row_c["is_closed"]), 1)
            self.assertEqual(int(row_c["days_on_market"]), 5)
            self.assertAlmostEqual(float(row_c["price_change_pct"]), -2.5, places=2)
            self.assertEqual(int(row_c["building_age"]), 10)
            self.assertAlmostEqual(float(row_c["floor_relative"]), 0.1, places=3)
            self.assertEqual(int(row_c["is_first_floor"]), 1)
            self.assertEqual(int(row_c["is_last_floor"]), 0)
            self.assertEqual(int(row_c["has_passenger_elevator"]), 1)
            self.assertEqual(int(row_c["has_freight_elevator"]), 1)
            self.assertEqual(int(row_c["bathroom_separate"]), 1)
            self.assertEqual(int(row_c["windows_yard"]), 1)
            self.assertEqual(int(row_c["renovation_euro"]), 1)
            self.assertEqual(int(row_c["building_monolith"]), 1)
            self.assertEqual(int(row_c["yard_closed"]), 1)
            self.assertEqual(int(row_c["parking_underground"]), 1)
            self.assertEqual(int(row_c["deal_direct"]), 1)
            self.assertEqual(int(row_c["sale_free"]), 1)

            row_y = df_out[df_out["offer_id"] == "y_200"].iloc[0]
            self.assertEqual(int(row_y["is_closed"]), 0)
            self.assertEqual(str(row_y["first_seen_at"]), "2026-11-20T12:00:00+00:00")
            self.assertEqual(int(row_y["days_on_market"]), 0)
            self.assertEqual(int(row_y["is_last_floor"]), 1)
            self.assertEqual(int(row_y["windows_street"]), 1)
            self.assertEqual(int(row_y["renovation_cosmetic"]), 1)
            self.assertEqual(int(row_y["building_panel"]), 1)
            self.assertEqual(int(row_y["nlp_view_park"]), 1)

            # Verify expected spatial & H3 outputs
            for col in (
                "h3_res8",
                "h3_res9",
                "dist_center_km",
                "dist_metro_m",
                "count_metro_1000m",
                "dist_school_m",
                "count_schools_1000m",
                "dist_park_m",
                "count_parks_1000m",
                "dist_mall_m",
                "count_malls_1000m",
                "dist_clinic_m",
                "count_clinics_1000m",
                "urban_quality_index",
            ):
                self.assertIn(col, df_out.columns)

            h3_8 = pd.read_csv(out_dir / "spb" / "h3_res8_analytics.csv")
            self.assertIn("liquidity_pct", h3_8.columns)
            self.assertIn("active_count", h3_8.columns)
            self.assertIn("closed_count", h3_8.columns)
            self.assertIn("slice_type", h3_8.columns)

    def test_osm_collector_parses_way_and_relation_centers(self):
        from unittest.mock import MagicMock
        from pipeline.feature_engineering.osm_fetcher import OSMCollector

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "elements": [
                {
                    "type": "node",
                    "id": 101,
                    "lat": 59.93,
                    "lon": 30.33,
                    "tags": {"leisure": "park", "name": "Node Park"},
                },
                {
                    "type": "way",
                    "id": 202,
                    "center": {"lat": 59.94, "lon": 30.34},
                    "tags": {"leisure": "park", "name": "Way Park"},
                },
                {
                    "type": "relation",
                    "id": 303,
                    "center": {"lat": 59.95, "lon": 30.35},
                    "tags": {"leisure": "park", "name": "Relation Park"},
                },
            ]
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            collector = OSMCollector(cache_dir=tmpdir)
            with patch("pipeline.feature_engineering.osm_fetcher.requests.post", return_value=mock_resp):
                df = collector.fetch_poi("spb", "parks", force_refresh=True)

            self.assertEqual(len(df), 3)
            self.assertEqual(set(df["osm_id"]), {"node_101", "way_202", "relation_303"})
            self.assertEqual(collector.last_fetch_sources["spb_parks"], "real_overpass")

    def test_saratov_enrichment_without_metro_and_res7_on_the_fly(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            raw_file = tmp_path / "details.jsonl"
            out_dir = tmp_path / "processed"
            raw_file.write_text(
                json.dumps(
                    {
                        "offer_id": "sar_1",
                        "source": "yandex",
                        "city": "saratov",
                        "url": "https://realty.yandex.ru/offer/1/",
                        "title": "2-к в центре Саратова",
                        "address": "ул. Волжская, 5",
                        "price": 4_500_000.0,
                        "area_total": 50.0,
                        "rooms": 2,
                        "floor": 3,
                        "floors_total": 5,
                        "building_year": 1990,
                        "latitude": 51.533,
                        "longitude": 46.034,
                        "is_closed": True,
                        "parsed_at": "2026-11-20T10:00:00+00:00",
                    },
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )
            dummy_poi = {
                cat: pd.DataFrame([{"lat": 51.533, "lon": 46.034}])
                for cat in ("schools", "parks", "malls", "healthcare")
            }
            with patch(
                "pipeline.feature_engineering.enricher.OSMCollector.fetch_all_for_city",
                return_value=dummy_poi,
            ):
                df_out = enrich_dataset(
                    input_path=str(raw_file),
                    city="saratov",
                    output_dir=str(out_dir),
                )

            self.assertEqual(len(df_out), 1)
            self.assertEqual(int(df_out.loc[0, "is_closed"]), 1)
            self.assertNotIn("dist_metro_m", df_out.columns)
            self.assertIn("urban_quality_index", df_out.columns)
            self.assertGreater(float(df_out.loc[0, "urban_quality_index"]), 0.0)

            # Check on-the-fly res 7 aggregation
            engine = SpatialMetricsEngine(dummy_poi)
            df_no_res7 = df_out.drop(columns=["h3_res7"])
            res7 = engine.aggregate_h3_statistics(df_no_res7, resolution=7, slice_type="all")
            self.assertEqual(len(res7), 1)
            self.assertIn("h3_res7", res7.columns)
            self.assertAlmostEqual(float(res7.loc[0, "liquidity_pct"]), 100.0)


if __name__ == "__main__":
    unittest.main()
