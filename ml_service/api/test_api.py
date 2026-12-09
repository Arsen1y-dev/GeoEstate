"""
Набор тестов для проверки работоспособности мультигородского FastAPI сервиса инференса.
ВКР: Тестирование /predict, /explain, /anomalies, /h3-layers (res 7/8/9 & slices),
/check-actuality, /price-history, /model-info (3 города) и /reload.
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

project_root = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(project_root))

import ml_service.api.main as api_main
from ml_service.api.main import app


def test_api_endpoints():
    print("=" * 65)
    print("ЗАПУСК ТЕСТИРОВАНИЯ МУЛЬТИГОРОДСКОГО FASTAPI МИКРОСЕРВИСА")
    print("=" * 65)

    with TestClient(app) as client:
        # 1. Health check
        print("\n1. Тестирование GET /health ...")
        resp = client.get("/health")
        assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text}"
        data = resp.json()
        print("   Ответ:", data)
        assert data["status"] == "healthy"
        assert data["model_loaded"] is True
        assert data["explainer_loaded"] is True
        assert set(["moscow", "spb", "saratov"]).issubset(set(data["loaded_cities"]))
        print("   [OK] /health успешно пройден")

        # 2. Model info (3 города + LightGBM сравнение)
        print("\n2. Тестирование GET /api/v1/model-info (3 города) ...")
        resp = client.get("/api/v1/model-info?city=moscow")
        assert resp.status_code == 200
        info = resp.json()
        assert info["trained_city"] == "moscow"
        assert "cities" in info and set(["moscow", "spb", "saratov"]).issubset(info["cities"].keys())
        for c_key in ("moscow", "spb", "saratov"):
            c_sum = info["cities"][c_key]
            cb_m = c_sum["metrics"]["CatBoost_Spatial_H3_OSM"]
            lgb_m = c_sum["metrics"]["LightGBM_Spatial_H3_OSM"]
            print(
                f"   [{c_key}] N={c_sum['n_train_samples']:,} (active={c_sum['active_count']:,}, "
                f"closed={c_sum['closed_count']:,}), feats={c_sum['features_count']} | "
                f"CB MAPE={cb_m['MAPE_mean_pct']}% R2={cb_m['R2_mean']} | "
                f"LGBM MAPE={lgb_m['MAPE_mean_pct']}% R2={lgb_m['R2_mean']}"
            )
            assert c_sum["n_train_samples"] > 1000
            assert c_sum["closed_count"] > 0
        print("   [OK] /api/v1/model-info успешно пройден")

        # 3. Predict & Explain по всем 3 городам
        print("\n3. Тестирование POST /api/v1/predict и /explain (Москва, СПб, Саратов) ...")
        city_payloads = {
            "moscow": {
                "city": "moscow",
                "rooms": 2,
                "area_total": 60.0,
                "area_living": 36.0,
                "latitude": 55.751244,
                "longitude": 37.618423,
                "floor": 6,
                "floors_total": 14,
                "building_year": 2018,
                "renovation": "euro",
                "building_type": "monolith",
                "bathroom_type": "separate",
                "has_passenger_elevator": True,
                "has_freight_elevator": True,
                "parking_underground": True,
                "title": "Квартира с камином",
                "description": "Панорамные окна в пол, вид на набережную, мастер-спальня с гардеробной",
                "nlp_tags": ["nlp_is_club_house"],
            },
            "spb": {
                "city": "spb",
                "rooms": 2,
                "area_total": 55.0,
                "latitude": 59.93428,
                "longitude": 30.335099,
                "floor": 4,
                "floors_total": 9,
                "building_year": 2016,
                "renovation": "euro",
                "building_type": "monolith",
            },
            "saratov": {
                "city": "saratov",
                "rooms": 2,
                "area_total": 52.0,
                "latitude": 51.533557,
                "longitude": 46.034257,
                "floor": 5,
                "floors_total": 10,
                "building_year": 2015,
                "renovation": "cosmetic",
                "building_type": "panel",
            },
        }
        for c_key, payload in city_payloads.items():
            resp = client.post("/api/v1/predict", json=payload)
            assert resp.status_code == 200, f"Predict failed for {c_key}: {resp.text}"
            pred_res = resp.json()
            print(
                f"   [{c_key}] Прогноз: {pred_res['predicted_price']:,.0f} ₽ "
                f"({pred_res['predicted_price_per_m2']:,.0f} ₽/м²), H3={pred_res['h3_res8']}, "
                f"Q(h)={pred_res['spatial_metrics']['urban_quality_index']}"
            )
            assert pred_res["predicted_price"] > 400_000
            interval = pred_res["confidence_interval"]
            margin = interval["relative_margin_pct"] / 100
            assert 12.0 <= interval["relative_margin_pct"] <= 28.0
            assert interval["lower_bound"] == round(pred_res["predicted_price"] * (1 - margin))
            assert interval["upper_bound"] == round(pred_res["predicted_price"] * (1 + margin))
            assert interval["confidence_level_pct"] == 68.0  # legacy response field; range is heuristic
            if c_key == "moscow":
                assert pred_res["predicted_price"] > 5_000_000
                assert pred_res["h3_res8"].startswith("8811")
                assert "nlp_view_panoramic" in pred_res.get("nlp_extracted_tags", [])
            elif c_key == "spb":
                assert pred_res["h3_res8"].startswith("8811")
            elif c_key == "saratov":
                assert pred_res["h3_res8"].startswith("8810") or pred_res["h3_res8"].startswith("881")

            exp_resp = client.post("/api/v1/explain", json=payload)
            assert exp_resp.status_code == 200, f"Explain failed for {c_key}: {exp_resp.text}"
            exp_res = exp_resp.json()
            assert len(exp_res["shap_contributions"]) > 0
            if c_key == "moscow":
                values = {item["feature_name"]: item["feature_value"] for item in exp_res["shap_contributions"]}
                assert values["floor_relative"] == 0.4286
                assert "nlp_has_fireplace" in pred_res["nlp_extracted_tags"]
        print("   [OK] /predict и /explain для 3 городов успешно пройдены")

        # 4. Anomalies endpoint (city filtering + lifecycle + include_closed)
        print("\n4. Тестирование GET /api/v1/anomalies (3 города + include_closed) ...")
        for c_key in ("moscow", "spb", "saratov"):
            r_all = client.get(f"/api/v1/anomalies?limit=10&min_undervalued_pct=15.0&city={c_key}&include_closed=true")
            assert r_all.status_code == 200
            d_all = r_all.json()
            assert d_all["total_found"] > 0, f"No anomalies found for {c_key}"
            assert d_all["items"][0]["city"] == c_key
            assert "is_closed" in d_all["items"][0]
            assert "days_on_market" in d_all["items"][0]
            assert "price_history" in d_all["items"][0]

            r_act = client.get(f"/api/v1/anomalies?limit=10&min_undervalued_pct=15.0&city={c_key}&include_closed=false")
            assert r_act.status_code == 200
            d_act = r_act.json()
            assert all(not item["is_closed"] for item in d_act["items"])
            print(
                f"   [{c_key}] total={d_all['total_found']}, active={d_all['active_count']}, "
                f"closed={d_all['closed_count']}, top_discount={d_all['items'][0]['undervalued_pct']}%"
            )
        print("   [OK] /api/v1/anomalies успешно пройден")

        # 5. H3 GeoJSON layers (Res 7, 8, 9 & slices all/active/closed & liquidity)
        print("\n5. Тестирование GET /api/v1/h3-layers (Res 7/8/9 и срезы all/active/closed) ...")
        for res_val, expected_prefix in [(7, "8711"), (8, "8811"), (9, "8911")]:
            resp_h3 = client.get(f"/api/v1/h3-layers?resolution={res_val}&min_listings=1&city=moscow&slice=all")
            assert resp_h3.status_code == 200
            payload_h3 = resp_h3.json()
            assert payload_h3["resolution"] == res_val
            assert payload_h3["slice"] == "all"
            assert payload_h3["total_hexagons"] > 50
            f0 = payload_h3["features"][0]
            assert f0["id"].startswith(expected_prefix), f"Res {res_val} returned {f0['id']}"
            assert "liquidity_pct" in f0["properties"]
            assert "active_count" in f0["properties"]
            assert "closed_count" in f0["properties"]
            assert "median_days_on_market" in f0["properties"]

        for sl in ("active", "closed"):
            resp_sl = client.get(f"/api/v1/h3-layers?resolution=8&min_listings=1&city=saratov&slice={sl}")
            assert resp_sl.status_code == 200
            d_sl = resp_sl.json()
            assert d_sl["slice"] == sl
            assert d_sl["total_hexagons"] > 10
            print(f"   [saratov res=8 slice={sl}] гексагонов: {d_sl['total_hexagons']}")
        print("   [OK] /api/v1/h3-layers успешно пройден")

        # 6. Check-actuality & Price-history (изолированно во временной директории, без записи в data/ и ClickHouse)
        print("\n6. Тестирование POST /api/v1/check-actuality и GET /api/v1/price-history ...")
        engine = api_main.get_engine()
        sample_offer = client.get("/api/v1/anomalies?limit=1&city=saratov&include_closed=false").json()["items"][0]
        oid = sample_offer["offer_id"]
        old_p = sample_offer["actual_price"]
        new_p = round(old_p * 0.95, 0)

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_proc = Path(tmpdir) / "processed"
            tmp_raw = Path(tmpdir) / "raw"
            tmp_proc.mkdir(parents=True)
            tmp_raw.mkdir(parents=True)
            orig_proc = engine.processed_data_root
            orig_raw = engine.raw_data_root
            orig_ch_host = engine.clickhouse_host
            engine.processed_data_root = tmp_proc
            engine.raw_data_root = tmp_raw
            engine.clickhouse_host = ""
            try:
                with patch(
                    "ml_service.api.inference.check_single_offer_actuality",
                    return_value={
                        "offer_id": oid,
                        "city": "saratov",
                        "source": sample_offer["source"],
                        "url": sample_offer.get("url") or "",
                        "checked_at": "2026-11-25T12:00:00+00:00",
                        "is_closed": False,
                        "status": "active",
                        "price": new_p,
                        "price_old": old_p,
                        "price_change_pct": -5.0,
                        "days_on_market": 1,
                        "closed_at": None,
                        "price_changed": True,
                        "check_method": "http",
                        "message": "Цена снижена на 5%",
                    },
                ):
                    chk_resp = client.post(
                        "/api/v1/check-actuality",
                        json={"offer_id": oid, "city": "saratov", "url": sample_offer.get("url")},
                    )
                    assert chk_resp.status_code == 200, chk_resp.text
                    chk_data = chk_resp.json()
                    assert chk_data["price_changed"] is True
                    assert chk_data["actual_price"] == new_p
                    assert len(chk_data["price_history"]) >= 1

                    ph_resp = client.get(f"/api/v1/price-history/{oid}?city=saratov")
                    assert ph_resp.status_code == 200
                    assert len(ph_resp.json()["history"]) >= 1
            finally:
                engine.processed_data_root = orig_proc
                engine.raw_data_root = orig_raw
                engine.clickhouse_host = orig_ch_host
                engine.reload()
        print("   [OK] /check-actuality и /price-history успешно пройдены")

        # 7. Регрессионные проверки: пустые /anomalies, only_closed, unknown city 422, капча-редирект
        print("\n7. Регрессионные проверки (пустой /anomalies, only_closed, unknown city, captcha fallback) ...")
        r_empty = client.get("/api/v1/anomalies?limit=10&min_undervalued_pct=89.0&city=moscow&include_closed=false")
        assert r_empty.status_code == 200, f"Expected 200 on empty anomalies, got {r_empty.status_code}: {r_empty.text}"
        assert r_empty.json()["items"] == []

        r_only_closed = client.get("/api/v1/anomalies?limit=20&min_undervalued_pct=15.0&city=moscow&only_closed=true")
        assert r_only_closed.status_code == 200
        assert len(r_only_closed.json()["items"]) > 0
        assert all(item["is_closed"] for item in r_only_closed.json()["items"])

        assert client.get("/api/v1/anomalies?city=unknown_city").status_code in (400, 422)
        assert client.get("/api/v1/h3-layers?city=unknown_city").status_code in (400, 422)
        assert client.get("/api/v1/price-history/123?city=unknown_city").status_code in (400, 422)
        assert client.get("/api/v1/model-info?city=unknown_city").status_code in (400, 422)
        bad_pred = client.post("/api/v1/predict", json={**city_payloads["moscow"], "city": "novosibirsk_unknown"})
        assert bad_pred.status_code in (400, 422)
        ru_alias = client.get("/api/v1/anomalies?limit=2&city=Москва")
        assert ru_alias.status_code == 200

        # Captcha 302 redirect regression in _http_fallback_check_single_offer
        from ml_service.api.inference import _http_fallback_check_single_offer

        class _FakeHttpxResp:
            def __init__(self, status_code, url, text):
                self.status_code = status_code
                self.url = url
                self.text = text

        with patch(
            "httpx.get",
            return_value=_FakeHttpxResp(
                200,
                "https://realty.yandex.ru/showcaptcha?retpath=https%3A%2F%2Frealty.yandex.ru%2Foffer%2F4017848713426750366%2F",
                "<html><body>Подтвердите, что запросы отправляли вы</body></html>",
            ),
        ):
            fb = _http_fallback_check_single_offer("4017848713426750366", "moscow")
            assert fb["status"] == "unknown", fb
            assert fb["is_closed"] is False, fb

        for code in (401, 403, 429, 503):
            with patch(
                "httpx.get",
                return_value=_FakeHttpxResp(
                    code,
                    f"https://realty.yandex.ru/ratelimit-{code}",
                    f"<html><body>HTTP {code}</body></html>",
                ),
            ):
                fb_rl = _http_fallback_check_single_offer("4017848713426750366", "moscow")
                assert fb_rl["status"] == "unknown", (code, fb_rl)
                assert fb_rl["is_closed"] is False, (code, fb_rl)

        # Валидация offer_id и SSRF-защита url на POST /api/v1/check-actuality
        assert client.post("/api/v1/check-actuality", json={"offer_id": "test' OR 1=1", "city": "moscow"}).status_code == 422
        assert client.post(
            "/api/v1/check-actuality",
            json={"offer_id": "4017848713426750366", "city": "moscow", "url": "http://clickhouse:8123/ping"},
        ).status_code == 422
        assert client.post(
            "/api/v1/check-actuality",
            json={"offer_id": "4017848713426750366", "city": "moscow", "url": "http://127.0.0.1/admin"},
        ).status_code == 422
        assert client.post(
            "/api/v1/check-actuality",
            json={"offer_id": "4017848713426750366", "city": "moscow", "url": "https://evil-yandex.ru/offer/1/"},
        ).status_code == 422

        # Повторный check-actuality с неизменной ценой и отсутствующий offer_id без загрязнения JSONL
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_proc = Path(tmpdir) / "processed"
            tmp_raw = Path(tmpdir) / "raw"
            (tmp_proc / "moscow").mkdir(parents=True)
            (tmp_raw / "moscow").mkdir(parents=True)
            orig_proc = engine.processed_data_root
            orig_raw = engine.raw_data_root
            orig_ch_host = engine.clickhouse_host
            engine.processed_data_root = tmp_proc
            engine.raw_data_root = tmp_raw
            engine.clickhouse_host = ""
            try:
                sample_msk = client.get("/api/v1/anomalies?limit=1&city=moscow&include_closed=false").json()["items"][0]
                m_oid = sample_msk["offer_id"]
                m_new_p = round(sample_msk["actual_price"] * 0.9, 0)
                with patch(
                    "ml_service.api.inference.check_single_offer_actuality",
                    return_value={
                        "offer_id": m_oid,
                        "city": "moscow",
                        "source": sample_msk["source"],
                        "url": sample_msk.get("url") or "",
                        "checked_at": "2026-11-25T14:00:00+00:00",
                        "is_closed": False,
                        "status": "active",
                        "price": m_new_p,
                        "price_old": sample_msk["actual_price"],
                        "price_change_pct": -10.0,
                        "days_on_market": 1,
                        "closed_at": None,
                        "price_changed": True,
                        "check_method": "http",
                        "message": "Цена изменилась",
                    },
                ):
                    r1 = client.post("/api/v1/check-actuality", json={"offer_id": m_oid, "city": "moscow"})
                    assert r1.status_code == 200 and r1.json()["price_changed"] is True
                    r2 = client.post("/api/v1/check-actuality", json={"offer_id": m_oid, "city": "moscow"})
                    assert r2.status_code == 200 and r2.json()["price_changed"] is False
                    ph_lines = (tmp_proc / "moscow" / "price_history.jsonl").read_text(encoding="utf-8").splitlines()
                    assert len(ph_lines) == 1, f"Expected 1 price_history row, got {len(ph_lines)}"

                # Несуществующий offer_id не должен создавать записи в JSONL
                with patch(
                    "ml_service.api.inference.check_single_offer_actuality",
                    return_value={
                        "offer_id": "nonexistent_999999",
                        "city": "moscow",
                        "source": "yandex",
                        "url": "https://realty.yandex.ru/offer/nonexistent_999999/",
                        "checked_at": "2026-11-25T14:01:00+00:00",
                        "is_closed": True,
                        "status": "closed",
                        "price": None,
                        "price_old": None,
                        "price_change_pct": None,
                        "days_on_market": 0,
                        "closed_at": "2026-11-25T14:01:00+00:00",
                        "price_changed": False,
                        "check_method": "http",
                        "message": "HTTP 404",
                    },
                ):
                    r_non = client.post(
                        "/api/v1/check-actuality",
                        json={"offer_id": "nonexistent_999999", "city": "moscow"},
                    )
                    assert r_non.status_code == 200
                    assert r_non.json()["status"] == "closed"
                    state_lines = (tmp_proc / "moscow" / "actuality_state.jsonl").read_text(encoding="utf-8").splitlines()
                    assert all("nonexistent_999999" not in line for line in state_lines)
            finally:
                engine.processed_data_root = orig_proc
                engine.raw_data_root = orig_raw
                engine.clickhouse_host = orig_ch_host
                engine.reload()
        print("   [OK] Все регрессионные проверки пройдены")

        # 8. Reload endpoint
        print("\n8. Тестирование POST /api/v1/reload ...")
        r_rel = client.post("/api/v1/reload")
        assert r_rel.status_code == 200
        assert r_rel.json()["status"] == "reloaded"
        print("   [OK] /api/v1/reload успешно пройден")

    print("\n" + "=" * 65)
    print("ВСЕ ТЕСТЫ 3-ГОРОДСКОГО ML API УСПЕШНО ПРОЙДЕНЫ!")
    print("=" * 65)


if __name__ == "__main__":
    test_api_endpoints()
