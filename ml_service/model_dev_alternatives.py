"""Three fixed research alternatives on same pre-Dec13 SPb development split.

Uses the identical eligible IDs, features and observation cutoff as the prior
baseline/quantile experiment. Existing frozen protected holdout not read.
All artifacts local-only; no production promotion.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import sys
import numpy as np
import pandas as pd
from catboost import CatBoostRegressor
from lightgbm import LGBMRegressor
from scipy.spatial import cKDTree
from model_dev_candidate import read, matrix, digest, FEATURES, CATEGORICAL


def local_analog(train,dev,baseline):
    """Apply historical price evidence to every baseline forecast, when supported."""
    # Flat local-coordinate approximation only for ranking within 200m.
    # No observation from development enters the reference pool.
    cos=np.cos(np.deg2rad(59.94)); kx=111200*cos; ky=111200
    train_xy=np.column_stack([train.longitude.to_numpy(float)*kx,train.latitude.to_numpy(float)*ky])
    dev_xy=np.column_stack([dev.longitude.to_numpy(float)*kx,dev.latitude.to_numpy(float)*ky])
    tree=cKDTree(train_xy)
    ta=train.area_total.to_numpy(float); tr=train.rooms.to_numpy(float); tp=train.price.to_numpy(float)
    da=dev.area_total.to_numpy(float); dr=dev.rooms.to_numpy(float)
    output=baseline.copy(); supported=0
    for i, ids in enumerate(tree.query_ball_point(dev_xy,r=200.0)):
        if not ids: continue
        ids=np.asarray(ids,dtype=int)
        distances=np.linalg.norm(train_xy[ids]-dev_xy[i],axis=1)
        area_distance=np.abs(np.log(ta[ids]/da[i])); room_distance=np.abs(tr[ids]-dr[i])
        select=(area_distance<=.25)&(room_distance<=1)&~((np.round(ta[ids],1)==round(da[i],1))&(tr[ids]==dr[i]))
        ids=ids[select]; distances=distances[select]; area_distance=area_distance[select]; room_distance=room_distance[select]
        if len(ids)<3:continue
        # First use nearest building; allow a broader 200m radius only when
        # there are insufficient same-location analogs. Area and room ranks
        # are fixed, not selected against any new cohort labels.
        close=distances<=30.0
        if int(close.sum())>=3:
            ids=ids[close]; distances=distances[close]; area_distance=area_distance[close]; room_distance=room_distance[close]
        rank=distances/200+.8*area_distance+.12*room_distance
        order=np.argsort(rank,kind='stable')[:5]; ids=ids[order]
        analog=np.median(tp[ids]*(da[i]/ta[ids])**.75)
        gap=np.clip(np.log(analog/baseline[i]),-.35,.35)
        output[i]=baseline[i]*np.exp(.30*gap); supported+=1
    return output,supported


def prepare(historical,development,repo):
    sys.path.insert(0,str(repo))
    from parser import schema
    from ml_service.api.market_districts import boundaries
    geo=boundaries('spb')
    train,train_raw=read(historical,geo,schema)
    dev,dev_raw=read(development,geo,schema)
    train=train.loc[train._observed.lt(dev._parsed.min())].copy()
    eval_ids=set(zip(dev.source,dev.offer_id)); eval_fps={f for fs in dev._fp for f in fs}
    train=train.loc[[(src,oid) not in eval_ids and not any(f in eval_fps for f in fs) for src,oid,fs in zip(train.source,train.offer_id,train._fp)]].copy()
    return train,dev


def metrics(pred,y):
    if len(pred)!=len(y) or not np.isfinite(pred).all() or not (pred>0).all():
        raise ValueError('incomplete/nonpositive predictions')
    return {'MAPE':float(np.mean(np.abs(pred-y)/y)*100),'MAE':float(np.mean(np.abs(pred-y))),'n':len(pred)}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--repo',type=Path,required=True);p.add_argument('--historical',type=Path,required=True)
    p.add_argument('--development',type=Path,required=True);p.add_argument('--previous',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True);a=p.parse_args()
    a.out.mkdir(mode=0o700,parents=True,exist_ok=False)
    previous=json.loads((a.previous/'report.json').read_text())
    assert digest(a.historical)==previous['source_sha256']['historical']
    assert digest(a.development)==previous['source_sha256']['development']
    assert digest(a.repo/'ml_service/api/district_boundaries/spb.geojson')==previous['source_sha256']['boundary']
    assert digest(a.previous/'baseline.cbm')==previous['models']['baseline']['SHA256']
    train,dev=prepare(a.historical,a.development,a.repo)
    assert (len(train),len(dev))==(previous['inputs']['train_after_property_purge'],previous['inputs']['development_eligible'])
    x,cats=matrix(train); y,cats2=matrix(dev);assert cats==cats2
    target=train.price.to_numpy(float); area=train.area_total.to_numpy(float); truth=dev.price.to_numpy(float); da=dev.area_total.to_numpy(float)
    baseline_model=CatBoostRegressor();baseline_model.load_model(str(a.previous/'baseline.cbm'))
    base=np.exp(baseline_model.predict(y))*da
    report={'baseline':metrics(base,truth)}
    assert abs(report['baseline']['MAPE']-previous['models']['baseline']['MAPE'])<1e-8
    # Model 1: direct normalized price/m2 weighted absolute loss. Weight 1/y is
    # derived from TRAINING labels only and optimizes relative absolute loss.
    ppm=target/area/100000
    weighted=CatBoostRegressor(loss_function='MAE',iterations=550,depth=7,learning_rate=.075,
        random_seed=20261221,thread_count=2,allow_writing_files=False,verbose=False)
    weighted.fit(x,ppm,cat_features=cats,sample_weight=1/ppm)
    direct=weighted.predict(y)*100000*da
    direct=np.where(np.isfinite(direct)&(direct>0),direct,base)
    f=a.out/'weighted-direct.cbm'; weighted.save_model(str(f))
    report['weighted_direct_mae']={**metrics(direct,truth),'sha256':digest(f)}
    print('weighted direct',report['weighted_direct_mae'],flush=True)
    # Model 2: LightGBM robust absolute loss on log-price per square metre.
    # Category vocabulary fitted on historical training only. Unknown dev
    # categories become NaN rather than being fed a test-derived category map.
    lx=x.copy();ly=y.copy()
    for c in CATEGORICAL:
        levels=sorted(set(lx[c]))
        dtype=pd.CategoricalDtype(categories=levels)
        lx[c]=lx[c].astype(dtype);ly[c]=ly[c].astype(dtype)
    g=LGBMRegressor(objective='regression_l1',n_estimators=550,max_depth=7,num_leaves=45,
                    min_child_samples=30,learning_rate=.05,random_state=20261221,n_jobs=2,verbosity=-1)
    g.fit(lx,np.log(target/area),categorical_feature=list(CATEGORICAL))
    lp=np.exp(g.predict(ly))*da
    f=a.out/'lightgbm-l1.txt';g.booster_.save_model(str(f))
    report['lightgbm_log_l1']={**metrics(lp,truth),'sha256':digest(f)}
    print('lightgbm l1',report['lightgbm_log_l1'],flush=True)
    # Model 3: baseline + capped robust historical-local comparable adjustment.
    local,support=local_analog(train,dev,base)
    report['baseline_local_analog']={**metrics(local,truth),'supported':support,'scope':'200m, min 3, max 5, 0.30 log blend; 30m preferred'}
    print('baseline local',report['baseline_local_analog'],flush=True)
    # Predetermined equal geometric blend of three different predictions. This
    # is also dev-only; no per-row model selection or target-derived routing.
    blend=np.exp((np.log(base)+np.log(lp)+np.log(direct))/3)
    report['equal_geometric_ensemble']={**metrics(blend,truth),'weights':[1/3]*3}
    output={'status':'development_only','independent_holdout':False,'production_model_comparison':False,
        'forecast_release_qualified':False,'feature_names':list(FEATURES),'inputs':previous['inputs'],
        'metrics':report,'dev_best':min(report,key=lambda k:report[k]['MAPE']),
        'source_sha256':{**previous['source_sha256'],'alternative_code':digest(__file__)}}
    (a.out/'report.json').write_text(json.dumps(output,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(output,ensure_ascii=False),flush=True)

if __name__=='__main__':main()
