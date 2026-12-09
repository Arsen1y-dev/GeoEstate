"""
Генератор расширенной матрицы поисковых сегментов Яндекс.Недвижимости.
Позволяет обойти ограничение пагинации (50 страниц на выдачу)
путем ортогонального разбиения рынка по:
1. Административным округам и районам
2. Комнатности (студия, 1к, 2к, 3к, 4к+)
3. Типу рынка (новостройки, вторичка)
4. Ценовым квантилям (ценовым диапазонам)
"""

from __future__ import annotations

from typing import List, Dict


MOSCOW_AO = [
    "ao-centralnyj",
    "ao-severnyj",
    "ao-severo-vostochnyj",
    "ao-vostochnyj",
    "ao-yugo-vostochnyj",
    "ao-yuzhnyj",
    "ao-yugo-zapadnyj",
    "ao-zapadnyj",
    "ao-severo-zapadnyj",
    "ao-zelenogradskij",
    "dist-novomoskovskij-okrug-2962",
    "ao-troitskij",
]

SPB_DISTRICTS = [
    "dist-admiraltejskij-193393",
    "dist-vasileostrovskij-193394",
    "dist-vyborgskij-193395",
    "dist-kalininskij-193396",
    "dist-kirovskij-193397",
    "dist-kolpinskij-193398",
    "dist-krasnogvardejskij-193399",
    "dist-krasnoselskij-193400",
    "dist-kronshtadtskij-193401",
    "dist-kurortnyj-193402",
    "dist-moskovskij-193403",
    "dist-nevskij-193404",
    "dist-petrodvorcovyj-193405",
    "dist-petrogradskij-193406",
    "dist-primorskij-193407",
    "dist-pushkinskij-193408",
    "dist-frunzenskij-193409",
    "dist-centralnyj-193410",
]

SARATOV_DISTRICTS = [
    "dist-volzhskij-21396",
    "dist-kirovskij-21397",
    "dist-zavodskoj-21398",
    "dist-leninskij-21399",
    "dist-oktyabrskij-21400",
    "dist-frunzenskij-21401",
]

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

MOSCOW_PRICE_BRACKETS = [
    "priceMax=8000000",
    "priceMin=8000000&priceMax=12000000",
    "priceMin=12000000&priceMax=16000000",
    "priceMin=16000000&priceMax=22000000",
    "priceMin=22000000&priceMax=30000000",
    "priceMin=30000000&priceMax=45000000",
    "priceMin=45000000&priceMax=75000000",
    "priceMin=75000000&priceMax=150000000",
    "priceMin=150000000",
]

SPB_PRICE_BRACKETS = [
    "priceMax=5000000",
    "priceMin=5000000&priceMax=7500000",
    "priceMin=7500000&priceMax=10000000",
    "priceMin=10000000&priceMax=14000000",
    "priceMin=14000000&priceMax=20000000",
    "priceMin=20000000&priceMax=30000000",
    "priceMin=30000000&priceMax=50000000",
    "priceMin=50000000",
]

SARATOV_PRICE_BRACKETS = [
    "priceMax=2500000",
    "priceMin=2500000&priceMax=3500000",
    "priceMin=3500000&priceMax=4500000",
    "priceMin=4500000&priceMax=6000000",
    "priceMin=6000000&priceMax=8500000",
    "priceMin=8500000&priceMax=12000000",
    "priceMin=12000000",
]


def generate_moscow_segments() -> List[str]:
    """Генерирует поисковую матрицу сегментов по Москве (50 000+ предложений)."""
    base = "https://realty.yandex.ru/moskva/kupit/kvartira"
    segments: List[str] = []

    # 1. По округам и комнатности
    for ao in MOSCOW_AO:
        for room in ROOM_TYPES:
            segments.append(f"{base}/{ao}/{room}/")

    # 2. По округам и типу рынка
    for ao in MOSCOW_AO:
        for market in MARKET_TYPES:
            segments.append(f"{base}/{ao}/{market}/")

    # 3. По комнатности и типу рынка
    for room in ROOM_TYPES:
        for market in MARKET_TYPES:
            segments.append(f"{base}/{room}/{market}/")

    # 4. По ценовым диапазонам для всего города
    for price in MOSCOW_PRICE_BRACKETS:
        segments.append(f"{base}/?{price}")

    # 5. По ценовым диапазонам для вторички и новостроек
    for market in MARKET_TYPES:
        for price in MOSCOW_PRICE_BRACKETS:
            segments.append(f"{base}/{market}/?{price}")

    # 6. Сортировки по дате и цене
    for sort_val in ["DATE_DESC", "PRICE_ASC", "PRICE_DESC"]:
        segments.append(f"{base}/?sort={sort_val}")

    # 7. Сетка по всем 260 станциям метро Москвы
    try:
        from parser.metro_matrix_generator import generate_metro_segments_for_city
        segments.extend(generate_metro_segments_for_city("moscow"))
    except Exception:
        pass

    return sorted(list(set(segments)))


def generate_spb_segments() -> List[str]:
    """Генерирует поисковую матрицу сегментов по Санкт-Петербургу (30 000+ предложений)."""
    base = "https://realty.yandex.ru/sankt-peterburg/kupit/kvartira"
    segments: List[str] = []

    # 1. По районам и комнатности
    for dist in SPB_DISTRICTS:
        for room in ROOM_TYPES:
            segments.append(f"{base}/{dist}/{room}/")

    # 2. По районам и типу рынка
    for dist in SPB_DISTRICTS:
        for market in MARKET_TYPES:
            segments.append(f"{base}/{dist}/{market}/")

    # 3. По комнатности и типу рынка
    for room in ROOM_TYPES:
        for market in MARKET_TYPES:
            segments.append(f"{base}/{room}/{market}/")

    # 4. По ценовым диапазонам для города
    for price in SPB_PRICE_BRACKETS:
        segments.append(f"{base}/?{price}")

    # 5. По ценовым диапазонам для вторички и новостроек
    for market in MARKET_TYPES:
        for price in SPB_PRICE_BRACKETS:
            segments.append(f"{base}/{market}/?{price}")

    # 6. Сортировки
    for sort_val in ["DATE_DESC", "PRICE_ASC", "PRICE_DESC"]:
        segments.append(f"{base}/?sort={sort_val}")

    # 7. Сетка по всем 70 станциям метро Санкт-Петербурга
    try:
        from parser.metro_matrix_generator import generate_metro_segments_for_city
        segments.extend(generate_metro_segments_for_city("spb"))
    except Exception:
        pass

    return sorted(list(set(segments)))


def generate_saratov_segments() -> List[str]:
    """Генерирует поисковую матрицу сегментов по Саратову и Энгельсу (полный охват ~8-10k)."""
    base_sar = "https://realty.yandex.ru/saratov/kupit/kvartira"
    base_eng = "https://realty.yandex.ru/engels/kupit/kvartira"
    segments: List[str] = []

    # 1. Саратов: комнатность
    for room in ROOM_TYPES:
        segments.append(f"{base_sar}/{room}/")

    # 2. Саратов: районы и комнатность
    for dist in SARATOV_DISTRICTS:
        segments.append(f"{base_sar}/{dist}/")
        for room in ROOM_TYPES:
            segments.append(f"{base_sar}/{dist}/{room}/")

    # 3. Саратов: типы рынка
    for market in MARKET_TYPES:
        segments.append(f"{base_sar}/{market}/")

    # 4. Саратов: ценовые диапазоны
    for price in SARATOV_PRICE_BRACKETS:
        segments.append(f"{base_sar}/?{price}")

    # 5. Энгельс (пригород/агломерация)
    for room in ROOM_TYPES:
        segments.append(f"{base_eng}/{room}/")
    for price in SARATOV_PRICE_BRACKETS:
        segments.append(f"{base_eng}/?{price}")

    # 6. Сортировки
    for sort_val in ["DATE_DESC", "PRICE_ASC", "PRICE_DESC"]:
        segments.append(f"{base_sar}/?sort={sort_val}")

    return sorted(list(set(segments)))


CITY_SEGMENTS_GENERATORS = {
    "moscow": generate_moscow_segments,
    "spb": generate_spb_segments,
    "saratov": generate_saratov_segments,
}
