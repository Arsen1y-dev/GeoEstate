#!/usr/bin/env python3
"""
Модуль обучения предиктивных моделей и пространственной валидации (ML Core).
ВКР: Оценка рыночной стоимости недвижимости на основе мультимодальных данных (табличные + H3 + OSM + NLP)
для трёх целевых городов: Москва, Санкт-Петербург, Саратов.

Ключевые методологические принципы (/ml-best-practices & R3):
- Строгое сохранение закрытых/архивных сделок (is_closed == 1) в обучении и валидации.
- Регионально-адаптивная фильтрация экстремальных выбросов по каждому городу.
- 5-фолдовая пространственная блочная кросс-валидация (Spatial Block CV по H3 Res 6) без утечек.
- Сравнение Ridge, RandomForest, LightGBM и трёх вариантов CatBoost.
- Bootstrap 95% CI, Slice-based Error Analysis и TreeSHAP интерпретируемость.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import catboost as cb
import lightgbm as lgb
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestRegressor
from sklearn.linear_model import Ridge
from sklearn.metrics import (
    mean_absolute_error,
    mean_absolute_percentage_error,
    mean_squared_error,
    r2_score,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from ml_service.price_features import (
    CITY_OUTLIER_BOUNDS, LOG_PPM, housing_grade, load_spatial_engine, location_features, price_rub,
)
from ml_service.api.offer_quality import FIELDS, kind, locality_conflict, outside_scope
from pipeline.feature_engineering.nlp_extractor import DOMAIN_PATTERNS

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("MLCore")

TARGET_CITIES: Tuple[str, ...] = ("moscow", "spb", "saratov")

CITY_DISPLAY_NAMES_RU: Dict[str, str] = {
    "moscow": "Москва",
    "spb": "Санкт-Петербург",
    "saratov": "Саратов",
}

# Базовые табличные числовые признаки
BASELINE_NUMERICAL_FEATURES: List[str] = [
    "rooms",
    "area_total",
    "area_living",
    "area_kitchen",
    "floor",
    "floors_total",
    "ceiling_height",
    "building_year",
    "building_age",
    "floor_relative",
    "is_first_floor",
    "is_last_floor",
    "dist_center_km",
]

# Базовые табличные бинарные/категориальные признаки
BASELINE_CATEGORICAL_BINARY_FEATURES: List[str] = [
    "is_newbuilding",
    "is_studio",
    "is_apartments",
    "bathroom_separate",
    "bathroom_combined",
    "windows_courtyard",
    "windows_street",
    "renovation_design",
    "renovation_euro",
    "renovation_cosmetic",
    "renovation_needs_repair",
    "has_furniture",
    "has_appliances",
    "building_brick",
    "building_monolith",
    "building_panel",
    "has_passenger_elevator",
    "has_freight_elevator",
    "parking_underground",
    "deal_direct",
]

# Геопространственные признаки (OSM POI + Uber H3 Q(h))
GEO_SPATIAL_FEATURES: List[str] = [
    "dist_metro_m",
    "count_metro_1000m",
    "dist_schools_m",
    "count_schools_1000m",
    "dist_parks_m",
    "count_parks_1000m",
    "dist_malls_m",
    "count_malls_1000m",
    "dist_healthcare_m",
    "count_healthcare_1000m",
    "urban_quality_index",
]

H3_CATEGORICAL_FEATURES: List[str] = [
    "h3_res8",
    "h3_res9",
]

NLP_REGEX_FEATURES: List[str] = list(DOMAIN_PATTERNS.keys())

LEGACY_RUS_TO_ENG: Dict[str, str] = {
    "ID": "offer_id",
    "Адрес": "address",
    "Ссылка": "url",
    "Цена": "price",
    "Количество комнат": "rooms",
    "Общая площадь": "area_total",
    "Жилая площадь": "area_living",
    "Год постройки": "building_year",
    "Срок сдачи": "delivery_year",
    "Широта": "latitude",
    "Долгота": "longitude",
    "Расстояние до центра (км)": "dist_center_km",
    "Цена за м²": "price_per_m2",
    "Возраст дома": "building_age",
    "санузел_раздельный": "bathroom_separate",
    "санузел_совмещенный": "bathroom_combined",
    "окна_во двор": "windows_courtyard",
    "окна_на улицу": "windows_street",
    "ремонт_дизайнерский": "renovation_design",
    "ремонт_евро": "renovation_euro",
    "ремонт_косметический": "renovation_cosmetic",
    "ремонт_требует ремонта": "renovation_needs_repair",
    "Мебель_есть": "has_furniture",
    "Техника_есть": "has_appliances",
    "тип_дома_кирпичный": "building_brick",
    "тип_дома_монолитный": "building_monolith",
    "тип_дома_панельный": "building_panel",
    "Пассажирский лифт_есть": "has_passenger_elevator",
    "Грузовой лифт_есть": "has_freight_elevator",
    "парковка_подземная": "parking_underground",
    "вид_сделки_прямая продажа": "deal_direct",
    "Этаж_относительный": "floor_relative",
    "Первый_этаж": "is_first_floor",
    "Последний_этаж": "is_last_floor",
}


def _coerce_binary_series(series: pd.Series) -> pd.Series:
    if pd.api.types.is_bool_dtype(series):
        return series.astype(int)
    if pd.api.types.is_numeric_dtype(series):
        return (series.fillna(0).astype(float) > 0).astype(int)
    return (
        series.fillna("")
        .astype(str)
        .str.strip()
        .str.lower()
        .isin({"1", "true", "yes", "да"})
        .astype(int)
    )


def load_and_preprocess_dataset(csv_path: Path, city: str = "moscow") -> pd.DataFrame:
    """
    Загружает датасет для заданного города, нормализует признаки и очищает от
    нереалистичных выбросов. Закрытые/архивные объявления (is_closed == 1)
    НЕ исключаются из обучающей выборки (требование R3).
    """
    city_key = (city or "moscow").strip().lower()
    if city_key not in TARGET_CITIES:
        raise ValueError(f"Unsupported training city {city_key!r}: Engels research requires independently verified GAR coordinates and release_validation admission")
    bounds = CITY_OUTLIER_BOUNDS[city_key]

    logger.info("Загрузка датасета (%s): %s", city_key, csv_path)
    df = pd.read_csv(csv_path, low_memory=False)

    # Переименовываем legacy-русские колонки, избегая дубликатов
    rename_map = {
        k: v for k, v in LEGACY_RUS_TO_ENG.items() if k in df.columns and v not in df.columns
    }
    if rename_map:
        df = df.rename(columns=rename_map)
    df = df.loc[:, ~df.columns.duplicated()].copy()

    # Булевы и бинарные колонки -> int (0/1)
    bool_cols = df.select_dtypes(include=["bool"]).columns
    for c in bool_cols:
        df[c] = df[c].astype(int)

    if "is_closed" in df.columns:
        df["is_closed"] = _coerce_binary_series(df["is_closed"])
    else:
        df["is_closed"] = 0

    evidence = df.loc[:, sorted((FIELDS | {"latitude", "longitude"}).intersection(df.columns))].fillna("")
    if len(evidence.columns):
        excluded = [bool(kind(r)) or locality_conflict(city_key, r.get("address"))
                    or outside_scope(city_key, r.get("latitude"), r.get("longitude"))
                    for r in evidence.to_dict("records")]
        logger.info("[%s] Excluded non-comparable offers: %d", city_key, sum(excluded))
        df = df.loc[~np.asarray(excluded, dtype=bool)].copy()

    # Приведение числовых признаков
    num_to_coerce = set(
        BASELINE_NUMERICAL_FEATURES
        + GEO_SPATIAL_FEATURES
        + ["price", "price_old", "price_per_m2", "latitude", "longitude", "days_on_market"]
    )
    for col in num_to_coerce:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    for bin_col in BASELINE_CATEGORICAL_BINARY_FEATURES + NLP_REGEX_FEATURES:
        if bin_col in df.columns:
            df[bin_col] = _coerce_binary_series(df[bin_col])

    # Если отсутствует price_per_m2, вычисляем из price / area_total
    if "price_per_m2" not in df.columns and "price" in df.columns and "area_total" in df.columns:
        df["price_per_m2"] = df["price"] / df["area_total"].replace(0, np.nan)

    # Синтезируем недостающие производные признаки при чтении старых схем
    if "building_age" not in df.columns and "building_year" in df.columns:
        df["building_age"] = (2026 - df["building_year"]).clip(lower=0, upper=200)
    if "floor_relative" not in df.columns and "floor" in df.columns and "floors_total" in df.columns:
        df["floor_relative"] = df["floor"] / df["floors_total"].replace(0, np.nan)
    if "is_first_floor" not in df.columns and "floor" in df.columns:
        df["is_first_floor"] = (df["floor"] == 1).astype(int)
    if "is_last_floor" not in df.columns and "floor" in df.columns and "floors_total" in df.columns:
        df["is_last_floor"] = (df["floor"] == df["floors_total"]).astype(int)

    # Регионально-адаптивная фильтрация выбросов (без удаления is_closed == 1!)
    initial_len = len(df)
    mask = (
        df["price"].notna()
        & df["area_total"].notna()
        & df["price_per_m2"].notna()
        & (df["price"] >= bounds["min_price"])
        & (df["price"] <= bounds["max_price"])
        & (df["area_total"] >= bounds["min_area"])
        & (df["area_total"] <= bounds["max_area"])
        & (df["price_per_m2"] >= bounds["min_ppm2"])
        & (df["price_per_m2"] <= bounds["max_ppm2"])
    )
    df = df[mask].copy().reset_index(drop=True)

    active_cnt = int((df["is_closed"] == 0).sum())
    closed_cnt = int((df["is_closed"] == 1).sum())
    logger.info(
        "[%s] Отфильтровано выбросов: %d | Осталось: %d (активных: %d, закрытых/проданных: %d)",
        city_key,
        initial_len - len(df),
        len(df),
        active_cnt,
        closed_cnt,
    )

    for col in H3_CATEGORICAL_FEATURES:
        if col in df.columns:
            df[col] = df[col].fillna("missing").astype(str)

    df["log_price"] = np.log(df["price"])
    return df


def impute_fold_without_leakage(
    train_df: pd.DataFrame,
    val_df: pd.DataFrame,
    numerical_cols: List[str],
) -> Tuple[pd.DataFrame, pd.DataFrame, Dict[str, float]]:
    """
    Strict Featurization Ordering (/ml-best-practices):
    Вычисляет медианы числовых признаков СТРОГО на обучающем фолде (train_df)
    и применяет их к train_df и val_df, исключая утечку статистик.
    """
    train_clean = train_df.copy()
    val_clean = val_df.copy()
    medians: Dict[str, float] = {}

    for col in numerical_cols:
        if col in train_clean.columns:
            valid = train_clean[col].dropna()
            med_val = float(valid.median()) if not valid.empty else 0.0
            medians[col] = round(med_val, 4)
            train_clean[col] = train_clean[col].fillna(med_val)
            val_clean[col] = val_clean[col].fillna(med_val)

    return train_clean, val_clean, medians


def duan_smearing_factor(y_train_log: np.ndarray, pred_train_log: np.ndarray) -> float:
    """Поправка смещения Дюана (Duan's Smearing Estimator) для лог-регрессии."""
    residuals_log = y_train_log - pred_train_log
    factor = float(np.mean(np.exp(np.clip(residuals_log, -2.0, 2.0))))
    return max(0.8, min(1.3, factor))


def bootstrap_metric_ci(
    y_true: np.ndarray,
    y_pred: np.ndarray,
    n_bootstrap: int = 300,
    seed: int = 42,
) -> Dict[str, Tuple[float, float]]:
    """Вычисляет 95% Bootstrap доверительные интервалы для MAPE и MAE."""
    rng = np.random.default_rng(seed)
    n = len(y_true)
    if n == 0:
        return {"MAPE_ci95": (0.0, 0.0), "MAE_ci95": (0.0, 0.0)}

    mape_samples: List[float] = []
    mae_samples: List[float] = []

    for _ in range(n_bootstrap):
        idx = rng.integers(0, n, size=n)
        yt, yp = y_true[idx], y_pred[idx]
        mape_samples.append(float(mean_absolute_percentage_error(yt, yp) * 100.0))
        mae_samples.append(float(mean_absolute_error(yt, yp)))

    return {
        "MAPE_ci95": (
            round(float(np.percentile(mape_samples, 2.5)), 2),
            round(float(np.percentile(mape_samples, 97.5)), 2),
        ),
        "MAE_ci95": (
            round(float(np.percentile(mae_samples, 2.5)), 2),
            round(float(np.percentile(mae_samples, 97.5)), 2),
        ),
    }


def compute_slice_error_analysis(
    df_eval: pd.DataFrame, y_true: np.ndarray, y_pred: np.ndarray
) -> Dict[str, Any]:
    """
    Slice-based Error Analysis (/ml-best-practices):
    Анализ точности модели по комнатности, поясам удаленности и статусу сделки (active vs closed).
    """
    slices: Dict[str, Any] = {"by_rooms": {}, "by_distance_belt": {}, "by_lifecycle": {}}
    ape = np.abs(y_true - y_pred) / np.maximum(y_true, 1.0) * 100.0

    if "rooms" in df_eval.columns:
        rooms = df_eval["rooms"].fillna(-1).values
        room_masks = [
            ("studio", rooms == 0),
            ("1", rooms == 1),
            ("2", rooms == 2),
            ("3", rooms == 3),
            ("4+", rooms >= 4),
        ]
        for label, mask in room_masks:
            if int(mask.sum()) >= 5:
                slices["by_rooms"][label] = {
                    "count": int(mask.sum()),
                    "MAPE_pct": round(float(np.mean(ape[mask])), 2),
                }

    if "dist_center_km" in df_eval.columns:
        dist = df_eval["dist_center_km"].fillna(999.0).values
        for belt_name, mask in [
            ("center", dist < 5.0),
            ("middle", (dist >= 5.0) & (dist < 12.0)),
            ("periphery", dist >= 12.0),
        ]:
            if int(mask.sum()) >= 5:
                slices["by_distance_belt"][belt_name] = {
                    "count": int(mask.sum()),
                    "MAPE_pct": round(float(np.mean(ape[mask])), 2),
                }

    if "is_closed" in df_eval.columns:
        closed_vals = df_eval["is_closed"].fillna(0).values
        for status_name, mask in [
            ("active", closed_vals == 0),
            ("closed", closed_vals == 1),
        ]:
            if int(mask.sum()) >= 5:
                slices["by_lifecycle"][status_name] = {
                    "count": int(mask.sum()),
                    "MAPE_pct": round(float(np.mean(ape[mask])), 2),
                }

    return slices


def calculate_metrics(y_true: np.ndarray, y_pred: np.ndarray) -> Dict[str, float]:
    """Вычисляет стандартный набор метрик регрессии: MAE, RMSE, MAPE (%), R2."""
    mae = mean_absolute_error(y_true, y_pred)
    rmse = math.sqrt(mean_squared_error(y_true, y_pred))
    mape = mean_absolute_percentage_error(y_true, y_pred) * 100.0
    r2 = r2_score(y_true, y_pred)
    return {
        "MAE": round(float(mae), 2),
        "RMSE": round(float(rmse), 2),
        "MAPE_pct": round(float(mape), 2),
        "R2": round(float(r2), 4),
    }


def spatial_block_kfold(
    df: pd.DataFrame,
    n_splits: int = 5,
    seed: int = 42,
) -> List[Tuple[np.ndarray, np.ndarray]]:
    """
    Пространственная блочная кросс-валидация (Spatial Block Cross-Validation).
    Группирует объекты по родительским гексагонам H3 res 6 (или бинам координат),
    исключая пространственную утечку между train и val.
    """
    import h3

    def safe_parent(idx: Any) -> str:
        if pd.isna(idx):
            return "missing"
        s = str(idx).strip()
        try:
            if h3.is_valid_cell(s):
                return h3.cell_to_parent(s, 6)
        except Exception:
            pass
        return "unknown"

    if "h3_res8" in df.columns and (df["h3_res8"] != "missing").sum() > 0:
        spatial_blocks = df["h3_res8"].apply(safe_parent)
    elif "latitude" in df.columns and "longitude" in df.columns:
        lat_bins = pd.qcut(df["latitude"].rank(method="first"), q=min(10, len(df)), labels=False)
        lon_bins = pd.qcut(df["longitude"].rank(method="first"), q=min(10, len(df)), labels=False)
        spatial_blocks = lat_bins.astype(str) + "_" + lon_bins.astype(str)
    else:
        spatial_blocks = pd.Series(np.arange(len(df)) % n_splits, index=df.index).astype(str)

    unique_blocks = np.array(spatial_blocks.unique())
    rng = np.random.default_rng(seed)
    rng.shuffle(unique_blocks)

    effective_splits = min(n_splits, max(2, len(unique_blocks)))
    block_splits = np.array_split(unique_blocks, effective_splits)
    folds: List[Tuple[np.ndarray, np.ndarray]] = []

    indices = np.arange(len(df))
    for val_blocks in block_splits:
        val_mask = spatial_blocks.isin(val_blocks).values
        train_idx = indices[~val_mask]
        val_idx = indices[val_mask]
        if len(train_idx) > 0 and len(val_idx) > 0:
            folds.append((train_idx, val_idx))

    return folds


def _infer_feature_category(feat_name: str) -> str:
    low = feat_name.lower()
    if low.startswith("nlp_"):
        return "NLP"
    if low.startswith("h3_") or "urban_quality" in low:
        return "H3"
    if low in ("dist_center_km", "latitude", "longitude"):
        return "Geo"
    if low.startswith(("dist_", "count_", "osm_")):
        return "OSM"
    return "Tab"


def _prepare_lgbm_frames(
    train_df: pd.DataFrame,
    val_df: pd.DataFrame,
    features: List[str],
    cat_cols: List[str],
) -> Tuple[pd.DataFrame, pd.DataFrame]:
    """Подготавливает категориальные признаки H3 для LightGBM строго по обучающему фолду."""
    x_tr = train_df[features].copy()
    x_val = val_df[features].copy()
    for col in cat_cols:
        if col in x_tr.columns:
            tr_vals = x_tr[col].astype(str)
            cats = pd.Index(sorted(tr_vals.unique()))
            x_tr[col] = pd.Categorical(tr_vals, categories=cats)
            values = x_val[col].astype(str)
            x_val[col] = pd.Categorical(values.where(values.isin(cats)), categories=cats)
    return x_tr, x_val


LOSS_WEIGHTS = {"RMSE": 0.5, "MAE": 0.5}


def quick_features(columns) -> list[str]:
    fields = ["rooms", "area_total", "latitude", "longitude", "dist_center_km", *GEO_SPATIAL_FEATURES]
    return [c for c in fields if c in columns] + [c for c in columns if c.startswith("osm_")]


def fit_quick_model(frame: pd.DataFrame) -> cb.CatBoostRegressor:
    model = cb.CatBoostRegressor(
        iterations=750, learning_rate=0.07, depth=7, loss_function="MAE",
        thread_count=3, verbose=False, random_seed=42, allow_writing_files=False,
    )
    model.fit(frame[quick_features(frame.columns)], np.log(frame["price"] / frame["area_total"]))
    return model


def summarize_folds(metrics, label):
    return {
        "MAE_mean": round(float(np.mean([m["MAE"] for m in metrics])), 2),
        "RMSE_mean": round(float(np.mean([m["RMSE"] for m in metrics])), 2),
        "MAPE_mean_pct": round(float(np.mean([m["MAPE_pct"] for m in metrics])), 2),
        "R2_mean": round(float(np.mean([m["R2"] for m in metrics])), 4),
        "features_label": label,
    }


def train_quick_model(df, city, folds, output_dir, n_bootstrap):
    fields = quick_features(df.columns)
    sample = df[fields + ["price"]]
    minimum = CITY_OUTLIER_BOUNDS[city]["min_price"]
    predictions = np.full(len(df), np.nan)
    results = []
    for train_idx, val_idx in folds:
        train, val, _ = impute_fold_without_leakage(sample.iloc[train_idx], sample.iloc[val_idx], fields)
        model = fit_quick_model(train)
        predictions[val_idx] = price_rub(
            model.predict(val[fields]), val["area_total"].to_numpy(), minimum, LOG_PPM
        )
        results.append(calculate_metrics(val["price"].to_numpy(), predictions[val_idx]))
    summary = summarize_folds(results, "Быстрая оценка по координатам, площади и комнатам")
    summary.update(bootstrap_metric_ci(df["price"].to_numpy(), predictions, n_bootstrap))
    full, _, _ = impute_fold_without_leakage(sample, sample.iloc[:1], fields)
    fit_quick_model(full).save_model(str(output_dir / f"catboost_quick_{city}.cbm"))
    return summary


def fit_price_model(features: pd.DataFrame, price: pd.Series) -> cb.CatBoost:
    target = np.log(price / features["area_total"])
    models = []
    for loss in LOSS_WEIGHTS:
        model = cb.CatBoostRegressor(
            iterations=900, learning_rate=0.065, depth=7, loss_function=loss,
            thread_count=4, verbose=False, random_seed=42, allow_writing_files=False,
        )
        model.fit(features, target)
        models.append(model)
    return cb.sum_models(models, weights=list(LOSS_WEIGHTS.values()))


def train_and_evaluate_city(
    df: pd.DataFrame,
    city: str,
    output_dir: Path,
    n_splits: int = 5,
    n_bootstrap: int = 300,
) -> Dict[str, Any]:
    """
    Обучает и сравнивает 6 моделей для одного города на Spatial Block CV:
    1. Ridge_Baseline_Tabular
    2. RandomForest_Tabular
    3. CatBoost_Tabular
    4. LightGBM_Spatial_H3_OSM
    5. CatBoost_Quick (комнаты, площадь, местоположение)
    6. CatBoost_Spatial_H3_OSM (ансамбль для полной карточки, H3 задаёт разбиение)
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    city_key = city.strip().lower()
    folds = spatial_block_kfold(df, n_splits=n_splits)

    tab_num = [f for f in BASELINE_NUMERICAL_FEATURES if f in df.columns]
    tab_bin = [f for f in BASELINE_CATEGORICAL_BINARY_FEATURES if f in df.columns]
    tab_features = tab_num + tab_bin

    geo_features = [f for f in GEO_SPATIAL_FEATURES if f in df.columns]
    nlp_features = [f for f in NLP_REGEX_FEATURES if f in df.columns]
    h3_features = [f for f in H3_CATEGORICAL_FEATURES if f in df.columns]
    legacy_features = tab_features + geo_features + nlp_features + h3_features
    context = [c for c in ("latitude", "longitude", "housing_grade") if c in df]
    context += [c for c in df if c.startswith("osm_")]
    catboost_features = tab_features + geo_features + nlp_features + context
    numerical_cols = tab_num + geo_features + context
    minimum = CITY_OUTLIER_BOUNDS[city_key]["min_price"]

    results: Dict[str, List[Dict[str, float]]] = {
        "Ridge_Baseline_Tabular": [],
        "RandomForest_Tabular": [],
        "CatBoost_Tabular": [],
        "LightGBM_Spatial_H3_OSM": [],
        "CatBoost_Spatial_H3_OSM": [],
    }

    logger.info(
        "[%s] Запуск Spatial Block CV (%d фолдов) | Признаков: Tab=%d, Geo=%d, NLP=%d, H3=%d (Всего=%d)",
        city_key,
        len(folds),
        len(tab_features),
        len(geo_features),
        len(nlp_features),
        len(h3_features),
        len(catboost_features),
    )

    oof_preds_cb = np.zeros(len(df))
    oof_preds_lgb = np.zeros(len(df))
    oof_mask = np.zeros(len(df), dtype=bool)

    for fold_idx, (train_idx, val_idx) in enumerate(folds):
        train_df, val_df, _ = impute_fold_without_leakage(
            df.iloc[train_idx], df.iloc[val_idx], numerical_cols
        )

        y_train_price = train_df["price"].values
        y_val_price = val_df["price"].values
        y_train_log = train_df["log_price"].values

        # 1. Ridge Baseline (Tabular)
        ridge = Ridge(alpha=10.0)
        ridge.fit(train_df[tab_features], y_train_log)
        smear_ridge = duan_smearing_factor(y_train_log, ridge.predict(train_df[tab_features]))
        pred_ridge = np.exp(np.clip(ridge.predict(val_df[tab_features]), 10.0, 22.0)) * smear_ridge
        results["Ridge_Baseline_Tabular"].append(calculate_metrics(y_val_price, pred_ridge))

        # 2. Random Forest (Tabular)
        rf = RandomForestRegressor(n_estimators=80, max_depth=14, n_jobs=4, random_state=42)
        rf.fit(train_df[tab_features], y_train_log)
        smear_rf = duan_smearing_factor(y_train_log, rf.predict(train_df[tab_features]))
        pred_rf = np.exp(np.clip(rf.predict(val_df[tab_features]), 10.0, 22.0)) * smear_rf
        results["RandomForest_Tabular"].append(calculate_metrics(y_val_price, pred_rf))

        # 3. CatBoost Tabular Only
        cb_tab = cb.CatBoostRegressor(
            iterations=500,
            learning_rate=0.06,
            depth=6,
            loss_function="MAE",
            allow_writing_files=False,
            thread_count=4,
            verbose=False,
            random_seed=42,
        )
        cb_tab.fit(train_df[tab_features], y_train_price, eval_set=(val_df[tab_features], y_val_price))
        pred_cb_tab = np.maximum(100_000.0, cb_tab.predict(val_df[tab_features]))
        results["CatBoost_Tabular"].append(calculate_metrics(y_val_price, pred_cb_tab))

        # 4. LightGBM (Tabular + H3 + OSM + NLP)
        x_tr_lgb, x_val_lgb = _prepare_lgbm_frames(train_df, val_df, legacy_features, h3_features)
        lgbm = lgb.LGBMRegressor(
            n_estimators=700,
            learning_rate=0.05,
            num_leaves=63,
            objective="regression_l1",
            min_child_samples=20,
            subsample=0.8,
            subsample_freq=1,
            colsample_bytree=0.8,
            random_state=42,
            n_jobs=4,
            verbose=-1,
        )
        lgbm.fit(
            x_tr_lgb,
            y_train_price,
            eval_set=[(x_val_lgb, y_val_price)],
            callbacks=[lgb.early_stopping(50, verbose=False)],
        )
        pred_lgb = np.maximum(100_000.0, lgbm.predict(x_val_lgb))
        oof_preds_lgb[val_idx] = pred_lgb
        results["LightGBM_Spatial_H3_OSM"].append(calculate_metrics(y_val_price, pred_lgb))

        cb_spatial = fit_price_model(train_df[catboost_features], train_df["price"])
        pred_cb_spatial = price_rub(
            cb_spatial.predict(val_df[catboost_features]), val_df["area_total"].to_numpy(), minimum, LOG_PPM
        )
        oof_preds_cb[val_idx] = pred_cb_spatial
        oof_mask[val_idx] = True
        results["CatBoost_Spatial_H3_OSM"].append(calculate_metrics(y_val_price, pred_cb_spatial))

        logger.info(
            "[%s] Фолд %d/%d | CB_Tab MAPE=%.2f%% | LGBM MAPE=%.2f%% | CB_Ensemble MAPE=%.2f%%",
            city_key,
            fold_idx + 1,
            len(folds),
            results["CatBoost_Tabular"][-1]["MAPE_pct"],
            results["LightGBM_Spatial_H3_OSM"][-1]["MAPE_pct"],
            results["CatBoost_Spatial_H3_OSM"][-1]["MAPE_pct"],
        )

    # Агрегация метрик по фолдам
    feature_labels = {
        "Ridge_Baseline_Tabular": "Табличные (линейная база)",
        "RandomForest_Tabular": "Табличные + радиус от центра",
        "CatBoost_Tabular": "Только табличные характеристики",
        "LightGBM_Spatial_H3_OSM": "Tab + H3 + OSM + NLP (LightGBM)",
        "CatBoost_Spatial_H3_OSM": "Цена за м², координаты, класс жилья, OSM и NLP",
    }

    summary = {k: summarize_folds(v, feature_labels[k]) for k, v in results.items()}

    # Bootstrap 95% CI и Slice Error Analysis на OOF-предсказаниях
    y_eval = df.loc[oof_mask, "price"].values
    oof_cb_eval = oof_preds_cb[oof_mask]
    oof_lgb_eval = oof_preds_lgb[oof_mask]
    df_eval = df.loc[oof_mask]

    summary["CatBoost_Spatial_H3_OSM"].update(bootstrap_metric_ci(y_eval, oof_cb_eval, n_bootstrap=n_bootstrap))
    summary["LightGBM_Spatial_H3_OSM"].update(bootstrap_metric_ci(y_eval, oof_lgb_eval, n_bootstrap=n_bootstrap))
    slice_analysis = compute_slice_error_analysis(df_eval, y_eval, oof_cb_eval)

    primary = summary.pop("CatBoost_Spatial_H3_OSM")
    summary["CatBoost_Quick"] = train_quick_model(df, city_key, folds, output_dir, n_bootstrap)
    summary["CatBoost_Spatial_H3_OSM"] = primary

    # Обучение финальной модели CatBoost на полном датасете города (включая закрытые сделки)
    logger.info("[%s] Обучение финальной модели CatBoost на %d объектах...", city_key, len(df))
    df_full, _, full_medians = impute_fold_without_leakage(df, df.iloc[:1], numerical_cols)
    final_model = fit_price_model(df_full[catboost_features], df_full["price"])

    model_path = output_dir / f"catboost_spatial_{city_key}.cbm"
    final_model.save_model(str(model_path))
    logger.info("[%s] Модель сохранена: %s", city_key, model_path)

    # Важность признаков из финальной модели
    raw_importances = final_model.get_feature_importance()
    total_imp = float(np.sum(raw_importances)) or 1.0
    feat_imps = [
        {
            "feature": fname,
            "importance": round(float(imp / total_imp * 100.0), 2),
            "category": _infer_feature_category(fname),
        }
        for fname, imp in zip(catboost_features, raw_importances)
    ]
    feat_imps.sort(key=lambda x: x["importance"], reverse=True)
    nlp_total_imp = round(sum(x["importance"] for x in feat_imps if x["category"] == "NLP"), 2)

    active_count = int((df["is_closed"] == 0).sum())
    closed_count = int((df["is_closed"] == 1).sum())

    lgbm_summary = dict(summary["LightGBM_Spatial_H3_OSM"])
    lgbm_summary["model_name"] = "LightGBM_Spatial_H3_OSM"

    metadata: Dict[str, Any] = {
        "trained_city": city_key,
        "city_display_name": CITY_DISPLAY_NAMES_RU.get(city_key, city_key),
        "model_type": "CatBoost ensemble (log ₽/м², OSM + NLP)",
        "target": LOG_PPM,
        "loss_weights": LOSS_WEIGHTS,
        "validation_strategy": f"Spatial Block K-Fold Cross-Validation ({len(folds)} splits, H3 Res 6 blocks)",
        "features": {
            "all_features": catboost_features,
            "categorical_features": [],
            "spatial_features": geo_features + [c for c in context if c != "housing_grade"],
            "nlp_features": nlp_features,
            "baseline_features": tab_features,
        },
        "features_count": len(catboost_features),
        "imputation_medians": full_medians,
        "spatial_cross_validation_results": summary,
        "metrics": summary,
        "lightgbm_comparison": lgbm_summary,
        "slice_error_analysis": slice_analysis,
        "top_features": feat_imps[:20],
        "nlp_total_importance_pct": nlp_total_imp,
        "n_samples": len(df),
        "n_train_samples": len(df),
        "n_total_samples": len(df),
        "active_count": active_count,
        "closed_count": closed_count,
    }

    city_metrics_path = output_dir / f"evaluation_metrics_{city_key}.json"
    with open(city_metrics_path, "w", encoding="utf-8") as f:
        json.dump(metadata, f, ensure_ascii=False, indent=2)
    logger.info("[%s] Метрики сохранены: %s", city_key, city_metrics_path)

    return metadata


def generate_shap_analysis(
    df: pd.DataFrame,
    city: str,
    model_path: Path,
    metadata: Dict[str, Any],
    output_dir: Path,
) -> None:
    """Генерирует TreeSHAP графики важности признаков для заданного города."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import shap

    city_key = city.strip().lower()
    city_ru = CITY_DISPLAY_NAMES_RU.get(city_key, city_key)
    logger.info("[%s] Генерация SHAP TreeExplainer...", city_key)

    model = cb.CatBoostRegressor()
    model.load_model(str(model_path))

    features = metadata["features"]["all_features"]
    medians = metadata.get("imputation_medians", {})

    sample_df = df[features].sample(n=min(1000, len(df)), random_state=42).copy()
    for col, med in medians.items():
        if col in sample_df.columns:
            sample_df[col] = sample_df[col].fillna(med)
    for col in H3_CATEGORICAL_FEATURES:
        if col in sample_df.columns:
            sample_df[col] = sample_df[col].fillna("missing").astype(str)

    explainer = shap.TreeExplainer(model)
    shap_values = explainer.shap_values(sample_df)
    if metadata.get("target") == LOG_PPM:
        shap_values = shap_values * 100

    # 1. SHAP Summary Plot
    plt.figure(figsize=(12, 8))
    shap.summary_plot(shap_values, sample_df, show=False, max_display=15)
    plt.title(f"TreeSHAP: Вклад в логарифм цены за м² × 100 ({city_ru})", fontsize=13, pad=15)
    plt.tight_layout()
    summary_city_path = output_dir / f"shap_summary_plot_{city_key}.png"
    plt.savefig(summary_city_path, dpi=220)
    if city_key == "moscow":
        plt.savefig(output_dir / "shap_summary_plot.png", dpi=220)
    plt.close()

    # 2. SHAP Bar Plot
    plt.figure(figsize=(10, 6))
    shap.summary_plot(shap_values, sample_df, plot_type="bar", show=False, max_display=15)
    plt.title(f"Рейтинг важности признаков ({city_ru}, средний |SHAP| × 100)", fontsize=13, pad=15)
    plt.tight_layout()
    bar_city_path = output_dir / f"shap_feature_importance_bar_{city_key}.png"
    plt.savefig(bar_city_path, dpi=220)
    if city_key == "moscow":
        plt.savefig(output_dir / "shap_feature_importance_bar.png", dpi=220)
    plt.close()

    logger.info("[%s] SHAP-графики сохранены: %s, %s", city_key, summary_city_path.name, bar_city_path.name)


def detect_investment_anomalies(
    df: pd.DataFrame,
    city: str,
    model_path: Path,
    metadata: Dict[str, Any],
    output_dir: Path,
) -> pd.DataFrame:
    """
    Детекция инвестиционных аномалий по логарифмическим остаткам log(y_pred) - log(y_actual)
    с локальной волатильностью по H3 Res 8. Сохраняет все поля жизненного цикла (is_closed и др.).
    """
    city_key = city.strip().lower()
    bounds = CITY_OUTLIER_BOUNDS.get(city_key, CITY_OUTLIER_BOUNDS["moscow"])
    logger.info("[%s] Детекция инвестиционных аномалий...", city_key)

    model = cb.CatBoostRegressor()
    model.load_model(str(model_path))

    features = metadata["features"]["all_features"]
    medians = metadata.get("imputation_medians", {})

    work_df = df.copy()
    for col, med in medians.items():
        if col in work_df.columns:
            work_df[col] = work_df[col].fillna(med)
    for col in H3_CATEGORICAL_FEATURES:
        if col in work_df.columns:
            work_df[col] = work_df[col].fillna("missing").astype(str)

    preds = price_rub(
        model.predict(work_df[features]), work_df["area_total"].to_numpy(),
        bounds["min_price"], metadata.get("target", "price"),
    )
    work_df["predicted_price"] = np.round(preds, 0)
    work_df["undervalued_rub"] = np.round(work_df["predicted_price"] - work_df["price"], 0)
    work_df["undervalued_pct"] = np.round(
        (work_df["undervalued_rub"] / np.maximum(work_df["predicted_price"], 1.0)) * 100.0, 2
    )

    log_residual = np.log(np.maximum(work_df["predicted_price"], 1.0)) - np.log(np.maximum(work_df["price"], 1.0))
    global_log_std = max(float(log_residual.std()), 1e-4)
    if "h3_res8" in work_df.columns:
        hex_std = work_df.groupby("h3_res8")["log_price"].transform("std").fillna(global_log_std)
        local_sigma = np.clip(0.5 * hex_std + 0.5 * global_log_std, 0.10, 0.60)
    else:
        local_sigma = global_log_std
    work_df["anomaly_z_score"] = np.round(log_residual / local_sigma, 2)

    work_df["city"] = city_key
    if "dist_metro_m" not in work_df.columns:
        work_df["dist_metro_m"] = 0.0
    if "source" not in work_df.columns:
        work_df["source"] = "yandex"

    anomalies = work_df[
        (work_df["undervalued_pct"] >= 15.0)
        & (work_df["undervalued_pct"] <= 65.0)
        & (work_df["anomaly_z_score"] >= 1.0)
        & (work_df["area_total"] >= 20.0)
    ].sort_values(by="undervalued_pct", ascending=False)

    cols_to_save = [
        "offer_id",
        "city",
        "source",
        "address",
        "rooms",
        "area_total",
        "floor",
        "floors_total",
        "price",
        "price_old",
        "price_change_pct",
        "predicted_price",
        "undervalued_rub",
        "undervalued_pct",
        "anomaly_z_score",
        "h3_res8",
        "dist_metro_m",
        "urban_quality_index",
        "latitude",
        "longitude",
        "url",
        "is_closed",
        "first_seen_at",
        "last_checked_at",
        "closed_at",
        "days_on_market",
    ]
    cols_exist = [c for c in cols_to_save if c in anomalies.columns]
    anomalies_csv = output_dir / f"undervalued_anomalies_{city_key}.csv"
    anomalies[cols_exist].to_csv(anomalies_csv, index=False)

    active_anom = int((anomalies["is_closed"] == 0).sum()) if "is_closed" in anomalies.columns else len(anomalies)
    closed_anom = int((anomalies["is_closed"] == 1).sum()) if "is_closed" in anomalies.columns else 0
    logger.info(
        "[%s] Найдено недооцененных лотов: %d (активных: %d, закрытых: %d) -> %s",
        city_key,
        len(anomalies),
        active_anom,
        closed_anom,
        anomalies_csv,
    )
    return anomalies


def update_combined_evaluation_metrics(
    city_metadata_map: Dict[str, Dict[str, Any]],
    output_dir: Path,
) -> Path:
    """
    Обновляет сводный evaluation_metrics.json (обратная совместимость верхнего уровня для Москвы +
    полный словарь cities для всех трёх целевых городов).
    """
    combined_path = output_dir / "evaluation_metrics.json"
    existing_cities: Dict[str, Any] = {}
    if combined_path.exists():
        try:
            with open(combined_path, "r", encoding="utf-8") as f:
                prev = json.load(f)
            if isinstance(prev.get("cities"), dict):
                existing_cities = prev["cities"]
        except Exception:
            pass

    for c_key, meta in city_metadata_map.items():
        existing_cities[c_key] = meta

    # Также подгружаем evaluation_metrics_{city}.json с диска, если обучался не полный список
    for c_key in TARGET_CITIES:
        if c_key not in existing_cities:
            c_file = output_dir / f"evaluation_metrics_{c_key}.json"
            if c_file.exists():
                try:
                    with open(c_file, "r", encoding="utf-8") as f:
                        existing_cities[c_key] = json.load(f)
                except Exception:
                    pass

    # Never advertise a stale or unapproved Engels research artifact as a served model.
    existing_cities = {k:v for k,v in existing_cities.items() if k in TARGET_CITIES}
    if not existing_cities:
        raise ValueError("No approved city metrics")
    primary_city = "moscow" if "moscow" in existing_cities else next(iter(existing_cities))
    primary_meta = dict(existing_cities[primary_city])
    primary_meta["cities"] = existing_cities

    with open(combined_path, "w", encoding="utf-8") as f:
        json.dump(primary_meta, f, ensure_ascii=False, indent=2)
    logger.info("Сводные метрики обновлены: %s (города: %s)", combined_path, list(existing_cities.keys()))
    return combined_path


def run_training_pipeline(
    city: str = "all",
    data_dir: Optional[Path] = None,
    output_dir: Optional[Path] = None,
    n_splits: int = 5,
    n_bootstrap: int = 300,
    generate_shap: bool = True,
) -> Dict[str, Dict[str, Any]]:
    """Запускает полный конвейер обучения, валидации, SHAP и детекции аномалий для выбранных городов."""
    base_data_dir = data_dir or (PROJECT_ROOT / "data" / "processed")
    out_dir = output_dir or (PROJECT_ROOT / "ml_service" / "models")
    out_dir.mkdir(parents=True, exist_ok=True)

    target_list = list(TARGET_CITIES) if city.strip().lower() == "all" else [city.strip().lower()]
    if any(c not in TARGET_CITIES for c in target_list):
        raise ValueError("Training unsupported city is blocked; use release_validation for independent Engels research")
    trained_metadata: Dict[str, Dict[str, Any]] = {}

    for c_key in target_list:
        csv_path = base_data_dir / c_key / "enriched_listings.csv"
        if not csv_path.exists():
            raise FileNotFoundError(f"Датасет не найден для города '{c_key}': {csv_path}")

        df = load_and_preprocess_dataset(csv_path, city=c_key)
        if "housing_class" in df:
            df["housing_grade"] = df["housing_class"].map(housing_grade)
        if {"latitude", "longitude"}.issubset(df):
            engine = load_spatial_engine(base_data_dir.parent / "geo_osm", c_key)
            df = df.join(location_features(df, engine))
        meta = train_and_evaluate_city(
            df=df,
            city=c_key,
            output_dir=out_dir,
            n_splits=n_splits,
            n_bootstrap=n_bootstrap,
        )
        model_path = out_dir / f"catboost_spatial_{c_key}.cbm"
        if generate_shap:
            generate_shap_analysis(df=df, city=c_key, model_path=model_path, metadata=meta, output_dir=out_dir)
        detect_investment_anomalies(df=df, city=c_key, model_path=model_path, metadata=meta, output_dir=out_dir)
        trained_metadata[c_key] = meta

    update_combined_evaluation_metrics(trained_metadata, out_dir)
    return trained_metadata


def main() -> None:
    parser = argparse.ArgumentParser(description="Обучение мультимодальных ML-моделей (CatBoost + LightGBM) по 3 городам")
    parser.add_argument(
        "--city",
        default="all",
        choices=["moscow", "spb", "saratov", "all"],
        help="Целевой город: moscow, spb, saratov или all (по умолчанию all)",
    )
    parser.add_argument("--data-dir", type=Path, default=None, help="Корневая папка data/processed")
    parser.add_argument("--output-dir", type=Path, default=None, help="Папка сохранения моделей")
    parser.add_argument("--skip-shap", action="store_true", help="Пропустить генерацию PNG-графиков SHAP")
    args = parser.parse_args()

    trained = run_training_pipeline(
        city=args.city,
        data_dir=args.data_dir,
        output_dir=args.output_dir,
        generate_shap=not args.skip_shap,
    )

    print("\n" + "=" * 78)
    print("ИТОГИ ПРОСТРАНСТВЕННОЙ ВАЛИДАЦИИ (SPATIAL BLOCK CV, 5 FOLDS)")
    print("=" * 78)
    for c_key, meta in trained.items():
        print(
            f"\nГород: {c_key.upper()} | Выборка: {meta['n_samples']:,} "
            f"(активных: {meta['active_count']:,}, закрытых: {meta['closed_count']:,}) | Фичей: {meta['features_count']}"
        )
        for model_name, m in meta["spatial_cross_validation_results"].items():
            ci_str = f" CI95={m['MAPE_ci95']}" if "MAPE_ci95" in m else ""
            print(
                f"  {model_name:<26} | MAPE: {m['MAPE_mean_pct']:>5.2f}%{ci_str:<16} | "
                f"R²: {m['R2_mean']:>6.4f} | MAE: {m['MAE_mean']:>10,.0f} ₽"
            )
    print("=" * 78)


if __name__ == "__main__":
    main()
