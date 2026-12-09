"""
Сборщик ссылок на объявления Авито (Avito) по городам (Москва, Санкт-Петербург, Саратов).
Поддерживает:
- Ультра-плотную сетку ценовых квантилей (шаг 250k - 500k руб.)
- Разделение потоков новостроек (novostroyka) и вторички (vtorichka)
- Ортогональное пересечение комнатности, рынка и цен (400+ поисковых сегментов)
- Двухэтапный скролл для триггера lazy-loading карточек (удваивает выгрузку с каждой страницы)
- Поддержку интерактивного режима (headless=False) и авто-паузу при появлении защитного экрана
- Live-синхронизацию с all_links.txt и multisource_status.json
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
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from selenium.webdriver.common.by import By

from parser.chrome_driver import create_driver
from parser.config import ParserSettings
from parser.extractors.avito import (
    AVITO_RELOAD_DELAY_SEC,
    AVITO_RELOAD_MAX_RETRIES,
    diagnose_avito_page_load,
    is_avito_empty_listing_page,
    is_fatal_driver_error,
    reload_avito_page,
)
from parser.telegram_notifier import TelegramNotifier

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("AvitoLinksCollector")

GLOBAL_STATUS_FILE = Path("data/raw/multisource_status.json")
GLOBAL_TARGET = 100000


def generate_dense_prices(city_slug: str) -> List[str]:
    """Генерирует ультра-плотную сетку ценовых квантилей для исчерпывающего охвата."""
    prices = []
    if city_slug == "moscow":
        prices.append("pmax=2500000")
        for p in range(2500000, 5000000, 500000):
            prices.append(f"pmin={p}&pmax={p + 500000}")
        # Самое плотное ядро спроса в Москве: 5 млн - 22 млн (шаг 400 тыс)
        for p in range(5000000, 22000000, 400000):
            prices.append(f"pmin={p}&pmax={p + 400000}")
        # 22 млн - 35 млн (шаг 1 млн)
        for p in range(22000000, 35000000, 1000000):
            prices.append(f"pmin={p}&pmax={p + 1000000}")
        # 35 млн - 60 млн (шаг 2.5 млн)
        for p in range(35000000, 60000000, 2500000):
            prices.append(f"pmin={p}&pmax={p + 2500000}")
        # 60 млн - 120 млн (шаг 10 млн)
        for p in range(60000000, 120000000, 10000000):
            prices.append(f"pmin={p}&pmax={p + 10000000}")
        prices.append("pmin=120000000")
    elif city_slug == "spb":
        prices.append("pmax=2500000")
        for p in range(2500000, 4000000, 300000):
            prices.append(f"pmin={p}&pmax={p + 300000}")
        # Ядро СПб: 4 млн - 16 млн (шаг 400 тыс)
        for p in range(4000000, 16000000, 400000):
            prices.append(f"pmin={p}&pmax={p + 400000}")
        # 16 млн - 28 млн (шаг 1 млн)
        for p in range(16000000, 28000000, 1000000):
            prices.append(f"pmin={p}&pmax={p + 1000000}")
        # 28 млн - 50 млн (шаг 2.5 млн)
        for p in range(28000000, 50000000, 2500000):
            prices.append(f"pmin={p}&pmax={p + 2500000}")
        prices.append("pmin=50000000")
    elif city_slug == "saratov":
        prices.append("pmax=1800000")
        for p in range(1800000, 6000000, 250000):
            prices.append(f"pmin={p}&pmax={p + 250000}")
        for p in range(6000000, 12000000, 500000):
            prices.append(f"pmin={p}&pmax={p + 500000}")
        for p in range(12000000, 22000000, 2000000):
            prices.append(f"pmin={p}&pmax={p + 2000000}")
        prices.append("pmin=22000000")
    return prices


AVITO_CITIES = {
    "moscow": {
        "name": "Москва",
        "slug": "moscow",
        "city_path": "moskva",
        "target": 40000,
    },
    "spb": {
        "name": "Санкт-Петербург",
        "slug": "spb",
        "city_path": "sankt-peterburg",
        "target": 25000,
    },
    "saratov": {
        "name": "Саратов",
        "slug": "saratov",
        "city_path": "saratov",
        "target": 8000,
    },
}

ROOM_CATEGORIES = [
    "studiya",
    "1-komnatnye",
    "2-komnatnye",
    "3-komnatnye",
    "4-i-bolee",
]

MARKET_CATEGORIES = [
    "vtorichka",
    "novostroyka",
]


def generate_avito_segments(city_slug: str) -> List[str]:
    """Строит расширенную ортогональную матрицу поисковых сегментов для Авито (400+ сегментов)."""
    city_cfg = AVITO_CITIES[city_slug]
    c_path = city_cfg["city_path"]
    base = f"https://www.avito.ru/{c_path}/kvartiry/prodam"
    dense_prices = generate_dense_prices(city_slug)
    segments = []

    # 1. По комнатности
    for room in ROOM_CATEGORIES:
        segments.append(f"{base}/{room}")

    # 2. По типам рынка
    for market in MARKET_CATEGORIES:
        segments.append(f"{base}/{market}")

    # 3. Комнатность + тип рынка
    for room in ROOM_CATEGORIES:
        for market in MARKET_CATEGORIES:
            segments.append(f"{base}/{room}/{market}")

    # 4. Ценовые диапазоны для вторички
    for p_param in dense_prices:
        segments.append(f"{base}/vtorichka?{p_param}")

    # 5. Ценовые диапазоны для новостроек
    for p_param in dense_prices:
        segments.append(f"{base}/novostroyka?{p_param}")

    # 6. Комнатность + ценовые диапазоны (для студий, 1к, 2к, 3к)
    for room in ["studiya", "1-komnatnye", "2-komnatnye", "3-komnatnye"]:
        for p_param in dense_prices:
            segments.append(f"{base}/{room}?{p_param}")

    # 7. Базовые ценовые диапазоны
    for p_param in dense_prices:
        segments.append(f"{base}?{p_param}")

    return sorted(list(set(segments)))


def sync_global_multisource_status() -> int:
    """Синхронизирует all_links.txt по всем городам и обновляет multisource_status.json."""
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
        all_f = city_dir / "all_links.txt"
        with open(all_f, "w", encoding="utf-8") as f:
            for l in sorted(all_city):
                f.write(l + "\n")

        totals[city] = {
            "yandex": len(y_links),
            "avito": len(a_links),
            "cian": len(c_links),
            "unique": len(all_city),
        }

    total_unique = sum(v["unique"] for v in totals.values())
    target_val = GLOBAL_TARGET
    if GLOBAL_STATUS_FILE.exists():
        try:
            prev = json.loads(GLOBAL_STATUS_FILE.read_text(encoding="utf-8"))
            target_val = max(target_val, int(prev.get("target") or 0))
        except Exception:
            pass
    pct = total_unique / max(target_val, 1) * 100
    summary = {
        "updated_at": datetime.now().isoformat(),
        "totals": totals,
        "total_unique": total_unique,
        "target": target_val,
        "progress_pct": round(pct, 2),
    }
    tmp_s = GLOBAL_STATUS_FILE.with_suffix(".json.tmp")
    with open(tmp_s, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    tmp_s.replace(GLOBAL_STATUS_FILE)
    return total_unique


class AvitoLinksCollector:
    def __init__(
        self,
        city_slug: str,
        settings: ParserSettings | None = None,
        avito_max_reloads: int = AVITO_RELOAD_MAX_RETRIES,
    ):
        if city_slug not in AVITO_CITIES:
            raise ValueError(f"Неизвестный город {city_slug}. Допустимо: {list(AVITO_CITIES.keys())}")
        self.city_slug = city_slug
        self.city_cfg = AVITO_CITIES[city_slug]
        self.settings = settings or ParserSettings()
        self.avito_max_reloads = max(0, avito_max_reloads)
        self.output_dir = Path("data/raw") / city_slug
        self.links_file = self.output_dir / "avito_links.txt"
        self.stats_file = self.output_dir / "avito_stats.json"
        self._stop_requested = False

    def load_existing_links(self) -> Set[str]:
        if not self.links_file.exists():
            return set()
        with open(self.links_file, "r", encoding="utf-8") as f:
            return {line.strip() for line in f if line.strip() and "avito.ru" in line}

    def save_links(self, links: Set[str]) -> None:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        tmp_f = self.links_file.with_suffix(".txt.tmp")
        with open(tmp_f, "w", encoding="utf-8") as f:
            for l in sorted(links):
                f.write(l + "\n")
        tmp_f.replace(self.links_file)
        sync_global_multisource_status()

    def _handle_captcha(self, driver) -> bool:
        """Проверяет наличие капчи или защитного экрана Авито и ждет решения в окне браузера."""
        try:
            title = driver.title.lower()
            src = driver.page_source.lower()
            curr_url = driver.current_url.lower()

            is_blocked = (
                "blocked" in curr_url
                or "firewall" in title
                or "доступ ограничен" in title
                or "подтвердите, что вы не робот" in src
                or "проверка безопасности" in src
                or "qrator" in src
            )
            if not is_blocked:
                return False

            notifier = TelegramNotifier()
            if self.settings.headless:
                logger.error(
                    f"⛔ Обнаружена капча/блокировка на Авито ({curr_url}) в headless-режиме. "
                    f"Останавливаем сбор с сохранением чекпоинта."
                )
                notifier.notify_captcha(
                    city=self.city_cfg["name"],
                    source="avito",
                    url=curr_url,
                    timeout_sec=0,
                    headless=True,
                    driver=driver,
                )
                self._stop_requested = True
                return False

            logger.warning(
                "\n" + "=" * 70 + "\n"
                "⚠️  ОБНАРУЖЕНА КАПЧА / ЗАЩИТНЫЙ ЭКРАН АВИТО!\n"
                "Окно браузера открыто. Пожалуйста, решите капчу в окне браузера.\n"
                "Скрипт проверяет статус каждые 2 секунды и продолжит автоматически.\n"
                + "=" * 70
            )
            notifier.notify_captcha(
                city=self.city_cfg["name"],
                source="avito",
                url=curr_url,
                timeout_sec=300,
                headless=False,
                driver=driver,
            )

            max_wait = 300
            waited = 0
            while waited < max_wait:
                time.sleep(2)
                waited += 2
                cur_title = driver.title.lower()
                cur_src = driver.page_source.lower()
                cur_url = driver.current_url.lower()
                if (
                    "blocked" not in cur_url
                    and "firewall" not in cur_title
                    and "доступ ограничен" not in cur_title
                    and "подтвердите, что вы не робот" not in cur_src
                ):
                    logger.info("✅ Защитный экран успешно пройден! Продолжаем сбор.")
                    notifier.notify_captcha_resolved(self.city_cfg["name"], "avito")
                    time.sleep(2)
                    return True

            logger.error("Таймаут ожидания решения капчи.")
        except Exception:
            pass
        return False

    def _extract_offer_links(self, driver) -> Set[str]:
        """Извлекает ссылки на объявления с двухэтапным скроллом для lazy-loading."""
        found = set()
        try:
            # 1. Двухэтапная подкрутка страницы для активации lazy-loading картинок и карточек
            driver.execute_script("window.scrollTo(0, document.body.scrollHeight / 2);")
            time.sleep(0.6)
            driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
            time.sleep(0.6)

            # 2. Поиск через регулярные выражения в HTML
            page_src = driver.page_source
            matches = re.findall(r'href=["\'](/[^"\'\s?]+/kvartiry/[^"\'\s?]+_\d{8,16})', page_src)
            for m in matches:
                clean_url = f"https://www.avito.ru{m}"
                found.add(clean_url)

            # 3. Поиск через DOM элементы
            items = driver.find_elements(
                By.XPATH,
                "//div[@data-marker='item']//a[contains(@href, '/kvartiry/')] | //a[@data-marker='item-title']"
            )
            for el in items:
                href = el.get_attribute("href")
                if href and "/kvartiry/" in href:
                    clean = href.split("?")[0].rstrip("/")
                    if re.search(r"_\d{6,}$", clean):
                        found.add(clean)
        except Exception as e:
            logger.debug(f"Ошибка при извлечении ссылок: {e}")
        return found

    def _load_and_extract_page_links(
        self,
        driver,
        page_url: str,
        max_reloads: int = AVITO_RELOAD_MAX_RETRIES,
        reload_delay: float = AVITO_RELOAD_DELAY_SEC,
    ) -> Tuple[Set[str], Optional[str]]:
        """
        Загружает страницу выдачи Авито и извлекает ссылки на объявления.
        Если страница не загрузилась полностью или загрузилась некорректно,
        перезагружает её через 3 секунды, а при повторной неудаче — ещё раз через 3 секунды.
        """
        last_issue: Optional[str] = None
        force_get_next = False

        for attempt in range(max_reloads + 1):
            if self._stop_requested:
                break

            try:
                if attempt == 0:
                    driver.get(page_url)
                    time.sleep(random.uniform(self.settings.delay_min, self.settings.delay_max))
                else:
                    reload_avito_page(driver, page_url, is_offer_page=False, force_get=force_get_next)
                    time.sleep(max(1.5, min(self.settings.delay_min, 2.5)))
                force_get_next = False
            except Exception as exc:
                if is_fatal_driver_error(exc):
                    raise
                force_get_next = True
                if attempt < max_reloads and not self._stop_requested:
                    logger.warning(
                        f"  ⚠️ [Авито] Ошибка загрузки страницы ({exc}): {page_url}. "
                        f"Перезагрузка {attempt + 1}/{max_reloads} через {reload_delay:.0f} сек..."
                    )
                    time.sleep(reload_delay)
                    continue
                raise

            if self._handle_captcha(driver):
                driver.get(page_url)
                time.sleep(2)
            if self._stop_requested:
                return set(), None

            load_issue = diagnose_avito_page_load(driver, page_url, is_offer_page=False)
            if load_issue is None:
                extracted = self._extract_offer_links(driver)
                if extracted:
                    if attempt > 0:
                        logger.info(
                            f"  ✅ [Авито] Страница выдачи загрузилась после перезагрузки "
                            f"{attempt}/{max_reloads} ({len(extracted)} ссылок)"
                        )
                    return extracted, None

                post_issue = diagnose_avito_page_load(driver, page_url, is_offer_page=False)
                if post_issue is None and is_avito_empty_listing_page(driver):
                    return set(), None
                load_issue = post_issue or "no_links_extracted"

            last_issue = load_issue
            force_get_next = load_issue in ("invalid_or_error_url", "unexpected_redirect", "driver_state_error")

            if attempt < max_reloads and not self._stop_requested:
                logger.warning(
                    f"  ⚠️ [Авито] Страница выдачи загрузилась неполностью/некорректно ({load_issue}): {page_url}. "
                    f"Перезагрузка {attempt + 1}/{max_reloads} через {reload_delay:.0f} сек..."
                )
                time.sleep(reload_delay)
                continue

            logger.warning(
                f"  ⚠️ [Авито] Страница выдачи не загрузилась корректно после {max_reloads} перезагрузок "
                f"({load_issue}): {page_url}"
            )
            return set(), last_issue

        return set(), last_issue

    def collect(self, max_pages: int = 25, target_count: int | None = None) -> Set[str]:
        target = target_count or self.city_cfg["target"]
        links = self.load_existing_links()
        initial_count = len(links)
        segments = generate_avito_segments(self.city_slug)

        logger.info(
            f"\n" + "=" * 70 + "\n"
            f"🚀 ЗАПУСК СБОРА АВИТО: {self.city_cfg['name'].upper()}\n"
            f"  - Всего сегментов матрицы: {len(segments)}\n"
            f"  - Лимит страниц на сегмент: {max_pages}\n"
            f"  - Ранее собрано: {initial_count}\n"
            f"  - Целевой объем: {target}\n"
            f"  - Режим браузера: {'Фоновый (Headless)' if self.settings.headless else 'Оконный (Интерактивный)'}\n"
            + "=" * 70
        )

        if len(links) >= target:
            logger.info(f"Целевое количество {target} ссылок уже достигнуто!")
            return links

        profile_dir = "parser/.chrome_profile_avito"
        driver = create_driver(
            headless=self.settings.headless,
            proxy_url=self.settings.proxy_url if self.settings.use_proxy else None,
            user_data_dir=profile_dir,
        )

        def signal_handler(sig, frame):
            logger.warning("\nОстановка по запросу пользователя. Сохранение ссылок...")
            self._stop_requested = True

        signal.signal(signal.SIGINT, signal_handler)

        try:
            for seg_idx, base_url in enumerate(segments, 1):
                if self._stop_requested or len(links) >= target:
                    break

                logger.info(f"\n[АВИТО {self.city_cfg['name']}] [{seg_idx}/{len(segments)}] {base_url}")
                empty_pages_in_row = 0
                duplicate_pages_in_row = 0

                for page in range(1, max_pages + 1):
                    if self._stop_requested or len(links) >= target:
                        break

                    delim = "&" if "?" in base_url else "?"
                    page_url = f"{base_url}{delim}p={page}"

                    try:
                        extracted, load_issue = self._load_and_extract_page_links(
                            driver, page_url, max_reloads=self.avito_max_reloads
                        )
                        if self._stop_requested:
                            break
                        if load_issue:
                            logger.warning(f"  Стр. {page}/{max_pages} пропущена из-за сбоя загрузки ({load_issue})")
                            continue

                        new_links = [l for l in extracted if l not in links]
                        for l in new_links:
                            links.add(l)

                        global_unique = sync_global_multisource_status()
                        logger.info(
                            f"  Стр. {page}/{max_pages} -> +{len(new_links)} новых "
                            f"(Авито {self.city_cfg['name']}: {len(links)}/{target} | 🌐 Всего в БД: {global_unique:,}/100 000)"
                        )

                        if len(extracted) == 0:
                            empty_pages_in_row += 1
                            if empty_pages_in_row >= 2:
                                logger.info("  2 пустые страницы подряд. Следующий сегмент.")
                                break
                        elif len(new_links) == 0:
                            duplicate_pages_in_row += 1
                            if duplicate_pages_in_row >= 3:
                                logger.info("  3 страницы без новых объявлений. Следующий сегмент.")
                                break
                        else:
                            empty_pages_in_row = 0
                            duplicate_pages_in_row = 0

                        self.save_links(links)

                    except Exception as e:
                        logger.error(f"Ошибка на {page_url}: {e}")
                        time.sleep(3)

        finally:
            self.save_links(links)
            driver.quit()

        new_count = len(links) - initial_count
        logger.info(f"\n=== ИТОГИ СБОРА АВИТО ({self.city_cfg['name']}) ===")
        logger.info(f"Собрано новых ссылок: {new_count}")
        logger.info(f"Всего сохранено: {len(links)}")
        logger.info(f"Файл: {self.links_file}")

        stats = {
            "source": "avito",
            "city": self.city_slug,
            "total_links": len(links),
            "new_collected": new_count,
            "timestamp": time.time(),
        }
        with open(self.stats_file, "w", encoding="utf-8") as f:
            json.dump(stats, f, ensure_ascii=False, indent=2)

        return links


def main():
    parser = argparse.ArgumentParser(description="Сборщик ссылок Авито (Avito)")
    parser.add_argument("--city", choices=["moscow", "spb", "saratov", "all"], default="all")
    parser.add_argument("--target", type=int, default=None)
    parser.add_argument("--max-pages", type=int, default=25)
    parser.add_argument("--headless", action="store_true", default=False, help="Запуск в фоновом режиме (по умолчанию окно открыто)")
    parser.add_argument(
        "--avito-max-reloads",
        type=int,
        default=AVITO_RELOAD_MAX_RETRIES,
        help="Максимум перезагрузок страницы Авито с паузой 3 сек при неполной/ошибочной загрузке",
    )
    args = parser.parse_args()

    cities = ["moscow", "spb", "saratov"] if args.city == "all" else [args.city]
    for c in cities:
        collector = AvitoLinksCollector(
            c,
            settings=ParserSettings(headless=args.headless, target_links=args.target, delay_min=2.5, delay_max=4.5),
            avito_max_reloads=args.avito_max_reloads,
        )
        collector.collect(max_pages=args.max_pages, target_count=args.target)
        if sync_global_multisource_status() >= GLOBAL_TARGET:
            logger.info("🎯 Глобальная цель 100 000+ ссылок успешно достигнута!")


if __name__ == "__main__":
    main()
