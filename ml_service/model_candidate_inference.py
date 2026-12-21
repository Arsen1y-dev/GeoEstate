"""Frozen SPb development challenger inference, no asking-price input.

This is a research runner for a fixed prospectively captured cohort; no
production routing, external access, training or model publication.
"""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import tempfile
import zipfile
import numpy as np
import pandas as pd
from catboost import CatBoostRegressor
from lightgbm import Booster

FEATURES=('area_total','area_living','area_kitchen','rooms','floor','floors_total','ceiling_height',
          'building_year','latitude','longitude','distance_to_center_km','metro_time_min','is_newbuilding',
          'is_studio','is_free_layout','is_apartments','is_penthouse','has_elevator','has_mortgage',
          'has_furniture','has_appliances','has_concierge','has_garbage_chute','building_type','renovation',
          'housing_class','bathroom_type','balcony_type','parking_type')
CATEGORICAL=('building_type','renovation','housing_class','bathroom_type','balcony_type','parking_type')


def digest(data): return hashlib.sha256(data).hexdigest()


def project(row):
    if any(key in row for key in ('price','actual_price','price_old','price_per_m2','price_change_pct','description','seller_name','url')):
        raise ValueError('target/private material in feature-only input')
    x=pd.DataFrame([row]).reindex(columns=FEATURES).copy()
    for c in FEATURES:
        if c in CATEGORICAL: x[c]=x[c].fillna('unknown').astype(str)
        else: x[c]=pd.to_numeric(x[c],errors='coerce').replace([np.inf,-np.inf],np.nan)
    entry={}
    for c in FEATURES:
        v=x.iloc[0][c]
        entry[c]=None if pd.isna(v) else str(v) if c in CATEGORICAL else float(v)
    if not entry['area_total'] or entry['area_total']<=0:raise ValueError('positive area required')
    h=digest(json.dumps(entry,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode())
    return x,h


def unpack_verified(bundle, directory):
    with zipfile.ZipFile(bundle) as z:
        meta=json.loads(z.read('manifest.json'))
        expected=meta['members_sha256']
        if set(z.namelist())!={'manifest.json',*expected}:raise ValueError('unexpected bundle members')
        for name,sha in expected.items():
            if Path(name).name!=name:raise ValueError('unsafe member')
            data=z.read(name)
            if digest(data)!=sha:raise ValueError('bundle member hash mismatch')
            (directory/name).write_bytes(data)
    return meta


def run(baseline_bundle,challenger_bundle,rows):
    baseline_sha=digest(Path(baseline_bundle).read_bytes()); challenger_sha=digest(Path(challenger_bundle).read_bytes())
    with tempfile.TemporaryDirectory() as b,tempfile.TemporaryDirectory() as c:
        b,c=Path(b),Path(c)
        bm=unpack_verified(baseline_bundle,b);cm=unpack_verified(challenger_bundle,c)
        assert bm['recipe']=='baseline_rmse_logppm' and cm['recipe']=='equal_geometric_three_model_ensemble'
        if bm['members_sha256']['baseline.cbm']!=cm['members_sha256']['baseline.cbm']:
            raise ValueError('baseline component differs from frozen baseline')
        base=CatBoostRegressor();base.load_model(str(b/'baseline.cbm'))
        direct=CatBoostRegressor();direct.load_model(str(c/'weighted-direct.cbm'))
        lgb=Booster(model_file=str(c/'lightgbm-l1.txt'))
        metadata=[];features=[]
        for r in rows:
            if r.get('city')!='spb' or r.get('eligible') is not True:raise ValueError('only eligible SPb feature rows')
            x,h=project(r)
            if r.get('feature_sha256')!=h:raise ValueError('frozen feature hash mismatch')
            metadata.append(r);features.append(x)
        if not features:return []
        x=pd.concat(features,ignore_index=True);area=x.area_total.to_numpy(float)
        a=np.exp(base.predict(x))*area
        d=direct.predict(x)*100000*area;d=np.where(np.isfinite(d)&(d>0),d,a)
        lx=x.copy()
        # LightGBM preserved the categorical order in the original x columns,
        # which may differ from declaration order: pair against column order.
        for name,levels in zip((n for n in FEATURES if n in CATEGORICAL),lgb.pandas_categorical,strict=True):
            lx[name]=pd.Categorical(x[name],categories=levels)
        g=np.exp(lgb.predict(lx))*area
        y=np.exp((np.log(a)+np.log(g)+np.log(d))/3)
        if not (np.isfinite(a).all() and np.isfinite(y).all() and (a>0).all() and (y>0).all()):raise ValueError('invalid forecast')
        return [{'city':'spb','source':r['source'],'offer_id':r['offer_id'],'feature_sha256':r['feature_sha256'],
                 'baseline_sha256':baseline_sha,'challenger_sha256':challenger_sha,'baseline_rub':float(u),'challenger_rub':float(v)} for r,u,v in zip(metadata,a,y,strict=True)]


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--baseline',required=True,type=Path);p.add_argument('--challenger',required=True,type=Path)
    p.add_argument('--features',required=True,type=Path);p.add_argument('--predictions',required=True,type=Path);a=p.parse_args()
    with a.features.open() as f:
        rows=(json.loads(line) for line in f if line.strip());predictions=run(a.baseline,a.challenger,rows)
    with a.predictions.open('x') as out:
        for r in predictions:out.write(json.dumps(r,ensure_ascii=False)+'\n')
    print(f'{len(predictions)} forecasts; no labels opened')
if __name__=='__main__':main()
