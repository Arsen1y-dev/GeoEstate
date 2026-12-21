"""Private research forecast runner for frozen Moscow/Saratov bundles.
Never reads labels or contacts production. Copy this exact file into a freeze.
"""
from __future__ import annotations
import argparse, hashlib, json, tempfile, zipfile
from pathlib import Path
import numpy as np
import pandas as pd
from catboost import CatBoostRegressor
from lightgbm import Booster

CITIES={'moscow','saratov'}
FEATURES=('area_total','area_living','area_kitchen','rooms','floor','floors_total','ceiling_height',
          'building_year','latitude','longitude','distance_to_center_km','metro_time_min','is_newbuilding',
          'is_studio','is_free_layout','is_apartments','is_penthouse','has_elevator','has_mortgage',
          'has_furniture','has_appliances','has_concierge','has_garbage_chute','building_type','renovation',
          'housing_class','bathroom_type','balcony_type','parking_type')
CATEGORICAL=('building_type','renovation','housing_class','bathroom_type','balcony_type','parking_type')
FORBIDDEN={'price','actual_price','price_old','price_per_m2','price_change_pct','description','seller_name','url','address',
           'raw_parameters','unmapped_parameters','days_on_market','views_count'}

def digest(data):return hashlib.sha256(data).hexdigest()

def project(row):
    if FORBIDDEN&set(row):raise ValueError('target/private material in feature-only input')
    entry={}
    for k in FEATURES:
        v=row.get(k)
        if k in CATEGORICAL:
            if not isinstance(v,str):raise ValueError('categorical feature must be normalized')
            entry[k]=v
        else:
            if v is not None and (isinstance(v,bool) or not isinstance(v,(int,float)) or not np.isfinite(v)):
                raise ValueError('numeric feature must be normalized')
            entry[k]=None if v is None else float(v)
    if entry['area_total'] is None or entry['area_total']<=0:raise ValueError('positive area required')
    h=digest(json.dumps(entry,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode())
    return pd.DataFrame([entry]).reindex(columns=FEATURES),h

def unpack_verified(bundle,directory,city,recipe,members):
    with zipfile.ZipFile(bundle) as z:
        if len(set(z.namelist()))!=len(z.namelist()):raise ValueError('duplicate bundle member')
        meta=json.loads(z.read('manifest.json'))
        expected=meta['members_sha256']
        if (meta.get('city')!=city or meta.get('recipe')!=recipe or set(expected)!=set(members)
                or set(z.namelist())!={'manifest.json',*expected}):raise ValueError('unexpected model bundle scope')
        for name,sha in expected.items():
            if Path(name).name!=name:raise ValueError('unsafe member')
            data=z.read(name)
            if digest(data)!=sha:raise ValueError('bundle member hash mismatch')
            (directory/name).write_bytes(data)
        return meta

def run(baseline_bundle,challenger_bundle,rows,city):
    if city not in CITIES:raise ValueError('explicit supported city required')
    baseline_sha=digest(Path(baseline_bundle).read_bytes());challenger_sha=digest(Path(challenger_bundle).read_bytes())
    with tempfile.TemporaryDirectory() as b,tempfile.TemporaryDirectory() as c:
        b,c=Path(b),Path(c)
        bm=unpack_verified(baseline_bundle,b,city,'catboost_logppm_rmse',['baseline.cbm'])
        cm=unpack_verified(challenger_bundle,c,city,'equal_geometric_catboost_lightgbm_l1',['baseline.cbm','lightgbm-l1.txt'])
        if bm['members_sha256']['baseline.cbm']!=cm['members_sha256']['baseline.cbm'] or bm.get('training_source_sha256')!=cm.get('training_source_sha256'):
            raise ValueError('baseline component/training lineage mismatch')
        base=CatBoostRegressor();base.load_model(str(b/'baseline.cbm'))
        lgb=Booster(model_file=str(c/'lightgbm-l1.txt'))
        metadata=[];features=[];seen=set()
        for r in rows:
            key=(r.get('source'),r.get('offer_id'))
            if r.get('city')!=city or r.get('eligible') is not True or key in seen or not all(isinstance(v,str) and v for v in key):
                raise ValueError('only unique eligible same-city feature rows')
            x,h=project(r)
            if r.get('feature_sha256')!=h:raise ValueError('feature hash mismatch')
            seen.add(key);metadata.append(r);features.append(x)
        if not features:return []
        x=pd.concat(features,ignore_index=True);area=x.area_total.to_numpy(float)
        for k in FEATURES:
            if k not in CATEGORICAL:x[k]=pd.to_numeric(x[k],errors='coerce')
        a=np.exp(base.predict(x,thread_count=2))*area
        lx=x.copy()
        for name,levels in zip((n for n in FEATURES if n in CATEGORICAL),lgb.pandas_categorical,strict=True):
            lx[name]=pd.Categorical(x[name],categories=levels)
        g=np.exp(lgb.predict(lx,num_threads=2))*area
        y=np.exp((np.log(a)+np.log(g))/2)
        if not (np.isfinite(a).all() and np.isfinite(y).all() and (a>0).all() and (y>0).all()):raise ValueError('invalid forecast')
        return [dict(city=city,source=r['source'],offer_id=r['offer_id'],feature_sha256=r['feature_sha256'],
                     baseline_sha256=baseline_sha,challenger_sha256=challenger_sha,
                     baseline_rub=float(u),challenger_rub=float(v)) for r,u,v in zip(metadata,a,y,strict=True)]

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--city',required=True,choices=sorted(CITIES))
    p.add_argument('--baseline',required=True,type=Path);p.add_argument('--challenger',required=True,type=Path)
    p.add_argument('--features',required=True,type=Path);p.add_argument('--predictions',required=True,type=Path);a=p.parse_args()
    with a.features.open() as f:
        predictions=run(a.baseline,a.challenger,(json.loads(line) for line in f if line.strip()),a.city)
    with a.predictions.open('x') as out:
        for r in predictions:out.write(json.dumps(r,ensure_ascii=False,allow_nan=False)+'\n')
    print(f'{len(predictions)} forecasts; no labels opened')
if __name__=='__main__':main()
