"""One read-only projection of the local OSM district snapshot and dated market observations."""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, timedelta
from functools import lru_cache
from math import floor, isfinite
from pathlib import Path
from statistics import median
from threading import Lock

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse

from . import district_snapshot as snapshot
from .market_analytics import _load as _analytics
from .market_map import Filters, filters
from .market_city import ENGELS, require_market_city
from .radar_readonly import _market_day
from .valuation_catalog import City, _catalog, ROOT as DATA_ROOT, _file_signature

router = APIRouter(prefix='/api/v1/market-map', tags=['Administrative districts'])
ROOT = Path(__file__).with_name('district_boundaries')
COUNTS = {'moscow': 132, 'spb': 18, 'saratov': 6}
MIN_SAMPLE = 3
STEP = .025
_locks = {city: Lock() for city in COUNTS}
_indexes = {}


def _key(x, y):
    return floor(x / STEP), floor(y / STEP)


def _edge_bands(ring):
    # The crossing rule is unchanged. An edge can only intersect the ray
    # inside its latitude span; narrow bands avoid scanning an entire ring.
    bands = defaultdict(list)
    for (px, py), (nx, ny) in zip(ring, ring[1:]):
        if py == ny:
            continue
        lo, hi = sorted((floor(py * 500), floor(ny * 500)))
        edge = px, py, nx, ny
        for band in range(lo, hi + 1):
            bands[band].append(edge)
    return bands


def _contains(bands, x, y):
    inside = False
    for px, py, nx, ny in bands.get(floor(y * 500), ()):
        if (ny > y) != (py > y) and x < (px - nx) * (y - ny) / (py - ny) + nx:
            inside = not inside
    return inside


def _bounds(ring):
    return min(x for x, _ in ring), min(y for _, y in ring), max(x for x, _ in ring), max(y for _, y in ring)


class Districts:
    def __init__(self, value, city):
        self.payload = value
        self.grid = defaultdict(list)
        self.ids = []
        features = value['features']
        if value['type'] != 'FeatureCollection' or value['city'] != city or len(features) != COUNTS[city]:
            raise ValueError('incomplete district collection')
        names = set()
        for feature in features:
            district = feature['id']
            props, shape = feature['properties'], feature['geometry']
            name = props['name']
            if (not isinstance(district, str) or district in self.ids or not isinstance(name, str) or
                    not name.strip() or name.casefold() in names):
                raise ValueError('missing or duplicate district')
            self.ids.append(district)
            names.add(name.casefold())
            polygons = shape['coordinates'] if shape['type'] == 'MultiPolygon' else (
                [shape['coordinates']] if shape['type'] == 'Polygon' else [])
            if not polygons or any(not polygon for polygon in polygons):
                raise ValueError('district has no polygon')
            for polygon in polygons:
                for ring in polygon:
                    if (len(ring) < 4 or ring[0] != ring[-1] or any(
                            not (isfinite(x) and isfinite(y) and 25 <= x <= 55 and 45 <= y <= 65) for x, y in ring)):
                        raise ValueError('invalid ring')
                xmin, ymin, xmax, ymax = _bounds(polygon[0])
                left, bottom = _key(xmin, ymin)
                right, top = _key(xmax, ymax)
                bands = [_edge_bands(ring) for ring in polygon]
                for i in range(left, right + 1):
                    for j in range(bottom, top + 1):
                        self.grid[i, j].append((district, (xmin, ymin, xmax, ymax), bands))

    def locate(self, x, y):
        found = None
        for district, (xmin, ymin, xmax, ymax), polygon in self.grid.get(_key(x, y), ()):
            if (xmin <= x <= xmax and ymin <= y <= ymax and _contains(polygon[0], x, y)
                    and not any(_contains(ring, x, y) for ring in polygon[1:])):
                # An overlapping (ambiguous) point is never counted in two districts.
                if found is not None and found != district:
                    return None
                found = district
        return found


@lru_cache(maxsize=3)
def _boundaries(city, signature):
    try:
        return Districts(json.loads((ROOT / f'{city}.geojson').read_text(encoding='utf-8')), city)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise HTTPException(503, 'Локальная карта границ недоступна.') from exc


def boundaries(city):
    if city == ENGELS:
        require_market_city(city)
        raise HTTPException(404, 'Для Энгельса нет проверенных границ административных районов.')
    try:
        return _boundaries(city, _file_signature(ROOT / f'{city}.geojson'))
    except OSError as exc:
        raise HTTPException(503, 'Локальная карта границ недоступна.') from exc


class DistrictObservations:
    def __init__(self, city, layer, catalog, history):
        self.city, self.ids, self.end = city, layer.ids, history.last_day
        self.rows = defaultdict(list)
        self.without_district = 0
        self.cached = {}
        by_point = {}
        for key, row in catalog.by_id.items():
            track = history.offers.get(key)
            if (getattr(row, 'review_reason', None) or row.is_share or track is None or row.latitude is None or row.longitude is None or not row.area_total):
                continue
            point = (row.longitude, row.latitude)
            if point not in by_point:
                by_point[point] = layer.locate(*point)
            district = by_point[point]
            if district is None:
                self.without_district += 1
                continue
            # Days are normalized like the existing analytics for this city; on a given day
            # only the last trusted price of an offer is used. Withdrawals never become prices.
            days = {}
            status = 'unknown'
            for stamp, (value, state) in sorted(track.events.items()):
                day = _market_day(stamp, city)
                if not self.end or day > self.end:
                    continue
                if state in {'observed', 'withdrawn'}:
                    status = state
                if state == 'observed' and value is not None:
                    age = (self.end - day).days
                    if age < 90:  # widest period accepted by /districts
                        days[age] = (age, value, stamp)
            if days:
                self.rows[district].append((row.rooms, row.area_total, tuple(days.values()), status))

    def dump(self):
        return {'end': self.end.isoformat() if self.end else None, 'rows': self.rows}

    @classmethod
    def from_snapshot(cls, city, layer, raw):
        if not isinstance(raw, dict):
            return None
        try:
            end = date.fromisoformat(raw['end']) if raw['end'] is not None else None
            rows = raw['rows']
            if not isinstance(rows, dict) or set(rows).difference(layer.ids) or (not end and rows):
                return None
            for group in rows.values():
                if not isinstance(group, list):
                    return None
                for rooms, area, days, status in group:
                    if ((rooms is not None and (type(rooms) is not int or not 0 <= rooms <= 10))
                            or type(area) not in (int, float) or not 10 <= area <= 500
                            or status not in {'unknown', 'observed', 'withdrawn'}
                            or not isinstance(days, list) or not days or len(days) > 90):
                        return None
                    previous = 90
                    for age, price, stamp in days:
                        if (type(age) is not int or not 0 <= age < previous
                                or type(price) not in (int, float) or not 1 <= price <= 1e11
                                or not isinstance(stamp, str) or not stamp.endswith('+00:00')
                                or _market_day(stamp, city) != end - timedelta(days=age)):
                            return None
                        previous = age
            entry = cls.__new__(cls)
            entry.city, entry.ids, entry.end = city, layer.ids, end
            entry.rows, entry.cached = rows, {}
            return entry
        except (ValueError, KeyError, TypeError, OverflowError):
            return None

    def report(self, params, period):
        key = (params.slice, params.min_price, params.max_price, params.min_area, params.max_area, params.rooms, period)
        cached = self.cached.get(key)
        if cached is not None:
            return cached
        start = self.end - timedelta(days=period - 1) if self.end else None
        result, total = [], 0
        for district in self.ids:
            prices, changes = [], []
            latest_stamp = None
            if start:
                for rooms, area, days, state in self.rows.get(district, ()):
                    if (params.rooms is not None and rooms != params.rooms
                            or params.min_area is not None and area < params.min_area
                            or params.max_area is not None and area > params.max_area):
                        continue
                    observations = [(value, stamp) for age, value, stamp in days if age < period]
                    if not observations:
                        continue
                    if params.slice != 'all':
                        if state != ('observed' if params.slice == 'active' else 'withdrawn'):
                            continue
                    price, stamp = observations[-1]
                    if (params.min_price is not None and price < params.min_price
                            or params.max_price is not None and price > params.max_price):
                        continue
                    prices.append(price / area)
                    latest_stamp = max(latest_stamp or stamp, stamp)
                    if len(observations) > 1:
                        changes.append(100 * (price / observations[0][0] - 1))
            n = len(prices)
            total += n
            result.append({'id': district, 'listings_count': n, 'observed_at': latest_stamp,
                           'median_price_per_m2': round(median(prices), 2) if n >= MIN_SAMPLE else None,
                           'paired_count': len(changes),
                           'change_pct': round(median(changes), 3) if len(changes) >= MIN_SAMPLE else None})
        response = {'city': self.city, 'period': period, 'period_start': start.isoformat() if start else None,
                    'period_end': self.end.isoformat() if self.end else None, 'min_sample': MIN_SAMPLE,
                    'listings_count': total, 'districts': result}
        if len(self.cached) >= 16:
            self.cached.clear()
        self.cached[key] = response
        return response


@router.get('/district-boundaries')
def district_boundaries(city: City):
    return JSONResponse(boundaries(city).payload, headers={'Cache-Control': 'public, max-age=3600'})


def _sources(city):
    return (ROOT / f'{city}.geojson', DATA_ROOT / 'processed' / city / 'enriched_listings.csv',
            *(DATA_ROOT / folder / city / filename for folder in ('processed', 'raw')
              for filename in ('price_history.jsonl', 'actuality_state.jsonl')))


def _projection(city):
    paths = _sources(city)
    with _locks[city]:
        for _attempt in range(2):
            signature = tuple(_file_signature(path) for path in paths)
            if signature[0] is None or signature[1] is None:
                break
            entry = _indexes.get(city)
            if entry is not None and entry[0] == signature:
                return entry[1]
            layer = boundaries(city)
            try:
                path = snapshot.cache_file(city, DATA_ROOT)
            except (OSError, RuntimeError, ValueError):
                path = None
            version = snapshot.fingerprint(city, paths) if path else None
            projection = DistrictObservations.from_snapshot(city, layer, snapshot.restore(path, version)) if path else None
            rebuild = projection is None
            if rebuild:
                history = _analytics(city)
                if history is None:
                    break
                projection = DistrictObservations(city, layer, _catalog(city), history)
            # Refuse a mixed epoch if the source was replaced while being processed.
            if signature != tuple(_file_signature(path) for path in paths):
                continue
            if rebuild and path:
                snapshot.store(path, version, projection.dump())
                if signature != tuple(_file_signature(source) for source in paths):
                    continue
            _indexes[city] = (signature, projection)
            return projection
    raise HTTPException(503, 'Локальные наблюдения недоступны или обновляются.')


@router.get('/districts')
def district_stats(params: Filters = Depends(filters), period: int = Query(7, ge=7, le=90)):
    if params.city == ENGELS:
        boundaries(params.city)  # Returns the explicit unavailable response, not Saratov districts.
    try:
        projection = _projection(params.city)
    except OSError as exc:
        raise HTTPException(503, 'Не удалось прочитать данные районов.') from exc
    return JSONResponse(projection.report(params, period))
