"""Read-only gates for regional dataset admission and prospective model validation.

This module does not publish models, discover listings, or mutate source data.
A locally reviewed house evidence manifest is independent of listing-source flags.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import random
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path
from statistics import mean
from typing import Iterable, Mapping

CITIES = frozenset({'moscow', 'spb', 'saratov', 'engels'})
CLASSES = frozenset({'whole', 'share', 'room', 'auction', 'unknown'})
HASH = re.compile(r'^[0-9a-f]{64}$')
TTL = timedelta(hours=24)
H3_RESOLUTION = {'moscow': 7, 'spb': 7, 'saratov': 9, 'engels': 9}


def instant(s):
    try:
        t = datetime.fromisoformat(str(s).replace('Z', '+00:00'))
    except (ValueError, TypeError):
        return None
    return t.astimezone(timezone.utc) if t.tzinfo else None


def finite_number(v):
    if isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def listing_key(row):
    src = str(row.get('source') or '').strip().lower()
    oid = str(row.get('offer_id') or '').strip()
    return (src, oid) if src and oid else None


def reviewed_house_manifest(path, registry_sha, boundary_sha):
    """The caller supplies independently reviewed registry and boundary hashes.

    No bbox, source coordinates, or city names on a listing establish a house.
    Separate provenance-bearing artifact is indispensable; flags alone fail.
    """
    if not all(isinstance(s, str) and HASH.fullmatch(s) for s in (registry_sha, boundary_sha)):
        raise ValueError('independent GAR and official boundary SHA-256 required')
    obj = json.loads(Path(path).read_text())
    if (obj.get('city') != 'engels' or obj.get('registry_sha256') != registry_sha or
            obj.get('boundary_sha256') != boundary_sha or not instant(obj.get('verified_at'))):
        raise ValueError('house manifest provenance mismatch')
    houses = {}
    for r in obj.get('houses', []):
        key = str(r.get('gar_house_id') or '')
        lat, lon = finite_number(r.get('latitude')), finite_number(r.get('longitude'))
        if (not key or key in houses or not r.get('coordinate_source') or
                r.get('inside_city') is not True or lat is None or lon is None or
                not -90 <= lat <= 90 or not -180 <= lon <= 180):
            raise ValueError('invalid or duplicate independent house proof')
        houses[key] = (lat, lon)
    return houses


def coordinate_distance_m(a, b):
    x, y = map(math.radians, a)
    X, Y = map(math.radians, b)
    d = math.sin((X - x) / 2) ** 2 + math.cos(x) * math.cos(X) * math.sin((Y - y) / 2) ** 2
    return 2 * 6371000 * math.asin(min(1, math.sqrt(max(0, d))))


def engels_spatial_reason(row, houses: Mapping, *, tolerance_m=25):
    # This gate is conservative: historical prices remain usable for archive,
    # but not as geolocated model input until coordinates are independently verified.
    if row.get('city') != 'engels' or row.get('locality_evidence') != 'gar_settlement':
        return 'unverified_locality'
    house_id = str(row.get('gar_house_id') or '')
    if not house_id or house_id not in houses:
        return 'no_independent_house_coordinates'
    lat, lon = finite_number(row.get('latitude')), finite_number(row.get('longitude'))
    if (lat is None or lon is None or not -90 <= lat <= 90 or not -180 <= lon <= 180 or
            coordinate_distance_m((lat, lon), houses[house_id]) > tolerance_m):
        return 'coordinate_conflict'
    if not instant(row.get('parsed_at')):
        return 'capture_time_missing'
    return None


def engels_training_preflight(rows: Iterable[dict], houses: Mapping, *, min_rows=1000, min_houses=100):
    counts = Counter()
    eligible = set()
    house_ids = set()
    rows = list(rows)
    repeated = Counter(listing_key(r) for r in rows)
    for row in rows:
        k = listing_key(row)
        reason = engels_spatial_reason(row, houses)
        if not k or repeated[k] != 1:
            reason = reason or 'duplicate_or_missing_id'
        if reason:
            counts[reason] += 1
            continue
        eligible.add(k)
        house_ids.add(str(row['gar_house_id']))
    # Admission is a preflight only; no targets examined and no training is triggered.
    return {'rows': len(rows), 'spatial_eligible': len(eligible), 'houses': len(house_ids),
            'excluded_by_reason': dict(counts), 'train_preflight_passed': (
                len(eligible) >= min_rows and len(house_ids) >= min_houses),
            'forecast_ready': False, 'live_ready': False}


def engels_native_preflight(batches: Iterable[dict], states: Iterable[dict], saratov_current_ids,
                            independent_houses: Mapping, approved_sources: set[str], now):
    """An accepted card and recheck must be same ID, ordered, genuinely fresh.

    approved_sources is supplied by operator from a separate authorization review.
    A successful old verification does not make an archive card a current offer.
    """
    if not isinstance(now, datetime) or now.tzinfo is None:
        raise ValueError('timezone required')
    latest = {}
    for state in states:
        k = listing_key(state)
        t = instant(state.get('last_checked_at') or state.get('checked_at'))
        if k and t and t <= now and (k not in latest or t >= latest[k][0]):
            latest[k] = (t, state)
    reasons = Counter()
    eligible = set()
    for row in batches:
        k = listing_key(row)
        captured = instant(row.get('parsed_at'))
        t, s = latest.get(k, (None, {}))
        if not k or k in saratov_current_ids:
            reason = 'missing_or_cross_city_id'
        elif k[0] not in approved_sources:
            reason = 'source_authorization_unconfirmed'
        elif row.get('observation_scope') == 'historical_only':
            reason = 'historical_only'
        elif (not captured or captured > now or not t or t < captured or now - t > TTL or
              s.get('city') != 'engels' or s.get('observation_scope') == 'historical_only' or
              s.get('error') or s.get('success') is False or s.get('is_closed') is not False):
            reason = 'no_fresh_same_id_active_check'
        else:
            reason = engels_spatial_reason(row, independent_houses)
        if reason:
            reasons[reason] += 1
        else:
            eligible.add(k)
    return {'live_spatial_eligible': len(eligible), 'excluded_by_reason': dict(reasons),
            'continuous_intake_proven': False}  # requires a separate sustained observation window


def shadow_summary(rows: Iterable[dict]):
    """Wrong/ambiguous LLM strings are abstentions; never authorize publication."""
    counters = Counter()
    classes = defaultdict(Counter)
    for row in rows:
        expected = row.get('expected')
        if expected not in CLASSES:
            raise ValueError('unrecognized human label')
        result = str(row.get('result') or '').strip().lower()
        counters['total'] += 1
        classes[expected]['total'] += 1
        if result not in CLASSES or result == 'unknown':
            counters['abstain'] += 1
            classes[expected]['abstain'] += 1
        elif result == expected:
            counters['correct'] += 1
            classes[expected]['correct'] += 1
        else:
            counters['wrong'] += 1
            classes[expected]['wrong'] += 1
            if result == 'whole' and expected != 'whole':
                counters['unsafe_whole'] += 1
    return {'counts': dict(counters), 'per_class': dict(classes),
            'shadow_only': True, 'may_override_quality_filter': False}


def valid_block(cell, city):
    # Structural H3 cell validation; geographic admission separately performed by the quality pipeline.
    raw = str(cell or '')
    if not re.fullmatch(r'[0-9a-f]{15}',raw): return False
    index = int(raw,16)
    resolution = (index >> 52) & 15
    return ((index >> 59) & 15) == 1 and resolution == H3_RESOLUTION[city]


def property_fingerprints(row):
    fp = row.get('property_fingerprint')
    extra = row.get('property_fingerprints',[])
    if not isinstance(extra,list) or not all(isinstance(s,str) and HASH.fullmatch(s) for s in [fp,*extra]):
        raise ValueError('invalid property fingerprint set')
    return set([fp,*extra])


def independent_window_preflight(manifest, cohort, *, now=None):
    """No target prices read. This function requires only label-free cohort metadata."""
    now = now or datetime.now(timezone.utc)
    if manifest.get('city') not in CITIES:
        raise ValueError('explicit valid city is required')
    if manifest['city'] in {'moscow','saratov'} and not HASH.fullmatch(str(manifest.get('scope_geometry_sha256') or '')):
        raise ValueError('regional prospective manifest requires exact scope geometry')
    if manifest.get('h3_resolution',H3_RESOLUTION[manifest['city']]) != H3_RESOLUTION[manifest['city']]:
        raise ValueError('obsolete H3 coverage definition')
    start, end = instant(manifest.get('start')), instant(manifest.get('end_exclusive'))
    frozen, trained = instant(manifest.get('frozen_at')), instant(manifest.get('training_cutoff'))
    if not all((start, end, frozen, trained)) or not trained <= frozen < start < end <= now:
        raise ValueError('not a completed independent future window')
    if end - start < timedelta(days=2):
        raise ValueError('window must span at least two days')
    expected = manifest.get('artifacts_sha256', {})
    if set(expected) != {'baseline', 'challenger', 'feature_code', 'training_fingerprints'} or not all(
            isinstance(s, str) and HASH.fullmatch(s) for s in expected.values()):
        raise ValueError('frozen artifact hashes missing')
    eligible = {}
    seen_keys = set()
    rejects = Counter()
    for row in cohort:
        k = listing_key(row)
        ts = instant(row.get('captured_at'))
        fps = property_fingerprints(row)
        if manifest.get('scope_geometry_sha256') and row.get('scope_geometry_sha256') != manifest['scope_geometry_sha256']:
            raise ValueError('scope geometry differs from frozen coverage definition')
        if row.get('price') is not None or row.get('actual_price') is not None:
            raise ValueError('label found in blind cohort')
        if (row.get('city') != manifest['city'] or not ts or not start <= ts < end or
                not k or not fps or not HASH.fullmatch(str(row.get('feature_sha256') or '')) or not valid_block(row.get('h3_block'),manifest['city'])):
            raise ValueError('identity, region, time, fingerprint, or block coverage invalid')
        if k in seen_keys:
            raise ValueError('duplicated listing in independent cohort')
        seen_keys.add(k)
        # Do not silently drop difficult prediction rows; explicit independent
        # eligibility is defined before any label is inspected.
        if row.get('eligible') is not True:
            reason = row.get('exclusion_reason')
            if reason not in {'non_whole_flat', 'not_in_city', 'unverified_provenance', 'duplicate_property'}:
                raise ValueError('unpermitted exclusion from eligible population')
            rejects[reason] += 1
            continue
        eligible[k] = row
    fps = [f for r in eligible.values() for f in property_fingerprints(r)]
    if len(set(fps)) != len(fps):
        raise ValueError('duplicate property in scored cohort')
    blocks = {r['h3_block'] for r in eligible.values()}
    dates = {instant(r['captured_at']).date() for r in eligible.values()}
    # Fixed conservative thresholds, not configurable after window closes.
    n_min = 2500
    return eligible, {'n_eligible': len(eligible), 'h3_blocks': len(blocks), 'days': len(dates),
                      'excluded': dict(rejects), 'qualified': len(eligible)>=n_min and len(blocks)>=100 and len(dates)>=2}


def validate_prediction_coverage(manifest, eligible, predictions):
    by_key = {}
    for r in predictions:
        k = listing_key(r)
        a, b = finite_number(r.get('baseline_rub')), finite_number(r.get('challenger_rub'))
        if k not in eligible or k in by_key or a is None or b is None or a <= 0 or b <= 0 or r.get('city') != manifest['city'] or r.get('feature_sha256') != eligible[k]['feature_sha256'] or r.get('baseline_sha256') != manifest['artifacts_sha256']['baseline'] or r.get('challenger_sha256') != manifest['artifacts_sha256']['challenger']:
            raise ValueError('full finite same-city prediction coverage and frozen features required')
        by_key[k] = (a, b)
    if by_key.keys() != eligible.keys():
        raise ValueError('missing predictions; do not score a screened subset')
    return by_key

def evaluate_predictions(manifest, cohort, predictions, training_fingerprints, labels_loader, *, now=None):
    """Only load labels after qualifying coverage and both full prediction vectors.

    Callers must verify frozen artifacts before producing predictions and supply
    the fingerprints from that frozen training snapshot, not an edited set.
    """
    eligible, stats = independent_window_preflight(manifest, cohort, now=now)
    if not stats['qualified']:
        return {**stats, 'labels_opened': False, 'release_qualified': False}
    if any(property_fingerprints(r) & training_fingerprints for r in eligible.values()):
        raise ValueError('training/holdout property overlap')
    by_key = validate_prediction_coverage(manifest, eligible, predictions)
    actual = {}
    for r in labels_loader():
        k = listing_key(r)
        price = finite_number(r.get('actual_price'))
        if k not in eligible or k in actual or price is None or price <= 0 or r.get('city') != manifest['city']:
            raise ValueError('invalid/mismatched label')
        actual[k] = price
    if actual.keys() != eligible.keys():
        raise ValueError('missing labels')
    errors = [(abs(a-actual[k]), abs(b-actual[k]), actual[k]) for k,(a,b) in by_key.items()]
    base_mape = mean(a/y for a,b,y in errors)*100
    candidate_mape = mean(b/y for a,b,y in errors)*100
    base_mae, candidate_mae = mean(a for a,b,y in errors), mean(b for a,b,y in errors)
    groups = defaultdict(list)
    for k, (a,b) in by_key.items():
        y = actual[k]
        groups[eligible[k]['h3_block']].append((abs(a-y)-abs(b-y))/y*100)
    totals = [(sum(values), len(values)) for values in groups.values()]
    rng = random.Random(20261221)
    sampled = []
    for _ in range(5000):
        picks = rng.choices(totals, k=len(totals))
        sampled.append(sum(s for s,n in picks)/sum(n for s,n in picks))
    sampled.sort()
    ci = [sampled[124], sampled[4874]]
    return {**stats, 'labels_opened': True, 'baseline_mape': base_mape, 'candidate_mape': candidate_mape,
            'paired_spatial_gain_ci95_pp': ci,
            'baseline_mae': base_mae, 'candidate_mae': candidate_mae,
            'absolute_target_met': candidate_mape <= 5,
            # Still a research result: paired spatial uncertainty and serving validation are required.
            'release_qualified': False,
            'needs_release_validation': True,
            'candidate_non_degrading': candidate_mape <= base_mape and candidate_mae <= base_mae,
            'statistical_gate_passed': candidate_mape <= 5 and ci[0] > 0 and candidate_mae <= base_mae}


def freeze_manifest(destination, *, city, training_cutoff, start, end, artifacts, now=None, scope_geometry_sha256=None):
    """Record candidate artifact hashes before the forecast window starts."""
    now = now or datetime.now(timezone.utc)
    if city not in CITIES or not all(isinstance(t, datetime) and t.tzinfo for t in (now, training_cutoff, start, end)) or not training_cutoff <= now < start < end or end-start < timedelta(days=2):
        raise ValueError('freeze before independent future window; timezone and dates required')
    required = {'baseline', 'challenger', 'feature_code', 'training_fingerprints'}
    if set(artifacts) != required:
        raise ValueError('all frozen artifacts required')
    if city in {'moscow','saratov'} and not HASH.fullmatch(str(scope_geometry_sha256 or '')):
        raise ValueError('regional prospective freeze requires exact scope geometry')
    obj = {'city': city, 'training_cutoff': training_cutoff.isoformat(), 'frozen_at': now.isoformat(),
           'start': start.isoformat(), 'end_exclusive': end.isoformat(),
           'artifacts_sha256': {k: sha256(v) for k,v in artifacts.items()},
           'minimum_eligible':2500, 'minimum_h3_blocks':100, 'minimum_days':2, 'h3_resolution':H3_RESOLUTION[city],
           'metric':'MAPE of asking prices on eligible prospectively captured whole flats',
           'absolute_target_pct':5}
    if scope_geometry_sha256 is not None:
        if not isinstance(scope_geometry_sha256,str) or not HASH.fullmatch(scope_geometry_sha256):
            raise ValueError('invalid coverage geometry hash')
        obj['scope_geometry_sha256'] = scope_geometry_sha256
    with Path(destination).open('x') as stream:
        json.dump(obj, stream, indent=2)
    return obj


def verify_frozen_artifacts(manifest, artifacts):
    expected = manifest['artifacts_sha256']
    if set(artifacts) != set(expected) or any(sha256(path) != expected[key] for key,path in artifacts.items()):
        raise ValueError('frozen artifacts changed or missing')
    with Path(artifacts['training_fingerprints']).open() as f:
        result = {line.strip() for line in f if line.strip()}
    if not result or any(not HASH.fullmatch(fp) for fp in result):
        raise ValueError('missing or malformed training property fingerprints')
    return result


def evaluate_from_files(manifest_path, cohort_path, predictions_path, labels_path, artifacts, report_path, *, now=None):
    manifest = json.loads(Path(manifest_path).read_text())
    training_fingerprints = verify_frozen_artifacts(manifest, artifacts)
    # Reserve one result path before opening the labels; a read failure or invalid
    # prediction does not silently permit optimizing against the same targets.
    with Path(report_path).open('x') as out:
        try:
            result = evaluate_predictions(manifest, read_jsonl(cohort_path), read_jsonl(predictions_path),
                                          training_fingerprints, lambda: read_jsonl(labels_path), now=now)
        except Exception as exc:
            json.dump({'status':'evaluation_failed', 'error':type(exc).__name__}, out)
            raise
        json.dump(result, out, ensure_ascii=False, indent=2)
    return result


def read_jsonl(path):
    with Path(path).open() as f:
        for line in f:
            if line.strip():
                yield json.loads(line)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--engels-csv', type=Path)
    p.add_argument('--house-manifest', type=Path)
    p.add_argument('--registry-sha')
    p.add_argument('--boundary-sha')
    p.add_argument('--shadow-jsonl', type=Path)
    p.add_argument('--freeze', type=Path, help='Create new prospective manifest (exclusive)')
    p.add_argument('--score', type=Path, help='Write one-use score report (exclusive)')
    p.add_argument('--manifest', type=Path)
    p.add_argument('--city', choices=sorted(CITIES))
    p.add_argument('--scope-geometry-sha256')
    p.add_argument('--training-cutoff')
    p.add_argument('--start')
    p.add_argument('--end-exclusive')
    p.add_argument('--baseline', type=Path)
    p.add_argument('--challenger', type=Path)
    p.add_argument('--feature-code', type=Path)
    p.add_argument('--training-fingerprints', type=Path)
    p.add_argument('--cohort', type=Path)
    p.add_argument('--predictions', type=Path)
    p.add_argument('--labels', type=Path)
    a = p.parse_args()
    if a.freeze or a.score:
        if a.freeze and a.score:
            p.error('freeze or score, not both')
        artifacts = {k:getattr(a,k) for k in ('baseline','challenger','feature_code','training_fingerprints')}
        if not all(artifacts.values()): p.error('all four artifact file paths are required')
        if a.freeze:
            result = freeze_manifest(a.freeze, city=a.city, training_cutoff=instant(a.training_cutoff),
                                     start=instant(a.start), end=instant(a.end_exclusive), artifacts=artifacts,scope_geometry_sha256=a.scope_geometry_sha256)
        else:
            if not all((a.manifest,a.cohort,a.predictions,a.labels)): p.error('manifest, cohort, prediction and label paths required')
            result = evaluate_from_files(a.manifest,a.cohort,a.predictions,a.labels,artifacts,a.score)
        print(json.dumps(result,ensure_ascii=False))
    if a.engels_csv:
        houses = reviewed_house_manifest(a.house_manifest, a.registry_sha, a.boundary_sha) if a.house_manifest else {}
        with a.engels_csv.open() as f:
            print(json.dumps(engels_training_preflight(csv.DictReader(f), houses), ensure_ascii=False))
    if a.shadow_jsonl:
        print(json.dumps(shadow_summary(read_jsonl(a.shadow_jsonl)), ensure_ascii=False))
    if not (a.engels_csv or a.shadow_jsonl or a.freeze or a.score):
        p.error('supply a preflight input, freeze or score operation')


if __name__ == '__main__':
    main()
