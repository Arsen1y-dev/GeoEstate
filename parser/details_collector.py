"""
Детальный парсер карточек объявлений (Яндекс.Недвижимость, Авито, Циан)
с сохранением 100% характеристик, расчетом Completeness Score,
чекпоинтами, безопасным resume, ротацией сессий и сквозным аудитом полноты данных.
"""

from __future__ import annotations

import argparse
import csv
import fcntl
import json
import logging
import os
import random
import re
import shutil
import signal
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple, Union

import pandas as pd

from parser.audit_inspector import AuditInspector
from parser.chrome_driver import create_driver
from parser.city_scope import conflicts_with_saratov
from parser.config import CITIES_CONFIG, PREVIEW_CITIES_CONFIG, CityConfig, ParserSettings
from parser.extractors.avito import (
    AVITO_CAPTCHA_BODY_MARKERS,
    AVITO_RELOAD_DELAY_SEC,
    AVITO_RELOAD_MAX_RETRIES,
    AvitoExtractor,
    diagnose_avito_offer_incomplete,
    diagnose_avito_page_load,
    is_fatal_driver_error,
    reload_avito_page,
)
from parser.extractors.base import BaseExtractor
from parser.extractors.cian import CianExtractor
from parser.extractors.yandex import YandexExtractor, mark_offer_closed
from parser.schema import (
    RealEstateOffer,
    compute_days_on_market,
    compute_price_change_pct,
    utc_now_iso,
)
from parser.telegram_notifier import TelegramNotifier

try:
    csv.field_size_limit(min(sys.maxsize, 10_000_000))
except OverflowError:
    csv.field_size_limit(10_000_000)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("DetailsCollector")

# Региональные bounding boxes (lat_min, lat_max, lon_min, lon_max) для защиты от подмешивания чужих регионов
CITY_GEO_BOUNDS: Dict[str, Tuple[float, float, float, float]] = {
    "moscow": (54.4, 56.95, 35.0, 40.6),
    "spb": (58.4, 61.3, 27.5, 35.6),
    "saratov": (50.4, 52.8, 42.5, 49.6),
}


def detect_source(url: str) -> str:
    low = url.lower()
    if "avito.ru" in low:
        return "avito"
    if "cian.ru" in low:
        return "cian"
    return "yandex"


def is_valid_offer_url(url: str) -> bool:
    """Отсеивает поисковые/уличные ссылки (например, /street/... с Авито) и оставляет только карточки."""
    low = url.strip().lower()
    if "realty.yandex.ru" in low:
        return bool(re.search(r"/offer/\d+", low))
    if "avito.ru" in low:
        return bool(re.search(r"_\d{6,}(?:\?|$)", low))
    if "cian.ru" in low:
        return bool(re.search(r"/sale/flat/\d+", low))
    return False


# Предфильтр явно чужих регионов в URL Авито (до открытия страницы в браузере)
AVITO_FOREIGN_SLUGS: Dict[str, Set[str]] = {
    "saratov": {
        "arzamas", "bogoroditsk", "bogoslovka", "buturlinovka", "buzuluk", "dimitrovgrad",
        "ertil", "frolovo", "gritsovskiy", "kamensk-shahtinskiy", "kamyshin", "kimovsk",
        "kotovo", "kuznetsk", "lipetsk", "liski", "mahalino", "michurinsk", "morshansk",
        "naberezhnye_chelny", "novaya_usman", "novocherkassk", "novomoskovsk", "oktyabrsk",
        "orenburg", "pallasovka", "penza", "ruzaevka", "samara", "saransk", "semiluki",
        "serdobsk", "shahty", "staraya_kamenka", "syzran", "tambov", "tolyatti", "ulyanovsk",
        "volgograd", "voronezh", "vurnary", "zelenodolsk", "zhirnovsk",
    },
    "spb": {
        "bologoe", "borovichi", "cherepovets", "chudovo", "dmitrov", "hvoynaya", "loknya",
        "lotoshino", "lyaskelya", "malaya_vishera", "molochnoe", "moskva", "nelidovo",
        "ostrov", "pereslavl-zalesskiy", "petrozavodsk", "proletariy", "pskov", "redkino",
        "rybinsk", "rzhev", "shimsk", "smolensk", "solnechnogorsk", "staraya_russa",
        "staritsa", "torzhok", "tver", "uglich", "ustyuzhna", "valday", "velikiy_novgorod",
        "vesegonsk", "volga", "vologda", "vysokovsk",
    },
    "moscow": {
        "sankt-peterburg", "saratov", "engels", "krasnodar", "sochi", "kazan",
        "novosibirsk", "ekaterinburg", "voronezh", "samara", "volgograd", "penza",
    },
}

AVITO_FOREIGN_PREFIXES: Dict[str, Tuple[str, ...]] = {
    "saratov": (
        "penzenskaya_oblast_", "volgogradskaya_oblast_", "voronezhskaya_oblast_",
        "samarskaya_oblast_", "ulyanovskaya_oblast_", "lipetskaya_oblast_",
        "tambovskaya_oblast_", "orenburgskaya_oblast_", "moskovskaya_oblast_",
        "leningradskaya_oblast_", "sankt-peterburg_",
    ),
    "spb": (
        "smolenskaya_oblast_", "pskovskaya_oblast_", "novgorodskaya_oblast_",
        "tverskaya_oblast_", "vologodskaya_oblast_", "yaroslavskaya_oblast_",
        "moskovskaya_oblast_", "moskva_", "saratovskaya_oblast_",
    ),
    "moscow": (
        "sankt-peterburg_", "leningradskaya_oblast_", "saratovskaya_oblast_",
        "krasnodarskiy_kray_", "voronezhskaya_oblast_", "samarskaya_oblast_",
    ),
}


def is_avito_url_in_region(url: str, city_slug: str) -> bool:
    """Отсеивает ссылки Авито на явно чужие регионы по URL-слагу до открытия страницы."""
    if detect_source(url) != "avito":
        return True
    m = re.search(r"avito\.ru/([^/]+)/", url.lower())
    if not m:
        return True
    slug = m.group(1)
    if slug in AVITO_FOREIGN_SLUGS.get(city_slug, set()):
        return False
    for pref in AVITO_FOREIGN_PREFIXES.get(city_slug, ()):
        if slug.startswith(pref):
            return False
    return True


def extract_offer_key(url: str) -> str:
    """Возвращает уникальный ключ source:offer_id для надежной дедупликации и resume."""
    src = detect_source(url)
    m_id = (
        re.search(r"/offer/(\d+)", url)
        or re.search(r"/flat/(\d+)", url)
        or re.search(r"_(\d+)(?:\?|$)", url)
        or re.search(r"/(\d+)(?:\?|$)", url)
    )
    oid = m_id.group(1) if m_id else str(abs(hash(url)))
    return f"{src}:{oid}"


def _is_captcha_or_block(driver, source: str) -> bool:
    """Определяет наличие капчи или антибот-блокировки без попыток обхода."""
    try:
        curr_url = (driver.current_url or "").lower()
        title = (driver.title or "").lower()
        if source == "yandex":
            return (
                "showcaptcha" in curr_url
                or "smartcaptcha" in curr_url
                or "подтвердите, что запросы" in title
                or "captcha" in title
            )
        if source == "avito":
            if "blocked" in curr_url or "firewall" in title or "доступ ограничен" in title:
                return True
            body_head = (driver.execute_script("return document.body ? document.body.innerText.slice(0, 600) : '';") or "").lower()
            return any(m in body_head for m in AVITO_CAPTCHA_BODY_MARKERS)
        if source == "cian":
            if "captcha" in curr_url or "xpvnsulc" in curr_url or "captcha" in title or "робот" in title:
                return True
            body_head = (driver.execute_script("return document.body ? document.body.innerText.slice(0, 600) : '';") or "").lower()
            return (
                "мы хотим убедиться" in body_head
                or "пройдите проверку" in body_head
                or "разверните картинку" in body_head
                or "не с ботом" in body_head
            )
    except Exception:
        pass
    return False


def merge_rechecked_offer(
    existing: Union[RealEstateOffer, Dict[str, Any]],
    fresh_offer: Optional[RealEstateOffer] = None,
    is_removed_or_404: bool = False,
    checked_at: Optional[str] = None,
) -> Tuple[RealEstateOffer, bool]:
    """
    Обновляет состояние существующего объявления при повторной проверке без удаления закрытых лотов.
    Возвращает кортеж (updated_offer, price_changed).
    """
    now_iso = checked_at or utc_now_iso()
    prev = existing.model_dump() if isinstance(existing, RealEstateOffer) else dict(existing)

    if is_removed_or_404 or fresh_offer is None or fresh_offer.is_closed:
        return mark_offer_closed(prev, checked_at=now_iso), False

    merged = dict(prev)
    fresh = fresh_offer.model_dump()
    first_seen = prev.get("first_seen_at") or prev.get("parsed_at") or now_iso
    merged["first_seen_at"] = first_seen
    merged["last_checked_at"] = now_iso
    merged["is_closed"] = False
    merged["closed_at"] = None

    old_price = prev.get("price")
    new_price = fresh.get("price")
    price_changed = False
    if old_price is not None and new_price is not None:
        try:
            old_p = float(old_price)
            new_p = float(new_price)
            if abs(new_p - old_p) >= 1.0 and old_p > 0:
                merged["price_old"] = old_p
                merged["price"] = new_p
                merged["price_change_pct"] = compute_price_change_pct(new_p, old_p)
                price_changed = True
        except (TypeError, ValueError):
            pass
    elif old_price is None and new_price is not None:
        merged["price"] = new_price

    for k, v in fresh.items():
        if k in (
            "offer_id",
            "url",
            "source",
            "city",
            "parsed_at",
            "first_seen_at",
            "last_checked_at",
            "closed_at",
            "days_on_market",
            "price",
            "price_old",
            "price_change_pct",
            "is_closed",
        ):
            continue
        if v not in (None, "", {}):
            merged[k] = v

    area_val = merged.get("area_total")
    price_val = merged.get("price")
    if price_val and area_val and float(area_val) > 0:
        merged["price_per_m2"] = round(float(price_val) / float(area_val), 2)

    merged["days_on_market"] = compute_days_on_market(
        first_seen_at=first_seen,
        last_checked_at=now_iso,
        closed_at=None,
        is_closed=False,
    )
    return RealEstateOffer(**merged), price_changed


class DetailsCollector:
    """Универсальный оркестратор сбора детальных карточек объявлений."""

    def __init__(
        self,
        city_config: CityConfig,
        settings: Optional[ParserSettings] = None,
        source_filter: Optional[str] = None,
        strict_region: bool = True,
        avito_max_reloads: int = AVITO_RELOAD_MAX_RETRIES,
    ):
        if city_config.slug in PREVIEW_CITIES_CONFIG:
            raise ValueError(f"{city_config.slug}: сбор отключён до проверки границ и источника")
        self.city_config = city_config
        self.settings = settings or ParserSettings()
        self.source_filter = source_filter or "all"
        self.strict_region = strict_region
        self.avito_max_reloads = max(0, avito_max_reloads)
        self.notifier = TelegramNotifier()

        if (self.city_config.output_dir / "all_links.txt").exists():
            self.links_file = self.city_config.output_dir / "all_links.txt"
        elif (self.city_config.output_dir / "links.txt").exists():
            self.links_file = self.city_config.output_dir / "links.txt"
        else:
            self.links_file = self.city_config.output_dir / "yandex_links.txt"

        self.csv_file = self.city_config.output_dir / "details.csv"
        self.jsonl_file = self.city_config.output_dir / "details.jsonl"
        self.out_of_region_file = self.city_config.output_dir / "details_out_of_region.jsonl"
        self.closed_skipped_file = self.city_config.output_dir / "details_closed_skipped.jsonl"
        self.audit_report_file = self.city_config.output_dir / "details_audit_report.md"
        self.stats_file = self.city_config.output_dir / "details_stats.json"

        self.extractors: Dict[str, BaseExtractor] = {
            "yandex": YandexExtractor(
                city_slug=self.city_config.slug,
                center_lat=self.city_config.center_lat,
                center_lng=self.city_config.center_lng,
            ),
            "avito": AvitoExtractor(
                city_slug=self.city_config.slug,
                center_lat=self.city_config.center_lat,
                center_lng=self.city_config.center_lng,
            ),
            "cian": CianExtractor(
                city_slug=self.city_config.slug,
                center_lat=self.city_config.center_lat,
                center_lng=self.city_config.center_lng,
            ),
        }
        self._stop_requested = False

    def select_extractor(self, url: str) -> BaseExtractor:
        return self.extractors[detect_source(url)]

    def get_processed_keys(self) -> Set[str]:
        """Возвращает множество обработанных 'source:offer_id' (CSV + JSONL + aux) для надежного resume."""
        keys: Set[str] = set()
        if self.csv_file.exists() and self.csv_file.stat().st_size > 0:
            try:
                df = pd.read_csv(self.csv_file, usecols=["source", "offer_id"], low_memory=False)
                for src, oid in zip(df["source"].astype(str), df["offer_id"].astype(str)):
                    keys.add(f"{src}:{oid}")
            except Exception as e:
                logger.warning(f"Не удалось прочитать ключи из {self.csv_file}: {e}")

        if self.jsonl_file.exists() and self.jsonl_file.stat().st_size > 0:
            try:
                with open(self.jsonl_file, "r", encoding="utf-8", errors="replace") as f:
                    for line in f:
                        s = line.strip()
                        if not s:
                            continue
                        try:
                            row = json.loads(s)
                        except json.JSONDecodeError:
                            continue
                        oid = str(row.get("offer_id") or "").strip()
                        if oid:
                            src = str(row.get("source") or "yandex").strip().lower()
                            keys.add(f"{src}:{oid}")
                        elif row.get("url"):
                            keys.add(extract_offer_key(row["url"]))
            except Exception as e:
                logger.warning(f"Не удалось прочитать ключи из {self.jsonl_file}: {e}")

        for aux_file in (self.out_of_region_file, self.closed_skipped_file):
            if aux_file.exists():
                try:
                    for line in aux_file.read_text(encoding="utf-8").splitlines():
                        if not line.strip():
                            continue
                        row = json.loads(line)
                        if row.get("offer_id"):
                            keys.add(f"{row.get('source', 'yandex')}:{row.get('offer_id', '')}")
                        elif row.get("url"):
                            keys.add(extract_offer_key(row["url"]))
                except Exception:
                    pass
        return keys

    def _rebuild_csv_from_jsonl_or_backup(
        self,
        fieldnames: List[str],
        backup_csv: Optional[Path] = None,
    ) -> int:
        """
        Восстанавливает details.csv в актуальной схеме fieldnames из details.jsonl
        (или из резервной копии CSV, если JSONL пуст/отсутствует).
        """
        tmp_csv = self.csv_file.with_suffix(".csv.tmp")
        written = 0
        if self.jsonl_file.exists() and self.jsonl_file.stat().st_size > 0:
            with (
                open(self.jsonl_file, "r", encoding="utf-8", errors="replace") as f_in,
                open(tmp_csv, "w", encoding="utf-8", newline="") as f_out,
            ):
                writer = csv.DictWriter(f_out, fieldnames=fieldnames)
                writer.writeheader()
                for line in f_in:
                    s = line.strip()
                    if not s:
                        continue
                    try:
                        raw = json.loads(s)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(raw, dict) or not raw.get("offer_id"):
                        continue
                    try:
                        flat = RealEstateOffer(**raw).to_flat_dict()
                    except Exception:
                        flat = {k: raw.get(k, "") for k in fieldnames}
                    writer.writerow({k: flat.get(k, "") for k in fieldnames})
                    written += 1
                f_out.flush()
                os.fsync(f_out.fileno())
            os.replace(tmp_csv, self.csv_file)
            return written

        if backup_csv and backup_csv.exists() and backup_csv.stat().st_size > 0:
            with (
                open(backup_csv, "r", encoding="utf-8", errors="replace", newline="") as f_in,
                open(tmp_csv, "w", encoding="utf-8", newline="") as f_out,
            ):
                reader = csv.DictReader(f_in)
                writer = csv.DictWriter(f_out, fieldnames=fieldnames)
                writer.writeheader()
                for raw in reader:
                    try:
                        flat = RealEstateOffer(**raw).to_flat_dict()
                    except Exception:
                        flat = {k: raw.get(k, "") for k in fieldnames}
                    writer.writerow({k: flat.get(k, "") for k in fieldnames})
                    written += 1
                f_out.flush()
                os.fsync(f_out.fileno())
            os.replace(tmp_csv, self.csv_file)
            return written
        return 0

    def _ensure_csv_schema_compatible(self, fieldnames: List[str]) -> bool:
        """
        Проверяет совместимость заголовка существующего CSV с текущей схемой RealEstateOffer.
        Если CSV отсутствует при наличии JSONL или схема обновилась, сохраняет резервную копию
        и автоматически мигрирует данные в новый CSV без потери строк.
        Возвращает True, если нужно писать заголовок.
        """
        if not self.csv_file.exists() or self.csv_file.stat().st_size == 0:
            if self.jsonl_file.exists() and self.jsonl_file.stat().st_size > 0:
                restored = self._rebuild_csv_from_jsonl_or_backup(fieldnames)
                if restored > 0:
                    logger.warning(
                        f"CSV {self.csv_file.name} отсутствовал/был пуст — восстановлено {restored} строк из {self.jsonl_file.name}"
                    )
                    return False
            return True
        try:
            with open(self.csv_file, "r", encoding="utf-8", newline="") as f:
                reader = csv.reader(f)
                existing_header = next(reader, [])
        except Exception:
            existing_header = []

        if existing_header == fieldnames:
            return False

        ts = time.strftime("%Y%m%d_%H%M%S")
        backup_path = self.csv_file.with_name(f"details.backup_{ts}.csv")
        shutil.copy2(self.csv_file, backup_path)
        logger.warning(
            f"Схема колонок обновилась ({len(existing_header)} -> {len(fieldnames)}). "
            f"Предыдущий файл сохранен в резервную копию: {backup_path.name}"
        )
        migrated = self._rebuild_csv_from_jsonl_or_backup(fieldnames, backup_csv=backup_path)
        if migrated > 0:
            logger.info(f"✅ Мигрировано {migrated} строк в обновленный {self.csv_file.name}")
            return False
        self.csv_file.unlink()
        return True

    def load_pending_links(
        self,
        limit: Optional[int] = None,
        balanced: bool = False,
        seed: int = 42,
    ) -> List[str]:
        """Загружает валидные необработанные ссылки с учетом фильтров и опциональной стратификации."""
        if not self.links_file.exists():
            logger.error(f"Файл ссылок {self.links_file} не найден!")
            return []

        raw_lines = [line.strip() for line in self.links_file.read_text(encoding="utf-8").splitlines() if line.strip()]
        valid_links = [l for l in raw_lines if is_valid_offer_url(l)]
        invalid_skipped = len(raw_lines) - len(valid_links)

        if self.source_filter and self.source_filter != "all":
            allowed_sources = {s.strip().lower() for s in self.source_filter.split(",") if s.strip()}
            valid_links = [l for l in valid_links if detect_source(l) in allowed_sources]

        processed = self.get_processed_keys()
        pending: List[str] = []
        seen_in_queue: Set[str] = set()
        prefiltered_foreign = 0
        for u in valid_links:
            if self.strict_region and not is_avito_url_in_region(u, self.city_config.slug):
                prefiltered_foreign += 1
                continue
            key = extract_offer_key(u)
            if key not in processed and key not in seen_in_queue:
                seen_in_queue.add(key)
                pending.append(u)

        if prefiltered_foreign:
            logger.info(
                f"[{self.city_config.name}] Предфильтр URL Авито отбросил {prefiltered_foreign} "
                f"ссылок на чужие регионы до запуска браузера."
            )

        if balanced:
            rng = random.Random(seed)
            by_src: Dict[str, List[str]] = {"yandex": [], "avito": [], "cian": []}
            for u in pending:
                by_src[detect_source(u)].append(u)
            for lst in by_src.values():
                rng.shuffle(lst)
            interleaved: List[str] = []
            active_srcs = [s for s in ("yandex", "avito", "cian") if by_src[s]]
            idx = 0
            while active_srcs:
                next_active = []
                for s in active_srcs:
                    if idx < len(by_src[s]):
                        interleaved.append(by_src[s][idx])
                        if idx + 1 < len(by_src[s]):
                            next_active.append(s)
                active_srcs = next_active
                idx += 1
            pending = interleaved

        if limit:
            pending = pending[:limit]

        logger.info(
            f"[{self.city_config.name}] Валидных ссылок: {len(valid_links)} "
            f"(отброшено не-карточек: {invalid_skipped}), уже собрано: {len(processed)}, к сбору: {len(pending)}"
        )
        return pending

    def _explicit_city_conflict(self, offer: RealEstateOffer) -> bool:
        return self.city_config.slug == "saratov" and conflicts_with_saratov(offer.address, offer.url)

    def _is_within_region(self, offer: RealEstateOffer) -> bool:
        if self.city_config.slug in PREVIEW_CITIES_CONFIG or self._explicit_city_conflict(offer):
            return False
        if not self.strict_region or offer.latitude is None or offer.longitude is None:
            return True
        bounds = CITY_GEO_BOUNDS.get(self.city_config.slug)
        if not bounds:
            return True
        lat_min, lat_max, lon_min, lon_max = bounds
        return (lat_min <= offer.latitude <= lat_max) and (lon_min <= offer.longitude <= lon_max)

    def _create_session_driver(self):
        src_tag = self.source_filter.replace(",", "_") if self.source_filter else "all"
        profile_dir = f".chrome_profile_details_{self.city_config.slug}_{src_tag}"
        return create_driver(
            headless=self.settings.headless,
            proxy_url=self.settings.proxy_url if self.settings.use_proxy else None,
            user_data_dir=profile_dir,
            page_load_strategy="eager",
            implicitly_wait=0.0,
        )

    @staticmethod
    def _atomic_write_text(path: Path, content: str) -> None:
        tmp_path = path.with_suffix(path.suffix + ".tmp")
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)

    def _save_stats(
        self,
        total_pending: int,
        success_count: int,
        error_count: int,
        closed_skipped_count: int,
        out_of_region_count: int,
        captcha_stopped: bool,
    ) -> None:
        stats = {
            "city": self.city_config.slug,
            "source_filter": self.source_filter,
            "total_pending": total_pending,
            "success": success_count,
            "errors": error_count,
            "closed_skipped": closed_skipped_count,
            "out_of_region_filtered": out_of_region_count,
            "captcha_stopped": captcha_stopped,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        self._atomic_write_text(self.stats_file, json.dumps(stats, indent=2, ensure_ascii=False))

    def _handle_captcha_if_needed(self, driver, source: str, url: str) -> Tuple[bool, bool]:
        """
        Проверяет наличие капчи/блокировки и ждёт ручного решения (в оконном режиме).
        Возвращает кортеж (captcha_stopped, captcha_resolved).
        """
        if not _is_captcha_or_block(driver, source):
            return False, False

        if self.settings.headless:
            logger.error(
                f"⛔ Обнаружена капча/блокировка на {source} ({url}) в headless-режиме. "
                f"Останавливаемся с сохранением чекпоинта (без обхода защиты)."
            )
            self.notifier.notify_captcha(
                city=self.city_config.name,
                source=source,
                url=url,
                timeout_sec=0,
                headless=True,
                driver=driver,
            )
            return True, False

        logger.warning(
            "⚠️ Обнаружена капча в интерактивном окне браузера! "
            "Решите её вручную (ожидание до 300 сек)..."
        )
        self.notifier.notify_captcha(
            city=self.city_config.name,
            source=source,
            url=url,
            timeout_sec=300,
            headless=False,
            driver=driver,
        )
        cleared = False
        for _ in range(150):
            if self._stop_requested:
                return False, False
            time.sleep(2)
            if not _is_captcha_or_block(driver, source):
                cleared = True
                break
        if not cleared:
            logger.error("⛔ Капча не решена за 300 сек — останавливаем сбор с чекпоинтом.")
            return True, False

        self.notifier.notify_captcha_resolved(self.city_config.name, source)
        time.sleep(2.0)
        offer_id_part = extract_offer_key(url).split(":", 1)[-1]
        if offer_id_part and offer_id_part not in (driver.current_url or ""):
            driver.get(url)
            time.sleep(1.5)
        return False, True

    def _load_and_extract_avito_offer(
        self,
        driver,
        extractor: BaseExtractor,
        url: str,
        max_reloads: int = AVITO_RELOAD_MAX_RETRIES,
        reload_delay: float = AVITO_RELOAD_DELAY_SEC,
    ) -> Tuple[Optional[RealEstateOffer], bool, Optional[str]]:
        """
        Загружает и извлекает карточку Авито с автоматической перезагрузкой:
        если страница не загрузилась полностью или загрузилась некорректно,
        перезагружает её через 3 секунды, а при повторной неудаче — ещё раз через 3 секунды.
        Возвращает (offer, captcha_stopped, fatal_load_issue).
        """
        best_offer: Optional[RealEstateOffer] = None
        best_score: Tuple[int, int] = (-1, -1)
        last_page_issue: Optional[str] = None
        last_exception: Optional[Exception] = None
        force_get_next = False

        for attempt in range(max_reloads + 1):
            if self._stop_requested:
                break

            try:
                if attempt == 0:
                    driver.get(url)
                    delay = random.uniform(self.settings.delay_min, self.settings.delay_max)
                    time.sleep(delay)
                else:
                    reload_avito_page(driver, url, is_offer_page=True, force_get=force_get_next)
                    time.sleep(max(1.5, min(self.settings.delay_min, 2.0)))
                force_get_next = False
                last_exception = None
            except Exception as exc:
                if is_fatal_driver_error(exc):
                    raise
                last_exception = exc
                force_get_next = True
                if attempt < max_reloads and not self._stop_requested:
                    logger.warning(
                        f"⚠️ [Авито] Ошибка загрузки страницы ({exc}): {url}. "
                        f"Перезагрузка {attempt + 1}/{max_reloads} через {reload_delay:.0f} сек..."
                    )
                    time.sleep(reload_delay)
                    continue
                raise

            captcha_stopped, _ = self._handle_captcha_if_needed(driver, "avito", url)
            if captcha_stopped:
                return None, True, None
            if self._stop_requested:
                break

            pre_issue = diagnose_avito_page_load(driver, url, is_offer_page=True)
            if pre_issue in ("invalid_or_error_url", "page_error_marker", "unexpected_redirect", "driver_state_error"):
                last_page_issue = pre_issue
                force_get_next = pre_issue in ("invalid_or_error_url", "unexpected_redirect", "driver_state_error")
                if attempt < max_reloads and not self._stop_requested:
                    logger.warning(
                        f"⚠️ [Авито] Страница загрузилась некорректно ({pre_issue}): {url}. "
                        f"Перезагрузка {attempt + 1}/{max_reloads} через {reload_delay:.0f} сек..."
                    )
                    time.sleep(reload_delay)
                    continue
                if best_offer is not None:
                    return best_offer, False, None
                return None, False, last_page_issue

            offer = extractor.extract(driver, url)

            captcha_stopped, captcha_resolved = self._handle_captcha_if_needed(driver, "avito", url)
            if captcha_stopped:
                return None, True, None
            if self._stop_requested:
                break
            if captcha_resolved:
                offer = extractor.extract(driver, url)

            if offer is None:
                return None, False, None

            post_issue = diagnose_avito_page_load(driver, url, is_offer_page=True)
            incomplete_issue = diagnose_avito_offer_incomplete(offer)

            if post_issue is None:
                score = (
                    sum(1 for v in (offer.title, offer.price, offer.area_total) if v not in (None, "")),
                    offer.page_specs_count,
                )
                if score > best_score:
                    best_score = score
                    best_offer = offer

            if post_issue is None and incomplete_issue is None:
                if attempt > 0:
                    logger.info(
                        f"✅ [Авито] Страница успешно загрузилась после перезагрузки {attempt}/{max_reloads}: {url}"
                    )
                return offer, False, None

            reason = post_issue or incomplete_issue or "unknown"
            last_page_issue = post_issue
            force_get_next = post_issue in ("invalid_or_error_url", "unexpected_redirect", "driver_state_error")

            if attempt < max_reloads and not self._stop_requested:
                logger.warning(
                    f"⚠️ [Авито] Страница загрузилась неполностью/некорректно ({reason}): {url}. "
                    f"Перезагрузка {attempt + 1}/{max_reloads} через {reload_delay:.0f} сек..."
                )
                time.sleep(reload_delay)
                continue

            logger.warning(
                f"⚠️ [Авито] Страница не загрузилась полностью после {max_reloads} перезагрузок ({reason}): {url}"
            )
            if best_offer is not None:
                return best_offer, False, None
            return None, False, last_page_issue or reason

        if last_exception is not None:
            raise last_exception
        return best_offer, False, last_page_issue

    def collect(
        self,
        limit: Optional[int] = None,
        balanced: bool = False,
        recycle_every: int = 150,
        skip_if_locked: bool = False,
        should_stop: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """Запускает сбор карточек с сохранением в CSV/JSONL, ротацией сессий и сквозным QA-аудитом."""
        pending_links = self.load_pending_links(limit=limit, balanced=balanced)
        if not pending_links:
            logger.info("Все валидные ссылки уже обработаны! Нет новых карточек для сбора.")
            return {
                "status": "no_pending",
                "city": self.city_config.slug,
                "success": 0,
                "errors": 0,
                "closed_skipped": 0,
                "out_of_region": 0,
                "captcha_stopped": False,
            }

        lock_path = self.city_config.output_dir / ".collector.lock"
        lock_file = open(lock_path, "w", encoding="utf-8")
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lock_file.close()
            msg = (
                f"Другой экземпляр DetailsCollector уже работает с {self.city_config.output_dir} "
                f"(блокировка {lock_path.name} защищает от повреждения CSV/JSONL)."
            )
            if skip_if_locked:
                logger.warning("⏭️ %s Пропускаем запуск (skip_if_locked=True).", msg)
                return {
                    "status": "skipped_locked",
                    "city": self.city_config.slug,
                    "lock_path": str(lock_path),
                    "message": msg,
                }
            raise RuntimeError(msg)

        def _handle_sig(sig, frame):
            logger.warning("\nПолучен сигнал остановки. Завершаем текущую карточку и сохраняем прогресс...")
            self._stop_requested = True

        prev_int = None
        prev_term = None
        try:
            if should_stop is None:
                prev_int = signal.signal(signal.SIGINT, _handle_sig)
                prev_term = signal.signal(signal.SIGTERM, _handle_sig)
        except ValueError:
            pass

        fieldnames = list(RealEstateOffer.model_fields.keys())
        write_header = self._ensure_csv_schema_compatible(fieldnames)

        driver = self._create_session_driver()
        success_count = 0
        error_count = 0
        out_of_region_count = 0
        closed_skipped_count = 0
        captcha_stopped = False

        try:
            with (
                open(self.csv_file, "a", encoding="utf-8", newline="") as f_csv,
                open(self.jsonl_file, "a", encoding="utf-8") as f_jsonl,
            ):
                writer = csv.DictWriter(f_csv, fieldnames=fieldnames)
                if write_header:
                    writer.writeheader()
                    f_csv.flush()

                for idx, url in enumerate(pending_links, 1):
                    if self._stop_requested or (should_stop is not None and should_stop()):
                        break

                    if recycle_every > 0 and idx > 1 and (idx - 1) % recycle_every == 0:
                        logger.info(f"🔄 Плановый перезапуск браузера после {idx - 1} карточек...")
                        try:
                            driver.quit()
                        except Exception:
                            pass
                        driver = self._create_session_driver()

                    source = detect_source(url)
                    extractor = self.extractors[source]
                    logger.info(f"[{idx}/{len(pending_links)}] ({source}) {url}")

                    try:
                        if source == "avito":
                            offer, captcha_stopped_now, avito_load_issue = self._load_and_extract_avito_offer(
                                driver, extractor, url, max_reloads=self.avito_max_reloads
                            )
                            if captcha_stopped_now:
                                captcha_stopped = True
                                break
                            if self._stop_requested:
                                break
                            if avito_load_issue:
                                error_count += 1
                                logger.error(
                                    f"Ошибка загрузки карточки Авито ({avito_load_issue}) "
                                    f"после {self.avito_max_reloads} перезагрузок: {url}"
                                )
                                continue
                        else:
                            driver.get(url)
                            delay = random.uniform(self.settings.delay_min, self.settings.delay_max)
                            time.sleep(delay)

                            captcha_stopped_now, _ = self._handle_captcha_if_needed(driver, source, url)
                            if captcha_stopped_now:
                                captcha_stopped = True
                                break
                            if self._stop_requested:
                                break

                            offer = extractor.extract(driver, url)

                        if offer:
                            if offer.area_total is None and offer.page_specs_count == 0 and not self._explicit_city_conflict(offer):
                                closed_skipped_count += 1
                                with open(self.closed_skipped_file, "a", encoding="utf-8") as f_cl:
                                    f_cl.write(json.dumps({"source": source, "offer_id": offer.offer_id, "url": url, "reason": "empty_or_closed"}, ensure_ascii=False) + "\n")
                                logger.info(f"↪️ Пропущено пустое/закрытое объявление: {url}")
                                continue

                            if not self._is_within_region(offer):
                                out_of_region_count += 1
                                with open(self.out_of_region_file, "a", encoding="utf-8") as f_oor:
                                    f_oor.write(json.dumps(offer.to_flat_dict(), ensure_ascii=False) + "\n")
                                logger.info(
                                    f"↪️ Пропущен чужой регион ({offer.address}, "
                                    f"lat={offer.latitude}, lng={offer.longitude})"
                                )
                                continue

                            flat = offer.to_flat_dict()
                            writer.writerow(flat)
                            f_csv.flush()
                            f_jsonl.write(json.dumps(flat, ensure_ascii=False) + "\n")
                            f_jsonl.flush()

                            success_count += 1
                            price_str = f"{offer.price:,.0f}" if offer.price else "N/A"
                            logger.info(
                                f"-> Сохранено: {offer.source}:{offer.offer_id} | {offer.rooms} комн | "
                                f"{price_str} ₽ | {offer.area_total} м² | "
                                f"Полнота: {offer.completeness_score*100:.1f}% "
                                f"({offer.mapped_specs_count}/{offer.page_specs_count} полей, "
                                f"описание: {len(offer.description or '')} симв.)"
                            )
                        else:
                            closed_skipped_count += 1
                            with open(self.closed_skipped_file, "a", encoding="utf-8") as f_cl:
                                f_cl.write(json.dumps({"source": source, "offer_id": extract_offer_key(url).split(":", 1)[1], "url": url, "reason": "closed_404"}, ensure_ascii=False) + "\n")
                            logger.info(f"↪️ Пропущено закрытое/404 объявление: {url}")

                    except Exception as e:
                        logger.error(f"Ошибка парсинга {url}: {e}")
                        error_count += 1
                        if is_fatal_driver_error(e):
                            logger.warning("Пересоздание упавшей сессии Chrome...")
                            try:
                                driver.quit()
                            except Exception:
                                pass
                            driver = self._create_session_driver()
                        else:
                            time.sleep(1.5)

                    if idx % 25 == 0:
                        if self.csv_file.exists():
                            self._save_audit()
                        self._save_stats(
                            len(pending_links),
                            success_count,
                            error_count,
                            closed_skipped_count,
                            out_of_region_count,
                            captcha_stopped,
                        )

        finally:
            if prev_int is not None:
                try:
                    signal.signal(signal.SIGINT, prev_int)
                except ValueError:
                    pass
            if prev_term is not None:
                try:
                    signal.signal(signal.SIGTERM, prev_term)
                except ValueError:
                    pass
            try:
                driver.quit()
            except Exception:
                pass
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
                lock_file.close()
            except Exception:
                pass

        if self.csv_file.exists() and self.csv_file.stat().st_size > 0:
            self._save_audit()

        self._save_stats(
            len(pending_links),
            success_count,
            error_count,
            closed_skipped_count,
            out_of_region_count,
            captcha_stopped,
        )

        summary_text = (
            f"Успешно: {success_count}, Закрытых/404: {closed_skipped_count}, "
            f"Ошибок: {error_count}, Чужой регион: {out_of_region_count}"
            + (" (остановлено по капче)" if captcha_stopped else "")
        )
        self.notifier.notify_finished(self.city_config.name, self.source_filter, summary_text)

        logger.info(
            f"✅ Детальный сбор для {self.city_config.name} завершен! "
            f"Успешно: {success_count}, Закрытых/404: {closed_skipped_count}, Ошибок: {error_count}, "
            f"Чужой регион: {out_of_region_count}. CSV: {self.csv_file}"
        )
        return {
            "status": "completed",
            "city": self.city_config.slug,
            "success": success_count,
            "errors": error_count,
            "closed_skipped": closed_skipped_count,
            "out_of_region": out_of_region_count,
            "captcha_stopped": captcha_stopped,
        }

    def _save_audit(self) -> None:
        """Генерирует и сохраняет сквозной QA-отчет аудита по всему накопленному CSV."""
        try:
            report = AuditInspector.inspect_file(self.csv_file)
            md_content = report.to_markdown()
            self._atomic_write_text(self.audit_report_file, md_content)
            logger.info(
                f"📊 QA-отчет аудита обновлен ({report.total_offers} лотов, "
                f"средняя полнота: {report.avg_completeness*100:.1f}%): {self.audit_report_file}"
            )
        except Exception as e:
            logger.error(f"Не удалось сформировать QA-отчет аудита: {e}")


def _validate_source_arg(value: str) -> str:
    allowed = {"all", "yandex", "avito", "cian"}
    parts = [p.strip().lower() for p in value.split(",") if p.strip()]
    if not parts or any(p not in allowed for p in parts):
        raise argparse.ArgumentTypeError(
            f"Недопустимый источник '{value}'. Разрешены: all, yandex, avito, cian или список через запятую."
        )
    return ",".join(parts)


def main():
    parser = argparse.ArgumentParser(description="Сбор детальной информации об объектах недвижимости")
    parser.add_argument("--city", choices=list(CITIES_CONFIG.keys()), default="moscow", help="Целевой город")
    parser.add_argument("--limit", type=int, default=None, help="Лимит карточек для сбора (None = все)")
    parser.add_argument(
        "--source",
        type=_validate_source_arg,
        default="all",
        help="Фильтр источника (all, yandex, avito, cian или yandex,avito)",
    )
    parser.add_argument("--balanced", action="store_true", help="Равномерно перемешать источники (Яндекс/Авито/Циан)")
    parser.add_argument("--headless", action=argparse.BooleanOptionalAction, default=True, help="Фоновый/оконный режим")
    parser.add_argument("--strict-region", action=argparse.BooleanOptionalAction, default=True, help="Фильтр чужих регионов")
    parser.add_argument("--recycle-every", type=int, default=150, help="Перезапуск браузера каждые N карточек")
    parser.add_argument("--delay-min", type=float, default=1.5, help="Минимальная пауза между запросами (сек)")
    parser.add_argument("--delay-max", type=float, default=3.2, help="Максимальная пауза между запросами (сек)")
    parser.add_argument("--proxy", type=str, default=None, help="URL прокси (например, http://user:pass@host:port)")
    parser.add_argument(
        "--skip-if-locked",
        action="store_true",
        help="Корректно пропустить запуск без ошибки, если .collector.lock уже занят другим процессом",
    )
    parser.add_argument(
        "--avito-max-reloads",
        type=int,
        default=AVITO_RELOAD_MAX_RETRIES,
        help="Максимум перезагрузок страницы Авито с паузой 3 сек при неполной/ошибочной загрузке",
    )

    args = parser.parse_args()

    city_cfg = CITIES_CONFIG[args.city]
    settings = ParserSettings(
        headless=args.headless,
        delay_min=args.delay_min,
        delay_max=args.delay_max,
        use_proxy=bool(args.proxy),
        proxy_url=args.proxy,
    )

    collector = DetailsCollector(
        city_cfg,
        settings=settings,
        source_filter=args.source,
        strict_region=args.strict_region,
        avito_max_reloads=args.avito_max_reloads,
    )
    collector.collect(
        limit=args.limit,
        balanced=args.balanced,
        recycle_every=args.recycle_every,
        skip_if_locked=args.skip_if_locked,
    )


if __name__ == "__main__":
    main()
