"""Public aggregate counts from completed monitoring cycles; no IDs or logs leave the server."""
from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
from threading import Lock

from .radar_readonly import _market_day
from .valuation_catalog import _parse_observed_at

# Current journal is under 8 MiB. Bound the reader on a growing service.
MAX_BYTES = 16 * 1024 * 1024
_lock = Lock()
_cached = None
FIELDS = ("new_links", "new_cards", "rechecked", "confirmed_active", "confirmed_removed", "newly_removed", "price_changes", "unknown")

def _count(value):
    return value if type(value) is int and value >= 0 else None

def _aggregate(path):
    if not path.is_file():
        return {}, None, False
    # Read a stable complete prefix. Ignore incomplete final records added during the read.
    with path.open('rb') as stream:
        size = stream.seek(0, 2)
        offset = max(0, size - MAX_BYTES)
        stream.seek(offset)
        if offset:
            stream.readline()
        raw = stream.read(size - stream.tell())
    if not raw.endswith(b'\n'):
        raw = raw.rsplit(b'\n', 1)[0] if b'\n' in raw else b''
    unique = {}
    now = datetime.now(timezone.utc)
    for line in raw.splitlines():
        try:
            row = json.loads(line)
            if not isinstance(row, dict):
                continue
            run = row.get('run')
            finish = _parse_observed_at(row.get('finished_at'))
            if not isinstance(run, str) or not run or not finish or finish > now:
                continue
            # Duplicate completed rows are one cycle; contradictory duplicates cannot be reconciled.
            if run in unique and unique[run] != row:
                unique[run] = None
            else:
                unique[run] = row
        except (ValueError, TypeError):
            continue
    buckets = defaultdict(lambda: defaultdict(list))
    latest = None
    for row in unique.values():
        if row is None:
            continue
        finish = _parse_observed_at(row.get('finished_at'))
        latest = max(latest, finish) if latest is not None else finish
        # Older rows may not contain the new link-discovery fields. Preserve missing vs 0.
        coll = row.get('collection', [])
        actual = row.get('actuality', [])
        if not isinstance(coll, list) or not isinstance(actual, list):
            continue
        cities = {x.get('city') for x in coll + actual if isinstance(x,dict) and isinstance(x.get('city'),str)}
        for city in cities.intersection({'moscow','spb','saratov','engels'}):
            cs = [x for x in coll if isinstance(x,dict) and x.get('city') == city]
            ac = [x for x in actual if isinstance(x,dict) and x.get('city') == city]
            # Multiple sources in a cycle can be legitimate. Sum per field only where all entries report it.
            def total(rows, key):
                nums = [_count(x.get(key)) for x in rows]
                return sum(nums) if nums and all(n is not None for n in nums) else None
            def col(rows):
                nums = [_count(x.get('success')) if x.get('status') != 'empty_queue' else 0 for x in rows]
                return sum(nums) if nums and all(n is not None for n in nums) else None
            discovery = [x.get('link_discovery') for x in cs if isinstance(x.get('link_discovery'),dict)]
            # Older schema omits link-discovery both on no attempt and missing telemetry; sum explicitly reported only.
            values = {'new_links': total(discovery,'new'), 'new_cards': col(cs), 'rechecked': total(ac,'checked'),
                      **{k:total(ac,k) for k in FIELDS[3:]}}
            day = _market_day(finish.isoformat(), city)
            buckets[city][day].append(values)
    result = {}
    for city, days in buckets.items():
        result[city] = {}
        for day, rows in days.items():
            vals = {}
            for field in FIELDS:
                nums = [x[field] for x in rows if x[field] is not None]
                vals[field] = sum(nums) if nums else None
                vals[field + '_reported_cycles'] = len(nums)
            result[city][day] = {'cycles':len(rows), **vals}
    return result, latest.isoformat() if latest else None, bool(offset)

def monitoring(path: Path):
    global _cached
    try:
        stat = path.stat()
        signature = (str(path),stat.st_dev,stat.st_ino,stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns)
        with _lock:
            if _cached and _cached[0] == signature:
                return _cached[1]
            data = _aggregate(path)
            _cached = signature, data
            return data
    except (OSError, UnicodeError, ValueError):
        return {}, None, False

def summarize(days, start, end):
    selected = [days[d] for d in sorted(days) if start <= d <= end]
    result = {'cycles': sum(x['cycles'] for x in selected),
              'observed_days':len(selected)}
    for field in FIELDS:
        vals = [x[field] for x in selected if x[field] is not None]
        result[field] = sum(vals) if vals else None
        result[field + '_reported_cycles'] = sum(x[field + '_reported_cycles'] for x in selected)
    return result
