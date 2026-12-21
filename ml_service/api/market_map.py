"""Read-only map projections of the local listing catalogue and observed asking prices."""

from __future__ import annotations

import csv
import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from threading import Lock
from typing import Literal

import h3
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse

from . import offer_quality as quality
from .market_city import ENGELS, City, engels_boundary, matching_event, require_market_city
from .valuation_catalog import Record, _catalog, _parse_observed_at, _number, _status, _timestamp, _file_signature as _signature

ROOT = Path(__file__).resolve().parents[2] / 'data'
BBOX = {'moscow': (55.1, 56.2, 36.7, 38.4), 'spb': (59.45, 60.35, 29.4, 31.1),
        'saratov': (51.2, 52.1, 45.5, 49.0), ENGELS: (51.0, 52.0, 45.7, 47.0)}
MIN_PAIRS = 3
router = APIRouter(prefix='/api/v1/market-map', tags=['Market map'])
_cache = {}
_locks = {city: Lock() for city in BBOX}


@dataclass(frozen=True, slots=True)
class Filters:
    city: City
    resolution: Literal[8, 9]
    slice: Literal['all', 'active', 'closed']
    min_price: float | None = None
    max_price: float | None = None
    min_area: float | None = None
    max_area: float | None = None
    rooms: int | None = None

    def includes(self, row: Record):
        return ((self.slice == 'all' or row.status == ('observed' if self.slice == 'active' else 'withdrawn'))
                and (self.min_price is None or row.price >= self.min_price)
                and (self.max_price is None or row.price <= self.max_price)
                and (self.min_area is None or row.area_total >= self.min_area)
                and (self.max_area is None or row.area_total <= self.max_area)
                and (self.rooms is None or row.rooms == self.rooms))


def filters(city: City, resolution: int = Query(8, ge=8, le=9),
            slice: Literal['all', 'active', 'closed'] = 'all',
            min_price: float | None = Query(None, ge=0, le=1e11), max_price: float | None = Query(None, ge=0, le=1e11),
            min_area: float | None = Query(None, ge=0, le=500), max_area: float | None = Query(None, ge=0, le=500),
            rooms: int | None = Query(None, ge=0, le=10)):
    for minimum, maximum in ((min_price, max_price), (min_area, max_area)):
        if minimum is not None and maximum is not None and minimum > maximum:
            raise HTTPException(422, 'Нижняя граница не может быть больше верхней.')
    return Filters(city, resolution, slice, min_price, max_price, min_area, max_area, rooms)


def _latest(rows):
    return max((row.observed_at for row in rows if row.observed_at), key=_timestamp, default=None)


def _distinct_prices(observations, start, end):
    return [(date, price) for date, price in observations if start <= date <= end]


def _paired_changes(items, history, start, end):
    if start is None or end is None:
        return []
    days = (end - start).days
    edge = timedelta(days=min(7, days // 3))
    span = timedelta(days=max(3, days // 2))
    changes = []
    for row in items:
        prices = _distinct_prices(history.get((row.source, row.offer_id), ()), start, end)
        if len(prices) < 2:
            continue
        (first, before), (last, after) = prices[0], prices[-1]
        if before is None or after is None or first.date() == last.date():
            continue
        if first - start > edge or end - last > edge or last - first < span:
            continue
        changes.append(100 * (after / before - 1))
    return changes


class MarketData:
    def __init__(self, city, catalog, history_paths, infrastructure_paths):
        min_y, max_y, min_x, max_x = BBOX[city]
        self.cells = {8: defaultdict(list), 9: defaultdict(list)}
        eligible = {}
        for key, row in catalog.by_id.items():
            y, x = row.latitude, row.longitude
            if (row.review_reason or row.is_share or not row.price or not row.area_total or y is None or x is None
                    or not (min_y <= y <= max_y and min_x <= x <= max_x)):
                continue
            cell = h3.latlng_to_cell(y, x, 9)
            self.cells[9][cell].append(row)
            self.cells[8][h3.latlng_to_cell(y, x, 8)].append(row)
            eligible[key] = row

        observations = defaultdict(dict)
        def add(key, timestamp, price):
            existing = observations[key]
            # Conflicting price/status at the same instant is not a trusted observation.
            if timestamp in existing and existing[timestamp] != price:
                existing[timestamp] = None
            else:
                existing[timestamp] = price

        for path in history_paths:
            if not path.is_file():
                continue
            with path.open(encoding='utf-8') as file:
                for line in file:
                    try:
                        value = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(value, dict) or quality.failed_check(value):
                        continue
                    key = (str(value.get('source') or ''), str(value.get('offer_id') or ''))
                    if key not in eligible or not matching_event(value, city):
                        continue
                    stamp = _parse_observed_at(value.get('checked_at') or value.get('last_checked_at'))
                    state = _status(value.get('is_closed'))
                    price = _number(value.get('price'), 1, 1e11)
                    if stamp and (state == 'withdrawn' or (state == 'observed' and price)):
                        add(key, stamp.astimezone(timezone.utc), price if state == 'observed' else None)
        catalog_anchor = None
        for key, row in eligible.items():
            # Reuse known latest dates only. The enriched CSV does not assert a price at parsed_at
            # when a later check was already applied; do not manufacture a starting quote.
            if row.observed_at and row.status != 'unknown':
                stamp = datetime.fromisoformat(row.observed_at).astimezone(timezone.utc)
                if key in observations:
                    add(key, stamp, row.price if row.status == 'observed' else None)
                elif row.status == 'observed' and (catalog_anchor is None or stamp > catalog_anchor):
                    # A standalone quote can anchor the city's calendar but cannot form a pair.
                    catalog_anchor = stamp
        self.history = {key: tuple(sorted(seq.items())) for key, seq in observations.items() if len(seq) > 1}
        log_anchor = max((timestamp for seq in observations.values() for timestamp, price in seq.items() if price is not None), default=None)
        self.price_as_of = max((stamp for stamp in (catalog_anchor, log_anchor) if stamp is not None), default=None)
        self.observed_at = _latest(eligible.values())
        self.infrastructure = {8: {}, 9: {}}
        for res, path in infrastructure_paths:
            if not path.is_file():
                continue
            with path.open(encoding='utf-8-sig', newline='') as file:
                for row in csv.DictReader(file):
                    value = _number(row.get('urban_quality_index_mean'), 0, 100)
                    if value is not None:
                        self.infrastructure[res][row.get(f'h3_res{res}')] = value


def _market(city):
    catalog = _catalog(city)
    history = tuple(ROOT / folder / city / filename for folder in ('processed', 'raw')
                    for filename in ('price_history.jsonl', 'actuality_state.jsonl'))
    infra = () if city == ENGELS else tuple((res, ROOT / 'processed' / city / f'h3_res{res}_analytics.csv') for res in (8, 9))
    try:
        signature = tuple(_signature(path) for path in (*history, *(path for _, path in infra)))
        with _locks[city]:
            cached = _cache.get(city)
            if cached and cached[0] is catalog and cached[1] == signature:
                return cached[2]
            market = MarketData(city, catalog, history, infra)
            _cache[city] = (catalog, signature, market)
            return market
    except (OSError, UnicodeError, csv.Error) as exc:
        raise HTTPException(503, 'Не удалось прочитать данные карты.') from exc


@router.get('/city-boundary')
def city_boundary(city: City):
    """An official city outline is not a set of administrative districts."""
    require_market_city(city)
    boundary = engels_boundary() if city == ENGELS else None
    if not boundary:
        raise HTTPException(404, 'Проверенная граница города в WGS84 недоступна.')
    return JSONResponse(boundary[0], headers={'Cache-Control': 'public, max-age=3600'})


@router.get('/layers')
def map_layers(params: Filters = Depends(filters), min_listings: int = Query(1, ge=1, le=50),
               period: int = Query(7, ge=7, le=90)):
    market = _market(params.city)
    end = market.price_as_of
    start = end - timedelta(days=period) if end else None
    features, latest = [], None
    listings_count = 0
    for cell, candidates in market.cells[params.resolution].items():
        items = [row for row in candidates if params.includes(row)]
        count = len(items)
        if count < min_listings:
            continue
        observed_at = _latest(items)
        if _timestamp(observed_at) > _timestamp(latest):
            latest = observed_at
        prices = [row.price / row.area_total for row in items]
        active, closed = sum(row.status == 'observed' for row in items), sum(row.status == 'withdrawn' for row in items)
        pairs = _paired_changes(items, market.history, start, end)
        lat, lon = h3.cell_to_latlng(cell)
        ring = [[lng, lat] for lat, lng in h3.cell_to_boundary(cell)]
        ring.append(ring[0])
        quality = market.infrastructure[params.resolution].get(cell)
        features.append({'type': 'Feature', 'id': cell, 'geometry': {'type': 'Polygon', 'coordinates': [ring]}, 'properties': {
            'h3_index': cell, 'centroid_lat': lat, 'centroid_lon': lon, 'listings_count': count,
            'median_price_per_m2': median(prices), 'mean_price_per_m2': sum(prices) / count,
            'urban_quality_index': quality if quality is not None else 0, 'infrastructure_available': quality is not None,
            'active_count': active, 'closed_count': closed, 'unknown_count': count - active - closed,
            'liquidity_pct': 100 * closed / (active + closed) if active + closed else None,
            'observed_at': observed_at, 'paired_count': len(pairs),
            'change_pct': round(median(pairs), 3) if len(pairs) >= MIN_PAIRS else None,
        }})
        listings_count += count
    # GeoJSON is already composed of JSON primitives; avoid a second recursive conversion.
    return JSONResponse({'type': 'FeatureCollection', 'city': params.city, 'resolution': params.resolution, 'slice': params.slice,
            'total_hexagons': len(features), 'listings_count': listings_count, 'observed_at': latest,
            'catalog_observed_at': market.observed_at, 'period_start': start.isoformat() if start else None,
            'period_end': end.isoformat() if end else None, 'min_pairs': MIN_PAIRS, 'features': features})


@router.get('/areas/{cell}')
def map_listings(cell: str, params: Filters = Depends(filters), limit: int = Query(12, ge=1, le=36),
                 offset: int = Query(0, ge=0)):
    if not h3.is_valid_cell(cell) or h3.get_resolution(cell) != params.resolution:
        raise HTTPException(422, 'Эта область не относится к выбранному масштабу.')
    market = _market(params.city)
    items = sorted((row for row in market.cells[params.resolution].get(cell, ()) if params.includes(row)),
                   key=lambda row: (-_timestamp(row.observed_at), row.offer_id, row.source))
    return {'total': len(items), 'observed_at': _latest(items),
            'items': [row.as_response(params.city) for row in items[offset:offset + limit]]}
