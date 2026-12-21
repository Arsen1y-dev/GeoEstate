"""Conservative SPb development experiment only, using pre-13 Dec snapshots.

An identical feature matrix and training population is used for two CatBoost
models with RMSE versus a 0.4 log-price quantile loss. The latter is a fixed
research hypothesis (relative ruble losses can favour a lower conditional
quantile), not a claim about a new holdout or production model. No labels or
private listing records are written to results; only aggregate summary and
quarantined experimental weights.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import re
import numpy as np
import pandas as pd
from catboost import CatBoostRegressor

CUTOFF=pd.Timestamp('2026-12-13T00:00:00Z')
FEATURES=('area_total','area_living','area_kitchen','rooms','floor','floors_total','ceiling_height',
          'building_year','latitude','longitude','distance_to_center_km','metro_time_min','is_newbuilding',
          'is_studio','is_free_layout','is_apartments','is_penthouse','has_elevator','has_mortgage',
          'has_furniture','has_appliances','has_concierge','has_garbage_chute','building_type','renovation',
          'housing_class','bathroom_type','balcony_type','parking_type')
CATEGORICAL=('building_type','renovation','housing_class','bathroom_type','balcony_type','parking_type')
READ=set(FEATURES)|{'source','offer_id','city','parsed_at','last_checked_at','price','is_share','description','sale_method','address'}


def digest(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''): h.update(chunk)
    return h.hexdigest()


def normalize_address(value):
    return re.sub(r'[^а-яa-z0-9]+','',str(value or '').casefold().replace('ё','е'))


def property_fps(row):
    # Conservative equivalence: nearby exact-coordinate/rounded area/rooms and
    # normalized house address with same area and room count. Ignore floor so
    # a floor typo cannot leak a cross-post across train and development.
    a=round(float(row.area_total),1); rooms=int(row.rooms)
    return (f'g:{float(row.latitude):.4f}:{float(row.longitude):.4f}:{a}:{rooms}',
            f'a:{normalize_address(row.address)}:{a}:{rooms}')


def read(path, city_geo, schema):
    d=pd.read_csv(path, usecols=lambda c:c in READ, dtype={'offer_id':str},low_memory=False)
    n=len(d)
    parsed=pd.to_datetime(d.parsed_at,utc=True,format='mixed',errors='coerce')
    checked=pd.to_datetime(d.last_checked_at,utc=True,format='mixed',errors='coerce')
    # Snapshot labels might have been modified by a later recheck. Exclude all
    # rows whose latest observation post-dates the known development cutoff.
    observed=parsed.where(checked.isna()|parsed.ge(checked),checked)
    d=d.loc[parsed.notna()&parsed.lt(CUTOFF)&observed.lt(CUTOFF)&d.city.eq('spb')].copy()
    d['_parsed']=parsed.loc[d.index]; d['_observed']=observed.loc[d.index]
    for col in ['price','area_total','rooms','latitude','longitude']:
        d[col]=pd.to_numeric(d[col],errors='coerce')
    d=d.dropna(subset=['price','area_total','rooms','latitude','longitude'])
    d=d.loc[d.area_total.between(14,350)&d.price.between(1e6,2e8)&(d.price/d.area_total).between(45e3,1.5e6)&d.rooms.between(0,20)]
    d=d.loc[~d.is_share.astype(str).str.lower().isin({'true','1','1.0'})]
    # Inputs are read only for these eligibility rules; no descriptions or
    # addresses appear in trained model feature matrices or output report.
    d=d.loc[~d.description.map(schema.describes_fractional_sale)&~d.description.map(schema.describes_room_sale)]
    d=d.loc[~d.sale_method.astype(str).str.lower().str.contains(r'торг[иов]|аукцион',regex=True)]
    d=d.loc[[bool(city_geo.locate(x,y)) for x,y in zip(d.longitude,d.latitude)]]
    d=d.sort_values('_parsed').drop_duplicates(['source','offer_id'],keep='first').copy()
    d['_fp']=[property_fps(r) for r in d.itertuples()]
    return d,n


def matrix(df):
    x=df.reindex(columns=FEATURES).copy()
    cats=[]
    for i,c in enumerate(FEATURES):
        if c in CATEGORICAL:
            x[c]=x[c].fillna('unknown').astype(str)
            cats.append(i)
        else:
            x[c]=pd.to_numeric(x[c],errors='coerce').replace([np.inf,-np.inf],np.nan)
    return x,cats


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--repo',type=Path,required=True)
    p.add_argument('--historical',type=Path,required=True)
    p.add_argument('--development',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True)
    a=p.parse_args();a.out.mkdir(mode=0o700,parents=True,exist_ok=False)
    sys.path.insert(0,str(a.repo))
    from parser import schema
    from ml_service.api.market_districts import boundaries
    geo=boundaries('spb')
    train,train_raw=read(a.historical,geo,schema)
    dev,dev_raw=read(a.development,geo,schema)
    # Development file must be a later in-time cohort; training observations
    # must all predate the first development capture, not only parsed times.
    train=train.loc[train._observed.lt(dev._parsed.min())].copy()
    train_before=len(train)
    eval_ids=set(zip(dev.source,dev.offer_id)); eval_fps={f for fs in dev._fp for f in fs}
    train=train.loc[[(src,oid) not in eval_ids and not any(f in eval_fps for f in fs) for src,oid,fs in zip(train.source,train.offer_id,train._fp)]].copy()
    if len(train)<1000 or len(dev)<500: raise ValueError(f'insufficient historical development data {len(train)}, {len(dev)}')
    x,cats=matrix(train); y,cats2=matrix(dev); assert cats==cats2
    labels=train.price.to_numpy(float); area=train.area_total.to_numpy(float); dev_area=dev.area_total.to_numpy(float)
    params={'iterations':450,'depth':7,'learning_rate':.075,'random_seed':20261221,
            'thread_count':2,'allow_writing_files':False,'verbose':False}
    models={}; inputs={'raw_train':train_raw,'raw_development':dev_raw,'train_after_time_filter':train_before,
            'train_after_property_purge':len(train),'development_eligible':len(dev),'latest_train_observation':train._observed.max().isoformat(),
            'first_development_capture':dev._parsed.min().isoformat(),'latest_development_observation':dev._observed.max().isoformat()}
    for label,loss in [('baseline','RMSE'),('challenger','Quantile:alpha=0.4')]:
        m=CatBoostRegressor(loss_function=loss,**params)
        m.fit(x,np.log(labels/area),cat_features=cats)
        pred=np.exp(m.predict(y))*dev_area
        assert np.isfinite(pred).all() and (pred>0).all()
        truth=dev.price.to_numpy(float); fn=a.out/f'{label}.cbm';m.save_model(str(fn))
        models[label]={'MAPE':float(np.mean(np.abs(pred-truth)/truth)*100),'MAE':float(np.mean(np.abs(pred-truth))),
                       'n':len(pred),'SHA256':digest(fn),'loss':loss}
    out={'status':'development_only','independent_holdout':False,'production_baseline_comparison':False,
        'forecast_release_qualified':False,'inputs':inputs,'models':models,'feature_names':list(FEATURES),
        'source_sha256':{'historical':digest(a.historical),'development':digest(a.development),'feature_code':digest(__file__),
                         'boundary':digest(a.repo/'ml_service/api/district_boundaries/spb.geojson')}}
    (a.out/'report.json').write_text(json.dumps(out,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(out,ensure_ascii=False),flush=True)

if __name__=='__main__':main()
