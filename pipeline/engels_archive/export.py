"""Publish only de-identified price aggregates from a local verified Engels archive."""
import argparse
from datetime import date
import hashlib
import json
from pathlib import Path

from ml_service.api.market_analytics import MarketAnalytics

PERIODS = (7, 14, 30, 60, 90)
MIN_PRICE_GROUP = 10
SCOPE = 'historical_only'
LIVE_KEYS = ('latest_offer_count', 'appeared', 'withdrawn', 'paired_count', 'decreased_count',
             'decrease_pct', 'median_decrease_pct')


def compact(buckets):
    combined, pending = [], None
    for item in buckets:
        if pending is None:
            pending = {'from': item['from'], 'to': item['to'], 'count': item['count']}
        else:
            pending['to'] = item['to']
            pending['count'] += item['count']
        if pending['count'] >= MIN_PRICE_GROUP:
            combined.append(pending)
            pending = None
    if pending and combined:
        combined[-1]['to'] = pending['to']
        combined[-1]['count'] += pending['count']
    return combined


def samples(value, count):
    return int(round(value / 100) * 100) if count >= MIN_PRICE_GROUP and value is not None else None


def safe_period(candidate):
    assert candidate['observation_scope'] == SCOPE and candidate['availability_evaluated'] is False
    source, = candidate['cities']
    selected = candidate['selected']
    assert source['city'] == selected['city'] == 'engels' and not selected['zones']
    assert all(source[key] is None for key in LIVE_KEYS)
    stats = {key: source[key] for key in ('city', 'available', 'first_day', 'last_day',
                                          'observed_days', 'unique_offers', 'price_observations')}
    # Suppress small-sample medians; date counts alone contain no address or price.
    stats['median_ppm2'] = samples(source['median_ppm2'], source['unique_offers'])
    stats.update(dict.fromkeys(LIVE_KEYS))
    stats['series'] = [{
        'day': item['day'], 'covered': item['covered'], 'count': item['count'],
        'median_ppm2': samples(item['median_ppm2'], item['count']), 'appeared': None, 'withdrawn': None,
    } for item in source['series']]
    buckets = compact(selected['distribution'])
    assert sum(item['count'] for item in buckets) == selected['distribution_count']
    scope = {'observation_scope': SCOPE, 'availability_evaluated': False}
    return {**scope, **{key: candidate[key] for key in ('start', 'end', 'period')},
            'cities': [{**scope, **stats}],
            'selected': {**scope, 'city': 'engels', 'distribution_count': selected['distribution_count'],
                         'distribution': buckets, 'zones': []}}


def export(input_path, expected_sha):
    with input_path.open('rb') as stream:
        actual = hashlib.file_digest(stream, 'sha256').hexdigest()
    if actual != expected_sha:
        raise ValueError('Input archive must match the validated fingerprint')
    verified = MarketAnalytics('engels', input_path, ()).archive
    if verified.price_observations < MIN_PRICE_GROUP:
        raise ValueError('Not enough archive observations for a public aggregation')
    return {'schema_version': 1, 'city': 'engels', 'observation_scope': SCOPE,
            'availability_evaluated': False,
            'periods': {str(days): safe_period(verified.aggregate(days)) for days in PERIODS}}


def encode(value):
    return value.isoformat() if isinstance(value, date) else _unsupported(value)


def _unsupported(value):
    raise TypeError(type(value).__name__)


if __name__ == '__main__':
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument('verified_csv', type=Path)
    args.add_argument('expected_sha256')
    parsed = args.parse_args()
    print(json.dumps(export(parsed.verified_csv, parsed.expected_sha256),
                     default=encode, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False))
