"""
Main feature engineering pipeline orchestrator.
Enriches real estate datasets (.csv or .jsonl) with OSM infrastructure features,
Uber H3 hexagonal layers (Res 8 & Res 9), and domain NLP tags.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import logging
import math
import os
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from parser.schema import describes_fractional_sale
from pipeline.feature_engineering.nlp_extractor import NLPExtractor, build_unified_text_series
from pipeline.feature_engineering.osm_fetcher import OSMCollector
from pipeline.feature_engineering.spatial_metrics import SpatialMetricsEngine

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

CITY_CENTERS: Dict[str, Tuple[float, float]] = {
    "moscow": (55.7539, 37.6208),
    "spb": (59.9343, 30.3351),
    "saratov": (51.5336, 46.0343),
}

LEGACY_RUS_TO_ENG: Dict[str, str] = {
    "ID": "offer_id",
    "Адрес": "address",
    "Ссылка": "url",
    "Цена": "price",
    "Количество комнат": "rooms",
    "Общая площадь": "area_total",
    "Жилая площадь": "area_living",
    "Год постройки": "building_year",
    "Срок сдачи": "completion_term",
    "Широта": "latitude",
    "Долгота": "longitude",
    "Расстояние до центра (км)": "dist_center_km",
    "Цена за м²": "price_per_m2",
    "Возраст дома": "building_age",
    "Заголовок карточки": "title",
    "Описание": "description",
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
    "Двор_закрытый": "yard_closed",
    "парковка_подземная": "parking_underground",
    "вид_сделки_прямая продажа": "deal_direct",
    "способ_продажи_свободная": "sale_free",
    "Этаж_относительный": "floor_relative",
    "Первый_этаж": "is_first_floor",
    "Последний_этаж": "is_last_floor",
}

BOOL_TO_INT_COLS: Tuple[str, ...] = (
    "is_newbuilding",
    "has_mortgage",
    "is_share",
    "is_closed",
    "is_studio",
    "is_free_layout",
    "is_apartments",
    "is_penthouse",
    "has_furniture",
    "has_appliances",
    "warm_floor",
    "has_internet",
    "gas_supply",
    "house_emergency",
    "has_elevator",
    "has_concierge",
    "has_garbage_chute",
    "has_floor_plan",
)


def _haversine_vec_km(lats: np.ndarray, lons: np.ndarray, c_lat: float, c_lon: float) -> np.ndarray:
    """Vectorized Haversine distance to city center in km."""
    phi1 = np.radians(lats)
    phi2 = math.radians(c_lat)
    dphi = np.radians(c_lat - lats)
    dlambda = np.radians(c_lon - lons)
    a = np.sin(dphi / 2.0) ** 2 + np.cos(phi1) * math.cos(phi2) * np.sin(dlambda / 2.0) ** 2
    return np.round(6371.0 * 2.0 * np.arctan2(np.sqrt(a), np.sqrt(1.0 - a)), 2)


def resolve_default_input_path(city: str, explicit_input: str = "auto") -> str:
    """Resolves the raw input file (.jsonl preferred, .csv fallback) for any target city."""
    if explicit_input and explicit_input != "auto":
        return explicit_input

    city_key = city.lower()
    jsonl_candidate = os.path.join("data", "raw", city_key, "details.jsonl")
    if os.path.exists(jsonl_candidate) and os.path.getsize(jsonl_candidate) > 0:
        return jsonl_candidate

    csv_candidate = os.path.join("data", "raw", city_key, "details.csv")
    if os.path.exists(csv_candidate) and os.path.getsize(csv_candidate) > 0:
        return csv_candidate

    raise FileNotFoundError(
        f"Could not resolve raw input dataset for city '{city_key}' "
        f"(checked {jsonl_candidate} and {csv_candidate})"
    )


def _load_jsonl_defensively(path: str) -> pd.DataFrame:
    """
    Reads JSONL line-by-line defensively so actively-appended files
    with a partial/corrupted trailing line never crash the pipeline.
    """
    records: List[Dict[str, Any]] = []
    skipped = 0
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line_no, raw_line in enumerate(f, start=1):
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped)
            except json.JSONDecodeError as exc:
                skipped += 1
                logger.warning(
                    "Skipping corrupted/partial JSONL line %d in %s: %s",
                    line_no,
                    path,
                    exc,
                )
                continue
            if isinstance(obj, dict):
                obj.pop("raw_parameters", None)
                obj.pop("unmapped_parameters", None)
                records.append(obj)
            else:
                skipped += 1

    if skipped:
        logger.warning("Total skipped invalid JSONL lines in %s: %d", path, skipped)
    return pd.DataFrame(records)


def _coerce_bool_to_int(series: pd.Series) -> pd.Series:
    """Converts bool/int/string truthy series into 0/1 integer series."""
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


def _deduplicate_listings(df: pd.DataFrame) -> pd.DataFrame:
    """
    Deduplicates listings by (source, offer_id), keeping the latest / most complete record
    while NEVER dropping closed listings.
    """
    if df.empty or "offer_id" not in df.columns:
        return df

    work = df.copy()
    work["offer_id"] = work["offer_id"].fillna("").astype(str).str.strip()
    if "source" not in work.columns:
        work["source"] = "yandex"
    else:
        work["source"] = work["source"].fillna("yandex").astype(str).str.strip().str.lower()
        work.loc[work["source"] == "", "source"] = "yandex"

    valid_id_mask = work["offer_id"] != ""
    if not valid_id_mask.any():
        return work

    # Build monotonic sort keys: timestamp ascending, completeness ascending -> keep='last'
    ts_col = "last_checked_at" if "last_checked_at" in work.columns else "parsed_at"
    if ts_col in work.columns:
        work["_dedup_ts"] = pd.to_datetime(work[ts_col], utc=True, errors="coerce")
        if "parsed_at" in work.columns and ts_col != "parsed_at":
            work["_dedup_ts"] = work["_dedup_ts"].fillna(
                pd.to_datetime(work["parsed_at"], utc=True, errors="coerce")
            )
    else:
        work["_dedup_ts"] = pd.NaT

    if "completeness_score" in work.columns:
        work["_dedup_comp"] = pd.to_numeric(work["completeness_score"], errors="coerce").fillna(0.0)
    else:
        work["_dedup_comp"] = work.notna().sum(axis=1).astype(float)

    work["_orig_order"] = np.arange(len(work))

    has_id_df = work[valid_id_mask].sort_values(
        by=["_dedup_ts", "_dedup_comp", "_orig_order"],
        ascending=[True, True, True],
        na_position="first",
    )
    before = len(has_id_df)
    has_id_df = has_id_df.drop_duplicates(subset=["source", "offer_id"], keep="last")
    removed = before - len(has_id_df)
    if removed > 0:
        logger.info("Deduplicated %d duplicate rows by (source, offer_id)", removed)

    no_id_df = work[~valid_id_mask]
    combined = pd.concat([has_id_df, no_id_df], axis=0).sort_values("_orig_order")
    combined = combined.drop(columns=["_dedup_ts", "_dedup_comp", "_orig_order"])
    return combined.reset_index(drop=True)


def _normalize_and_backfill_lifecycle(df: pd.DataFrame, city: str) -> pd.DataFrame:
    """
    Normalizes schema to unified English snake_case and backfills lifecycle fields
    without ever dropping closed/sold listings.
    """
    work = df.copy()

    # Translate legacy Russian columns only when English target doesn't already exist
    rename_map = {
        rus: eng
        for rus, eng in LEGACY_RUS_TO_ENG.items()
        if rus in work.columns and eng not in work.columns
    }
    if rename_map:
        work = work.rename(columns=rename_map)
    # Drop leftover Russian aliases if English equivalent is already present
    leftover_rus = [rus for rus in LEGACY_RUS_TO_ENG if rus in work.columns]
    if leftover_rus:
        work = work.drop(columns=leftover_rus)

    work["city"] = city.lower()
    if "source" not in work.columns:
        work["source"] = "yandex"
    else:
        work["source"] = work["source"].fillna("yandex").astype(str).str.strip().str.lower()
        work.loc[work["source"] == "", "source"] = "yandex"

    if "offer_id" not in work.columns:
        work["offer_id"] = [f"{city}_{i}" for i in range(len(work))]
    else:
        work["offer_id"] = work["offer_id"].fillna("").astype(str).str.strip()

    # Normalize numeric price fields
    for p_col in ("price", "price_old", "price_per_m2", "area_total"):
        if p_col in work.columns:
            work[p_col] = pd.to_numeric(work[p_col], errors="coerce")

    if "price" in work.columns and "area_total" in work.columns:
        if "price_per_m2" not in work.columns:
            work["price_per_m2"] = np.nan
        mask_missing_ppm = work["price_per_m2"].isna() | (work["price_per_m2"] <= 0)
        work.loc[mask_missing_ppm, "price_per_m2"] = (
            work.loc[mask_missing_ppm, "price"]
            / work.loc[mask_missing_ppm, "area_total"].replace(0, np.nan)
        )

    if "price_old" not in work.columns:
        work["price_old"] = np.nan

    if "price_change_pct" not in work.columns:
        work["price_change_pct"] = np.nan
    else:
        work["price_change_pct"] = pd.to_numeric(work["price_change_pct"], errors="coerce")

    if "price" in work.columns:
        pct_mask = (
            work["price_change_pct"].isna()
            & work["price_old"].notna()
            & (work["price_old"] > 0)
            & work["price"].notna()
        )
        work.loc[pct_mask, "price_change_pct"] = np.round(
            (work.loc[pct_mask, "price"] - work.loc[pct_mask, "price_old"])
            / work.loc[pct_mask, "price_old"]
            * 100.0,
            2,
        )

    # Lifecycle fields: is_closed (0/1), first_seen_at, last_checked_at, closed_at, days_on_market
    if "is_closed" in work.columns:
        work["is_closed"] = _coerce_bool_to_int(work["is_closed"])
    else:
        work["is_closed"] = 0

    now_iso = datetime.now(timezone.utc).isoformat()
    if "parsed_at" not in work.columns:
        work["parsed_at"] = now_iso
    else:
        parsed_str = work["parsed_at"].fillna("").astype(str).str.strip()
        work["parsed_at"] = np.where(parsed_str == "", now_iso, parsed_str)

    if "first_seen_at" not in work.columns:
        work["first_seen_at"] = work["parsed_at"]
    else:
        fs = work["first_seen_at"].fillna("").astype(str).str.strip()
        work["first_seen_at"] = np.where(fs == "", work["parsed_at"], fs)

    if "last_checked_at" not in work.columns:
        work["last_checked_at"] = work["parsed_at"]
    else:
        lc = work["last_checked_at"].fillna("").astype(str).str.strip()
        work["last_checked_at"] = np.where(lc == "", work["parsed_at"], lc)

    if "closed_at" not in work.columns:
        work["closed_at"] = np.where(work["is_closed"] == 1, work["last_checked_at"], None)
    else:
        ca = work["closed_at"].where(work["closed_at"].notna(), None)
        ca_str = work["closed_at"].fillna("").astype(str).str.strip()
        need_closed_ts = (work["is_closed"] == 1) & (ca_str == "")
        work["closed_at"] = np.where(
            work["is_closed"] == 1,
            np.where(need_closed_ts, work["last_checked_at"], ca),
            None,
        )

    # Compute/backfill days_on_market as integer >= 0
    if "days_on_market" not in work.columns:
        work["days_on_market"] = np.nan
    else:
        work["days_on_market"] = pd.to_numeric(work["days_on_market"], errors="coerce")

    dom_missing = work["days_on_market"].isna() | (work["days_on_market"] < 0)
    if dom_missing.any():
        start_dt = pd.to_datetime(work.loc[dom_missing, "first_seen_at"], utc=True, errors="coerce")
        end_src = np.where(
            work.loc[dom_missing, "is_closed"] == 1,
            work.loc[dom_missing, "closed_at"],
            work.loc[dom_missing, "last_checked_at"],
        )
        end_dt = pd.to_datetime(pd.Series(end_src, index=work.index[dom_missing]), utc=True, errors="coerce")
        delta_days = ((end_dt - start_dt).dt.total_seconds() / 86400.0).fillna(0.0).clip(lower=0.0)
        work.loc[dom_missing, "days_on_market"] = np.round(delta_days).astype(int)

    work["days_on_market"] = work["days_on_market"].fillna(0).clip(lower=0).astype(int)

    # Coerce boolean flags to 0/1 integers
    for b_col in BOOL_TO_INT_COLS:
        if b_col in work.columns and b_col != "is_closed":
            work[b_col] = _coerce_bool_to_int(work[b_col])

    if "description" in work:
        described_shares = work["description"].map(describes_fractional_sale)
        work["is_share"] = (work.get("is_share", 0) | described_shares).astype(int)

    return work


def _compute_derived_and_onehot_features(df: pd.DataFrame, reference_year: int = 2026) -> pd.DataFrame:
    """
    Computes unified derived numeric and one-hot/binary features required by
    PROJECT.md § 2, ml_service/trainer.py, and ClickHouse loader.
    """
    work = df.copy()

    # Derived numeric features
    if "building_year" in work.columns:
        byear = pd.to_numeric(work["building_year"], errors="coerce")
        work["building_year"] = byear
        valid_yr = (byear >= 1800) & (byear <= reference_year + 5)
        if "building_age" not in work.columns:
            work["building_age"] = np.nan
        else:
            work["building_age"] = pd.to_numeric(work["building_age"], errors="coerce")
        age_missing = work["building_age"].isna() & valid_yr
        work.loc[age_missing, "building_age"] = np.maximum(0.0, reference_year - byear[age_missing])
    elif "building_age" not in work.columns:
        work["building_age"] = np.nan

    floor_num = pd.to_numeric(work["floor"], errors="coerce") if "floor" in work.columns else pd.Series(np.nan, index=work.index)
    floors_total_num = (
        pd.to_numeric(work["floors_total"], errors="coerce")
        if "floors_total" in work.columns
        else pd.Series(np.nan, index=work.index)
    )
    if "floor_relative" not in work.columns:
        valid_fl = floor_num.notna() & floors_total_num.notna() & (floors_total_num > 0)
        work["floor_relative"] = np.nan
        work.loc[valid_fl, "floor_relative"] = np.round(
            (floor_num[valid_fl] / floors_total_num[valid_fl]).clip(0.0, 1.0), 4
        )
    if "is_first_floor" not in work.columns:
        work["is_first_floor"] = (floor_num == 1).fillna(False).astype(int)
    else:
        work["is_first_floor"] = _coerce_bool_to_int(work["is_first_floor"])
    if "is_last_floor" not in work.columns:
        work["is_last_floor"] = (
            floor_num.notna() & floors_total_num.notna() & (floors_total_num > 0) & (floor_num == floors_total_num)
        ).astype(int)
    else:
        work["is_last_floor"] = _coerce_bool_to_int(work["is_last_floor"])

    # Elevators
    pass_cnt = (
        pd.to_numeric(work["elevator_passenger_count"], errors="coerce").fillna(0)
        if "elevator_passenger_count" in work.columns
        else pd.Series(0, index=work.index)
    )
    cargo_cnt = (
        pd.to_numeric(work["elevator_cargo_count"], errors="coerce").fillna(0)
        if "elevator_cargo_count" in work.columns
        else pd.Series(0, index=work.index)
    )
    has_elev = _coerce_bool_to_int(work["has_elevator"]) if "has_elevator" in work.columns else pd.Series(0, index=work.index)
    if "has_passenger_elevator" not in work.columns:
        work["has_passenger_elevator"] = ((pass_cnt > 0) | (has_elev == 1)).astype(int)
    else:
        work["has_passenger_elevator"] = _coerce_bool_to_int(work["has_passenger_elevator"])
    if "has_freight_elevator" not in work.columns:
        work["has_freight_elevator"] = (cargo_cnt > 0).astype(int)
    else:
        work["has_freight_elevator"] = _coerce_bool_to_int(work["has_freight_elevator"])

    def _str_col(name: str) -> pd.Series:
        if name not in work.columns:
            return pd.Series("", index=work.index)
        return work[name].fillna("").astype(str).str.lower()

    # Bathroom
    bth = _str_col("bathroom_type")
    if "bathroom_separate" not in work.columns:
        work["bathroom_separate"] = bth.str.contains(r"раздельн|separate", regex=True).astype(int)
    if "bathroom_combined" not in work.columns:
        work["bathroom_combined"] = bth.str.contains(r"совмещ|combined", regex=True).astype(int)

    # Windows view (both windows_yard and trainer/ClickHouse windows_courtyard)
    win = _str_col("windows_view")
    if "windows_street" not in work.columns:
        work["windows_street"] = win.str.contains(r"улиц|street", regex=True).astype(int)
    if "windows_yard" not in work.columns:
        if "windows_courtyard" in work.columns:
            work["windows_yard"] = _coerce_bool_to_int(work["windows_courtyard"])
        else:
            work["windows_yard"] = win.str.contains(r"двор|yard|courtyard", regex=True).astype(int)
    if "windows_courtyard" not in work.columns:
        work["windows_courtyard"] = work["windows_yard"].astype(int)

    # Renovation (both PROJECT.md names and trainer/ClickHouse names)
    ren = _str_col("renovation")
    if "renovation_none" not in work.columns:
        work["renovation_none"] = ren.str.contains(
            r"без отделки|без ремонта|требует ремонта|под ремонт|чернов|предчист|white\s*box|none|needs_repair",
            regex=True,
        ).astype(int)
    if "renovation_needs_repair" not in work.columns:
        work["renovation_needs_repair"] = ren.str.contains(
            r"требует ремонта|под ремонт|без ремонта|без отделки|чернов|repair",
            regex=True,
        ).astype(int)
    if "renovation_cosmetic" not in work.columns:
        work["renovation_cosmetic"] = ren.str.contains(r"космет|обычн|чистов|cosmetic", regex=True).astype(int)
    if "renovation_euro" not in work.columns:
        work["renovation_euro"] = ren.str.contains(r"евро|euro", regex=True).astype(int)
    if "renovation_designer" not in work.columns:
        if "renovation_design" in work.columns:
            work["renovation_designer"] = _coerce_bool_to_int(work["renovation_design"])
        else:
            work["renovation_designer"] = ren.str.contains(r"дизайн|авторск|design", regex=True).astype(int)
    if "renovation_design" not in work.columns:
        work["renovation_design"] = work["renovation_designer"].astype(int)

    # Building type
    btype = _str_col("building_type")
    if "building_panel" not in work.columns:
        work["building_panel"] = btype.str.contains(r"панел|panel", regex=True).astype(int)
    if "building_brick" not in work.columns:
        work["building_brick"] = btype.str.contains(r"кирпич|brick", regex=True).astype(int)
    if "building_monolith" not in work.columns:
        work["building_monolith"] = btype.str.contains(r"монолит|monolith", regex=True).astype(int)
    if "building_block" not in work.columns:
        work["building_block"] = btype.str.contains(r"блоч|block", regex=True).astype(int)
    if "building_monolith_brick" not in work.columns:
        work["building_monolith_brick"] = (
            btype.str.contains(r"монолит|monolith", regex=True) & btype.str.contains(r"кирпич|brick", regex=True)
        ).astype(int)

    # Yard & Parking
    yard = _str_col("yard_type")
    if "yard_closed" not in work.columns:
        work["yard_closed"] = (
            yard.str.contains(r"закрыт|closed", regex=True) & ~yard.str.contains(r"нет|no", regex=True)
        ).astype(int)

    park = _str_col("parking_type")
    if "parking_underground" not in work.columns:
        work["parking_underground"] = park.str.contains(r"подзем|underground", regex=True).astype(int)

    # Deal & Sale method
    deal = _str_col("deal_type")
    sale = _str_col("sale_method")
    if "deal_direct" not in work.columns:
        work["deal_direct"] = (
            (
                deal.str.contains(r"прям|свобод|direct", regex=True)
                | sale.str.contains(r"свобод|прям|первичн|договор купли|direct|free", regex=True)
            )
            & ~deal.str.contains(r"альтернатив", regex=True)
        ).astype(int)
    if "sale_free" not in work.columns:
        work["sale_free"] = (
            sale.str.contains(r"свобод|free", regex=True) | deal.str.contains(r"свобод|free", regex=True)
        ).astype(int)

    return work


def enrich_dataset(
    input_path: str,
    city: str = "moscow",
    output_dir: str = "data/processed",
    force_osm_refresh: bool = False,
) -> pd.DataFrame:
    """
    Enriches tabular or JSONL apartment dataset with unified lifecycle/derived features,
    H3 indices, OSM spatial infrastructure metrics, domain NLP rule flags, and H3 liquidity analytics.
    """
    city_key = city.lower()
    city_out_dir = os.path.join(output_dir, city_key)
    os.makedirs(city_out_dir, exist_ok=True)

    resolved_path = resolve_default_input_path(city_key, input_path)
    logger.info("Loading input apartment dataset for '%s': %s", city_key, resolved_path)
    if not os.path.exists(resolved_path):
        raise FileNotFoundError(f"Input file not found: {resolved_path}")

    if resolved_path.endswith(".jsonl"):
        df = _load_jsonl_defensively(resolved_path)
    else:
        df = pd.read_csv(resolved_path, low_memory=False)

    logger.info("Loaded %d raw records from %s", len(df), resolved_path)

    # Normalize lifecycle & English schema columns before deduplication
    df = _normalize_and_backfill_lifecycle(df, city_key)
    df = _deduplicate_listings(df)
    df = _compute_derived_and_onehot_features(df)

    # Determine lat/lon column names (after normalization, latitude/longitude are preferred)
    lat_col = "latitude" if "latitude" in df.columns else ("lat" if "lat" in df.columns else "Широта")
    lon_col = "longitude" if "longitude" in df.columns else ("lon" if "lon" in df.columns else "Долгота")
    if lat_col not in df.columns or lon_col not in df.columns:
        raise ValueError(f"Could not find latitude/longitude columns in dataset. Found: {list(df.columns)}")

    df[lat_col] = pd.to_numeric(df[lat_col], errors="coerce")
    df[lon_col] = pd.to_numeric(df[lon_col], errors="coerce")

    # Compute distance to city center if missing
    if "dist_center_km" not in df.columns:
        df["dist_center_km"] = np.nan
    else:
        df["dist_center_km"] = pd.to_numeric(df["dist_center_km"], errors="coerce")

    missing_center = df["dist_center_km"].isna() & df[lat_col].notna() & df[lon_col].notna()
    if missing_center.any():
        c_lat, c_lon = CITY_CENTERS.get(city_key, CITY_CENTERS["moscow"])
        df.loc[missing_center, "dist_center_km"] = _haversine_vec_km(
            df.loc[missing_center, lat_col].values,
            df.loc[missing_center, lon_col].values,
            c_lat,
            c_lon,
        )

    # 1. Fetch / load OSM POI data
    logger.info("Fetching / loading OSM POI layers for %s...", city_key)
    collector = OSMCollector(cache_dir="data/geo_osm")
    poi_data = collector.fetch_all_for_city(city_key, force_refresh=force_osm_refresh)

    # 2. Initialize Spatial Engine
    logger.info("Initializing Spatial Metrics Engine with KD-Trees...")
    engine = SpatialMetricsEngine(poi_data)

    # 3. Assign Uber H3 Hexagonal Grid (Res 7, 8, and 9)
    logger.info("Assigning H3 indices (res 7, 8, and 9)...")
    df_enriched = engine.assign_h3_indices(df, lat_col=lat_col, lon_col=lon_col, resolutions=(7, 8, 9))

    # 4. Compute POI distances and catchment counts
    logger.info("Computing nearest POI distances and 1km catchment counts...")
    df_enriched = engine.compute_poi_distances_and_counts(
        df_enriched, lat_col=lat_col, lon_col=lon_col, radius_m=1000.0
    )

    # Add PROJECT.md singular/clinic spatial aliases alongside plural SpatialMetricsEngine names
    alias_pairs = [
        ("dist_schools_m", "dist_school_m"),
        ("dist_parks_m", "dist_park_m"),
        ("dist_malls_m", "dist_mall_m"),
        ("dist_healthcare_m", "dist_clinic_m"),
        ("count_healthcare_1000m", "count_clinics_1000m"),
    ]
    for src_col, alias_col in alias_pairs:
        if src_col in df_enriched.columns and alias_col not in df_enriched.columns:
            df_enriched[alias_col] = df_enriched[src_col]

    # 5. Compute Integral Urban Quality Index Q(h)
    logger.info("Computing Integral Urban Quality Index Q(h)...")
    df_enriched = engine.compute_urban_quality_index(df_enriched)

    # 6. Extract domain NLP rule features using unified city-aware text series
    logger.info("Extracting 17 domain NLP regex features from listing texts...")
    texts = build_unified_text_series(df_enriched, city=city_key)
    nlp_rules_df = NLPExtractor.extract_regex_features(texts)
    for col in nlp_rules_df.columns:
        df_enriched[col] = nlp_rules_df[col].values

    # 7. Save enriched listings
    enriched_file = os.path.join(city_out_dir, "enriched_listings.csv")
    df_enriched.to_csv(enriched_file, index=False)
    closed_cnt = int((df_enriched["is_closed"] == 1).sum()) if "is_closed" in df_enriched.columns else 0
    logger.info(
        "Saved enriched dataset (%d rows, %d cols, closed=%d) to %s",
        len(df_enriched),
        len(df_enriched.columns),
        closed_cnt,
        enriched_file,
    )

    # 8. Aggregate H3 hexagonal summaries (Res 7, 8, 9 with liquidity & slice_type='all')
    if "price_per_m2" in df_enriched.columns:
        for res in (7, 8, 9):
            h3_stats = engine.aggregate_h3_statistics(
                df_enriched,
                h3_col=f"h3_res{res}",
                price_col="price_per_m2",
                resolution=res,
                slice_type="all",
            )
            h3_path = os.path.join(city_out_dir, f"h3_res{res}_analytics.csv")
            h3_stats.to_csv(h3_path, index=False)
            logger.info("Saved H3 res %d analytics (%d hexagons) to %s", res, len(h3_stats), h3_path)

    return df_enriched


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Enrich real estate data with H3, OSM, and NLP metrics")
    parser.add_argument(
        "--input",
        type=str,
        default="auto",
        help="Path to input CSV/JSONL dataset (default: auto-resolve raw data by city)",
    )
    parser.add_argument("--city", type=str, default="moscow", help="City name (moscow, spb, saratov, or all)")
    parser.add_argument("--output", type=str, default="data/processed", help="Output directory")
    parser.add_argument(
        "--refresh-osm", action="store_true", help="Force refresh OSM POI data from Overpass API"
    )

    args = parser.parse_args()
    target_cities = ["moscow", "spb", "saratov"] if args.city.lower() == "all" else [args.city.lower()]
    for target_city in target_cities:
        enrich_dataset(
            input_path=args.input,
            city=target_city,
            output_dir=args.output,
            force_osm_refresh=args.refresh_osm,
        )
