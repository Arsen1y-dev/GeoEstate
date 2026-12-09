"""
Unit и интеграционные тесты для Milestone M3:
- F8: Схема ClickHouse (`init_db.sql`, `schema.sql`, `queries.sql`)
- F9: Загрузчик ClickHouse (`storage/clickhouse/loader.py`: английская и legacy-русская схемы,
      конвертация H3 boundary -> GeoJSON, срезы all/active/closed, price_history при смене цены,
      сохранение закрытых лотов, ненулевой код выхода при недоступном ClickHouse без --dry-run)
- F10: Обучение ML моделей (`ml_service/trainer.py`: сохранение `is_closed == 1`, региональные пороги,
       отсутствие метро в Саратове, LightGBM + CatBoost Spatial CV, генерация аномалий)
- F11: Мультигородской FastAPI сервис (`schemas.py`, `inference.py`, `main.py`: 3 города без price_scale,
       H3 res 7/8/9 и срезы `all`/`active`/`closed`, `/check-actuality`, `/price-history`, `/model-info`)
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import patch

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from storage.clickhouse.loader import (
    load_enriched_listings,
    load_h3_analytics,
    load_h3_slices_from_listings,
    load_price_history_jsonl,
    normalize_enriched_row,
    parse_boundary_to_geojson,
)
from ml_service.trainer import (
    load_and_preprocess_dataset,
    run_training_pipeline,
)
import ml_service.api.main as api_main


class _MockClickHouseHandler(BaseHTTPRequestHandler):
    """Легковесный mock HTTP-сервер ClickHouse для тестирования JSONEachRow ETL."""

    existing_rows: List[Dict[str, Any]] = []
    inserted_batches: Dict[str, List[Dict[str, Any]]] = {}

    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        if self.path == "/ping":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"Ok.")
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length).decode("utf-8")

        from urllib.parse import parse_qs, urlparse

        qs = parse_qs(urlparse(self.path).query)
        q_str = qs.get("query", [""])[0]

        if "SELECT source, offer_id" in body:
            payload = "\n".join(json.dumps(r) for r in self.existing_rows)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(payload.encode("utf-8"))
            return

        if "INSERT INTO" in q_str:
            parts = q_str.split()
            idx = parts.index("INTO")
            table_name = parts[idx + 1]
            rows = [json.loads(line) for line in body.splitlines() if line.strip()]
            self.inserted_batches.setdefault(table_name, []).extend(rows)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"")
            return

        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"")


class TestClickHouseDDLAndLoader(unittest.TestCase):
    def test_sql_ddl_contains_lifecycle_price_history_and_final_views(self) -> None:
        init_sql = (PROJECT_ROOT / "storage" / "clickhouse" / "init_db.sql").read_text(encoding="utf-8")
        schema_sql = (PROJECT_ROOT / "storage" / "clickhouse" / "schema.sql").read_text(encoding="utf-8")
        queries_sql = (PROJECT_ROOT / "storage" / "clickhouse" / "queries.sql").read_text(encoding="utf-8")

        for sql_text in (init_sql, schema_sql):
            self.assertIn("CREATE TABLE IF NOT EXISTS real_estate.price_history", sql_text)
            self.assertIn("ReplacingMergeTree(checked_at)", sql_text)
            self.assertIn("ORDER BY (city, source, offer_id, checked_at)", sql_text)
            self.assertIn("ORDER BY (city, source, offer_id)", sql_text)
            self.assertIn("first_seen_at", sql_text)
            self.assertIn("last_checked_at", sql_text)
            self.assertIn("closed_at", sql_text)
            self.assertIn("days_on_market", sql_text)
            self.assertIn("price_change_pct", sql_text)
            self.assertIn("slice_type", sql_text)
            self.assertIn("active_count", sql_text)
            self.assertIn("closed_count", sql_text)
            self.assertIn("closed_share_pct", sql_text)
            self.assertIn("avg_days_on_market", sql_text)
            self.assertIn("median_days_on_market", sql_text)
            self.assertIn("ORDER BY (resolution, slice_type, city, h3_index)", sql_text)
            self.assertIn("FROM real_estate.enriched_listings FINAL", sql_text)

        self.assertIn("price_history", queries_sql)
        self.assertIn("closed_share_pct", queries_sql)

    def test_parse_boundary_to_geojson_and_schema_mapping(self) -> None:
        raw_boundary = "((55.75, 37.61), (55.76, 37.62), (55.74, 37.63))"
        geojson_str = parse_boundary_to_geojson(raw_boundary)
        coords = json.loads(geojson_str)
        self.assertEqual(len(coords), 4)  # closed ring
        self.assertEqual(coords[0], [37.61, 55.75])  # [lon, lat]
        self.assertEqual(coords[0], coords[-1])

        eng_row = normalize_enriched_row(
            {
                "offer_id": "101",
                "source": "yandex",
                "city": "spb",
                "price": "12500000",
                "price_old": "13000000",
                "is_closed": "1",
                "area_total": "50.0",
                "days_on_market": "14",
                "first_seen_at": "2026-11-01T10:00:00+00:00",
                "last_checked_at": "2026-11-15T10:00:00+00:00",
                "closed_at": "2026-11-15T10:00:00+00:00",
                "h3_res8": "881106a111fffff",
            },
            default_city="spb",
        )
        self.assertEqual(eng_row["city"], "spb")
        self.assertEqual(eng_row["is_closed"], 1)
        self.assertEqual(eng_row["days_on_market"], 14)
        self.assertEqual(eng_row["price_per_m2"], 250000.0)
        self.assertIsNotNone(eng_row["closed_at"])

        rus_row = normalize_enriched_row(
            {
                "ID": "202",
                "Адрес": "Москва, ул. Арбат",
                "Цена": "20000000",
                "Общая площадь": "60",
                "Цена за м²": "333333",
                "ремонт_евро": "True",
                "h3_res8": "8811aa0000fffff",
            },
            default_city="Москва",
        )
        self.assertEqual(rus_row["offer_id"], "202")
        self.assertEqual(rus_row["city"], "moscow")
        self.assertEqual(rus_row["renovation_euro"], 1)
        self.assertEqual(rus_row["is_closed"], 0)
        self.assertIsNone(rus_row["closed_at"])

    def test_loader_live_price_change_closed_retention_and_slices(self) -> None:
        _MockClickHouseHandler.existing_rows = [
            {
                "source": "yandex",
                "offer_id": "1001",
                "price": 10000000.0,
                "price_old": None,
                "price_change_pct": None,
                "is_closed": 0,
                "first_seen_at": "2026-11-01 10:00:00.000",
            }
        ]
        _MockClickHouseHandler.inserted_batches = {}

        server = HTTPServer(("127.0.0.1", 0), _MockClickHouseHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp = Path(tmpdir)
                csv_path = tmp / "enriched_listings.csv"
                pd.DataFrame(
                    [
                        {
                            "offer_id": "1001",
                            "source": "yandex",
                            "city": "saratov",
                            "address": "Саратов, ул. А",
                            "price": 9200000.0,  # price dropped from 10M -> 9.2M
                            "area_total": 80.0,
                            "price_per_m2": 115000.0,
                            "latitude": 51.53,
                            "longitude": 46.03,
                            "h3_res7": "8710b6a00ffffff",
                            "h3_res8": "8810b6a003fffff",
                            "h3_res9": "8910b6a0033ffff",
                            "is_closed": 0,
                            "days_on_market": 5,
                            "urban_quality_index": 60.0,
                            "first_seen_at": "2026-11-10T10:00:00+00:00",  # newer than CH 2026-11-01; loader must keep 2026-11-01
                            "last_checked_at": "2026-11-25T10:00:00+00:00",
                        },
                        {
                            "offer_id": "1002",
                            "source": "yandex",
                            "city": "saratov",
                            "address": "Саратов, ул. Б",
                            "price": 5000000.0,
                            "area_total": 50.0,
                            "price_per_m2": 100000.0,
                            "latitude": 51.53,
                            "longitude": 46.03,
                            "h3_res7": "8710b6a00ffffff",
                            "h3_res8": "8810b6a003fffff",
                            "h3_res9": "8910b6a0033ffff",
                            "is_closed": 1,
                            "days_on_market": 21,
                            "urban_quality_index": 60.0,
                            "first_seen_at": "2026-11-01T10:00:00+00:00",
                            "last_checked_at": "2026-11-22T10:00:00+00:00",
                            "closed_at": "2026-11-22T10:00:00+00:00",
                        },
                    ]
                ).to_csv(csv_path, index=False)

                n_list, n_hist = load_enriched_listings(
                    csv_path=csv_path,
                    host="127.0.0.1",
                    port=port,
                    database="real_estate",
                    city="saratov",
                    dry_run=False,
                )
                self.assertEqual(n_list, 2)
                self.assertEqual(n_hist, 2)

                inserted_listings = _MockClickHouseHandler.inserted_batches["enriched_listings"]
                self.assertEqual(len(inserted_listings), 2)
                by_id = {r["offer_id"]: r for r in inserted_listings}
                self.assertEqual(by_id["1001"]["first_seen_at"], "2026-11-01 10:00:00.000")
                self.assertEqual(by_id["1001"]["price_old"], 10000000.0)
                self.assertEqual(by_id["1001"]["price_change_pct"], -8.0)
                self.assertEqual(by_id["1002"]["is_closed"], 1)  # closed lot retained

                inserted_ph = _MockClickHouseHandler.inserted_batches["price_history"]
                self.assertEqual(len(inserted_ph), 2)

                n_hex = load_h3_slices_from_listings(
                    enriched_csv_path=csv_path,
                    host="127.0.0.1",
                    port=port,
                    database="real_estate",
                    city="saratov",
                    resolutions=(7, 8),
                    slices=("all", "active", "closed"),
                    dry_run=False,
                )
                self.assertEqual(n_hex, 6)
                h3_rows = _MockClickHouseHandler.inserted_batches["h3_hex_analytics"]
                slices_seen = {r["slice_type"] for r in h3_rows}
                self.assertEqual(slices_seen, {"all", "active", "closed"})
                all_r8 = [r for r in h3_rows if r["resolution"] == 8 and r["slice_type"] == "all"][0]
                self.assertEqual(all_r8["active_count"], 1)
                self.assertEqual(all_r8["closed_count"], 1)
                self.assertEqual(all_r8["closed_share_pct"], 50.0)
                self.assertTrue(json.loads(all_r8["boundary_geojson"]))
        finally:
            server.shutdown()
            server.server_close()

    def test_loader_exits_nonzero_when_clickhouse_unreachable(self) -> None:
        proc = subprocess.run(
            [
                sys.executable,
                str(PROJECT_ROOT / "storage" / "clickhouse" / "loader.py"),
                "--host",
                "127.0.0.1",
                "--port",
                "59999",
                "--city",
                "saratov",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertNotEqual(proc.returncode, 0)

    def test_loader_retains_price_old_on_unchanged_reload(self) -> None:
        existing_map = {
            ("yandex", "5001"): {
                "source": "yandex",
                "offer_id": "5001",
                "price": 9_500_000.0,
                "price_old": 10_500_000.0,
                "price_change_pct": -9.52,
                "is_closed": 0,
                "first_seen_at": "2026-11-01 08:00:00.000",
            },
        }
        inserted: List[tuple[str, List[Dict[str, Any]]]] = []
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = Path(tmpdir) / "enriched.csv"
            pd.DataFrame(
                [
                    {
                        "offer_id": "5001",
                        "source": "yandex",
                        "city": "moscow",
                        "price": 9_500_000.0,
                        "price_old": None,
                        "price_change_pct": None,
                        "area_total": 50.0,
                        "is_closed": 0,
                        "first_seen_at": "2026-11-10T12:00:00+00:00",
                        "last_checked_at": "2026-11-25T12:00:00+00:00",
                    }
                ]
            ).to_csv(csv_path, index=False)
            with (
                patch("storage.clickhouse.loader._fetch_existing_listing_states", return_value=existing_map),
                patch(
                    "storage.clickhouse.loader._insert_batch",
                    side_effect=lambda h, p, db, tbl, rows: inserted.append((tbl, list(rows))),
                ),
            ):
                load_enriched_listings(csv_path, "127.0.0.1", 8123, "real_estate", city="moscow", dry_run=False)
            enriched = [r for tbl, rows in inserted if tbl == "enriched_listings" for r in rows]
            self.assertEqual(len(enriched), 1)
            self.assertEqual(enriched[0]["price_old"], 10_500_000.0)
            self.assertEqual(enriched[0]["price_change_pct"], -9.52)
            self.assertEqual(enriched[0]["first_seen_at"], "2026-11-01 08:00:00.000")


class TestMultiCityTrainer(unittest.TestCase):
    def test_training_keeps_whole_apartments_when_rooms_are_mislabeled(self) -> None:
        descriptions = [
            "Продается в центре города комната в двух комнатной квартире 18м.",
            "Продам две комнаты в общежитии оформлены, как двухкомнатная квартира.",
            "Продаётся двухкомнатная квартира в бывшем общежитии.",
            "Продаётся квартира, две комнаты в отличном состоянии.",
            None,
        ]
        rows = pd.DataFrame({
            "offer_id": range(len(descriptions)),
            "description": descriptions,
            "price": 4_000_000,
            "area_total": 45,
            "is_share": 0,
        })
        with tempfile.TemporaryDirectory() as workdir:
            path = Path(workdir) / "saratov.csv"
            rows.to_csv(path, index=False)
            result = load_and_preprocess_dataset(path, city="saratov")
        self.assertEqual(result["offer_id"].tolist(), [2, 3, 4])

    def test_trainer_retains_closed_deals_and_regional_bounds_and_no_metro(self) -> None:
        rng = np.random.default_rng(42)
        n = 120
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            data_dir = tmp / "processed"
            saratov_dir = data_dir / "saratov"
            saratov_dir.mkdir(parents=True)
            out_dir = tmp / "models"

            import h3

            base_lats = 51.50 + rng.uniform(-0.04, 0.04, size=n)
            base_lons = 46.00 + rng.uniform(-0.05, 0.05, size=n)
            areas = rng.uniform(28.0, 95.0, size=n)
            rooms = np.clip((areas // 25).astype(int), 1, 4)
            is_closed = (np.arange(n) % 4 == 0).astype(int)  # 25% closed deals
            # Saratov price range: 2.5M - 11M (below Moscow's 2M/80k threshold for some lots)
            ppm2 = rng.uniform(45_000.0, 125_000.0, size=n)
            prices = np.round(areas * ppm2, 0)
            # Make 10 lots deliberately undervalued by 30% so anomalies CSV is populated
            prices[:10] = np.round(prices[:10] * 0.65, 0)

            df = pd.DataFrame(
                {
                    "offer_id": [f"sar_{i}" for i in range(n)],
                    "source": ["yandex"] * n,
                    "city": ["saratov"] * n,
                    "address": [f"Саратов, ул. Тестовая, {i}" for i in range(n)],
                    "url": [f"https://realty.yandex.ru/offer/sar_{i}/" for i in range(n)],
                    "price": prices,
                    "price_old": [np.nan] * n,
                    "price_change_pct": [np.nan] * n,
                    "price_per_m2": np.round(prices / areas, 1),
                    "rooms": rooms,
                    "area_total": np.round(areas, 1),
                    "area_living": np.round(areas * 0.6, 1),
                    "area_kitchen": np.round(areas * 0.18, 1),
                    "floor": rng.integers(1, 15, size=n),
                    "floors_total": [16] * n,
                    "ceiling_height": [2.7] * n,
                    "building_year": rng.integers(1980, 2024, size=n),
                    "building_age": 2026 - rng.integers(1980, 2024, size=n),
                    "floor_relative": rng.uniform(0.1, 0.9, size=n),
                    "is_first_floor": [0] * n,
                    "is_last_floor": [0] * n,
                    "dist_center_km": rng.uniform(0.5, 8.0, size=n),
                    "latitude": base_lats,
                    "longitude": base_lons,
                    "h3_res8": [h3.latlng_to_cell(la, lo, 8) for la, lo in zip(base_lats, base_lons)],
                    "h3_res9": [h3.latlng_to_cell(la, lo, 9) for la, lo in zip(base_lats, base_lons)],
                    "dist_schools_m": rng.uniform(100, 900, size=n),
                    "count_schools_1000m": rng.integers(1, 6, size=n),
                    "dist_parks_m": rng.uniform(150, 1200, size=n),
                    "count_parks_1000m": rng.integers(0, 4, size=n),
                    "dist_malls_m": rng.uniform(200, 1500, size=n),
                    "count_malls_1000m": rng.integers(0, 5, size=n),
                    "dist_healthcare_m": rng.uniform(150, 1000, size=n),
                    "count_healthcare_1000m": rng.integers(1, 5, size=n),
                    "urban_quality_index": rng.uniform(35.0, 85.0, size=n),
                    "is_share": [0] * n,
                    "is_closed": is_closed,
                    "first_seen_at": ["2026-11-01T10:00:00+00:00"] * n,
                    "last_checked_at": ["2026-11-20T10:00:00+00:00"] * n,
                    "closed_at": ["2026-11-20T10:00:00+00:00" if c else None for c in is_closed],
                    "days_on_market": [19 if c else 10 for c in is_closed],
                    "nlp_view_panoramic": rng.integers(0, 2, size=n),
                }
            )
            csv_path = saratov_dir / "enriched_listings.csv"
            df.to_csv(csv_path, index=False)

            # Verify regional bounds keep all 120 rows including is_closed == 1
            pre_df = load_and_preprocess_dataset(csv_path, city="saratov")
            self.assertEqual(len(pre_df), n)
            self.assertEqual(int((pre_df["is_closed"] == 1).sum()), 30)

            trained = run_training_pipeline(
                city="saratov",
                data_dir=data_dir,
                output_dir=out_dir,
                n_splits=3,
                n_bootstrap=30,
                generate_shap=False,
            )
            self.assertIn("saratov", trained)
            meta = trained["saratov"]
            self.assertEqual(meta["closed_count"], 30)
            self.assertNotIn("dist_metro_m", meta["features"]["all_features"])
            self.assertIn("LightGBM_Spatial_H3_OSM", meta["spatial_cross_validation_results"])
            self.assertIn("CatBoost_Spatial_H3_OSM", meta["spatial_cross_validation_results"])
            self.assertTrue((out_dir / "catboost_spatial_saratov.cbm").exists())
            self.assertTrue((out_dir / "evaluation_metrics_saratov.json").exists())
            self.assertTrue((out_dir / "evaluation_metrics.json").exists())
            self.assertTrue((out_dir / "undervalued_anomalies_saratov.csv").exists())


class TestMultiCityFastAPIService(unittest.TestCase):
    def test_3city_inference_h3_slices_and_actuality_isolation(self) -> None:
        with TestClient(api_main.app) as client:
            # Verify SPb and Saratov predictions do not use Moscow price_scale hack
            p_msk = client.post(
                "/api/v1/predict",
                json={"city": "moscow", "rooms": 2, "area_total": 55.0, "latitude": 55.75, "longitude": 37.62},
            ).json()["predicted_price"]
            p_sar = client.post(
                "/api/v1/predict",
                json={
                    "city": "saratov",
                    "rooms": 2,
                    "area_total": 50.0,
                    "latitude": 51.56,
                    "longitude": 46.01,
                    "building_year": 1990,
                    "renovation": "cosmetic",
                    "building_type": "panel",
                },
            ).json()["predicted_price"]
            self.assertGreater(p_msk, 8_000_000)
            self.assertLess(p_sar, 10_000_000)
            self.assertGreater(p_sar, 1_500_000)
            self.assertGreater(abs(p_sar - p_msk * 0.26), 1_000_000)

            # Verify H3 res 7 is genuine res 7 (prefix 87...), NOT silently res 8 (88...)
            r7 = client.get("/api/v1/h3-layers?resolution=7&city=spb&slice=all").json()
            self.assertGreater(r7["total_hexagons"], 20)
            self.assertTrue(r7["features"][0]["id"].startswith("87"))

            # Verify active vs closed slice properties
            r_closed = client.get("/api/v1/h3-layers?resolution=8&city=saratov&slice=closed").json()
            self.assertEqual(r_closed["slice"], "closed")
            self.assertGreater(r_closed["total_hexagons"], 10)
            props = r_closed["features"][0]["properties"]
            self.assertGreater(props["closed_count"], 0)
            self.assertGreater(props["liquidity_pct"], 0.0)

            # Test live check-actuality closed transition in isolated temp dir
            engine = api_main.get_engine()
            sample = client.get("/api/v1/anomalies?limit=1&city=spb&include_closed=false").json()["items"][0]
            oid = sample["offer_id"]
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp_proc = Path(tmpdir) / "processed"
                tmp_raw = Path(tmpdir) / "raw"
                tmp_proc.mkdir(parents=True)
                tmp_raw.mkdir(parents=True)
                orig_proc, orig_raw = engine.processed_data_root, engine.raw_data_root
                orig_ch_host = engine.clickhouse_host
                engine.processed_data_root = tmp_proc
                engine.raw_data_root = tmp_raw
                engine.clickhouse_host = ""
                try:
                    with patch(
                        "ml_service.api.inference.check_single_offer_actuality",
                        return_value={
                            "offer_id": oid,
                            "city": "spb",
                            "source": sample["source"],
                            "url": sample.get("url") or "",
                            "checked_at": "2026-11-25T13:00:00+00:00",
                            "is_closed": True,
                            "status": "closed",
                            "price": sample["actual_price"],
                            "price_old": None,
                            "price_change_pct": None,
                            "days_on_market": 12,
                            "closed_at": "2026-11-25T13:00:00+00:00",
                            "price_changed": False,
                            "check_method": "http",
                            "message": "Объявление снято с публикации",
                        },
                    ):
                        chk = client.post(
                            "/api/v1/check-actuality",
                            json={"offer_id": oid, "city": "spb"},
                        )
                        self.assertEqual(chk.status_code, 200)
                        chk_json = chk.json()
                        self.assertTrue(chk_json["is_closed"])
                        self.assertEqual(chk_json["status"], "closed")
                        self.assertTrue((tmp_proc / "spb" / "price_history.jsonl").exists())

                        # Live update reflected in /anomalies (include_closed=false hides it, include_closed=true keeps it)
                        anom_active = client.get("/api/v1/anomalies?limit=200&city=spb&include_closed=false").json()
                        self.assertNotIn(oid, [x["offer_id"] for x in anom_active["items"]])
                        anom_all = client.get("/api/v1/anomalies?limit=200&city=spb&include_closed=true").json()
                        matched = [x for x in anom_all["items"] if x["offer_id"] == oid]
                        self.assertEqual(len(matched), 1)
                        self.assertTrue(matched[0]["is_closed"])
                finally:
                    engine.processed_data_root = orig_proc
                    engine.raw_data_root = orig_raw
                    engine.clickhouse_host = orig_ch_host
                    engine.reload()

            # Verify SQL escaping in _persist_clickhouse_actuality against quotes in offer_id
            from ml_service.api.inference import _escape_ch_str

            self.assertEqual(_escape_ch_str("x' OR 1=1"), "x\\' OR 1=1")
            self.assertEqual(_escape_ch_str("a\\b'c"), "a\\\\b\\'c")

    def test_persist_clickhouse_actuality_replaces_row_without_alter_and_logs_warning(self) -> None:
        from ml_service.api.inference import RealEstateInferenceEngine

        seen_queries: List[str] = []
        inserted_rows: Dict[str, List[Dict[str, Any]]] = {}

        class _ActualityCHHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                if self.path == "/ping":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"Ok.")
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self) -> None:
                from urllib.parse import parse_qs, urlparse

                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length).decode("utf-8")
                qs = parse_qs(urlparse(self.path).query)
                q_str = qs.get("query", [""])[0]
                seen_queries.append(q_str or body)

                if "ALTER TABLE" in (q_str + body).upper():
                    self.send_response(500)
                    self.end_headers()
                    self.wfile.write(b"Cannot UPDATE key column last_checked_at")
                    return

                if "SELECT *" in body and "enriched_listings FINAL" in body:
                    row = {
                        "offer_id": "777001",
                        "source": "yandex",
                        "city": "moscow",
                        "address": "Москва",
                        "url": "https://realty.yandex.ru/offer/777001/",
                        "price": 15_000_000.0,
                        "price_old": None,
                        "price_change_pct": None,
                        "area_total": 50.0,
                        "price_per_m2": 300_000.0,
                        "is_closed": 0,
                        "h3_res7": "8711aa723ffffff\x00",
                        "h3_res8": "8811aa7235fffff",
                        "h3_res9": "8911aa72353ffff",
                        "first_seen_at": "2026-11-01 10:00:00.000",
                        "last_checked_at": "2026-11-10 10:00:00.000",
                        "closed_at": None,
                        "days_on_market": 9,
                    }
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write((json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8"))
                    return

                if "INSERT INTO" in q_str:
                    parts = q_str.split()
                    tbl = parts[parts.index("INTO") + 1]
                    rows = [json.loads(line) for line in body.splitlines() if line.strip()]
                    inserted_rows.setdefault(tbl, []).extend(rows)
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"")
                    return

                self.send_response(200)
                self.end_headers()

        server = HTTPServer(("127.0.0.1", 0), _ActualityCHHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            engine = RealEstateInferenceEngine.__new__(RealEstateInferenceEngine)
            engine.clickhouse_host = "127.0.0.1"
            engine.clickhouse_port = port
            engine.clickhouse_db = "real_estate"

            engine._persist_clickhouse_actuality(
                offer_id="777001",
                city_key="moscow",
                source="yandex",
                price=13_500_000.0,
                price_old=15_000_000.0,
                price_change_pct=-10.0,
                is_closed=False,
                first_seen_at="2026-11-01T10:00:00+00:00",
                last_checked_at="2026-11-25T15:00:00+00:00",
                closed_at=None,
                days_on_market=24,
                price_changed=True,
                prev_is_closed=False,
            )
            self.assertFalse(any("ALTER TABLE" in q.upper() for q in seen_queries))
            self.assertEqual(len(inserted_rows.get("price_history", [])), 1)
            self.assertEqual(len(inserted_rows.get("enriched_listings", [])), 1)
            up_row = inserted_rows["enriched_listings"][0]
            self.assertEqual(up_row["price"], 13_500_000.0)
            self.assertEqual(up_row["price_old"], 15_000_000.0)
            self.assertEqual(up_row["price_change_pct"], -10.0)
            self.assertEqual(up_row["price_per_m2"], 270_000.0)
            self.assertEqual(up_row["last_checked_at"], "2026-11-25 15:00:00.000")
            self.assertEqual(up_row["h3_res7"], "8711aa723ffffff")

            # При недоступном ClickHouse должен логироваться WARNING (не молчаливый debug)
            engine.clickhouse_port = 59998
            with self.assertLogs("InferenceEngine", level="WARNING") as cm:
                engine._persist_clickhouse_actuality(
                    offer_id="777001",
                    city_key="moscow",
                    source="yandex",
                    price=13_500_000.0,
                    price_old=None,
                    price_change_pct=None,
                    is_closed=False,
                    first_seen_at=None,
                    last_checked_at="2026-11-25T15:00:00+00:00",
                    closed_at=None,
                    days_on_market=24,
                    price_changed=False,
                )
            self.assertTrue(any("ClickHouse" in msg for msg in cm.output))
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
