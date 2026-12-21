"""
FastAPI микросервис предиктивной оценки недвижимости, геопространственного анализа (XAI)
и сквозного трекинга актуальности объявлений (Lifecycle & Price History).
ВКР: Оценка рыночной стоимости на основе мультимодальных данных (табличные + H3 + OSM + NLP).
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Literal, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
import uvicorn

from ml_service.api.inference import ModelCityUnavailable, RealEstateInferenceEngine
from ml_service.api.market_city import ENGELS, HISTORICAL_ONLY, engels_enabled, require_market_city, require_model_city
from ml_service.api.valuation_catalog import engels_observed_rows, router as valuation_catalog_router
from ml_service.api.market_map import Filters, map_layers, router as market_map_router
from ml_service.api.market_districts import router as market_districts_router
from ml_service.api.radar_readonly import OFFER_NUMBER, SOURCES, engels_offer_history, router as radar_readonly_router
from ml_service.api.market_analytics import _load as _analytics, router as market_analytics_router
from ml_service.api.research_evidence import router as research_evidence_router
from ml_service.api.schemas import (
    AnomaliesResponse,
    ApartmentFeatureInput,
    CheckActualityRequest,
    CheckActualityResponse,
    ExplanationResponse,
    H3LayerGeoJSONResponse,
    MarketOnlyModelInfoResponse,
    ModelInfoResponse,
    PredictionResponse,
    PriceHistoryResponse,
    normalize_city_name,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("MLServiceAPI")

inference_engine: Optional[RealEstateInferenceEngine] = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Инициализация мультигородских моделей при старте и освобождение ресурсов при завершении."""
    global inference_engine
    logger.info("Запуск сервиса: загрузка CatBoost (3 города), TreeSHAP и OSM KD-Trees...")
    inference_engine = RealEstateInferenceEngine()
    logger.info("Сервис успешно инициализирован (города: %s).", list(inference_engine.models.keys()))
    yield
    logger.info("Завершение работы сервиса...")


app = FastAPI(
    title="Real Estate Spatial ML & XAI Service",
    description=(
        "Мультигородской микросервис интеллектуальной оценки стоимости недвижимости (Москва, СПб, Саратов), "
        "декомпозиции факторов ценообразования (TreeSHAP), геопространственного анализа (Uber H3 + OSM) "
        "и живого трекинга актуальности/истории цен."
    ),
    version="2.0.0",
    lifespan=lifespan,
)

app.include_router(valuation_catalog_router)
app.include_router(market_map_router)
app.include_router(market_districts_router)
app.include_router(radar_readonly_router)
app.include_router(market_analytics_router)
app.include_router(research_evidence_router)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def get_engine() -> RealEstateInferenceEngine:
    if inference_engine is None:
        raise HTTPException(status_code=503, detail="Движок инференса еще не инициализирован")
    return inference_engine


def _validate_city_or_422(city: Optional[str]) -> str:
    try:
        return normalize_city_name(city)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.get("/", tags=["Health"])
async def root():
    """Корневой эндпоинт со статусом сервиса."""
    return {
        "status": "online",
        "service": "Real Estate Spatial ML & XAI Service",
        "version": "2.0.0",
        "docs_url": "/docs",
    }


@app.get("/health", tags=["Health"])
async def health_check():
    """Проверка жизнеспособности (Health check) для Docker/k8s."""
    engine = get_engine()
    is_ready = bool(engine.models) and bool(engine.spatial_engines)
    return {
        "status": "healthy" if is_ready else "degraded",
        "model_loaded": engine.model is not None,
        "explainer_loaded": engine.explainer is not None,
        "loaded_cities": sorted(engine.models.keys()),
    }


def _check_model_point(apartment):
    from .offer_quality import outside_scope
    require_model_city(apartment.city)
    if outside_scope(apartment.city, apartment.latitude, apartment.longitude):
        raise HTTPException(422, 'Адрес за пределами покрытия модели. Проверьте город и точку на карте.')


@app.post("/api/v1/predict", response_model=PredictionResponse, tags=["ML Inference"])
async def predict_price(apartment: ApartmentFeatureInput):
    """Предиктивная оценка рыночной стоимости квартиры реальной моделью города."""
    _check_model_point(apartment)
    engine = get_engine()
    try:
        return engine.predict(apartment)
    except ModelCityUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        logger.exception("Ошибка при инференсе модели")
        raise HTTPException(status_code=500, detail=f"Ошибка инференса: {str(e)}")


@app.post("/api/v1/explain", response_model=ExplanationResponse, tags=["XAI Explainability"])
async def explain_price(apartment: ApartmentFeatureInput):
    """Декомпозиция факторов ценообразования через алгоритм TreeSHAP."""
    _check_model_point(apartment)
    engine = get_engine()
    try:
        return engine.explain(apartment)
    except ModelCityUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        logger.exception("Ошибка при расчете SHAP-объяснения")
        raise HTTPException(status_code=500, detail=f"Ошибка XAI: {str(e)}")


@app.get("/api/v1/anomalies", response_model=AnomaliesResponse, tags=["Investment Analytics"])
async def get_investment_anomalies(
    limit: int = Query(50, ge=1, le=500, description="Количество возвращаемых предложений"),
    min_undervalued_pct: float = Query(15.0, ge=5.0, le=90.0, description="Минимальный процент недооценки"),
    city: str = Query("moscow", description="Целевой город: moscow, spb, saratov, engels"),
    include_closed: bool = Query(True, description="Включать архивные/проданные объекты (is_closed=true)"),
    only_closed: bool = Query(False, description="Возвращать только архивные/проданные объекты (is_closed=true)"),
):
    """Поиск недооцененных инвестиционных предложений (с поддержкой архивных сделок и истории цен)."""
    city_key = _validate_city_or_422(city)
    require_model_city(city_key)
    engine = get_engine()
    from .radar_readonly import _data
    return engine.get_anomalies(
        eligible=_data(city_key).items,
        limit=limit,
        min_undervalued_pct=min_undervalued_pct,
        city=city_key,
        include_closed=include_closed,
        only_closed=only_closed,
    )


@app.post("/api/v1/check-actuality", response_model=CheckActualityResponse, tags=["Lifecycle & Actuality"])
async def check_offer_actuality(payload: CheckActualityRequest):
    """Живая проверка актуальности объявления (статус, смена цены, запись в price_history)."""
    if payload.city == ENGELS:
        raise HTTPException(503, "Живая перепроверка объявлений Энгельса пока не включена.")
    engine = get_engine()
    try:
        return engine.check_actuality(
            offer_id=payload.offer_id,
            city=payload.city,
            url=payload.url,
            source=payload.source,
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        logger.exception("Ошибка живой проверки актуальности")
        raise HTTPException(status_code=500, detail=f"Ошибка проверки актуальности: {str(e)}")


@app.get("/api/v1/price-history/{offer_id}", response_model=PriceHistoryResponse, tags=["Lifecycle & Actuality"])
async def get_offer_price_history(
    offer_id: str,
    city: str = Query("moscow", description="Целевой город: moscow, spb, saratov, engels"),
    source: str | None = None,
):
    """Возвращает хронологическую историю цен объявления."""
    city_key = _validate_city_or_422(city)
    if city_key == ENGELS:
        if not OFFER_NUMBER.fullmatch(offer_id) or source is not None and source not in SOURCES:
            raise HTTPException(422, "Некорректный номер или источник объявления.")
        return engels_offer_history(offer_id, source)
    engine = get_engine()
    return engine.get_price_history(offer_id=offer_id, city=city_key)


@app.get("/api/v1/h3-layers", response_model=H3LayerGeoJSONResponse, tags=["Spatial Layers"])
async def get_h3_layers(
    resolution: int = Query(8, ge=7, le=9, description="Разрешение H3 сетки (7, 8 или 9)"),
    min_listings: int = Query(1, ge=1, le=50, description="Минимум объявлений в гексагоне"),
    city: str = Query("moscow", description="Целевой город: moscow, spb, saratov, engels"),
    slice: Literal["all", "active", "closed"] = Query("all", description="Срез данных: all, active, closed"),
):
    """GeoJSON слой гексагонального покрытия Uber H3 с ликвидностью и срезами рынка."""
    city_key = _validate_city_or_422(city)
    if city_key == ENGELS:
        require_market_city(city_key)
        if resolution not in (8, 9):
            raise HTTPException(422, "В Энгельсе доступны масштабы H3 8 и 9.")
        data = map_layers(Filters(ENGELS, resolution, slice), min_listings=min_listings, period=7)
        return H3LayerGeoJSONResponse.model_validate_json(data.body)
    engine = get_engine()
    return engine.get_h3_layers(
        resolution=resolution,
        min_listings=min_listings,
        city=city_key,
        slice_type=slice,
    )


def _engels_model_info():
    rows = ()
    archive = None
    if engels_enabled():
        try:
            rows = engels_observed_rows()
        except HTTPException as error:
            if error.status_code != 503:
                raise
        index = _analytics(ENGELS)
        archive = index.archive if index and index.archive.price_observations else None
    return MarketOnlyModelInfoResponse(
        market_supported=bool(rows or archive),
        live_market_supported=bool(rows),
        map_supported=any(row.latitude is not None and row.longitude is not None for row in rows),
        archival_market_supported=archive is not None,
        market_observation_scope=HISTORICAL_ONLY if archive and not rows else None,
        availability_evaluated=False if archive and not rows else None,
        archival_price_observations=archive.price_observations if archive else 0,
        archival_first_day=archive.first_day if archive else None,
        archival_last_day=archive.last_day if archive else None,
    )


@app.get("/api/v1/model-info", response_model=ModelInfoResponse | MarketOnlyModelInfoResponse, tags=["Metadata"])
async def get_model_info(
    city: Optional[str] = Query(None, description="Целевой город: moscow, spb, saratov, engels"),
):
    """Метаинформация об обученных моделях по 3 городам, метриках Spatial CV и LightGBM сравнении."""
    city_key = _validate_city_or_422(city) if city is not None else None
    if city_key == ENGELS:
        return _engels_model_info()
    engine = get_engine()
    info = engine.get_model_info(city=city_key)
    if city_key is None and engels_enabled():
        capability = _engels_model_info()
        if capability.market_supported:
            info = info.model_copy(update={'cities': {**(info.cities or {}), ENGELS: capability.model_dump(mode='json')}})
    return info


@app.post("/api/v1/reload", tags=["Health"])
async def reload_inference_engine():
    """Горячая перезагрузка весов моделей и гео-слоев H3 после завершения Airflow DAG."""
    engine = get_engine()
    engine.reload()
    return {
        "status": "reloaded",
        "model_loaded": engine.model is not None,
        "loaded_cities": sorted(engine.models.keys()),
    }


if __name__ == "__main__":
    uvicorn.run("ml_service.api.main:app", host="0.0.0.0", port=8000, reload=True)
