"""
Восстановление реальных адресов для карточек Яндекса, получивших юридический адрес
('Москва, Садовническая ул., 82, с2') из Schema.org Organization JSON-LD.

Безопасный двухфазный процесс (Zero Data Loss):
1. --build-cache: только чтение существующих JSONL, сопоставление по точным
   5-значным координатам (round(lat, 5), round(lon, 5)) и добор недостающих
   уникальных зданий с Яндекс.Недвижимости (фоллбэк: OSM Nominatim) в кэш
   data/raw/address_fix_cache.json. Не блокирует работающие коллекторы.
2. --apply: под блокировкой fcntl.flock создает полные резервные копии
   details.backup_addrfix_<ts>.{csv,jsonl} и атомарно обновляет поле address
   без удаления ни одной строки.
"""

from __future__ import annotations

import argparse
import csv
import fcntl
import json
import logging
import os
import random
import shutil
import signal
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from parser.audit_inspector import AuditInspector
from parser.chrome_driver import create_driver
from parser.details_collector import _is_captcha_or_block
from parser.extractors.base import BaseExtractor
from parser.extractors.yandex import YandexExtractor
from parser.schema import RealEstateOffer

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("FixAddresses")

BAD_OFFICE_ADDR = "садовническая ул., 82, с2"


def is_office_placeholder(addr: Optional[str]) -> bool:
    """Проверяет, является ли адрес корпоративной заглушкой Яндекса."""
    if not addr:
        return False
    low = addr.strip().lower()
    return BAD_OFFICE_ADDR in low or "садовническая ул., 82с2" in low or "садовническая улица, 82с2" in low


def coord_key(lat: float, lon: float) -> str:
    return f"{round(float(lat), 5):.5f},{round(float(lon), 5):.5f}"


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _atomic_write_jsonl(path: Path, rows: List[Dict]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _atomic_write_csv(path: Path, fieldnames: List[str], rows: List[Dict]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k) for k in fieldnames})
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _reverse_geocode_nominatim(lat: float, lon: float) -> Optional[str]:
    """Вежливый резервный reverse geocoding через OpenStreetMap Nominatim."""
    url = (
        f"https://nominatim.openstreetmap.org/reverse?"
        f"{urllib.parse.urlencode({'lat': lat, 'lon': lon, 'format': 'jsonv2', 'accept-language': 'ru'})}"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "DiplomaRealEstateAudit/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8", "ignore"))
        addr = data.get("address") or {}
        city = addr.get("city") or addr.get("town") or addr.get("village") or addr.get("state") or ""
        road = addr.get("road") or addr.get("pedestrian") or addr.get("suburb") or ""
        house = addr.get("house_number") or ""
        parts = [p for p in (city, f"{road}, {house}".strip(", ") if road else "") if p]
        res = ", ".join(parts).strip()
        if res and not is_office_placeholder(res):
            return res
    except Exception as e:
        logger.debug(f"Nominatim fallback ошибка ({lat}, {lon}): {e}")
    return None


def collect_local_and_missing(
    data_root: Path,
    cache_path: Path,
) -> Tuple[Dict[str, str], List[Tuple[str, str, float, float]]]:
    """
    Собирает словарь чистых адресов по 5-значным координатам из всех JSONL
    и список недостающих уникальных координат для добора.
    """
    cache: Dict[str, str] = {}
    if cache_path.exists():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            cache = {}

    sources = [
        data_root / "spb" / "details.jsonl",
        data_root / "spb" / "details_out_of_region.jsonl",
        data_root / "moscow" / "details.jsonl",
        data_root / "saratov" / "details.jsonl",
    ]
    missing_map: Dict[str, Tuple[str, float, float]] = {}

    for src in sources:
        if not src.exists():
            continue
        with open(src, "r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except Exception:
                    continue
                lat, lon = row.get("latitude"), row.get("longitude")
                addr = BaseExtractor.clean_text(row.get("address"))
                if not lat or not lon:
                    continue
                ck = coord_key(float(lat), float(lon))
                if addr and not is_office_placeholder(addr):
                    if ck not in cache:
                        cache[ck] = addr
                elif is_office_placeholder(addr):
                    if ck not in cache and ck not in missing_map and row.get("url"):
                        missing_map[ck] = (row["url"], float(lat), float(lon))

    missing_list = [(ck, url, lat, lon) for ck, (url, lat, lon) in missing_map.items() if ck not in cache]
    return cache, missing_list


def build_cache(data_root: Path, cache_path: Path, limit: Optional[int] = None, recycle_every: int = 150) -> None:
    cache, missing = collect_local_and_missing(data_root, cache_path)
    _atomic_write(cache_path, json.dumps(cache, indent=2, ensure_ascii=False))
    logger.info(
        f"Локальный кэш: {len(cache)} чистых зданий. Осталось добрать уникальных координат: {len(missing)}"
    )
    if not missing:
        return
    if limit:
        missing = missing[:limit]

    stop_req = False

    def _sig(sig, frame):
        nonlocal stop_req
        logger.warning("Получен сигнал остановки, сохраняем кэш адресов...")
        stop_req = True

    prev_int = signal.signal(signal.SIGINT, _sig)
    prev_term = signal.signal(signal.SIGTERM, _sig)

    ext = YandexExtractor("spb", 59.93, 30.31)
    driver = create_driver(
        headless=True,
        user_data_dir=".chrome_profile_addr_fix",
        page_load_strategy="eager",
        implicitly_wait=0.0,
    )

    resolved = 0
    try:
        for idx, (ck, url, lat, lon) in enumerate(missing, 1):
            if stop_req:
                break
            if recycle_every > 0 and idx > 1 and (idx - 1) % recycle_every == 0:
                logger.info(f"🔄 Перезапуск браузера после {idx - 1} адресов...")
                try:
                    driver.quit()
                except Exception:
                    pass
                driver = create_driver(
                    headless=True,
                    user_data_dir=".chrome_profile_addr_fix",
                    page_load_strategy="eager",
                    implicitly_wait=0.0,
                )

            addr: Optional[str] = None
            try:
                driver.get(url)
                time.sleep(random.uniform(0.35, 0.7))
                if _is_captcha_or_block(driver, "yandex"):
                    logger.error(f"⛔ Обнаружена капча Яндекса на {url}. Останавливаем сбор кэша.")
                    break

                ext.wait_for_any_xpath(
                    driver,
                    ["//*[contains(@class, 'CardLocation__addressItem')]", "//h1"],
                    timeout=5.5,
                )
                curr_url = (driver.current_url or "").lower()
                if "/offer/" in curr_url:
                    dom_addr = driver.execute_script("""
                        const el = document.querySelector('[class*="CardLocation__addressWrapper"] [class*="CardLocation__addressItem"]:not([class*="MetroWithTime"])');
                        return el ? (el.innerText || '').replace(/\\u00a0/g, ' ').replace(/\\s+/g, ' ').trim() : '';
                    """)
                    dom_addr = BaseExtractor.clean_text(dom_addr)
                    if dom_addr and not is_office_placeholder(dom_addr):
                        addr = dom_addr
                    else:
                        jld, _ = ext.parse_json_ld(driver)
                        j_addr = BaseExtractor.clean_text(jld.get("address"))
                        if j_addr and not is_office_placeholder(j_addr):
                            addr = j_addr
            except Exception as e:
                logger.debug(f"Ошибка Chrome на {url}: {e}")

            if not addr:
                time.sleep(1.1)
                addr = _reverse_geocode_nominatim(lat, lon)

            if addr and not is_office_placeholder(addr):
                cache[ck] = addr
                resolved += 1
                if idx <= 10 or idx % 25 == 0:
                    logger.info(f"[{idx}/{len(missing)}] {ck} -> {addr}")
            else:
                logger.warning(f"[{idx}/{len(missing)}] Не удалось определить адрес для {ck} ({url})")

            if idx % 25 == 0:
                _atomic_write(cache_path, json.dumps(cache, indent=2, ensure_ascii=False))
    finally:
        signal.signal(signal.SIGINT, prev_int)
        signal.signal(signal.SIGTERM, prev_term)
        try:
            driver.quit()
        except Exception:
            pass
        _atomic_write(cache_path, json.dumps(cache, indent=2, ensure_ascii=False))

    logger.info(f"✅ Пополнение кэша завершено: +{resolved} новых адресов (всего в кэше: {len(cache)}).")


def apply_cache(data_root: Path, cache_path: Path, cities: List[str]) -> None:
    if not cache_path.exists():
        raise FileNotFoundError(f"Файл кэша не найден: {cache_path}")
    cache: Dict[str, str] = json.loads(cache_path.read_text(encoding="utf-8"))
    fieldnames = list(RealEstateOffer.model_fields.keys())
    ts = time.strftime("%Y%m%d_%H%M%S")

    for city in cities:
        city_dir = data_root / city
        jsonl_p = city_dir / "details.jsonl"
        csv_p = city_dir / "details.csv"
        oor_p = city_dir / "details_out_of_region.jsonl"
        if not jsonl_p.exists() or not csv_p.exists():
            continue

        lock_p = city_dir / ".collector.lock"
        lock_f = open(lock_p, "w", encoding="utf-8")
        try:
            fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lock_f.close()
            raise RuntimeError(
                f"Нельзя обновить {city_dir}: активен процесс DetailsCollector ({lock_p.name}). "
                f"Остановите коллектор на время --apply."
            )

        try:
            rows = [json.loads(line) for line in jsonl_p.read_text(encoding="utf-8").splitlines() if line.strip()]
            fixed_count = 0
            still_bad = 0
            for row in rows:
                if is_office_placeholder(row.get("address")):
                    lat, lon = row.get("latitude"), row.get("longitude")
                    if lat and lon:
                        new_addr = cache.get(coord_key(float(lat), float(lon)))
                        if new_addr and not is_office_placeholder(new_addr):
                            row["address"] = new_addr
                            fixed_count += 1
                        else:
                            still_bad += 1
                    else:
                        still_bad += 1
                # Чистка единичного случая района вместо метро (SPb ранний батч)
                metro = (row.get("metro_station") or "").strip().lower()
                if metro.startswith(("р-н ", "район ", "округ ")):
                    row["metro_station"] = None
                    row["metro_time_min"] = None
                    row["metro_transport_type"] = None

            if fixed_count > 0 or city == "spb":
                shutil.copy2(csv_p, city_dir / f"details.backup_addrfix_{ts}.csv")
                shutil.copy2(jsonl_p, city_dir / f"details.backup_addrfix_{ts}.jsonl")
                _atomic_write_jsonl(jsonl_p, rows)
                _atomic_write_csv(csv_p, fieldnames, rows)

                rep = AuditInspector.inspect_file(csv_p)
                _atomic_write(city_dir / "details_audit_report.md", rep.to_markdown())
                logger.info(
                    f"✅ [{city}] Обновлено адресов: {fixed_count}, осталось незаменённых: {still_bad}, "
                    f"всего строк сохранено: {len(rows)} (бэкап: *addrfix_{ts}*)."
                )
            else:
                logger.info(f"[{city}] Исправления не требуются (0 заглушек).")

            if oor_p.exists():
                oor_rows = [json.loads(line) for line in oor_p.read_text(encoding="utf-8").splitlines() if line.strip()]
                oor_fixed = 0
                for row in oor_rows:
                    if is_office_placeholder(row.get("address")) and row.get("latitude") and row.get("longitude"):
                        new_addr = cache.get(coord_key(float(row["latitude"]), float(row["longitude"])))
                        if new_addr and not is_office_placeholder(new_addr):
                            row["address"] = new_addr
                            oor_fixed += 1
                if oor_fixed > 0:
                    shutil.copy2(oor_p, city_dir / f"details_out_of_region.backup_addrfix_{ts}.jsonl")
                    _atomic_write_jsonl(oor_p, oor_rows)
                    logger.info(f"✅ [{city}] В out_of_region обновлено адресов: {oor_fixed}/{len(oor_rows)}.")
        finally:
            try:
                fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)
                lock_f.close()
            except Exception:
                pass


def main():
    p = argparse.ArgumentParser(description="Восстановление адресов для записей с заглушкой Садовническая 82с2")
    p.add_argument("--build-cache", action="store_true", help="Собрать кэш реальных адресов без изменения CSV/JSONL")
    p.add_argument("--apply", action="store_true", help="Применить кэш с бэкапами к CSV/JSONL")
    p.add_argument("--cities", nargs="+", default=["spb", "moscow"], help="Города для --apply")
    p.add_argument("--limit", type=int, default=None, help="Лимит обращений к сайту при --build-cache")
    p.add_argument("--recycle-every", type=int, default=150, help="Перезапуск Chrome каждые N URL")
    args = p.parse_args()

    data_root = Path("data/raw")
    cache_path = data_root / "address_fix_cache.json"

    if args.build_cache:
        build_cache(data_root, cache_path, limit=args.limit, recycle_every=args.recycle_every)
    if args.apply:
        apply_cache(data_root, cache_path, args.cities)
    if not args.build_cache and not args.apply:
        _, missing = collect_local_and_missing(data_root, cache_path)
        logger.info(f"Недостающих уникальных координат для добора: {len(missing)}. Передайте --build-cache и/или --apply.")


if __name__ == "__main__":
    main()
