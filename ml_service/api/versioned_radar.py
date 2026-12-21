"""Optional side-by-side candidate forecasts; never overwrite/rerank the serving shortlist.

A schema-1 batch contains a *forecast-backed shortlist*, not the whole market.
Full means no limit on eligible rows within that captured shortlist, not all listings.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
from collections import Counter
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Callable

from .radar_payload import CITIES, VERSIONS, digest, payload

SCOPE = 'existing forecast-backed shortlist with saved nonnegative discount, not full market'
HEX = re.compile(r'[0-9a-f]{64}')
OFFER = re.compile(r'\d{1,32}')
SOURCES = {'avito', 'cian', 'yandex'}
# Read-only bounded private inputs; do not discover files anywhere else.
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_ROWS = 50_000
PUBLIC_SCOPE = 'saved_forecast_shortlist'
ALLOWED_REASONS = {'review_required','not_observed','closed','unsupported_city','numeric_range','unexpected_property','floor_above_total','areas_conflict',
                   'invalid_rooms','invalid_area_total','invalid_latitude','invalid_longitude','invalid_floor','invalid_floors_total','invalid_area_living','invalid_area_kitchen','invalid_ceiling_height','invalid_building_year'}

class Rejected(ValueError):
    pass

def _require(condition, reason):
    if not condition:
        raise Rejected(reason)

def _hex(value):
    return isinstance(value, str) and HEX.fullmatch(value) is not None

def _identity(row):
    _require(isinstance(row, dict), 'invalid_row')
    source, offer_id = row.get('source'), row.get('offer_id')
    _require(source in SOURCES and isinstance(offer_id, str) and OFFER.fullmatch(offer_id), 'invalid_identity')
    return source, offer_id

def _number(value, lower=0, upper=1e12):
    return type(value) in (float,int) and math.isfinite(value) and lower < value <= upper

def _stamp(value):
    if not isinstance(value, str):
        raise Rejected('invalid_time')
    try:
        time = datetime.fromisoformat(value.replace('Z','+00:00'))
    except ValueError as exc:
        raise Rejected('invalid_time') from exc
    _require(time.tzinfo is not None, 'invalid_time')
    return time.astimezone(timezone.utc)

def _file_signature(path:Path):
    _require(not path.is_symlink() and path.is_file(), 'missing_file')
    stat=path.stat()
    _require(0 < stat.st_size <= MAX_FILE_BYTES, 'file_size')
    return (stat.st_ino, stat.st_size, stat.st_mtime_ns)

def _read(path:Path):
    sig=_file_signature(path)
    with path.open('rb') as fd:
        data=fd.read(MAX_FILE_BYTES+1)
    _require(len(data)==sig[1] and _file_signature(path)==sig,'file_changed')
    try:
        return json.loads(data), hashlib.sha256(data).hexdigest()
    except (ValueError, UnicodeError) as exc:
        raise Rejected('invalid_json') from exc

def _interval(value, price):
    return isinstance(value,dict) and set(value) <= {'lower_bound','upper_bound','confidence_level_pct','relative_margin_pct'} and (
        _number(value.get('lower_bound'),-1) and _number(value.get('upper_bound')) and
        value['lower_bound']<=price<=value['upper_bound'] and _number(value.get('confidence_level_pct'),0,100) and
        ('relative_margin_pct' not in value or value['relative_margin_pct'] is None or _number(value['relative_margin_pct'],-1,1000)))

def validate_snapshot(city, manifest, records, excludes, now=None):
    """Validate all records before admitting any. No live model or disk mutations."""
    now = now or datetime.now(timezone.utc)
    _require(isinstance(manifest,dict) and manifest.get('schema')==1 and manifest.get('city')==city and city in CITIES and manifest.get('limited') is False
             and manifest.get('candidate_only') is True and manifest.get('scope')==SCOPE, 'invalid_manifest')
    started=_stamp(manifest.get('started_at')); ended=_stamp(manifest.get('finished_at'))
    _require(started<=ended<=now,'invalid_time')
    _require(all(_hex(manifest.get(key)) for key in ('source_snapshot_sha256','records_sha256')), 'invalid_manifest_hash')
    _require(isinstance(records,list) and 0<len(records)<=MAX_ROWS and isinstance(excludes,list) and len(records)+len(excludes)<=MAX_ROWS,'invalid_size')
    _require(digest(records)==manifest['records_sha256'],'records_hash_mismatch')
    if 'excluded_sha256' in manifest:
        _require(_hex(manifest['excluded_sha256']) and digest(excludes)==manifest['excluded_sha256'],'excluded_hash_mismatch')
    counts=manifest.get('counts')
    _require(isinstance(counts,dict) and all(type(value) is int and value>=0 for value in counts.values()),'invalid_counts')
    _require(counts.get('eligible')==counts.get('recalculated')==len(records) and counts.get('not_selected')==0 and counts.get('source')==len(records)+len(excludes),'incomplete_batch')
    snapshots=manifest.get('snapshot_versions')
    models=manifest.get('mode_versions')
    _require(isinstance(snapshots,list) and len(snapshots)==2 and all(_hex(v) for v in snapshots) and isinstance(models,dict) and models and
             all(mode in ('quick','detailed') and _hex(value) for mode,value in models.items()),'invalid_versions')
    items={}
    modes=set()
    for row in records:
        key=_identity(row)
        _require(key not in items and row.get('city')==city,'duplicate_or_foreign')
        _require(all(_hex(row.get(k)) for k in (*VERSIONS,'feature_sha256')),'invalid_provenance')
        mode=row.get('input_mode')
        _require(mode in models and row['model_version']==models[mode] and [row['preprocessing_version'],row['snapshot_version']]==snapshots,'inconsistent_versions')
        modes.add(mode)
        features=row.get('features')
        _require(isinstance(features,dict) and features.get('city')==city and digest(features)==row['feature_sha256'],'feature_hash_mismatch')
        _require(_number(row.get('original_estimate')) and _number(row.get('asking_price')) and _number(row.get('predicted_price')) and _number(row.get('predicted_price_per_m2')) and
                 _interval(row.get('confidence_interval'),row['predicted_price']) and type(row.get('comparable_count')) is int and row['comparable_count']>=0,'invalid_prediction')
        _require(started<=_stamp(row.get('calculated_at'))<=ended,'invalid_time')
        for field in ('observed_at','last_recheck_at'):
            if row.get(field) is not None:
                _require(_stamp(row[field])<=ended,'invalid_observation')
        items[key]=row
    _require(modes==set(models),'missing_mode')
    excluded={}
    for row in excludes:
        key=_identity(row)
        reason=row.get('reason')
        _require(key not in items and key not in excluded and reason in ALLOWED_REASONS,'invalid_exclusion')
        excluded[key]=reason
    reason_counts=Counter(excluded.values())
    _require(all(counts.get(reason)==n for reason,n in reason_counts.items()) and
             all(key in {'eligible','recalculated','not_selected','source'} or reason_counts.get(key)==value for key,value in counts.items()),'inconsistent_exclusions')
    return items, excluded

@lru_cache(maxsize=6)
def _load_cached(directory:str, city:str, signatures:tuple):
    path=Path(directory)
    manifest,_=_read(path/'manifest.json')
    records,file_digest=_read(path/'records.json')
    excludes,_=_read(path/'excluded.json')
    _require(isinstance(manifest,dict) and file_digest==manifest.get('records_sha256'),'records_file_digest_mismatch')
    _require(path.name==city+'-'+file_digest,'directory_digest_mismatch')
    items,excluded=validate_snapshot(city,manifest,records,excludes)
    _require(tuple(_file_signature(path/name) for name in ('manifest.json','records.json','excluded.json'))==signatures,'file_changed')
    return manifest,items,excluded

def load_city(root:Path, city:str):
    _require(root.is_absolute() and root.is_dir(), 'batch_unavailable')
    dirs=[p for p in root.glob(city+'-*') if p.is_dir() and not p.is_symlink() and HEX.fullmatch(p.name.removeprefix(city+'-'))]
    _require(bool(dirs), 'batch_unavailable')
    _require(len(dirs)<=100,'too_many_batches')
    path=max(dirs,key=lambda p:(p.stat().st_mtime_ns,p.name))
    signatures=tuple(_file_signature(path/name) for name in ('manifest.json','records.json','excluded.json'))
    return _load_cached(str(path),city,signatures)

def loaded_versions(city):
    """Actual loaded engine's provenance, not hashes from disk that may differ."""
    from .main import inference_engine
    engine = inference_engine
    if not engine:
        return {}
    return {'preprocessing_version':engine.preprocessing_version,'snapshot_version':engine.snapshot_versions.get(city),
            'models':{mode:engine.model_versions.get((city,mode=='quick')) for mode in ('quick','detailed')}}

def _eligible(row):
    if row.get('review_reason') or row.get('snapshot_status')!='observed' or row.get('is_closed'):
        return None
    try: return payload(row)
    except (ValueError,TypeError,KeyError): return None

def project(city, source_rows, shown_rows, root=None, versions:Callable|None=None):
    """Project immutable annotations onto copies, never mutate source/cache/history.
    Current shortlist hash is diagnostic: on a changed shortlist, only individually
    matching records may be displayed; an unmatched row always falls back.
    """
    root=root or os.environ.get('GEOESTATE_RADAR_BATCH_ROOT')
    meta={'scope':PUBLIC_SCOPE,'basis':'legacy_saved_forecast','market_complete':False,'state':'unavailable','source_snapshot_matches':False}
    if not root:
        return shown_rows,meta
    try:
        manifest,records,excluded=load_city(Path(root),city)
        active=(versions or loaded_versions)(city)
        if not active or not isinstance(active.get('models'),dict):
            raise Rejected('engine_unavailable')
    except (OSError,ValueError,TypeError,KeyError,AttributeError,ImportError):
        return shown_rows,meta
    matches_source=digest(source_rows)==manifest['source_snapshot_sha256']
    def annotate(row):
        key=(row.get('source'),row.get('offer_id'))
        features=_eligible(row)
        if features is None:
            return dict(row,versioned_forecast={'state':'ineligible'})
        record=records.get(key)
        if record is None:
            return dict(row,versioned_forecast={'state':'missing'})
        if active.get('preprocessing_version')!=record['preprocessing_version'] or active.get('snapshot_version')!=record['snapshot_version'] or active['models'].get(record['input_mode'])!=record['model_version']:
            return dict(row,versioned_forecast={'state':'stale'})
        # The seller timeline must match as well: no apparent discount computed
        # from a previous asking price or observation.
        if digest(features)!=record['feature_sha256'] or row.get('predicted_price')!=record['original_estimate'] or row.get('actual_price')!=record['asking_price'] or row.get('price_observed_at')!=record['observed_at'] or row.get('last_recheck_at')!=record['last_recheck_at']:
            return dict(row,versioned_forecast={'state':'stale'})
        forecast=record['predicted_price']; asking=record['asking_price']
        annotation={k:record[k] for k in (*VERSIONS,'predicted_price','predicted_price_per_m2','confidence_interval','comparable_count','input_mode','calculated_at','feature_sha256')}
        return dict(row,versioned_forecast={'state':'matched','undervalued_pct':round(100*(forecast-asking)/forecast,4),**annotation})
    # Compute coverage over the full existing shortlist, not the user's filtered subset.
    overlays={ (r['source'],r['offer_id']):r['versioned_forecast'] for r in map(annotate,source_rows)}
    coverage=Counter(value['state'] for value in overlays.values())
    projected=[dict(row,versioned_forecast=overlays.get((row.get('source'),row.get('offer_id')),{'state':'missing'})) for row in shown_rows]
    meta.update(state='available' if coverage.get('matched') else 'stale',source_snapshot_matches=matches_source,
                captured_at=manifest['finished_at'],batch_source_count=manifest['counts']['source'],batch_recalculated=manifest['counts']['recalculated'],
                shortlist_count=len(source_rows),matched_count=coverage.get('matched',0),stale_count=coverage.get('stale',0),
                missing_count=coverage.get('missing',0),ineligible_count=coverage.get('ineligible',0))
    return projected,meta


def serving_estimate(row):
    """Expose the one applicable price/discount, preserving the historical quote."""
    old = {'predicted_price': row['predicted_price'], 'undervalued_pct': row['undervalued_pct']}
    versioned = row.get('versioned_forecast') or {}
    if versioned.get('state') != 'matched':
        return dict(row, forecast_basis='historical_unverified', legacy_saved_estimate=old)
    return dict(row, forecast_basis='versioned', legacy_saved_estimate=old,
                predicted_price=versioned['predicted_price'], undervalued_pct=versioned['undervalued_pct'])
