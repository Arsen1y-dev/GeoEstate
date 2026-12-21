"""Summarize committed monitoring telemetry without running or writing to the collector."""

from __future__ import annotations

import argparse
import json
import math
import os
import stat
import sys
import tempfile
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path


CITIES = ('moscow', 'spb', 'saratov', 'engels')
SOURCES = {'yandex', 'avito', 'cian'}
COLLECTION_STATES = {'completed', 'stopped', 'empty_queue', 'blocked', 'deferred_source_blocked',
                     'browser_cleanup_failed', 'skipped_locked', 'missing_city', 'locked'}
ACTUALITY_STATES = {'completed', 'stopped', 'blocked', 'deferred_source_blocked', 'skipped_locked'}
COUNT_FIELDS = ('checked', 'confirmed_active', 'confirmed_removed', 'unknown')
MAX_RECORD_BYTES = 64 * 1024
MAX_JOURNAL_BYTES = 64 * 1024 * 1024
REPORT_TYPE = 'geoestate.monitoring_data_quality'


class JournalSizeLimit(OSError):
    """The read budget is exhausted: no window coverage is claimed."""


class InvalidRecord(ValueError):
    """The observation does not meet the writer's telemetry contract."""


def _timestamp(value):
    if not isinstance(value, str):
        raise InvalidRecord()
    try:
        stamp = datetime.fromisoformat(value.replace('Z', '+00:00') if value.endswith('Z') else value)
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise InvalidRecord()
        return stamp.astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise InvalidRecord() from exc


def _iso(stamp):
    return stamp.isoformat(timespec='microseconds') if stamp is not None else None


def _count(row, key):
    value = row.get(key)
    if type(value) is not int or value < 0:
        raise InvalidRecord()
    return value


def _optional_count(row, key):
    return _count(row, key) if key in row else None


def _object(pairs):
    value = {}
    for key, entry in pairs:
        if key in value:
            raise InvalidRecord()
        value[key] = entry
    return value


@dataclass(frozen=True)
class Event:
    kind: str
    run: str
    finished: datetime
    rows: tuple
    flags: tuple
    blocked: bool
    feed: tuple = ()


def _parse(body, end):
    """Normalize only aggregate evidence; never preserve error messages, paths or offer identities."""
    run = body.get('run')
    if not isinstance(run, str) or not run.strip() or len(run) > 96 or _timestamp(body.get('started_at')) > end:
        raise InvalidRecord()
    blocked = body.get('blocked_sources', [])
    if not isinstance(blocked, list) or not all(isinstance(s, str) and s in SOURCES for s in blocked):
        raise InvalidRecord()
    kind = body.get('kind', 'monitoring')
    if kind == 'link_discovery':
        if not isinstance(body.get('discovery'), list) or any(
            not isinstance(row, dict) or row.get('city') not in CITIES or not isinstance(row.get('status'), str)
            for row in body['discovery']
        ):
            raise InvalidRecord()
        return Event(kind, run, end, (), (), bool(blocked))
    feed = ()
    if 'engels' in body:
        f = body['engels']
        if not isinstance(f, dict) or f.get('city') != 'engels' or f.get('source') != 'approved_file' or f.get('network') is not False or not isinstance(f.get('status'), str):
            raise InvalidRecord()
        allowed = {'awaiting_approved_feed', 'waiting_for_delivery', 'staged_private', 'already_staged', 'no_eligible_observations', 'completed', 'empty_queue', 'failed', 'ok', 'stopped', 'locked', 'unavailable'}
        label = f['status'] if f['status'] in allowed else 'unknown'
        feed = (label, *(_optional_count(f,key) for key in ('pending_before','success','checked','routed','routed_gar','added_events')))
    if kind == 'engels_feed':
        if not feed: raise InvalidRecord()
        return Event(kind, run, end, (), (), bool(blocked), feed)
    if kind != 'monitoring':
        raise InvalidRecord()

    rows, flags = [], []
    for section, states in (('collection', COLLECTION_STATES), ('actuality', ACTUALITY_STATES)):
        if section not in body:
            continue  # --collection-only / --actuality-only, or an orderly stop between stages.
        values = body[section]
        if section == 'collection' and isinstance(values, dict):
            if values.get('status') not in ('failed', 'deferred_source_blocked'):
                raise InvalidRecord()
            flags.append((section, values['status']))
            continue
        if not isinstance(values, list):
            raise InvalidRecord()
        seen = set()
        for row in values:
            if not isinstance(row, dict):
                raise InvalidRecord()
            city, source, status = row.get('city'), row.get('source'), row.get('status')
            if section == 'actuality' and city is None and source is None and status in ('failed', 'deferred_browser_cleanup'):
                flags.append((section, status))
                continue
            if city not in CITIES or not isinstance(status, str) or status not in states:
                raise InvalidRecord()
            if not (section == 'actuality' and status == 'skipped_locked' and source is None) and (
                not isinstance(source, str) or source not in SOURCES
            ):
                raise InvalidRecord()
            if (city, source) in seen:
                raise InvalidRecord()
            seen.add((city, source))
            if section == 'collection':
                pending = _optional_count(row, 'pending_before')
                saved = _count(row, 'success') if status == 'completed' else _optional_count(row, 'success')
                if status == 'empty_queue' and (pending != 0 or saved not in (0, None)):
                    raise InvalidRecord()
                values_out = (0 if status == 'empty_queue' else saved, pending, _optional_count(row, 'errors'),
                              _optional_count(row, 'closed_skipped'), _optional_count(row, 'out_of_region'))
            else:
                fields = dict(zip(COUNT_FIELDS, (_optional_count(row, key) for key in COUNT_FIELDS)))
                missing = any(value is None for value in fields.values())
                if missing and (status != 'skipped_locked' or any(fields.values())):
                    raise InvalidRecord()
                if not missing and fields['checked'] != sum(fields[key] for key in COUNT_FIELDS[1:]):
                    raise InvalidRecord()
                values_out = tuple(fields.values()) if not missing else (None,) * len(COUNT_FIELDS)
            rows.append((section, city, source, status, values_out))
    return Event(kind, run, end, tuple(rows), tuple(flags), bool(blocked), feed)


def _lines(stream, remaining):
    while remaining:
        line = stream.readline(min(MAX_RECORD_BYTES + 1, remaining))
        if not line:
            raise OSError('journal truncated while reading')
        remaining -= len(line)
        too_long = len(line) > MAX_RECORD_BYTES
        while too_long and not line.endswith(b'\n') and remaining:
            line = stream.readline(min(MAX_RECORD_BYTES + 1, remaining))
            if not line:
                raise OSError('journal truncated while reading')
            remaining -= len(line)
        yield line if not too_long else None, line.endswith(b'\n')


def _append(rows, event):
    for section, city, source, status, counters in event.rows:
        rows[city, section].append((event.finished, status, source, counters))


def _latest(history, event):
    for section, city, source, status, counters in event.rows:
        key = (city, section)
        if key not in history or event.finished >= history[key][0]:
            history[key] = (event.finished, status, source, counters)


def _wire_stamp(row):
    return _iso(row[0]) if row else None


def _stage(rows, last, label):
    complete = [row for row in rows if row[1] == 'completed']
    values = [row[3] for row in rows if row[3][0] is not None]
    result = {'rows': len(rows), 'completed_rows': len(complete), 'last_observed_at': _wire_stamp(last),
              'latest_status': last[1] if last else None,
              'status_counts': dict(sorted(Counter(row[1] for row in rows).items()))}
    if label == 'collection':
        result.update(saved=sum(row[0] for row in values) if values else None,
                      pending_before_latest=last[3][1] if last else None,
                      error_count=sum(row[2] for row in values) if values and all(row[2] is not None for row in values) else None,
                      last_completed_save_at=_wire_stamp(next((row for row in reversed(complete) if row[3][0]), None)))
    else:
        for index, key in enumerate(COUNT_FIELDS):
            result[key] = sum(row[index] for row in values) if values else None
        result['confirmed'] = result['confirmed_active'] + result['confirmed_removed'] if values else None
        result['unknown_fraction'] = round(result['unknown'] / result['checked'], 6) if result['checked'] else None
        confirmed = [row for row in complete if row[3][1] or row[3][2]]
        result['last_completed_confirmation_at'] = _wire_stamp(confirmed[-1] if confirmed else None)
    return result


def _issue(code, **details):
    return {'code': code, **details}


def audit(journal: Path, *, now: datetime | None = None, max_age_hours: float = 24, freshness_hours: float = 3):
    if not math.isfinite(max_age_hours) or not 1 <= max_age_hours <= 168:
        raise ValueError('max_age_hours must be 1..168')
    if not math.isfinite(freshness_hours) or not .25 <= freshness_hours <= 168:
        raise ValueError('freshness_hours must be .25..168')
    freshness_hours = min(freshness_hours, max_age_hours)
    issues, warnings = [], []
    recent, conflicts, historical_latest = {}, set(), {}
    scan = {'file_read': False, 'monitoring_runs': 0, 'discovery_runs': 0, 'engels_feed_runs': 0, 'latest_monitoring_at': None,
            'malformed_records': 0, 'historical_malformed_records': 0, 'duplicate_runs_ignored': 0,
            'conflicting_runs': 0, 'future_records': 0, 'partial_tail_ignored': False,
            'bytes_seen': None, 'read_limit_bytes': MAX_JOURNAL_BYTES}
    latest_monitoring = None
    latest_feed = None
    if now is not None:
        now = _timestamp(now.isoformat())
    window_start = None
    try:
        if not stat.S_ISREG(journal.stat().st_mode):
            raise OSError('journal is not a regular file')
        with journal.open('rb') as stream:
            size = os.fstat(stream.fileno()).st_size
            scan['bytes_seen'] = size
            if size > MAX_JOURNAL_BYTES:
                raise JournalSizeLimit()
            now = now or datetime.now(timezone.utc)
            window_start = now - timedelta(hours=max_age_hours)
            for line, committed in _lines(stream, size):
                if not committed:
                    scan['partial_tail_ignored'] = True
                    break
                end = None
                try:
                    if line is None:
                        raise InvalidRecord()
                    body = json.loads(line.decode('utf-8'), object_pairs_hook=_object)
                    if not isinstance(body, dict):
                        raise InvalidRecord()
                    end = _timestamp(body.get('finished_at'))
                    if end > now:
                        scan['future_records'] += 1
                        continue
                    event = _parse(body, end)
                except (TypeError, ValueError, RecursionError):
                    scan['historical_malformed_records' if end is not None and end < window_start else 'malformed_records'] += 1
                    continue
                if end < window_start:
                    _latest(historical_latest, event)
                    if event.kind == 'monitoring':
                        latest_monitoring = max(latest_monitoring or end, end)
                    continue
                identity = (event.kind, event.run)
                if identity in conflicts:
                    continue
                if identity in recent:
                    if recent[identity] == event:
                        scan['duplicate_runs_ignored'] += 1
                    else:
                        recent.pop(identity)
                        conflicts.add(identity)
                else:
                    recent[identity] = event
            scan['file_read'] = True
    except OSError as exc:
        issues.append(_issue('journal_size_limit' if isinstance(exc, JournalSizeLimit) else 'journal_unavailable'))
        recent.clear()
        historical_latest.clear()
        latest_monitoring = None
    now = now or datetime.now(timezone.utc)
    window_start = window_start or now - timedelta(hours=max_age_hours)
    scan['conflicting_runs'] = len(conflicts)
    for key in ('malformed_records', 'conflicting_runs', 'future_records'):
        if scan[key]:
            issues.append(_issue(key, count=scan[key]))
    for key in ('historical_malformed_records', 'duplicate_runs_ignored', 'partial_tail_ignored'):
        if scan[key]:
            warnings.append(_issue(key))
    integrity_issue = bool(issues)

    per_stage = defaultdict(list)
    section_status = {}
    for event in sorted(recent.values(), key=lambda event: event.finished):
        scan_key = {'monitoring':'monitoring_runs','link_discovery':'discovery_runs','engels_feed':'engels_feed_runs'}[event.kind]
        if event.feed: latest_feed = (event.finished,event.feed)
        scan[scan_key] += 1
        if event.kind == 'monitoring':
            latest_monitoring = max(latest_monitoring or event.finished, event.finished)
        for section, *_ in event.rows:
            section_status[section] = 'observed'
        for section, status in event.flags:
            section_status[section] = status
        if event.blocked:
            scan['runs_reporting_source_block'] = scan.get('runs_reporting_source_block', 0) + 1
        _append(per_stage, event)
        _latest(historical_latest, event)
    scan['latest_monitoring_at'] = _iso(latest_monitoring)
    scan.setdefault('runs_reporting_source_block', 0)

    fresh_since = now - timedelta(hours=freshness_hours)
    cities = {city: {} for city in CITIES}
    for city in CITIES:
        for section in ('collection', 'actuality'):
            bundle = (city, section)
            rows = per_stage[bundle]
            current = cities[city][section] = _stage(rows, historical_latest.get(bundle), section)
            if integrity_issue:
                continue  # Bad input is not equivalent to an observed zero or a grace-window violation.
            fresh = [row for row in rows if row[0] >= fresh_since]
            if not fresh:
                code = 'stale_activity' if current['last_observed_at'] else 'no_observation'
                issues.append(_issue(code, city=city, stage=section))
                continue
            latest_rows = [row for row in fresh if row[0] == fresh[-1][0]]
            disruptive = {'blocked', 'deferred_source_blocked', 'browser_cleanup_failed'}
            failed = next((row[1] for row in latest_rows if row[1] in disruptive), None)
            if failed and not any(row[1] == 'completed' and (section == 'collection' or row[3][1] or row[3][2])
                                  for row in latest_rows):
                issues.append(_issue('latest_city_stage_not_completed', city=city, stage=section, observed_status=failed))
            elif section == 'actuality':
                if not any(row[1] == 'completed' and (row[3][1] or row[3][2]) for row in fresh):
                    code = 'no_completed_confirmation' if any(row[3][0] for row in fresh) else 'no_checks'
                    issues.append(_issue(code, city=city, stage=section))
            elif not any(row[1] in ('completed', 'empty_queue') for row in fresh):
                issues.append(_issue('no_completed_collection', city=city, stage=section))
            elif current['pending_before_latest'] and not any(
                any(value for value in (row[3][0], row[3][3], row[3][4])) for row in fresh if row[1] == 'completed'
            ):
                warnings.append(_issue('pending_without_collection_progress', city=city, stage=section))
    if not integrity_issue:
        if not scan['monitoring_runs']:
            issues.append(_issue('no_recent_monitoring_runs'))
        for section, status in section_status.items():
            if status != 'observed':
                issues.append(_issue('latest_stage_not_completed', stage=section, observed_status=status))
    global_unhealthy = any('city' not in issue for issue in issues)
    for city, entry in cities.items():
        entry['status'] = 'error' if integrity_issue else 'unhealthy' if global_unhealthy or any(
            issue.get('city') == city for issue in issues
        ) else 'ok'
    return {'report_type': REPORT_TYPE, 'schema_version': 1, 'status': 'error' if integrity_issue else 'unhealthy' if issues else 'ok',
            'generated_at': _iso(now), 'window_start': _iso(window_start), 'window_hours': max_age_hours,
            'fresh_since': _iso(fresh_since), 'freshness_hours': freshness_hours,
            'journal': scan, 'cities': cities, 'issues': issues, 'warnings': warnings,
            'engels_approved_feed': dict(zip(('status','pending_before','success','checked','routed','routed_gar','added_events'),latest_feed[1]), observed_at=_iso(latest_feed[0])) if latest_feed else None}


def _safe_output(journal: Path, output: Path):
    input_folder = journal.absolute().parent.resolve()
    destination = output.parent.resolve(strict=True) / output.name
    if destination == journal.resolve() or destination.is_relative_to(input_folder):
        raise OSError('the report must be outside the input journal directory')
    if destination.suffix != '.json' or output.is_symlink() or (destination.exists() and not destination.is_file()):
        raise OSError('the report must be a regular file')
    if journal.exists() and destination.exists() and os.path.samefile(journal, destination):
        raise OSError('the report cannot alias its input')
    if destination.exists():
        try:
            if destination.stat().st_size > MAX_RECORD_BYTES:
                raise OSError('refusing to replace a non-report file')
            existing_report = json.loads(destination.read_text(encoding='utf-8'))
            if not isinstance(existing_report, dict) or existing_report.get('report_type') != REPORT_TYPE:
                raise OSError('refusing to replace a non-report file')
        except (ValueError, RecursionError) as exc:
            raise OSError('refusing to replace a non-report file') from exc
    return destination


def write_report(output: Path, report):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=output.parent, delete=False) as handle:
            temporary = handle.name
            json.dump(report, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, output)
        temporary = None
    finally:
        if temporary:
            Path(temporary).unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--journal', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True, help='report file in a separate existing output directory')
    parser.add_argument('--max-age-hours', type=float, default=24, help='hours summarized in the report')
    parser.add_argument('--freshness-hours', type=float, default=3, help='maximum age of usable activity')
    parser.add_argument('--now', help='timezone-aware ISO timestamp for offline reproduction')
    args = parser.parse_args(argv)
    try:
        now = _timestamp(args.now) if args.now is not None else None
    except InvalidRecord:
        parser.error('--now must be an ISO timestamp with a timezone')
    try:
        destination = _safe_output(args.journal, args.output)
        report = audit(args.journal, now=now, max_age_hours=args.max_age_hours, freshness_hours=args.freshness_hours)
        write_report(destination, report)
    except (OSError, ValueError):
        print('GeoEstate quality audit could not read its options or publish a separate report.', file=sys.stderr)
        return 2
    print(f"GeoEstate quality audit: {report['status']}; {len(report['issues'])} issue(s), {len(report['warnings'])} warning(s).")
    return {'ok': 0, 'unhealthy': 1, 'error': 2}[report['status']]


if __name__ == '__main__':
    raise SystemExit(main())
