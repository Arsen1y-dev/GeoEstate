"""Read-only market radar: saved forecasts and independently dated offer observations."""

from __future__ import annotations

import csv
import json
import re
from collections import defaultdict
from datetime import date, datetime, timezone
from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse

from . import offer_quality as quality, quality_projection, versioned_radar
from .market_map import BBOX, _signature
from .market_city import (City, ENGELS, LOCALITY_FIELDS, engels_boundary, engels_row, matching_event,
                          require_market_city, require_model_city)
from .valuation_catalog import valuation_fields, _catalog, _date, _number, _status, _timestamp, listing_key

ROOT = Path(__file__).resolve().parents[2] / 'data'
FORECASTS = Path(__file__).resolve().parents[1] / 'models'
SOURCES = {'avito', 'cian', 'yandex'}
OFFER_NUMBER = re.compile(r'\d{1,32}')
ZONES = {city: ZoneInfo('Europe/Saratov' if city in {'saratov', ENGELS} else 'Europe/Moscow') for city in BBOX}
MONTHS = {name: n for n, name in enumerate('января февраля марта апреля мая июня июля августа сентября октября ноября декабря'.split(), 1)}
router = APIRouter(prefix='/api/v1/offer-radar', tags=['Offer radar'])
_cache = {}
_locks = {city: Lock() for city in BBOX}


def _rows(path, fields, accepted=None):
    if path.name == 'enriched_listings.csv':
        selected = quality_projection.select(path.parent.name,path)
        if selected != path:
            fields = fields | {'_scope_result'}
            path = selected
    if accepted is not None and not accepted:
        return
    with path.open(encoding='utf-8-sig', newline='') as file:
        reader = csv.reader(file)
        indexes = [(i, name) for i, name in enumerate(next(reader, ())) if name in fields]
        last = indexes[-1][0] if indexes else -1
        columns = {name: i for i, name in indexes}
        source, offer_id = columns.get('source'), columns.get('offer_id')
        if accepted is not None and (source is None or offer_id is None):
            return
        for cells in reader:
            size = len(cells)
            if size > last:
                # The CSV reader still handles quoted/multiline rows. Avoid building
                # metadata dicts for the vast majority of offers outside the shortlist.
                if accepted is not None and (cells[source].strip(), cells[offer_id].strip()) not in accepted:
                    continue
                yield {name: cells[i] for i, name in indexes}
            else:
                row = {name: cells[i] for i, name in indexes if i < size}
                if accepted is None or _identity(row) in accepted:
                    yield row


def _events(path):
    if not path.is_file():
        return
    with path.open(encoding='utf-8') as file:
        for line in file:
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict) and not quality.failed_check(item):
                yield item


def _identity(row):
    source, offer_id = str(row.get('source') or '').strip(), str(row.get('offer_id') or '').strip()
    return (source, offer_id) if source in SOURCES and OFFER_NUMBER.fullmatch(offer_id) else None


def _latest(*items):
    return max((stamp for stamp in items if stamp), key=_timestamp, default=None)


def _earliest(*items):
    return min((stamp for stamp in items if stamp), key=_timestamp, default=None)


def _market_day(iso, city):
    return datetime.fromisoformat(iso).astimezone(ZONES[city]).date()


def publication(raw, collected, city):
    """Keep the displayed source label. A restored year is marked, never claimed as reported."""
    label = str(raw or '').strip()[:100] or None
    if not label:
        return None, None, None
    reference = _market_day(collected, city) if collected else None
    try:
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}(?:[T ][\d:.+Z-]+)?', label):
            value = date.fromisoformat(label[:10])
            if reference is None or value <= reference:
                return value.isoformat(), 'reported', label
            return None, None, label
        match = re.fullmatch(r'(\d{1,2})\s+([а-яё]+)(?:\s+(\d{4})(?:\s*г\.?)?)?(?:\s+в\s+\d{1,2}:\d{2})?', label.casefold())
        if not match or match[2] not in MONTHS:
            return None, None, label
        day, month, year = int(match[1]), MONTHS[match[2]], match[3]
        if year:
            value = date(int(year), month, day)
            if reference is None or value <= reference:
                return value.isoformat(), 'reported', label
        elif reference:
            years = [reference.year, reference.year - 1]
            for guessed_year in years:
                try:
                    value = date(guessed_year, month, day)
                except ValueError:
                    continue
                if value <= reference:
                    return value.isoformat(), 'reconstructed', label
    except (ValueError, OverflowError):
        pass
    return None, None, label


def _location(record, city):
    ymin, ymax, xmin, xmax = BBOX[city]
    y, x = _number(record.get('latitude'), ymin, ymax), _number(record.get('longitude'), xmin, xmax)
    return (y, x) if y is not None and x is not None else (None, None)


def _history(city, observations):
    latest_by_day = {}
    for stamp, (price, status) in sorted(observations.items(), key=lambda event: _timestamp(event[0])):
        if status != 'observed' or price is None:
            continue
        day = _market_day(stamp, city).isoformat()
        latest_by_day[day] = {'checked_at': stamp, 'day': day, 'price': price, 'is_closed': False}
    return list(latest_by_day.values())


def _price_drop(history):
    if len(history) < 2:
        return None
    latest = history[-1]['price']
    previous = next((point['price'] for point in reversed(history[:-1]) if point['price'] != latest), None)
    return round(100 * (previous - latest) / previous, 4) if previous and previous > latest else None


def _observe(timeline, conflicts, stamp, price, status):
    if not stamp or status == 'unknown':
        return
    stamp = datetime.fromisoformat(stamp).astimezone(timezone.utc).isoformat()
    if stamp in conflicts:
        return
    old = timeline.get(stamp)
    if old is not None:
        if old[1] != status or (old[0] is not None and price is not None and old[0] != price):
            conflicts.add(stamp)
            timeline[stamp] = None, 'unknown'
            return
        if price is None:
            return
    timeline[stamp] = price, status


FORECAST_FIELDS = {'source','offer_id','city','url','address','rooms','area_total','floor','floors_total', 'price',
                   'predicted_price','h3_res8','is_closed','first_seen_at','last_checked_at'}
CATALOG_FIELDS = quality_projection.VALUATION_FIELDS | quality.FIELDS | {'source','offer_id','url','address','first_seen_at','parsed_at','last_checked_at','publication_date',
                  'price','is_closed','latitude','longitude','is_share','rooms','area_total','floor','floors_total'}


@lru_cache(maxsize=3)
def _catalog_rows(listings, signature, accepted):
    # Recheck journals and the listing CSV have different lifetimes. Avoid
    # rereading hundreds of MB of unchanged catalogue for a single price event.
    # Signature includes inode, ctime, mtime and size; never reuse on a rewrite.
    rows = tuple(_rows(listings, CATALOG_FIELDS, accepted))
    if _signature(listings) != signature:
        raise OSError('catalogue changed during read')
    return rows


class RadarData:
    def __init__(self, city: City, forecasts: Path, listings: Path, logs: tuple[Path, ...]):
        self.items, self.histories = {}, {}
        self.invalid_count = 0
        saved = {}
        for row in _rows(forecasts, FORECAST_FIELDS):
            key = _identity(row)
            if not key or (row.get('city') and row['city'] != city):
                self.invalid_count += 1
                continue
            saved[key] = row
        observed = defaultdict(dict)
        conflicts = defaultdict(set)
        first_seen = {}
        checked = {}
        metadata = {}

        def observe(key, stamp, price, status):
            _observe(observed[key], conflicts[key], stamp, price, status)

        for row in _catalog_rows(listings, _signature(listings), frozenset(saved)):
            key = _identity(row)
            captured, first, last = _date(row.get('parsed_at')), _date(row.get('first_seen_at')), _date(row.get('last_checked_at'))
            first_seen[key] = _earliest(first_seen.get(key), first, captured)
            latest = _latest(captured, last)
            if last and (captured or first) and _timestamp(last) > _timestamp(captured or first):
                checked[key] = _latest(checked.get(key), last)
            observe(key, latest, _number(row.get('price'), 1, 1e11), _status(row.get('is_closed')))
            previous = metadata.get(key)
            if previous is None or _timestamp(captured) >= _timestamp(previous[0]):
                metadata[key] = captured, row

        for log in logs:
            for row in _events(log):
                key = _identity(row)
                if key not in saved or (row.get('city') and row['city'] != city):
                    continue
                stamp = _date(row.get('last_checked_at') or row.get('checked_at'))
                status = _status(row.get('is_closed'))
                if not stamp or status == 'unknown':
                    continue
                checked[key] = _latest(checked.get(key), stamp)
                first_seen[key] = _earliest(first_seen.get(key), _date(row.get('first_seen_at')), stamp)
                observe(key, stamp, _number(row.get('price'), 1, 1e11), status)

        for key, row in saved.items():
            captured, details = metadata.get(key, (None, {}))
            if str(details.get('is_share') or '').lower() in {'true','yes','1','1.0','да'}:
                self.invalid_count += 1
                continue
            grade = _number(row.get('predicted_price'), 1, 1e11)
            area = _number(row.get('area_total'), 1, 500)
            # The forecast export contains model input (including imputation), not
            # current observed listing attributes. Never present those as facts.
            rooms = _number(details.get('rooms'), 0, 10, True)
            floor = _number(details.get('floor'), 1, 100, True)
            floors_total = _number(details.get('floors_total'), 1, 100, True)
            conflict = floor is not None and floors_total is not None and floor > floors_total
            if conflict:
                floor = floors_total = None
            observed_area = _number(details.get('area_total'), 10, 500)
            if observed_area is not None:
                area = observed_area
            if grade is None or area is None:
                self.invalid_count += 1
                continue
            price_at_snapshot = _number(row.get('price'), 1, 1e11)
            first = _earliest(first_seen.get(key), _date(row.get('first_seen_at')))
            seq = observed.get(key, {})
            # Forecast exports supply the saved current quote, not an earlier quote at first_seen.
            # Their fallback timestamps never add price history: only catalogue and log evidence does.
            sorted_events = sorted(seq.items(), key=lambda event: _timestamp(event[0]))
            price = next((p for _, (p, state) in reversed(sorted_events) if p is not None and state == 'observed'), price_at_snapshot)
            if price_at_snapshot is None or price is None:
                self.invalid_count += 1
                continue
            latest_state = next((state for _, (_, state) in reversed(sorted_events) if state != 'unknown'), _status(row.get('is_closed')))
            history = _history(city, seq)
            self.histories[key] = history
            published, precision, publication_label = publication(details.get('publication_date'), captured, city)
            y, x = _location(details, city)
            parsed_link = listing_key(details.get('url') or row.get('url') or '')
            reason = quality.review_reason(city, {**row, **details}, price, area)
            if reason:
                self.invalid_count += 1
                continue
            self.items[key] = {
                'review_reason': reason, 'valuation_fields': valuation_fields(details,area),
                'offer_id': key[1], 'source': key[0], 'city': city,
                'address': str(details.get('address') or row.get('address') or 'Адрес не указан')[:260],
                'rooms': rooms, 'area_total': area, 'floor': floor,
                'floors_total': floors_total, 'observed_fields': True, 'observed_area': observed_area, 'floor_conflict': conflict, 'h3_res8': row.get('h3_res8') or '',
                'latitude': y, 'longitude': x, 'url': parsed_link[1] if parsed_link and parsed_link[0] == key else None,
                'predicted_price': grade, 'actual_price': price, 'undervalued_pct': round(100 * (grade - price) / grade, 4),
                'is_closed': latest_state == 'withdrawn', 'snapshot_status': latest_state,
                'published_on': published, 'publication_precision': precision, 'publication_label': publication_label,
                'first_seen_at': first, 'snapshot_at': captured, 'last_recheck_at': checked.get(key),
                'last_checked_at': checked.get(key), 'price_observed_at': history[-1]['checked_at'] if history else None,
                'price_drop_pct': _price_drop(history),
            }


def _data(city):
    forecasts = FORECASTS / f'undervalued_anomalies_{city}.csv'
    listings = ROOT / 'processed' / city / 'enriched_listings.csv'
    logs = tuple(ROOT / folder / city / filename for folder in ('processed','raw')
                 for filename in ('price_history.jsonl','actuality_state.jsonl'))
    try:
        signature = tuple(_signature(path) for path in (forecasts, listings, *logs))
        if signature[0] is None or signature[1] is None:
            raise HTTPException(503, 'Сохранённые прогнозы или локальная выгрузка города недоступны.')
        with _locks[city]:
            cached = _cache.get(city)
            if cached and cached[0] == signature:
                return cached[1]
            data = RadarData(city, forecasts, listings, logs)
            _cache[city] = (signature, data)
            return data
    except (OSError, UnicodeError, csv.Error) as exc:
        raise HTTPException(503, 'Не удалось прочитать данные радара.') from exc


@router.get('')
def radar_offers(city: City, min_undervalued_pct: float = Query(15, ge=0, le=90), include_versioned: bool = Query(False), include_archive: bool = Query(True)):
    require_model_city(city)  # Forecast-backed shortlist cannot serve unscored city listings.
    data = _data(city)
    shortlist = sorted((item for item in data.items.values() if item['undervalued_pct'] >= (0 if include_versioned is True else min_undervalued_pct)),
                       key=lambda row: (-row['undervalued_pct'], row['source'], row['offer_id']))
    shortlist = [dict(item, availability=quality.availability(item['snapshot_status'], item['last_recheck_at']))
                 for item in shortlist]
    items = [item for item in shortlist if item['undervalued_pct'] >= min_undervalued_pct]
    meta = {}
    if include_versioned is True:
        # Apply the threshold to the same forecast that is shown and used for
        # sorting. Default route remains a historical shortlist for batch intake.
        items, forecast_meta = versioned_radar.project(city, shortlist, shortlist)
        items = [versioned_radar.serving_estimate(row) for row in items]
        items = [row for row in items if row['undervalued_pct'] >= min_undervalued_pct]
        rank = {'active': 0, 'stale': 1, 'unchecked': 2, 'withdrawn': 3}
        items.sort(key=lambda row: (rank.get(row['availability'], 4),
            row['forecast_basis'] != 'versioned', -row['undervalued_pct'], row['source'], row['offer_id']))
        meta['versioned_forecasts'] = forecast_meta
    if include_archive is False:
        items = [row for row in items if not row['is_closed'] and row['snapshot_status']=='observed' and row['availability']!='withdrawn']
    closed = sum(row['is_closed'] for row in items)
    unknown = sum(row['snapshot_status'] == 'unknown' for row in items)
    # Rows are already validated JSON primitives, without model/datetime objects.
    counts = {state: sum(row['availability']==state for row in items) for state in ('active','stale','unchecked','withdrawn')}
    return JSONResponse({**meta,'items': items, 'total_found': len(items), 'active_count': counts['active'], 'availability_counts': counts,
                         'closed_count': closed, 'unknown_count': unknown, 'invalid_count': data.invalid_count,
                         'observed_at': max((row['last_recheck_at'] or row['snapshot_at'] for row in items if row['last_recheck_at'] or row['snapshot_at']),
                                            key=_timestamp, default=None)})


_saved_cache = {city: {} for city in BBOX}


def _saved_catalog(city, keys, *, include_history=False):
    strict = city == ENGELS
    require_market_city(city)
    catalog = _catalog(city) if strict else None
    if strict:
        keys = [key for key in keys if key in catalog.by_id]
        if not keys:
            return []
    listings = ROOT / 'processed' / city / 'enriched_listings.csv'
    logs = tuple(ROOT / folder / city / filename for folder in ('processed','raw')
                 for filename in ('price_history.jsonl','actuality_state.jsonl'))
    try:
        signature = tuple(_signature(path) for path in (listings, *logs))
        if not any(signature):
            raise HTTPException(503, 'Локальные наблюдения города недоступны.')
        with _locks[city]:
            cache = _saved_cache[city]
            token = (signature, frozenset(keys), catalog, include_history) if strict else (signature, frozenset(keys))
            if token in cache:
                return cache[token]
            selected = set(keys)
            now = datetime.now(timezone.utc).timestamp() if strict else None
            timelines, conflicts, checked, uncertain = defaultdict(dict), defaultdict(set), {}, {}

            def observe(key, stamp, price, state):
                if stamp and state == 'unknown':
                    uncertain[key] = _latest(uncertain.get(key), stamp)
                else:
                    _observe(timelines[key], conflicts[key], stamp, price, state)

            if signature[0] is not None:
                boundary = engels_boundary() if strict else None
                fields = CATALOG_FIELDS | LOCALITY_FIELDS if strict else CATALOG_FIELDS
                for row in _rows(listings, fields, selected):
                    key = _identity(row)
                    if strict:
                        admitted, _ = engels_row(row, boundary)
                        parsed = listing_key(row.get('url') or '')
                        if not admitted or not parsed or parsed[0] != key:
                            continue
                    captured = _date(row.get('parsed_at'))
                    collected = captured or _date(row.get('first_seen_at'))
                    last = _date(row.get('last_checked_at'))
                    if strict and any(_timestamp(stamp) > now for stamp in (captured, collected, last)):
                        continue
                    if collected and last and _timestamp(last) > _timestamp(collected):
                        checked[key] = _latest(checked.get(key), last)
                    # First seen is not an independently dated price/status observation.
                    observe(key, _latest(captured, last), _number(row.get('price'), 1, 1e11), _status(row.get('is_closed')))
            for log in logs:
                for row in _events(log):
                    key = _identity(row)
                    if key not in selected or not matching_event(row, city):
                        continue
                    stamp = _date(row.get('last_checked_at') or row.get('checked_at'))
                    state = _status(row.get('is_closed'))
                    if strict and _timestamp(stamp) > now:
                        continue
                    if stamp and state != 'unknown':
                        checked[key] = _latest(checked.get(key), stamp)
                    observe(key, stamp, _number(row.get('price'), 1, 1e11), state)
            items = []
            for key in keys:
                events = sorted(timelines.get(key, {}).items(), reverse=True)
                if not events and key not in checked and key not in uncertain:
                    continue
                last_price_at, price = next(((stamp, price) for stamp, (price, state) in events if state == 'observed' and price is not None), (None, None))
                state_at, (_, state) = events[0] if events else (None, (None, 'unknown'))
                if state == 'unknown' or ((not strict or state != 'withdrawn') and key in uncertain
                                          and (_timestamp(uncertain[key]) > _timestamp(state_at)
                                               or strict and _timestamp(uncertain[key]) == _timestamp(state_at))):
                    state_at, state = None, 'unknown'
                item = {'offer_id': key[1], 'source': key[0], 'latest_price': price, 'price_observed_at': last_price_at,
                        'last_recheck_at': checked.get(key), 'status': state, 'status_observed_at': state_at}
                if strict and include_history:
                    item['history'] = _history(city, timelines.get(key, {}))
                items.append(item)
            if len(cache) >= 12:
                cache.clear()
            cache[token] = items
            return items
    except (OSError, UnicodeError, csv.Error) as exc:
        raise HTTPException(503, 'Не удалось прочитать локальные наблюдения.') from exc


@router.get('/observations')
def saved_observations(city: City, offers: list[str] = Query(max_length=50)):
    keys = []
    for value in dict.fromkeys(offers):
        if not re.fullmatch(r'(avito|cian|yandex):\d{1,32}', value):
            raise HTTPException(422, 'Некорректный ключ объявления.')
        keys.append(tuple(value.split(':', 1)))
    return {'city': city, 'items': _saved_catalog(city, keys)}


def engels_offer_history(offer_id, source=None):
    require_market_city(ENGELS)
    catalog = _catalog(ENGELS)
    keys = [(s, offer_id) for s in ((source,) if source else sorted(SOURCES)) if (s, offer_id) in catalog.by_id]
    if not keys:
        raise HTTPException(404, 'Объявление отсутствует в проверенных наблюдениях Энгельса.')
    if len(keys) > 1:
        raise HTTPException(409, 'Номер есть на нескольких площадках. Укажите источник объявления.')
    rows = _saved_catalog(ENGELS, keys, include_history=True)
    return {'city': ENGELS, 'offer_id': offer_id, 'source': keys[0][0], 'history': rows[0]['history'] if rows else []}


@router.get('/{source}/{offer_id}')
def radar_history(source: Literal['avito','cian','yandex'], offer_id: str, city: City):
    if not OFFER_NUMBER.fullmatch(offer_id):
        raise HTTPException(422, 'Некорректный номер объявления.')
    if city == ENGELS:
        return engels_offer_history(offer_id, source)
    data = _data(city)
    if (source, offer_id) not in data.items:
        raise HTTPException(404, 'Объявление отсутствует в сохранённой выборке радара.')
    return {'city': city, 'offer_id': offer_id, 'source': source, 'history': data.histories.get((source, offer_id), [])}
