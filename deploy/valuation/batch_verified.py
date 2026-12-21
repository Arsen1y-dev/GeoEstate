"""Build immutable *candidate* radar predictions from an observed shortlist.

Does not modify the serving CSV, queues, data or models. Each run records the
exact input, mode, old forecast, price observation timestamp and API versions.
A limited verification run is deliberately not a complete publishable snapshot.
"""
from __future__ import annotations
import argparse, collections, datetime as dt, hashlib, json, math, os, re, tempfile, time, urllib.error, urllib.request
from pathlib import Path
from typing import Callable

CITIES = ('saratov', 'spb', 'moscow')
FIELDS = frozenset('area_living area_kitchen ceiling_height building_year building_type renovation bathroom_type windows housing_class is_newbuilding is_apartments has_furniture has_appliances has_passenger_elevator has_freight_elevator parking_underground deal_direct'.split())
DEFAULTS = dict(renovation='other',building_type='other',bathroom_type='other',windows='both',has_furniture=False,has_appliances=False,has_passenger_elevator=False,has_freight_elevator=False,parking_underground=False,deal_direct=False,description='',nlp_tags=[])
VERSIONS = ('model_version','snapshot_version','preprocessing_version','calculation_id')
RESULT_FIELDS = ('predicted_price','predicted_price_per_m2','confidence_interval','comparable_count','input_mode')

def encoded(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()

def digest(data): return hashlib.sha256(encoded(data)).hexdigest()
def now(): return dt.datetime.now(dt.timezone.utc).isoformat()

def api(path, body=None):
    url = 'http://127.0.0.1:8000/api/v1/' + path
    request = urllib.request.Request(url, data=encoded(body) if body is not None else None, headers={'Content-Type':'application/json'})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)

def payload(row):
    city = row.get('city')
    if city not in CITIES: raise ValueError('unsupported_city')
    if row.get('observed_fields') is True:
        if row.get('observed_area') is None: raise ValueError('invalid_area_total')
        if row.get('floor_conflict'): raise ValueError('floor_above_total')
    data = {k: row.get(k) for k in ('city','rooms','area_total','latitude','longitude')}
    for key in ('rooms','area_total','latitude','longitude'):
        value = data[key]
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value):
            raise ValueError('invalid_'+key)
    if not (10 <= data['area_total'] <= 500 and 0 <= data['rooms'] <= 10 and int(data['rooms']) == data['rooms'] and -90 <= data['latitude'] <= 90 and -180 <= data['longitude'] <= 180):
        raise ValueError('numeric_range')
    optional = {k: row[k] for k in ('floor','floors_total') if row.get(k) is not None}
    for key,value in optional.items():
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or not 1<=value<=100 or int(value)!=value: raise ValueError('invalid_'+key)
    if optional.get('floor',0)>optional.get('floors_total',100): raise ValueError('floor_above_total')
    fields=row.get('valuation_fields') or {}
    if not isinstance(fields,dict) or fields.keys()-FIELDS: raise ValueError('unexpected_property')
    fields={k:v for k,v in fields.items() if v is not None}
    for k in ('area_living','area_kitchen','ceiling_height','building_year'):
        if k in fields and (isinstance(fields[k],bool) or not isinstance(fields[k],(int,float)) or not math.isfinite(fields[k])): raise ValueError('invalid_'+k)
    for key,lo,hi in [('area_living',5,400),('area_kitchen',2,150),('ceiling_height',2.2,6),('building_year',1850,2030)]:
        if key in fields and not lo<=fields[key]<=hi: raise ValueError('invalid_'+key)
    if fields.get('area_living',0)+fields.get('area_kitchen',0)>data['area_total']+0.1: raise ValueError('areas_conflict')
    data.update(optional);data.update(fields);data['is_studio']=row['rooms']==0
    # Match the calculator's emptyDraft/hasDetails rule; explicitly passing
    # neutral defaults with no details incorrectly selected the full model.
    has_details = bool(optional) or any(value != DEFAULTS.get(key) for key,value in fields.items())
    return {**DEFAULTS,**data} if has_details else {k:v for k,v in data.items() if k in ('city','rooms','area_total','latitude','longitude','is_studio')}

def validated_result(pred):
    if pred.get('status')!='success' or any(not isinstance(pred.get(k),str) or not re.fullmatch(r'[0-9a-f]{64}',pred[k]) for k in VERSIONS):
        raise ValueError('missing_calculation_provenance')
    if pred.get('input_mode') not in ('quick','detailed'): raise ValueError('unknown_input_mode')
    for key in ('predicted_price','predicted_price_per_m2'):
        value=pred.get(key)
        if not isinstance(value,(int,float)) or isinstance(value,bool) or not math.isfinite(value) or value<=0: raise ValueError('invalid_prediction')
    return {k:pred[k] for k in VERSIONS+RESULT_FIELDS}

def wait_resources():
    """Cooperative VPS guard; don't compete with the serving API during pressure."""
    for _ in range(30):
        mem=Path('/proc/meminfo').read_text()
        available=int(re.search(r'^MemAvailable:\s+(\d+)',mem,re.M)[1])
        cpu=float(re.search(r'^some avg10=([0-9.]+)',Path('/proc/pressure/cpu').read_text(),re.M)[1])
        io=float(re.search(r'^full avg10=([0-9.]+)',Path('/proc/pressure/io').read_text(),re.M)[1])
        if available>=2500*1024 and cpu<70 and io<8:return
        time.sleep(10)
    raise RuntimeError('VPS pressure did not recover within five minutes')

def run_city(city, api_call:Callable=api, limit=None, pause=.5, guard=None):
    if guard: guard()
    start=now(); response=api_call('offer-radar?city='+city+'&min_undervalued_pct=0')
    items=response['items']; keys=set(); eligible=[]; counts=collections.Counter(); skipped=[]
    if response.get('total_found')!=len(items): raise ValueError('incomplete_shortlist')
    for row in items:
        counts['source']+=1
        key=(row.get('source'),row.get('offer_id'))
        if row.get('city')!=city or key[0] not in ('yandex','cian','avito') or not re.fullmatch(r'\d{1,32}',str(key[1])) or key in keys: raise ValueError('invalid_or_duplicate_identity')
        keys.add(key)
        why=None
        if row.get('review_reason'): why='review_required'
        elif row.get('snapshot_status')!='observed': why='not_observed'
        elif row.get('is_closed'): why='closed'
        else:
            try: data=payload(row)
            except ValueError as exc: why=str(exc)
        if why:
            counts[why]+=1; skipped.append({'source':key[0],'offer_id':key[1],'reason':why});continue
        eligible.append((row,data))
    # Stable identity ordering rather than picking the most heavily discounted.
    eligible.sort(key=lambda pair:(pair[0]['source'],str(pair[0]['offer_id'])))
    chosen=eligible[:limit] if limit is not None else eligible
    records=[]; mode_versions={}; snapshot=None
    for row,data in chosen:
        if guard: guard()
        result=validated_result(api_call('predict',data))
        version=(result['preprocessing_version'], result['snapshot_version'])
        if snapshot is not None and snapshot!=version:raise ValueError('snapshot_changed')
        snapshot=version
        mode=result['input_mode']; old=mode_versions.setdefault(mode,result['model_version'])
        if old!=result['model_version']:raise ValueError('model_changed')
        # Independently replay the first request (and compare explanation) for every mode.
        if not any(r['input_mode']==mode for r in records):
            replay=validated_result(api_call('predict',dict(reversed(list(data.items())))))
            explanation=api_call('explain',data)
            for k in VERSIONS+('predicted_price',):
                if replay[k]!=result[k] or explanation.get(k)!=result[k]:raise ValueError('replay_disagreement:'+k)
        records.append(dict(source=row['source'],offer_id=row['offer_id'],city=city,observed_at=row.get('price_observed_at'),last_recheck_at=row.get('last_recheck_at'),original_estimate=row.get('predicted_price'),asking_price=row.get('actual_price'),features=data,feature_sha256=digest(data),calculated_at=now(),**result))
        if pause:time.sleep(pause)
    if not records: raise ValueError('empty_recalculation')
    counts['eligible']=len(eligible);counts['recalculated']=len(records);counts['not_selected']=len(eligible)-len(chosen)
    manifest={'schema':1,'city':city,'scope':'existing forecast-backed shortlist with saved nonnegative discount, not full market','candidate_only':True,'limited':limit is not None,'started_at':start,'finished_at':now(),'source_snapshot_sha256':digest(items),'records_sha256':digest(records),'counts':dict(counts),'mode_versions':mode_versions,'snapshot_versions':snapshot}
    return manifest,records,skipped

def save(root, manifest, records, skipped):
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    # Each new directory is immutable by convention; no path to the live CSV.
    name=manifest['city']+'-'+manifest['records_sha256']
    with tempfile.TemporaryDirectory(prefix='.staging-',dir=root) as staging:
        work=Path(staging)/name;work.mkdir(mode=0o700)
        for filename,content in [('manifest.json',manifest),('records.json',records),('excluded.json',skipped)]:
            path=work/filename
            with path.open('xb') as fd: fd.write(encoded(content));fd.flush();os.fsync(fd.fileno())
            path.chmod(0o600)
        dest=root/name
        if dest.exists():raise FileExistsError(dest)
        work.rename(dest)
    return dest

def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('output',type=Path);parser.add_argument('--city',choices=CITIES,action='append');parser.add_argument('--limit',type=int,default=2);parser.add_argument('--full',action='store_true');parser.add_argument('--pause',type=float,default=.5);parser.add_argument('--resource-guard',action='store_true');args=parser.parse_args()
    if args.limit<1 or args.pause<.25:parser.error('positive sample size and at least 0.25s pause required')
    for city in args.city or CITIES:
        manifest,records,skipped=run_city(city,limit=None if args.full else args.limit,pause=args.pause,guard=wait_resources if args.resource_guard else None)
        save(args.output,manifest,records,skipped);print(json.dumps({k:manifest[k] for k in ('city','limited','counts','mode_versions','records_sha256')},ensure_ascii=False),flush=True)
if __name__=='__main__':main()
