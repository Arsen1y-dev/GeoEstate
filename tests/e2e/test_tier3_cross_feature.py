"""Tier 3: Cross-Feature Pairwise Interaction E2E Tests (24 tests)."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.e2e.helpers import (
    DAG_FILE,
    DATA_GEO_OSM_DIR,
    PROJECT_ROOT,
    TARGET_CITIES,
    WEB_DIR,
    load_dag_module_with_optional_stubs,
    make_apartment_payload,
    make_synthetic_jsonl,
    open_api_client,
)


class TestTier3CrossFeatureInteractions(unittest.TestCase):
    def test_01_parser_schema_to_enricher_preserves_lifecycle_fields(self):
        from parser.schema import RealEstateOffer
        from pipeline.feature_engineering.enricher import enrich_dataset

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            jsonl_path = tmp_path / "offers.jsonl"
            offers = [
                RealEstateOffer(
                    offer_id="p1",
                    url="https://realty.yandex.ru/offer/p1/",
                    city="moscow",
                    price=14_000_000.0,
                    price_old=15_000_000.0,
                    price_change_pct=-6.67,
                    area_total=50.0,
                    rooms=2,
                    latitude=55.752,
                    longitude=37.615,
                    is_closed=True,
                    first_seen_at="2026-10-01T00:00:00+00:00",
                    last_checked_at="2026-10-12T00:00:00+00:00",
                    closed_at="2026-10-12T00:00:00+00:00",
                    days_on_market=11,
                    description="Панорамные окна, евроремонт",
                ),
                RealEstateOffer(
                    offer_id="p2",
                    url="https://realty.yandex.ru/offer/p2/",
                    city="moscow",
                    price=16_000_000.0,
                    area_total=55.0,
                    rooms=2,
                    latitude=55.754,
                    longitude=37.618,
                    is_closed=False,
                    first_seen_at="2026-10-10T00:00:00+00:00",
                    last_checked_at="2026-10-12T00:00:00+00:00",
                    days_on_market=2,
                    description="Тихий двор",
                ),
            ]
            with open(jsonl_path, "w", encoding="utf-8") as fh:
                for o in offers:
                    fh.write(json.dumps(o.model_dump(), ensure_ascii=False) + "\n")

            df = enrich_dataset(input_path=str(jsonl_path), city="moscow", output_dir=str(tmp_path / "out"))
            self.assertEqual(len(df), 2)
            closed_row = df[df["offer_id"] == "p1"].iloc[0]
            self.assertEqual(int(closed_row["is_closed"]), 1)
            self.assertEqual(int(closed_row["days_on_market"]), 11)
            self.assertAlmostEqual(float(closed_row["price_old"]), 15_000_000.0)

    def test_02_actuality_reconciler_to_enricher_and_h3_liquidity(self):
        from parser.actuality_checker import reconcile_links_actuality, run_priority_actuality_batch
        from pipeline.feature_engineering.enricher import enrich_dataset
        from pipeline.feature_engineering.spatial_metrics import SpatialMetricsEngine

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            details_path = make_synthetic_jsonl(tmp_path / "details.jsonl", city="moscow", n_active=4, n_closed=0)
            links_path = tmp_path / "yandex_links.txt"
            links_path.write_text(
                "https://realty.yandex.ru/offer/100000/\nhttps://realty.yandex.ru/offer/100001/\n",
                encoding="utf-8",
            )
            rec_res = reconcile_links_actuality("moscow", "yandex", dry_run=False, raw_dir=tmp_path)
            missing_set = set(rec_res["missing_offer_ids"])
            self.assertEqual(missing_set, {"100002", "100003"})
            run_priority_actuality_batch(
                "moscow",
                batch_size=10,
                dry_run=False,
                raw_dir=tmp_path,
                fetcher=lambda rec: (
                    {"status": "closed", "price": None, "check_method": "http"}
                    if rec["offer_id"] in missing_set
                    else {"status": "active", "price": rec["price"], "check_method": "http"}
                ),
            )
            df = enrich_dataset(input_path=str(details_path), city="moscow", output_dir=str(tmp_path / "out"))
            agg = SpatialMetricsEngine({}).aggregate_h3_statistics(df, h3_col="h3_res8", slice_type="all")
            self.assertEqual(int(agg["active_count"].sum()), 2)
            self.assertEqual(int(agg["closed_count"].sum()), 2)

    def test_03_osm_cache_to_spatial_metrics_engine_three_cities(self):
        import pandas as pd
        from pipeline.feature_engineering.spatial_metrics import SpatialMetricsEngine
        from tests.e2e.helpers import CITY_SAMPLE_COORDS

        for city in TARGET_CITIES:
            poi_data = {}
            for cat in ("metro", "schools", "parks", "malls", "healthcare"):
                p = DATA_GEO_OSM_DIR / f"{city}_{cat}.csv"
                if p.exists() and p.stat().st_size > 0:
                    poi_data[cat] = pd.read_csv(p)
            engine = SpatialMetricsEngine(poi_data)
            lat, lon = CITY_SAMPLE_COORDS[city]
            df = pd.DataFrame([{"latitude": lat, "longitude": lon}])
            df = engine.compute_poi_distances_and_counts(df, lat_col="latitude", lon_col="longitude")
            df = engine.compute_urban_quality_index(df)
            self.assertGreaterEqual(float(df.loc[0, "urban_quality_index"]), 0.0)

    def test_04_enricher_to_h3_slices_consistency(self):
        from pipeline.feature_engineering.enricher import enrich_dataset
        from pipeline.feature_engineering.spatial_metrics import SpatialMetricsEngine

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            jsonl_path = make_synthetic_jsonl(tmp_path / "saratov.jsonl", city="saratov", n_active=5, n_closed=3)
            df = enrich_dataset(input_path=str(jsonl_path), city="saratov", output_dir=str(tmp_path / "out"))
            sm = SpatialMetricsEngine({})
            all_df = sm.aggregate_h3_statistics(df, h3_col="h3_res8", slice_type="all")
            act_df = sm.aggregate_h3_statistics(df, h3_col="h3_res8", slice_type="active")
            cls_df = sm.aggregate_h3_statistics(df, h3_col="h3_res8", slice_type="closed")
            self.assertEqual(int(all_df["listings_count"].sum()), int(act_df["listings_count"].sum()) + int(cls_df["listings_count"].sum()))

    def test_05_enricher_output_accepted_by_clickhouse_loader_dry_run(self):
        from pipeline.feature_engineering.enricher import enrich_dataset
        from storage.clickhouse import loader

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            jsonl_path = make_synthetic_jsonl(tmp_path / "spb.jsonl", city="spb", n_active=3, n_closed=2)
            out_dir = tmp_path / "processed"
            enrich_dataset(input_path=str(jsonl_path), city="spb", output_dir=str(out_dir))
            enriched_csv = out_dir / "spb" / "enriched_listings.csv"
            self.assertTrue(enriched_csv.exists())
            n_list, n_hist = loader.load_enriched_listings(
                csv_path=enriched_csv,
                host="127.0.0.1",
                port=8123,
                database="real_estate",
                city="spb",
                dry_run=True,
            )
            self.assertEqual(n_list, 5)
            self.assertEqual(n_hist, 5)
            n_h3 = loader.load_h3_slices_from_listings(
                enriched_csv_path=enriched_csv,
                host="127.0.0.1",
                port=8123,
                database="real_estate",
                city="spb",
                dry_run=True,
            )
            self.assertGreater(n_h3, 0)
            proc = subprocess.run(
                [sys.executable, str(PROJECT_ROOT / "storage" / "clickhouse" / "loader.py"), "--city", "saratov", "--dry-run"],
                cwd=str(PROJECT_ROOT),
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_06_price_history_ddl_matches_loader_and_api_contract(self):
        ddl = (PROJECT_ROOT / "storage" / "clickhouse" / "init_db.sql").read_text(encoding="utf-8")
        for col in ("offer_id", "city", "source", "price", "is_closed", "checked_at"):
            self.assertIn(col, ddl)
        with open_api_client() as client:
            r = client.get("/api/v1/price-history/test_offer?city=moscow")
            self.assertEqual(r.status_code, 200)
            body = r.json()
            self.assertIn("history", body)

    def test_07_enriched_dataset_closed_rows_preserved_in_ml_pipeline(self):
        import pandas as pd
        from tests.e2e.helpers import DATA_PROCESSED_DIR

        for city in TARGET_CITIES:
            p = DATA_PROCESSED_DIR / city / "enriched_listings.csv"
            df = pd.read_csv(p, low_memory=False)
            self.assertIn("is_closed", df.columns, f"Missing is_closed in {p}")
            self.assertGreater(len(df), 100)

    def test_08_trainer_metadata_matches_api_model_info_three_cities(self):
        with open_api_client() as client:
            resp = client.get("/api/v1/model-info?city=moscow")
            self.assertEqual(resp.status_code, 200)
            info = resp.json()
            cities_map = info.get("cities", {})
            for city in TARGET_CITIES:
                self.assertIn(city, cities_map)
                meta_path = PROJECT_ROOT / "ml_service" / "models" / f"evaluation_metrics_{city}.json"
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                self.assertEqual(cities_map[city]["n_train_samples"], meta["n_train_samples"])
                self.assertEqual(cities_map[city]["features_count"], meta["features_count"])
                self.assertEqual(cities_map[city]["closed_count"], meta["closed_count"])

    def test_09_trainer_anomalies_feed_api_anomalies_per_city(self):
        with open_api_client() as client:
            for city in TARGET_CITIES:
                resp = client.get(f"/api/v1/anomalies?limit=5&min_undervalued_pct=10.0&city={city}&include_closed=true")
                self.assertEqual(resp.status_code, 200)
                data = resp.json()
                for item in data["items"]:
                    self.assertEqual(item.get("city", city), city)
                    self.assertGreaterEqual(item["undervalued_pct"], 10.0)

    def test_10_api_h3_slices_all_equals_active_plus_closed_counts(self):
        with open_api_client() as client:
            for city in TARGET_CITIES:
                r_all = client.get(f"/api/v1/h3-layers?resolution=8&min_listings=1&city={city}&slice=all")
                r_act = client.get(f"/api/v1/h3-layers?resolution=8&min_listings=1&city={city}&slice=active")
                r_cls = client.get(f"/api/v1/h3-layers?resolution=8&min_listings=1&city={city}&slice=closed")
                self.assertEqual(r_all.status_code, 200)
                self.assertEqual(r_act.status_code, 200)
                self.assertEqual(r_cls.status_code, 200)
                total_all = sum(f["properties"]["listings_count"] for f in r_all.json()["features"])
                total_act = sum(f["properties"]["listings_count"] for f in r_act.json()["features"])
                total_cls = sum(f["properties"]["listings_count"] for f in r_cls.json()["features"])
                self.assertEqual(total_all, total_act + total_cls, f"Slice mismatch for {city}")

    def test_11_api_predict_and_explain_price_consistency(self):
        with open_api_client() as client:
            payload = make_apartment_payload(city="spb")
            p_resp = client.post("/api/v1/predict", json=payload)
            e_resp = client.post("/api/v1/explain", json=payload)
            self.assertEqual(p_resp.status_code, 200)
            self.assertEqual(e_resp.status_code, 200)
            p_price = p_resp.json()["predicted_price"]
            e_price = e_resp.json()["predicted_price"]
            self.assertAlmostEqual(p_price, e_price, delta=max(1.0, p_price * 0.01))

    def test_12_api_predict_nlp_description_extraction_affects_output(self):
        with open_api_client() as client:
            plain = make_apartment_payload(city="moscow", description="Обычная квартира.")
            rich = make_apartment_payload(
                city="moscow",
                description="Панорамные окна в пол, вид на парк, мастер-спальня с гардеробной, дизайнерский ремонт, консьерж.",
            )
            r_plain = client.post("/api/v1/predict", json=plain).json()
            r_rich = client.post("/api/v1/predict", json=rich).json()
            self.assertGreater(len(r_rich["nlp_extracted_tags"]), len(r_plain["nlp_extracted_tags"]))
            self.assertIn("nlp_view_panoramic", r_rich["nlp_extracted_tags"])

    def test_13_api_anomalies_offer_resolves_in_price_history_endpoint(self):
        with open_api_client() as client:
            anom = client.get("/api/v1/anomalies?limit=3&min_undervalued_pct=10.0&city=moscow&include_closed=true").json()
            if not anom["items"]:
                self.skipTest("No anomaly items returned")
            oid = anom["items"][0]["offer_id"]
            hist = client.get(f"/api/v1/price-history/{oid}?city=moscow")
            self.assertEqual(hist.status_code, 200)
            self.assertEqual(hist.json()["offer_id"], oid)

    def test_14_api_anomalies_offer_accepts_live_check_actuality(self):
        with open_api_client() as client:
            anom = client.get("/api/v1/anomalies?limit=3&min_undervalued_pct=10.0&city=saratov&include_closed=true").json()
            if not anom["items"]:
                self.skipTest("No Saratov anomaly items")
            item = anom["items"][0]
            r = client.post(
                "/api/v1/check-actuality",
                json={"offer_id": item["offer_id"], "city": "saratov", "url": item.get("url") or ""},
            )
            self.assertEqual(r.status_code, 200)
            body = r.json()
            self.assertEqual(body["offer_id"], item["offer_id"])
            self.assertIn("last_checked_at", body)

    def test_15_api_check_actuality_and_price_history_consistency(self):
        with open_api_client() as client:
            anom = client.get("/api/v1/anomalies?limit=1&min_undervalued_pct=5.0&city=moscow&include_closed=true").json()
            if not anom["items"]:
                self.skipTest("No Moscow anomaly items")
            oid = anom["items"][0]["offer_id"]
            act = client.post("/api/v1/check-actuality", json={"offer_id": oid, "city": "moscow"}).json()
            hist = client.get(f"/api/v1/price-history/{oid}?city=moscow").json()
            self.assertIsInstance(act["price_history"], list)
            self.assertIsInstance(hist["history"], list)

    def test_16_api_reload_preserves_three_city_serving(self):
        with open_api_client() as client:
            r_reload = client.post("/api/v1/reload")
            self.assertEqual(r_reload.status_code, 200)
            r_health = client.get("/health")
            self.assertEqual(r_health.status_code, 200)
            self.assertEqual(r_health.json()["status"], "healthy")
            for city in TARGET_CITIES:
                r_pred = client.post("/api/v1/predict", json=make_apartment_payload(city=city))
                self.assertEqual(r_pred.status_code, 200)

    def test_17_airflow_dag_validates_raw_data_via_audit_inspector(self):
        mod, _ = load_dag_module_with_optional_stubs()
        fn = getattr(mod, "task_validate_raw_data")
        with tempfile.TemporaryDirectory() as tmp:
            jsonl_path = make_synthetic_jsonl(Path(tmp) / "details.jsonl", city="moscow", n_active=3, n_closed=1)
            res = fn(city="moscow", raw_path=str(jsonl_path))
            self.assertTrue(res)

    def test_18_airflow_dag_wires_actuality_checker_module(self):
        src = DAG_FILE.read_text(encoding="utf-8")
        self.assertIn("actuality_checker", src)

    def test_19_airflow_dag_city_taskgroups_wire_enrich_and_clickhouse(self):
        _, captured = load_dag_module_with_optional_stubs()
        task_ids = [t.task_id for t in captured["tasks"]]
        for city in TARGET_CITIES:
            city_tasks = [tid for tid in task_ids if city in tid]
            self.assertGreaterEqual(len(city_tasks), 3, f"Expected multi-step TaskGroup for {city}, found {city_tasks}")

    def test_20_airflow_dag_edges_connect_drift_shortcircuit_to_retrain_and_reload(self):
        _, captured = load_dag_module_with_optional_stubs()
        edges_str = " ".join(f"{a}->{b}" for a, b in captured["edges"])
        self.assertGreater(len(captured["edges"]), 0)
        src = DAG_FILE.read_text(encoding="utf-8")
        self.assertIn("ml_service.trainer", src)
        self.assertIn("http://ml_service:8000/api/v1/reload", src)
        self.assertTrue("drift" in edges_str.lower() or "retrain" in edges_str.lower())

    def test_21_api_anomalies_contract_matches_web_typescript_interface(self):
        types_src = (WEB_DIR / "src" / "types.ts").read_text(encoding="utf-8")
        with open_api_client() as client:
            data = client.get("/api/v1/anomalies?limit=2&min_undervalued_pct=10.0&city=moscow&include_closed=true").json()
            for key in ("total_found", "active_count", "closed_count", "items"):
                self.assertIn(key, data)
                self.assertIn(key, types_src)
            if data["items"]:
                for item_key in ("offer_id", "is_closed", "days_on_market", "price_history", "first_seen_at", "last_checked_at"):
                    self.assertIn(item_key, data["items"][0])
                    self.assertIn(item_key, types_src)

    def test_22_api_h3_layers_contract_matches_web_h3map_interface(self):
        types_src = (WEB_DIR / "src" / "types.ts").read_text(encoding="utf-8")
        with open_api_client() as client:
            data = client.get("/api/v1/h3-layers?resolution=8&min_listings=1&city=moscow&slice=all").json()
            self.assertTrue(data["features"])
            props = data["features"][0]["properties"]
            for prop_key in ("h3_index", "listings_count", "active_count", "closed_count", "liquidity_pct", "median_days_on_market"):
                self.assertIn(prop_key, props)
                self.assertIn(prop_key, types_src)

    def test_23_api_model_info_contract_matches_web_about_thesis(self):
        types_src = (WEB_DIR / "src" / "types.ts").read_text(encoding="utf-8")
        with open_api_client() as client:
            info = client.get("/api/v1/model-info?city=moscow").json()
            self.assertIn("cities", info)
            self.assertIn("cities?", types_src)
            for city in TARGET_CITIES:
                c = info["cities"][city]
                for key in ("n_train_samples", "metrics"):
                    self.assertIn(key, c)
                    self.assertIn(key, types_src)

    def test_24_api_cors_headers_allow_web_dashboard_origin(self):
        with open_api_client() as client:
            resp = client.get("/health", headers={"Origin": "http://localhost:5173"})
            self.assertEqual(resp.status_code, 200)
            self.assertIn("access-control-allow-origin", {k.lower(): v for k, v in resp.headers.items()})
