"""
Сборщик ссылок на объявления Циан (CIAN) по городам (Москва, Санкт-Петербург, Саратов).
Поддерживает ортогональную матрицу сегментов (комнатность, рынок новостройка/вторичка, ценовые срезы)
и сохранение ссылок в data/raw/<city>/cian_links.txt.
"""

from __future__ import annotations

import argparse
import json
import logging
import random
import re
import signal
import sys
import time
from pathlib import Path
from typing import Dict, List, Set

from selenium.webdriver.common.by import By

from parser.chrome_driver import create_driver
from parser.config import ParserSettings
from parser.telegram_notifier import TelegramNotifier

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("CianLinksCollector")


CIAN_CITIES = {
    "moscow": {
        "name": "Москва",
        "slug": "moscow",
        "region_id": 1,
        "base_url": "https://www.cian.ru/cat.php?deal_type=sale&engine_version=2&offer_type=flat&region=1",
        "target": 35000,
        "prices": [
            "maxprice=8000000",
            "minprice=8000000&maxprice=12000000",
            "minprice=12000000&maxprice=16000000",
            "minprice=16000000&maxprice=22000000",
            "minprice=22000000&maxprice=30000000",
            "minprice=30000000&maxprice=45000000",
            "minprice=45000000&maxprice=75000000",
            "minprice=75000000&maxprice=150000000",
            "minprice=150000000",
        ],
    },
    "spb": {
        "name": "Санкт-Петербург",
        "slug": "spb",
        "region_id": 2,
        "base_url": "https://www.cian.ru/cat.php?deal_type=sale&engine_version=2&offer_type=flat&region=2",
        "target": 25000,
        "prices": [
            "maxprice=5000000",
            "minprice=5000000&maxprice=7500000",
            "minprice=7500000&maxprice=10000000",
            "minprice=10000000&maxprice=14000000",
            "minprice=14000000&maxprice=20000000",
            "minprice=20000000&maxprice=30000000",
            "minprice=30000000",
        ],
    },
    "saratov": {
        "name": "Саратов",
        "slug": "saratov",
        "region_id": 4969,
        "base_url": "https://www.cian.ru/cat.php?deal_type=sale&engine_version=2&offer_type=flat&region=4969",
        "target": 5000,
        "prices": [
            "maxprice=2500000",
            "minprice=2500000&maxprice=3500000",
            "minprice=3500000&maxprice=4500000",
            "minprice=4500000&maxprice=6000000",
            "minprice=6000000&maxprice=8500000",
            "minprice=8500000",
        ],
    },
}

ROOM_FILTERS = [
    ("studiya", "room9=1"),
    ("1-room", "room1=1"),
    ("2-room", "room2=1"),
    ("3-room", "room3=1"),
    ("4-plus", "room4=1&room5=1"),
]

MARKET_FILTERS = [
    ("vtorichka", "object_type[0]=2"),
    ("novostroyka", "object_type[0]=1"),
]


def generate_cian_segments(city_slug: str) -> List[str]:
    """Строит сегменты поисковых запросов для Циан."""
    city_cfg = CIAN_CITIES[city_slug]
    base = city_cfg["base_url"]
    segments = []

    # 1. По комнатности и типам рынка
    for _, r_param in ROOM_FILTERS:
        for _, m_param in MARKET_FILTERS:
            segments.append(f"{base}&{r_param}&{m_param}")

    # 2. По ценовым диапазонам для комнатности
    for _, r_param in ROOM_FILTERS:
        for p_param in city_cfg["prices"]:
            segments.append(f"{base}&{r_param}&{p_param}")

    # 3. По ценовым диапазонам для типов рынка
    for _, m_param in MARKET_FILTERS:
        for p_param in city_cfg["prices"]:
            segments.append(f"{base}&{m_param}&{p_param}")

    return sorted(list(set(segments)))


class CianLinksCollector:
    def __init__(self, city_slug: str, settings: ParserSettings | None = None):
        if city_slug not in CIAN_CITIES:
            raise ValueError(f"Неизвестный город {city_slug}. Допустимо: {list(CIAN_CITIES.keys())}")
        self.city_slug = city_slug
        self.city_cfg = CIAN_CITIES[city_slug]
        self.settings = settings or ParserSettings()
        self.output_dir = Path("data/raw") / city_slug
        self.links_file = self.output_dir / "cian_links.txt"
        self.stats_file = self.output_dir / "cian_stats.json"
        self._stop_requested = False

    def load_existing_links(self) -> Set[str]:
        if not self.links_file.exists():
            return set()
        with open(self.links_file, "r", encoding="utf-8") as f:
            return {line.strip() for line in f if line.strip() and "/sale/flat/" in line}

    def save_links(self, links: Set[str]) -> None:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        tmp_f = self.links_file.with_suffix(".txt.tmp")
        with open(tmp_f, "w", encoding="utf-8") as f:
            for l in sorted(links):
                f.write(l + "\n")
        tmp_f.replace(self.links_file)

        all_f = self.output_dir / "all_links.txt"
        existing_all = {l.strip() for l in all_f.read_text(encoding="utf-8").splitlines() if l.strip()} if all_f.exists() else set()
        merged = existing_all | links
        if merged != existing_all or not all_f.exists():
            tmp_all = all_f.with_suffix(".txt.tmp")
            with open(tmp_all, "w", encoding="utf-8") as f:
                for l in sorted(merged):
                    f.write(l + "\n")
            tmp_all.replace(all_f)

    def _extract_offer_links(self, driver) -> Set[str]:
        found = set()
        try:
            page_src = driver.page_source
            offer_ids = re.findall(r"/sale/flat/(\d+)", page_src)
            for oid in offer_ids:
                found.add(f"https://www.cian.ru/sale/flat/{oid}/")

            elements = driver.find_elements(By.XPATH, "//a[contains(@href, '/sale/flat/')]")
            for el in elements:
                href = el.get_attribute("href")
                if href and "/sale/flat/" in href:
                    clean = href.split("?")[0].rstrip("/") + "/"
                    found.add(clean)
        except Exception:
            pass
        return found

    def collect(self, max_pages: int = 25, target_count: int | None = None) -> Set[str]:
        target = target_count or self.city_cfg["target"]
        links = self.load_existing_links()
        initial_count = len(links)
        segments = generate_cian_segments(self.city_slug)

        logger.info(
            f"Запуск сбора ссылок Циан для: {self.city_cfg['name']}\n"
            f"  - Всего сегментов матрицы: {len(segments)}\n"
            f"  - Лимит страниц на сегмент: {max_pages}\n"
            f"  - Ранее собрано: {initial_count}\n"
            f"  - Целевой объем: {target}"
        )

        if len(links) >= target:
            logger.info(f"Целевое количество {target} ссылок уже достигнуто!")
            return links

        profile_dir = f"parser/.chrome_profile_cian_{self.city_slug}"
        driver = create_driver(
            headless=self.settings.headless,
            proxy_url=self.settings.proxy_url if self.settings.use_proxy else None,
            user_data_dir=profile_dir,
        )
        driver.set_page_load_timeout(20)

        # Установка cookies региона для предотвращения редиректа по IP
        region_id = str(self.city_cfg["region_id"])
        try:
            driver.get("https://www.cian.ru/robots.txt")
            time.sleep(1)
            driver.add_cookie({"name": "locationId", "value": region_id, "domain": ".cian.ru"})
            driver.add_cookie({"name": "session_region_id", "value": region_id, "domain": ".cian.ru"})
            driver.add_cookie({"name": "session_main_town_region_id", "value": region_id, "domain": ".cian.ru"})
            logger.info(f"Установлены cookies региона CIAN: {region_id} ({self.city_cfg['name']})")
        except Exception as e:
            logger.warning(f"Не удалось установить cookies региона: {e}")

        def signal_handler(sig, frame):
            logger.warning("\nОстановка по запросу пользователя. Сохранение ссылок...")
            self._stop_requested = True

        signal.signal(signal.SIGINT, signal_handler)

        try:
            for seg_idx, base_url in enumerate(segments, 1):
                if self._stop_requested or len(links) >= target:
                    break

                logger.info(f"\n[ЦИАН {self.city_cfg['name']}] [{seg_idx}/{len(segments)}] {base_url}")
                empty_in_row = 0

                for page in range(1, max_pages + 1):
                    if self._stop_requested or len(links) >= target:
                        break

                    page_url = f"{base_url}&p={page}"

                    try:
                        driver.get(page_url)
                        time.sleep(random.uniform(self.settings.delay_min, self.settings.delay_max))

                        cur_u = (driver.current_url or "").lower()
                        cur_t = (driver.title or "").lower()
                        if "captcha" in cur_u or "xpvnsulc" in cur_u or "captcha" in cur_t or "робот" in cur_t:
                            notifier = TelegramNotifier()
                            notifier.notify_captcha(
                                city=self.city_cfg["name"],
                                source="cian",
                                url=page_url,
                                timeout_sec=0 if self.settings.headless else 300,
                                headless=self.settings.headless,
                                driver=driver,
                            )
                            if self.settings.headless:
                                logger.error("⛔ Капча Циан в headless-режиме — останавливаем сбор с чекпоинтом.")
                                self._stop_requested = True
                                break
                            logger.warning("⚠️ Обнаружена капча Циан в окне браузера. Ожидание решения до 300 сек...")
                            for _ in range(150):
                                time.sleep(2)
                                cu = (driver.current_url or "").lower()
                                ct = (driver.title or "").lower()
                                if "captcha" not in cu and "xpvnsulc" not in cu and "captcha" not in ct and "робот" not in ct:
                                    notifier.notify_captcha_resolved(self.city_cfg["name"], "cian")
                                    time.sleep(2)
                                    break
                            else:
                                logger.error("⛔ Капча Циан не решена за 300 сек.")
                                self._stop_requested = True
                                break

                        extracted = self._extract_offer_links(driver)
                        new_links = [l for l in extracted if l not in links]
                        for l in new_links:
                            links.add(l)

                        logger.info(
                            f"  Стр. {page}/{max_pages} -> +{len(new_links)} офферов "
                            f"(Всего по Циан {self.city_cfg['name']}: {len(links)}/{target})"
                        )

                        if len(new_links) == 0:
                            empty_in_row += 1
                            if empty_in_row >= 2:
                                break
                        else:
                            empty_in_row = 0

                        self.save_links(links)

                    except Exception as e:
                        logger.error(f"Ошибка на {page_url}: {e}")
                        time.sleep(3)

        finally:
            self.save_links(links)
            driver.quit()

        new_count = len(links) - initial_count
        logger.info(f"\n=== ИТОГИ СБОРА ЦИАН ({self.city_cfg['name']}) ===")
        logger.info(f"Собрано новых ссылок: {new_count}")
        logger.info(f"Всего сохранено: {len(links)}")
        logger.info(f"Файл: {self.links_file}")

        stats = {
            "source": "cian",
            "city": self.city_slug,
            "total_links": len(links),
            "new_collected": new_count,
            "timestamp": time.time(),
        }
        with open(self.stats_file, "w", encoding="utf-8") as f:
            json.dump(stats, f, ensure_ascii=False, indent=2)

        return links


def main():
    parser = argparse.ArgumentParser(description="Сборщик ссылок Циан (CIAN)")
    parser.add_argument("--city", choices=["moscow", "spb", "saratov", "all"], default="all")
    parser.add_argument("--target", type=int, default=None)
    parser.add_argument("--max-pages", type=int, default=25)
    parser.add_argument("--headless", action="store_true")
    args = parser.parse_args()

    cities = ["saratov", "spb", "moscow"] if args.city == "all" else [args.city]
    for c in cities:
        collector = CianLinksCollector(
            c,
            settings=ParserSettings(headless=args.headless, target_links=args.target),
        )
        collector.collect(max_pages=args.max_pages, target_count=args.target)


if __name__ == "__main__":
    main()
