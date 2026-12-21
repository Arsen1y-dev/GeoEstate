"""
Pydantic схемы данных для FastAPI сервиса инференса, XAI и трекинга актуальности.
ВКР: Интеллектуальная оценка и пространственный анализ рынка недвижимости.
"""

import re
import urllib.parse
from datetime import date
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field, field_validator, model_validator

from .market_city import ENGELS

_OFFER_ID_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_ALLOWED_REALTY_DOMAINS = ("yandex.ru", "avito.ru", "cian.ru")


CITY_ALIASES: Dict[str, str] = {
    "moscow": "moscow",
    "москва": "moscow",
    "spb": "spb",
    "санкт-петербург": "spb",
    "спб": "spb",
    "saratov": "saratov",
    "саратов": "saratov",
    ENGELS: ENGELS,
    "энгельс": ENGELS,
}


def normalize_city_name(city: Optional[str]) -> str:
    """Нормализует допустимый город или бросает ValueError."""
    if city is None or not str(city).strip():
        return "moscow"
    key = str(city).strip().lower()
    resolved = CITY_ALIASES.get(key)
    if resolved is None:
        raise ValueError(f"Неизвестный город '{city}'. Допустимые значения: moscow, spb, saratov, engels")
    return resolved


class ApartmentFeatureInput(BaseModel):
    """Входные характеристики квартиры для мультимодальной оценки стоимости."""
    city: Optional[str] = Field("moscow", description="Целевой город: moscow, spb, saratov, engels")

    @field_validator("city")
    @classmethod
    def _validate_city(cls, v: Optional[str]) -> str:
        return normalize_city_name(v)
    rooms: int = Field(2, ge=0, le=10, description="Количество комнат (0 - студия)")
    area_total: float = Field(55.0, ge=10.0, le=500.0, description="Общая площадь в м²")
    area_living: Optional[float] = Field(None, ge=5.0, le=400.0, description="Жилая площадь в м²")
    area_kitchen: Optional[float] = Field(None, ge=2.0, le=150.0, description="Площадь кухни в м²")
    latitude: float = Field(55.751244, ge=45.0, le=65.0, description="Широта (WGS84)")
    longitude: float = Field(37.618423, ge=25.0, le=55.0, description="Долгота (WGS84)")
    floor: Optional[int] = Field(5, ge=1, le=100, description="Этаж")
    floors_total: Optional[int] = Field(12, ge=1, le=100, description="Всего этажей в здании")
    building_year: Optional[int] = Field(2012, ge=1850, le=2030, description="Год постройки")
    ceiling_height: Optional[float] = Field(None, ge=2.2, le=6.0, description="Высота потолков в м")

    # Качественные характеристики
    renovation: Optional[str] = Field("euro", description="Тип ремонта: design, euro, cosmetic, needs_repair, other")
    building_type: Optional[str] = Field("monolith", description="Тип дома: brick, monolith, panel, other")
    bathroom_type: Optional[str] = Field("separate", description="Санузел: separate, combined, other")
    windows: Optional[str] = Field("courtyard", description="Окна: courtyard, street, both")

    # Бинарные удобства
    is_newbuilding: bool = Field(False, description="Новостройка")
    is_studio: bool = Field(False, description="Студия")
    is_apartments: bool = Field(False, description="Апартаменты")
    has_furniture: bool = Field(False, description="Наличие мебели")
    has_appliances: bool = Field(False, description="Наличие бытовой техники")
    has_passenger_elevator: bool = Field(True, description="Пассажирский лифт")
    has_freight_elevator: bool = Field(False, description="Грузовой лифт")
    parking_underground: bool = Field(False, description="Подземный паркинг")
    deal_direct: bool = Field(True, description="Прямая продажа")

    # Мультимодальный NLP-контур (текст описания и семантические теги)
    description: Optional[str] = Field(
        None,
        description="Свободный текст описания объявления для извлечения семантических признаков (NLP)",
    )
    title: Optional[str] = None
    residential_complex: Optional[str] = None
    housing_class: Optional[str] = None
    additional_features: Optional[str] = None
    yard_type: Optional[str] = None
    balcony_type: Optional[str] = None
    parking_type: Optional[str] = None
    developer: Optional[str] = None
    windows_view: Optional[str] = None
    nlp_tags: Optional[List[str]] = Field(
        None,
        description="Список активных семантических NLP-тегов (например, nlp_view_panoramic, nlp_has_master_bedroom)",
    )

    # Возможность ручной перегрузки пространственных фичей
    custom_spatial_metrics: Optional[Dict[str, float]] = Field(None, description="Опциональные готовые геометрии")


    @model_validator(mode="after")
    def consistent_dimensions(self):
        provided = self.model_fields_set
        if {"floor","floors_total"} <= provided and self.floor and self.floors_total and self.floor > self.floors_total:
            raise ValueError("Этаж квартиры выше этажности дома.")
        if (self.area_living or 0) + (self.area_kitchen or 0) > self.area_total + 0.1:
            raise ValueError("Проверьте жилую площадь и площадь кухни.")
        return self


class ConfidenceInterval(BaseModel):
    """Совместимый по формату эвристический ценовой диапазон на основе разброса цен в ячейке H3."""
    lower_bound: float
    upper_bound: float
    confidence_level_pct: float = Field(
        68.0,
        description="Устаревшее поле для совместимости; диапазон не калиброван как статистический доверительный интервал.",
    )
    relative_margin_pct: float = 18.5


class SpatialMetricsSummary(BaseModel):
    """Рассчитанные пространственные метрики для координат."""
    dist_center_km: float
    dist_metro_m: float
    count_metro_1000m: int
    dist_schools_m: float
    count_schools_1000m: int
    dist_parks_m: float
    count_parks_1000m: int
    dist_malls_m: float
    count_malls_1000m: int
    dist_healthcare_m: float
    count_healthcare_1000m: int
    urban_quality_index: float


class CalculationVersion(BaseModel):
    model_version: str | None = None
    preprocessing_version: str | None = None
    calculation_id: str | None = None
    snapshot_version: str | None = None


class PredictionResponse(CalculationVersion):
    """Результат предиктивной оценки стоимости объекта недвижимости."""
    input_mode: Literal["quick", "detailed"] = "detailed"
    comparable_count: int = Field(0, description="Число использованных аналогов")
    repriced_count: int = Field(0, description="Сколько аналогов изменили цену с первого наблюдения")
    comparable_adjustment_rub: float = Field(0.0, description="Общая поправка по аналогам в рублях")
    predicted_price: float
    predicted_price_per_m2: float
    confidence_interval: ConfidenceInterval
    h3_res8: str
    h3_res9: str
    spatial_metrics: SpatialMetricsSummary
    nlp_extracted_tags: List[str] = Field(default_factory=list)
    nlp_price_adjustment_rub: float = 0.0
    status: str = "success"


class ShapFactorContribution(BaseModel):
    """Детализация вклада отдельного фактора через TreeSHAP."""
    feature_name: str
    feature_label_ru: str
    feature_value: Any
    shap_value_rub: float
    impact_direction: str  # "increase" | "decrease" | "neutral"


class ExplanationResponse(CalculationVersion):
    """Интерпретация прогноза стоимости квартиры на основе алгоритма TreeSHAP."""
    predicted_price: float
    base_value_rub: float
    shap_contributions: List[ShapFactorContribution]
    top_positive_factors: List[ShapFactorContribution]
    top_negative_factors: List[ShapFactorContribution]


class PriceHistoryPoint(BaseModel):
    """Срез истории изменения цены и статуса актуальности объявления."""
    price: float
    checked_at: str
    is_closed: bool = False


class AnomalyListingItem(BaseModel):
    """Карточка недооцененного объекта недвижимости (инвестиционная аномалия + жизненный цикл)."""
    offer_id: str
    city: str = "moscow"
    source: str = "yandex"
    address: str
    rooms: int
    area_total: float
    floor: Optional[int] = None
    floors_total: Optional[int] = None
    actual_price: float
    predicted_price: float
    undervalued_rub: float = 0.0
    undervalued_pct: float
    anomaly_z_score: float
    h3_res8: str
    dist_metro_m: float = 0.0
    urban_quality_index: float = 0.0
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    url: Optional[str] = None
    is_closed: bool = False
    first_seen_at: str = ""
    last_checked_at: str = ""
    closed_at: Optional[str] = None
    days_on_market: int = 0
    price_old: Optional[float] = None
    price_change_pct: Optional[float] = None
    price_history: List[PriceHistoryPoint] = Field(default_factory=list)


class AnomaliesResponse(BaseModel):
    """Список инвестиционно-привлекательных недооцененных лотов."""
    total_found: int
    active_count: int = 0
    closed_count: int = 0
    limit: int
    min_undervalued_pct: float
    items: List[AnomalyListingItem]


class CheckActualityRequest(BaseModel):
    """Запрос на живую проверку актуальности объявления из интерфейса дашборда."""
    offer_id: str
    city: str = Field("moscow", description="Целевой город: moscow, spb, saratov, engels")
    url: Optional[str] = None
    source: Optional[str] = None

    @field_validator("offer_id")
    @classmethod
    def _validate_offer_id(cls, v: str) -> str:
        cleaned = str(v or "").strip()
        if not _OFFER_ID_PATTERN.fullmatch(cleaned):
            raise ValueError(
                "Недопустимый формат offer_id: ожидается от 1 до 64 символов [A-Za-z0-9_.-]"
            )
        return cleaned

    @field_validator("city")
    @classmethod
    def _validate_city(cls, v: str) -> str:
        return normalize_city_name(v)

    @field_validator("url")
    @classmethod
    def _validate_url(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = str(v).strip()
        if not cleaned:
            return None
        parsed = urllib.parse.urlparse(cleaned)
        scheme = (parsed.scheme or "").lower()
        host = (parsed.hostname or "").lower().rstrip(".")
        if scheme not in ("http", "https") or not host or parsed.username or parsed.password:
            raise ValueError("Недопустимый URL: разрешены только http/https ссылки на площадки недвижимости")
        if not any(host == d or host.endswith(f".{d}") for d in _ALLOWED_REALTY_DOMAINS):
            raise ValueError(
                f"Недопустимый домен URL '{host}': разрешены только домены {', '.join(_ALLOWED_REALTY_DOMAINS)}"
            )
        return cleaned


class CheckActualityResponse(BaseModel):
    """Результат живой проверки актуальности и обновления истории цен."""
    offer_id: str
    city: str
    source: str
    is_closed: bool
    status: str
    actual_price: Optional[float] = None
    price_old: Optional[float] = None
    price_change_pct: Optional[float] = None
    first_seen_at: Optional[str] = None
    last_checked_at: str
    closed_at: Optional[str] = None
    days_on_market: int = 0
    price_changed: bool = False
    price_history: List[PriceHistoryPoint] = Field(default_factory=list)
    message: str = ""


class PriceHistoryResponse(BaseModel):
    """История изменения цены для конкретного объявления."""
    offer_id: str
    city: str
    history: List[PriceHistoryPoint] = Field(default_factory=list)


class GeoJSONGeometry(BaseModel):
    type: str = "Polygon"
    coordinates: List[List[List[float]]]


class GeoJSONFeature(BaseModel):
    type: str = "Feature"
    id: str
    properties: Dict[str, Any]
    geometry: GeoJSONGeometry


class H3LayerGeoJSONResponse(BaseModel):
    """GeoJSON FeatureCollection с полигонами гексагонов H3, ценами и метрикой ликвидности."""
    type: str = "FeatureCollection"
    resolution: int
    slice: Literal["all", "active", "closed"] = "all"
    city: str = "moscow"
    total_hexagons: int
    features: List[GeoJSONFeature]


class ModelInfoResponse(BaseModel):
    """Метаинформация о развернутых моделях машинного обучения по всем городам."""
    model_type: str
    trained_city: str
    n_train_samples: int
    n_total_samples: Optional[int] = None
    active_count: Optional[int] = None
    closed_count: Optional[int] = None
    validation_strategy: str
    metrics: Dict[str, Any]
    features_count: int
    h3_resolutions: List[int]
    nlp_total_importance_pct: Optional[float] = None
    slice_error_analysis: Optional[Dict[str, Any]] = None
    top_features: Optional[List[Dict[str, Any]]] = None
    cities: Optional[Dict[str, Any]] = None



class MarketOnlyModelInfoResponse(BaseModel):
    """Capability for a city without a verified forecasting model."""
    city: Literal['engels'] = ENGELS
    city_display_name: str = 'Энгельс'
    trained_city: None = None
    model_type: None = None
    forecast_supported: Literal[False] = False
    market_supported: bool = False
    live_market_supported: bool = False
    map_supported: bool = False
    districts_supported: Literal[False] = False
    archival_market_supported: bool = False
    market_observation_scope: Literal['historical_only'] | None = None
    availability_evaluated: Literal[False] | None = None
    archival_price_observations: int = 0
    archival_first_day: date | None = None
    archival_last_day: date | None = None
    metrics: Dict[str, Any] = Field(default_factory=dict)
