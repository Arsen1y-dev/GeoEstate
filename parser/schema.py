"""
Схема собранных данных об объекте недвижимости для дипломного исследования.
Включает базовые атрибуты, технические параметры здания, гео-координаты, полный текст описания,
динамическое хранилище всех сырых параметров (raw_parameters) и метрики полноты сбора (completeness_score).
"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field, field_validator, model_validator


_FRACTIONAL_SALE = re.compile(
    r"(?:^|[.!?\n])\s*(?:прода[её]тся|продаются|продам|продаю)\s+"
    r"(\d{1,4})\s*/\s*(\d{1,4})\s+дол(?:я|и|ю|ей)\b",
    re.IGNORECASE,
)


def describes_fractional_sale(description: object) -> bool:
    """Распознаёт явное предложение продать указанную дробью долю."""
    if not isinstance(description, str):
        return False
    return any(0 < int(a) < int(b) for a, b in _FRACTIONAL_SALE.findall(description))


_ROOM_SALE = re.compile(
    r"(?:^|[.!?\n])\s*(?:прода[её]тся|продаются|продам|прода[её]м|продаю)"
    r"(?:\s+в\s+центре\s+(?:города|района))?\s+"
    r"(?:комнат[ау]\b|(?:две|три|[23])\s+комнаты\s+в\s+(?:общежити\w*|коммунальн\w*\s+квартир\w*))",
    re.IGNORECASE,
)


def describes_room_sale(description: object) -> bool:
    """Распознаёт явное предложение отдельной комнаты или комнат в общежитии."""
    return isinstance(description, str) and _ROOM_SALE.search(description) is not None


def utc_now_iso() -> str:
    """Возвращает текущее время в UTC в формате ISO 8601."""
    return datetime.now(timezone.utc).isoformat()


def parse_iso_datetime(value: Optional[str]) -> Optional[datetime]:
    """Безопасно парсит ISO-строку даты/времени в timezone-aware UTC datetime."""
    if value is None:
        return None
    raw = str(value).strip()
    if not raw or raw.lower() in ("none", "nan", "nat", "null"):
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def compute_days_on_market(
    first_seen_at: Optional[str],
    last_checked_at: Optional[str] = None,
    closed_at: Optional[str] = None,
    is_closed: bool = False,
) -> int:
    """
    Рассчитывает срок экспозиции (days_on_market) в целых днях (>= 0).
    Для закрытых объявлений используется интервал [first_seen_at, closed_at],
    для активных — [first_seen_at, last_checked_at].
    """
    start_dt = parse_iso_datetime(first_seen_at)
    end_ts = closed_at if (is_closed and closed_at) else (last_checked_at or closed_at)
    end_dt = parse_iso_datetime(end_ts)
    if start_dt is None or end_dt is None:
        return 0
    return max(0, (end_dt - start_dt).days)


def compute_price_change_pct(
    price: Optional[float],
    price_old: Optional[float],
) -> Optional[float]:
    """
    Безопасно рассчитывает процент изменения цены: ((price - price_old) / price_old) * 100.
    Возвращает None, если старая цена отсутствует, <= 0 или некорректна.
    """
    if price is None or price_old is None:
        return None
    try:
        cur = float(price)
        old = float(price_old)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(cur) and math.isfinite(old)) or old <= 0:
        return None
    return round(((cur - old) / old) * 100.0, 2)


class RealEstateOffer(BaseModel):
    # 1. Системные идентификаторы и метаданные
    offer_id: str
    url: str
    source: str = "yandex"             # yandex | avito | cian
    city: str                          # moscow | spb | saratov
    title: str = ""
    parsed_at: str = Field(default_factory=utc_now_iso)
    publication_date: Optional[str] = None
    first_seen_at: Optional[str] = None
    last_checked_at: Optional[str] = None
    closed_at: Optional[str] = None
    days_on_market: int = 0
    
    # 2. Стоимостные показатели и условия сделки
    price: Optional[float] = None
    price_old: Optional[float] = None   # Цена до скидки (если есть акция/скидка)
    price_change_pct: Optional[float] = None
    price_per_m2: Optional[float] = None
    deal_type: Optional[str] = None     # вторичная продажа, новостройка, переуступка, альтернатива
    sale_method: Optional[str] = None   # свободная продажа, ДДУ, ЖСК
    is_newbuilding: Optional[bool] = None
    has_mortgage: Optional[bool] = None
    is_share: bool = False              # Продажа доли в квартире (критично для фильтрации)
    is_closed: bool = False             # Объявление снято/устарело на момент сбора

    # 3. Планировочные характеристики квартиры
    rooms: Optional[int] = None
    is_studio: bool = False
    is_free_layout: bool = False
    is_apartments: bool = False
    is_penthouse: bool = False
    area_total: Optional[float] = None
    area_living: Optional[float] = None
    area_kitchen: Optional[float] = None
    room_areas: Optional[str] = None    # "18.5 + 14.2 + 10.0"
    room_type: Optional[str] = None     # изолированные, смежные, смежно-изолированные
    floor: Optional[int] = None
    floors_total: Optional[int] = None
    ceiling_height: Optional[float] = None

    # 4. Ремонт, интерьер и удобства
    renovation: Optional[str] = None    # дизайнерский, евроремонт, косметический, без ремонта, предчистовая
    bathroom_type: Optional[str] = None # совмещенный, раздельный, несколько
    balcony_type: Optional[str] = None  # балкон, лоджия, 2 балкона, нет
    windows_view: Optional[str] = None  # во двор, на улицу, на солнечную сторону, панорамный
    has_furniture: Optional[bool] = None
    has_appliances: Optional[bool] = None
    warm_floor: Optional[bool] = None
    has_internet: Optional[bool] = None
    additional_features: Optional[str] = None  # Доп. удобства (гардеробная, терраса, онлайн-показ и др.)

    # 5. Характеристики здания и ЖК
    building_year: Optional[int] = None
    building_type: Optional[str] = None  # кирпичный, панельный, монолитный, блочный, кирпично-монолитный
    building_series: Optional[str] = None # П-44Т, КОПЭ, индивидуальный проект и т.д.
    building_corpus: Optional[str] = None # Корпус / строение
    housing_class: Optional[str] = None  # эконом, комфорт, бизнес, премиум, элитный
    residential_complex: Optional[str] = None # ЖК / название новостройки
    developer: Optional[str] = None      # Застройщик дома/ЖК (отдельно от продавца)
    completion_term: Optional[str] = None # срок сдачи (например, "4 кв. 2026")
    overlap_type: Optional[str] = None   # железобетонные, смешанные, деревянные
    entrances_count: Optional[int] = None # подъезды
    flats_in_building: Optional[int] = None
    heating: Optional[str] = None        # центральное, автономное, индивидуальное
    gas_supply: Optional[bool] = None
    house_emergency: Optional[bool] = None # Аварийность дома (да/нет)

    # 6. Инфраструктура дома и придомовой территории
    has_elevator: Optional[bool] = None
    elevator_passenger_count: Optional[int] = None
    elevator_cargo_count: Optional[int] = None
    has_concierge: Optional[bool] = None
    has_garbage_chute: Optional[bool] = None
    parking_type: Optional[str] = None   # подземная, закрытая во дворе, открытая во дворе, многоуровневая
    yard_type: Optional[str] = None      # закрытый двор, без машин, детская/спорт площадка

    # 7. Геолокация и транспорт
    address: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    distance_to_center_km: Optional[float] = None
    metro_station: Optional[str] = None
    metro_time_min: Optional[int] = None
    metro_transport_type: Optional[str] = None  # пешком / транспорт

    # 8. Продавец и медиа
    seller_name: Optional[str] = None
    seller_type: Optional[str] = None   # собственник, агентство, застройщик, частный риелтор
    photos_count: Optional[int] = None
    has_floor_plan: Optional[bool] = None
    views_count: Optional[int] = None
    description: Optional[str] = None   # полный текст для NLP (RuBERT-tiny2)
    
    # 9. Динамическое хранилище и аудит полноты сбора (Zero Data Loss)
    # Содержит 100% исходных пар ключ-значение со страницы
    raw_parameters: Dict[str, Any] = Field(default_factory=dict)
    # Параметры, не вошедшие в явные типизированные колонки выше (для мониторинга)
    unmapped_parameters: Dict[str, Any] = Field(default_factory=dict)
    page_specs_count: int = 0           # Сколько всего атрибутов найдено на странице
    mapped_specs_count: int = 0         # Сколько из них успешно легло в типизированные колонки
    completeness_score: float = 0.0     # Коэффициент покрытия: mapped / max(1, page_specs_count)

    @field_validator("raw_parameters", "unmapped_parameters", mode="before")
    @classmethod
    def _coerce_json_dict(cls, value: Any) -> Dict[str, Any]:
        if value is None or value == "":
            return {}
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
                return parsed if isinstance(parsed, dict) else {}
            except Exception:
                return {}
        if isinstance(value, dict):
            return value
        return {}

    @model_validator(mode="after")
    def _sync_lifecycle_and_price_metrics(self) -> "RealEstateOffer":
        if not self.first_seen_at:
            self.first_seen_at = self.parsed_at
        if not self.last_checked_at:
            self.last_checked_at = self.parsed_at
        if self.is_closed and not self.closed_at:
            self.closed_at = self.last_checked_at or self.parsed_at

        computed_days = compute_days_on_market(
            first_seen_at=self.first_seen_at,
            last_checked_at=self.last_checked_at,
            closed_at=self.closed_at,
            is_closed=self.is_closed,
        )
        if computed_days > 0 or self.days_on_market < 0:
            self.days_on_market = computed_days
        elif self.first_seen_at and self.last_checked_at and self.first_seen_at != self.last_checked_at:
            self.days_on_market = computed_days

        if self.price_change_pct is None and self.price is not None and self.price_old is not None:
            self.price_change_pct = compute_price_change_pct(self.price, self.price_old)
        return self

    def sync_lifecycle(
        self,
        checked_at: Optional[str] = None,
        is_closed: Optional[bool] = None,
    ) -> "RealEstateOffer":
        """Обновляет метки времени жизненного цикла, days_on_market и price_change_pct."""
        now_iso = checked_at or utc_now_iso()
        if not self.first_seen_at:
            self.first_seen_at = self.parsed_at or now_iso
        self.last_checked_at = now_iso
        if is_closed is not None:
            self.is_closed = bool(is_closed)
        if self.is_closed and not self.closed_at:
            self.closed_at = now_iso
        elif not self.is_closed:
            self.closed_at = None
        self.days_on_market = compute_days_on_market(
            first_seen_at=self.first_seen_at,
            last_checked_at=self.last_checked_at,
            closed_at=self.closed_at,
            is_closed=self.is_closed,
        )
        if self.price is not None and self.price_old is not None:
            self.price_change_pct = compute_price_change_pct(self.price, self.price_old)
        return self

    def to_flat_dict(self) -> Dict[str, Any]:
        """
        Возвращает плоский словарь для сохранения в CSV / ClickHouse.
        Сложные вложенные структуры (raw_parameters, unmapped_parameters) сериализуются в JSON-строки.
        """
        d = self.model_dump()
        d["raw_parameters"] = json.dumps(self.raw_parameters, ensure_ascii=False)
        d["unmapped_parameters"] = json.dumps(self.unmapped_parameters, ensure_ascii=False)
        return d
