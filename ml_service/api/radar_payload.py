"""Canonical source normalization matching deploy/valuation/batch_verified.py schema 1."""
from __future__ import annotations
import hashlib, json, math
CITIES = ('saratov', 'spb', 'moscow')
FIELDS = frozenset('area_living area_kitchen ceiling_height building_year building_type renovation bathroom_type windows housing_class is_newbuilding is_apartments has_furniture has_appliances has_passenger_elevator has_freight_elevator parking_underground deal_direct'.split())
DEFAULTS = dict(renovation='other',building_type='other',bathroom_type='other',windows='both',has_furniture=False,has_appliances=False,has_passenger_elevator=False,has_freight_elevator=False,parking_underground=False,deal_direct=False,description='',nlp_tags=[])
VERSIONS = ('model_version','snapshot_version','preprocessing_version','calculation_id')
RESULT_FIELDS = ('predicted_price','predicted_price_per_m2','confidence_interval','comparable_count','input_mode')

def encoded(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()

def digest(data): return hashlib.sha256(encoded(data)).hexdigest()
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
