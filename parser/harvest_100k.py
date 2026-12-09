"""
Скрипт полномасштабного добора базы до 100 000+ уникальных ссылок.
Задействует:
1. Циан с разблокированными региональными cookies (Саратов 4969, СПб 2, Москва 1).
2. Яндекс.Недвижимость с сеткой по 260 станциям метро Москвы и 70 станциям СПб.
3. Авито с плотной сеткой ценовых квантилей (шаг 1-1.5 млн руб).
Отслеживает глобальный прогресс дедуплицированных ссылок до достижения 100 000+.
"""

from __future__ import annotations

import argparse
import json
import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, Set

from parser.config import ParserSettings, get_city_config
from parser.links_collector import LinksCollector
from parser.cian_links_collector import CianLinksCollector
from parser.avito_links_collector import AvitoLinksCollector

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("Harvest100K")

STATUS_FILE = Path("data/raw/multisource_status.json")
GLOBAL_TARGET = 100000


def get_current_totals() -> Dict[str, dict]:
    """Считает текущее количество ссылок по всем файлам."""
    totals = {}
    for city in ["moscow", "spb", "saratov"]:
        city_dir = Path("data/raw") / city
        y_f = city_dir / "yandex_links.txt"
        a_f = city_dir / "avito_links.txt"
        c_f = city_dir / "cian_links.txt"
        
        y_links = set(y_f.read_text().splitlines()) if y_f.exists() else set()
        a_links = set(a_f.read_text().splitlines()) if a_f.exists() else set()
        c_links = set(c_f.read_text().splitlines()) if c_f.exists() else set()
        
        y_links = {l.strip() for l in y_links if l.strip()}
        a_links = {l.strip() for l in a_links if l.strip()}
        c_links = {l.strip() for l in c_links if l.strip()}
        
        all_city = y_links | a_links | c_links
        # обновляем all_links.txt
        all_f = city_dir / "all_links.txt"
        with open(all_f, "w", encoding="utf-8") as f:
            for l in sorted(all_city):
                f.write(l + "\n")
                
        totals[city] = {
            "yandex": len(y_links),
            "avito": len(a_links),
            "cian": len(c_links),
            "unique": len(all_city)
        }
    return totals


def get_global_unique_count() -> int:
    totals = get_current_totals()
    return sum(v["unique"] for v in totals.values())


def log_progress(stage_name: str):
    totals = get_current_totals()
    total_unique = sum(v["unique"] for v in totals.values())
    pct = total_unique / GLOBAL_TARGET * 100
    logger.info("=" * 70)
    logger.info(f"[{stage_name}] ТЕКУЩИЙ ПРОГРЕСС: {total_unique:,} / {GLOBAL_TARGET:,} ссылок ({pct:.1f}%)")
    for c, v in totals.items():
        logger.info(f"  {c.upper():8s} -> Всего: {v['unique']:,} (Яндекс: {v['yandex']:,}, Авито: {v['avito']:,}, Циан: {v['cian']:,})")
    logger.info("=" * 70)
    
    summary = {
        "updated_at": datetime.now().isoformat(),
        "totals": totals,
        "total_unique": total_unique,
        "target": GLOBAL_TARGET,
        "progress_pct": round(pct, 2)
    }
    with open(STATUS_FILE, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    return total_unique


def run_harvest(max_pages: int = 25, headless: bool = True):
    log_progress("СТАРТ")

    # =========================================================================
    # ФАЗА 1: ЦИАН (Москва, Санкт-Петербург, Саратов)
    # =========================================================================
    logger.info("\n>>> ФАЗА 1: МАССОВЫЙ СБОР ЦИАН С РЕГИОНАЛЬНЫМИ COOKIES <<<")
    for city, target in [("saratov", 3000), ("spb", 20000), ("moscow", 35000)]:
        if get_global_unique_count() >= GLOBAL_TARGET:
            logger.info("🎯 Глобальная цель 100 000+ ссылок достигнута!")
            break
        try:
            logger.info(f"\n--- Запуск CIAN {city.upper()} (цель: {target}) ---")
            settings = ParserSettings(headless=headless, max_pages_per_segment=max_pages, target_links=target)
            collector = CianLinksCollector(city, settings)
            collector.collect(max_pages=max_pages, target_count=target)
            log_progress(f"CIAN {city.upper()}")
        except Exception as e:
            logger.error(f"Ошибка CIAN {city}: {e}", exc_info=True)

    # =========================================================================
    # ФАЗА 2: ЯНДЕКС.НЕДВИЖИМОСТЬ ПО СЕТКЕ СТАНЦИЙ МЕТРО
    # =========================================================================
    if get_global_unique_count() < GLOBAL_TARGET:
        logger.info("\n>>> ФАЗА 2: СБОР ЯНДЕКС.НЕДВИЖИМОСТИ ПО СТАНЦИЯМ МЕТРО <<<")
        for city, target in [("spb", 25000), ("moscow", 45000)]:
            if get_global_unique_count() >= GLOBAL_TARGET:
                logger.info("🎯 Глобальная цель 100 000+ ссылок достигнута!")
                break
            try:
                logger.info(f"\n--- Запуск YANDEX METRO {city.upper()} (цель: {target}) ---")
                cfg = get_city_config(city, expand_segments=True)
                settings = ParserSettings(headless=headless, max_pages_per_segment=max_pages, target_links=target)
                collector = LinksCollector(cfg, settings, out_file=Path(f"data/raw/{city}/yandex_links.txt"))
                collector.collect(max_pages=max_pages, target_count=target)
                log_progress(f"YANDEX METRO {city.upper()}")
            except Exception as e:
                logger.error(f"Ошибка Yandex Metro {city}: {e}", exc_info=True)

    # =========================================================================
    # ФАЗА 3: АВИТО ПО ПЛОТНЫМ ЦЕНОВЫМ КВАНТИЛЯМ
    # =========================================================================
    if get_global_unique_count() < GLOBAL_TARGET:
        logger.info("\n>>> ФАЗА 3: СБОР АВИТО ПО УЗКИМ ЦЕНОВЫМ КВАНТИЛЯМ <<<")
        for city, target in [("saratov", 3000), ("spb", 15000), ("moscow", 30000)]:
            if get_global_unique_count() >= GLOBAL_TARGET:
                logger.info("🎯 Глобальная цель 100 000+ ссылок достигнута!")
                break
            try:
                logger.info(f"\n--- Запуск AVITO QUANTILE {city.upper()} (цель: {target}) ---")
                settings = ParserSettings(headless=headless, max_pages_per_segment=max_pages, target_links=target)
                collector = AvitoLinksCollector(city, settings)
                collector.collect(max_pages=max_pages, target_count=target)
                log_progress(f"AVITO QUANTILE {city.upper()}")
            except Exception as e:
                logger.error(f"Ошибка Avito {city}: {e}", exc_info=True)

    final_unique = log_progress("ФИНАЛ")
    logger.info(f"\n🎉 МАССИВНЫЙ СБОР ЗАВЕРШЕН! Собрано {final_unique:,} уникальных активных объявлений!")


def main():
    parser = argparse.ArgumentParser(description="Масштабный сбор 100 000+ ссылок")
    parser.add_argument("--max-pages", type=int, default=25)
    parser.add_argument("--headless", action="store_true", default=True)
    args = parser.parse_args()

    run_harvest(max_pages=args.max_pages, headless=args.headless)


if __name__ == "__main__":
    main()
