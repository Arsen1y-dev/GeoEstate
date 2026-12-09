"""
Unit-тесты для Milestone M4 (F12–F13):
- Конфигурация и топология Airflow DAG (`real_estate_etl_ml_dag.py`)
- Валидация сырых данных через AuditInspector
- Расчёт PSI и критерия Колмогорова–Смирнова (KS-test) для ShortCircuitOperator
- Параметризация краулинга и проверка актуальности
- Перезагрузка ML API (`POST http://ml_service:8000/api/v1/reload` без `|| true`)
- Конфигурация `pipeline/airflow/Dockerfile` и `docker-compose.yml`
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pipeline.airflow.dags.real_estate_etl_ml_dag as dag_mod


class _MockReloadHandler(BaseHTTPRequestHandler):
    status_to_return = 200
    call_count = 0

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def do_POST(self) -> None:
        _MockReloadHandler.call_count += 1
        if self.path == "/api/v1/reload":
            self.send_response(self.status_to_return)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            payload = {"status": "reloaded", "loaded_cities": ["moscow", "spb", "saratov"]}
            self.wfile.write(json.dumps(payload).encode("utf-8"))
            return
        self.send_response(404)
        self.end_headers()


class TestAirflowDAGConfigAndTopology(unittest.TestCase):
    def test_modern_schedule_and_start_date(self) -> None:
        src = (PROJECT_ROOT / "pipeline" / "airflow" / "dags" / "real_estate_etl_ml_dag.py").read_text(encoding="utf-8")
        self.assertNotIn("days_ago(", src)
        self.assertNotIn("schedule_interval", src)
        self.assertNotIn("|| true", src)
        self.assertIn("datetime(2026, 1, 1)", src)
        self.assertEqual(dag_mod.dag.dag_id, "real_estate_spatial_etl_ml_pipeline")
        self.assertEqual(dag_mod.dag.schedule, "0 3 * * *")
        self.assertEqual(dag_mod.dag.start_date, datetime(2026, 1, 1))

    def test_three_city_taskgroups_and_expected_tasks(self) -> None:
        task_ids = list(dag_mod.dag.task_dict.keys())
        self.assertIn("reload_ml_api", task_ids)

        expected_steps = (
            "crawl_yandex_listings",
            "check_actuality_and_lifecycle",
            "validate_raw_data",
            "enrich_features_h3_osm",
            "load_to_clickhouse_olap",
            "check_model_drift",
            "retrain_catboost_model",
        )
        for city in ("moscow", "spb", "saratov"):
            for step in expected_steps:
                self.assertIn(f"{city}.{step}", task_ids, f"Missing {city}.{step} in DAG")

            drift_task = dag_mod.dag.task_dict[f"{city}.check_model_drift"]
            self.assertEqual(drift_task.operator_type, "ShortCircuitOperator")
            self.assertFalse(getattr(drift_task, "ignore_downstream_trigger_rules", True))

            crawl_task = dag_mod.dag.task_dict[f"{city}.crawl_yandex_listings"]
            self.assertIn("--headless", crawl_task.bash_command)
            self.assertIn("--skip-if-locked", crawl_task.bash_command)
            self.assertIn("--max-pages", crawl_task.bash_command)
            self.assertIn("--limit", crawl_task.bash_command)

            ch_task = dag_mod.dag.task_dict[f"{city}.load_to_clickhouse_olap"]
            self.assertIn("--host clickhouse", ch_task.bash_command)
            self.assertIn("--port 8123", ch_task.bash_command)

        reload_task = dag_mod.dag.task_dict["reload_ml_api"]
        self.assertEqual(getattr(reload_task, "trigger_rule", None), "none_failed_min_one_success")

    def test_dag_params_and_crawl_parameterization(self) -> None:
        for param_name in (
            "crawl_enabled",
            "cities",
            "crawl_max_pages",
            "crawl_limit",
            "actuality_batch_size",
            "force_retrain",
            "psi_threshold",
            "ks_alpha",
        ):
            self.assertIn(param_name, dag_mod.dag.params)

        merged = dag_mod._extract_runtime_params(
            {
                "params": {"crawl_enabled": True, "cities": ["moscow", "spb", "saratov"]},
                "conf": {"crawl_enabled": False, "cities": ["saratov"], "force_retrain": True},
            }
        )
        self.assertFalse(merged["crawl_enabled"])
        self.assertEqual(merged["cities"], ["saratov"])
        self.assertTrue(merged["force_retrain"])
        self.assertFalse(dag_mod._is_city_enabled("moscow", merged))
        self.assertTrue(dag_mod._is_city_enabled("saratov", merged))


class TestAuditValidationAndDriftDetection(unittest.TestCase):
    def test_validate_raw_data_passes_on_valid_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "details.csv"
            df = pd.DataFrame(
                [
                    {
                        "offer_id": f"id_{i}",
                        "source": "yandex",
                        "city": "saratov",
                        "url": f"https://realty.yandex.ru/offer/{1000+i}/",
                        "price": 5_000_000 + i * 100_000,
                        "area_total": 50.0 + i,
                        "latitude": 51.53 + i * 0.001,
                        "longitude": 46.03 + i * 0.001,
                        "page_specs_count": 15,
                        "completeness_score": 0.95,
                        "raw_parameters": '{"Комнат": "2"}',
                        "unmapped_parameters": "{}",
                    }
                    for i in range(5)
                ]
            )
            df.to_csv(csv_path, index=False)
            res = dag_mod.validate_raw_data_for_city(city="saratov", raw_path=str(csv_path))
            self.assertEqual(res["status"], "valid")
            self.assertEqual(res["total_offers"], 5)
            self.assertEqual(res["price_coverage_pct"], 100.0)

    def test_validate_raw_data_prefers_jsonl_and_handles_partial_trailing_line(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            raw_dir = tmp_root / "data" / "raw" / "spb"
            raw_dir.mkdir(parents=True, exist_ok=True)
            # Partial CSV with 1 row vs canonical JSONL with 4 valid rows + 1 incomplete trailing line
            pd.DataFrame(
                [
                    {
                        "offer_id": "csv_only",
                        "price": 7_000_000,
                        "area_total": 45.0,
                        "latitude": 59.93,
                        "longitude": 30.33,
                        "completeness_score": 0.9,
                    }
                ]
            ).to_csv(raw_dir / "details.csv", index=False)

            lines = [
                json.dumps(
                    {
                        "offer_id": f"jsonl_{i}",
                        "source": "yandex",
                        "city": "spb",
                        "url": f"https://realty.yandex.ru/offer/{2000+i}/",
                        "price": 8_000_000 + i * 100_000,
                        "area_total": 52.0 + i,
                        "latitude": 59.93 + i * 0.001,
                        "longitude": 30.33 + i * 0.001,
                        "page_specs_count": 14,
                        "completeness_score": 0.95,
                        "raw_parameters": {"Комнат": "2"},
                        "unmapped_parameters": {},
                    }
                )
                for i in range(4)
            ]
            lines.append('{"offer_id": "truncated_live_write", "price": ')
            (raw_dir / "details.jsonl").write_text("\n".join(lines), encoding="utf-8")

            res = dag_mod.validate_raw_data_for_city(city="spb", project_root=tmp_root)
            self.assertEqual(res["status"], "valid")
            self.assertTrue(res["file"].endswith("details.jsonl"))
            self.assertEqual(res["total_offers"], 4)

    def test_validate_raw_data_fails_on_missing_or_corrupt_data(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.csv"
            with self.assertRaises(FileNotFoundError):
                dag_mod.validate_raw_data_for_city(city="moscow", raw_path=str(missing))

            empty_csv = Path(tmp) / "empty.csv"
            empty_csv.write_text("offer_id,price,area_total,latitude,longitude\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                dag_mod.validate_raw_data_for_city(city="moscow", raw_path=str(empty_csv))

            bad_csv = Path(tmp) / "bad.csv"
            pd.DataFrame(
                [
                    {
                        "offer_id": "1",
                        "price": None,
                        "area_total": None,
                        "latitude": None,
                        "longitude": None,
                        "completeness_score": 0.1,
                    }
                ]
            ).to_csv(bad_csv, index=False)
            with self.assertRaises(ValueError):
                dag_mod.validate_raw_data_for_city(city="moscow", raw_path=str(bad_csv))

    def test_psi_and_ks_drift_zero_vs_shifted_vs_tiny(self) -> None:
        rng = np.random.default_rng(123)
        ref = rng.normal(250_000.0, 25_000.0, size=400)

        # Identical distribution -> zero drift
        res_same = dag_mod.evaluate_price_drift(ref, ref.copy())
        self.assertFalse(res_same["drift_detected"])
        self.assertAlmostEqual(res_same["psi"], 0.0, places=5)
        self.assertAlmostEqual(res_same["ks_stat"], 0.0, places=5)
        self.assertAlmostEqual(res_same["ks_pvalue"], 1.0, places=5)

        # Shifted distribution -> drift detected
        shifted = rng.normal(380_000.0, 30_000.0, size=400)
        res_shift = dag_mod.evaluate_price_drift(ref, shifted)
        self.assertTrue(res_shift["drift_detected"])
        self.assertGreater(res_shift["psi"], 0.2)
        self.assertLess(res_shift["ks_pvalue"], 0.05)

        # Tiny / empty arrays -> graceful non-crash
        res_tiny = dag_mod.evaluate_price_drift(np.array([]), np.array([150_000.0]))
        self.assertFalse(res_tiny["drift_detected"])
        self.assertEqual(res_tiny["reason"], "insufficient_samples")

    def test_task_check_model_drift_honors_force_retrain_and_temporal_split(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            model_dir = tmp_root / "ml_service" / "models"
            proc_dir = tmp_root / "data" / "processed" / "saratov"
            model_dir.mkdir(parents=True, exist_ok=True)
            proc_dir.mkdir(parents=True, exist_ok=True)
            (model_dir / "catboost_spatial_saratov.cbm").write_bytes(b"stub_model")

            rng = np.random.default_rng(7)
            prices = rng.normal(95_000.0, 8_000.0, size=200)
            pd.DataFrame(
                {
                    "price_per_m2": prices,
                    "first_seen_at": [f"2026-10-{(i % 20) + 1:02d}T10:00:00+00:00" for i in range(200)],
                }
            ).to_csv(proc_dir / "enriched_listings.csv", index=False)

            orig_root = dag_mod.PROJECT_ROOT
            dag_mod.PROJECT_ROOT = tmp_root
            try:
                self.assertFalse(dag_mod.task_check_model_drift(city="saratov", conf={"force_retrain": False}))
                self.assertTrue(dag_mod.task_check_model_drift(city="saratov", conf={"force_retrain": True}))
                self.assertFalse(
                    dag_mod.task_check_model_drift(city="saratov", conf={"cities": ["moscow"], "force_retrain": True})
                )
            finally:
                dag_mod.PROJECT_ROOT = orig_root


class TestReloadAndDockerStackConfig(unittest.TestCase):
    def test_reload_ml_api_asserts_http_200(self) -> None:
        server = HTTPServer(("127.0.0.1", 0), _MockReloadHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            _MockReloadHandler.status_to_return = 200
            _MockReloadHandler.call_count = 0
            res = dag_mod.task_reload_ml_api(url=f"http://127.0.0.1:{port}/api/v1/reload", timeout=5.0)
            self.assertEqual(res["status_code"], 200)
            self.assertEqual(res["response"]["status"], "reloaded")
            self.assertEqual(_MockReloadHandler.call_count, 1)

            _MockReloadHandler.status_to_return = 500
            with self.assertRaises(RuntimeError):
                dag_mod.task_reload_ml_api(url=f"http://127.0.0.1:{port}/api/v1/reload", timeout=5.0)
        finally:
            server.shutdown()
            server.server_close()

    def test_docker_compose_and_airflow_dockerfile_contract(self) -> None:
        dc = yaml.safe_load((PROJECT_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
        self.assertEqual(dc.get("name"), "geoestate")
        for svc in ("clickhouse", "ml_service", "airflow"):
            self.assertIn(svc, dc["services"])
            self.assertIn("healthcheck", dc["services"][svc])

        af = dc["services"]["airflow"]
        self.assertEqual(af["command"], "standalone")
        self.assertIn("8080:8080", af["ports"])
        self.assertEqual(af["shm_size"], "1gb")
        self.assertEqual(af["environment"]["CHROME_BIN"], "/usr/bin/chromium")
        self.assertEqual(af["environment"]["CHROMEDRIVER_PATH"], "/usr/bin/chromedriver")
        self.assertEqual(af["environment"]["ML_SERVICE_URL"], "http://ml_service:8000")

        df_text = (PROJECT_ROOT / "pipeline" / "airflow" / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("chromium", df_text.lower())
        self.assertIn("chromium-driver", df_text.lower())
        self.assertIn("CHROME_BIN", df_text)
        self.assertIn("CHROMEDRIVER_PATH", df_text)


if __name__ == "__main__":
    unittest.main()
