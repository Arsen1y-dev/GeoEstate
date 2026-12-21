"""
Движок инференса, XAI (TreeSHAP) и трекинга жизненного цикла для 3 целевых городов:
Москва (moscow), Санкт-Петербург (spb), Саратов (saratov).

Использует реальные обученные per-city модели CatBoost, локальные KD-деревья OSM POI,
слои H3 (Res 7, 8, 9) со срезами all/active/closed, и живую проверку актуальности.
"""

from __future__ import annotations

import json
import hashlib
from ml_service.api import quality_projection as projection, offer_quality as quality
import logging
import math
import os
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional, Tuple

import catboost as cb
import h3
import numpy as np
import pandas as pd
import shap

from ml_service.api.schemas import (
    AnomaliesResponse,
    AnomalyListingItem,
    ApartmentFeatureInput,
    CheckActualityResponse,
    ConfidenceInterval,
    ExplanationResponse,
    GeoJSONFeature,
    GeoJSONGeometry,
    H3LayerGeoJSONResponse,
    ModelInfoResponse,
    PredictionResponse,
    PriceHistoryPoint,
    PriceHistoryResponse,
    ShapFactorContribution,
    SpatialMetricsSummary,
    normalize_city_name,
)
from ml_service.price_features import (
    LOG_PPM, RADII, contributions_rub, housing_grade, load_spatial_engine, location_features, price_rub,
)
from ml_service.price_history import LocalPrices, PriceIndex
from parser.schema import compute_days_on_market, compute_price_change_pct, utc_now_iso
from pipeline.feature_engineering.nlp_extractor import DOMAIN_PATTERNS
from pipeline.feature_engineering.spatial_metrics import SpatialMetricsEngine

logger = logging.getLogger("InferenceEngine")


def _http_fallback_check_single_offer(
    offer_id: str,
    city: str,
    url: str = "",
    source: str = "yandex",
    fetcher: Optional[Callable[[str, str], Dict[str, Any]]] = None,
    **_: Any,
) -> Dict[str, Any]:
    """Легковесная HTTP-проверка актуальности без bs4/selenium (fallback для .venv_ml)."""
    import re
    import httpx

    now_iso = utc_now_iso()
    resolved_url = (url or "").strip() or (f"https://realty.yandex.ru/offer/{offer_id}/" if source == "yandex" and offer_id else "")
    if fetcher is not None:
        probe = fetcher(resolved_url, source)
    elif not resolved_url:
        probe = {"status": "unknown", "price": None, "message": "URL объявления не найден"}
    else:
        try:
            resp = httpx.get(
                resolved_url,
                headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36"},
                timeout=10.0,
                follow_redirects=True,
            )
            html = resp.text or ""
            low_html = html.lower()
            low_url = str(resp.url).lower()
            captcha_url_markers = ("showcaptcha", "smartcaptcha", "captcha", "xpvnsulc", "/blocked")
            captcha_html_markers = (
                "showcaptcha",
                "smartcaptcha",
                "вы не робот",
                "подтвердите, что запросы",
                "доступ ограничен",
                "мы хотим убедиться",
                "проверка безопасности",
            )
            if resp.status_code in (404, 410):
                probe = {"status": "closed", "price": None, "message": f"HTTP {resp.status_code}: объявление снято или удалено"}
            elif any(m in low_url for m in captcha_url_markers) or any(m in low_html for m in captcha_html_markers):
                probe = {"status": "unknown", "price": None, "message": "Обнаружена капча/антибот-блокировка"}
            elif resp.status_code in (401, 403, 429, 503):
                probe = {
                    "status": "unknown",
                    "price": None,
                    "message": f"HTTP {resp.status_code}: временное ограничение доступа или защита от ботов",
                }
            elif "объявление снято" in low_html or (source == "yandex" and "/offer/" not in low_url):
                probe = {"status": "closed", "price": None, "message": f"HTTP {resp.status_code}: объявление снято или удалено"}
            else:
                m_price = re.search(r'"price"\s*:\s*(\d+(?:\.\d+)?)', html)
                price_val = float(m_price.group(1)) if m_price and float(m_price.group(1)) > 100_000 else None
                if resp.status_code == 200 and price_val is not None:
                    probe = {"status": "active", "price": price_val, "message": "Объявление активно (HTTP JSON-LD)"}
                else:
                    probe = {"status": "unknown", "price": None, "message": f"HTTP {resp.status_code}: не удалось извлечь цену"}
        except Exception as exc:
            probe = {"status": "unknown", "price": None, "message": f"HTTP-ошибка при проверке: {exc}"}

    st = str(probe.get("status") or "unknown")
    is_closed = st == "closed"
    return {
        "offer_id": str(offer_id),
        "city": city,
        "source": source,
        "url": resolved_url,
        "checked_at": now_iso,
        "is_closed": is_closed,
        "status": st,
        "price": probe.get("price"),
        "price_old": None,
        "price_change_pct": None,
        "days_on_market": 0,
        "closed_at": now_iso if is_closed else None,
        "price_changed": False,
        "check_method": "http",
        "message": str(probe.get("message") or ""),
    }


def check_single_offer_actuality(**kwargs: Any) -> Dict[str, Any]:
    """Делегирует проверку в parser.actuality_checker или использует httpx fallback при отсутствии bs4/selenium."""
    try:
        from parser.actuality_checker import check_single_offer_actuality as _real_checker
        return _real_checker(**kwargs)
    except ImportError as exc:
        logger.debug("parser.actuality_checker недоступен (%s); используется httpx fallback", exc)
        return _http_fallback_check_single_offer(**kwargs)


class ModelCityUnavailable(ValueError):
    """A recognized city cannot use another city's forecast, even during startup."""

    def __init__(self, city: str):
        self.city = city
        super().__init__(f"Для города {city} нет готовой модели оценки.")


TARGET_CITIES: Tuple[str, ...] = ("moscow", "spb", "saratov")

CITY_CONFIG: Dict[str, Dict[str, Any]] = {
    "moscow": {
        "display_name": "Москва",
        "center_lat": 55.7539,
        "center_lon": 37.6208,
        "bbox": (55.1, 56.2, 36.7, 38.4),
        "min_price": 2_000_000.0,
    },
    "spb": {
        "display_name": "Санкт-Петербург",
        "center_lat": 59.9343,
        "center_lon": 30.3351,
        "bbox": (59.45, 60.35, 29.4, 31.1),
        "min_price": 1_000_000.0,
    },
    "saratov": {
        "display_name": "Саратов",
        "center_lat": 51.5336,
        "center_lon": 46.0343,
        "bbox": (51.2, 52.1, 45.5, 49.0),
        "min_price": 400_000.0,
    },
}

FEATURE_NAMES_RU: Dict[str, str] = {
    "latitude": "Расположение с севера на юг",
    "longitude": "Расположение с запада на восток",
    "housing_grade": "Класс жилья",
    "rooms": "Количество комнат",
    "area_total": "Общая площадь (м²)",
    "area_living": "Жилая площадь (м²)",
    "area_kitchen": "Площадь кухни (м²)",
    "floor": "Этаж",
    "floors_total": "Этажность дома",
    "ceiling_height": "Высота потолков (м)",
    "building_year": "Год постройки",
    "building_age": "Возраст дома (лет)",
    "floor_relative": "Относительный этаж",
    "is_first_floor": "Первый этаж",
    "is_last_floor": "Последний этаж",
    "dist_center_km": "Расстояние до центра (км)",
    "is_newbuilding": "Новостройка",
    "is_studio": "Студия",
    "is_apartments": "Апартаменты",
    "bathroom_separate": "Раздельный санузел",
    "bathroom_combined": "Совмещенный санузел",
    "windows_courtyard": "Окна во двор",
    "windows_street": "Окна на улицу",
    "renovation_design": "Дизайнерский ремонт",
    "renovation_euro": "Евроремонт",
    "renovation_cosmetic": "Косметический ремонт",
    "renovation_needs_repair": "Требует ремонта",
    "has_furniture": "Наличие мебели",
    "has_appliances": "Наличие техники",
    "building_brick": "Кирпичный дом",
    "building_monolith": "Монолитный дом",
    "building_panel": "Панельный дом",
    "has_passenger_elevator": "Пассажирский лифт",
    "has_freight_elevator": "Грузовой лифт",
    "parking_underground": "Подземная парковка",
    "deal_direct": "Прямая продажа",
    "dist_metro_m": "Расстояние до метро (м)",
    "count_metro_1000m": "Станций метро в радиусе 1 км",
    "dist_schools_m": "Расстояние до школы (м)",
    "count_schools_1000m": "Школ в радиусе 1 км",
    "dist_parks_m": "Расстояние до парка (м)",
    "count_parks_1000m": "Парков в радиусе 1 км",
    "dist_malls_m": "Расстояние до ТЦ (м)",
    "count_malls_1000m": "ТЦ в радиусе 1 км",
    "dist_healthcare_m": "Расстояние до поликлиники (м)",
    "count_healthcare_1000m": "Медучреждений в 1 км",
    "urban_quality_index": "Индекс инфраструктуры Q(h)",
    "h3_res8": "Гексагон H3 Res 8",
    "h3_res9": "Гексагон H3 Res 9",
    "nlp_view_panoramic": "NLP: Панорамное остекление / окна в пол",
    "nlp_view_water_or_kremlin": "NLP: Вид на набережную / воду / центр",
    "nlp_view_park": "NLP: Вид на парк / зеленый массив",
    "nlp_view_courtyard": "NLP: Тихий зеленый двор",
    "nlp_has_dressing_room": "NLP: Гардеробная комната",
    "nlp_has_master_bedroom": "NLP: Мастер-спальня со своим санузлом",
    "nlp_has_fireplace": "NLP: Действующий камин",
    "nlp_has_terrace_penthouse": "NLP: Терраса / пентхаус / 2 уровня",
    "nlp_has_laundry_or_storage": "NLP: Постирочная / кладовая",
    "nlp_is_club_house": "NLP: Клубный дом / приватный комплекс",
    "nlp_renov_designer_luxury": "NLP: Авторский дизайнерский проект",
    "nlp_renov_white_box": "NLP: Предчистовая отделка (White Box)",
    "nlp_renov_needs_work": "NLP: Черновая / под ремонт",
    "nlp_security_concierge": "NLP: Охрана 24/7 и консьерж-сервис",
    "nlp_deal_free_sale": "NLP: Свободная продажа",
    "nlp_deal_mortgage_ready": "NLP: Подходит под ипотеку",
    "nlp_deal_single_owner": "NLP: 1 взрослый собственник / без обременений",
}

for layer, name in {
    "metro": "Станции метро", "schools": "Школы", "parks": "Парки",
    "malls": "Торговые центры", "healthcare": "Медучреждения",
}.items():
    for radius in RADII:
        FEATURE_NAMES_RU[f"osm_{layer}_count_{radius}m"] = f"{name} в радиусе {radius} м"
    FEATURE_NAMES_RU[f"osm_{layer}_fifth_m"] = f"{name} — расстояние до пятого ближайшего объекта (м)"


_LISTINGS_LIGHT_COLS = {
    "offer_id",
    "source",
    "city",
    "address",
    "url",
    "price",
    "price_old",
    "price_change_pct",
    "price_per_m2",
    "is_closed",
    "first_seen_at",
    "last_checked_at",
    "closed_at",
    "days_on_market",
    "parsed_at",
    "h3_res7",
    "h3_res8",
    "h3_res9",
    "urban_quality_index",
}


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Вычисляет ортодромическое расстояние между двумя точками на сфере (в км)."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)
    a = math.sin(delta_phi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2.0) ** 2
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return 6371.0 * c


def _safe_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if val is None or (isinstance(val, float) and math.isnan(val)):
        return False
    if isinstance(val, (int, float)):
        return int(val) != 0
    return str(val).strip().lower() in ("1", "true", "yes", "да")


def _safe_float(val: Any, default: Optional[float] = None) -> Optional[float]:
    if val is None:
        return default
    if isinstance(val, (int, float)):
        try:
            f = float(val)
            return default if math.isnan(f) else f
        except Exception:
            return default
    s = str(val).strip().replace("\xa0", "").replace(" ", "")
    if not s or s.lower() in ("nan", "none", "null", "na"):
        return default
    try:
        return float(s)
    except ValueError:
        return default


def _safe_int(val: Any, default: Optional[int] = None) -> Optional[int]:
    f = _safe_float(val, default=None)
    if f is None:
        return default
    return int(round(f))


def _safe_str(val: Any, default: str = "") -> str:
    if val is None or (isinstance(val, float) and math.isnan(val)):
        return default
    s = str(val).strip()
    if s.lower() in ("nan", "none", "null"):
        return default
    return s


def _normalize_city(city: Optional[str]) -> str:
    return normalize_city_name(city)


def _escape_ch_str(val: Any) -> str:
    """Экранирует строковые значения для ClickHouse SQL-литералов."""
    return str(val if val is not None else "").replace("\\", "\\\\").replace("'", "\\'")


def _format_ch_dt(iso_str: Optional[str]) -> Optional[str]:
    if not iso_str:
        return None
    try:
        s = iso_str.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
        return dt.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    except Exception:
        return None


def price_inputs(city, path):
    """Reuse the signed-off city projection, or apply identical checks to raw data."""
    selected = projection.select(city, path)
    from ml_service.price_history import COLUMNS
    fields = COLUMNS | (quality.FIELDS if selected == path else {"_scope_result"})
    frame = pd.read_csv(selected, usecols=lambda c: c in fields, dtype={"offer_id": str}, low_memory=False)
    if selected != path:
        return frame.loc[frame["_scope_result"] == "ok"].drop(columns="_scope_result")
    evidence = frame.reindex(columns=sorted(quality.FIELDS | {"latitude","longitude"})).fillna("")
    return frame.loc[[not quality.static_reason(city,row) for row in evidence.to_dict("records")]]


def version_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str, ensure_ascii=False).encode()).hexdigest()


class RealEstateInferenceEngine:
    """Мультигородской синглтон сервис инференса, TreeSHAP XAI, H3-слоёв и проверки актуальности."""

    def __init__(
        self,
        project_root: Optional[Path] = None,
        models_dir: Optional[Path] = None,
        geo_osm_dir: Optional[Path] = None,
        processed_data_root: Optional[Path] = None,
        raw_data_root: Optional[Path] = None,
    ):
        self.project_root = project_root or Path(__file__).resolve().parent.parent.parent
        self.models_dir = models_dir or (self.project_root / "ml_service" / "models")
        self.geo_osm_dir = geo_osm_dir or (self.project_root / "data" / "geo_osm")
        self.processed_data_root = processed_data_root or (self.project_root / "data" / "processed")
        self.raw_data_root = raw_data_root or (self.project_root / "data" / "raw")

        self.clickhouse_host = os.environ.get("CLICKHOUSE_HOST", "127.0.0.1")
        self.clickhouse_port = int(os.environ.get("CLICKHOUSE_PORT", "8123"))
        self.clickhouse_db = os.environ.get("CLICKHOUSE_DB", "real_estate")

        self.models: Dict[str, cb.CatBoostRegressor] = {}
        self.quick_models: dict[str, cb.CatBoostRegressor] = {}
        self.explainers: Dict[str, shap.TreeExplainer] = {}
        self.city_metadata: Dict[str, Dict[str, Any]] = {}
        self.combined_metadata: Dict[str, Any] = {}
        self.spatial_engines: Dict[str, SpatialMetricsEngine] = {}
        self.anomalies_by_city: Dict[str, pd.DataFrame] = {}
        self.h3_analytics_cache: Dict[Tuple[str, int, str], pd.DataFrame] = {}
        self.h3_volatility_maps: Dict[str, Dict[str, float]] = {}
        self._listings_df_cache: Dict[str, pd.DataFrame] = {}
        self._h3_boundary_cache: Dict[str, List[List[float]]] = {}

        # Живые обновления и кэш истории цен (не зависят от доступности ClickHouse)
        self.live_offer_overrides: Dict[str, Dict[str, Dict[str, Any]]] = {c: {} for c in TARGET_CITIES}
        self.price_history_cache: Dict[str, Dict[str, List[Dict[str, Any]]]] = {c: {} for c in TARGET_CITIES}

        # Обратно-совместимые атрибуты для healthcheck/тестов
        self.model: Optional[cb.CatBoostRegressor] = None
        self.explainer: Optional[shap.TreeExplainer] = None
        self.spatial_engine: Optional[SpatialMetricsEngine] = None
        self.metadata: Dict[str, Any] = {}
        self.anomalies_df: Optional[pd.DataFrame] = None

        self._load_all()

    def _preload_h3_from_clickhouse(self) -> int:
        """Предзагружает агрегированные H3-срезы (all/active/closed, res 7/8/9) из ClickHouse за <1с."""
        if not self.clickhouse_host:
            return 0
        try:
            ping_req = urllib.request.Request(
                f"http://{self.clickhouse_host}:{self.clickhouse_port}/ping", method="GET"
            )
            with urllib.request.urlopen(ping_req, timeout=1.0) as resp:
                if resp.read().decode("utf-8").strip() != "Ok.":
                    return 0

            sql = (
                "SELECT h3_index, resolution, slice_type, city, listings_count, active_count, "
                "closed_count, closed_share_pct, median_days_on_market, price_per_m2_median, "
                "price_per_m2_mean, price_per_m2_std, urban_quality_index_mean, centroid_lat, centroid_lon "
                f"FROM {self.clickhouse_db}.h3_hex_analytics FINAL FORMAT JSONEachRow"
            )
            q = urllib.parse.urlencode({"database": self.clickhouse_db})
            req = urllib.request.Request(
                f"http://{self.clickhouse_host}:{self.clickhouse_port}/?{q}",
                data=sql.encode("utf-8"),
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                raw = resp.read().decode("utf-8")
        except Exception as exc:
            logger.debug("Предзагрузка H3 из ClickHouse пропущена: %s", exc)
            return 0

        grouped: Dict[Tuple[str, int, str], List[Dict[str, Any]]] = {}
        for line in raw.splitlines():
            s = line.strip()
            if not s:
                continue
            try:
                rec = json.loads(s)
            except json.JSONDecodeError:
                continue
            c_key = str(rec.get("city") or "").strip().lower()
            res = int(rec.get("resolution") or 0)
            sl = str(rec.get("slice_type") or "all").strip().lower()
            h3_idx = str(rec.get("h3_index") or "").strip()
            if c_key not in TARGET_CITIES or res not in (7, 8, 9) or sl not in ("all", "active", "closed") or not h3_idx:
                continue
            grouped.setdefault((c_key, res, sl), []).append(
                {
                    f"h3_res{res}": h3_idx,
                    "listings_count": int(rec.get("listings_count") or 0),
                    "active_count": int(rec.get("active_count") or 0),
                    "closed_count": int(rec.get("closed_count") or 0),
                    "liquidity_pct": float(rec.get("closed_share_pct") or 0.0),
                    "median_days_on_market": float(rec.get("median_days_on_market") or 0.0),
                    "price_per_m2_median": float(rec.get("price_per_m2_median") or 0.0),
                    "price_per_m2_mean": float(rec.get("price_per_m2_mean") or 0.0),
                    "price_per_m2_std": float(rec.get("price_per_m2_std") or 0.0),
                    "urban_quality_index_mean": float(rec.get("urban_quality_index_mean") or 0.0),
                    "centroid_lat": float(rec.get("centroid_lat") or 0.0),
                    "centroid_lon": float(rec.get("centroid_lon") or 0.0),
                }
            )

        for key, rows in grouped.items():
            if rows:
                self.h3_analytics_cache[key] = pd.DataFrame(rows)

        if grouped:
            logger.info("Предзагружено %d H3-слоёв из ClickHouse h3_hex_analytics", len(grouped))
        return len(grouped)

    def _load_all(self) -> None:
        """Загружает модели, SHAP-эксплейнеры, OSM KDTree, H3-аналитику, аномалии и историю цен для всех 3 городов."""
        self.models.clear()
        self.quick_models.clear()
        self.explainers.clear()
        self.city_metadata.clear()
        self.spatial_engines.clear()
        self.anomalies_by_city.clear()
        self.h3_analytics_cache.clear()
        self.h3_volatility_maps.clear()
        self._listings_df_cache.clear()
        self.model_versions = {}
        self.snapshot_versions = {}
        root = Path(__file__).parent
        self.preprocessing_version = version_hash([projection.digest(f) for f in (
            Path(__file__), root/"schemas.py", root/"offer_quality.py", root/"quality_projection.py",
            root.parent/"price_features.py", root.parent/"price_history.py")])
        self.price_indexes: Dict[str, PriceIndex] = {}
        self.live_offer_overrides = {c: {} for c in TARGET_CITIES}
        self.price_history_cache = {c: {} for c in TARGET_CITIES}

        combined_meta_path = self.models_dir / "evaluation_metrics.json"
        if combined_meta_path.exists():
            with open(combined_meta_path, "r", encoding="utf-8") as f:
                self.combined_metadata = json.load(f)

        self._preload_h3_from_clickhouse()

        for city_key in TARGET_CITIES:
            # 1. Метаданные города
            city_meta_path = self.models_dir / f"evaluation_metrics_{city_key}.json"
            if city_meta_path.exists():
                with open(city_meta_path, "r", encoding="utf-8") as f:
                    self.city_metadata[city_key] = json.load(f)
            elif isinstance(self.combined_metadata.get("cities"), dict) and city_key in self.combined_metadata["cities"]:
                self.city_metadata[city_key] = self.combined_metadata["cities"][city_key]
            elif city_key == "moscow" and self.combined_metadata:
                self.city_metadata[city_key] = self.combined_metadata

            # 2. CatBoost модель + TreeSHAP Explainer
            model_path = self.models_dir / f"catboost_spatial_{city_key}.cbm"
            if model_path.exists():
                model = cb.CatBoostRegressor()
                model.load_model(str(model_path))
                features = self.city_metadata.get(city_key, {}).get("features", {}).get("all_features")
                if features and features != model.feature_names_:
                    raise ValueError(f"{city_key}: model and feature metadata do not match")
                self.model_versions[city_key,False] = projection.digest(model_path)
                self.models[city_key] = model
                quick_path = self.models_dir / f"catboost_quick_{city_key}.cbm"
                if quick_path.exists() and self.city_metadata.get(city_key, {}).get("target") == LOG_PPM:
                    quick = cb.CatBoostRegressor().load_model(str(quick_path))
                    if not set(quick.feature_names_).issubset(model.feature_names_):
                        raise ValueError(f"{city_key}: quick model uses unavailable features")
                    self.model_versions[city_key,True] = projection.digest(quick_path)
                    self.quick_models[city_key] = quick
                self.explainers[city_key] = shap.TreeExplainer(model)
                logger.info("[%s] Загружена модель %s", city_key, model_path.name)
            else:
                logger.warning("[%s] Файл модели не найден: %s", city_key, model_path)

            # 3. Локальный SpatialMetricsEngine (строго по POI данного города!)
            self.spatial_engines[city_key] = load_spatial_engine(self.geo_osm_dir, city_key)

            # 4. Инвестиционные аномалии города
            anom_path = self.models_dir / f"undervalued_anomalies_{city_key}.csv"
            if anom_path.exists():
                self.anomalies_by_city[city_key] = pd.read_csv(anom_path, low_memory=False)
                logger.info("[%s] Загружено %d аномалий", city_key, len(self.anomalies_by_city[city_key]))

            # 5. Предзагрузка H3 Res 7, 8, 9 (срез 'all' fallback с диска) и волатильности Res 8
            vol_map: Dict[str, float] = {}
            city_proc_dir = self.processed_data_root / city_key
            for res in (7, 8, 9):
                h3_df = self.h3_analytics_cache.get((city_key, res, "all"))
                if h3_df is None:
                    h3_path = city_proc_dir / f"h3_res{res}_analytics.csv"
                    if h3_path.exists():
                        h3_df = pd.read_csv(h3_path)
                        self.h3_analytics_cache[(city_key, res, "all")] = h3_df
                if res == 8 and h3_df is not None:
                    for r in h3_df.to_dict("records"):
                        h_id = str(r.get("h3_res8", ""))
                        mean_p = _safe_float(r.get("price_per_m2_mean") or r.get("Цена за м²_mean"), 0.0) or 0.0
                        std_p = _safe_float(r.get("price_per_m2_std") or r.get("Цена за м²_std"), 0.0) or 0.0
                        if h_id and mean_p > 0 and std_p > 0:
                            vol_map[h_id] = float(np.clip(std_p / mean_p, 0.12, 0.28))
            self.h3_volatility_maps[city_key] = vol_map

            # 6. Загрузка локальных журналов актуальности и истории цен
            offers = city_proc_dir / "enriched_listings.csv"
            self.snapshot_versions[city_key] = projection.digest(offers) if offers.exists() else None
            if self.city_metadata.get(city_key, {}).get("target") == LOG_PPM and offers.exists():
                self.price_indexes[city_key] = PriceIndex(city_key, price_inputs(city_key, offers))
            self._load_local_lifecycle_logs(city_key)

        if not self.models:
            raise FileNotFoundError(f"Ни одна модель CatBoost не найдена в {self.models_dir}")

        primary_city = "moscow" if "moscow" in self.models else next(iter(self.models))
        self.model = self.models[primary_city]
        self.explainer = self.explainers[primary_city]
        self.spatial_engine = self.spatial_engines[primary_city]
        self.metadata = self.city_metadata.get(primary_city, {})
        self.anomalies_df = self.anomalies_by_city.get(primary_city)

        logger.info("Мультигородской инференс-движок готов (города: %s)", list(self.models.keys()))

    def _load_local_lifecycle_logs(self, city_key: str) -> None:
        """Читает локальные JSONL-журналы actuality_state и price_history для города."""
        index = self.price_indexes.get(city_key)
        for base_dir in (self.raw_data_root / city_key, self.processed_data_root / city_key):
            state_path = base_dir / "actuality_state.jsonl"
            if state_path.exists() and state_path.stat().st_size > 0:
                with open(state_path, "r", encoding="utf-8", errors="replace") as f:
                    for line in f:
                        raw = line.strip()
                        if not raw:
                            continue
                        try:
                            st = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        if not isinstance(st, dict) or quality.failed_check(st):
                            continue
                        if index is not None:
                            index.observe_record(st)
                        oid = str(st.get("offer_id") or "").strip()
                        if not oid:
                            continue
                        prev = self.live_offer_overrides[city_key].get(oid, {})
                        st_ts = str(st.get("last_checked_at") or st.get("checked_at") or "")
                        prev_ts = str(prev.get("last_checked_at") or "")
                        if not prev or st_ts >= prev_ts:
                            self.live_offer_overrides[city_key][oid] = st

            ph_path = base_dir / "price_history.jsonl"
            if ph_path.exists() and ph_path.stat().st_size > 0:
                with open(ph_path, "r", encoding="utf-8", errors="replace") as f:
                    for line in f:
                        raw = line.strip()
                        if not raw:
                            continue
                        try:
                            pt = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        if not isinstance(pt, dict) or quality.failed_check(pt):
                            continue
                        if index is not None:
                            index.observe_record(pt)
                        oid = str(pt.get("offer_id") or "").strip()
                        price_val = _safe_float(pt.get("price"), None)
                        if not oid or price_val is None or price_val <= 0:
                            continue
                        self.price_history_cache[city_key].setdefault(oid, []).append(
                            {
                                "price": float(price_val),
                                "checked_at": str(pt.get("checked_at") or utc_now_iso()),
                                "is_closed": _safe_bool(pt.get("is_closed")),
                            }
                        )

    def _get_city_listings_df(self, city_key: str) -> Optional[pd.DataFrame]:
        """Лениво загружает облегченную таблицу объявлений города для динамических срезов H3."""
        if city_key in self._listings_df_cache:
            return self._listings_df_cache[city_key]
        csv_path = self.processed_data_root / city_key / "enriched_listings.csv"
        if not csv_path.exists():
            return None
        df = pd.read_csv(csv_path, usecols=lambda c: c in _LISTINGS_LIGHT_COLS, low_memory=False)
        self._listings_df_cache[city_key] = df
        return df

    def _get_city_engine_bundle(
        self, city: Optional[str]
    ) -> Tuple[str, cb.CatBoostRegressor, shap.TreeExplainer, SpatialMetricsEngine, Dict[str, Any]]:
        city_key = _normalize_city(city)
        if city_key not in self.models or city_key not in self.explainers or city_key not in self.spatial_engines:
            raise ModelCityUnavailable(city_key)
        return (
            city_key,
            self.models[city_key],
            self.explainers[city_key],
            self.spatial_engines[city_key],
            self.city_metadata.get(city_key, {}),
        )

    @staticmethod
    def _extract_nlp_tags(inp: ApartmentFeatureInput) -> List[str]:
        """Извлекает доменные теги из тех же текстовых полей карточки, что и offline enrichment."""
        active_tags = set()
        if inp.nlp_tags:
            for t in inp.nlp_tags:
                if t in DOMAIN_PATTERNS:
                    active_tags.add(t)

        text_fields = (
            inp.title,
            inp.description,
            inp.residential_complex,
            inp.housing_class,
            inp.renovation,
            inp.additional_features,
            inp.yard_type,
            inp.bathroom_type,
            inp.balcony_type,
            inp.windows_view or inp.windows,
            inp.parking_type,
            inp.developer,
        )
        text_parts = [
            value.strip()
            for value in text_fields
            if value and value.strip() and len(value.strip()) > 1 and not value.strip().startswith("http")
        ]
        if text_parts:
            text = ". ".join(text_parts)
            for tag_name, pattern in DOMAIN_PATTERNS.items():
                if pattern.search(text):
                    active_tags.add(tag_name)

        return sorted(active_tags)

    def _price_model(self, inp: ApartmentFeatureInput, city: str) -> cb.CatBoostRegressor:
        if city in self.quick_models:
            details = inp.model_dump(
                exclude_unset=True, exclude_none=True,
                exclude={"city", "latitude", "longitude", "rooms", "area_total", "is_studio", "custom_spatial_metrics"},
            )
            if not details and (not inp.is_studio or inp.rooms == 0):
                return self.quick_models[city]
        return self.models[city]

    def _prepare_features(
        self, inp: ApartmentFeatureInput
    ) -> Tuple[pd.DataFrame, pd.DataFrame, Dict[str, Any]]:
        """Трансформирует входные параметры и гео-координаты в вектор признаков целевой модели города."""
        city_key, _, _, spatial_engine, city_meta = self._get_city_engine_bundle(inp.city)
        city_cfg = CITY_CONFIG.get(city_key, CITY_CONFIG["moscow"])
        medians = city_meta.get("imputation_medians", {})

        # 1. Вычисление пространственных метрик строго по OSM данного города
        pt_df = pd.DataFrame([{"lat": inp.latitude, "lon": inp.longitude}])
        h3_df = spatial_engine.assign_h3_indices(pt_df, lat_col="lat", lon_col="lon")
        enriched_df = spatial_engine.compute_poi_distances_and_counts(
            h3_df, lat_col="lat", lon_col="lon", radius_m=1000.0
        )
        enriched_df = spatial_engine.compute_urban_quality_index(enriched_df)

        row = enriched_df.iloc[0]
        h3_res8 = str(row["h3_res8"]) if pd.notna(row["h3_res8"]) else "missing"
        h3_res9 = str(row["h3_res9"]) if pd.notna(row["h3_res9"]) else "missing"

        dist_center_km = round(
            haversine_km(inp.latitude, inp.longitude, city_cfg["center_lat"], city_cfg["center_lon"]), 2
        )

        spatial_feature_values = {
            "dist_center_km": dist_center_km,
            "dist_metro_m": float(_safe_float(row.get("dist_metro_m"), 0.0) or 0.0),
            "count_metro_1000m": int(_safe_int(row.get("count_metro_1000m"), 0) or 0),
            "dist_schools_m": float(_safe_float(row.get("dist_schools_m"), 800.0) or 800.0),
            "count_schools_1000m": int(_safe_int(row.get("count_schools_1000m"), 0) or 0),
            "dist_parks_m": float(_safe_float(row.get("dist_parks_m"), 900.0) or 900.0),
            "count_parks_1000m": int(_safe_int(row.get("count_parks_1000m"), 0) or 0),
            "dist_malls_m": float(_safe_float(row.get("dist_malls_m"), 1000.0) or 1000.0),
            "count_malls_1000m": int(_safe_int(row.get("count_malls_1000m"), 0) or 0),
            "dist_healthcare_m": float(_safe_float(row.get("dist_healthcare_m"), 1000.0) or 1000.0),
            "count_healthcare_1000m": int(_safe_int(row.get("count_healthcare_1000m"), 0) or 0),
            "urban_quality_index": float(_safe_float(row.get("urban_quality_index"), 25.0) or 25.0),
        }
        spatial_info = {
            key: (
                round(value, 2)
                if key in ("dist_center_km", "urban_quality_index")
                else round(value, 1)
                if key.startswith("dist_")
                else value
            )
            for key, value in spatial_feature_values.items()
        }

        if inp.custom_spatial_metrics:
            for k, v in inp.custom_spatial_metrics.items():
                if k in spatial_info:
                    spatial_info[k] = v
                    spatial_feature_values[k] = v

        # 2. Табличные и производные признаки (с использованием обученных медиан при пропусках)
        supplied = inp.model_fields_set if city_meta.get("target") == LOG_PPM else set(type(inp).model_fields)
        building_year = (inp.building_year if "building_year" in supplied else None) or int(medians.get("building_year", 2010))
        building_age = max(0, 2026 - building_year)
        area_living = inp.area_living if inp.area_living is not None else round(inp.area_total * 0.6, 1)
        area_kitchen = inp.area_kitchen if inp.area_kitchen is not None else float(medians.get("area_kitchen", round(inp.area_total * 0.18, 1)))
        ceiling_height = inp.ceiling_height if inp.ceiling_height is not None else float(medians.get("ceiling_height", 2.7))

        floor = (inp.floor if "floor" in supplied else None) or int(medians.get("floor", 5))
        floors_total = (inp.floors_total if "floors_total" in supplied else None) or int(medians.get("floors_total", 12))
        floor_relative = round(float(np.clip(float(floor) / max(float(floors_total), 1.0), 0.0, 1.0)), 4)
        is_first_floor = 1 if floor == 1 else 0
        is_last_floor = 1 if floor == floors_total else 0

        renovation_lower = (inp.renovation or "").lower()
        renovation_design = 1 if "design" in renovation_lower or "дизайн" in renovation_lower else 0
        renovation_euro = 1 if "euro" in renovation_lower or "евро" in renovation_lower else 0
        renovation_cosmetic = 1 if "cosmetic" in renovation_lower or "космет" in renovation_lower else 0
        renovation_needs_repair = 1 if "repair" in renovation_lower or "требует" in renovation_lower else 0

        btype_lower = (inp.building_type or "").lower()
        building_brick = 1 if "brick" in btype_lower or "кирпич" in btype_lower else 0
        building_monolith = 1 if "monolith" in btype_lower or "монолит" in btype_lower else 0
        building_panel = 1 if "panel" in btype_lower or "панел" in btype_lower else 0

        bth_lower = (inp.bathroom_type or "").lower()
        bathroom_separate = 1 if "separate" in bth_lower or "раздел" in bth_lower else 0
        bathroom_combined = 1 if "combined" in bth_lower or "совмещ" in bth_lower else 0

        win_lower = (inp.windows or "").lower()
        windows_courtyard = 1 if "courtyard" in win_lower or "двор" in win_lower else 0
        windows_street = 1 if "street" in win_lower or "улиц" in win_lower else 0

        nlp_tags = self._extract_nlp_tags(inp)
        nlp_tag_set = set(nlp_tags)

        feature_dict: Dict[str, Any] = {
            "latitude": inp.latitude,
            "longitude": inp.longitude,
            "housing_grade": housing_grade(inp.housing_class),
            "rooms": inp.rooms,
            "area_total": inp.area_total,
            "area_living": area_living,
            "area_kitchen": area_kitchen,
            "floor": floor,
            "floors_total": floors_total,
            "ceiling_height": ceiling_height,
            "building_year": building_year,
            "building_age": building_age,
            "floor_relative": floor_relative,
            "is_first_floor": is_first_floor,
            "is_last_floor": is_last_floor,
            "dist_center_km": spatial_info["dist_center_km"],
            "is_newbuilding": 1 if inp.is_newbuilding else 0,
            "is_studio": 1 if (inp.is_studio or inp.rooms == 0) else 0,
            "is_apartments": 1 if inp.is_apartments else 0,
            "bathroom_separate": bathroom_separate,
            "bathroom_combined": bathroom_combined,
            "windows_courtyard": windows_courtyard,
            "windows_street": windows_street,
            "renovation_design": renovation_design,
            "renovation_euro": renovation_euro,
            "renovation_cosmetic": renovation_cosmetic,
            "renovation_needs_repair": renovation_needs_repair,
            "has_furniture": 1 if inp.has_furniture else 0,
            "has_appliances": 1 if inp.has_appliances else 0,
            "building_brick": building_brick,
            "building_monolith": building_monolith,
            "building_panel": building_panel,
            "has_passenger_elevator": 1 if inp.has_passenger_elevator else 0,
            "has_freight_elevator": 1 if inp.has_freight_elevator else 0,
            "parking_underground": 1 if inp.parking_underground else 0,
            "deal_direct": 1 if inp.deal_direct else 0,
            "dist_metro_m": spatial_feature_values["dist_metro_m"],
            "count_metro_1000m": spatial_info["count_metro_1000m"],
            "dist_schools_m": spatial_feature_values["dist_schools_m"],
            "count_schools_1000m": spatial_info["count_schools_1000m"],
            "dist_parks_m": spatial_feature_values["dist_parks_m"],
            "count_parks_1000m": spatial_info["count_parks_1000m"],
            "dist_malls_m": spatial_feature_values["dist_malls_m"],
            "count_malls_1000m": spatial_info["count_malls_1000m"],
            "dist_healthcare_m": spatial_feature_values["dist_healthcare_m"],
            "count_healthcare_1000m": spatial_info["count_healthcare_1000m"],
            "urban_quality_index": spatial_feature_values["urban_quality_index"],
            "h3_res8": h3_res8,
            "h3_res9": h3_res9,
        }

        for tag_name in DOMAIN_PATTERNS.keys():
            feature_dict[tag_name] = 1 if tag_name in nlp_tag_set else 0

        feature_cols = city_meta.get("features", {}).get("all_features", list(feature_dict.keys()))
        if any(col.startswith("osm_") for col in feature_cols):
            coords = pd.DataFrame([{"latitude": inp.latitude, "longitude": inp.longitude}])
            extra = location_features(coords, spatial_engine)
            if not extra.empty:
                feature_dict.update(extra.iloc[0].to_dict())
        for col in feature_cols:
            if col not in feature_dict:
                feature_dict[col] = medians.get(col, 0.0)

        df_vec = pd.DataFrame([feature_dict])[feature_cols]
        df_vec_no_nlp = df_vec.copy()
        for col in feature_cols:
            if col.startswith("nlp_"):
                df_vec_no_nlp[col] = 0

        for cat_col in ("h3_res8", "h3_res9"):
            if cat_col in df_vec.columns:
                df_vec[cat_col] = df_vec[cat_col].astype(str)
                df_vec_no_nlp[cat_col] = df_vec_no_nlp[cat_col].astype(str)

        extras = {
            "city_key": city_key,
            "min_price": float(city_cfg["min_price"]),
            "target": city_meta.get("target", "price"),
            "h3_res8": h3_res8,
            "h3_res9": h3_res9,
            "spatial_metrics": spatial_info,
            "nlp_tags": nlp_tags,
        }
        return df_vec, df_vec_no_nlp, extras

    def _local_prices(self, inp: ApartmentFeatureInput, city: str) -> LocalPrices:
        index = self.price_indexes.get(city)
        if index is None or city != _normalize_city(inp.city):
            return LocalPrices()
        floor = inp.floor if "floor" in inp.model_fields_set else None
        return index.lookup(
            inp.latitude, inp.longitude, inp.area_total, inp.rooms, datetime.now(timezone.utc), floor,
        )

    def _version(self, city, model, vector, local, area):
        versions = dict(model_version=self.model_versions[city,model is self.quick_models.get(city)],
                        preprocessing_version=self.preprocessing_version,
                        snapshot_version=self.snapshot_versions.get(city))
        versions["calculation_id"] = version_hash([city,versions,area,vector.iloc[0].to_dict(),
            local.count,local.repriced,local.initial,local.latest,self.city_metadata[city].get("target")])
        return versions

    def predict(self, inp: ApartmentFeatureInput) -> PredictionResponse:
        """Предиктивная оценка стоимости квартиры реальной моделью выбранного города (без ручного масштабирования)."""
        df_vec, df_vec_no_nlp, extras = self._prepare_features(inp)
        city_key = extras["city_key"]
        model = self._price_model(inp, city_key)
        df_vec = df_vec[model.feature_names_]
        df_vec_no_nlp = df_vec_no_nlp[model.feature_names_]
        raw = model.predict(pd.concat([df_vec, df_vec_no_nlp], ignore_index=True))
        quick = model is self.quick_models.get(city_key)
        local = self._local_prices(inp, city_key)
        prices = price_rub(raw, inp.area_total, extras["min_price"], extras["target"])
        pred_price, pred_no_nlp = [
            round(local.adjust(float(price), quick, extras["min_price"]), 0) for price in prices
        ]
        nlp_adj_rub = round(pred_price - pred_no_nlp, 0) if extras["nlp_tags"] else 0.0
        pred_per_m2 = round(pred_price / inp.area_total, 0)

        h3_id = extras["h3_res8"]
        rel_margin = self.h3_volatility_maps.get(city_key, {}).get(h3_id, 0.185)
        lower = round(pred_price * (1.0 - rel_margin), 0)
        upper = round(pred_price * (1.0 + rel_margin), 0)

        return PredictionResponse(
            **self._version(city_key,model,df_vec,local,inp.area_total),
            input_mode="quick" if quick else "detailed",
            comparable_count=local.count,
            repriced_count=local.repriced,
            comparable_adjustment_rub=pred_price - round(float(prices[0]), 0),
            predicted_price=pred_price,
            predicted_price_per_m2=pred_per_m2,
            confidence_interval=ConfidenceInterval(
                lower_bound=lower,
                upper_bound=upper,
                confidence_level_pct=68.0,
                relative_margin_pct=round(rel_margin * 100.0, 1),
            ),
            h3_res8=extras["h3_res8"],
            h3_res9=extras["h3_res9"],
            spatial_metrics=SpatialMetricsSummary(**extras["spatial_metrics"]),
            nlp_extracted_tags=extras["nlp_tags"],
            nlp_price_adjustment_rub=nlp_adj_rub,
            status="success",
        )

    def explain(self, inp: ApartmentFeatureInput) -> ExplanationResponse:
        """Декомпозиция факторов ценообразования через TreeSHAP модели выбранного города."""
        df_vec, _, extras = self._prepare_features(inp)
        city_key = extras["city_key"]
        model = self._price_model(inp, city_key)
        df_vec = df_vec[model.feature_names_]
        pool = cb.Pool(df_vec, cat_features=model.get_cat_feature_indices())
        shap_row = model.get_feature_importance(pool, type="ShapValues")[0]
        base_val, shap_vals = float(shap_row[-1]), shap_row[:-1]
        base_prediction = float(price_rub(
            model.predict(df_vec)[0], inp.area_total, extras["min_price"], extras["target"]
        ))
        pred_price = round(base_prediction, 0)
        if extras["target"] == LOG_PPM:
            reference_area = self.city_metadata[city_key]["imputation_medians"]["area_total"]
            base_val, shap_vals = contributions_rub(
                base_val, shap_vals, df_vec.columns.get_loc("area_total"),
                inp.area_total, reference_area, extras["min_price"],
            )

        # Largest-remainder rounding preserves the displayed total down to the ruble.
        rounded = np.floor(shap_vals)
        remainder = int(pred_price - round(base_val) - rounded.sum())
        if 0 < remainder <= len(rounded):
            rounded[np.argsort(rounded - shap_vals)[:remainder]] += 1
        elif remainder:
            rounded = np.round(shap_vals)

        contributions: List[ShapFactorContribution] = []
        for feat_name, shap_val in zip(df_vec.columns, rounded):
            raw_val = df_vec[feat_name].iloc[0]
            feat_val = raw_val.item() if hasattr(raw_val, "item") else raw_val
            val_ru = FEATURE_NAMES_RU.get(feat_name, feat_name)
            shap_rounded = float(shap_val)

            if shap_rounded > 5_000:
                direction = "increase"
            elif shap_rounded < -5_000:
                direction = "decrease"
            else:
                direction = "neutral"

            contributions.append(
                ShapFactorContribution(
                    feature_name=feat_name,
                    feature_label_ru=val_ru,
                    feature_value=feat_val,
                    shap_value_rub=shap_rounded,
                    impact_direction=direction,
                )
            )

        local = self._local_prices(inp, city_key)
        if local.count:
            quick = model is self.quick_models.get(city_key)
            adjusted = round(local.adjust(base_prediction, quick, extras["min_price"]), 0)
            delta = adjusted - pred_price
            contributions.append(ShapFactorContribution(
                feature_name="local_comparables",
                feature_label_ru="Цены похожих квартир по этим координатам",
                feature_value=local.count,
                shap_value_rub=delta,
                impact_direction="increase" if delta > 5000 else "decrease" if delta < -5000 else "neutral",
            ))
            pred_price = adjusted

        sorted_contrib = sorted(contributions, key=lambda x: abs(x.shap_value_rub), reverse=True)
        top_positive = [c for c in sorted_contrib if c.shap_value_rub > 0][:5]
        top_negative = [c for c in sorted_contrib if c.shap_value_rub < 0][:5]

        return ExplanationResponse(
            **self._version(city_key,model,df_vec,local,inp.area_total),
            predicted_price=pred_price,
            base_value_rub=round(base_val, 0),
            shap_contributions=sorted_contrib,
            top_positive_factors=top_positive,
            top_negative_factors=top_negative,
        )

    def _build_offer_price_history(
        self,
        city_key: str,
        offer_id: str,
        current_price: Optional[float],
        price_old: Optional[float],
        first_seen_at: str,
        last_checked_at: str,
        is_closed: bool,
    ) -> List[PriceHistoryPoint]:
        """Собирает отсортированную историю цены из кэша/журналов с fallback на начальный и текущий срез."""
        cached = self.price_history_cache.get(city_key, {}).get(offer_id, [])
        points: List[Dict[str, Any]] = list(cached)

        if not points:
            if price_old is not None and price_old > 0 and first_seen_at:
                points.append({"price": float(price_old), "checked_at": first_seen_at, "is_closed": False})
            if current_price is not None and current_price > 0:
                ts = last_checked_at or first_seen_at or utc_now_iso()
                points.append({"price": float(current_price), "checked_at": ts, "is_closed": bool(is_closed)})

        # Дедупликация по (checked_at, price, is_closed) и хронологическая сортировка
        deduped: Dict[Tuple[str, float, bool], PriceHistoryPoint] = {}
        for pt in points:
            p = _safe_float(pt.get("price"), None)
            ts = str(pt.get("checked_at") or "").strip()
            cl = bool(pt.get("is_closed"))
            if p is None or p <= 0 or not ts:
                continue
            deduped[(ts, round(p, 2), cl)] = PriceHistoryPoint(price=float(p), checked_at=ts, is_closed=cl)

        return sorted(deduped.values(), key=lambda x: x.checked_at)

    def get_anomalies(
        self,
        limit: int = 50,
        min_undervalued_pct: float = 15.0,
        city: str = "moscow",
        include_closed: bool = True,
        only_closed: bool = False,
        eligible=None,
    ) -> AnomaliesResponse:
        """Возвращает недооцененные лоты строго для заданного города с полями жизненного цикла и историей цен."""
        city_key = _normalize_city(city)
        df = self.anomalies_by_city.get(city_key)
        if df is None or df.empty:
            return AnomaliesResponse(
                total_found=0,
                active_count=0,
                closed_count=0,
                limit=limit,
                min_undervalued_pct=min_undervalued_pct,
                items=[],
            )

        work_df = df.copy()
        overrides = self.live_offer_overrides.get(city_key, {})

        # Применяем живые обновления статуса/цены (после POST /check-actuality)
        if overrides:
            ov_mask = work_df["offer_id"].astype(str).isin(overrides.keys())
            for idx in work_df[ov_mask].index:
                oid = str(work_df.at[idx, "offer_id"])
                ov = overrides.get(oid)
                if not ov:
                    continue
                if "is_closed" in ov and ov["is_closed"] is not None:
                    work_df.at[idx, "is_closed"] = 1 if _safe_bool(ov["is_closed"]) else 0
                if "price" in ov and ov["price"] is not None:
                    new_p = float(ov["price"])
                    work_df.at[idx, "price"] = new_p
                    pred_p = float(work_df.at[idx, "predicted_price"] if "predicted_price" in work_df.columns else 0.0)
                    if pred_p > 0:
                        work_df.at[idx, "undervalued_rub"] = round(pred_p - new_p, 0)
                        work_df.at[idx, "undervalued_pct"] = round(((pred_p - new_p) / pred_p) * 100.0, 2)
                for fld in ("price_old", "price_change_pct", "last_checked_at", "closed_at", "days_on_market", "first_seen_at"):
                    if fld in ov and ov[fld] is not None:
                        work_df.at[idx, fld] = ov[fld]

        matching = work_df[work_df["undervalued_pct"] >= min_undervalued_pct].copy()
        if eligible is not None and not matching.empty:
            from .offer_quality import review_reason
            def permitted(row):
                key = (_safe_str(row.get("source"),"yandex") or "yandex", str(row["offer_id"]))
                item = eligible.get(key)
                return item is not None and not review_reason(city_key, item, float(row["price"]), item["area_total"])
            matching = matching.loc[[permitted(row) for row in matching.to_dict("records")]]
        if matching.empty:
            return AnomaliesResponse(
                total_found=0,
                active_count=0,
                closed_count=0,
                limit=limit,
                min_undervalued_pct=min_undervalued_pct,
                items=[],
            )

        if "is_closed" in matching.columns:
            closed_mask = matching["is_closed"].apply(_safe_bool).astype(bool)
        else:
            closed_mask = pd.Series(False, index=matching.index, dtype=bool)

        closed_count = int(closed_mask.sum())
        active_count = int(len(matching) - closed_count)

        if only_closed:
            matching = matching[closed_mask]
        elif not include_closed:
            matching = matching[~closed_mask]

        if matching.empty:
            return AnomaliesResponse(
                total_found=0,
                active_count=active_count,
                closed_count=closed_count,
                limit=limit,
                min_undervalued_pct=min_undervalued_pct,
                items=[],
            )

        total_found = len(matching)
        filtered = matching.sort_values(by="undervalued_pct", ascending=False).head(limit)

        city_ru = CITY_CONFIG.get(city_key, {}).get("display_name", city_key)
        items: List[AnomalyListingItem] = []

        for _, row in filtered.iterrows():
            oid = str(row["offer_id"])
            addr_str = _safe_str(row.get("address"), f"{city_ru} (адрес в карточке)")
            h3_cell = _safe_str(row.get("h3_res8"), "")
            lat_val = _safe_float(row.get("latitude"), None)
            lon_val = _safe_float(row.get("longitude"), None)
            if (lat_val is None or lon_val is None) and h3_cell:
                try:
                    if h3.is_valid_cell(h3_cell):
                        c_lat, c_lon = h3.cell_to_latlng(h3_cell)
                        lat_val = round(float(c_lat), 6)
                        lon_val = round(float(c_lon), 6)
                except Exception:
                    pass

            actual_p = float(_safe_float(row.get("price"), 0.0) or 0.0)
            pred_p = float(_safe_float(row.get("predicted_price"), 0.0) or 0.0)
            underval_rub = float(_safe_float(row.get("undervalued_rub"), pred_p - actual_p) or (pred_p - actual_p))
            is_closed_val = _safe_bool(row.get("is_closed"))
            first_seen = _safe_str(row.get("first_seen_at"), "")
            last_checked = _safe_str(row.get("last_checked_at"), first_seen)
            closed_at = _safe_str(row.get("closed_at"), "") or None
            dom = _safe_int(row.get("days_on_market"), 0) or 0
            p_old = _safe_float(row.get("price_old"), None)
            p_chg = _safe_float(row.get("price_change_pct"), None)

            ph_list = self._build_offer_price_history(
                city_key=city_key,
                offer_id=oid,
                current_price=actual_p,
                price_old=p_old,
                first_seen_at=first_seen,
                last_checked_at=last_checked,
                is_closed=is_closed_val,
            )

            items.append(
                AnomalyListingItem(
                    offer_id=oid,
                    city=city_key,
                    source=_safe_str(row.get("source"), "yandex") or "yandex",
                    address=addr_str,
                    rooms=int(_safe_int(row.get("rooms"), 1)),
                    area_total=float(_safe_float(row.get("area_total"), 0.0) or 0.0),
                    floor=_safe_int(row.get("floor"), None),
                    floors_total=_safe_int(row.get("floors_total"), None),
                    actual_price=actual_p,
                    predicted_price=pred_p,
                    undervalued_rub=round(underval_rub, 0),
                    undervalued_pct=float(_safe_float(row.get("undervalued_pct"), 0.0) or 0.0),
                    anomaly_z_score=float(_safe_float(row.get("anomaly_z_score"), 0.0) or 0.0),
                    h3_res8=h3_cell,
                    dist_metro_m=round(float(_safe_float(row.get("dist_metro_m"), 0.0) or 0.0), 1),
                    urban_quality_index=round(float(_safe_float(row.get("urban_quality_index"), 0.0) or 0.0), 1),
                    latitude=round(lat_val, 6) if lat_val is not None else None,
                    longitude=round(lon_val, 6) if lon_val is not None else None,
                    url=_safe_str(row.get("url"), "") or None,
                    is_closed=is_closed_val,
                    first_seen_at=first_seen,
                    last_checked_at=last_checked,
                    closed_at=closed_at,
                    days_on_market=dom,
                    price_old=p_old,
                    price_change_pct=p_chg,
                    price_history=ph_list,
                )
            )

        return AnomaliesResponse(
            total_found=total_found,
            active_count=active_count,
            closed_count=closed_count,
            limit=limit,
            min_undervalued_pct=min_undervalued_pct,
            items=items,
        )

    def _persist_clickhouse_actuality(
        self,
        offer_id: str,
        city_key: str,
        source: str,
        price: Optional[float],
        price_old: Optional[float],
        price_change_pct: Optional[float],
        is_closed: bool,
        first_seen_at: Optional[str],
        last_checked_at: str,
        closed_at: Optional[str],
        days_on_market: int,
        price_changed: bool,
        prev_is_closed: bool = False,
    ) -> None:
        """Записывает историю цены и новую версию строки enriched_listings в ClickHouse (ReplacingMergeTree)."""
        if not self.clickhouse_host:
            return
        try:
            ping_req = urllib.request.Request(
                f"http://{self.clickhouse_host}:{self.clickhouse_port}/ping", method="GET"
            )
            with urllib.request.urlopen(ping_req, timeout=1.5) as resp:
                if resp.read().decode("utf-8").strip() != "Ok.":
                    logger.warning("ClickHouse ping вернул неожиданный ответ при сохранении %s/%s", city_key, offer_id)
                    return
        except Exception as exc:
            logger.warning("ClickHouse недоступен при сохранении актуальности (%s/%s): %s", city_key, offer_id, exc)
            return

        try:
            checked_ch = _format_ch_dt(last_checked_at)
            should_insert_ph = (
                price is not None
                and price > 0
                and (price_changed or (is_closed and not prev_is_closed))
            )
            if should_insert_ph and checked_ch:
                ph_row = {
                    "offer_id": offer_id,
                    "city": city_key,
                    "source": source,
                    "price": float(price),
                    "is_closed": 1 if is_closed else 0,
                    "checked_at": checked_ch,
                }
                q = urllib.parse.urlencode(
                    {
                        "database": self.clickhouse_db,
                        "date_time_input_format": "best_effort",
                        "query": "INSERT INTO price_history FORMAT JSONEachRow",
                    }
                )
                req = urllib.request.Request(
                    f"http://{self.clickhouse_host}:{self.clickhouse_port}/?{q}",
                    data=json.dumps(ph_row, ensure_ascii=False).encode("utf-8"),
                    headers={"Content-Type": "application/json; charset=utf-8"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=3) as resp:
                    resp.read()

            # Для ReplacingMergeTree(last_checked_at) выбираем текущую строку FINAL и вставляем обновленную версию
            q_sel = urllib.parse.urlencode({"database": self.clickhouse_db})
            row_txt = ""
            for where_clause in (
                (
                    f"city = '{_escape_ch_str(city_key)}' "
                    f"AND source = '{_escape_ch_str(source)}' "
                    f"AND offer_id = '{_escape_ch_str(offer_id)}'"
                ),
                (
                    f"city = '{_escape_ch_str(city_key)}' "
                    f"AND offer_id = '{_escape_ch_str(offer_id)}'"
                ),
            ):
                sel_sql = (
                    f"SELECT * FROM {self.clickhouse_db}.enriched_listings FINAL "
                    f"WHERE {where_clause} LIMIT 1 FORMAT JSONEachRow"
                )
                req_sel = urllib.request.Request(
                    f"http://{self.clickhouse_host}:{self.clickhouse_port}/?{q_sel}",
                    data=sel_sql.encode("utf-8"),
                    method="POST",
                )
                with urllib.request.urlopen(req_sel, timeout=3) as resp:
                    row_txt = resp.read().decode("utf-8").strip()
                if row_txt:
                    break

            if not row_txt:
                logger.warning(
                    "ClickHouse enriched_listings не содержит запись %s/%s (%s); вставка новой версии пропущена",
                    city_key,
                    offer_id,
                    source,
                )
                return

            updated_row = json.loads(row_txt.splitlines()[0])
            for h3_col in ("h3_res7", "h3_res8", "h3_res9"):
                if h3_col in updated_row and updated_row[h3_col] is not None:
                    updated_row[h3_col] = str(updated_row[h3_col]).rstrip("\x00")[:15]

            updated_row["is_closed"] = 1 if is_closed else 0
            if checked_ch:
                updated_row["last_checked_at"] = checked_ch
            updated_row["days_on_market"] = int(max(0, days_on_market))
            updated_row["closed_at"] = _format_ch_dt(closed_at) if (is_closed and closed_at) else None

            if first_seen_at:
                fs_ch = _format_ch_dt(first_seen_at)
                existing_fs = str(updated_row.get("first_seen_at") or "").strip()
                if fs_ch and (not existing_fs or fs_ch < existing_fs):
                    updated_row["first_seen_at"] = fs_ch

            if price is not None and price > 0:
                updated_row["price"] = float(price)
                area_val = _safe_float(updated_row.get("area_total"), 0.0) or 0.0
                if area_val > 0:
                    updated_row["price_per_m2"] = round(float(price) / area_val, 2)
            if price_old is not None and price_old > 0:
                updated_row["price_old"] = float(price_old)
            if price_change_pct is not None:
                updated_row["price_change_pct"] = float(price_change_pct)

            q_ins = urllib.parse.urlencode(
                {
                    "database": self.clickhouse_db,
                    "date_time_input_format": "best_effort",
                    "query": "INSERT INTO enriched_listings FORMAT JSONEachRow",
                }
            )
            req_ins = urllib.request.Request(
                f"http://{self.clickhouse_host}:{self.clickhouse_port}/?{q_ins}",
                data=json.dumps(updated_row, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json; charset=utf-8"},
                method="POST",
            )
            with urllib.request.urlopen(req_ins, timeout=3) as resp:
                resp.read()
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            logger.warning(
                "ClickHouse HTTP %s при сохранении актуальности (%s/%s): %s %s",
                exc.code,
                city_key,
                offer_id,
                exc,
                err_body,
            )
        except Exception as exc:
            logger.warning("ClickHouse ошибка обновления актуальности (%s/%s): %s", city_key, offer_id, exc)

    def _resolve_offer_h3_cells(self, city_key: str, offer_id: str) -> Dict[int, str]:
        """Возвращает известные H3-ячейки (res 7, 8, 9) для объявления без перечитывания 85k CSV."""
        cells: Dict[int, str] = {}
        anom_df = self.anomalies_by_city.get(city_key)
        if anom_df is not None and not anom_df.empty:
            match = anom_df[anom_df["offer_id"].astype(str) == offer_id]
            if not match.empty:
                r = match.iloc[0]
                for res in (7, 8, 9):
                    col = f"h3_res{res}"
                    if col in match.columns and pd.notna(r.get(col)):
                        val = str(r.get(col)).strip()
                        if val:
                            cells[res] = val

        cached_df = self._listings_df_cache.get(city_key)
        if len(cells) < 3 and cached_df is not None and not cached_df.empty:
            match = cached_df[cached_df["offer_id"].astype(str) == offer_id]
            if not match.empty:
                r = match.iloc[0]
                for res in (7, 8, 9):
                    col = f"h3_res{res}"
                    if res not in cells and col in match.columns and pd.notna(r.get(col)):
                        val = str(r.get(col)).strip()
                        if val:
                            cells[res] = val

        if len(cells) < 3 and self.clickhouse_host:
            try:
                sql = (
                    "SELECT h3_res7, h3_res8, h3_res9 "
                    f"FROM {self.clickhouse_db}.enriched_listings FINAL "
                    f"WHERE city = '{_escape_ch_str(city_key)}' AND offer_id = '{_escape_ch_str(offer_id)}' "
                    "LIMIT 1 FORMAT JSONEachRow"
                )
                q = urllib.parse.urlencode({"database": self.clickhouse_db})
                req = urllib.request.Request(
                    f"http://{self.clickhouse_host}:{self.clickhouse_port}/?{q}",
                    data=sql.encode("utf-8"),
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=1.5) as resp:
                    txt = resp.read().decode("utf-8").strip()
                if txt:
                    rec = json.loads(txt.splitlines()[0])
                    for res in (7, 8, 9):
                        val = str(rec.get(f"h3_res{res}") or "").strip()
                        if res not in cells and val:
                            cells[res] = val
            except Exception:
                pass

        if 8 in cells and 7 not in cells:
            try:
                if h3.is_valid_cell(cells[8]):
                    cells[7] = h3.cell_to_parent(cells[8], 7)
            except Exception:
                pass
        return cells

    def _update_h3_cache_for_offer(
        self,
        city_key: str,
        offer_id: str,
        prev_is_closed: bool,
        new_is_closed: bool,
    ) -> None:
        """Точечно обновляет затронутые гексагоны в кэше H3 без сброса и пересчёта 85k строк."""
        if prev_is_closed == new_is_closed:
            return
        h3_cells = self._resolve_offer_h3_cells(city_key, offer_id)
        if not h3_cells:
            return

        delta_closed = 1 if new_is_closed else -1
        delta_active = -delta_closed

        for (c_k, res, sl_k), cached_df in self.h3_analytics_cache.items():
            if c_k != city_key or cached_df is None or cached_df.empty:
                continue
            h3_val = h3_cells.get(res)
            col_name = f"h3_res{res}"
            if not h3_val or col_name not in cached_df.columns:
                continue
            mask = cached_df[col_name].astype(str) == h3_val
            if not mask.any():
                continue
            for idx in cached_df[mask].index:
                act_v = max(0, int(_safe_int(cached_df.at[idx, "active_count"], 0) or 0) + delta_active) if "active_count" in cached_df.columns else 0
                cls_v = max(0, int(_safe_int(cached_df.at[idx, "closed_count"], 0) or 0) + delta_closed) if "closed_count" in cached_df.columns else 0
                if "active_count" in cached_df.columns:
                    cached_df.at[idx, "active_count"] = act_v
                if "closed_count" in cached_df.columns:
                    cached_df.at[idx, "closed_count"] = cls_v
                if "liquidity_pct" in cached_df.columns:
                    cached_df.at[idx, "liquidity_pct"] = round(cls_v / max(act_v + cls_v, 1) * 100.0, 2)
                if sl_k == "active" and "listings_count" in cached_df.columns:
                    cached_df.at[idx, "listings_count"] = max(0, int(_safe_int(cached_df.at[idx, "listings_count"], 0) or 0) + delta_active)
                elif sl_k == "closed" and "listings_count" in cached_df.columns:
                    cached_df.at[idx, "listings_count"] = max(0, int(_safe_int(cached_df.at[idx, "listings_count"], 0) or 0) + delta_closed)

    def _resolve_offer_context(self, city_key: str, oid: str) -> Tuple[Dict[str, Any], bool]:
        """Ищет карточку в аномалиях, processed CSV, ClickHouse, сырых деталях и live overrides."""
        ctx: Dict[str, Any] = {}
        offer_exists = False

        anom_df = self.anomalies_by_city.get(city_key)
        if anom_df is not None and not anom_df.empty:
            match = anom_df[anom_df["offer_id"].astype(str) == oid]
            if not match.empty:
                ctx = match.iloc[0].to_dict()
                offer_exists = True

        if not offer_exists:
            listings_df = self._get_city_listings_df(city_key)
            if listings_df is not None and not listings_df.empty:
                match = listings_df[listings_df["offer_id"].astype(str) == oid]
                if not match.empty:
                    ctx = match.iloc[0].to_dict()
                    offer_exists = True

        if not offer_exists and self.clickhouse_host:
            try:
                sql = (
                    "SELECT offer_id, source, url, price, price_old, price_change_pct, is_closed, "
                    "first_seen_at, last_checked_at, closed_at "
                    f"FROM {self.clickhouse_db}.enriched_listings FINAL "
                    f"WHERE city = '{_escape_ch_str(city_key)}' AND offer_id = '{_escape_ch_str(oid)}' "
                    "LIMIT 1 FORMAT JSONEachRow"
                )
                q = urllib.parse.urlencode({"database": self.clickhouse_db})
                req = urllib.request.Request(
                    f"http://{self.clickhouse_host}:{self.clickhouse_port}/?{q}",
                    data=sql.encode("utf-8"),
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=1.5) as resp:
                    txt = resp.read().decode("utf-8").strip()
                if txt:
                    ctx = json.loads(txt.splitlines()[0])
                    offer_exists = True
            except Exception:
                pass

        if not offer_exists:
            raw_jsonl = self.raw_data_root / city_key / "details.jsonl"
            if raw_jsonl.exists() and raw_jsonl.stat().st_size > 0:
                try:
                    with open(raw_jsonl, "r", encoding="utf-8", errors="replace") as f:
                        for line in f:
                            if oid not in line:
                                continue
                            s = line.strip()
                            if not s:
                                continue
                            try:
                                row = json.loads(s)
                            except json.JSONDecodeError:
                                continue
                            if isinstance(row, dict) and str(row.get("offer_id") or "").strip() == oid:
                                ctx = row
                                offer_exists = True
                                break
                except Exception:
                    pass

        if oid in self.live_offer_overrides.get(city_key, {}):
            ctx.update(self.live_offer_overrides[city_key][oid])
            offer_exists = True

        return ctx, offer_exists

    def check_actuality(
        self,
        offer_id: str,
        city: str = "moscow",
        url: Optional[str] = None,
        source: Optional[str] = None,
        fetcher: Optional[Callable[[str, str], Dict[str, Any]]] = None,
    ) -> CheckActualityResponse:
        """
        Выполняет живую проверку актуальности объявления, сохраняет событие в price_history
        (локально + ClickHouse при доступности) и обновляет кэш для /anomalies и /price-history.
        """
        city_key = _normalize_city(city)
        oid = str(offer_id).strip()

        ctx, offer_exists = self._resolve_offer_context(city_key, oid)
        prev_is_closed = _safe_bool(ctx.get("is_closed"))
        resolved_url = (url or _safe_str(ctx.get("url"), "")).strip()
        resolved_source = (source or _safe_str(ctx.get("source"), "yandex")).strip().lower() or "yandex"

        res = check_single_offer_actuality(
            offer_id=oid,
            city=city_key,
            url=resolved_url,
            source=resolved_source,
            headless=True,
            raw_dir=self.raw_data_root / city_key,
            processed_dir=self.processed_data_root / city_key,
            fetcher=fetcher,
            use_selenium=True,
            persist=False,
        )

        # Согласование с актуальным контекстом (live_offer_overrides / ClickHouse / anomalies / processed)
        status_str = str(res.get("status") or "unknown")
        checked_at = str(res.get("checked_at") or utc_now_iso())
        first_seen_at = _safe_str(ctx.get("first_seen_at"), "") or _safe_str(ctx.get("parsed_at"), "") or checked_at
        ctx_price = _safe_float(ctx.get("price"), None)
        live_price = _safe_float(res.get("price"), ctx_price)

        if status_str == "active" and ctx_price is not None and ctx_price > 0 and live_price is not None:
            if abs(live_price - ctx_price) >= 1.0:
                price_old = ctx_price
                price_change_pct = compute_price_change_pct(live_price, price_old)
                price_changed = True
            else:
                price_changed = False
                price_old = _safe_float(ctx.get("price_old"), None)
                price_change_pct = _safe_float(ctx.get("price_change_pct"), None)
        else:
            price_old = _safe_float(res.get("price_old"), _safe_float(ctx.get("price_old"), None))
            price_change_pct = _safe_float(res.get("price_change_pct"), _safe_float(ctx.get("price_change_pct"), None))
            price_changed = bool(res.get("price_changed", False)) if status_str == "active" else False

        is_closed = bool(res.get("is_closed", False))
        closed_at = res.get("closed_at") or (_safe_str(ctx.get("closed_at"), "") or None)
        if is_closed and not closed_at:
            closed_at = checked_at
        if not is_closed:
            closed_at = None

        dom = compute_days_on_market(
            first_seen_at=first_seen_at,
            last_checked_at=checked_at,
            closed_at=closed_at,
            is_closed=is_closed,
        )

        # Сохранение состояния только для реально существующих в датасете/БД объявлений при определенном статусе
        if offer_exists and status_str in ("active", "closed"):
            state_record = {
                "offer_id": oid,
                "city": city_key,
                "source": str(res.get("source") or resolved_source),
                "is_closed": is_closed,
                "first_seen_at": first_seen_at,
                "last_checked_at": checked_at,
                "closed_at": closed_at,
                "days_on_market": dom,
                "price": live_price,
                "price_old": price_old,
                "price_change_pct": price_change_pct,
            }
            self.live_offer_overrides[city_key][oid] = state_record
            if city_key in self.price_indexes:
                self.price_indexes[city_key].observe_record(state_record)

            # Точечное обновление только затронутых гексагонов без сброса всего H3-кэша
            self._update_h3_cache_for_offer(
                city_key=city_key,
                offer_id=oid,
                prev_is_closed=prev_is_closed,
                new_is_closed=is_closed,
            )

            proc_city_dir = self.processed_data_root / city_key
            proc_city_dir.mkdir(parents=True, exist_ok=True)
            with open(proc_city_dir / "actuality_state.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(state_record, ensure_ascii=False) + "\n")

            if live_price is not None and live_price > 0 and (
                price_changed or (is_closed and not prev_is_closed) or not self.price_history_cache[city_key].get(oid)
            ):
                ph_rec = {
                    "offer_id": oid,
                    "city": city_key,
                    "source": state_record["source"],
                    "price": float(live_price),
                    "is_closed": 1 if is_closed else 0,
                    "checked_at": checked_at,
                }
                with open(proc_city_dir / "price_history.jsonl", "a", encoding="utf-8") as f:
                    f.write(json.dumps(ph_rec, ensure_ascii=False) + "\n")
                self.price_history_cache[city_key].setdefault(oid, []).append(
                    {"price": float(live_price), "checked_at": checked_at, "is_closed": is_closed}
                )

            self._persist_clickhouse_actuality(
                offer_id=oid,
                city_key=city_key,
                source=state_record["source"],
                price=live_price,
                price_old=price_old,
                price_change_pct=price_change_pct,
                is_closed=is_closed,
                first_seen_at=first_seen_at,
                last_checked_at=checked_at,
                closed_at=closed_at,
                days_on_market=dom,
                price_changed=price_changed,
                prev_is_closed=prev_is_closed,
            )

        history = self._build_offer_price_history(
            city_key=city_key,
            offer_id=oid,
            current_price=live_price,
            price_old=price_old,
            first_seen_at=first_seen_at,
            last_checked_at=checked_at,
            is_closed=is_closed,
        )

        return CheckActualityResponse(
            offer_id=oid,
            city=city_key,
            source=str(res.get("source") or resolved_source),
            is_closed=is_closed,
            status=status_str,
            actual_price=live_price,
            price_old=price_old,
            price_change_pct=price_change_pct,
            first_seen_at=first_seen_at,
            last_checked_at=checked_at,
            closed_at=closed_at,
            days_on_market=dom,
            price_changed=price_changed,
            price_history=history,
            message=str(res.get("message") or ""),
        )

    def get_price_history(self, offer_id: str, city: str = "moscow") -> PriceHistoryResponse:
        """Возвращает хронологическую историю цен объявления."""
        city_key = _normalize_city(city)
        oid = str(offer_id).strip()

        ctx: Dict[str, Any] = {}
        anom_df = self.anomalies_by_city.get(city_key)
        if anom_df is not None and not anom_df.empty:
            match = anom_df[anom_df["offer_id"].astype(str) == oid]
            if not match.empty:
                ctx = match.iloc[0].to_dict()

        if not ctx:
            listings_df = self._get_city_listings_df(city_key)
            if listings_df is not None and not listings_df.empty:
                match = listings_df[listings_df["offer_id"].astype(str) == oid]
                if not match.empty:
                    ctx = match.iloc[0].to_dict()

        if oid in self.live_offer_overrides.get(city_key, {}):
            ctx.update(self.live_offer_overrides[city_key][oid])

        history = self._build_offer_price_history(
            city_key=city_key,
            offer_id=oid,
            current_price=_safe_float(ctx.get("price"), None),
            price_old=_safe_float(ctx.get("price_old"), None),
            first_seen_at=_safe_str(ctx.get("first_seen_at"), ""),
            last_checked_at=_safe_str(ctx.get("last_checked_at"), _safe_str(ctx.get("parsed_at"), "")),
            is_closed=_safe_bool(ctx.get("is_closed")),
        )
        return PriceHistoryResponse(offer_id=oid, city=city_key, history=history)

    def reload(self) -> None:
        """Горячая перезагрузка весов моделей, метаданных и слоев H3 с диска."""
        logger.info("Выполняется горячая перезагрузка RealEstateInferenceEngine...")
        self._load_all()

    def get_h3_layers(
        self,
        resolution: int = 8,
        min_listings: int = 1,
        city: str = "moscow",
        slice_type: Literal["all", "active", "closed"] = "all",
    ) -> H3LayerGeoJSONResponse:
        """
        Формирует GeoJSON полигоны гексагонального покрытия H3 (Res 7, 8 или 9)
        для выбранного города и среза данных ('all' | 'active' | 'closed')
        с метрикой ликвидности (доля проданных лотов).
        """
        city_key = _normalize_city(city)
        slice_norm = (slice_type or "all").strip().lower()
        if slice_norm not in ("all", "active", "closed"):
            slice_norm = "all"

        city_cfg = CITY_CONFIG.get(city_key, CITY_CONFIG["moscow"])
        min_lat, max_lat, min_lon, max_lon = city_cfg["bbox"]
        col_name = f"h3_res{resolution}"

        cache_key = (city_key, resolution, slice_norm)
        source_df = self.h3_analytics_cache.get(cache_key)

        if source_df is None:
            if slice_norm == "all" and not self.live_offer_overrides.get(city_key):
                h3_path = self.processed_data_root / city_key / f"h3_res{resolution}_analytics.csv"
                if h3_path.exists():
                    source_df = pd.read_csv(h3_path)
            if source_df is None:
                listings_df = self._get_city_listings_df(city_key)
                if listings_df is not None and not listings_df.empty:
                    work_df = listings_df.copy()
                    overrides = self.live_offer_overrides.get(city_key, {})
                    if overrides:
                        ov_mask = work_df["offer_id"].astype(str).isin(overrides.keys())
                        for idx in work_df[ov_mask].index:
                            oid = str(work_df.at[idx, "offer_id"])
                            ov = overrides[oid]
                            if "is_closed" in ov:
                                work_df.at[idx, "is_closed"] = 1 if _safe_bool(ov["is_closed"]) else 0
                            if "days_on_market" in ov and ov["days_on_market"] is not None:
                                work_df.at[idx, "days_on_market"] = ov["days_on_market"]
                    source_df = self.spatial_engines[city_key].aggregate_h3_statistics(
                        work_df,
                        h3_col=col_name,
                        resolution=resolution,
                        slice_type=slice_norm,
                    )
            if source_df is not None:
                self.h3_analytics_cache[cache_key] = source_df

        if source_df is None or source_df.empty or col_name not in source_df.columns:
            return H3LayerGeoJSONResponse(
                resolution=resolution,
                slice=slice_norm,  # type: ignore[arg-type]
                city=city_key,
                total_hexagons=0,
                features=[],
            )

        count_col = "listings_count" if "listings_count" in source_df.columns else "ID_count"
        df = source_df[
            (source_df["centroid_lat"] >= min_lat)
            & (source_df["centroid_lat"] <= max_lat)
            & (source_df["centroid_lon"] >= min_lon)
            & (source_df["centroid_lon"] <= max_lon)
            & (source_df[count_col] >= min_listings)
        ]

        features: List[GeoJSONFeature] = []
        for row in df.to_dict("records"):
            cell_id = str(row.get(col_name) or "").strip()
            if not cell_id:
                continue
            try:
                coords = self._h3_boundary_cache.get(cell_id)
                if coords is None:
                    boundary_latlon = h3.cell_to_boundary(cell_id)
                    coords = [[round(p[1], 6), round(p[0], 6)] for p in boundary_latlon]
                    coords.append(coords[0])
                    self._h3_boundary_cache[cell_id] = coords

                raw_cnt = row.get("listings_count")
                if raw_cnt is None or (isinstance(raw_cnt, float) and math.isnan(raw_cnt)):
                    raw_cnt = row.get("ID_count")
                cnt = int(_safe_int(raw_cnt, 0) or 0)
                active_cnt = int(_safe_int(row.get("active_count"), cnt) or 0)
                closed_cnt = int(_safe_int(row.get("closed_count"), 0) or 0)
                liq_pct = float(_safe_float(row.get("liquidity_pct"), round(closed_cnt / max(active_cnt + closed_cnt, 1) * 100.0, 2)) or 0.0)
                med_dom = float(_safe_float(row.get("median_days_on_market"), 0.0) or 0.0)
                raw_med_p = row.get("price_per_m2_median")
                if raw_med_p is None or (isinstance(raw_med_p, float) and math.isnan(raw_med_p)):
                    raw_med_p = row.get("Цена за м²_median")
                med_price = float(_safe_float(raw_med_p, 0.0) or 0.0)
                raw_mean_p = row.get("price_per_m2_mean")
                if raw_mean_p is None or (isinstance(raw_mean_p, float) and math.isnan(raw_mean_p)):
                    raw_mean_p = row.get("Цена за м²_mean")
                mean_price = float(_safe_float(raw_mean_p, 0.0) or 0.0)
                q_idx = float(_safe_float(row.get("urban_quality_index_mean"), 0.0) or 0.0)

                feat = GeoJSONFeature(
                    id=cell_id,
                    properties={
                        "h3_index": cell_id,
                        "city": city_key,
                        "resolution": resolution,
                        "slice": slice_norm,
                        "listings_count": cnt,
                        "active_count": active_cnt,
                        "closed_count": closed_cnt,
                        "liquidity_pct": round(liq_pct, 2),
                        "median_days_on_market": round(med_dom, 1),
                        "median_price_per_m2": round(med_price, 0),
                        "mean_price_per_m2": round(mean_price, 0),
                        "price_per_m2_median": round(med_price, 0),
                        "price_per_m2_mean": round(mean_price, 0),
                        "urban_quality_index": round(q_idx, 2),
                        "urban_quality_index_mean": round(q_idx, 2),
                        "centroid_lat": round(float(row["centroid_lat"]), 6),
                        "centroid_lon": round(float(row["centroid_lon"]), 6),
                    },
                    geometry=GeoJSONGeometry(coordinates=[coords]),
                )
                features.append(feat)
            except Exception as exc:
                logger.debug("Ошибка генерации геометрии для ячейки %s: %s", cell_id, exc)

        return H3LayerGeoJSONResponse(
            type="FeatureCollection",
            resolution=resolution,
            slice=slice_norm,  # type: ignore[arg-type]
            city=city_key,
            total_hexagons=len(features),
            features=features,
        )

    def get_model_info(self, city: Optional[str] = None) -> ModelInfoResponse:
        """Возвращает честную информацию о модели выбранного города + сводку по всем 3 городам."""
        city_key = _normalize_city(city)
        if city_key not in self.city_metadata:
            city_key = "moscow" if "moscow" in self.city_metadata else next(iter(self.city_metadata), "moscow")

        meta = self.city_metadata.get(city_key, {})
        cv_res = meta.get("spatial_cross_validation_results") or meta.get("metrics") or {}
        n_samples = int(meta.get("n_train_samples") or meta.get("n_samples") or 0)
        n_total = int(meta.get("n_total_samples") or n_samples)
        active_cnt = meta.get("active_count")
        closed_cnt = meta.get("closed_count")
        feats = meta.get("features", {}).get("all_features", [])
        features_count = int(meta.get("features_count") or len(feats))

        cities_summary: Dict[str, Any] = {}
        for c_k in TARGET_CITIES:
            c_meta = self.city_metadata.get(c_k)
            if not c_meta:
                continue
            cities_summary[c_k] = {
                "trained_city": c_k,
                "city_display_name": c_meta.get("city_display_name", CITY_CONFIG[c_k]["display_name"]),
                "model_type": c_meta.get("model_type", "CatBoost Multimodal (Spatial H3 + OSM + NLP)"),
                "n_train_samples": c_meta.get("n_train_samples", c_meta.get("n_samples", 0)),
                "n_total_samples": c_meta.get("n_total_samples", c_meta.get("n_samples", 0)),
                "active_count": c_meta.get("active_count", 0),
                "closed_count": c_meta.get("closed_count", 0),
                "features_count": c_meta.get("features_count", len(c_meta.get("features", {}).get("all_features", []))),
                "validation_strategy": c_meta.get(
                    "validation_strategy",
                    "Spatial Block K-Fold Cross-Validation (5 splits, H3 Res 6 blocks)",
                ),
                "nlp_total_importance_pct": c_meta.get("nlp_total_importance_pct"),
                "metrics": c_meta.get("spatial_cross_validation_results") or c_meta.get("metrics", {}),
                "lightgbm_comparison": c_meta.get("lightgbm_comparison"),
                "slice_error_analysis": c_meta.get("slice_error_analysis"),
                "top_features": c_meta.get("top_features", []),
            }

        return ModelInfoResponse(
            model_type=meta.get("model_type", "CatBoost Multimodal (Spatial H3 + OSM + NLP)"),
            trained_city=city_key,
            n_train_samples=n_samples,
            n_total_samples=n_total,
            active_count=active_cnt,
            closed_count=closed_cnt,
            validation_strategy=meta.get(
                "validation_strategy",
                "Spatial Block K-Fold Cross-Validation (5 splits, H3 Res 6 blocks)",
            ),
            metrics=cv_res,
            features_count=features_count,
            h3_resolutions=[7, 8, 9],
            nlp_total_importance_pct=meta.get("nlp_total_importance_pct"),
            slice_error_analysis=meta.get("slice_error_analysis"),
            top_features=meta.get("top_features", []),
            cities=cities_summary,
        )
