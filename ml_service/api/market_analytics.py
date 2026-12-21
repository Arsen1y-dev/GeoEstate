"""Local descriptive market series, computed from observed asking-price records only."""

from __future__ import annotations

import csv
import hashlib
import json
import math
from collections import defaultdict
from copy import copy
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from threading import Lock
from typing import Literal

import h3
from fastapi import APIRouter, HTTPException, Query

from . import analytics_snapshot, analytics_response_cache as response_cache
from .market_monitoring import monitoring, summarize
from . import offer_quality as quality
from . import market_city as city_scope
from .market_map import BBOX, _signature
from .radar_readonly import _events, _identity, _market_day, _rows
from .market_city import (City, ENGELS, HISTORICAL_ONLY, LEGACY_CITIES, LOCALITY_FIELDS, boundary_signature,
                          engels_boundary, engels_historical_row, engels_row, is_historical, matching_event,
                          require_market_city)
from .valuation_catalog import _number, _parse_observed_at, _status, listing_key

ROOT = Path(__file__).resolve().parents[2] / 'data'
router = APIRouter(prefix='/api/v1/market-analytics', tags=['Market analytics'])
_cache = {}
_locks = {city: Lock() for city in BBOX}
MAX_APPEND_BYTES = 1024 * 1024
_quality_epoch = {}
BUCKETS = (0, 3e6, 6e6, 10e6, 20e6, 40e6, math.inf)
FIELDS = quality.FIELDS | {'source','offer_id','area_total','is_share','latitude','longitude','first_seen_at','parsed_at',
          'last_checked_at','closed_at','is_closed','price'}


def _canonical(value):
    # Parse once, preserving the existing timezone-aware canonical key.
    stamp = _parse_observed_at(value)
    return stamp.astimezone(timezone.utc).isoformat() if stamp else None


@dataclass(slots=True)
class Offer:
    area: float
    cell: str | None
    captured: str | None
    first: str | None = None
    events: dict[str, tuple[float | None, str]] = field(default_factory=dict)
    conflicts: set[str] = field(default_factory=set)

    def observe(self, stamp, price, state):
        if stamp is None or state == 'unknown' or stamp in self.conflicts:
            return
        if self.first is None or stamp < self.first:
            self.first = stamp
        old = self.events.get(stamp)
        if old is not None:
            if old[1] != state or (old[0] is not None and price is not None and old[0] != price):
                self.conflicts.add(stamp)
                self.events.pop(stamp, None)
                return
            if price is None:
                return
        self.events[stamp] = price, state


class EngelsCaptures:
    """Dated asking prices, entirely separate from active stock and status logs."""

    def __init__(self):
        self.by_offer = defaultdict(dict)
        self.now = datetime.now(timezone.utc).isoformat()

    def add(self, key, row, area, capture):
        if not capture or capture > self.now or not engels_historical_row(row):
            return
        price = _number(row.get('price'), 1, 1e11)
        parsed = listing_key(row.get('url') or '')
        if price is None or not parsed or parsed[0] != key:
            return
        history = self.by_offer[key]
        value = (price, area)
        # Multiple sources/IDs remain distinct. An inconsistent duplicate for
        # the same marketplace, listing and instant invalidates that sample.
        history[capture] = value if history.get(capture, value) == value else None

    def finish(self):
        self.by_day = defaultdict(dict)
        for key, history in self.by_offer.items():
            for stamp, value in sorted(history.items()):
                if value is not None:
                    self.by_day[_market_day(stamp, ENGELS)][key] = value
        self.by_offer.clear()
        self.first_day = min(self.by_day, default=None)
        self.last_day = max(self.by_day, default=None)
        self.price_observations = sum(map(len, self.by_day.values()))

    def aggregate(self, period):
        end = self.last_day
        start = end - timedelta(days=period-1)
        latest = {}
        daily = []
        for offset in range(period):
            day = start + timedelta(days=offset)
            values = self.by_day.get(day, {})
            latest.update(values)
            ppm = [price / area for price, area in values.values()]
            daily.append({'day': day, 'covered': bool(ppm), 'count': len(ppm),
                          'median_ppm2': median(ppm) if len(ppm) >= 3 else None,
                          'appeared': None, 'withdrawn': None})
        buckets = [0] * (len(BUCKETS) - 1)
        for price, _ in latest.values():
            for i, threshold in enumerate(BUCKETS[1:]):
                if price < threshold:
                    buckets[i] += 1
                    break
        scope = {'observation_scope': HISTORICAL_ONLY, 'availability_evaluated': False}
        stats = {**scope, 'city': ENGELS, 'available': bool(latest),
                 'first_day': self.first_day, 'last_day': self.last_day,
                 'observed_days': sum(day['covered'] for day in daily), 'unique_offers': len(latest),
                 'price_observations': sum(day['count'] for day in daily),
                 'median_ppm2': median([price / area for price, area in latest.values()]) if len(latest) >= 3 else None,
                 'latest_offer_count': None, 'appeared': None, 'withdrawn': None,
                 'paired_count': None, 'decreased_count': None, 'decrease_pct': None,
                 'median_decrease_pct': None, 'series': daily}
        selected = {**scope, 'city': ENGELS, 'distribution_count': len(latest),
                    'distribution': [{'from': lo, 'to': hi if math.isfinite(hi) else None, 'count': count}
                                     for lo, hi, count in zip(BUCKETS, BUCKETS[1:], buckets)], 'zones': []}
        return {**scope, 'start': start, 'end': end, 'period': period, 'cities': [stats], 'selected': selected}


class MarketAnalytics:
    def __init__(self, city: City, collection: Path, logs: tuple[Path, ...]):
        self.city, self.offers = city, {}
        ymin, ymax, xmin, xmax = BBOX[city]
        strict = city == ENGELS
        boundary = engels_boundary() if strict else None
        self.archive = EngelsCaptures() if strict else None
        for row in _rows(collection, FIELDS | LOCALITY_FIELDS | {'url'} if strict else FIELDS):
            key = _identity(row)
            area = _number(row.get('area_total'), 10, 500)
            if not key or area is None or str(row.get('is_share') or '').strip().lower() in {'true','yes','1','1.0','да'}:
                continue
            if not strict and quality.review_reason(city, row, _number(row.get('price'), 1, 1e11), area):
                continue
            if strict:
                if is_historical(row):
                    self.archive.add(key, row, area, _canonical(row.get("parsed_at")))
                    continue  # These rows can never join the lifecycle timeline.
                admitted, point = engels_row(row, boundary)
                parsed = listing_key(row.get('url') or '')
                if not admitted or not parsed or parsed[0] != key:
                    continue
                y, x = point or (None, None)
            else:
                y, x = _number(row.get('latitude'), 45, 65), _number(row.get('longitude'), 25, 55)
            if y is not None and x is not None and not (ymin <= y <= ymax and xmin <= x <= xmax):
                continue
            cell = h3.latlng_to_cell(y, x, 8) if y is not None and x is not None else None
            capture, first, last = [_canonical(row.get(field)) for field in ('parsed_at','first_seen_at','last_checked_at')]
            closed_at = _canonical(row.get('closed_at'))
            if strict and any(stamp and stamp > self.archive.now for stamp in (capture, first, last, closed_at)):
                continue
            current = self.offers.get(key)
            if current is None:
                current = self.offers[key] = Offer(area, cell, capture)
            elif capture and (current.captured is None or capture >= current.captured):
                current.area, current.cell, current.captured = area, cell, capture
            starts = [d for d in (current.first, first, capture) if d]
            current.first = min(starts) if starts else None
            state = _status(row.get('is_closed'))
            observed = max((d for d in (capture, last) if d), default=None)
            if state == 'withdrawn':
                # A publication or capture date is not a recorded withdrawal date.
                closed_at = closed_at or last
                if closed_at:
                    current.observe(closed_at, None, state)
            elif observed:
                current.observe(observed, _number(row.get('price'), 1, 1e11), state)
        if self.archive is not None:
            self.archive.finish()
        for path in logs:
            for row in _events(path):
                self._observe_log(row)
        self._refresh_dates()

    def _observe_log(self, row, copied=None):
        key = _identity(row)
        if quality.failed_check(row) or key not in self.offers or not matching_event(row, self.city):
            return
        stamp = _canonical(row.get('last_checked_at') or row.get('checked_at'))
        state = _status(row.get('is_closed'))
        if state == 'withdrawn':
            stamp = stamp or _canonical(row.get('closed_at'))
        if self.city == ENGELS and stamp and stamp > self.archive.now:
            return
        price = _number(row.get('price'), 1, 1e11) if state == 'observed' else None
        current = self.offers[key]
        if copied is not None and key not in copied:
            # Previously published indexes remain unchanged for in-flight readers,
            # including the district endpoint, which also reads this index.
            current = self.offers[key] = Offer(
                current.area, current.cell, current.captured, current.first,
                current.events.copy(), current.conflicts.copy())
            copied.add(key)
        current.observe(stamp, price, state)

    def _refresh_dates(self):
        self.first_day, self.last_day = None, None
        self.cached = {}
        for row in self.offers.values():
            # observe() already keeps the earliest validated instant in first;
            # avoid allocating a new tuple of every event twice per offer.
            first = row.first
            last = max(row.events, default=first)
            if first and (last is None or first > last):
                last = first
            if first and last:
                first, last = _market_day(first, self.city), _market_day(last, self.city)
                if self.first_day is None or first < self.first_day:
                    self.first_day = first
                if self.last_day is None or last > self.last_day:
                    self.last_day = last

    def aggregate(self, start: date, end: date):
        today = _market_day(datetime.now(timezone.utc).isoformat(), self.city)
        key = start, end, today
        cached = self.cached.get(key)
        if cached is not None:
            return cached
        samples = defaultdict(list)
        seen_days = set()
        appeared_on, withdrawn_on = defaultdict(int), defaultdict(int)
        distribution = [0] * (len(BUCKETS) - 1)
        zones = defaultdict(list)
        seen_offer_count = valid_price_count = paired = 0
        drops = []
        complete_changes = []
        paired_by_day = defaultdict(list)
        latest_offers = []
        for row in self.offers.values():
            state = 'unknown'
            first = _market_day(row.first, self.city) if row.first else None
            appeared = first is not None and start <= first <= end
            if appeared:
                appeared_on[first] += 1
                seen_days.add(first)
            prices = {}
            in_window = appeared
            for stamp, (value, new_state) in sorted(row.events.items()):
                day = _market_day(stamp, self.city)
                if day > end:
                    break
                state, previous_state = new_state, state
                if day < start:
                    continue
                if state == 'withdrawn' and previous_state != 'withdrawn':
                    withdrawn_on[day] += 1
                in_window = True
                seen_days.add(day)
                if value is not None and state == 'observed':
                    prices[day] = value
            if in_window:
                seen_offer_count += 1
            if not prices:
                continue
            valid_price_count += len(prices)
            for day, value in prices.items():
                samples[day].append(value / row.area)
            # Match the same listing, not two composition medians. Current-day observations
            # remain visible but are excluded from the completed-day matched headline.
            full_prices = {day: price for day, price in prices.items() if day < today}
            for day, value in full_prices.items():
                previous_price = full_prices.get(day - timedelta(days=1))
                if previous_price:
                    paired_by_day[day].append(100 * (value / previous_price - 1))
            if len(full_prices) >= 2:
                complete_changes.append(100 * (full_prices[max(full_prices)] / full_prices[min(full_prices)] - 1))
            if len(prices) >= 2:
                initial, latest = prices[min(prices)], prices[max(prices)]
                paired += 1
                if latest < initial:
                    drops.append(100 * (initial - latest) / initial)
            if state == 'observed':
                last_day = max(prices)
                last = prices[last_day]
                latest_offers.append(last / row.area)
                for i, threshold in enumerate(BUCKETS[1:]):
                    if last < threshold:
                        distribution[i] += 1
                        break
                if row.cell:
                    zones[row.cell].append((last / row.area, last_day))
        daily = []
        for i in range((end - start).days + 1):
            day = start + timedelta(days=i)
            values = samples.get(day, ())
            covered = day in seen_days
            daily.append({'day': day, 'covered': covered, 'count': len(values), 'median_ppm2': median(values) if len(values) >= 3 else None,
                          'appeared': appeared_on.get(day, 0) if covered else None, 'withdrawn': withdrawn_on.get(day, 0) if covered else None,
                          'partial_day': day >= today, 'paired_previous_day_count': None if day >= today or day == start else len(paired_by_day[day]),
                          'paired_previous_day_median_pct': median(paired_by_day[day]) if len(paired_by_day[day]) >= 3 else None})
        stats = {'city': self.city, 'available': True, 'first_day': self.first_day, 'last_day': self.last_day,
                 'observed_days': len(seen_days), 'unique_offers': seen_offer_count, 'price_observations': valid_price_count,
                 'median_ppm2': median(latest_offers) if len(latest_offers) >= 3 else None, 'latest_offer_count': len(latest_offers),
                 'appeared': sum(appeared_on.values()) if seen_days else None, 'withdrawn': sum(withdrawn_on.values()) if seen_days else None,
                 'paired_count': paired, 'decreased_count': len(drops),
                 'decrease_pct': 100 * len(drops) / paired if paired else None,
                 'median_decrease_pct': median(drops) if drops else None, 'series': daily,
                 'complete_paired_count': len(complete_changes),
                 'complete_paired_median_pct': median(complete_changes) if len(complete_changes) >= 3 else None,
                 'last_complete_price_day': max((d['day'] for d in daily if not d['partial_day'] and d['median_ppm2'] is not None), default=None)}
        regions = []
        for cell, values in sorted(zones.items(), key=lambda entry: (-len(entry[1]), entry[0]))[:12]:
            latitude, longitude = h3.cell_to_latlng(cell)
            regions.append({'h3_index': cell, 'latitude': latitude, 'longitude': longitude, 'count': len(values),
                            'median_ppm2': median(r for r, _ in values) if len(values) >= 3 else None,
                            'last_day': max(day for _, day in values)})
        details = {'city': self.city, 'distribution_count': len(latest_offers),
                   'distribution': [{'from': lower, 'to': upper if math.isfinite(upper) else None, 'count': count}
                                    for lower, upper, count in zip(BUCKETS, BUCKETS[1:], distribution)], 'zones': regions}
        if len(self.cached) >= 8:
            self.cached.clear()
        self.cached[key] = stats, details
        return stats, details


def _checkpoint(path, signature):
    """Use a digest rather than assuming any file growth is an append."""
    if signature is None or not path.is_file():
        return None
    size = signature[2]
    with path.open('rb') as stream:
        if size:
            stream.seek(size - 1)
            if stream.read(1) != b'\n':
                return None  # An unterminated line may later be completed.
            stream.seek(0)
        return hashlib.file_digest(stream, 'sha256').digest()


def _log_tail(path, old, new, checkpoint):
    if old is None or new is None or checkpoint is None or old[:2] != new[:2] or not path.is_file():
        return None
    remaining = old[2]
    growth = new[2] - remaining
    if not 0 < growth <= MAX_APPEND_BYTES:
        return None
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        while remaining:
            part = stream.read(min(remaining, 256 * 1024))
            if not part:
                return None
            remaining -= len(part)
            digest.update(part)
        if digest.digest() != checkpoint:
            return None
        data = stream.read(growth + 1)
    if len(data) != growth or not data.endswith(b'\n') or b'\r' in data:
        return None
    # Match _events(): strict UTF-8, omit malformed JSON and other JSON values.
    rows = []
    for line in data.decode('utf-8').split('\n'):
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    digest.update(data)
    return rows, digest.digest()


def _advance(previous, logs, signature):
    old_signatures, old, saved = previous
    if old_signatures[0] != signature[0] or len(old_signatures) != len(signature) or old_signatures[-1] != signature[-1]:
        return None  # New collection: metadata and admitted offer IDs may change.
    checkpoints, tails = [], []
    for path, before, now, digest in zip(logs, old_signatures[1:], signature[1:], saved):
        if before != now:
            result = _log_tail(path, before, now, digest)
            if result is None:
                return None
            rows, digest = result
            tails.extend(rows)
        checkpoints.append(digest)
    value = copy(old)
    value.offers = old.offers.copy()
    copied = set()
    # observe() takes the earliest date and tombstones conflicting states or
    # prices at a timestamp, independent of order across the four logs.
    for row in tails:
        value._observe_log(row, copied)
    value._refresh_dates()  # A conflicting observation can move the end day back.
    return value, tuple(checkpoints)


def _restore_snapshot(f, city, paths, signatures):
    def decode(payload, chunks):
        algorithm, stored_city, csv_digest, old, encoded_digests, first, last = payload
        if algorithm != analytics_snapshot.algorithm() or stored_city != city:
            return None
        saved = tuple(bytes.fromhex(digest) if digest is not None else None for digest in encoded_digests)
        old = tuple(tuple(sig) if sig is not None else None for sig in old)
        if len(old) != len(paths) + 1 or len(saved) != len(paths) - 1 or old[0] != signatures[0] or old[-1] != signatures[-1]:
            return None
        if analytics_snapshot.content_digest(paths[0]).hex() != csv_digest:
            return None
        for path, before, now, digest in zip(paths[1:], old[1:], signatures[1:], saved):
            if before == now and _checkpoint(path, now) != digest:
                return None
        value = MarketAnalytics.__new__(MarketAnalytics)
        value.city, value.cached = city, {}
        value.first_day = date.fromisoformat(first) if first else None
        value.last_day = date.fromisoformat(last) if last else None
        value.offers = {
            (source, key): Offer(area, cell, captured, earliest, events, set(conflicts))
            for rows in chunks
            for source, key, area, cell, captured, earliest, events, conflicts in rows
        }
        return old, value, saved

    try:
        snapshot = analytics_snapshot.restore(f, decode)
        if snapshot is None:
            return None
        old, value, saved = snapshot
        if old == signatures:
            return value, saved
        return _advance(snapshot, paths[1:], signatures)
    except (OSError, ValueError, TypeError, IndexError, UnicodeError):
        return None


def _store_snapshot(f, value, paths, signatures, checkpoints):
    if any(sig is not None and digest is None for sig, digest in zip(signatures[1:], checkpoints)):
        return
    try:
        payload = (
            analytics_snapshot.algorithm(), value.city, analytics_snapshot.content_digest(paths[0]).hex(),
            signatures, [digest.hex() if digest is not None else None for digest in checkpoints],
            value.first_day.isoformat() if value.first_day else None,
            value.last_day.isoformat() if value.last_day else None,
        )
        rows = ((source, key, row.area, row.cell, row.captured, row.first, row.events, sorted(row.conflicts))
                for (source, key), row in value.offers.items())
        analytics_snapshot.store(f, payload, rows, lambda: signatures == tuple(_signature(path) for path in paths) + (_signature(_geography_path(value.city)),))
    except OSError:
        pass



def _geography_path(city):
    if city == ENGELS:
        return city_scope.ENGELS_BOUNDARY
    from .market_districts import ROOT as DISTRICTS
    return DISTRICTS / f'{city}.geojson'


def _source_paths(city):
    collection = ROOT / 'processed' / city / 'enriched_listings.csv'
    logs = tuple(ROOT / folder / city / filename for folder in ('processed','raw')
                 for filename in ('price_history.jsonl','actuality_state.jsonl'))
    return (collection, *logs)


def _release_paths():
    # Static code dependencies, not data. Paths resolved from the actual loaded modules.
    import ml_service.price_features as price_features
    import parser.schema as parser_schema
    import pipeline.engels_live.registry as registry
    base = Path(__file__).parent
    return tuple(base / f'{name}.py' for name in (
        'market_analytics','market_monitoring','analytics_response_cache','analytics_snapshot',
        'offer_quality','market_city','market_districts','market_map','radar_readonly','valuation_catalog',
    )) + (Path(price_features.__file__), Path(parser_schema.__file__), Path(registry.__file__))


# Bind fingerprint to the code that is loaded at process startup. A source
# replacement requires a service reload, not merely a cache invalidation.
_RELEASE_PATHS = _release_paths()
_RELEASE_EPOCH = response_cache.code_epoch(_RELEASE_PATHS)


def _response_fingerprint(city, period, observation_scope):
    try:
        if _RELEASE_EPOCH is None or tuple(response_cache.signature(p) for p in _RELEASE_PATHS) != _RELEASE_EPOCH[1]:
            return None
        cities = (ENGELS,) if city == ENGELS else LEGACY_CITIES
        today = datetime.now(timezone.utc).isoformat()
        paths = tuple(p for key in cities for p in (*_source_paths(key), _geography_path(key)))
        if not (city == ENGELS and observation_scope == 'historical_only'):
            paths += (ROOT / 'monitoring' / 'runs.jsonl',)
        return response_cache.source_token(paths, (
            _RELEASE_EPOCH[0], quality.VERSION, h3.__version__, str(ROOT.resolve()),
            city, period, observation_scope, city_scope.engels_enabled(),
            tuple((_market_day(today, key).isoformat()) for key in cities),
        ))
    except (OSError, ValueError):
        return None


def _load(city):
    require_market_city(city)
    paths = _source_paths(city)
    collection, logs = paths[0], paths[1:]
    def source_signature():
        return tuple(_signature(path) for path in paths) + (_signature(_geography_path(city)),)
    with _locks[city]:
        for _attempt in range(2):
            try:
                signature = source_signature()
                if signature[0] is None:
                    return None
                if city != ENGELS and _quality_epoch.get(city) != signature[-1]:
                    quality.district_index.cache_clear()
                    _quality_epoch[city] = signature[-1]
                previous = _cache.get(city)
                if previous and previous[0] == signature:
                    return previous[1]
                try:
                    # No persistent cache for the experimental city: its
                    # boundary/admission rule is an extra source of truth.
                    snapshot = None if city == ENGELS else analytics_snapshot.cache_file(city, ROOT)
                except (OSError, RuntimeError, ValueError):
                    snapshot = None
                updated = _advance(previous, logs, signature) if previous and city != ENGELS else None
                if not updated and not previous and snapshot:
                    updated = _restore_snapshot(snapshot, city, paths, signature)
                if updated:
                    value, checkpoints = updated
                else:
                    value = MarketAnalytics(city, collection, logs)
                    checkpoints = tuple(_checkpoint(p, sig) for p, sig in zip(logs, signature[1:]))
                if signature != source_signature():
                    continue  # Do not publish a prefix or CSV from a different epoch.
                if not updated and snapshot:
                    _store_snapshot(snapshot, value, paths, signature, checkpoints)
                    if signature != source_signature():
                        continue
                _cache[city] = (signature, value, checkpoints)
                return value
            except FileNotFoundError:
                continue  # A source was removed/replaced during the read.
            except (OSError, UnicodeError, csv.Error):
                return None
    return None


@router.get('')
def market_analytics(city: City, period: int = Query(30, ge=7, le=90),
                     observation_scope: Literal['live', 'historical_only'] | None = None):
    require_market_city(city)  # cache must never bypass the Engels feature gate
    location = response_cache.location(ROOT, city, period, observation_scope)
    def cacheable(payload):
        # If an on-disk city failed to load, its transient unavailable state
        # is deliberately not retained, even in an otherwise valid response.
        return all(row.get('available') or not _source_paths(row['city'])[0].is_file()
                   for row in payload['cities'])
    return response_cache.exact_response(location,
        lambda: _response_fingerprint(city, period, observation_scope),
        lambda: _calculate_market_analytics(city, period, observation_scope), cacheable)


def _calculate_market_analytics(city, period, observation_scope):

    # Preserve the three-city comparison and its period exactly; Engels gets
    # only its own dated observations, never a Saratov window or surrogate.
    indexes = {key: _load(key) for key in ((ENGELS,) if city == ENGELS else LEGACY_CITIES)}
    if not any(indexes.values()):
        raise HTTPException(503, 'Локальные выгрузки недоступны.')
    if city == ENGELS:
        index = indexes[ENGELS]
        archive = index.archive
        if observation_scope != 'live' and archive.price_observations:
            return archive.aggregate(period)
        if observation_scope == 'historical_only':
            raise HTTPException(503, 'Архив наблюдений Энгельса недоступен.')
        if observation_scope == 'live' and not index.last_day:
            raise HTTPException(503, 'Подтверждённых наблюдений Энгельса пока нет.')
    observed, journal_latest, journal_truncated = monitoring(ROOT / 'monitoring' / 'runs.jsonl')
    # Extend the displayed calendar to the most recent completed monitoring cycle
    # even when the admitted price index is stale; missing price days remain gaps.
    last_price_day = max((index.last_day for index in indexes.values() if index and index.last_day), default=None)
    last_monitoring_day = max((day for key in indexes for day in observed.get(key, {})), default=None)
    end = max((day for day in (last_price_day, last_monitoring_day) if day is not None), default=None)
    start = end - timedelta(days=period-1) if end else None
    cities, details = [], None
    for key, index in indexes.items():
        if index and start and end:
            stats, section = index.aggregate(start, end)
            cities.append(stats)
            if key == city:
                details = section
        else:
            cities.append({'city': key, 'available': index is not None and (key != ENGELS or bool(index.offers)), 'first_day': None, 'last_day': None,
                           'observed_days': 0, 'unique_offers': 0, 'price_observations': 0, 'median_ppm2': None,
                           'latest_offer_count': 0, 'appeared': None, 'withdrawn': None, 'paired_count': 0,
                           'decreased_count': 0, 'decrease_pct': None, 'median_decrease_pct': None, 'series': []})
    public_cities = []
    for stats in cities:
        item = dict(stats)
        days = observed.get(item['city'], {})
        item['monitoring'] = summarize(days, start, end) if start and end else None
        item['monitoring_latest_at'] = journal_latest
        source = ROOT / 'processed' / item['city'] / 'enriched_listings.csv'
        try:
            item['catalog_file_updated_at'] = datetime.fromtimestamp(source.stat().st_mtime, timezone.utc).isoformat()
        except OSError:
            item['catalog_file_updated_at'] = None
        item['monitoring_truncated'] = journal_truncated
        item['series'] = [{**day, 'monitoring': days.get(day['day'])} for day in stats['series']]
        public_cities.append(item)
    payload = {'start': start, 'end': end, 'period': period, 'cities': public_cities, 'selected': details}
    if city == ENGELS and observation_scope == 'live':
        payload['observation_scope'] = 'live'
    return payload
