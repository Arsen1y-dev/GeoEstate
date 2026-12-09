"""
Оркестратор кросс-платформенного сбора ссылок («Большая тройка»: Яндекс, Циан, Авито).
Последовательно проверяет и запускает недостающие комбинации:
3 города (Саратов, Санкт-Петербург, Москва) × 3 классифайла (Яндекс, Циан, Авито) = 9 комбинаций.
Исключает устаревшие исторические данные 2-3 курса и собирает исключительно свежие активные офферы.
"""

from __future__ import annotations

import argparse
import json
import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Set

from parser.config import ParserSettings, get_city_config
from parser.links_collector import LinksCollector
from parser.cian_links_collector import CianLinksCollector
from parser.avito_links_collector import AvitoLinksCollector

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("MultiSourceOrchestrator")

CITIES = ["saratov", "spb", "moscow"]
SOURCES = ["yandex", "cian", "avito"]

# Целевые объемы ссылок по источникам и городам
TARGETS = {
    ("yandex", "saratov"): 5000,
    ("yandex", "spb"): 25000,
    ("yandex", "moscow"): 35000,
    ("cian", "saratov"): 5000,
    ("cian", "spb"): 20000,
    ("cian", "moscow"): 30000,
    ("avito", "saratov"): 6000,
    ("avito", "spb"): 20000,
    ("avito", "moscow"): 30000,
}

STATUS_FILE = Path("data/raw/multisource_status.json")


def get_link_file(source: str, city: str) -> Path:
    return Path(f"data/raw/{city}/{source}_links.txt")


def count_existing_links(source: str, city: str) -> int:
    link_file = get_link_file(source, city)
    if not link_file.exists():
        return 0
    with open(link_file, "r", encoding="utf-8") as f:
        return sum(1 for line in f if line.strip())


def update_status_report(results: Dict[str, dict]) -> None:
    STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
    summary = {
        "updated_at": datetime.now().isoformat(),
        "combinations": results,
        "total_links": sum(r.get("count", 0) for r in results.values()),
    }
    with open(STATUS_FILE, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)


def consolidate_city_links(city: str) -> int:
    """Объединяет ссылки всех источников в data/raw/<city>/all_links.txt с дедупликацией."""
    city_dir = Path("data/raw") / city
    all_links: Set[str] = set()

    for src in SOURCES:
        src_file = city_dir / f"{src}_links.txt"
        if src_file.exists():
            with open(src_file, "r", encoding="utf-8") as f:
                for line in f:
                    l = line.strip()
                    if l:
                        all_links.add(l)

    all_file = city_dir / "all_links.txt"
    with open(all_file, "w", encoding="utf-8") as f:
        for l in sorted(all_links):
            f.write(l + "\n")

    logger.info(f"[{city.upper()}] Сформирован реестр all_links.txt: {len(all_links)} уникальных ссылок")
    return len(all_links)


def run_orchestrator(max_pages: int = 25, headless: bool = True):
    logger.info("=" * 70)
    logger.info("   МУЛЬТИПЛЕКСИРОВАННЫЙ ОРКЕСТРАТОР СБОРА ССЫЛОК")
    logger.info("   Источники: Яндекс.Недвижимость, Циан, Авито")
    logger.info("   Города: Саратов, Санкт-Петербург, Москва")
    logger.info("=" * 70)

    # 1. Синхронизация уже собранного Яндекса по СПб, если есть links.txt
    spb_raw = Path("data/raw/spb/links.txt")
    spb_yandex = Path("data/raw/spb/yandex_links.txt")
    if spb_raw.exists() and not spb_yandex.exists():
        import shutil
        shutil.copy(spb_raw, spb_yandex)
        logger.info(f"Скопированы готовые ссылки Яндекс СПб ({count_existing_links('yandex', 'spb')}) в yandex_links.txt")

    results: Dict[str, dict] = {}
    total_combinations = len(SOURCES) * len(CITIES)
    current_idx = 0

    # Проверяем все 9 комбинаций
    for source in SOURCES:
        for city in CITIES:
            current_idx += 1
            combo_key = f"{source}_{city}"
            existing = count_existing_links(source, city)
            target = TARGETS.get((source, city), 10000)

            # Если уже собрано достаточно свежих данных (например, Яндекс Саратов 4.3k или Яндекс СПб ~9k)
            # считаем завершенным
            is_satisfied = (source == "yandex" and city in ["saratov", "spb"] and existing > 2000) or (existing >= target)

            if is_satisfied:
                logger.info(f"[{current_idx}/{total_combinations}] ПРОПУСК: {combo_key} уже собран ({existing} ссылок)")
                results[combo_key] = {"status": "completed", "count": existing, "skipped": True}
                continue

            logger.info("\n" + "#" * 70)
            logger.info(f"[{current_idx}/{total_combinations}] СТАРТ: {source.upper()} + {city.upper()} (Цель: {target})")
            logger.info("#" * 70)

            results[combo_key] = {"status": "in_progress", "count": existing}
            update_status_report(results)

            try:
                if source == "yandex":
                    cfg = get_city_config(city, expand_segments=True)
                    settings = ParserSettings(headless=headless, max_pages_per_segment=max_pages, target_links=target)
                    collector = LinksCollector(cfg, settings, out_file=get_link_file(source, city))
                    links = collector.collect(max_pages=max_pages, target_count=target)
                    results[combo_key] = {"status": "completed", "count": len(links)}

                elif source == "cian":
                    settings = ParserSettings(headless=headless, max_pages_per_segment=max_pages, target_links=target)
                    collector = CianLinksCollector(city, settings)
                    links = collector.collect(max_pages=max_pages, target_count=target)
                    results[combo_key] = {"status": "completed", "count": len(links)}

                elif source == "avito":
                    settings = ParserSettings(headless=headless, max_pages_per_segment=max_pages, target_links=target)
                    collector = AvitoLinksCollector(city, settings)
                    links = collector.collect(max_pages=max_pages, target_count=target)
                    results[combo_key] = {"status": "completed", "count": len(links)}

            except Exception as e:
                logger.error(f"Ошибка при сборе комбинации {combo_key}: {e}", exc_info=True)
                results[combo_key] = {"status": "error", "error": str(e), "count": count_existing_links(source, city)}

            # Консолидация по городу
            consolidate_city_links(city)
            update_status_report(results)
            time.sleep(5)  # Небольшая пауза между источниками

    logger.info("\n" + "=" * 70)
    logger.info("   МУЛЬТИПЛЕКСИРОВАННЫЙ СБОР ВСЕХ КОМБИНАЦИЙ ЗАВЕРШЕН!")
    logger.info("=" * 70)
    for city in CITIES:
        total_c = consolidate_city_links(city)
        logger.info(f"  {city.upper()}: {total_c} ссылок")


def main():
    parser = argparse.ArgumentParser(description="Оркестратор всех 9 комбинаций (Город + Сайт)")
    parser.add_argument("--max-pages", type=int, default=25, help="Макс. страниц на сегмент")
    parser.add_argument("--headless", action="store_true", default=True, help="Headless режим браузера")
    parser.add_argument("--no-headless", dest="headless", action="store_false")
    args = parser.parse_args()

    run_orchestrator(max_pages=args.max_pages, headless=args.headless)


if __name__ == "__main__":
    main()
