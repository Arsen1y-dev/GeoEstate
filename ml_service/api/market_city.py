"""Market scope is not a list of deployed models. Engels admission fails closed."""

from __future__ import annotations

import json
import math
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Literal

from fastapi import HTTPException

City = Literal['moscow', 'spb', 'saratov', 'engels']
LEGACY_CITIES = ('moscow', 'spb', 'saratov')
ENGELS = 'engels'
HISTORICAL_ONLY = 'historical_only'
ENGELS_MODEL_UNAVAILABLE = 'Для Энгельса пока нет проверенной модели оценки.'
# A versioned, independently verified WGS84 asset only. The official native
# МСК-64 points and approximate transformations must never be used here.
ENGELS_BOUNDARY = Path(__file__).with_name('district_boundaries') / 'engels-city.geojson'
LOCALITY_FIELDS = {'city', 'locality', 'locality_evidence', 'coordinate_evidence', 'observation_scope'}
EXACT_SETTLEMENT = frozenset({'gar_settlement', 'marketplace_structured_settlement'})
EXACT_POINT = frozenset({'gar_address_point', 'marketplace_settlement_address_point'})


def engels_enabled():
    return os.environ.get('GEOESTATE_ENABLE_ENGELS') == '1'


def require_market_city(city):
    if city == ENGELS and not engels_enabled():
        raise HTTPException(503, 'Рынок Энгельса пока не открыт.')


def require_model_city(city):
    if city == ENGELS:
        raise HTTPException(503, ENGELS_MODEL_UNAVAILABLE)


def _position(latitude, longitude):
    try:
        y, x = float(latitude), float(longitude)
    except (TypeError, ValueError):
        return None
    # A regional plausibility check, never a locality membership test.
    if not (51 <= y <= 52 and 45.7 <= x <= 47):
        return None
    return y, x


def boundary_signature():
    try:
        stat = ENGELS_BOUNDARY.stat()
        return ENGELS_BOUNDARY, stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns
    except OSError:
        return None


@lru_cache(maxsize=3)
def _load_boundary(signature):
    if not signature or signature[3] > 4_000_000:
        return None
    try:
        payload = json.loads(signature[0].read_text(encoding='utf-8'))
        provenance = payload['provenance']
        if (payload['type'] != 'FeatureCollection' or payload['city'] != ENGELS
                or payload['scope'] != 'city_proper' or provenance['verification'] != 'official_wgs84_verified'
                or payload.get('crs') is not None or len(payload['features']) != 1):
            return None
        feature, = payload['features']
        geometry = feature['geometry']
        kind = geometry['type']
        polygons = [geometry['coordinates']] if kind == 'Polygon' else geometry['coordinates'] if kind == 'MultiPolygon' else []
        if not polygons or any(not poly for poly in polygons):
            return None
        for polygon in polygons:
            for ring in polygon:
                if len(ring) < 4 or ring[0] != ring[-1] or any(
                    not isinstance(v, (int, float)) or not math.isfinite(v) for xy in ring for v in xy
                ) or any(_position(y, x) is None for x, y in ring):
                    return None
        if boundary_signature() != signature:
            return None
        return payload, tuple(tuple(tuple(tuple(xy) for xy in ring) for ring in poly) for poly in polygons)
    except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError, RecursionError):
        return None


def engels_boundary():
    return _load_boundary(boundary_signature())


def _in_ring(ring, x, y):
    inside = False
    for (a, b), (c, d) in zip(ring, ring[1:]):
        cross = (x - a) * (d - b) - (y - b) * (c - a)
        if abs(cross) <= 1e-14 and min(a, c) <= x <= max(a, c) and min(b, d) <= y <= max(b, d):
            return None  # A point on any edge is not sufficient evidence.
        if (d > y) != (b > y) and x < a + (c - a) * (y - b) / (d - b):
            inside = not inside
    return inside


def is_historical(row):
    return row.get('observation_scope') == HISTORICAL_ONLY


def engels_historical_row(row):
    # This aggregate-only import contract deliberately requires the offline
    # exact settlement/building GAR validation, not a dot or raw address text.
    return (row.get('city') == ENGELS and is_historical(row)
            and row.get('locality_evidence') == 'gar_settlement'
            and str(row.get('locality') or '').strip().casefold() == 'энгельс')


def engels_row(row, boundary):
    """Return (confirmed, verified map point). City labels/free-text alone never suffice."""
    if row.get('city') != ENGELS or is_historical(row):
        return False, None
    point = _position(row.get('latitude'), row.get('longitude'))
    evidence = row.get('locality_evidence')
    locality = str(row.get('locality') or '').strip().casefold()
    exact_locality = (isinstance(evidence, str) and evidence in EXACT_SETTLEMENT
                      and re.fullmatch(r'(?:(?:г\.|город)\s*)?энгельс', locality) is not None)
    if locality and isinstance(evidence, str) and evidence in EXACT_SETTLEMENT and not exact_locality:
        return False, None  # Explicit provenance from a different settlement conflicts with the city tag.
    if boundary and point:
        y, x = point
        matches = [polygon for polygon in boundary[1] if _in_ring(polygon[0], x, y) is True
                   and all(_in_ring(ring, x, y) is False for ring in polygon[1:])]
        if len(matches) == 1:
            return True, point
        # When validated geography and a supplied point disagree, do not erase
        # the contradiction or give it a map position.
        return False, None
    if not exact_locality:
        return False, None
    # Accept precise settlement proof before a city polygon is ready. Preserve a
    # map pin only when the source explicitly tied that point to this address and
    # settlement. A search centroid or inherited coordinates are not trusted.
    coordinate_evidence = row.get('coordinate_evidence')
    trusted_point = isinstance(coordinate_evidence, str) and coordinate_evidence in EXACT_POINT
    return True, point if trusted_point else None


def matching_event(row, city):
    value = row.get('city')
    return value == ENGELS and not is_historical(row) if city == ENGELS else not value or value == city
