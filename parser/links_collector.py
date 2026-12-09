"""
Масштабный сборщик ссылок на объявления Яндекс.Недвижимости.
Поддерживает:
- Расширенную матрицу поисковых сегментов (округа, районы, комнатность, ценовые квантили)
- Профиль браузера для сохранения авторизации и прохождения SmartCaptcha
- Двойное извлечение ссылок (DOM XPath + PageSource RegEx) для максимальной полноты
- Грамотную пагинацию с поддержкой GET-параметров (&page=X / ?page=X)
- Автосохранение прогресса, дедупликацию и безопасную остановку по Ctrl+C
- CLI аргументы для запуска сбора по городам (--city moscow/spb/saratov/all)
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
from typing import Set

from selenium.webdriver.common.by import By

from parser.chrome_driver import create_driver
from parser.config import CityConfig, ParserSettings, get_city_config

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("LinksCollector")


class LinksCollector:
    def __init__(
        self,
        city_config: CityConfig,
        settings: ParserSettings | None = None,
        out_file: Path | str | None = None,
    ):
        self.city_config = city_config
        self.settings = settings or ParserSettings()
        self.links_file = Path(out_file) if out_file else (self.city_config.output_dir / "yandex_links.txt")
        self.stats_file = self.city_config.output_dir / "links_stats.json"
        self._stop_requested = False
        self._captcha_aborted = False

    def load_existing_links(self) -> Set[str]:
        if not self.links_file.exists():
            return set()
        with open(self.links_file, "r", encoding="utf-8") as f:
            links = {line.strip() for line in f if line.strip() and "/offer/" in line}
        logger.info(f"[{self.city_config.name}] Загружено {len(links)} ранее сохраненных ссылок")
        return links

    def save_links(self, links: Set[str]) -> None:
        self.links_file.parent.mkdir(parents=True, exist_ok=True)
        with open(self.links_file, "w", encoding="utf-8") as f:
            for link in sorted(links):
                f.write(link + "\n")

    def _build_page_url(self, base_url: str, page: int) -> str:
        """Корректно формирует URL страницы с учетом наличия существующих query-параметров."""
        if page <= 1:
            return base_url
        clean_url = base_url.rstrip("/")
        if "?" in clean_url:
            return f"{clean_url}&page={page}"
        return f"{clean_url}/?page={page}"

    def _handle_captcha(self, driver) -> bool:
        """Проверяет наличие капчи; в headless-режиме завершается немедленно без ожидания."""
        curr_url = getattr(driver, "current_url", "") or ""
        title = getattr(driver, "title", "") or ""
        page_src = getattr(driver, "page_source", "") or ""
        is_captcha = (
            "showcaptcha" in curr_url.lower()
            or "smartcaptcha" in curr_url.lower()
            or "captcha" in title.lower()
            or "подтвердите, что запросы отправляли вы" in page_src.lower()
        )
        if not is_captcha:
            return False

        if self.settings.headless:
            self._captcha_aborted = True
            logger.error(
                json.dumps(
                    {
                        "event": "headless_captcha_detected",
                        "city": self.city_config.slug,
                        "url": curr_url,
                        "title": title,
                        "action": "fail_fast_skip",
                    },
                    ensure_ascii=False,
                )
            )
            return False

        logger.warning(
            "\n" + "=" * 70 + "\n"
            "⚠️  ОБНАРУЖЕНА КАПЧА ЯНДЕКСА!\n"
            "Пожалуйста, решите капчу в открывшемся окне браузера.\n"
            "Скрипт проверяет статус каждые 2 секунды и продолжит автоматически.\n"
            + "=" * 70
        )

        max_wait = 180  # До 3 минут на решение
        waited = 0
        while waited < max_wait:
            time.sleep(2)
            waited += 2
            cur = (getattr(driver, "current_url", "") or "").lower()
            ttl = (getattr(driver, "title", "") or "").lower()
            if "showcaptcha" not in cur and "smartcaptcha" not in cur and "captcha" not in ttl:
                logger.info("✅ Капча успешно пройдена! Возобновление сбора данных.")
                time.sleep(2)
                return True

        logger.error("Таймаут ожидания решения капчи.")
        return False

    def _extract_offer_links(self, driver) -> Set[str]:
        """Извлекает ссылки на офферы через DOM-элементы и RegEx по исходному коду."""
        found = set()

        # 1. RegEx по page_source (мгновенно находит все офферы, в т.ч. в JSON-LD и скриптах)
        page_src = driver.page_source
        offer_ids = re.findall(r"/offer/(\d{15,22})", page_src)
        for oid in offer_ids:
            found.add(f"https://realty.yandex.ru/offer/{oid}/")

        # 2. Поиск в DOM по тегам <a>
        try:
            elements = driver.find_elements(
                By.XPATH,
                "//li[contains(@class, 'OffersSerpItem')]//a[contains(@href, '/offer/')] | //a[contains(@href, '/offer/')]",
            )
            for el in elements:
                href = el.get_attribute("href")
                if href and "/offer/" in href:
                    clean = href.split("?")[0].rstrip("/") + "/"
                    found.add(clean)
        except Exception:
            pass

        return found

    def collect(self, max_pages: int | None = None, target_count: int | None = None) -> Set[str]:
        pages_limit = max_pages or self.settings.max_pages_per_segment
        target = target_count or self.settings.target_links
        links = self.load_existing_links()
        initial_count = len(links)
        self._stop_requested = False
        self._captcha_aborted = False

        logger.info(
            f"Запуск сбора ссылок для города: {self.city_config.name}\n"
            f"  - Всего сегментов: {len(self.city_config.base_urls)}\n"
            f"  - Лимит страниц на сегмент: {pages_limit}\n"
            f"  - Начальное кол-во ссылок: {initial_count}\n"
            f"  - Целевое кол-во ссылок: {target or 'Без ограничений'}"
        )

        if target and len(links) >= target:
            logger.info(f"Целевое количество {target} ссылок уже достигнуто!")
            return links

        driver = create_driver(
            headless=self.settings.headless,
            proxy_url=self.settings.proxy_url if self.settings.use_proxy else None,
            user_data_dir=self.settings.user_data_dir,
        )

        def signal_handler(sig, frame):
            logger.warning("\nПолучен сигнал прерывания. Сохранение прогресса и корректное закрытие...")
            self._stop_requested = True

        prev_int = None
        try:
            prev_int = signal.signal(signal.SIGINT, signal_handler)
        except ValueError:
            pass

        try:
            for segment_idx, base_url in enumerate(self.city_config.base_urls, 1):
                if self._stop_requested:
                    break

                if target and len(links) >= target:
                    logger.info(f"🎯 Достигнута цель по объему: {len(links)}/{target} ссылок!")
                    break

                logger.info(f"\n[{segment_idx}/{len(self.city_config.base_urls)}] Сегмент: {base_url}")
                empty_pages_in_row = 0

                for page in range(1, pages_limit + 1):
                    if self._stop_requested:
                        break

                    if target and len(links) >= target:
                        break

                    page_url = self._build_page_url(base_url, page)

                    try:
                        driver.get(page_url)
                        time.sleep(random.uniform(self.settings.delay_min, self.settings.delay_max))

                        if self._handle_captcha(driver):
                            # Повторно загружаем страницу после успешного прохождения капчи
                            driver.get(page_url)
                            time.sleep(2)
                        elif self._captcha_aborted:
                            logger.warning(
                                "[%s] Остановка сбора ссылок из-за капчи в headless-режиме (fail-fast).",
                                self.city_config.slug,
                            )
                            self._stop_requested = True
                            break

                        extracted = self._extract_offer_links(driver)
                        new_links = [l for l in extracted if l not in links]

                        for l in new_links:
                            links.add(l)

                        pct_str = f" ({len(links)/target*100:.1f}%)" if target else ""
                        logger.info(
                            f"  Стр. {page}/{pages_limit} -> +{len(new_links)} новых офферов "
                            f"(Всего по {self.city_config.name}: {len(links)}{pct_str})"
                        )

                        if len(new_links) == 0:
                            empty_pages_in_row += 1
                            if empty_pages_in_row >= 2:
                                logger.info("  2 страницы без новых ссылок подряд. Переход к следующему сегменту.")
                                break
                        else:
                            empty_pages_in_row = 0

                        # Периодическое автосохранение после каждой страницы
                        self.save_links(links)

                    except Exception as e:
                        logger.error(f"  Ошибка на странице {page_url}: {e}")
                        time.sleep(3)

        finally:
            if prev_int is not None:
                try:
                    signal.signal(signal.SIGINT, prev_int)
                except ValueError:
                    pass
            self.save_links(links)
            driver.quit()

        new_count = len(links) - initial_count
        logger.info(f"\n=== ИТОГИ СБОРА ПО {self.city_config.name.upper()} ===")
        logger.info(f"Собрано новых ссылок: {new_count}")
        logger.info(f"Всего сохранено в базе: {len(links)}")
        logger.info(f"Файл: {self.links_file}")

        stats = {
            "city": self.city_config.slug,
            "total_links": len(links),
            "new_links_collected": new_count,
            "captcha_stopped": self._captcha_aborted,
            "timestamp": time.time(),
        }
        self.stats_file.parent.mkdir(parents=True, exist_ok=True)
        with open(self.stats_file, "w", encoding="utf-8") as f:
            json.dump(stats, f, ensure_ascii=False, indent=2)

        return links


def main():
    parser = argparse.ArgumentParser(description="Масштабный сбор ссылок Яндекс.Недвижимости (~100 000 ссылок)")
    parser.add_argument(
        "--city",
        type=str,
        default="all",
        choices=["moscow", "spb", "saratov", "all"],
        help="Город для сбора (по умолчанию all: поочередно Москва, СПб, Саратов)",
    )
    parser.add_argument("--target", type=int, default=None, help="Целевое количество ссылок на город")
    parser.add_argument("--max-pages", type=int, default=25, help="Максимальное кол-во страниц на поисковый сегмент")
    parser.add_argument("--headless", action="store_true", help="Запуск в headless режиме")
    parser.add_argument("--delay-min", type=float, default=2.5, help="Минимальная пауза между запросами (сек)")
    parser.add_argument("--delay-max", type=float, default=5.0, help="Максимальная пауза между запросами (сек)")
    args = parser.parse_args()

    city_targets = {
        "moscow": 55000,
        "spb": 35000,
        "saratov": 10000,
    }

    cities_to_run = ["moscow", "spb", "saratov"] if args.city == "all" else [args.city]

    for city_slug in cities_to_run:
        target = args.target or city_targets.get(city_slug, 50000)
        cfg = get_city_config(city_slug, expand_segments=True)
        settings = ParserSettings(
            headless=args.headless,
            max_pages_per_segment=args.max_pages,
            delay_min=args.delay_min,
            delay_max=args.delay_max,
            target_links=target,
        )
        collector = LinksCollector(cfg, settings)
        collector.collect(max_pages=args.max_pages, target_count=target)


if __name__ == "__main__":
    main()
