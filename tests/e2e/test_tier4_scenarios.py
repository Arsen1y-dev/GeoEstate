"""Tier 4: Real-World End-to-End Application Scenarios (14 scenarios)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.e2e.helpers import (
    DATA_PROCESSED_DIR,
    DATA_RAW_DIR,
    PROJECT_ROOT,
    TARGET_CITIES,
    WEB_DIR,
    get_airflow_basic_auth,
    http_json,
    is_live_docker_enabled,
    load_dag_module_with_optional_stubs,
    make_apartment_payload,
    make_synthetic_jsonl,
    open_api_client,
    probe_http_endpoint,
)


class TestTier4RealWorldScenarios(unittest.TestCase):
    def test_01_moscow_investor_radar_archive_actuality_and_xai_workflow(self):
        with open_api_client() as client:
            # Step 1: Default investor screen hides closed/sold apartments
            active_resp = client.get("/api/v1/anomalies?limit=50&min_undervalued_pct=15.0&city=moscow&include_closed=false")
            self.assertEqual(active_resp.status_code, 200)
            active_data = active_resp.json()
            self.assertTrue(all(not item["is_closed"] for item in active_data["items"]))

            # Step 2: Investor clicks "Показать архив"
            all_resp = client.get("/api/v1/anomalies?limit=100&min_undervalued_pct=15.0&city=moscow&include_closed=true")
            self.assertEqual(all_resp.status_code, 200)
            all_data = all_resp.json()
            self.assertGreaterEqual(all_data["total_found"], active_data["total_found"])
            self.assertIn("closed_count", all_data)

            # Step 3: Pick an anomaly, inspect price history, trigger live actuality check, and explain valuation
            if all_data["items"]:
                lot = all_data["items"][0]
                hist = client.get(f"/api/v1/price-history/{lot['offer_id']}?city=moscow")
                self.assertEqual(hist.status_code, 200)
                act = client.post("/api/v1/check-actuality", json={"offer_id": lot["offer_id"], "city": "moscow", "url": lot.get("url") or ""})
                self.assertEqual(act.status_code, 200)
                if lot.get("latitude") and lot.get("longitude"):
                    exp = client.post(
                        "/api/v1/explain",
                        json=make_apartment_payload(
                            city="moscow",
                            rooms=max(0, int(lot["rooms"])),
                            area_total=max(10.0, float(lot["area_total"])),
                            latitude=float(lot["latitude"]),
                            longitude=float(lot["longitude"]),
                        ),
                    )
                    self.assertEqual(exp.status_code, 200)
                    self.assertGreater(len(exp.json()["shap_contributions"]), 0)

    def test_02_spb_investor_valuation_anomalies_and_h3_workflow(self):
        with open_api_client() as client:
            pred = client.post("/api/v1/predict", json=make_apartment_payload(city="spb"))
            self.assertEqual(pred.status_code, 200)
            p_data = pred.json()
            self.assertGreater(p_data["predicted_price"], 3_000_000)

            exp = client.post("/api/v1/explain", json=make_apartment_payload(city="spb"))
            self.assertEqual(exp.status_code, 200)

            anom = client.get("/api/v1/anomalies?limit=20&min_undervalued_pct=10.0&city=spb&include_closed=true")
            self.assertEqual(anom.status_code, 200)

            h3_r8 = client.get("/api/v1/h3-layers?resolution=8&min_listings=1&city=spb&slice=all")
            h3_r9 = client.get("/api/v1/h3-layers?resolution=9&min_listings=1&city=spb&slice=all")
            self.assertEqual(h3_r8.status_code, 200)
            self.assertEqual(h3_r9.status_code, 200)
            self.assertGreater(len(h3_r8.json()["features"]), 0)
            self.assertGreater(len(h3_r9.json()["features"]), 0)

    def test_03_saratov_no_metro_investor_full_workflow(self):
        with open_api_client() as client:
            pred = client.post("/api/v1/predict", json=make_apartment_payload(city="saratov"))
            self.assertEqual(pred.status_code, 200)
            p_data = pred.json()
            self.assertGreater(p_data["predicted_price"], 1_000_000)
            self.assertLess(p_data["predicted_price"], 20_000_000)

            exp = client.post("/api/v1/explain", json=make_apartment_payload(city="saratov"))
            self.assertEqual(exp.status_code, 200)

            anom = client.get("/api/v1/anomalies?limit=20&min_undervalued_pct=10.0&city=saratov&include_closed=true")
            self.assertEqual(anom.status_code, 200)

            h3_res = client.get("/api/v1/h3-layers?resolution=8&min_listings=1&city=saratov&slice=all")
            self.assertEqual(h3_res.status_code, 200)
            self.assertGreater(len(h3_res.json()["features"]), 0)

    def test_04_analyst_h3_liquidity_slicing_across_three_cities(self):
        with open_api_client() as client:
            for city in TARGET_CITIES:
                for slice_name in ("all", "active", "closed"):
                    resp = client.get(f"/api/v1/h3-layers?resolution=8&min_listings=1&city={city}&slice={slice_name}")
                    self.assertEqual(resp.status_code, 200, f"{city}/{slice_name} failed")
                    feats = resp.json()["features"]
                    for feat in feats[:20]:
                        props = feat["properties"]
                        self.assertGreaterEqual(props["liquidity_pct"], 0.0)
                        self.assertLessEqual(props["liquidity_pct"], 100.0)
                        self.assertGreaterEqual(props["median_days_on_market"], 0.0)

    def test_05_end_to_end_synthetic_lifecycle_etl_pipeline(self):
        from parser.actuality_checker import reconcile_links_actuality, run_priority_actuality_batch
        from parser.audit_inspector import AuditInspector
        from parser.schema import RealEstateOffer
        from pipeline.feature_engineering.enricher import enrich_dataset
        from pipeline.feature_engineering.spatial_metrics import SpatialMetricsEngine
        from storage.clickhouse import loader

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            details_path = make_synthetic_jsonl(tmp_path / "details.jsonl", city="moscow", n_active=6, n_closed=1)
            links_path = tmp_path / "yandex_links.txt"
            # Keep only first 4 links active -> 2 newly closed + 1 previously closed = 3 closed, 4 active
            links_path.write_text(
                "\n".join(f"https://realty.yandex.ru/offer/{100000 + i}/" for i in range(4)),
                encoding="utf-8",
            )
            # 1. Reconcile actuality & run priority actuality batch
            rec_res = reconcile_links_actuality("moscow", "yandex", dry_run=False, raw_dir=tmp_path)
            missing_set = set(rec_res["missing_offer_ids"])
            self.assertEqual(missing_set, {"100004", "100005"})
            batch_res = run_priority_actuality_batch(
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
            self.assertEqual(batch_res["closed_count"], 2)

            # 2. Validate via AuditInspector
            records = [json.loads(l) for l in details_path.read_text(encoding="utf-8").splitlines() if l.strip()]
            offers = [RealEstateOffer(**{k: v for k, v in r.items() if k in RealEstateOffer.model_fields}) for r in records]
            rep = AuditInspector.inspect(offers)
            self.assertEqual(rep.total_offers, 7)

            # 3. Enrich with H3/OSM/NLP
            out_dir = tmp_path / "processed"
            df = enrich_dataset(input_path=str(details_path), city="moscow", output_dir=str(out_dir))
            self.assertEqual(len(df), 7)
            self.assertEqual(int(df["is_closed"].astype(int).sum()), 3)

            # 4. Aggregate H3 liquidity
            agg = SpatialMetricsEngine({}).aggregate_h3_statistics(df, h3_col="h3_res8", slice_type="all")
            self.assertEqual(int(agg["active_count"].sum()), 4)
            self.assertEqual(int(agg["closed_count"].sum()), 3)

            # 5. ClickHouse loader dry-run (enriched listings + H3 slices + price_history + CLI)
            enriched_csv = out_dir / "moscow" / "enriched_listings.csv"
            n_list, n_hist = loader.load_enriched_listings(
                csv_path=enriched_csv,
                host="127.0.0.1",
                port=8123,
                database="real_estate",
                city="moscow",
                dry_run=True,
            )
            self.assertEqual(n_list, 7)
            self.assertEqual(n_hist, 7)
            n_h3 = loader.load_h3_slices_from_listings(
                enriched_csv_path=enriched_csv,
                host="127.0.0.1",
                port=8123,
                database="real_estate",
                city="moscow",
                dry_run=True,
            )
            self.assertGreater(n_h3, 0)
            n_ph = loader.load_price_history_jsonl(
                jsonl_paths=[tmp_path / "price_history.jsonl"],
                host="127.0.0.1",
                port=8123,
                database="real_estate",
                city="moscow",
                dry_run=True,
            )
            self.assertEqual(n_ph, 2)
            proc = subprocess.run(
                [sys.executable, str(PROJECT_ROOT / "storage" / "clickhouse" / "loader.py"), "--city", "saratov", "--dry-run"],
                cwd=str(PROJECT_ROOT),
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_06_mlops_drift_shortcircuit_and_api_reload_workflow(self):
        import numpy as np

        mod, _ = load_dag_module_with_optional_stubs()
        drift_fn = getattr(mod, "evaluate_price_drift", None) or getattr(mod, "compute_psi_and_ks", None)
        self.assertTrue(callable(drift_fn))

        rng = np.random.default_rng(7)
        baseline = rng.normal(280_000, 25_000, size=250)
        no_drift = rng.normal(281_000, 25_000, size=250)
        high_drift = rng.normal(410_000, 30_000, size=250)

        res_stable = drift_fn(baseline, no_drift)
        res_drift = drift_fn(baseline, high_drift)
        self.assertFalse(res_stable["drift_detected"] if isinstance(res_stable, dict) else bool(res_stable))
        self.assertTrue(res_drift["drift_detected"] if isinstance(res_drift, dict) else bool(res_drift))

        with open_api_client() as client:
            r_rel = client.post("/api/v1/reload")
            self.assertEqual(r_rel.status_code, 200)
            self.assertEqual(client.get("/health").json()["status"], "healthy")

    def test_07_regional_price_ordering_moscow_gt_spb_gt_saratov(self):
        with open_api_client() as client:
            preds = {}
            for city in TARGET_CITIES:
                resp = client.post("/api/v1/predict", json=make_apartment_payload(city=city, area_total=60.0, rooms=2))
                self.assertEqual(resp.status_code, 200)
                preds[city] = resp.json()["predicted_price"]
            self.assertGreater(preds["moscow"], preds["spb"])
            self.assertGreater(preds["spb"], preds["saratov"])

    def test_08_multimodal_nlp_premium_attributes_scenario(self):
        with open_api_client() as client:
            base = make_apartment_payload(city="moscow", description="Квартира.")
            luxury = make_apartment_payload(
                city="moscow",
                description="Панорамные окна, вид на реку и парк, дизайнерский ремонт, мастер-спальня с гардеробной, камин, терраса, консьерж.",
            )
            r_base = client.post("/api/v1/predict", json=base).json()
            r_lux = client.post("/api/v1/predict", json=luxury).json()
            self.assertGreater(len(r_lux["nlp_extracted_tags"]), 3)
            self.assertGreater(r_lux["predicted_price"], r_base["predicted_price"])

    def test_09_docker_compose_and_airflow_dag_static_readiness(self):
        if shutil.which("docker"):
            proc = subprocess.run(["docker", "compose", "-p", "geoestate", "config"], cwd=str(PROJECT_ROOT), capture_output=True, text=True, timeout=20)
            self.assertEqual(proc.returncode, 0, proc.stderr)
        _, captured = load_dag_module_with_optional_stubs()
        self.assertGreaterEqual(len(captured["dags"]), 1)
        self.assertGreaterEqual(len(captured["task_groups"]), 3)

    def test_10_live_docker_clickhouse_schema_and_data_check(self):
        if not is_live_docker_enabled():
            self.skipTest("Live Docker mode not enabled (--live-docker)")
        ok, status, body = probe_http_endpoint("http://localhost:8123/ping", timeout=3.0)
        self.assertTrue(ok, f"ClickHouse ping failed: status={status}, body={body}")
        # Check price_history table exists
        import urllib.request

        req = urllib.request.Request(
            "http://localhost:8123/",
            data=b"SELECT count() FROM system.tables WHERE database='real_estate' AND name IN ('enriched_listings','price_history','h3_hex_analytics')",
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            cnt = int(resp.read().decode("utf-8").strip())
        self.assertEqual(cnt, 3, "All 3 ClickHouse tables must exist in real_estate DB")

    def test_11_live_docker_airflow_webserver_and_dag_available(self):
        if not is_live_docker_enabled():
            self.skipTest("Live Docker mode not enabled (--live-docker)")
        ok, status, body = probe_http_endpoint("http://localhost:8080/health", timeout=10.0)
        self.assertTrue(ok, f"Airflow UI health check at localhost:8080 failed: status={status}, body={body}")
        st, dags_json = http_json(
            "http://localhost:8080/api/v1/dags?limit=50",
            timeout=30.0,
            auth=get_airflow_basic_auth(),
        )
        self.assertEqual(st, 200, f"Airflow API /dags returned {st}: {dags_json}")
        dag_ids = [d.get("dag_id") for d in dags_json.get("dags", [])]
        self.assertIn("real_estate_spatial_etl_ml_pipeline", dag_ids)

    def test_12_live_docker_ml_service_http_smoke(self):
        if not is_live_docker_enabled():
            self.skipTest("Live Docker mode not enabled (--live-docker)")
        ok, status, body = probe_http_endpoint("http://localhost:8000/health", timeout=5.0)
        self.assertTrue(ok, f"Live ML Service at localhost:8000/health failed: {status} {body}")
        for city in TARGET_CITIES:
            st, pred = http_json("http://localhost:8000/api/v1/predict", method="POST", payload=make_apartment_payload(city=city))
            self.assertEqual(st, 200, f"Live predict failed for {city}: {pred}")
            self.assertGreater(pred["predicted_price"], 1_000_000)

    def test_13_frontend_production_build_and_r3_surface_check(self):
        if shutil.which("npm") is None or not (WEB_DIR / "node_modules").exists():
            self.skipTest("npm or node_modules unavailable")
        proc = subprocess.run(["npm", "run", "build"], cwd=str(WEB_DIR), capture_output=True, text=True, timeout=240)
        self.assertEqual(proc.returncode, 0, f"Vite/TS build failed:\n{proc.stdout}\n{proc.stderr}")
        self.assertTrue((WEB_DIR / "dist" / "index.html").exists())

    def test_14_diploma_deliverables_integrity_across_all_modules(self):
        required_paths = [
            PROJECT_ROOT / "AUDIT_REPORT.md",
            PROJECT_ROOT / "TODO.md",
            PROJECT_ROOT / "DIPLOMA_MASTER_PLAN.md",
            PROJECT_ROOT / "docker-compose.yml",
            PROJECT_ROOT / "pipeline" / "airflow" / "Dockerfile",
            PROJECT_ROOT / "pipeline" / "airflow" / "dags" / "real_estate_etl_ml_dag.py",
            PROJECT_ROOT / "parser" / "actuality_checker.py",
            PROJECT_ROOT / "storage" / "clickhouse" / "init_db.sql",
            PROJECT_ROOT / "ml_service" / "trainer.py",
            PROJECT_ROOT / "ml_service" / "api" / "main.py",
        ]
        for p in required_paths:
            self.assertTrue(p.exists(), f"Missing required deliverable: {p}")
        for city in TARGET_CITIES:
            self.assertTrue((DATA_RAW_DIR / city).exists())
            self.assertTrue((DATA_PROCESSED_DIR / city / "enriched_listings.csv").exists())
