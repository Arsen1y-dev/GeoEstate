"""
Модуль сквозного трекинга актуальности объявлений (Lifecycle & Price History):
1. reconcile_links_actuality: сверка активных offer_id со свежей выдачей ссылок без удаления лотов.
2. run_priority_actuality_batch: приоритетная батч-перепроверка кандидатов Инвест-радара и
   давно не проверявшихся карточек с фиксацией изменений цены (price_old, price_change_pct,
   price_history) и переводом снятых объявлений в is_closed=True без их удаления.
3. check_single_offer_actuality: точечная живая проверка одного URL для FastAPI POST /api/v1/check-actuality.
"""

from __future__ import annotations

import argparse
import csv
import fcntl
import json
import logging
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import urlsplit

import requests

from parser.config import CITIES_CONFIG
from parser.schema import (
    RealEstateOffer,
    compute_days_on_market,
    compute_price_change_pct,
    utc_now_iso,
)

try:
    csv.field_size_limit(min(sys.maxsize, 10_000_000))
except OverflowError:
    csv.field_size_limit(10_000_000)

logger = logging.getLogger("ActualityChecker")

RAW_DATA_ROOT = Path("data/raw")
PROCESSED_DATA_ROOT = Path("data/processed")
MODELS_DIR = Path("ml_service/models")

_DEFAULT_USER_AGENTS = [
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
]

_CAPTCHA_URL_MARKERS = (
    "showcaptcha",
    "smartcaptcha",
    "captcha",
    "xpvnsulc",
    "/blocked",
)

_CAPTCHA_HTML_MARKERS = (
    "showcaptcha",
    "smartcaptcha",
    "подтвердите, что запросы отправляли вы",
    "вы не робот",
    "доступ ограничен",
    "мы хотим убедиться",
    "проверка безопасности",
)

_YANDEX_CLOSED_MARKERS = (
    "объявление снято",
    "снято с публикации",
    "объявление удалено",
    "объявление устарело",
    "устарело или снято",
    "объявление закрыто",
    "объявление больше не актуально",
    "объявление не найдено",
    "страница не найдена",
    "к сожалению, это объявление",
)


def detect_source(url: str) -> str:
    low = (url or "").lower()
    if "avito.ru" in low:
        return "avito"
    if "cian.ru" in low:
        return "cian"
    return "yandex"


def extract_offer_key(url: str) -> str:
    """Возвращает уникальный ключ source:offer_id без тяжёлых зависимостей."""
    src = detect_source(url)
    m_id = (
        re.search(r"/offer/(\d+)", url)
        or re.search(r"/flat/(\d+)", url)
        or re.search(r"_(\d+)(?:\?|$)", url)
        or re.search(r"/(\d+)(?:\?|$)", url)
    )
    oid = m_id.group(1) if m_id else str(abs(hash(url)))
    return f"{src}:{oid}"


def _is_yandex_closed_http(current_url: str, title: str, html: str) -> Tuple[bool, str]:
    try:
        from parser.extractors.yandex import is_yandex_closed_page

        return is_yandex_closed_page(current_url, title, html)
    except ImportError:
        low_url = (current_url or "").lower()
        low_title = (title or "").lower()
        low_text = (html or "").lower()
        if low_url and "/offer/" not in low_url and "realty.yandex" in low_url:
            return True, "redirect_from_offer"
        if "404" in low_title or "страница не найдена" in low_title or "объявление не найдено" in low_title:
            return True, "not_found_404"
        for marker in _YANDEX_CLOSED_MARKERS:
            if marker in low_title or marker in low_text:
                return True, f"marker:{marker}"
        if low_title.strip() in ("снято", "устарело", "закрыто"):
            return True, f"title:{low_title.strip()}"
        return False, ""


def _is_avito_closed_http(title: str, html_head: str) -> bool:
    try:
        from parser.extractors.avito import is_avito_404_page

        return is_avito_404_page(title, html_head)
    except ImportError:
        combined = f"{title or ''} {html_head or ''}".lower()
        return any(
            m in combined
            for m in ("объявление не найдено", "объявление снято", "такой страницы нет", "404", "ничего не найдено")
        )


def _mark_offer_closed_safe(existing_offer: Dict[str, Any], checked_at: str) -> RealEstateOffer:
    try:
        from parser.extractors.yandex import mark_offer_closed

        return mark_offer_closed(existing_offer, checked_at=checked_at)
    except ImportError:
        base = dict(existing_offer)
        first_seen = base.get("first_seen_at") or base.get("parsed_at") or checked_at
        closed_at = base.get("closed_at") or checked_at
        base["first_seen_at"] = first_seen
        base["last_checked_at"] = checked_at
        base["closed_at"] = closed_at
        base["is_closed"] = True
        base["days_on_market"] = compute_days_on_market(
            first_seen_at=first_seen,
            last_checked_at=checked_at,
            closed_at=closed_at,
            is_closed=True,
        )
        if base.get("price") is not None and base.get("price_old") is not None and base.get("price_change_pct") is None:
            base["price_change_pct"] = compute_price_change_pct(base["price"], base["price_old"])
        return RealEstateOffer(**base)


def _merge_rechecked_offer_safe(
    existing: Dict[str, Any],
    fresh_offer: Optional[RealEstateOffer],
    checked_at: str,
) -> Tuple[RealEstateOffer, bool]:
    try:
        from parser.details_collector import merge_rechecked_offer

        return merge_rechecked_offer(existing, fresh_offer=fresh_offer, is_removed_or_404=False, checked_at=checked_at)
    except ImportError:
        if fresh_offer is None or fresh_offer.is_closed:
            return _mark_offer_closed_safe(existing, checked_at=checked_at), False
        merged = dict(existing)
        fresh = fresh_offer.model_dump()
        first_seen = merged.get("first_seen_at") or merged.get("parsed_at") or checked_at
        merged["first_seen_at"] = first_seen
        merged["last_checked_at"] = checked_at
        merged["is_closed"] = False
        merged["closed_at"] = None
        old_p = _safe_float(merged.get("price"))
        new_p = _safe_float(fresh.get("price"))
        price_changed = False
        if old_p is not None and new_p is not None and old_p > 0 and abs(new_p - old_p) >= 1.0:
            merged["price_old"] = old_p
            merged["price"] = new_p
            merged["price_change_pct"] = compute_price_change_pct(new_p, old_p)
            price_changed = True
        elif old_p is None and new_p is not None:
            merged["price"] = new_p
        area_val = _safe_float(merged.get("area_total"))
        if merged.get("price") and area_val and area_val > 0:
            merged["price_per_m2"] = round(float(merged["price"]) / area_val, 2)
        merged["days_on_market"] = compute_days_on_market(first_seen, checked_at, closed_at=None, is_closed=False)
        return RealEstateOffer(**merged), price_changed



def _resolve_city_raw_dir(city: str, raw_dir: Optional[Path | str] = None) -> Path:
    if raw_dir is not None:
        return Path(raw_dir)
    return RAW_DATA_ROOT / city


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, path)


def _append_jsonl_line(path: Path, record: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def _safe_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if val is None:
        return False
    if isinstance(val, (int, float)):
        return bool(int(val)) if str(val).strip() not in ("", "nan", "NaN") else False
    return str(val).strip().lower() in ("1", "true", "yes", "да")


def _safe_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        try:
            f = float(val)
            return None if f != f else f  # NaN guard
        except Exception:
            return None
    s = str(val).strip().replace("\xa0", "").replace(" ", "").replace(",", ".")
    if not s or s.lower() in ("none", "nan", "null", "n/a", "nat"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _safe_int_opt(val: Any) -> Optional[int]:
    f = _safe_float(val)
    if f is None:
        return None
    return int(round(f))


def _safe_bool_opt(val: Any) -> Optional[bool]:
    if val is None:
        return None
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        s = str(val).strip().lower()
        if s in ("", "nan", "none", "null", "nat"):
            return None
        return int(val) != 0
    s = str(val).strip().lower()
    if not s or s in ("none", "nan", "null", "n/a", "nat"):
        return None
    if s in ("1", "true", "yes", "да"):
        return True
    if s in ("0", "false", "no", "нет"):
        return False
    return None


def _clean_opt_str(val: Any) -> Optional[str]:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s.lower() in ("none", "nan", "null", "n/a", "nat"):
        return None
    return s


_OPT_FLOAT_FIELDS = (
    "price",
    "price_old",
    "price_change_pct",
    "price_per_m2",
    "area_total",
    "area_living",
    "area_kitchen",
    "ceiling_height",
    "latitude",
    "longitude",
    "distance_to_center_km",
)

_OPT_INT_FIELDS = (
    "rooms",
    "floor",
    "floors_total",
    "building_year",
    "entrances_count",
    "flats_in_building",
    "elevator_passenger_count",
    "elevator_cargo_count",
    "metro_time_min",
    "photos_count",
    "views_count",
)

_OPT_BOOL_FIELDS = (
    "is_newbuilding",
    "has_mortgage",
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

_OPT_STR_FIELDS = (
    "publication_date",
    "first_seen_at",
    "last_checked_at",
    "closed_at",
    "deal_type",
    "sale_method",
    "room_areas",
    "room_type",
    "renovation",
    "bathroom_type",
    "balcony_type",
    "windows_view",
    "additional_features",
    "building_type",
    "building_series",
    "building_corpus",
    "housing_class",
    "residential_complex",
    "developer",
    "completion_term",
    "overlap_type",
    "heating",
    "parking_type",
    "yard_type",
    "address",
    "metro_station",
    "metro_transport_type",
    "seller_name",
    "seller_type",
    "description",
)

_REQ_BOOL_FIELDS = (
    "is_share",
    "is_closed",
    "is_studio",
    "is_free_layout",
    "is_apartments",
    "is_penthouse",
)

_REQ_INT_FIELDS = (
    "days_on_market",
    "page_specs_count",
    "mapped_specs_count",
)


def _normalize_offer_record(raw: Dict[str, Any], city: str) -> Dict[str, Any]:
    rec = dict(raw)
    rec["offer_id"] = str(rec.get("offer_id") or "").strip()
    rec["url"] = _clean_opt_str(rec.get("url")) or ""
    rec["title"] = _clean_opt_str(rec.get("title")) or ""
    rec["source"] = str(_clean_opt_str(rec.get("source")) or detect_source(rec["url"]) or "yandex").strip().lower()
    rec["city"] = str(_clean_opt_str(rec.get("city")) or city).strip().lower()

    for fld in _OPT_FLOAT_FIELDS:
        if fld in rec:
            rec[fld] = _safe_float(rec.get(fld))
    for fld in _OPT_INT_FIELDS:
        if fld in rec:
            rec[fld] = _safe_int_opt(rec.get(fld))
    for fld in _OPT_BOOL_FIELDS:
        if fld in rec:
            rec[fld] = _safe_bool_opt(rec.get(fld))
    for fld in _OPT_STR_FIELDS:
        if fld in rec:
            rec[fld] = _clean_opt_str(rec.get(fld))
    for fld in _REQ_BOOL_FIELDS:
        rec[fld] = _safe_bool(rec.get(fld))
    for fld in _REQ_INT_FIELDS:
        if fld in rec:
            rec[fld] = _safe_int_opt(rec.get(fld)) or 0
    if "completeness_score" in rec:
        rec["completeness_score"] = _safe_float(rec.get("completeness_score")) or 0.0

    parsed_at = _clean_opt_str(rec.get("parsed_at")) or utc_now_iso()
    rec["parsed_at"] = parsed_at
    if not rec.get("first_seen_at"):
        rec["first_seen_at"] = parsed_at
    if not rec.get("last_checked_at"):
        rec["last_checked_at"] = parsed_at
    if rec["is_closed"] and not rec.get("closed_at"):
        rec["closed_at"] = rec["last_checked_at"]
    if not rec["is_closed"]:
        rec["closed_at"] = None
    rec["days_on_market"] = compute_days_on_market(
        first_seen_at=rec.get("first_seen_at"),
        last_checked_at=rec.get("last_checked_at"),
        closed_at=rec.get("closed_at"),
        is_closed=rec["is_closed"],
    )
    if rec.get("price_change_pct") is None and rec.get("price") is not None and rec.get("price_old") is not None:
        rec["price_change_pct"] = compute_price_change_pct(rec["price"], rec["price_old"])
    return rec


def _load_offers_safely(
    city_raw_dir: Path, city: str, *, only_source: str | None = None
) -> Dict[str, Dict[str, Any]]:
    """
    Безопасно загружает карточки из details.jsonl (или details.csv как fallback),
    пропуская возможные незавершённые строки в конце файла при конкурентной дозаписи.
    Дополнительно подмешивает состояние из actuality_state.jsonl.
    Возвращает словарь { "source:offer_id": normalized_dict }.
    """
    offers: Dict[str, Dict[str, Any]] = {}
    jsonl_path = city_raw_dir / "details.jsonl"
    csv_path = city_raw_dir / "details.csv"

    def add_offer(row: dict) -> None:
        oid = str(row.get("offer_id") or "").strip()
        if not oid:
            return
        url = _clean_opt_str(row.get("url")) or ""
        source = (_clean_opt_str(row.get("source")) or detect_source(url) or "yandex").lower()
        if only_source is not None and source != only_source:
            return
        norm = _normalize_offer_record(row, city=city)
        offers[f"{source}:{oid}"] = norm

    if jsonl_path.exists() and jsonl_path.stat().st_size > 0:
        with open(jsonl_path, "r", encoding="utf-8", errors="replace") as f:
            for line_no, line in enumerate(f, 1):
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    row = json.loads(stripped)
                except json.JSONDecodeError as exc:
                    logger.debug(
                        "Пропущена неполная JSON-строка %s:%d (%s)",
                        jsonl_path.name,
                        line_no,
                        exc,
                    )
                    continue
                if not isinstance(row, dict):
                    continue
                add_offer(row)
    elif csv_path.exists() and csv_path.stat().st_size > 0:
        try:
            with open(csv_path, "r", encoding="utf-8", errors="replace", newline="") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    add_offer(row)
        except Exception as exc:
            logger.warning("Не удалось прочитать %s: %s", csv_path, exc)

    # Подмешиваем актуальный статус из actuality_state.jsonl (если уже были проверки)
    state_path = city_raw_dir / "actuality_state.jsonl"
    if state_path.exists() and state_path.stat().st_size > 0:
        with open(state_path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    st = json.loads(stripped)
                except json.JSONDecodeError:
                    continue
                oid = str(st.get("offer_id") or "").strip()
                src = str(st.get("source") or "yandex").strip().lower()
                key = f"{src}:{oid}"
                if key in offers:
                    existing = offers[key]
                    st_ts = str(st.get("last_checked_at") or st.get("checked_at") or "")
                    ex_ts = str(existing.get("last_checked_at") or "")
                    if st_ts and st_ts >= ex_ts:
                        for fld in (
                            "is_closed",
                            "last_checked_at",
                            "closed_at",
                            "days_on_market",
                            "price",
                            "price_old",
                            "price_change_pct",
                            "price_per_m2",
                        ):
                            if fld in st and st[fld] is not None:
                                existing[fld] = st[fld]
                        if "is_closed" in st:
                            existing["is_closed"] = _safe_bool(st["is_closed"])
    return offers


def _load_fresh_link_keys(
    city_raw_dir: Path,
    source: str = "yandex",
) -> Tuple[Set[str], int, Optional[Path]]:
    """Загружает множество ключей source:offer_id из свежих файлов ссылок."""
    src_norm = (source or "yandex").strip().lower()
    candidates: List[Path] = []
    if src_norm == "all":
        candidates.extend([city_raw_dir / "all_links.txt", city_raw_dir / "yandex_links.txt", city_raw_dir / "links.txt"])
    else:
        candidates.extend([city_raw_dir / f"{src_norm}_links.txt", city_raw_dir / "all_links.txt", city_raw_dir / "links.txt"])

    selected_path: Optional[Path] = None
    for cand in candidates:
        if cand.exists() and cand.stat().st_size > 0:
            selected_path = cand
            break

    if selected_path is None:
        return set(), 0, None

    keys: Set[str] = set()
    lines_count = 0
    with open(selected_path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            url = line.strip()
            if not url:
                continue
            lines_count += 1
            if src_norm != "all" and detect_source(url) != src_norm:
                continue
            keys.add(extract_offer_key(url))
    return keys, lines_count, selected_path


def _load_anomaly_priorities(
    city: str,
    models_dir: Optional[Path | str] = None,
) -> Dict[str, float]:
    """
    Загружает приоритеты кандидатов из Инвест-радара (undervalued_anomalies_{city}.csv,
    с fallback на undervalued_anomalies.csv). Возвращает {offer_id: undervalued_pct}.
    """
    m_dir = Path(models_dir) if models_dir is not None else MODELS_DIR
    candidates = [
        m_dir / f"undervalued_anomalies_{city}.csv",
        m_dir / "undervalued_anomalies.csv",
    ]
    priorities: Dict[str, float] = {}
    for path in candidates:
        if not path.exists() or path.stat().st_size == 0:
            continue
        try:
            with open(path, "r", encoding="utf-8", errors="replace", newline="") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    row_city = str(row.get("city") or "").strip().lower()
                    if row_city and row_city != city.lower():
                        continue
                    oid = str(row.get("offer_id") or row.get("ID") or "").strip()
                    if not oid:
                        continue
                    pct = _safe_float(row.get("undervalued_pct"))
                    priorities[oid] = pct if pct is not None else 0.0
            if priorities:
                break
        except Exception as exc:
            logger.warning("Не удалось прочитать аномалии из %s: %s", path, exc)
    return priorities


def _load_processed_offer_fallback(
    offer_id: str,
    city: str,
    processed_dir: Optional[Path | str] = None,
) -> Optional[Dict[str, Any]]:
    """Ищет метаданные объявления в data/processed/{city}/enriched_listings.csv как fallback."""
    p_dir = Path(processed_dir) if processed_dir is not None else (PROCESSED_DATA_ROOT / city)
    csv_path = p_dir / "enriched_listings.csv"
    if not csv_path.exists() or csv_path.stat().st_size == 0:
        return None
    try:
        with open(csv_path, "r", encoding="utf-8", errors="replace", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                rid = str(row.get("offer_id") or row.get("ID") or "").strip()
                if rid == str(offer_id).strip():
                    return _normalize_offer_record(
                        {
                            "offer_id": rid,
                            "url": row.get("url") or row.get("URL") or "",
                            "source": row.get("source") or "yandex",
                            "city": city,
                            "price": row.get("price") or row.get("Цена"),
                            "price_old": row.get("price_old"),
                            "area_total": row.get("area_total") or row.get("Общая площадь"),
                            "is_closed": row.get("is_closed", 0),
                            "first_seen_at": row.get("first_seen_at") or row.get("parsed_at"),
                            "last_checked_at": row.get("last_checked_at") or row.get("parsed_at"),
                            "closed_at": row.get("closed_at"),
                            "parsed_at": row.get("parsed_at"),
                        },
                        city=city,
                    )
    except Exception as exc:
        logger.debug("Fallback-поиск в %s не удался: %s", csv_path, exc)
    return None


def _price_from_json_ld(scripts: Iterable[str]) -> Optional[float]:
    for raw in scripts:
        try:
            payload = json.loads(raw.strip())
        except (json.JSONDecodeError, TypeError):
            continue
        nodes = payload if isinstance(payload, list) else [payload]
        expanded: List[Dict[str, Any]] = []
        for node in nodes:
            if isinstance(node, dict):
                if isinstance(node.get("@graph"), list):
                    expanded.extend([g for g in node["@graph"] if isinstance(g, dict)])
                expanded.append(node)
        for node in expanded:
            node_type = str(node.get("@type") or "").lower()
            if node_type in ("organization", "breadcrumblist", "website"):
                continue
            offer_obj = node.get("offers") or node.get("offer")
            candidates = []
            if isinstance(offer_obj, dict):
                candidates.append(offer_obj.get("price"))
                spec = offer_obj.get("priceSpecification")
                if isinstance(spec, dict):
                    candidates.append(spec.get("price"))
            elif "price" in node:
                candidates.append(node.get("price"))
            for cand in candidates:
                val = _safe_float(cand)
                if val is not None and val > 100_000:
                    return val

    return None


def _json_ld_scripts(html: str) -> Iterable[str]:
    return (
        match.group(1)
        for match in re.finditer(
            r"""<script\b[^>]*\s+type=["']application/ld\+json["'][^>]*>(.*?)</script>""",
            html,
            re.IGNORECASE | re.DOTALL,
        )
    )


def _extract_price_from_html(html: str, *, prefer_json_ld: bool = False) -> Optional[float]:
    """Извлекает актуальную цену из JSON-LD или метатегов HTML."""
    if not html:
        return None
    if prefer_json_ld:
        price = _price_from_json_ld(_json_ld_scripts(html))
        if price is not None:
            return price

    try:
        from bs4 import BeautifulSoup
    except ImportError:
        if not prefer_json_ld:
            price = _price_from_json_ld(_json_ld_scripts(html))
            if price is not None:
                return price
        for match in re.finditer(
            r'''<meta[^>]+(?:itemprop=["']price["']|property=["'](?:product|og):price:amount["'])[^>]+content=["']([^"']+)["']''',
            html,
            re.IGNORECASE,
        ):
            val = _safe_float(match.group(1))
            if val is not None and val > 100_000:
                return val
        return None

    soup = BeautifulSoup(html, "html.parser")
    price = _price_from_json_ld(
        script.string or script.get_text() or ""
        for script in soup.find_all("script", attrs={"type": "application/ld+json"})
    )
    if price is not None:
        return price

    for meta_sel in (
        {"itemprop": "price"},
        {"property": "product:price:amount"},
        {"property": "og:price:amount"},
    ):
        tag = soup.find("meta", attrs=meta_sel)
        if tag and tag.get("content"):
            val = _safe_float(tag.get("content"))
            if val is not None and val > 100_000:
                return val

    return None


def _check_via_http(
    url: str,
    source: str,
    timeout: float = 10.0,
    *,
    session: requests.Session | None = None,
    require_same_offer: bool = False,
) -> Dict[str, Any]:
    """Выполняет лёгкую HTTP-проверку статуса и цены объявления."""
    try:
        from parser.chrome_driver import USER_AGENTS

        ua = USER_AGENTS[0]
    except Exception:
        ua = _DEFAULT_USER_AGENTS[0]

    headers = {
        "User-Agent": ua,
        "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    if require_same_offer:
        parts = urlsplit(url)
        if (
            parts.scheme != "https"
            or parts.netloc != "realty.yandex.ru"
            or not re.fullmatch(r"/offer/\d+/?", parts.path)
        ):
            return {
                "status": "unknown",
                "check_method": "http",
                "message": "Некорректная ссылка на карточку Яндекса",
            }
    get = session.get if session is not None else requests.get
    try:
        resp = get(
            url, headers=headers, timeout=timeout,
            allow_redirects=not require_same_offer,
        )
    except requests.RequestException as exc:
        return {
            "status": "unknown",
            "price": None,
            "check_method": "http",
            "needs_selenium": True,
            "message": f"HTTP-запрос не удался: {exc}",
        }

    final_url = resp.url or url
    low_final = final_url.lower()
    html = resp.text or ""
    low_html = html.lower()

    if resp.status_code in (404, 410) and not (
        require_same_offer and any(m in low_html for m in _CAPTCHA_HTML_MARKERS)
    ):
        return {
            "status": "closed",
            "http_status": resp.status_code,
            "price": None,
            "check_method": "http",
            "needs_selenium": False,
            "message": f"HTTP {resp.status_code}: объявление удалено или не найдено",
        }

    # Проверка капчи/антибота ВСЕГДА выполняется ДО проверки редиректов с /offer/!
    if any(m in low_final for m in _CAPTCHA_URL_MARKERS) or any(m in low_html for m in _CAPTCHA_HTML_MARKERS):
        return {
            "status": "unknown",
            "http_status": resp.status_code,
            "price": None,
            "check_method": "http",
            "needs_selenium": False,
            "captcha": True,
            "message": "Обнаружена капча/антибот-блокировка при HTTP-проверке",
        }

    if resp.status_code in (401, 403, 429, 503):
        return {
            "status": "unknown",
            "http_status": resp.status_code,
            "price": None,
            "check_method": "http",
            "needs_selenium": True,
            "message": f"Сервер вернул HTTP {resp.status_code}; требуется проверка браузером или повтор позже",
        }

    if require_same_offer and resp.status_code != 200:
        return {
            "status": "unknown",
            "http_status": resp.status_code,
            "check_method": "http",
            "needs_selenium": 300 <= resp.status_code < 400,
            "message": "Сервер не вернул исходную карточку",
        }

    title = ""
    if html:
        m_title = re.search(r"<title[^>]*>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
        if m_title:
            title = re.sub(r"\s+", " ", m_title.group(1)).strip()

    if source == "yandex":
        is_closed_flag, reason = _is_yandex_closed_http(final_url, title, html)
        if is_closed_flag:
            return {
                "status": "closed",
                "http_status": resp.status_code,
                "price": None,
                "check_method": "http",
                "needs_selenium": False,
                "message": f"Объявление Яндекс снято/перенаправлено ({reason})",
            }
    elif source == "avito":
        if _is_avito_closed_http(title, html[:2000]):
            return {
                "status": "closed",
                "price": None,
                "check_method": "http",
                "needs_selenium": False,
                "message": "Объявление Авито снято/404",
            }
    elif source == "cian":
        if "/sale/flat/" not in low_final and "cian.ru" in low_final:
            return {
                "status": "closed",
                "price": None,
                "check_method": "http",
                "needs_selenium": False,
                "message": "Объявление Циан перенаправлено с карточки",
            }

    price = _extract_price_from_html(html, prefer_json_ld=require_same_offer)
    if resp.status_code == 200 and price is not None:
        return {
            "status": "active",
            "http_status": resp.status_code,
            "price": price,
            "check_method": "http",
            "needs_selenium": False,
            "message": "Объявление активно (подтверждено по HTTP/JSON-LD)",
        }

    return {
        "status": "unknown",
        "http_status": resp.status_code,
        "price": None,
        "check_method": "http",
        "needs_selenium": True,
        "message": "HTTP 200 без структурированной цены; требуется headless Selenium проверка",
    }


def _build_extractor(source: str, city: str):
    cfg = CITIES_CONFIG.get(city)
    lat = cfg.center_lat if cfg else 55.755814
    lng = cfg.center_lng if cfg else 37.617635
    if source == "avito":
        from parser.extractors.avito import AvitoExtractor

        return AvitoExtractor(city, lat, lng)
    if source == "cian":
        from parser.extractors.cian import CianExtractor

        return CianExtractor(city, lat, lng)
    from parser.extractors.yandex import YandexExtractor

    return YandexExtractor(city, lat, lng)


def _check_via_selenium(
    driver,
    url: str,
    source: str,
    city: str,
    existing_offer: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Проверяет одно объявление через открытый экземпляр Selenium WebDriver."""
    from parser.details_collector import _is_captcha_or_block
    from parser.extractors.yandex import YandexExtractor

    try:
        driver.get(url)
        time.sleep(1.0)
    except Exception as exc:
        return {
            "status": "unknown",
            "price": None,
            "check_method": "selenium",
            "message": f"Ошибка загрузки страницы в Selenium: {exc}",
        }

    if _is_captcha_or_block(driver, source):
        return {
            "status": "unknown",
            "price": None,
            "check_method": "selenium",
            "captcha": True,
            "message": f"Обнаружена капча/блокировка на {source} в headless-режиме",
        }

    extractor = _build_extractor(source, city)
    if isinstance(extractor, YandexExtractor):
        offer = extractor.extract(driver, url, existing_offer=existing_offer)
    else:
        offer = extractor.extract(driver, url)

    if offer is None:
        return {
            "status": "closed",
            "price": None,
            "check_method": "selenium",
            "message": "Карточка недоступна или снята (404/редирект)",
        }

    if offer.is_closed:
        return {
            "status": "closed",
            "price": offer.price,
            "offer": offer,
            "check_method": "selenium",
            "message": "Карточка помечена как снятая с публикации",
        }

    return {
        "status": "active",
        "price": offer.price,
        "offer": offer,
        "check_method": "selenium",
        "message": "Объявление активно (подтверждено через Selenium)",
    }


def reconcile_links_actuality(
    city: str,
    source: str = "yandex",
    dry_run: bool = False,
    raw_dir: Optional[Path | str] = None,
) -> Dict[str, Any]:
    """
    Сверяет известные активные offer_id из data/raw/{city}/details.jsonl со свежими ссылками
    ({source}_links.txt / all_links.txt), выявляя пропавшие/потенциально закрытые объявления
    БЕЗ удаления каких-либо записей.
    """
    city_norm = city.strip().lower()
    src_norm = (source or "yandex").strip().lower()
    city_raw_dir = _resolve_city_raw_dir(city_norm, raw_dir=raw_dir)
    checked_at = utc_now_iso()

    offers = _load_offers_safely(city_raw_dir, city=city_norm)
    if not offers:
        return {
            "status": "no_data",
            "city": city_norm,
            "source": src_norm,
            "checked_at": checked_at,
            "dry_run": dry_run,
            "total_known_offers": 0,
            "active_known_offers": 0,
            "already_closed_offers": 0,
            "fresh_links_count": 0,
            "matched_active_count": 0,
            "missing_candidate_count": 0,
            "missing_offer_ids": [],
            "links_file": None,
            "actuality_state_file": None,
        }

    fresh_keys, fresh_links_count, links_path = _load_fresh_link_keys(city_raw_dir, source=src_norm)
    relevant_offers = [
        rec for rec in offers.values() if src_norm == "all" or rec.get("source") == src_norm
    ]
    active_offers = [rec for rec in relevant_offers if not rec.get("is_closed")]
    already_closed = len(relevant_offers) - len(active_offers)

    if links_path is None or fresh_links_count == 0:
        return {
            "status": "no_links",
            "city": city_norm,
            "source": src_norm,
            "checked_at": checked_at,
            "dry_run": dry_run,
            "total_known_offers": len(relevant_offers),
            "active_known_offers": len(active_offers),
            "already_closed_offers": already_closed,
            "fresh_links_count": 0,
            "matched_active_count": 0,
            "missing_candidate_count": 0,
            "missing_offer_ids": [],
            "links_file": str(links_path) if links_path else None,
            "actuality_state_file": None,
        }

    matched_active = 0
    missing_offer_ids: List[str] = []
    ledger_records: List[Dict[str, Any]] = []

    for rec in active_offers:
        key = f"{rec['source']}:{rec['offer_id']}"
        in_links = key in fresh_keys
        if in_links:
            matched_active += 1
        else:
            missing_offer_ids.append(rec["offer_id"])
        ledger_records.append(
            {
                "offer_id": rec["offer_id"],
                "city": city_norm,
                "source": rec["source"],
                "url": rec.get("url", ""),
                "in_fresh_links": in_links,
                "potential_closed": not in_links,
                "is_closed": False,
                "checked_at": checked_at,
                "reconcile_source": links_path.name,
            }
        )

    state_file: Optional[Path] = None
    if not dry_run:
        state_file = city_raw_dir / "actuality_reconcile.jsonl"
        payload = "\n".join(json.dumps(item, ensure_ascii=False) for item in ledger_records)
        _atomic_write_text(state_file, (payload + "\n") if payload else "")

    return {
        "status": "ok",
        "city": city_norm,
        "source": src_norm,
        "checked_at": checked_at,
        "dry_run": dry_run,
        "total_known_offers": len(relevant_offers),
        "active_known_offers": len(active_offers),
        "already_closed_offers": already_closed,
        "fresh_links_count": fresh_links_count,
        "matched_active_count": matched_active,
        "missing_candidate_count": len(missing_offer_ids),
        "missing_offer_ids": missing_offer_ids,
        "links_file": str(links_path),
        "actuality_state_file": str(state_file) if state_file else None,
    }


def _rewrite_offers_safely(city_raw_dir: Path, offers_by_key: Dict[str, Dict[str, Any]]) -> None:
    """Атомарно сохраняет все объявления (включая закрытые!) в details.jsonl и details.csv."""
    fieldnames = list(RealEstateOffer.model_fields.keys())
    jsonl_path = city_raw_dir / "details.jsonl"
    csv_path = city_raw_dir / "details.csv"

    jsonl_tmp = jsonl_path.with_suffix(".jsonl.tmp")
    csv_tmp = csv_path.with_suffix(".csv.tmp")

    with (
        open(jsonl_tmp, "w", encoding="utf-8") as f_jsonl,
        open(csv_tmp, "w", encoding="utf-8", newline="") as f_csv,
    ):
        writer = csv.DictWriter(f_csv, fieldnames=fieldnames)
        writer.writeheader()
        for rec in offers_by_key.values():
            offer = RealEstateOffer(**rec)
            flat = offer.to_flat_dict()
            writer.writerow(flat)
            f_jsonl.write(json.dumps(flat, ensure_ascii=False) + "\n")
        f_jsonl.flush()
        f_csv.flush()
        os.fsync(f_jsonl.fileno())
        os.fsync(f_csv.fileno())

    os.replace(jsonl_tmp, jsonl_path)
    os.replace(csv_tmp, csv_path)


def run_priority_actuality_batch(
    city: str,
    batch_size: int = 50,
    headless: bool = True,
    skip_if_locked: bool = True,
    dry_run: bool = False,
    raw_dir: Optional[Path | str] = None,
    models_dir: Optional[Path | str] = None,
    fetcher: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Приоритетно перепроверяет активные объявления:
    1) кандидаты из Инвест-радара (undervalued_anomalies_{city}.csv),
    2) карточки с наиболее старым last_checked_at (или parsed_at).
    Фиксирует изменения цен (price_old, price_change_pct, price_history.jsonl) и переводит
    снятые карточки в is_closed=True без удаления.
    """
    city_norm = city.strip().lower()
    city_raw_dir = _resolve_city_raw_dir(city_norm, raw_dir=raw_dir)
    checked_at = utc_now_iso()

    if not city_raw_dir.exists():
        return {
            "status": "no_data",
            "city": city_norm,
            "batch_size": batch_size,
            "selected_count": 0,
            "checked_count": 0,
            "updated_count": 0,
            "closed_count": 0,
            "price_changed_count": 0,
            "unknown_count": 0,
            "captcha_stopped": False,
            "checked_at": checked_at,
            "results": [],
        }

    lock_path = city_raw_dir / ".collector.lock"
    lock_file = open(lock_path, "w", encoding="utf-8")
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock_file.close()
        msg = f"Обнаружена активная блокировка {lock_path} (другой коллектор работает с {city_norm})."
        if skip_if_locked:
            logger.warning("⏭️ %s Пропускаем батч проверки актуальности.", msg)
            return {
                "status": "skipped_locked",
                "city": city_norm,
                "batch_size": batch_size,
                "selected_count": 0,
                "checked_count": 0,
                "updated_count": 0,
                "closed_count": 0,
                "price_changed_count": 0,
                "unknown_count": 0,
                "captcha_stopped": False,
                "checked_at": checked_at,
                "message": msg,
                "results": [],
            }
        raise RuntimeError(msg)

    driver = None
    try:
        offers = _load_offers_safely(city_raw_dir, city=city_norm)
        active_offers = [rec for rec in offers.values() if not rec.get("is_closed")]
        if not active_offers:
            return {
                "status": "no_active_offers",
                "city": city_norm,
                "batch_size": batch_size,
                "selected_count": 0,
                "checked_count": 0,
                "updated_count": 0,
                "closed_count": 0,
                "price_changed_count": 0,
                "unknown_count": 0,
                "captcha_stopped": False,
                "checked_at": checked_at,
                "results": [],
            }

        anomaly_priorities = _load_anomaly_priorities(city_norm, models_dir=models_dir)

        def _sort_key(rec: Dict[str, Any]) -> Tuple[int, float, str, str]:
            oid = str(rec.get("offer_id") or "")
            is_anom = 0 if oid in anomaly_priorities else 1
            anom_score = -anomaly_priorities.get(oid, 0.0)
            stalest_ts = str(rec.get("last_checked_at") or rec.get("parsed_at") or "")
            return (is_anom, anom_score, stalest_ts, oid)

        ordered = sorted(active_offers, key=_sort_key)
        selected = ordered[: max(0, int(batch_size))]

        results: List[Dict[str, Any]] = []
        price_history_entries: List[Dict[str, Any]] = []
        state_entries: List[Dict[str, Any]] = []

        checked_count = 0
        updated_count = 0
        closed_count = 0
        price_changed_count = 0
        unknown_count = 0
        captcha_stopped = False

        for rec in selected:
            oid = str(rec.get("offer_id") or "")
            src = str(rec.get("source") or "yandex")
            url = str(rec.get("url") or "")
            key = f"{src}:{oid}"
            now_item_iso = utc_now_iso()

            if fetcher is not None:
                probe = fetcher(rec)
            else:
                probe = _check_via_http(url, source=src)
                if probe.get("needs_selenium") and not probe.get("captcha"):
                    try:
                        if driver is None:
                            from parser.chrome_driver import create_driver

                            driver = create_driver(headless=headless)
                        probe = _check_via_selenium(driver, url, source=src, city=city_norm, existing_offer=rec)
                    except Exception as exc:
                        probe = {
                            "status": "unknown",
                            "price": None,
                            "check_method": "http",
                            "message": f"Selenium недоступен ({exc}); {probe.get('message', '')}".strip(),
                        }

            checked_count += 1
            status = str(probe.get("status") or "unknown")
            if probe.get("captcha"):
                captcha_stopped = True

            if status == "unknown":
                unknown_count += 1
                results.append(
                    {
                        "offer_id": oid,
                        "city": city_norm,
                        "source": src,
                        "url": url,
                        "checked_at": now_item_iso,
                        "is_closed": False,
                        "status": "unknown",
                        "price": rec.get("price"),
                        "price_old": rec.get("price_old"),
                        "price_change_pct": rec.get("price_change_pct"),
                        "days_on_market": rec.get("days_on_market"),
                        "closed_at": None,
                        "price_changed": False,
                        "check_method": probe.get("check_method", "http"),
                        "message": probe.get("message", "Статус не определён"),
                    }
                )
                if captcha_stopped and headless:
                    logger.warning("Остановка батч-чекера из-за капчи в headless-режиме.")
                    break
                continue

            if status == "closed":
                updated_offer = _mark_offer_closed_safe(rec, checked_at=now_item_iso)
                price_changed = False
                closed_count += 1
                updated_count += 1
                if updated_offer.price is not None:
                    price_history_entries.append(
                        {
                            "offer_id": oid,
                            "city": city_norm,
                            "source": src,
                            "price": float(updated_offer.price),
                            "is_closed": 1,
                            "checked_at": now_item_iso,
                        }
                    )
            else:
                fresh_offer = probe.get("offer")
                if not isinstance(fresh_offer, RealEstateOffer):
                    fresh_dict = dict(rec)
                    if probe.get("price") is not None:
                        fresh_dict["price"] = _safe_float(probe.get("price"))
                    fresh_dict["is_closed"] = False
                    fresh_dict["last_checked_at"] = now_item_iso
                    fresh_offer = RealEstateOffer(**fresh_dict)

                updated_offer, price_changed = _merge_rechecked_offer_safe(
                    rec,
                    fresh_offer=fresh_offer,
                    checked_at=now_item_iso,
                )
                updated_count += 1
                if price_changed:
                    price_changed_count += 1
                    if updated_offer.price is not None:
                        price_history_entries.append(
                            {
                                "offer_id": oid,
                                "city": city_norm,
                                "source": src,
                                "price": float(updated_offer.price),
                                "is_closed": 0,
                                "checked_at": now_item_iso,
                            }
                        )

            offers[key] = updated_offer.model_dump()
            item_result = {
                "offer_id": oid,
                "city": city_norm,
                "source": src,
                "url": url,
                "checked_at": now_item_iso,
                "is_closed": bool(updated_offer.is_closed),
                "status": "closed" if updated_offer.is_closed else "active",
                "price": updated_offer.price,
                "price_old": updated_offer.price_old,
                "price_change_pct": updated_offer.price_change_pct,
                "days_on_market": updated_offer.days_on_market,
                "closed_at": updated_offer.closed_at,
                "price_changed": price_changed,
                "check_method": probe.get("check_method", "http"),
                "message": probe.get("message", "OK"),
            }
            results.append(item_result)
            state_entries.append(
                {
                    "offer_id": oid,
                    "city": city_norm,
                    "source": src,
                    "is_closed": bool(updated_offer.is_closed),
                    "first_seen_at": updated_offer.first_seen_at,
                    "last_checked_at": updated_offer.last_checked_at,
                    "closed_at": updated_offer.closed_at,
                    "days_on_market": updated_offer.days_on_market,
                    "price": updated_offer.price,
                    "price_old": updated_offer.price_old,
                    "price_change_pct": updated_offer.price_change_pct,
                    "price_per_m2": updated_offer.price_per_m2,
                }
            )

        if not dry_run and updated_count > 0:
            _rewrite_offers_safely(city_raw_dir, offers)
            state_path = city_raw_dir / "actuality_state.jsonl"
            for st_rec in state_entries:
                _append_jsonl_line(state_path, st_rec)
            ph_path = city_raw_dir / "price_history.jsonl"
            for ph_rec in price_history_entries:
                _append_jsonl_line(ph_path, ph_rec)

        return {
            "status": "completed",
            "city": city_norm,
            "batch_size": batch_size,
            "dry_run": dry_run,
            "selected_count": len(selected),
            "checked_count": checked_count,
            "updated_count": updated_count,
            "closed_count": closed_count,
            "price_changed_count": price_changed_count,
            "unknown_count": unknown_count,
            "captcha_stopped": captcha_stopped,
            "checked_at": checked_at,
            "results": results,
        }
    finally:
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            lock_file.close()
        except Exception:
            pass


def check_single_offer_actuality(
    offer_id: str,
    city: str,
    url: str = "",
    source: str = "yandex",
    headless: bool = True,
    raw_dir: Optional[Path | str] = None,
    processed_dir: Optional[Path | str] = None,
    fetcher: Optional[Callable[[str, str], Dict[str, Any]]] = None,
    use_selenium: bool = True,
    persist: bool = False,
) -> Dict[str, Any]:
    """
    Живая проверка актуальности одного объявления (для FastAPI POST /api/v1/check-actuality).
    Никогда не подделывает цены/статусы при блокировке или ошибке сети: возвращает status='unknown'.
    """
    oid = str(offer_id).strip()
    city_norm = city.strip().lower()
    city_raw_dir = _resolve_city_raw_dir(city_norm, raw_dir=raw_dir)
    now_iso = utc_now_iso()

    # 1. Ищем существующую карточку для контекста (price_old, first_seen_at, url)
    existing: Optional[Dict[str, Any]] = None
    if city_raw_dir.exists():
        offers = _load_offers_safely(city_raw_dir, city=city_norm)
        src_hint = (source or "yandex").strip().lower()
        existing = offers.get(f"{src_hint}:{oid}")
        if existing is None:
            for cand in offers.values():
                if str(cand.get("offer_id")) == oid:
                    existing = cand
                    break

    if existing is None:
        existing = _load_processed_offer_fallback(oid, city=city_norm, processed_dir=processed_dir)

    resolved_url = (url or (existing or {}).get("url") or "").strip()
    resolved_source = (source or (existing or {}).get("source") or "").strip().lower()
    if resolved_url:
        detected = detect_source(resolved_url)
        if not source or source == "yandex":
            resolved_source = detected
    if not resolved_source:
        resolved_source = "yandex"
    if not resolved_url and resolved_source == "yandex" and oid:
        resolved_url = f"https://realty.yandex.ru/offer/{oid}/"

    first_seen_at = (existing or {}).get("first_seen_at") or (existing or {}).get("parsed_at") or now_iso
    existing_price = _safe_float((existing or {}).get("price"))
    existing_price_old = _safe_float((existing or {}).get("price_old"))
    existing_price_change_pct = _safe_float((existing or {}).get("price_change_pct"))
    existing_is_closed = _safe_bool((existing or {}).get("is_closed"))
    existing_closed_at = (existing or {}).get("closed_at")

    if not resolved_url:
        days = compute_days_on_market(first_seen_at, now_iso, existing_closed_at, existing_is_closed)
        return {
            "offer_id": oid,
            "city": city_norm,
            "source": resolved_source,
            "url": "",
            "checked_at": now_iso,
            "is_closed": existing_is_closed,
            "status": "unknown",
            "price": existing_price,
            "price_old": existing_price_old,
            "price_change_pct": existing_price_change_pct,
            "days_on_market": days,
            "closed_at": existing_closed_at,
            "price_changed": False,
            "check_method": "cached",
            "message": "URL объявления не найден для живой проверки",
        }

    # 2. Живая проверка (инъекция fetcher / HTTP / Selenium fallback)
    if fetcher is not None:
        probe = fetcher(resolved_url, resolved_source)
    else:
        probe = _check_via_http(resolved_url, source=resolved_source)
        if probe.get("needs_selenium") and use_selenium and not probe.get("captcha"):
            driver = None
            try:
                from parser.chrome_driver import create_driver

                driver = create_driver(headless=headless)
                probe = _check_via_selenium(
                    driver,
                    resolved_url,
                    source=resolved_source,
                    city=city_norm,
                    existing_offer=existing,
                )
            except Exception as exc:
                probe = {
                    "status": "unknown",
                    "price": None,
                    "check_method": "http",
                    "message": f"Headless-браузер недоступен ({exc}); {probe.get('message', '')}".strip(),
                }
            finally:
                if driver is not None:
                    try:
                        driver.quit()
                    except Exception:
                        pass

    status = str(probe.get("status") or "unknown")
    check_method = str(probe.get("check_method") or "http")
    message = str(probe.get("message") or "")

    if status == "unknown":
        days = compute_days_on_market(first_seen_at, now_iso, existing_closed_at, existing_is_closed)
        return {
            "offer_id": oid,
            "city": city_norm,
            "source": resolved_source,
            "url": resolved_url,
            "checked_at": now_iso,
            "is_closed": existing_is_closed,
            "status": "unknown",
            "price": existing_price,
            "price_old": existing_price_old,
            "price_change_pct": existing_price_change_pct,
            "days_on_market": days,
            "closed_at": existing_closed_at,
            "price_changed": False,
            "check_method": check_method,
            "message": message or "Не удалось подтвердить актуальность из-за сетевого ограничения или капчи",
        }

    if status == "closed":
        closed_at = existing_closed_at or now_iso
        days = compute_days_on_market(first_seen_at, now_iso, closed_at, is_closed=True)
        result = {
            "offer_id": oid,
            "city": city_norm,
            "source": resolved_source,
            "url": resolved_url,
            "checked_at": now_iso,
            "is_closed": True,
            "status": "closed",
            "price": existing_price,
            "price_old": existing_price_old,
            "price_change_pct": existing_price_change_pct,
            "days_on_market": days,
            "closed_at": closed_at,
            "price_changed": False,
            "check_method": check_method,
            "message": message or "Объявление снято с публикации или удалено",
        }
        if persist and city_raw_dir.exists():
            _append_jsonl_line(
                city_raw_dir / "actuality_state.jsonl",
                {
                    "offer_id": oid,
                    "city": city_norm,
                    "source": resolved_source,
                    "is_closed": True,
                    "first_seen_at": first_seen_at,
                    "last_checked_at": now_iso,
                    "closed_at": closed_at,
                    "days_on_market": days,
                    "price": existing_price,
                    "price_old": existing_price_old,
                    "price_change_pct": existing_price_change_pct,
                },
            )
            if existing_price is not None:
                _append_jsonl_line(
                    city_raw_dir / "price_history.jsonl",
                    {
                        "offer_id": oid,
                        "city": city_norm,
                        "source": resolved_source,
                        "price": float(existing_price),
                        "is_closed": 1,
                        "checked_at": now_iso,
                    },
                )
        return result

    # status == "active"
    live_price = _safe_float(probe.get("price"))
    if live_price is None and isinstance(probe.get("offer"), RealEstateOffer):
        live_price = probe["offer"].price

    new_price = live_price if live_price is not None else existing_price
    price_old = existing_price_old
    price_change_pct = existing_price_change_pct
    price_changed = False

    if (
        existing_price is not None
        and live_price is not None
        and abs(live_price - existing_price) >= 1.0
        and existing_price > 0
    ):
        price_old = existing_price
        new_price = live_price
        price_change_pct = compute_price_change_pct(new_price, price_old)
        price_changed = True

    days = compute_days_on_market(first_seen_at, now_iso, closed_at=None, is_closed=False)
    result = {
        "offer_id": oid,
        "city": city_norm,
        "source": resolved_source,
        "url": resolved_url,
        "checked_at": now_iso,
        "is_closed": False,
        "status": "active",
        "price": new_price,
        "price_old": price_old,
        "price_change_pct": price_change_pct,
        "days_on_market": days,
        "closed_at": None,
        "price_changed": price_changed,
        "check_method": check_method,
        "message": message or ("Цена изменилась" if price_changed else "Объявление активно"),
    }
    if persist and city_raw_dir.exists():
        _append_jsonl_line(
            city_raw_dir / "actuality_state.jsonl",
            {
                "offer_id": oid,
                "city": city_norm,
                "source": resolved_source,
                "is_closed": False,
                "first_seen_at": first_seen_at,
                "last_checked_at": now_iso,
                "closed_at": None,
                "days_on_market": days,
                "price": new_price,
                "price_old": price_old,
                "price_change_pct": price_change_pct,
            },
        )
        if price_changed and new_price is not None:
            _append_jsonl_line(
                city_raw_dir / "price_history.jsonl",
                {
                    "offer_id": oid,
                    "city": city_norm,
                    "source": resolved_source,
                    "price": float(new_price),
                    "is_closed": 0,
                    "checked_at": now_iso,
                },
            )
    return result


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    parser = argparse.ArgumentParser(description="Проверка актуальности объявлений (Lifecycle & Price History)")
    parser.add_argument("--city", required=True, choices=list(CITIES_CONFIG.keys()), help="Целевой город")
    parser.add_argument(
        "--mode",
        required=True,
        choices=["reconcile", "batch", "single"],
        help="Режим: reconcile | batch | single",
    )
    parser.add_argument("--source", default="yandex", help="Источник (yandex, avito, cian, all)")
    parser.add_argument("--batch-size", type=int, default=50, help="Размер батча для режима batch")
    parser.add_argument("--offer-id", default="", help="ID объявления для режима single")
    parser.add_argument("--url", default="", help="URL объявления для режима single")
    parser.add_argument("--headless", action=argparse.BooleanOptionalAction, default=True, help="Headless режим браузера")
    parser.add_argument("--skip-if-locked", action=argparse.BooleanOptionalAction, default=True, help="Пропуск при активном .collector.lock")
    parser.add_argument("--dry-run", action="store_true", help="Не перезаписывать файлы")

    args = parser.parse_args()

    if args.mode == "reconcile":
        res = reconcile_links_actuality(city=args.city, source=args.source, dry_run=args.dry_run)
    elif args.mode == "batch":
        res = run_priority_actuality_batch(
            city=args.city,
            batch_size=args.batch_size,
            headless=args.headless,
            skip_if_locked=args.skip_if_locked,
            dry_run=args.dry_run,
        )
    else:
        if not args.offer_id and not args.url:
            parser.error("Для режима --mode single требуется --offer-id или --url")
        oid = args.offer_id or extract_offer_key(args.url).split(":", 1)[-1]
        res = check_single_offer_actuality(
            offer_id=oid,
            city=args.city,
            url=args.url,
            source=args.source,
            headless=args.headless,
        )

    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
