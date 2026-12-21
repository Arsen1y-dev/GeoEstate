"""Local-only receipt verification, label-free cohort finalization and label plan.

The snapshot stdout from prospective_cohort_extract.py is private. This script
checks frozen artifacts, geometry, feature projection/hash, prior daily file
receipts, deterministic identities and source authorization before inclusion.
It never opens prices. User-authorized private research on already stored data
is distinct from source-use authorization for publication: record both. Label
extraction additionally requires qualified complete predictions and immutable
receipt at the end of the fixed window.
"""
from __future__ import annotations
import argparse
import importlib.util
import json
from collections import Counter
from datetime import datetime, timezone, timedelta
from pathlib import Path
from release_validation import (
    HASH, instant, listing_key, property_fingerprints, verify_frozen_artifacts,
    independent_window_preflight, validate_prediction_coverage, sha256,
)
from prospective_cohort_extract import FEATURES,FORBIDDEN,Geometry,city_scope,verify_batch_ref


def frozen_paths(folder):
    p=Path(folder)
    return {'baseline':p/'baseline.zip','challenger':p/'challenger.zip','feature_code':p/'features.py','training_fingerprints':p/'training-fingerprints.txt'}


def source_policy(path,manifest,now):
    if path is None:return set(),None
    policy=json.loads(Path(path).read_text()); since=instant(policy.get('valid_from')); until=instant(policy.get('valid_until')) if policy.get('valid_until') is not None else None
    reviewed=instant(policy.get('reviewed_at'))
    if (policy.get('status')!='authorized_existing_data_use' or policy.get('scope')!='geoestate_research_asking_price_evaluation' or
            not reviewed or reviewed>now or not since or since>instant(manifest['start']) or
            (policy.get('valid_until') is not None and not until) or (until and until<instant(manifest['end_exclusive'])) or not HASH.fullmatch(str(policy.get('authorization_reference_sha256') or ''))):
        raise ValueError('source authorization scope or evidence not confirmed for fixed cohort')
    sources=policy.get('sources')
    if not isinstance(sources,list) or not sources or not all(isinstance(s,str) and s in {'yandex'} for s in sources):
        raise ValueError('invalid reviewed source set')
    return set(sources),sha256(path)


def load_project(path):
    spec=importlib.util.spec_from_file_location('frozen_geoestate_feature_code',path)
    if spec is None or spec.loader is None:raise ValueError('frozen feature code unavailable')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module.project


def read_jsonl(path):
    with Path(path).open() as f:
        for line in f:
            if line.strip():yield json.loads(line)


def dump_jsonl(path,records):
    with Path(path).open('x') as f:
        for r in records:f.write(json.dumps(r,ensure_ascii=False,separators=(',',':'),allow_nan=False)+'\n')


def inspect_snapshot(snapshot,manifest,previous,project,training,approved_sources,now,*,block_fn=None,geometry=None):
    if block_fn is None:
        import h3
        block_fn=h3.latlng_to_cell
    city=manifest.get('city');_,resolution,_,_=city_scope(city)
    if manifest.get('h3_resolution')!=resolution:raise ValueError('city H3 scope mismatch')
    records=list(read_jsonl(snapshot))
    if not records or records[0].get('kind')!='header' or records[-1].get('kind')!='footer' or any(r.get('kind') in {'header','footer'} for r in records[1:-1]):raise ValueError('snapshot not complete')
    header,footer=records[0],records[-1];as_of=instant(header.get('as_of'))
    if (header.get('status')!='label_free_snapshot' or header.get('city')!=city or header.get('start')!=instant(manifest['start']).isoformat() or
            header.get('end_exclusive')!=instant(manifest['end_exclusive']).isoformat() or header.get('scope_geometry_sha256')!=manifest.get('scope_geometry_sha256') or header.get('h3_resolution')!=manifest.get('h3_resolution') or
            not as_of or not instant(manifest['start'])<=as_of<=now):raise ValueError('snapshot scope/time differs from frozen manifest')
    batches={};candidates=[]
    for r in records[1:-1]:
        if r.get('kind')=='batch_receipt':
            rel=verify_batch_ref(r.get('batch_path'),city);accepted=r.get('accepted_records')
            if not isinstance(rel,str) or rel in batches or not isinstance(accepted,int) or accepted<1 or not HASH.fullmatch(str(r.get('batch_sha256') or '')) or not HASH.fullmatch(str(r.get('journal_line_sha256') or '')):
                raise ValueError('invalid or duplicate batch receipt')
            batches[rel]=r
        elif r.get('kind')=='candidate':candidates.append(r)
        else:raise ValueError('unexpected redacted snapshot record kind')
    if previous:
        old_asof=instant(previous.get('as_of'))
        if not old_asof or old_asof>=as_of or previous.get('manifest_sha256')!=manifest['_sha256']:
            raise ValueError('prior daily receipt from another window or non-increasing cutoff')
        for rel,old in previous['batches'].items():
            if rel not in batches or batches[rel]!=old:raise ValueError('previously sealed batch receipt changed or disappeared')
    counts=Counter(footer.get('counts',{}))
    if counts['native_accepted_records']!=sum(r['accepted_records'] for r in batches.values()) or counts['candidate_records']!=len(candidates):raise ValueError('snapshot totals disagree with batch rows')
    seen_lines=set();seen_ids=set();seen_fps=set();cohort=[];features=[];custody=[]
    for r in sorted(candidates,key=lambda x:(x.get('captured_at',''),x.get('batch_path',''),x.get('line',0))):
        if FORBIDDEN&set(r) or not isinstance(r.get('features'),dict) or set(r['features'])!=set(FEATURES) or FORBIDDEN&set(r['features']):raise ValueError('nonfeature material in snapshot')
        rel=r.get('batch_path');k=listing_key(r);ts=instant(r.get('captured_at'));line=r.get('line')
        if (rel not in batches or (rel,line) in seen_lines or not isinstance(line,int) or line<1 or r.get('batch_sha256')!=batches[rel]['batch_sha256'] or not HASH.fullmatch(str(r.get('row_sha256') or '')) or not k or r.get('city')!=city or r.get('native_provenance') is not True or not ts or not instant(manifest['start'])<=ts<instant(manifest['end_exclusive']) or ts>as_of):raise ValueError('invalid native row custody')
        seen_lines.add((rel,line));fps=property_fingerprints(r)
        if k in seen_ids:
            counts['duplicate_listing_id']+=1
            continue
        seen_ids.add(k)
        _,feature_hash=project(r['features'])
        if feature_hash!=r.get('feature_sha256') or r.get('scope_geometry_sha256')!=manifest['scope_geometry_sha256']:raise ValueError('frozen projection or geometry mismatch')
        lat,lon=r['features']['latitude'],r['features']['longitude']
        if r['h3_block']!=block_fn(lat,lon,manifest['h3_resolution']):raise ValueError('H3 block differs from actual frozen features')
        if geometry is not None and (not r.get('district_id') or geometry.locate(lon,lat)!=r.get('district_id')):raise ValueError('independent district projection mismatch')
        reason=r.get('pre_exclusion')
        if reason not in (None,'non_whole_flat','unverified_provenance'):raise ValueError('invalid independent exclusion reason')
        source_use_confirmed=r['source'] in approved_sources
        if reason is None and not source_use_confirmed:counts['unconfirmed_source_authorization']+=1
        if reason is None and fps&training:reason='duplicate_property';counts['property_overlap_training']+=1
        if reason is None and fps&seen_fps:reason='duplicate_property';counts['duplicate_property_current_window']+=1
        # First accepted novel whole-flat proxy, deterministic order. Include
        # secondary proxy from repeat rows to prevent transitive duplicate leakage.
        if reason in (None,'duplicate_property'):seen_fps.update(fps)
        meta={k:r[k] for k in ('city','source','offer_id','captured_at','property_fingerprint','property_fingerprints','feature_sha256','scope_geometry_sha256','h3_block')}
        meta['eligible']=reason is None
        meta['research_only']=True
        meta['release_source_gate_passed']=source_use_confirmed
        if reason:meta['exclusion_reason']=reason;counts['cohort_excluded_'+reason]+=1
        cohort.append(meta)
        if reason is None:
            features.append({**meta,**r['features']})
            custody.append({**{k:r[k] for k in ('batch_path','batch_sha256','line','row_sha256')},**{k:meta[k] for k in ('city','source','offer_id','captured_at')}})
    counts['eligible_unique_properties']=len(features)
    counts['research_feature_eligible']=len(features)
    counts['release_source_authorized_eligible']=sum(r['release_source_gate_passed'] for r in features)
    counts['release_eligible']=0  # no publication authorized by this private benchmark
    counts['cohort_unique_ids']=len(cohort)
    receipt={'purpose':'private_research','release_qualified':False,'manifest_sha256':manifest['_sha256'],'snapshot_sha256':sha256(snapshot),'as_of':as_of.isoformat(),
             'batches':batches,'counts':dict(counts),'eligible_h3_blocks':len({r['h3_block'] for r in features}),
             'eligible_utc_days':len({instant(r['captured_at']).date() for r in features}),
             'labels_opened':False,'final_window_snapshot':as_of>=instant(manifest['end_exclusive'])+timedelta(days=1)}
    return cohort,features,custody,receipt


def finalize(frozen,snapshot,out,source_policy_path=None,previous_receipt=None,now=None):
    now=now or datetime.now(timezone.utc);frozen=Path(frozen);out=Path(out);artifacts=frozen_paths(frozen)
    manifest=json.loads((frozen/'manifest.json').read_text());manifest['_sha256']=sha256(frozen/'manifest.json')
    training=verify_frozen_artifacts(manifest,artifacts);approved,policy_sha=source_policy(source_policy_path,manifest,now)
    previous=json.loads(Path(previous_receipt).read_text()) if previous_receipt else None
    city=manifest.get('city');city_scope(city)
    geometry=Geometry(frozen/(city+'.geojson'),manifest['scope_geometry_sha256'],city=city)
    cohort,features,custody,receipt=inspect_snapshot(snapshot,manifest,previous,load_project(artifacts['feature_code']),training,approved,now,geometry=geometry)
    receipt['source_policy_sha256']=policy_sha
    if receipt['final_window_snapshot']:
        eligible,stats=independent_window_preflight(manifest,cohort,now=now)
        if len(eligible)!=len(features):raise ValueError('final prospective eligibility disagreement')
        receipt['final_preflight']=stats
    out.mkdir(mode=0o700,parents=True,exist_ok=False)
    dump_jsonl(out/'cohort.jsonl',cohort);dump_jsonl(out/'features.jsonl',features);dump_jsonl(out/'custody.jsonl',custody)
    receipt['outputs_sha256']={name:sha256(out/name) for name in ('cohort.jsonl','features.jsonl','custody.jsonl')}
    (out/'receipt.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2)+'\n')
    return {k:v for k,v in receipt.items() if k!='batches'}


def prepare_label_plan(frozen,final_dir,predictions,destination,now=None):
    now=now or datetime.now(timezone.utc);frozen=Path(frozen);final_dir=Path(final_dir);artifacts=frozen_paths(frozen)
    manifest=json.loads((frozen/'manifest.json').read_text());msha=sha256(frozen/'manifest.json')
    city=manifest.get('city');city_scope(city)
    training=verify_frozen_artifacts(manifest,artifacts)
    rp=final_dir/'receipt.json';receipt=json.loads(rp.read_text())
    if not receipt.get('final_window_snapshot') or receipt.get('manifest_sha256')!=msha or receipt.get('purpose')!='private_research':
        raise ValueError('final qualified private-research receipt required')
    for name in ('cohort.jsonl','features.jsonl','custody.jsonl'):
        if sha256(final_dir/name)!=receipt['outputs_sha256'][name]:raise ValueError('final output changed since receipt')
    eligible,stats=independent_window_preflight(manifest,read_jsonl(final_dir/'cohort.jsonl'),now=now)
    if not stats['qualified'] or any(property_fingerprints(r)&training for r in eligible.values()):raise ValueError('insufficient or contaminated prospective cohort; labels remain sealed')
    validate_prediction_coverage(manifest,eligible,read_jsonl(predictions))
    custody={}
    for r in read_jsonl(final_dir/'custody.jsonl'):
        k=listing_key(r)
        verify_batch_ref(r.get('batch_path'),city)
        if r.get('city')!=city or k not in eligible or k in custody or r['captured_at']!=eligible[k]['captured_at'] or r.get('batch_sha256')!=receipt['batches'][r['batch_path']]['batch_sha256']:
            raise ValueError('label custody disagrees with final qualified cohort')
        custody[k]=r
    if custody.keys()!=eligible.keys():raise ValueError('missing original capture references')
    plan={'city':city,'qualified':True,'purpose':'private_research','release_qualified':False,'source_authorization_confirmed':bool(receipt.get('source_policy_sha256')),'start':manifest['start'],'end_exclusive':manifest['end_exclusive'],
          'manifest_sha256':msha,'receipt_sha256':sha256(rp),'cohort_sha256':sha256(final_dir/'cohort.jsonl'),
          'predictions_sha256':sha256(predictions),'records':list(custody.values()),'preflight':stats}
    with Path(destination).open('x') as f:json.dump(plan,f,ensure_ascii=False,separators=(',',':'))
    return {**stats,'label_plan_sha256':sha256(destination),'labels_opened':False,'purpose':'private_research','release_qualified':False}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--mode',choices=('finalize','label-plan'),required=True);p.add_argument('--frozen',required=True,type=Path)
    p.add_argument('--out',required=True,type=Path);p.add_argument('--snapshot',type=Path);p.add_argument('--source-policy',type=Path);p.add_argument('--previous-receipt',type=Path);p.add_argument('--final-dir',type=Path);p.add_argument('--predictions',type=Path);a=p.parse_args()
    if a.mode=='finalize':
        if not a.snapshot:p.error('snapshot required')
        result=finalize(a.frozen,a.snapshot,a.out,a.source_policy,a.previous_receipt)
    else:
        if not a.final_dir or not a.predictions:p.error('final directory and predictions required')
        result=prepare_label_plan(a.frozen,a.final_dir,a.predictions,a.out)
    print(json.dumps(result,ensure_ascii=False))
if __name__=='__main__':main()
