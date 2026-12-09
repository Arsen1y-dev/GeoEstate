"""
Генератор матрицы поисковых сегментов по станциям метро для Яндекс.Недвижимости.
Покрывает 260 станций метро Москвы и 70 станций метро Санкт-Петербурга.
Позволяет гарантированно обойти лимиты пагинации и собрать десятки тысяч объявлений.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import List, Dict
import pandas as pd

TRANSLIT_TABLE = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo",
    "ж": "zh", "з": "z", "и": "i", "й": "j", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "c", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def transliterate_to_slug(name: str) -> str:
    """Транслитерирует русское название станции в слаг Яндекса."""
    text = name.strip().lower()
    text = text.replace("ё", "e")
    # Удалить скобки и спецсимволы
    text = re.sub(r"\(.*?\)", "", text).strip()
    result = []
    for char in text:
        if char in TRANSLIT_TABLE:
            result.append(TRANSLIT_TABLE[char])
        elif char.isalnum():
            result.append(char)
        elif char in [" ", "-", "/", "."]:
            result.append("-")
    slug = "".join(result)
    slug = re.sub(r"-+", "-", slug).strip("-")
    return slug


SPB_METRO_STATIONS = [
    "Автово", "Адмиралтейская", "Академическая", "Балтийская", "Беговая",
    "Бухарестская", "Василеостровская", "Владимирская", "Волковская", "Выборгская",
    "Горьковская", "Гостиный двор", "Гражданский проспект", "Девяткино",
    "Достоевская", "Дунайская", "Елизаровская", "Звёздная", "Звенигородская",
    "Кировский завод", "Комендантский проспект", "Крестовский остров", "Купчино",
    "Ладожская", "Ленинский проспект", "Лесная", "Лиговский проспект",
    "Ломоносовская", "Маяковская", "Международная", "Московская", "Московские ворота",
    "Нарвская", "Невский проспект", "Новочеркасская", "Обводный канал", "Обухово",
    "Озерки", "Парк Победы", "Парнас", "Петроградская", "Пионерская",
    "Площадь Александра Невского", "Площадь Восстания", "Площадь Ленина",
    "Площадь Мужества", "Политехническая", "Приморская", "Пролетарская",
    "Проспект Большевиков", "Проспект Ветеранов", "Проспект Просвещения",
    "Проспект Славы", "Пушкинская", "Рыбацкое", "Садовая", "Сенная площадь",
    "Спасская", "Спортивная", "Старая Деревня", "Технологический институт",
    "Удельная", "Улица Дыбенко", "Фрунзенская", "Чёрная речка", "Чернышевская",
    "Чкаловская", "Шушары", "Электросила"
]

ROOM_TYPES = [
    "studiya",
    "odnokomnatnaya",
    "dvuhkomnatnaya",
    "tryohkomnatnaya",
    "4-i-bolee",
]


def get_moscow_metro_slugs() -> List[str]:
    """Извлекает уникальные слаги станций метро Москвы из geo_osm данных."""
    csv_file = Path("data/geo_osm/moscow_metro.csv")
    if not csv_file.exists():
        return []
    df = pd.read_csv(csv_file)
    names = df["name"].dropna().unique()
    slugs = set()
    for n in names:
        slug = transliterate_to_slug(n)
        if slug:
            slugs.add(slug)
    return sorted(list(slugs))


def get_spb_metro_slugs() -> List[str]:
    """Извлекает слаги станций метро Санкт-Петербурга."""
    slugs = set()
    for n in SPB_METRO_STATIONS:
        slug = transliterate_to_slug(n)
        if slug:
            slugs.add(slug)
    return sorted(list(slugs))


def generate_metro_segments_for_city(city: str) -> List[str]:
    """Формирует список URL-сегментов по станциям метро для города."""
    segments = []
    if city == "moscow":
        base = "https://realty.yandex.ru/moskva/kupit/kvartira"
        slugs = get_moscow_metro_slugs()
        for slug in slugs:
            segments.append(f"{base}/metro-{slug}/")
            for room in ROOM_TYPES:
                segments.append(f"{base}/metro-{slug}/{room}/")
    elif city == "spb":
        base = "https://realty.yandex.ru/sankt-peterburg/kupit/kvartira"
        slugs = get_spb_metro_slugs()
        for slug in slugs:
            segments.append(f"{base}/metro-{slug}/")
            for room in ROOM_TYPES:
                segments.append(f"{base}/metro-{slug}/{room}/")
    return segments
