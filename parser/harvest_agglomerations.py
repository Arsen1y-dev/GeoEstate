"""
Скрипт добора базы до 100 000+ уникальных ссылок через города-спутники агломераций Яндекс.Недвижимости.
Покрывает:
1. Саратовская агломерация: Энгельс, Балаково
2. Санкт-Петербург (ЛО / агломерация у метро): Мурино, Кудрово, Всеволожск, Гатчина
3. Московская агломерация (МЦД / города-спутники): Химки, Красногорск, Мытищи, Люберцы, Одинцово, Балашиха, Реутов, Видное, Котельники, Долгопрудный

Работает автономно в headless-режиме, не требует капч, автоматически синхронизирует статус в multisource_status.json
и останавливается при достижении 100 000+ уникальных лотов.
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
from typing import Dict, List, Set

from selenium.webdriver.common.by import By

from parser.chrome_driver import create_driver
from parser.config import ParserSettings
from parser.metro_matrix_generator import get_moscow_metro_slugs, get_spb_metro_slugs
from parser.telegram_notifier import TelegramNotifier

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("HarvestAgglomerations")

GLOBAL_STATUS_FILE = Path("data/raw/multisource_status.json")
GLOBAL_TARGET = 100000

ROOM_TYPES = [
    "studiya",
    "odnokomnatnaya",
    "dvuhkomnatnaya",
    "tryohkomnatnaya",
    "4-i-bolee",
]

MARKET_TYPES = [
    "vtorichniy-rynok",
    "novostroyki",
]

SATELLITES_CONFIG = {
    "moscow": {
        "name": "Московская агломерация",
        "satellites": [
            ("ao-centralnyj", "Москва: ЦАО"),
            ("ao-severnyj", "Москва: САО"),
            ("ao-severo-vostochnyj", "Москва: СВАО"),
            ("ao-vostochnyj", "Москва: ВАО"),
            ("ao-yugo-vostochnyj", "Москва: ЮВАО"),
            ("ao-yuzhnyj", "Москва: ЮАО"),
            ("ao-yugo-zapadnyj", "Москва: ЮЗАО"),
            ("ao-zapadnyj", "Москва: ЗАО"),
            ("ao-severo-zapadnyj", "Москва: СЗАО"),
            ("dist-novomoskovskij-okrug-2962", "Новая Москва (НАО)"),
            ("ao-troitskij", "Новая Москва (ТАО)"),
            ("ao-zelenogradskij", "Москва: ЗелАО"),
            ("himki", "Химки"),
            ("krasnogorsk", "Красногорск"),
            ("mytischi", "Мытищи"),
            ("lyubertsy", "Люберцы"),
            ("odintsovo", "Одинцово"),
            ("balashiha", "Балашиха"),
            ("reutov", "Реутов"),
            ("vidnoe", "Видное"),
            ("kotelniki", "Котельники"),
            ("dolgoprudnyj", "Долгопрудный"),
            ("korolev", "Королёв"),
            ("podolsk", "Подольск"),
            ("pushkino", "Пушкино"),
            ("domodedovo", "Домодедово"),
            ("ramenskoe", "Раменское"),
            ("lobnya", "Лобня"),
            ("schelkovo", "Щёлково"),
            ("zhukovskij", "Жуковский"),
            ("elektrostal", "Электросталь"),
            ("noginsk", "Ногинск"),
            ("sergiev-posad", "Сергиев Посад"),
            ("chehov", "Чехов"),
            ("dmitrov", "Дмитров"),
            ("kolomna", "Коломна"),
            ("serpuhov", "Серпухов"),
            ("orehovo-zuevo", "Орехово-Зуево"),
        ],
        "prices": [
            "priceMax=6500000",
            "priceMin=6500000&priceMax=8500000",
            "priceMin=8500000&priceMax=11000000",
            "priceMin=11000000&priceMax=14500000",
            "priceMin=14500000&priceMax=20000000",
            "priceMin=20000000",
        ],
    },
    "spb": {
        "name": "Санкт-Петербург (агломерация и районы)",
        "satellites": [
            ("spb-dist-pushkinskij-193405", "СПб: Пушкинский район / Шушары"),
            ("spb-dist-vasileostrovskij-193394", "СПб: Василеостровский район"),
            ("spb-dist-krasnogvardejskij-193401", "СПб: Красногвардейский район"),
            ("spb-dist-frunzenskij-193408", "СПб: Фрунзенский район"),
            ("spb-dist-petrogradskij-193406", "СПб: Петроградский район"),
            ("spb-dist-tsentralnyj-193409", "СПб: Центральный район"),
            ("spb-dist-kirovskij-193398", "СПб: Кировский район"),
            ("spb-dist-kolpinskij-193399", "СПб: Колпинский район"),
            ("spb-dist-primorskij-193407", "СПб: Приморский район"),
            ("spb-dist-vyborgskij-193395", "СПб: Выборгский район"),
            ("spb-dist-kalininskij-193396", "СПб: Калининский район"),
            ("spb-dist-nevskij-193404", "СПб: Невский район"),
            ("spb-dist-krasnoselskij-193400", "СПб: Красносельский район"),
            ("spb-dist-moskovskij-193403", "СПб: Московский район"),
            ("sertolovo", "Сертолово"),
            ("vyborg", "Выборг"),
            ("sosnovyj-bor", "Сосновый Бор"),
            ("murino", "Мурино"),
            ("kudrovo", "Кудрово"),
            ("vsevolozhsk", "Всеволожск"),
            ("gatchina", "Гатчина"),
        ],
        "prices": [
            "priceMax=4500000",
            "priceMin=4500000&priceMax=6000000",
            "priceMin=6000000&priceMax=8000000",
            "priceMin=8000000&priceMax=11000000",
            "priceMin=11000000&priceMax=16000000",
            "priceMin=16000000",
        ],
    },
    "saratov": {
        "name": "Саратовская агломерация",
        "satellites": [
            ("pugachyov", "Пугачёв"),
            ("rtishtchevo", "Ртищево"),
            ("volsk", "Вольск"),
            ("marks", "Маркс"),
            ("engels", "Энгельс"),
            ("balakovo", "Балаково"),
        ],
        "prices": [
            "priceMax=2500000",
            "priceMin=2500000&priceMax=3500000",
            "priceMin=3500000&priceMax=5000000",
            "priceMin=5000000&priceMax=7500000",
            "priceMin=7500000",
        ],
    },
}


def build_satellite_segments(slug: str, prices: List[str]) -> List[str]:
    """Строит ортогональные сегменты для города-спутника или района."""
    if slug.startswith("dist-") or slug.startswith("ao-"):
        base = f"https://realty.yandex.ru/moskva/kupit/kvartira/{slug}/"
    elif slug.startswith("spb-dist-"):
        clean_slug = slug.replace("spb-", "")
        base = f"https://realty.yandex.ru/sankt-peterburg/kupit/kvartira/{clean_slug}/"
    else:
        base = f"https://realty.yandex.ru/{slug}/kupit/kvartira/"
    segments = [base]

    # 1. По комнатности
    for r in ROOM_TYPES:
        segments.append(f"{base}{r}/")

    # 2. По типам рынка
    for m in MARKET_TYPES:
        segments.append(f"{base}{m}/")

    # 3. Комнатность + тип рынка
    for m in MARKET_TYPES:
        for r in ROOM_TYPES:
            segments.append(f"{base}{m}/{r}/")

    # 4. Ценовые диапазоны
    for p in prices:
        segments.append(f"{base}?{p}")

    # 5. Сортировки
    segments.append(f"{base}?sort=DATE_DESC")
    segments.append(f"{base}?sort=PRICE_ASC")

    return sorted(list(set(segments)))


def sync_global_status(target: int = GLOBAL_TARGET) -> int:
    """Атомарно обновляет all_links.txt по всем городам и перезаписывает multisource_status.json."""
    totals = {}
    for city in ["moscow", "spb", "saratov"]:
        city_dir = Path("data/raw") / city
        y_f = city_dir / "yandex_links.txt"
        a_f = city_dir / "avito_links.txt"
        c_f = city_dir / "cian_links.txt"
        all_f = city_dir / "all_links.txt"

        y_links = {l.strip() for l in y_f.read_text().splitlines() if l.strip()} if y_f.exists() else set()
        a_links = {l.strip() for l in a_f.read_text().splitlines() if l.strip()} if a_f.exists() else set()
        c_links = {l.strip() for l in c_f.read_text().splitlines() if l.strip()} if c_f.exists() else set()
        existing_all = {l.strip() for l in all_f.read_text().splitlines() if l.strip()} if all_f.exists() else set()

        all_city = existing_all | y_links | a_links | c_links
        if all_city != existing_all or not all_f.exists():
            tmp_f = city_dir / "all_links.txt.tmp"
            with open(tmp_f, "w", encoding="utf-8") as f:
                for l in sorted(all_city):
                    f.write(l + "\n")
            tmp_f.replace(all_f)

        totals[city] = {
            "yandex": len(y_links),
            "avito": len(a_links),
            "cian": len(c_links),
            "unique": len(all_city),
        }

    total_unique = sum(v["unique"] for v in totals.values())
    pct = total_unique / max(target, 1) * 100
    summary = {
        "updated_at": datetime.now().isoformat(),
        "totals": totals,
        "total_unique": total_unique,
        "target": target,
        "progress_pct": round(pct, 2),
    }
    tmp_s = GLOBAL_STATUS_FILE.with_suffix(".json.tmp")
    with open(tmp_s, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    tmp_s.replace(GLOBAL_STATUS_FILE)
    return total_unique


def extract_yandex_links(driver) -> Set[str]:
    """Извлекает ссылки на карточки объявлений Яндекс.Недвижимости."""
    found = set()
    try:
        src = driver.page_source
        matches = re.findall(r'/offer/(\d{7,25})', src)
        for m in matches:
            found.add(f"https://realty.yandex.ru/offer/{m}/")

        items = driver.find_elements(By.XPATH, "//a[contains(@href, '/offer/')]")
        for el in items:
            href = el.get_attribute("href")
            if href and "/offer/" in href:
                clean = href.split("?")[0].rstrip("/") + "/"
                found.add(clean)
    except Exception:
        pass
    return found


def build_fresh_segments(region_key: str) -> List[tuple[str, List[str]]]:
    """
    Строит приоритетную очередь высокоотдачных сегментов:
    1) Свежие объявления за последние дни (sort=DATE_DESC по рынку/комнатности),
    2) Недособранные города-спутники МО/ЛО в пределах CITY_GEO_BOUNDS,
    3) Станции метро (260 в Москве, 70 в СПб) с обходом 50-страничного лимита.
    """
    groups: List[tuple[str, List[str]]] = []

    if region_key == "moscow":
        city_base = "https://realty.yandex.ru/moskva/kupit/kvartira"
        fresh_urls = [f"{city_base}/?sort=DATE_DESC"]
        for m in MARKET_TYPES:
            fresh_urls.append(f"{city_base}/{m}/?sort=DATE_DESC")
            for r in ROOM_TYPES:
                fresh_urls.append(f"{city_base}/{m}/{r}/?sort=DATE_DESC")
        groups.append(("Москва: свежие (DATE_DESC)", fresh_urls))

        # Недособранные и новые города-спутники МО (внутри 54.4..56.95, 35.0..40.6)
        mo_sats = [
            ("vidnoe", "Видное"),
            ("ramenskoe", "Раменское"),
            ("dolgoprudnyj", "Долгопрудный"),
            ("zhukovskij", "Жуковский"),
            ("reutov", "Реутов"),
            ("domodedovo", "Домодедово"),
            ("lobnya", "Лобня"),
            ("odintsovo", "Одинцово"),
            ("krasnogorsk", "Красногорск"),
            ("korolev", "Королёв"),
            ("ivanteevka", "Ивантеевка"),
            ("fryazino", "Фрязино"),
            ("lytkarino", "Лыткарино"),
            ("dzerzhinskij", "Дзержинский"),
            ("solnechnogorsk", "Солнечногорск"),
            ("istra", "Истра"),
            ("klin", "Клин"),
            ("naro-fominsk", "Наро-Фоминск"),
            ("stupino", "Ступино"),
            ("voskresensk", "Воскресенск"),
            ("egorevsk", "Егорьевск"),
            ("pavlovskij-posad", "Павловский Посад"),
            ("chehov", "Чехов"),
            ("dmitrov", "Дмитров"),
            ("kolomna", "Коломна"),
            ("serpuhov", "Серпухов"),
            ("orehovo-zuevo", "Орехово-Зуево"),
            ("noginsk", "Ногинск"),
            ("sergiev-posad", "Сергиев Посад"),
            ("elektrostal", "Электросталь"),
            ("schelkovo", "Щёлково"),
            ("pushkino", "Пушкино"),
            ("podolsk", "Подольск"),
            ("balashiha", "Балашиха"),
            ("mytischi", "Мытищи"),
            ("lyubertsy", "Люберцы"),
            ("himki", "Химки"),
        ]
        for slug, name in mo_sats:
            base = f"https://realty.yandex.ru/{slug}/kupit/kvartira/"
            segs = [base, f"{base}?sort=DATE_DESC"]
            for m in MARKET_TYPES:
                segs.append(f"{base}{m}/")
            for r in ROOM_TYPES:
                segs.append(f"{base}{r}/")
            groups.append((f"МО: {name}", segs))

        # Станции метро Москвы
        metro_slugs = get_moscow_metro_slugs()
        metro_urls: List[str] = []
        for ms in metro_slugs:
            metro_urls.append(f"{city_base}/metro-{ms}/")
            metro_urls.append(f"{city_base}/metro-{ms}/vtorichniy-rynok/")
            metro_urls.append(f"{city_base}/metro-{ms}/novostroyki/")
        groups.append((f"Москва: станции метро ({len(metro_slugs)})", metro_urls))

    elif region_key == "spb":
        city_base = "https://realty.yandex.ru/sankt-peterburg/kupit/kvartira"
        fresh_urls = [f"{city_base}/?sort=DATE_DESC"]
        for m in MARKET_TYPES:
            fresh_urls.append(f"{city_base}/{m}/?sort=DATE_DESC")
            for r in ROOM_TYPES:
                fresh_urls.append(f"{city_base}/{m}/{r}/?sort=DATE_DESC")
        groups.append(("СПб: свежие (DATE_DESC)", fresh_urls))

        # Недособранные спутники и пригороды СПб/ЛО (внутри 58.4..61.3, 27.5..35.6)
        lo_sats = [
            ("kudrovo", "Кудрово"),
            ("gatchina", "Гатчина"),
            ("pushkin", "Пушкин"),
            ("kolpino", "Колпино"),
            ("petergof", "Петергоф"),
            ("sestroretsk", "Сестрорецк"),
            ("tosno", "Тосно"),
            ("kommunar", "Коммунар"),
            ("lomonosov", "Ломоносов"),
            ("kronshtadt", "Кронштадт"),
            ("vyborg", "Выборг"),
            ("sosnovyj-bor", "Сосновый Бор"),
            ("vsevolozhsk", "Всеволожск"),
            ("murino", "Мурино"),
            ("sertolovo", "Сертолово"),
            ("kirishi", "Кириши"),
            ("kingisepp", "Кингисепп"),
            ("volhov", "Волхов"),
            ("luga", "Луга"),
            ("shlisselburg", "Шлиссельбург"),
        ]
        for slug, name in lo_sats:
            base = f"https://realty.yandex.ru/{slug}/kupit/kvartira/"
            segs = [base, f"{base}?sort=DATE_DESC"]
            for m in MARKET_TYPES:
                segs.append(f"{base}{m}/")
            for r in ROOM_TYPES:
                segs.append(f"{base}{r}/")
            groups.append((f"СПб/ЛО: {name}", segs))

        # Станции метро СПб
        metro_slugs = get_spb_metro_slugs()
        metro_urls = []
        for ms in metro_slugs:
            metro_urls.append(f"{city_base}/metro-{ms}/")
            metro_urls.append(f"{city_base}/metro-{ms}/vtorichniy-rynok/")
            metro_urls.append(f"{city_base}/metro-{ms}/novostroyki/")
        groups.append((f"СПб: станции метро ({len(metro_slugs)})", metro_urls))

    else:
        reg_cfg = SATELLITES_CONFIG[region_key]
        for sat_slug, sat_name in reg_cfg["satellites"]:
            groups.append((sat_name, build_satellite_segments(sat_slug, reg_cfg["prices"])))

    return groups


def build_price_grid_segments(region_key: str) -> List[tuple[str, List[str]]]:
    """
    Мелкошаговая ценовая сетка по проверенным агломерационным URL Яндекса
    (moskovskaya_oblast, moskva_i_moskovskaya_oblast, leningradskaya_oblast,
    sankt-peterburg_i_leningradskaya_oblast) × комнатность × ценовые бакеты.
    """
    groups: List[tuple[str, List[str]]] = []
    if region_key == "spb":
        bases = [
            ("ЛО", "https://realty.yandex.ru/leningradskaya_oblast/kupit/kvartira"),
            ("СПб+ЛО", "https://realty.yandex.ru/sankt-peterburg_i_leningradskaya_oblast/kupit/kvartira"),
        ]
        edges = list(range(3_500_000, 15_500_000, 500_000)) + list(range(16_000_000, 32_000_000, 2_000_000))
    elif region_key == "moscow":
        bases = [
            ("МО", "https://realty.yandex.ru/moskovskaya_oblast/kupit/kvartira"),
            ("Москва+МО", "https://realty.yandex.ru/moskva_i_moskovskaya_oblast/kupit/kvartira"),
        ]
        edges = (
            list(range(5_000_000, 20_500_000, 500_000))
            + list(range(22_000_000, 42_000_000, 2_000_000))
            + list(range(45_000_000, 90_000_000, 5_000_000))
        )
    else:
        bases = [("Саратов", "https://realty.yandex.ru/saratovskaya_oblast/kupit/kvartira")]
        edges = list(range(2_000_000, 10_000_000, 500_000))

    price_queries = [f"priceMax={edges[0]}"]
    for lo, hi in zip(edges[:-1], edges[1:]):
        price_queries.append(f"priceMin={lo}&priceMax={hi}")
    price_queries.append(f"priceMin={edges[-1]}")

    for label, base in bases:
        fresh_segs = [f"{base}/?sort=DATE_DESC"] + [f"{base}/{r}/?sort=DATE_DESC" for r in ROOM_TYPES]
        groups.append((f"{label}: свежие (DATE_DESC)", fresh_segs))
        for r in ROOM_TYPES:
            segs = [f"{base}/{r}/?{pq}" for pq in price_queries]
            groups.append((f"{label}: {r} (price_grid {len(segs)})", segs))
    return groups


def harvest_agglomerations(
    max_pages: int = 25,
    headless: bool = True,
    target: int = 140000,
    regions: List[str] | None = None,
    mode: str = "fresh",
    recycle_every: int = 250,
):
    region_list = regions or ["moscow", "spb"]
    start_total = sync_global_status(target=target)
    logger.info("=" * 70)
    logger.info(f"СТАРТ ДОБОРА ССЫЛОК ЯНДЕКСА (mode={mode})")
    logger.info(f"Регионы: {region_list} | Текущий объем: {start_total:,} / {target:,} уникальных ссылок")
    logger.info("=" * 70)

    if start_total >= target:
        logger.info(f"🎯 Цель {target:,}+ уже достигнута!")
        return

    driver = create_driver(headless=headless, user_data_dir="parser/.chrome_profile")
    notifier = TelegramNotifier()
    stop_requested = False

    def sig_handler(sig, frame):
        nonlocal stop_requested
        logger.warning("\nОстановка по запросу. Сохранение...")
        stop_requested = True

    signal.signal(signal.SIGINT, sig_handler)
    signal.signal(signal.SIGTERM, sig_handler)

    pages_visited = 0
    unsaved_new = 0

    def _flush_region(out_file: Path, existing_links: Set[str]) -> int:
        tmp_out = out_file.with_suffix(".txt.tmp")
        with open(tmp_out, "w", encoding="utf-8") as f:
            for l in sorted(existing_links):
                f.write(l + "\n")
        tmp_out.replace(out_file)
        return sync_global_status(target=target)

    try:
        curr_total = start_total
        for region_key in region_list:
            if stop_requested or curr_total >= target:
                break

            reg_cfg = SATELLITES_CONFIG[region_key]
            out_file = Path("data/raw") / region_key / "yandex_links.txt"
            existing_links = (
                {l.strip() for l in out_file.read_text().splitlines() if l.strip()}
                if out_file.exists()
                else set()
            )
            global_yandex_seen = set()
            for rk in ["moscow", "spb", "saratov"]:
                yf = Path("data/raw") / rk / "yandex_links.txt"
                if yf.exists():
                    global_yandex_seen.update(l.strip() for l in yf.read_text().splitlines() if l.strip())

            logger.info(f"\n>>> РЕГИОН: {reg_cfg['name'].upper()} (текущих ссылок: {len(existing_links):,}) <<<")

            if mode == "fresh":
                groups = build_fresh_segments(region_key)
            elif mode == "price_grid":
                groups = build_price_grid_segments(region_key)
            else:
                groups = [
                    (sat_name, build_satellite_segments(sat_slug, reg_cfg["prices"]))
                    for sat_slug, sat_name in reg_cfg["satellites"]
                ]

            for grp_name, segments in groups:
                if stop_requested or curr_total >= target:
                    break

                logger.info(f"\n--- Группа: {grp_name} | {len(segments)} сегментов ---")

                for seg_idx, base_url in enumerate(segments, 1):
                    if stop_requested or curr_total >= target:
                        break

                    logger.info(f"[{seg_idx}/{len(segments)}] {base_url}")
                    empty_in_row = 0
                    dup_in_row = 0

                    for page in range(1, max_pages + 1):
                        if stop_requested or curr_total >= target:
                            break

                        if recycle_every > 0 and pages_visited > 0 and pages_visited % recycle_every == 0:
                            logger.info(f"🔄 Плановый перезапуск браузера после {pages_visited} страниц...")
                            try:
                                driver.quit()
                            except Exception:
                                pass
                            driver = create_driver(headless=headless, user_data_dir="parser/.chrome_profile")

                        delim = "&" if "?" in base_url else "/?"
                        page_url = base_url if page == 1 else f"{base_url.rstrip('/')}{delim}page={page}"
                        pages_visited += 1

                        try:
                            driver.get(page_url)
                            time.sleep(random.uniform(1.0, 1.7))

                            if "showcaptcha" in (driver.current_url or "").lower():
                                if headless:
                                    logger.error("⛔ SmartCaptcha в headless-режиме — останавливаем добор с сохранением прогресса.")
                                    notifier.notify_captcha(
                                        city=region_key,
                                        source="yandex",
                                        url=page_url,
                                        timeout_sec=0,
                                        headless=True,
                                        driver=driver,
                                    )
                                    stop_requested = True
                                    break
                                logger.warning("⚠️ SmartCaptcha в окне браузера — ожидание решения до 300 сек...")
                                notifier.notify_captcha(
                                    city=region_key,
                                    source="yandex",
                                    url=page_url,
                                    timeout_sec=300,
                                    headless=False,
                                    driver=driver,
                                )
                                for _ in range(150):
                                    time.sleep(2)
                                    if "showcaptcha" not in (driver.current_url or "").lower():
                                        notifier.notify_captcha_resolved(region_key, "yandex")
                                        break
                                else:
                                    stop_requested = True
                                    break

                            extracted = extract_yandex_links(driver)
                            new_links = [
                                l for l in extracted
                                if l not in existing_links and l not in global_yandex_seen
                            ]
                            if new_links:
                                for l in new_links:
                                    existing_links.add(l)
                                    global_yandex_seen.add(l)
                                unsaved_new += len(new_links)
                                curr_total += len(new_links)

                            if unsaved_new >= 40 or curr_total >= target:
                                curr_total = _flush_region(out_file, existing_links)
                                unsaved_new = 0

                            logger.info(
                                f"  Стр. {page}/{max_pages} -> +{len(new_links)} новых "
                                f"(Регион {region_key}: {len(existing_links):,} | 🌐 Всего в БД: {curr_total:,}/{target:,})"
                            )

                            if len(extracted) == 0:
                                empty_in_row += 1
                                if empty_in_row >= 2:
                                    break
                            elif len(new_links) == 0:
                                dup_in_row += 1
                                if dup_in_row >= 2:
                                    break
                            else:
                                empty_in_row = 0
                                dup_in_row = 0

                            if curr_total >= target:
                                logger.info(f"🎯 ЦЕЛЬ {target:,} УНИКАЛЬНЫХ ССЫЛОК ДОСТИГНУТА! ({curr_total:,})")
                                break

                        except Exception as e:
                            logger.error(f"Ошибка на {page_url}: {e}")
                            time.sleep(2)

            if unsaved_new > 0:
                curr_total = _flush_region(out_file, existing_links)
                unsaved_new = 0

    finally:
        sync_global_status(target=target)
        try:
            driver.quit()
        except Exception:
            pass

    final_total = sync_global_status(target=target)
    notifier.notify_finished(
        ",".join(region_list),
        "yandex_links",
        f"Итоговый объем ссылок: {final_total:,} / {target:,} (+{final_total - start_total:,} новых)",
    )
    logger.info("=" * 70)
    logger.info(f"СБОР ЗАВЕРШЕН. ИТОГОВЫЙ ОБЪЕМ: {final_total:,} ссылок!")
    logger.info("=" * 70)


def main():
    parser = argparse.ArgumentParser(description="Добор агломераций, метро и свежих ссылок Яндекса")
    parser.add_argument("--max-pages", type=int, default=25)
    parser.add_argument("--target", type=int, default=140000, help="Целевое общее число ссылок")
    parser.add_argument("--regions", type=str, default="moscow,spb", help="Регионы через запятую (moscow,spb,saratov)")
    parser.add_argument("--mode", choices=["fresh", "satellites", "price_grid"], default="fresh", help="Стратегия обхода")
    parser.add_argument("--recycle-every", type=int, default=250, help="Перезапуск браузера каждые N страниц")
    parser.add_argument("--headless", action=argparse.BooleanOptionalAction, default=True)
    args = parser.parse_args()

    regions = [r.strip().lower() for r in args.regions.split(",") if r.strip() in SATELLITES_CONFIG]
    harvest_agglomerations(
        max_pages=args.max_pages,
        headless=args.headless,
        target=args.target,
        regions=regions or ["moscow", "spb"],
        mode=args.mode,
        recycle_every=args.recycle_every,
    )


if __name__ == "__main__":
    main()
