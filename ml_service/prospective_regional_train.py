"""Small bounded historical recipe for independent regional research, not serving.
Only explicit old CSV snapshots; no prospective files, network or production writes.
"""
from __future__ import annotations
import argparse, csv, gzip, hashlib, json, math, shutil, tempfile, zipfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
import numpy as np
import pandas as pd
from catboost import CatBoostRegressor
from lightgbm import LGBMRegressor
from prospective_cohort_extract import (
    FEATURES,CATEGORIES,OTHER_CITIES,city_scope,Geometry,feature_projection,property_fps,property_kind,locality_parts,
)
from prospective_regional_features import CATEGORICAL, run
from release_validation import freeze_manifest,sha256,instant,verify_frozen_artifacts

# Fixed after the prior 13 December development audit, before this prospective trial.
# Do not train on new captures, extend if insufficient, or tune on future labels.
TRAIN_END=datetime(2026,11,27,tzinfo=timezone.utc)
DEV_START=datetime(2026,12,2,tzinfo=timezone.utc)
DEV_END=datetime(2026,12,13,tzinfo=timezone.utc)
START=datetime(2026,12,23,tzinfo=timezone.utc)
WINDOW_END={'moscow':datetime(2027,3,23,tzinfo=timezone.utc),'saratov':datetime(2027,6,21,tzinfo=timezone.utc)}

def num(v):
    try:x=float(v)
    except (ValueError,TypeError):return None
    return x if math.isfinite(x) else None

def split_rows(path,city,geo,start,end,training_fps):
    counts=Counter();seen_ids=set();seen_fps=set();features=[];targets=[];metadata=[]
    opener=gzip.open if path.suffix=='.gz' else open
    with opener(path,'rt',encoding='utf-8-sig',newline='') as inp:
        for row in csv.DictReader(inp):
            counts['rows']+=1
            date=instant(row.get('parsed_at'));checked=instant(row.get('last_checked_at'));first=instant(row.get('first_seen_at'))
            if not date or (start is not None and date<start) or not date<end or not checked or not checked<end or not first or first>date:
                counts['time_not_strict']+=1;continue
            if row.get('city')!=city or row.get('source') not in {'yandex','cian','avito'} or not row.get('offer_id'):
                counts['identity_not_supported']+=1;continue
            key=row['source'],row['offer_id']
            if key in seen_ids:counts['listing_repeat']+=1;continue
            if row.get('is_closed','').lower() not in ('0','0.0','false'):
                counts['closed_or_unknown']+=1;continue
            r={**row,'is_share':False if row.get('is_share','').lower() in ('0','0.0','false') else None,'room_type':row.get('room_type') or None}
            if property_kind(r):
                counts['non_whole_or_ambiguous']+=1;continue
            _,_,local,foreign=city_scope(city);parts=locality_parts(row.get('address'))
            lat,lon,area,rooms,price=[num(row.get(k)) for k in ('latitude','longitude','area_total','rooms','price')]
            if lat is None or lon is None or not geo.locate(lon,lat) or not parts&local or parts&(foreign|(OTHER_CITIES-local)):
                counts['geo_or_locality']+=1;continue
            if area is None or area<=0 or rooms is None or rooms<0 or int(rooms)!=rooms or price is None or price<=0:
                counts['invalid_feature_or_observed_price']+=1;continue
            r={k:row.get(k) if k in CATEGORIES else num(row.get(k)) for k in FEATURES}
            x,h,_=feature_projection(r)
            fps=set(property_fps(x,row['address']))
            if fps&training_fps or fps&seen_fps:
                counts['duplicate_property']+=1
                seen_fps.update(fps)
                continue
            seen_fps.update(fps);seen_ids.add(key);features.append(x);targets.append(price)
            metadata.append({'city':city,'source':key[0],'offer_id':key[1],'feature_sha256':h,'eligible':True,**x})
    counts['accepted']=len(features)
    return pd.DataFrame(features).reindex(columns=FEATURES),np.array(targets),metadata,seen_fps,dict(counts)

def archive(path,city,recipe,files,source_hash):
    content={name:Path(p).read_bytes() for name,p in files.items()}
    manifest={'city':city,'recipe':recipe,'training_source_sha256':source_hash,
              'members_sha256':{k:hashlib.sha256(v).hexdigest() for k,v in content.items()}}
    with zipfile.ZipFile(path,'x',compression=zipfile.ZIP_DEFLATED) as z:
        for name,data in content.items():z.writestr(name,data)
        z.writestr('manifest.json',json.dumps(manifest,sort_keys=True))

def metrics(pred,actual):
    return {'mape_pct':float(np.mean(np.abs(pred-actual)/actual)*100),'mae_rub':float(np.mean(np.abs(pred-actual)))}

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--city',required=True,choices=sorted(WINDOW_END));p.add_argument('--historical',type=Path,required=True)
    p.add_argument('--development',type=Path,required=True);p.add_argument('--geometry',type=Path,required=True);p.add_argument('--out',type=Path,required=True)
    a=p.parse_args();city=a.city;out=a.out.expanduser()
    if out.resolve().is_relative_to(Path(__file__).resolve().parents[1]):raise ValueError('private output must be outside repository')
    if datetime.now(timezone.utc)>=START:raise ValueError('fixed prospective window already started; refuse retroactive freeze')
    source_sha=sha256(a.historical);dev_sha=sha256(a.development);geometry_sha=sha256(a.geometry)
    geo=Geometry(a.geometry,geometry_sha,city=city)
    x,y,_,training,tc=split_rows(a.historical,city,geo,None,TRAIN_END,set())
    dx,dy,meta,_,dc=split_rows(a.development,city,geo,DEV_START,DEV_END,training)
    if len(x)<500 or len(dx)<100:raise ValueError(f'insufficient historical/development data: {tc}, {dc}')
    print(f'{city} training {len(x)}, development {len(dx)}',flush=True)
    for k in FEATURES:
        if k not in CATEGORICAL:x[k]=pd.to_numeric(x[k],errors='coerce')
    logppm=np.log(y/x.area_total.to_numpy(float))
    # Thread limit: local-only bounded recipe; no hyperparameter search.
    base=CatBoostRegressor(iterations=200,depth=7,learning_rate=.08,loss_function='RMSE',random_seed=20261221,
                           cat_features=list(CATEGORICAL),thread_count=2,verbose=False,allow_writing_files=False)
    base.fit(x,logppm)
    lx=x.copy()
    for k in CATEGORICAL:lx[k]=lx[k].astype('category')
    lgb=LGBMRegressor(objective='regression_l1',n_estimators=260,learning_rate=.07,num_leaves=31,min_child_samples=20,
                      n_jobs=2,random_state=20261221,verbosity=-1)
    lgb.fit(lx,logppm)
    if sha256(a.historical)!=source_sha or sha256(a.development)!=dev_sha or sha256(a.geometry)!=geometry_sha:raise ValueError('historical input changed')
    out.mkdir(mode=0o700,parents=True,exist_ok=False)
    try:
        with tempfile.TemporaryDirectory() as d:
            d=Path(d);b=d/'baseline.cbm';l=d/'lightgbm-l1.txt'
            base.save_model(str(b));lgb.booster_.save_model(str(l))
            archive(out/'baseline.zip',city,'catboost_logppm_rmse',{'baseline.cbm':b},source_sha)
            archive(out/'challenger.zip',city,'equal_geometric_catboost_lightgbm_l1',{'baseline.cbm':b,'lightgbm-l1.txt':l},source_sha)
        shutil.copy2(Path(__file__).with_name('prospective_regional_features.py'),out/'features.py')
        shutil.copy2(a.geometry,out/(city+'.geojson'))
        (out/'training-fingerprints.txt').write_text('\n'.join(sorted(training))+'\n')
        preds=run(out/'baseline.zip',out/'challenger.zip',meta,city)
        bm=metrics(np.array([r['baseline_rub'] for r in preds]),dy);cm=metrics(np.array([r['challenger_rub'] for r in preds]),dy)
        # Report development only; no claim of target met, no prospective labels.
        report={'city':city,'purpose':'private_research_only','labels_opened':'historical_development_only',
                'train_cutoff_exclusive':TRAIN_END.isoformat(),'development_start':DEV_START.isoformat(),'development_end_exclusive':DEV_END.isoformat(),
                'training_source_sha256':source_sha,'development_source_sha256':dev_sha,'geometry_sha256':geometry_sha,
                'train_counts':tc,'development_counts':dc,'baseline_development':bm,'challenger_development':cm,'production_changed':False}
        (out/'DEVELOPMENT.json').write_text(json.dumps(report,indent=2)+'\n')
        if cm['mape_pct']>=bm['mape_pct'] or cm['mae_rub']>bm['mae_rub']:
            print(json.dumps({**report,'status':'candidate_rejected_on_development_not_frozen'}));return
        paths={'baseline':out/'baseline.zip','challenger':out/'challenger.zip','feature_code':out/'features.py','training_fingerprints':out/'training-fingerprints.txt'}
        m=freeze_manifest(out/'manifest.json',city=city,training_cutoff=TRAIN_END,start=START,end=WINDOW_END[city],artifacts=paths,scope_geometry_sha256=geometry_sha)
        verify_frozen_artifacts(m,paths)
        code=out/'code';code.mkdir(mode=0o700)
        for name in ('prospective_cohort_extract.py','prospective_cohort_finalize.py','release_validation.py','prospective_regional_train.py'):
            shutil.copy2(Path(__file__).with_name(name),code/name)
        hashes={str(p.relative_to(out)):sha256(p) for p in out.rglob('*') if p.is_file()}
        (out/'FREEZE.json').write_text(json.dumps({'status':'frozen_before_window','release_qualified':False,
                    'source_use_authorization_confirmed':False,'created_at':datetime.now(timezone.utc).isoformat(),'sha256':hashes},indent=2)+'\n')
        print(json.dumps({**report,'status':'frozen_before_window','manifest_sha256':sha256(out/'manifest.json')}))
    finally:
        for f in out.rglob('*'):
            if f.is_file():f.chmod(0o600)
if __name__=='__main__':main()
