#!/usr/bin/env python3
"""
Скрипт загрузки и валидации данных в аналитическое хранилище ClickHouse.
Выполняет ETL: чтение обогащенных CSV (английская схема M2 и legacy-русская схема),
конвертация геометрий H3 в GeoJSON, загрузка срезов all/active/closed в h3_hex_analytics,
а также ведение истории изменений цен и статусов в price_history без удаления закрытых лотов.
"""

from __future__ import annotations

import argparse
import ast
import csv
import json
import logging
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import pandas as pd

try:
    csv.field_size_limit(min(sys.maxsize, 10_000_000))
except OverflowError:
    csv.field_size_limit(10_000_000)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from pipeline.feature_engineering.spatial_metrics import SpatialMetricsEngine

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("ClickHouseLoader")

CITY_ALIASES: Dict[str, str] = {
    "москва": "moscow",
    "moscow": "moscow",
    "санкт-петербург": "spb",
    "спб": "spb",
    "spb": "spb",
    "саратов": "saratov",
    "saratov": "saratov",
}

# Маппинг legacy-русских колонок на целевые поля ClickHouse
RUS_TO_CH_ENRICHED: Dict[str, str] = {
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
    "санузел_другое": "bathroom_other",
    "санузел_не указано": "bathroom_not_stated",
    "санузел_раздельный": "bathroom_separate",
    "санузел_совмещенный": "bathroom_combined",
    "санузел_совмещенный, раздельный": "bathroom_combined_separate",
    "окна_во двор": "windows_courtyard",
    "окна_другое": "windows_other",
    "окна_на улицу": "windows_street",
    "окна_не указано": "windows_not_stated",
    "ремонт_дизайнерский": "renovation_design",
    "ремонт_другое": "renovation_other",
    "ремонт_евро": "renovation_euro",
    "ремонт_косметический": "renovation_cosmetic",
    "ремонт_требует ремонта": "renovation_needs_repair",
    "Мебель_есть": "has_furniture",
    "Техника_есть": "has_appliances",
    "тип_дома_блочный": "building_block",
    "тип_дома_другое": "building_other",
    "тип_дома_кирпичный": "building_brick",
    "тип_дома_монолитно-кирпичный": "building_monolith_brick",
    "тип_дома_монолитный": "building_monolith",
    "тип_дома_панельный": "building_panel",
    "Пассажирский лифт_есть": "has_passenger_elevator",
    "Грузовой лифт_есть": "has_freight_elevator",
    "Двор_закрытый": "yard_closed",
    "Двор_дет_площадка": "yard_playground",
    "Двор_спорт_площадка": "yard_sportsground",
    "парковка_другое": "parking_other",
    "парковка_за шлагбаумом во дворе": "parking_barrier",
    "парковка_нет_парковки": "parking_none",
    "парковка_открытая во дворе": "parking_open",
    "парковка_подземная": "parking_underground",
    "вид_сделки_возможна ипотека": "deal_mortgage",
    "вид_сделки_другое": "deal_other",
    "вид_сделки_продажа апартаментов в москве": "deal_apartments",
    "вид_сделки_прямая продажа": "deal_direct",
    "способ_продажи_другое": "sale_other",
    "способ_продажи_не указано": "sale_not_stated",
    "способ_продажи_свободная": "sale_free",
    "Этаж_относительный": "floor_relative",
    "Первый_этаж": "is_first_floor",
    "Последний_этаж": "is_last_floor",
    "dist_school_m": "dist_schools_m",
    "dist_park_m": "dist_parks_m",
    "dist_mall_m": "dist_malls_m",
    "dist_clinic_m": "dist_healthcare_m",
    "count_clinics_1000m": "count_healthcare_1000m",
    "distance_to_center_km": "dist_center_km",
    "renovation_designer": "renovation_design",
    "windows_yard": "windows_courtyard",
}

# Полный список полей ClickHouse real_estate.enriched_listings
ENRICHED_STRING_FIELDS = {"offer_id", "source", "city", "address", "url", "h3_res7", "h3_res8", "h3_res9"}
ENRICHED_INT_FIELDS = {
    "rooms",
    "is_studio",
    "is_apartments",
    "is_penthouse",
    "is_share",
    "is_closed",
    "is_newbuilding",
    "floor",
    "floors_total",
    "building_year",
    "delivery_year",
    "building_age",
    "bathroom_other",
    "bathroom_not_stated",
    "bathroom_separate",
    "bathroom_combined",
    "bathroom_combined_separate",
    "windows_courtyard",
    "windows_other",
    "windows_street",
    "windows_not_stated",
    "renovation_design",
    "renovation_other",
    "renovation_euro",
    "renovation_cosmetic",
    "renovation_needs_repair",
    "has_furniture",
    "has_appliances",
    "building_block",
    "building_other",
    "building_brick",
    "building_monolith_brick",
    "building_monolith",
    "building_panel",
    "has_passenger_elevator",
    "has_freight_elevator",
    "yard_closed",
    "yard_playground",
    "yard_sportsground",
    "parking_other",
    "parking_barrier",
    "parking_none",
    "parking_open",
    "parking_underground",
    "deal_mortgage",
    "deal_other",
    "deal_apartments",
    "deal_direct",
    "sale_other",
    "sale_not_stated",
    "sale_free",
    "is_first_floor",
    "is_last_floor",
    "count_metro_1000m",
    "count_schools_1000m",
    "count_parks_1000m",
    "count_malls_1000m",
    "count_healthcare_1000m",
    "days_on_market",
}
ENRICHED_FLOAT_FIELDS = {
    "price",
    "area_total",
    "area_living",
    "area_kitchen",
    "ceiling_height",
    "latitude",
    "longitude",
    "dist_center_km",
    "price_per_m2",
    "floor_relative",
    "dist_metro_m",
    "dist_schools_m",
    "dist_parks_m",
    "dist_malls_m",
    "dist_healthcare_m",
    "urban_quality_index",
}
ENRICHED_NULLABLE_FLOAT_FIELDS = {"price_old", "price_change_pct"}
ENRICHED_DATETIME_FIELDS = {"first_seen_at", "last_checked_at", "closed_at", "parsed_at"}


def normalize_city_key(city: str) -> str:
    """Приводит имя города (русское или английское) к каноническому ключу (moscow/spb/saratov)."""
    key = (city or "moscow").strip().lower()
    return CITY_ALIASES.get(key, key)


def _safe_int(val: Any, default: int = 0) -> int:
    if val is None or val == "":
        return default
    if isinstance(val, bool):
        return int(val)
    s = str(val).strip()
    if not s or s.lower() in ("nan", "none", "null", "na"):
        return default
    if s.lower() in ("true", "yes", "да"):
        return 1
    if s.lower() in ("false", "no", "нет"):
        return 0
    try:
        return int(float(s))
    except (ValueError, TypeError):
        return default


def _safe_float(val: Any, default: Optional[float] = 0.0) -> Optional[float]:
    if val is None or val == "":
        return default
    s = str(val).strip().replace("\xa0", "").replace(" ", "").replace(",", ".")
    if not s or s.lower() in ("nan", "none", "null", "na"):
        return default
    try:
        f = float(s)
        if f != f:  # NaN check
            return default
        return f
    except (ValueError, TypeError):
        return default


def _format_ch_datetime(val: Any, allow_none: bool = False, fallback: Optional[str] = None) -> Optional[str]:
    """Форматирует ISO/строку даты в совместимый с ClickHouse DateTime64(3, 'UTC') формат."""
    if val is None or str(val).strip() in ("", "nan", "None", "null", "NaT"):
        if allow_none:
            return None
        if fallback:
            return fallback
        return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]

    raw = str(val).strip()
    try:
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
        return dt.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    except Exception:
        if allow_none:
            return None
        return fallback or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def parse_boundary_to_geojson(boundary_val: Any) -> str:
    """
    Преобразует строку кортежей H3 boundary '((lat, lon), ...)' или список пар
    в валидный JSON-массив координат GeoJSON формата [[lon, lat], ...].
    """
    if boundary_val is None:
        return "[]"

    parsed: Any = boundary_val
    if isinstance(boundary_val, str):
        raw = boundary_val.strip()
        if not raw or raw in ("[]", "nan", "None"):
            return "[]"
        try:
            parsed = json.loads(raw)
        except Exception:
            try:
                parsed = ast.literal_eval(raw)
            except Exception:
                return "[]"

    if not isinstance(parsed, (list, tuple)) or not parsed:
        return "[]"

    # Если уже GeoJSON Multi/Ring вида [[[lon, lat], ...]]
    if (
        isinstance(parsed[0], (list, tuple))
        and parsed[0]
        and isinstance(parsed[0][0], (list, tuple))
    ):
        parsed = parsed[0]

    coords: List[List[float]] = []
    for pt in parsed:
        if not isinstance(pt, (list, tuple)) or len(pt) < 2:
            continue
        a = _safe_float(pt[0], default=None)
        b = _safe_float(pt[1], default=None)
        if a is None or b is None:
            continue
        # Для России широта ~[40, 75], долгота может пересекаться (46 в Саратове vs 51 шир),
        # поэтому для исходного h3.cell_to_boundary (lat, lon) всегда меняем (lat, lon) -> [lon, lat],
        # если исходные данные были строкой кортежей Python, либо если явно lat > 52 и lon < 45.
        if isinstance(boundary_val, str) and "(" in boundary_val:
            coords.append([round(b, 6), round(a, 6)])
        elif isinstance(pt, tuple):
            coords.append([round(b, 6), round(a, 6)])
        else:
            coords.append([round(a, 6), round(b, 6)])

    if coords and coords[0] != coords[-1]:
        coords.append(list(coords[0]))
    return json.dumps(coords, ensure_ascii=False)


def execute_ch_query(host: str, port: int, sql: str, database: Optional[str] = None) -> str:
    """Выполняет произвольный SQL-запрос к ClickHouse через HTTP REST API."""
    params: Dict[str, str] = {"date_time_input_format": "best_effort"}
    if database:
        params["database"] = database
    query_str = urllib.parse.urlencode(params)
    url = f"http://{host}:{port}/?{query_str}"

    req = urllib.request.Request(url, data=sql.encode("utf-8"), method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8").strip()


def check_connection(host: str, port: int) -> bool:
    """Проверяет доступность сервера ClickHouse по HTTP ping."""
    try:
        url = f"http://{host}:{port}/ping"
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=3) as resp:
            return resp.read().decode("utf-8").strip() == "Ok."
    except Exception as exc:
        logger.debug("ClickHouse ping failed: %s", exc)
        return False


def _escape_ch_str(val: Any) -> str:
    return str(val if val is not None else "").replace("\\", "\\\\").replace("'", "\\'")


def _fetch_existing_listing_states(
    host: str,
    port: int,
    database: str,
    city: str,
) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """
    Загружает текущие сохранённые состояния (price, is_closed, first_seen_at)
    из ClickHouse для отслеживания изменений цены без потери истории.
    """
    sql = (
        "SELECT source, offer_id, price, price_old, price_change_pct, is_closed, first_seen_at "
        f"FROM {database}.enriched_listings FINAL "
        f"WHERE city = '{_escape_ch_str(city)}' FORMAT JSONEachRow"
    )
    existing: Dict[Tuple[str, str], Dict[str, Any]] = {}
    try:
        raw = execute_ch_query(host, port, sql, database=database)
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            key = (str(rec.get("source") or "yandex"), str(rec.get("offer_id") or ""))
            existing[key] = rec
    except Exception as exc:
        logger.debug("Не удалось прочитать существующие состояния для %s (возможно, таблица пуста): %s", city, exc)
    return existing


def normalize_enriched_row(row: Dict[str, Any], default_city: str = "moscow") -> Dict[str, Any]:
    """
    Преобразует строку из enriched_listings.csv (единая английская схема M2 ИЛИ legacy-русская схема)
    в словарь, полностью совместимый с ClickHouse таблицей real_estate.enriched_listings.
    """
    canonical: Dict[str, Any] = {}
    for k, v in row.items():
        if k in RUS_TO_CH_ENRICHED:
            eng_k = RUS_TO_CH_ENRICHED[k]
            if eng_k not in canonical or canonical[eng_k] in (None, ""):
                canonical[eng_k] = v
        else:
            canonical[k] = v

    city_val = normalize_city_key(str(canonical.get("city") or default_city))
    source_val = str(canonical.get("source") or "yandex").strip().lower() or "yandex"
    offer_id_val = str(canonical.get("offer_id") or "").strip()

    now_ch = _format_ch_datetime(None)
    parsed_ch = _format_ch_datetime(canonical.get("parsed_at"), fallback=now_ch)
    first_seen_ch = _format_ch_datetime(canonical.get("first_seen_at"), fallback=parsed_ch)
    last_checked_ch = _format_ch_datetime(canonical.get("last_checked_at"), fallback=parsed_ch)
    is_closed_val = _safe_int(canonical.get("is_closed"), default=0)
    closed_ch = (
        _format_ch_datetime(canonical.get("closed_at"), allow_none=False, fallback=last_checked_ch)
        if is_closed_val == 1
        else None
    )

    item: Dict[str, Any] = {
        "offer_id": offer_id_val,
        "source": source_val,
        "city": city_val,
        "address": str(canonical.get("address") or ""),
        "url": str(canonical.get("url") or ""),
        "h3_res7": str(canonical.get("h3_res7") or "")[:15],
        "h3_res8": str(canonical.get("h3_res8") or "")[:15],
        "h3_res9": str(canonical.get("h3_res9") or "")[:15],
        "first_seen_at": first_seen_ch,
        "last_checked_at": last_checked_ch,
        "closed_at": closed_ch,
        "parsed_at": parsed_ch,
        "created_at": parsed_ch,
    }

    for col in ENRICHED_INT_FIELDS:
        if col == "is_closed":
            item[col] = is_closed_val
        elif col == "rooms":
            item[col] = _safe_int(canonical.get(col), default=1)
        else:
            item[col] = _safe_int(canonical.get(col), default=0)

    for col in ENRICHED_FLOAT_FIELDS:
        item[col] = float(_safe_float(canonical.get(col), default=0.0) or 0.0)

    for col in ENRICHED_NULLABLE_FLOAT_FIELDS:
        item[col] = _safe_float(canonical.get(col), default=None)

    if item["price_per_m2"] <= 0 and item["price"] > 0 and item["area_total"] > 0:
        item["price_per_m2"] = round(item["price"] / item["area_total"], 2)

    if item["price_change_pct"] is None and item["price_old"] and item["price_old"] > 0 and item["price"] > 0:
        item["price_change_pct"] = round(((item["price"] - item["price_old"]) / item["price_old"]) * 100.0, 2)

    return item


def _insert_batch(host: str, port: int, database: str, table: str, rows: List[Dict[str, Any]]) -> None:
    """Вставляет пачку JSON строк в формате JSONEachRow."""
    if not rows:
        return
    body = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows)
    query_str = urllib.parse.urlencode(
        {
            "database": database,
            "date_time_input_format": "best_effort",
            "query": f"INSERT INTO {table} FORMAT JSONEachRow",
        }
    )
    url = f"http://{host}:{port}/?{query_str}"

    req = urllib.request.Request(
        url,
        data=body.encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            resp.read()
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"ClickHouse HTTP {exc.code} при вставке в {database}.{table}: {err_body}") from exc


def load_enriched_listings(
    csv_path: Path,
    host: str,
    port: int,
    database: str,
    city: str = "moscow",
    batch_size: int = 2500,
    dry_run: bool = False,
    record_price_history: bool = True,
) -> Tuple[int, int]:
    """
    Загружает обогащенный датасет в таблицу real_estate.enriched_listings
    и обновляет real_estate.price_history при появлении новых лотов, смене цены или закрытии.
    Никогда не удаляет закрытые (is_closed=1) объявления.
    Возвращает (кол-во обработанных листингов, кол-во записей price_history).
    """
    if not csv_path.exists():
        logger.error("Файл не найден: %s", csv_path)
        return 0, 0

    city_key = normalize_city_key(city)
    logger.info("Обработка листингов из %s (город: %s)", csv_path, city_key)

    existing_states: Dict[Tuple[str, str], Dict[str, Any]] = {}
    if not dry_run:
        existing_states = _fetch_existing_listing_states(host, port, database, city_key)

    rows_to_insert: List[Dict[str, Any]] = []
    history_to_insert: List[Dict[str, Any]] = []
    total_processed = 0
    total_history = 0

    with open(csv_path, mode="r", encoding="utf-8", errors="replace", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            item = normalize_enriched_row(row, default_city=city_key)
            if not item["offer_id"]:
                continue

            key = (item["source"], item["offer_id"])
            prev = existing_states.get(key)

            if prev is not None:
                prev_price = _safe_float(prev.get("price"), default=None)
                prev_closed = _safe_int(prev.get("is_closed"), default=0)
                if prev.get("first_seen_at"):
                    prev_fs = _format_ch_datetime(prev["first_seen_at"], allow_none=True)
                    if prev_fs and (not item["first_seen_at"] or prev_fs < item["first_seen_at"]):
                        item["first_seen_at"] = prev_fs

                if (
                    item["is_closed"] == 0
                    and prev_price is not None
                    and prev_price > 0
                    and item["price"] > 0
                    and abs(item["price"] - prev_price) >= 1.0
                ):
                    item["price_old"] = prev_price
                    item["price_change_pct"] = round(((item["price"] - prev_price) / prev_price) * 100.0, 2)
                    if record_price_history:
                        history_to_insert.append(
                            {
                                "offer_id": item["offer_id"],
                                "city": item["city"],
                                "source": item["source"],
                                "price": item["price"],
                                "is_closed": 0,
                                "checked_at": item["last_checked_at"],
                            }
                        )
                else:
                    if item["price_old"] is None:
                        prev_price_old = _safe_float(prev.get("price_old"), default=None)
                        if prev_price_old is not None and prev_price_old > 0:
                            item["price_old"] = prev_price_old
                            if item["price_change_pct"] is None:
                                prev_pct = _safe_float(prev.get("price_change_pct"), default=None)
                                if prev_pct is not None:
                                    item["price_change_pct"] = prev_pct
                                elif item["price"] > 0:
                                    item["price_change_pct"] = round(
                                        ((item["price"] - prev_price_old) / prev_price_old) * 100.0, 2
                                    )
                    if item["is_closed"] == 1 and prev_closed == 0 and record_price_history and item["price"] > 0:
                        history_to_insert.append(
                            {
                                "offer_id": item["offer_id"],
                                "city": item["city"],
                                "source": item["source"],
                                "price": item["price"],
                                "is_closed": 1,
                                "checked_at": item["last_checked_at"],
                            }
                        )
            elif record_price_history and item["price"] > 0:
                history_to_insert.append(
                    {
                        "offer_id": item["offer_id"],
                        "city": item["city"],
                        "source": item["source"],
                        "price": item["price"],
                        "is_closed": item["is_closed"],
                        "checked_at": item["last_checked_at"],
                    }
                )

            rows_to_insert.append(item)
            total_processed += 1

            if len(rows_to_insert) >= batch_size:
                if not dry_run:
                    _insert_batch(host, port, database, "enriched_listings", rows_to_insert)
                    if history_to_insert:
                        _insert_batch(host, port, database, "price_history", history_to_insert)
                total_history += len(history_to_insert)
                rows_to_insert.clear()
                history_to_insert.clear()
                logger.info("Обработано строк: %d", total_processed)

    if rows_to_insert:
        if not dry_run:
            _insert_batch(host, port, database, "enriched_listings", rows_to_insert)
            if history_to_insert:
                _insert_batch(host, port, database, "price_history", history_to_insert)
        total_history += len(history_to_insert)

    logger.info(
        "Загружено/валидировано листингов (%s): %d строк, %d снимков price_history (dry_run=%s)",
        city_key,
        total_processed,
        total_history,
        dry_run,
    )
    return total_processed, total_history


def _h3_row_to_ch_dict(row: Dict[str, Any], resolution: int, city_key: str, default_slice: str = "all") -> Optional[Dict[str, Any]]:
    col_h3 = f"h3_res{resolution}"
    h3_val = str(row.get(col_h3) or row.get("h3_index") or "").strip()
    if not h3_val:
        return None

    listings_count = _safe_int(row.get("listings_count") or row.get("ID_count"), default=0)
    active_count = _safe_int(row.get("active_count"), default=listings_count)
    closed_count = _safe_int(row.get("closed_count"), default=0)
    closed_share = _safe_float(row.get("closed_share_pct") if row.get("closed_share_pct") not in (None, "") else row.get("liquidity_pct"), default=0.0) or 0.0

    med_p = _safe_float(row.get("price_per_m2_median") if row.get("price_per_m2_median") not in (None, "") else row.get("Цена за м²_median"), default=0.0) or 0.0
    mean_p = _safe_float(row.get("price_per_m2_mean") if row.get("price_per_m2_mean") not in (None, "") else row.get("Цена за м²_mean"), default=0.0) or 0.0
    std_p = _safe_float(row.get("price_per_m2_std") if row.get("price_per_m2_std") not in (None, "") else row.get("Цена за м²_std"), default=0.0) or 0.0

    boundary_src = row.get("boundary_geojson") if row.get("boundary_geojson") not in (None, "") else row.get("boundary")
    slice_val = str(row.get("slice_type") or default_slice).strip().lower() or "all"

    return {
        "h3_index": h3_val[:15],
        "resolution": int(resolution),
        "slice_type": slice_val,
        "city": city_key,
        "listings_count": listings_count,
        "active_count": active_count,
        "closed_count": closed_count,
        "closed_share_pct": round(float(closed_share), 2),
        "avg_days_on_market": round(float(_safe_float(row.get("avg_days_on_market"), default=0.0) or 0.0), 1),
        "median_days_on_market": round(float(_safe_float(row.get("median_days_on_market"), default=0.0) or 0.0), 1),
        "price_per_m2_median": float(med_p),
        "price_per_m2_mean": float(mean_p),
        "price_per_m2_std": float(std_p),
        "urban_quality_index_mean": float(_safe_float(row.get("urban_quality_index_mean"), default=0.0) or 0.0),
        "centroid_lat": float(_safe_float(row.get("centroid_lat"), default=0.0) or 0.0),
        "centroid_lon": float(_safe_float(row.get("centroid_lon"), default=0.0) or 0.0),
        "boundary_geojson": parse_boundary_to_geojson(boundary_src),
        "updated_at": _format_ch_datetime(None),
    }


def load_h3_analytics(
    csv_path: Path,
    resolution: int,
    host: str,
    port: int,
    database: str,
    city: str = "moscow",
    slice_type: str = "all",
    dry_run: bool = False,
) -> int:
    """Загружает агрегированную H3-аналитику из CSV в таблицу real_estate.h3_hex_analytics."""
    if not csv_path.exists():
        logger.warning("H3 аналитический файл не найден: %s (пропуск)", csv_path)
        return 0

    city_key = normalize_city_key(city)
    rows: List[Dict[str, Any]] = []

    with open(csv_path, mode="r", encoding="utf-8", errors="replace", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            item = _h3_row_to_ch_dict(row, resolution=resolution, city_key=city_key, default_slice=slice_type)
            if item is not None:
                rows.append(item)

    if not dry_run and rows:
        for i in range(0, len(rows), 2500):
            _insert_batch(host, port, database, "h3_hex_analytics", rows[i : i + 2500])

    logger.info("Загружено H3 res%d [%s] агрегатов: %d полигонов (dry_run=%s)", resolution, slice_type, len(rows), dry_run)
    return len(rows)


def load_h3_slices_from_listings(
    enriched_csv_path: Path,
    host: str,
    port: int,
    database: str,
    city: str = "moscow",
    resolutions: Sequence[int] = (7, 8, 9),
    slices: Sequence[str] = ("all", "active", "closed"),
    dry_run: bool = False,
) -> int:
    """
    Рассчитывает и загружает срезы all / active / closed для заданных H3-разрешений
    напрямую из обогащенного датасета через SpatialMetricsEngine.aggregate_h3_statistics.
    """
    if not enriched_csv_path.exists():
        return 0

    city_key = normalize_city_key(city)
    df = pd.read_csv(enriched_csv_path, low_memory=False)
    engine = SpatialMetricsEngine(poi_data={})
    total_hexes = 0

    for res in resolutions:
        for sl in slices:
            agg_df = engine.aggregate_h3_statistics(df, resolution=res, slice_type=sl)
            if agg_df.empty:
                continue
            rows: List[Dict[str, Any]] = []
            for rec in agg_df.to_dict(orient="records"):
                item = _h3_row_to_ch_dict(rec, resolution=res, city_key=city_key, default_slice=sl)
                if item is not None:
                    rows.append(item)
            if rows and not dry_run:
                for i in range(0, len(rows), 2500):
                    _insert_batch(host, port, database, "h3_hex_analytics", rows[i : i + 2500])
            total_hexes += len(rows)
            logger.info("Срез H3 res%d [%s] (%s): %d полигонов (dry_run=%s)", res, sl, city_key, len(rows), dry_run)

    return total_hexes


def load_price_history_jsonl(
    jsonl_paths: Iterable[Path],
    host: str,
    port: int,
    database: str,
    city: str = "moscow",
    dry_run: bool = False,
) -> int:
    """Загружает события истории цен из price_history.jsonl в таблицу real_estate.price_history."""
    city_key = normalize_city_key(city)
    rows: List[Dict[str, Any]] = []
    seen: set[Tuple[str, str, str, str]] = set()

    for path in jsonl_paths:
        if not path.exists() or path.stat().st_size == 0:
            continue
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                raw = line.strip()
                if not raw:
                    continue
                try:
                    rec = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                oid = str(rec.get("offer_id") or "").strip()
                price_val = _safe_float(rec.get("price"), default=None)
                if not oid or price_val is None or price_val <= 0:
                    continue
                src = str(rec.get("source") or "yandex").strip().lower() or "yandex"
                c_val = normalize_city_key(str(rec.get("city") or city_key))
                ts = _format_ch_datetime(rec.get("checked_at"))
                sig = (c_val, src, oid, str(ts))
                if sig in seen:
                    continue
                seen.add(sig)
                rows.append(
                    {
                        "offer_id": oid,
                        "city": c_val,
                        "source": src,
                        "price": float(price_val),
                        "is_closed": _safe_int(rec.get("is_closed"), default=0),
                        "checked_at": ts,
                    }
                )

    if rows and not dry_run:
        for i in range(0, len(rows), 2500):
            _insert_batch(host, port, database, "price_history", rows[i : i + 2500])

    logger.info("Загружено событий из price_history.jsonl (%s): %d (dry_run=%s)", city_key, len(rows), dry_run)
    return len(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description="Загрузка данных в ClickHouse")
    parser.add_argument("--host", default="127.0.0.1", help="Хост ClickHouse (по умолчанию 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8123, help="HTTP порт ClickHouse (по умолчанию 8123)")
    parser.add_argument("--database", default="real_estate", help="Имя базы данных")
    parser.add_argument("--city", default="all", help="Целевой город: moscow, spb, saratov или all")
    parser.add_argument("--dry-run", action="store_true", help="Только валидация схемы без отправки в ClickHouse")
    args = parser.parse_args()

    target_cities = ["moscow", "spb", "saratov"] if args.city.lower() == "all" else [normalize_city_key(args.city)]

    logger.info("Инициализация ClickHouse ETL Loader...")
    is_live = check_connection(args.host, args.port)

    if not is_live and not args.dry_run:
        logger.error(
            "ClickHouse сервер недоступен на %s:%d. Передайте --dry-run для офлайн-валидации "
            "или запустите ClickHouse ('docker compose up -d clickhouse').",
            args.host,
            args.port,
        )
        sys.exit(1)

    total_listings = 0
    total_history = 0
    total_h3 = 0

    for c_key in target_cities:
        c_dir = PROJECT_ROOT / "data" / "processed" / c_key
        raw_dir = PROJECT_ROOT / "data" / "raw" / c_key
        listings_csv = c_dir / "enriched_listings.csv"

        if listings_csv.exists():
            n_list, n_hist = load_enriched_listings(
                csv_path=listings_csv,
                host=args.host,
                port=args.port,
                database=args.database,
                city=c_key,
                dry_run=args.dry_run,
            )
            total_listings += n_list
            total_history += n_hist
            total_h3 += load_h3_slices_from_listings(
                enriched_csv_path=listings_csv,
                host=args.host,
                port=args.port,
                database=args.database,
                city=c_key,
                resolutions=(7, 8, 9),
                slices=("all", "active", "closed"),
                dry_run=args.dry_run,
            )
        else:
            for res in (7, 8, 9):
                h3_csv = c_dir / f"h3_res{res}_analytics.csv"
                if h3_csv.exists():
                    total_h3 += load_h3_analytics(
                        csv_path=h3_csv,
                        resolution=res,
                        host=args.host,
                        port=args.port,
                        database=args.database,
                        city=c_key,
                        slice_type="all",
                        dry_run=args.dry_run,
                    )

        total_history += load_price_history_jsonl(
            jsonl_paths=[raw_dir / "price_history.jsonl", c_dir / "price_history.jsonl"],
            host=args.host,
            port=args.port,
            database=args.database,
            city=c_key,
            dry_run=args.dry_run,
        )

    print("\n" + "=" * 60)
    print("ИТОГИ ВАЛИДАЦИИ И ЗАГРУЗКИ В CLICKHOUSE")
    print("=" * 60)
    print(f"Статус подключения к ClickHouse: {'Доступен' if is_live else 'Офлайн (режим --dry-run)'}")
    print(f"Таблица real_estate.enriched_listings: {total_listings:,} строк")
    print(f"Таблица real_estate.price_history: {total_history:,} событий")
    print(f"Таблица real_estate.h3_hex_analytics (res 7/8/9, срезы all/active/closed): {total_h3:,} полигонов")
    print("=" * 60)


if __name__ == "__main__":
    main()
