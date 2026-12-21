"""Read-only listing snapshots used by the calculator, not by model inference."""

from __future__ import annotations

import csv
import json
import math
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from time import time
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from pipeline.engels_live.registry import KEY as EngelsHouseKey, address_key as engels_address_key

from . import offer_quality as quality, quality_projection
from .market_city import (City, ENGELS, LEGACY_CITIES, LOCALITY_FIELDS, boundary_signature, engels_boundary,
                          engels_row, matching_event, require_market_city)
Status = Literal['observed', 'withdrawn', 'unknown']
ROOT = Path(__file__).resolve().parents[2] / 'data'
RADIUS_KM = 1.5
GRID = 0.02
ENGELS_CONFIRMATION_TTL_SECONDS = 24 * 60 * 60
HOUSE_TYPES = {
    'монолитный': 'monolith', 'монолит': 'monolith', 'monolith': 'monolith',
    'кирпичный': 'brick', 'кирпич': 'brick', 'brick': 'brick',
    'панельный': 'panel', 'панель': 'panel', 'panel': 'panel',
}
YES = {'true', '1', '1.0', 'да', 'yes'}
NO = {'false', '0', '0.0', 'нет', 'no'}
COLUMN_NAMES = quality_projection.VALUATION_FIELDS | quality.FIELDS | {'url', 'address', 'latitude', 'longitude', 'is_closed', 'last_checked_at', 'checked_at',
                'parsed_at', 'price', 'rooms', 'area_total', 'floor', 'building_year', 'floors_total', 'building_type', 'is_share'}
router = APIRouter(prefix='/api/v1/valuation-catalog', tags=['Valuation catalog'])


class HouseFields(BaseModel):
    building_year: int | None = None
    floors_total: int | None = None
    building_type: str | None = None


class ListingSnapshot(BaseModel):
    offer_id: str
    source: str
    city: City
    address: str
    url: str
    status: Status
    availability: str = "unchecked"
    checked_at: str | None = None
    review_reason: str | None = None
    observed_at: str | None = None
    price: float | None = None
    latitude: float | None = None
    longitude: float | None = None
    rooms: int | None = None
    area_total: float | None = None
    floor: int | None = None
    valuation_fields: dict | None = None
    house: HouseFields
    distance_km: float | None = None


class EngelsObservationsResponse(BaseModel):
    items: list[ListingSnapshot]
    total: int


class ComparablesResponse(BaseModel):
    radius_km: float = RADIUS_KM
    items: list[ListingSnapshot]


def listing_key(value: str):
    """Only convert recognized marketplace URLs to identifiers; never fetch URLs."""
    value = value.strip()
    prefix = 'https://realty.yandex.ru/offer/'
    if value.startswith(prefix):
        offer_id = value[len(prefix):].removesuffix('/')
        if 1 <= len(offer_id) <= 32 and offer_id.isascii() and offer_id.isdigit():
            return ('yandex', offer_id), value
    try:
        url = urlsplit(value)
        host = url.hostname
        if url.scheme != 'https' or url.username or url.password or url.port is not None:
            return None
    except ValueError:
        return None
    path = url.path
    if host in {'realty.yandex.ru', 'www.realty.yandex.ru'}:
        pattern, source = r'/offer/(\d{1,32})/?', 'yandex'
    elif host in {'avito.ru', 'www.avito.ru', 'm.avito.ru'}:
        pattern, source = r'/(?:[^/]+/)*[^/]+_(\d{1,32})/?', 'avito'
    elif host in {'cian.ru', 'www.cian.ru', 'spb.cian.ru', 'saratov.cian.ru', 'm.cian.ru'}:
        pattern, source = r'/sale/flat/(\d{1,32})/?', 'cian'
    else:
        return None
    match = re.fullmatch(pattern, path)
    if not match:
        return None
    return (source, match[1]), f'https://{host}{path}'


def _address(value):
    return ' '.join(re.findall(r'[\w]+', (value or '').casefold().replace('ё', 'е')))


def _number(value, minimum, maximum, integer=False):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(n) or not minimum <= n <= maximum or (integer and not n.is_integer()):
        return None
    return int(n) if integer else n


def valuation_fields(row, total):
    """Only allow structured properties, never raw text, seller details or price."""
    result = {}
    for key,lo,hi in [('area_living',5,400),('area_kitchen',2,150),('ceiling_height',2.2,6),('building_year',1850,2030)]:
        value = _number(row.get(key),lo,hi,key=='building_year')
        if value is not None and (not key.startswith('area_') or total and value <= total):
            result[key] = value
    if total and result.get('area_living',0)+result.get('area_kitchen',0)>total+0.1:
        result.pop('area_living',None)
        result.pop('area_kitchen',None)
    for key in ('is_newbuilding','is_apartments','has_furniture','has_appliances'):
        value = str(row.get(key)).strip().casefold()
        if value in YES | NO:
            result[key] = value in YES
    for raw,key in [('elevator_passenger_count','has_passenger_elevator'),('elevator_cargo_count','has_freight_elevator')]:
        count = _number(row.get(raw),0,100,True)
        if count is not None:
            result[key] = count>0
    for raw,key,options in (
        ('building_type','building_type',HOUSE_TYPES),
        ('renovation','renovation',{'евроремонт':'euro','дизайнерский ремонт':'design','дизайнерский':'design','косметический ремонт':'cosmetic','требуется ремонт':'needs_repair'}),
        ('bathroom_type','bathroom_type',{'раздельный':'separate','совмещенный':'combined'}),
        ('windows_view','windows',{'во двор':'courtyard','на улицу':'street','во двор и на улицу':'both'}),
        ('housing_class','housing_class',{'эконом':'Эконом','комфорт':'Комфорт','бизнес':'Бизнес','элитный':'Элитный','премиум':'Премиум'}),
        ('parking_type','parking_underground',{'подземная':True}),
        ('deal_type','deal_direct',{'прямая продажа':True,'альтернатива':False})):
        value = str(row.get(raw) or '').strip().casefold().replace('ё','е')
        if value in options:
            result[key] = options[value]
    return result


def _parse_observed_at(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def _date(value):
    parsed = _parse_observed_at(value)
    return parsed.isoformat() if parsed else None


def _status(value):
    s = str(value).strip().lower()
    return 'withdrawn' if s in YES else 'observed' if s in NO else 'unknown'


def _observation(row):
    return _parse_observed_at(row.get('last_checked_at')) or _parse_observed_at(row.get('checked_at')) or _parse_observed_at(row.get('parsed_at'))


def _timestamp(value):
    return datetime.fromisoformat(value).timestamp() if value else -math.inf


@dataclass(slots=True, frozen=True)
class Record:
    offer_id: str
    source: str
    address: str
    url: str
    status: Status
    observed_at: str | None
    price: float | None
    latitude: float | None
    longitude: float | None
    rooms: int | None
    area_total: float | None
    floor: int | None
    year: int | None
    floors: int | None
    house_type: str | None
    is_share: bool
    engels_house: EngelsHouseKey | None = None

    review_reason: str | None = None
    checked_at: str | None = None

    repost: str = ''
    features: dict | None = None

    def as_response(self, city: City, distance=None):
        return ListingSnapshot(city=city, offer_id=self.offer_id, source=self.source, address=self.address,
            url=self.url, status=self.status, review_reason=self.review_reason, checked_at=self.checked_at,
            availability=quality.availability(self.status, self.checked_at), observed_at=self.observed_at, price=self.price,
            latitude=self.latitude, longitude=self.longitude, rooms=self.rooms, area_total=self.area_total,
            valuation_fields=self.features if distance is None and not self.review_reason else None,
            floor=self.floor, house=HouseFields(building_year=self.year, floors_total=self.floors,
                                               building_type=self.house_type), distance_km=distance)


def _grid(lat, lon):
    return math.floor(lat / GRID), math.floor(lon / GRID)


def _km(lat, lon, other_lat, other_lon):
    a = math.sin(math.radians(other_lat - lat) / 2) ** 2
    a += math.cos(math.radians(lat)) * math.cos(math.radians(other_lat)) * math.sin(math.radians(other_lon - lon) / 2) ** 2
    return 12742 * math.asin(math.sqrt(min(1, a)))


class Catalog:
    def __init__(self, path: Path, observations: tuple[Path, ...], city: City | None = None):
        self.by_id = {}
        self._by_address = None
        self._spatial = None
        self._index_lock = Lock()
        strict = city == ENGELS
        boundary = engels_boundary() if strict else None
        now = datetime.now(timezone.utc) if strict else None
        updates = {}
        unknown_checks = {}
        confirmed_prices = {}
        for p in observations:
            if not p.is_file():
                continue
            with p.open(encoding='utf-8') as file:
                for line in file:
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(row, dict) or quality.failed_check(row):
                        continue
                    if city and row.get('city') and row['city'] != city:
                        continue
                    if strict and not matching_event(row, city):
                        continue
                    key = (str(row.get('source') or ''), str(row.get('offer_id') or ''))
                    stamp = _observation(row)
                    if strict:
                        if not key[1] or stamp is None or stamp > now:
                            continue
                        if _status(row.get('is_closed')) == 'unknown':
                            observed = stamp.timestamp()
                            unknown_checks[key] = max(observed, unknown_checks.get(key, -math.inf))
                            continue
                    if key[1] and stamp:
                        observed = stamp.timestamp()
                        status, price = _status(row.get('is_closed')), _number(row.get('price'), 1, 1e11)
                        if status == 'unknown':
                            continue
                        if strict and status == 'observed' and price is not None:
                            if key not in confirmed_prices or observed > confirmed_prices[key][0]:
                                confirmed_prices[key] = (observed, price)
                        previous = updates.get(key)
                        if previous is None or observed > previous[0]:
                            updates[key] = (observed, stamp, price, status)
        original = path
        path = quality_projection.select(city,path)
        with path.open(encoding='utf-8-sig', newline='') as file:
            reader = csv.reader(file)
            fields = COLUMN_NAMES | LOCALITY_FIELDS | {'source', 'offer_id'} if strict else COLUMN_NAMES
            if path != original:
                fields = fields | {'_scope_result','_repost'}
            else:
                fields = fields | quality_projection.REPOST_FIELDS
            projection = [(i, name) for i, name in enumerate(next(reader, ())) if name in fields]
            for values in reader:
                row = {name: values[i] for i, name in projection if i < len(values)}
                parsed = listing_key(row.get('url') or '')
                if not parsed:
                    continue
                key, href = parsed
                address = str(row.get('address') or '').strip()
                if not address:
                    continue
                engels_house = None
                if strict:
                    admitted, point = engels_row(row, boundary)
                    if not admitted or key != (row.get('source'), row.get('offer_id')):
                        continue
                    y, x = point or (None, None)
                    if row.get('locality_evidence') == 'gar_settlement':
                        engels_house = engels_address_key(address, row.get('locality'))
                else:
                    y, x = _number(row.get('latitude'), 45, 65), _number(row.get('longitude'), 25, 55)
                state, stamp, price = _status(row.get('is_closed')), _observation(row), _number(row.get('price'), 1, 1e11)
                if strict and stamp and stamp > now:
                    continue
                time = stamp.timestamp() if stamp else -math.inf
                confirmed_price = confirmed_prices.get(key)
                if strict and confirmed_price and confirmed_price[0] >= time:
                    price = confirmed_price[1]
                update = updates.get(key) or (None if strict else updates.get(('', key[1])))
                checked = _parse_observed_at(row.get('last_checked_at') or row.get('checked_at'))
                if update and update[0] > time:
                    checked = update[1]
                    time, stamp = update[0], update[1]
                    price = update[2] or price
                    if update[3] != 'unknown':
                        state = update[3]
                if strict and state == 'observed' and unknown_checks.get(key, -math.inf) >= time and key in unknown_checks:
                    state = 'unknown'  # Keep last confirmed price/time, but do not list an unconfirmed offer.
                old = self.by_id.get(key)
                if old is not None and time < _timestamp(old.observed_at):
                    continue
                floor = _number(row.get('floor'), 1, 100, True)
                floors = _number(row.get('floors_total'), 1, 100, True)
                if floor is not None and floors is not None and floor > floors:
                    floor = floors = None
                self.by_id[key] = Record(key[1], key[0], address, href, state, stamp.isoformat() if stamp else None, price, y, x,
                    _number(row.get('rooms'), 0, 10, True), _number(row.get('area_total'), 10, 500),
                    floor, _number(row.get('building_year'), 1850, 2030, True),
                    floors, HOUSE_TYPES.get(str(row.get('building_type') or '').lower()),
                    str(row.get('is_share') or '').lower() in YES, engels_house,
                    quality.review_reason(city or path.parent.name, row, price, _number(row.get('area_total'), 10, 500)),
                    checked.isoformat() if checked else None,
                    row['_repost'] if path != original else quality_projection.repost_token(row),
                    valuation_fields(row,_number(row.get("area_total"),10,500)) if not strict else None)

    @property
    def by_address(self):
        if self._by_address is None:
            with self._index_lock:
                if self._by_address is None:
                    index = defaultdict(list)
                    for entry in self.by_id.values():
                        if not entry.review_reason and not entry.is_share:
                            index[_address(entry.address)].append(entry)
                    self._by_address = index
        return self._by_address

    @property
    def spatial(self):
        if self._spatial is None:
            with self._index_lock:
                if self._spatial is None:
                    index = defaultdict(list)
                    for entry in self.by_id.values():
                        if not entry.review_reason and not entry.is_share and entry.latitude is not None and entry.longitude is not None:
                            index[_grid(entry.latitude, entry.longitude)].append(entry)
                    self._spatial = index
        return self._spatial

    def house(self, query):
        matches = self.by_address.get(_address(query), ())
        def unique(name):
            values = {v for entry in matches if (v := getattr(entry, name)) is not None}
            return next(iter(values)) if len(values) == 1 else None
        return HouseFields(building_year=unique('year'), floors_total=unique('floors'), building_type=unique('house_type'))

    def nearby(self, city, lat, lon, area, rooms, exclude_id, exclude_source):
        cell_y, cell_x = _grid(lat, lon)
        # The cell radius covers at least 1.5 km in the supported latitude band.
        found = []
        tolerance = max(8, area * .2)
        for y in range(cell_y - 2, cell_y + 3):
            for x in range(cell_x - 2, cell_x + 3):
                for row in self.spatial.get((y, x), ()):
                    if row.status != 'observed' or not row.observed_at or not row.price or row.rooms != rooms or row.area_total is None:
                        continue
                    if row.offer_id == exclude_id and (not exclude_source or row.source == exclude_source):
                        continue
                    delta = abs(row.area_total - area)
                    if delta > tolerance:
                        continue
                    distance = _km(lat, lon, row.latitude, row.longitude)
                    if distance <= RADIUS_KM:
                        found.append((distance, delta, row))
        def fingerprint(row):
            physical = (_address(row.address), row.rooms, row.area_total, row.floor,
                        row.floors, row.latitude, row.longitude, row.year, row.house_type)
            if not row.floor or not row.floors or not any(c.isdigit() for c in row.address):
                return ('id',row.source,row.offer_id)
            if row.repost:
                return ('repost', physical, row.repost)
            return ('price', physical, row.price)
        sources = (exclude_source,) if exclude_source else ('yandex', 'avito', 'cian')
        seen = {fingerprint(item) for source in sources
                if exclude_id and (item := self.by_id.get((source, exclude_id))) is not None}
        result = []
        for distance, _, row in sorted(found, key=lambda x: (x[0], x[1], -_timestamp(x[2].observed_at), x[2].source, x[2].offer_id)):
            key = fingerprint(row)
            if key in seen:
                continue
            seen.add(key)
            result.append(row.as_response(city, round(distance, 2)))
            if len(result) == 5:
                break
        return ComparablesResponse(items=result)


_cache = {}
_locks = {c: Lock() for c in (*LEGACY_CITIES, ENGELS)}


def _file_signature(path: Path):
    # Detect replacements and same-size rewrites even when mtime was restored.
    try:
        state = path.stat()
    except FileNotFoundError:
        return None
    return state.st_dev, state.st_ino, state.st_size, state.st_mtime_ns, state.st_ctime_ns


def _catalog(city: City):
    require_market_city(city)
    data = ROOT / 'processed' / city / 'enriched_listings.csv'
    logs = tuple(ROOT / folder / city / 'actuality_state.jsonl' for folder in ('processed', 'raw'))
    if not data.is_file():
        raise HTTPException(503, 'Локальная выгрузка города недоступна.')
    try:
        signature = tuple(_file_signature(p) for p in (data, *logs))
        if city == ENGELS:
            signature += (boundary_signature(),)
        with _locks[city]:
            cached = _cache.get(city)
            if cached and cached[0] == signature:
                return cached[1]
            index = Catalog(data, logs, city)
            if city == ENGELS and signature != (*(_file_signature(p) for p in (data, *logs)), boundary_signature()):
                raise HTTPException(503, 'Локальная выгрузка Энгельса обновляется.')
            _cache[city] = (signature, index)
            return index
    except (OSError, UnicodeError, csv.Error) as exc:
        raise HTTPException(503, 'Не удалось прочитать локальную выгрузку.') from exc


def engels_observed_rows():
    return tuple(row for row in _catalog(ENGELS).by_id.values()
                 if row.status == 'observed' and row.observed_at and row.price and row.area_total and not row.is_share and not row.review_reason)


@router.get('/engels-observations', response_model=EngelsObservationsResponse)
def engels_observations(limit: int = Query(20, ge=1, le=50), offset: int = Query(0, ge=0),
    address: str | None = Query(None, min_length=3, max_length=240)):
    house = engels_address_key(address, 'Энгельс') if address is not None else None
    if address is not None and house is None:
        raise HTTPException(422, 'Укажите улицу и номер дома в Энгельсе, например «Лесная улица, 12».')
    cutoff = time() - ENGELS_CONFIRMATION_TTL_SECONDS
    rows = sorted((row for row in engels_observed_rows() if _timestamp(row.observed_at) >= cutoff
                   and (house is None or row.engels_house == house)),
                  key=lambda row: (-_timestamp(row.observed_at), row.source, row.offer_id))
    items = [row.as_response(ENGELS) for row in rows[offset:offset+limit]]
    if house is not None:
        # The exact match is address evidence, not map evidence. This search
        # does not return a point or use the municipality to guess an address.
        items = [row.model_copy(update={'latitude': None, 'longitude': None}) for row in items]
    return EngelsObservationsResponse(total=len(rows), items=items)


@router.get('/building', response_model=HouseFields, response_model_exclude_none=True)
def get_building(city: City, address: str = Query(min_length=3, max_length=240)):
    return _catalog(city).house(address)


@router.get('/listing', response_model=ListingSnapshot)
def find_listing(city: City, url: str = Query(min_length=8, max_length=1200)):
    key = listing_key(url)
    if not key:
        raise HTTPException(422, 'Вставьте прямую HTTPS-ссылку на объявление Яндекс Недвижимости, Авито или Циан.')
    missing = 0
    # Legacy city import keeps its existing cross-city discovery; no request
    # ever substitutes another city for Engels, or discovers Engels implicitly.
    candidates = (city,) if city == ENGELS else (city, *(c for c in LEGACY_CITIES if c != city))
    for candidate in candidates:
        try:
            snapshot = _catalog(candidate).by_id.get(key[0])
        except HTTPException as exc:
            if exc.status_code != 503:
                raise
            missing += 1
            continue
        if snapshot and snapshot.review_reason not in ('locality', 'unresolved_district'):
            return snapshot.as_response(candidate)
    if missing:
        raise HTTPException(503, 'Не удалось проверить все локальные выгрузки. Параметры можно заполнить вручную.')
    raise HTTPException(404, 'Объявление не найдено в локальных выгрузках. Параметры можно заполнить вручную.')


@router.get('/nearby', response_model=ComparablesResponse)
def get_nearby(city: City, latitude: float = Query(ge=45, le=65), longitude: float = Query(ge=25, le=55),
    area: float = Query(ge=10, le=500), rooms: int = Query(ge=0, le=10),
    exclude_id: str | None = Query(None, max_length=64), exclude_source: str | None = Query(None, max_length=16)):
    if city == ENGELS:
        boundary = engels_boundary()
        if boundary and not engels_row(dict(city=city, latitude=latitude, longitude=longitude), boundary)[0]:
            return ComparablesResponse(items=[])
    elif quality.outside_scope(city,latitude,longitude):
        return ComparablesResponse(items=[])
    return _catalog(city).nearby(city, latitude, longitude, area, rooms, exclude_id, exclude_source)
