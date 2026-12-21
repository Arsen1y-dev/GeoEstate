"""Freeze the already-trained development candidate and its feature-only runner."""
import argparse
import hashlib,json,zipfile,sys
from pathlib import Path
from datetime import datetime,timezone
from model_dev_alternatives import prepare
from model_dev_candidate import digest
from release_validation import freeze_manifest


def bundle(path,recipe,files):
    manifest={'recipe':recipe,'members_sha256':{name:digest(p) for name,p in files.items()}}
    with zipfile.ZipFile(path,'x',compression=zipfile.ZIP_DEFLATED) as z:
        for name,p in files.items(): z.write(p,name)
        z.writestr('manifest.json',json.dumps(manifest,sort_keys=True))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for key in ('repo','historical','development','previous','alternatives','out'): p.add_argument('--'+key,type=Path,required=True)
    p.add_argument('--start',required=True);p.add_argument('--end-exclusive',required=True);a=p.parse_args()
    a.out.mkdir(mode=0o700,parents=True,exist_ok=False)
    prev=json.loads((a.previous/'report.json').read_text());alt=json.loads((a.alternatives/'report.json').read_text())
    assert alt['dev_best']=='equal_geometric_ensemble'
    assert digest(a.historical)==alt['source_sha256']['historical'] and digest(a.development)==alt['source_sha256']['development']
    assert digest(a.repo/'ml_service/api/district_boundaries/spb.geojson')==alt['source_sha256']['boundary']
    train,dev=prepare(a.historical,a.development,a.repo)
    assert len(train)==21772 and len(dev)==3009
    # Retain hashes of both known proxy fingerprints. The prospective parser
    # must derive the same fingerprints without reading target prices.
    fingerprints={hashlib.sha256(f.encode()).hexdigest() for fs in train._fp for f in fs}
    (a.out/'training-fingerprints.txt').write_text('\n'.join(sorted(fingerprints))+'\n')
    baseline=a.previous/'baseline.cbm';wd=a.alternatives/'weighted-direct.cbm';lg=a.alternatives/'lightgbm-l1.txt'
    assert digest(baseline)==prev['models']['baseline']['SHA256']
    assert digest(wd)==alt['metrics']['weighted_direct_mae']['sha256']
    assert digest(lg)==alt['metrics']['lightgbm_log_l1']['sha256']
    bundle(a.out/'baseline.zip','baseline_rmse_logppm',{'baseline.cbm':baseline})
    bundle(a.out/'challenger.zip','equal_geometric_three_model_ensemble',{'baseline.cbm':baseline,'weighted-direct.cbm':wd,'lightgbm-l1.txt':lg})
    code=Path(__file__).with_name('model_candidate_inference.py');(a.out/'features.py').write_bytes(code.read_bytes())
    # The actual evaluation includes training fingerprints created by the
    # frozen candidate, baseline and feature code; no future records read.
    props={'baseline':a.out/'baseline.zip','challenger':a.out/'challenger.zip','feature_code':a.out/'features.py','training_fingerprints':a.out/'training-fingerprints.txt'}
    manifest=freeze_manifest(a.out/'manifest.json',city='spb',training_cutoff=train._observed.max().to_pydatetime(),
        start=datetime.fromisoformat(a.start),end=datetime.fromisoformat(a.end_exclusive),artifacts=props,scope_geometry_sha256=alt['source_sha256']['boundary'])
    print(json.dumps(manifest,ensure_ascii=False),flush=True)
if __name__=='__main__':main()
