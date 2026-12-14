"""
Конфигурация парсера для Москвы, Санкт-Петербурга и Саратова.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional


@dataclass
class CityConfig:
    name: str
    slug: str
    center_lat: float
    center_lng: float
    base_urls: List[str]
    output_dir: Path = field(default_factory=Path)

    def __post_init__(self):
        if not self.output_dir or self.output_dir == Path():
            self.output_dir = Path("data/raw") / self.slug
        self.output_dir.mkdir(parents=True, exist_ok=True)


CITIES_CONFIG: Dict[str, CityConfig] = {
    "moscow": CityConfig(
        name="Москва",
        slug="moscow",
        center_lat=55.755814,
        center_lng=37.617635,
        base_urls=[
            "https://realty.yandex.ru/moskva/kupit/kvartira/studiya/",
            "https://realty.yandex.ru/moskva/kupit/kvartira/odnokomnatnaya/",
            "https://realty.yandex.ru/moskva/kupit/kvartira/dvuhkomnatnaya/",
            "https://realty.yandex.ru/moskva/kupit/kvartira/tryohkomnatnaya/",
            "https://realty.yandex.ru/moskva/kupit/kvartira/4-i-bolee/",
        ],
    ),
    "spb": CityConfig(
        name="Санкт-Петербург",
        slug="spb",
        center_lat=59.939095,
        center_lng=30.315868,
        base_urls=[
            "https://realty.yandex.ru/sankt-peterburg/kupit/kvartira/studiya/",
            "https://realty.yandex.ru/sankt-peterburg/kupit/kvartira/odnokomnatnaya/",
            "https://realty.yandex.ru/sankt-peterburg/kupit/kvartira/dvuhkomnatnaya/",
            "https://realty.yandex.ru/sankt-peterburg/kupit/kvartira/tryohkomnatnaya/",
            "https://realty.yandex.ru/sankt-peterburg/kupit/kvartira/4-i-bolee/",
        ],
    ),
    "saratov": CityConfig(
        name="Саратов",
        slug="saratov",
        center_lat=51.533103,
        center_lng=46.034266,
        base_urls=[
            "https://realty.yandex.ru/saratov/kupit/kvartira/studiya/",
            "https://realty.yandex.ru/saratov/kupit/kvartira/odnokomnatnaya/",
            "https://realty.yandex.ru/saratov/kupit/kvartira/dvuhkomnatnaya/",
            "https://realty.yandex.ru/saratov/kupit/kvartira/tryohkomnatnaya/",
            "https://realty.yandex.ru/saratov/kupit/kvartira/4-i-bolee/",
        ],
    ),
}


# Registration is not activation: live collectors/discovery and actuality keep
# using CITIES_CONFIG. Preview cities have no source URLs or scheduled cursors.
@dataclass(frozen=True)
class PreviewCityConfig:
    """Catalog metadata only: unlike CityConfig this creates no data directory."""

    name: str
    slug: str
    center_lat: float
    center_lng: float


PREVIEW_CITIES_CONFIG: Dict[str, PreviewCityConfig] = {
    "engels": PreviewCityConfig(name="Энгельс", slug="engels", center_lat=51.4985, center_lng=46.1214),
}


@dataclass
class ParserSettings:
    headless: bool = False
    max_pages_per_segment: int = 25
    delay_min: float = 3.0
    delay_max: float = 6.0
    page_load_timeout: int = 25
    use_proxy: bool = False
    proxy_url: Optional[str] = None
    user_agent: Optional[str] = None
    user_data_dir: Optional[str] = "parser/.chrome_profile"
    target_links: Optional[int] = None


def get_city_config(slug: str, expand_segments: bool = True) -> CityConfig:
    """Возвращает конфигурацию города с опциональным расширением матрицы сегментов."""
    if slug not in CITIES_CONFIG:
        raise ValueError(f"Неизвестный город: {slug}. Доступные: {list(CITIES_CONFIG.keys())}")

    cfg = CITIES_CONFIG[slug]
    if expand_segments:
        from parser.segments_generator import CITY_SEGMENTS_GENERATORS
        if slug in CITY_SEGMENTS_GENERATORS:
            return CityConfig(
                name=cfg.name,
                slug=cfg.slug,
                center_lat=cfg.center_lat,
                center_lng=cfg.center_lng,
                base_urls=CITY_SEGMENTS_GENERATORS[slug](),
                output_dir=cfg.output_dir,
            )
    return cfg

