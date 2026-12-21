import hashlib
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
import json
from ml_service.release_validation import (
    engels_training_preflight, engels_native_preflight, reviewed_house_manifest,
    shadow_summary, independent_window_preflight, evaluate_predictions,
    freeze_manifest, verify_frozen_artifacts, evaluate_from_files,
)

UTC=timezone.utc
T=datetime(2026,12,21,tzinfo=UTC)
H='a'*64
B='b'*64

def prop(i): return hashlib.sha256(str(i).encode()).hexdigest()

def house():
    return {'city':'engels','source':'approved','offer_id':'7','locality_evidence':'gar_settlement',
            'gar_house_id':'123','latitude':51.5,'longitude':46.1,'parsed_at':(T-timedelta(hours=2)).isoformat()}

def state(**changes):
    return {**{'city':'engels','source':'approved','offer_id':'7','last_checked_at':(T-timedelta(hours=1)).isoformat(),
               'is_closed':False},**changes}

def manifest():
    return {'city':'spb','start':'2026-12-17T00:00:00+00:00','end_exclusive':'2026-12-20T00:00:00+00:00',
            'frozen_at':'2026-12-16T00:00:00+00:00','training_cutoff':'2026-12-15T00:00:00+00:00',
            'artifacts_sha256':dict.fromkeys(('baseline','challenger','feature_code','training_fingerprints'),H)}

def cohort(n):
    return [{'city':'spb','source':'a','offer_id':str(i),'eligible':True,'property_fingerprint':prop(i),
             'feature_sha256':prop(i+10000),'captured_at':f'2026-12-{17+i%3:02d}T12:00:00+00:00',
             'h3_block':format((1<<59)|(7<<52)|(i%100),'015x')} for i in range(n)]

def forecasts(rows):
    return [{**r,'baseline_rub':100,'challenger_rub':91,'baseline_sha256':H,'challenger_sha256':H} for r in rows]

class ReadinessTest(unittest.TestCase):
    def test_historical_and_batch_metadata_alone_fail(self):
        rows=[{**house(),'observation_scope':'historical_only'},{**house(),'offer_id':'8','gar_house_id':'','locality_evidence':None}]
        got=engels_training_preflight(rows,{},min_rows=1,min_houses=1)
        self.assertEqual(got['spatial_eligible'],0)
        self.assertFalse(got['forecast_ready'])
        self.assertFalse(got['train_preflight_passed'])
        self.assertEqual(got['excluded_by_reason'],{'no_independent_house_coordinates':1,'unverified_locality':1})

    def test_coordinate_independent_and_conflict(self):
        good=engels_training_preflight([house()],{'123':(51.5,46.1)},min_rows=1,min_houses=1)
        self.assertTrue(good['train_preflight_passed']); self.assertFalse(good['forecast_ready'])
        bad=engels_training_preflight([house()],{'123':(51.6,46.1)},min_rows=1,min_houses=1)
        self.assertEqual(bad['excluded_by_reason'],{'coordinate_conflict':1})

    def test_duplicate_excluded(self):
        d=engels_training_preflight([house(),house()],{'123':(51.5,46.1)},min_rows=1,min_houses=1)
        self.assertEqual(d['spatial_eligible'],0)
        self.assertEqual(d['excluded_by_reason']['duplicate_or_missing_id'],2)

    def test_proof_manifest_cannot_use_another_city_or_duplicate(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'houses.json'; row={'gar_house_id':'123','latitude':51.5,'longitude':46.1,'coordinate_source':'verified map','inside_city':True}
            data={'city':'engels','registry_sha256':H,'boundary_sha256':B,'verified_at':T.isoformat(),'houses':[row]}
            p.write_text(json.dumps(data));self.assertEqual(reviewed_house_manifest(p,H,B),{'123':(51.5,46.1)})
            with self.assertRaises(ValueError): reviewed_house_manifest(p,B,B)
            data['houses'].append(row);p.write_text(json.dumps(data))
            with self.assertRaises(ValueError): reviewed_house_manifest(p,H,B)

    def test_native_active_same_id_and_order(self):
        h={'123':(51.5,46.1)}
        for s in [state(offer_id='8'),state(last_checked_at=(T-timedelta(hours=3)).isoformat()),state(city='saratov'),state(is_closed=True),state(observation_scope='historical_only'),state(error='timeout'),state(last_checked_at=(T+timedelta(days=1)).isoformat())]:
            self.assertEqual(0,engels_native_preflight([house()],[s],set(),h,{'approved'},T)['live_spatial_eligible'])
        got=engels_native_preflight([house()],[state()],set(),h,{'approved'},T)
        self.assertEqual(got['live_spatial_eligible'],1)
        self.assertFalse(got['continuous_intake_proven'])

    def test_native_permission_and_city_separation(self):
        h={'123':(51.5,46.1)}
        self.assertEqual(0,engels_native_preflight([house()],[state()],set(),h,set(),T)['live_spatial_eligible'])
        self.assertEqual(0,engels_native_preflight([house()],[state()],{('approved','7')},h,{'approved'},T)['live_spatial_eligible'])
        self.assertEqual(0,engels_native_preflight([{**house(),'observation_scope':'historical_only'}],[state()],set(),h,{'approved'},T)['live_spatial_eligible'])

    def test_shadow(self):
        got=shadow_summary([{'expected':'whole','result':'whole'}, {'expected':'auction','result':'whole'},
                            {'expected':'share','result':'whole share'}, {'expected':'room','result':'комната'}])
        self.assertEqual(got['counts'],{'total':4,'correct':1,'wrong':1,'unsafe_whole':1,'abstain':2})
        self.assertFalse(got['may_override_quality_filter'])

class ProspectiveTest(unittest.TestCase):
    def test_insufficient_never_opens_labels(self):
        got=evaluate_predictions(manifest(),cohort(10),[],set(),lambda:self.fail('label leak'),now=T)
        self.assertFalse(got['labels_opened']);self.assertFalse(got['release_qualified'])

    def test_time_and_label_free(self):
        for bad in [{**manifest(),'frozen_at':'2026-12-18T00:00:00+00:00'}, {**manifest(),'end_exclusive':'2026-12-22T00:00:00+00:00'}]:
            with self.assertRaises(ValueError): independent_window_preflight(bad,cohort(1),now=T)
        with self.assertRaises(ValueError): independent_window_preflight(manifest(),[{**cohort(1)[0],'price':1}],now=T)

    def test_duplicate_property_and_training_leak(self):
        rows=cohort(2500); rows[1]['property_fingerprint']=rows[0]['property_fingerprint']
        with self.assertRaises(ValueError): independent_window_preflight(manifest(),rows,now=T)
        rows=cohort(2500)
        with self.assertRaises(ValueError): evaluate_predictions(manifest(),rows,forecasts(rows),{prop(0)},lambda:self.fail('label leak'),now=T)

    def test_secondary_property_fingerprint_prevents_leak(self):
        rows=cohort(2500); rows[1]['property_fingerprints']=[B]
        with self.assertRaises(ValueError): evaluate_predictions(manifest(),rows,forecasts(rows),{B},lambda:self.fail('label leak'),now=T)
        rows[0]['property_fingerprints']=[B]
        with self.assertRaises(ValueError): independent_window_preflight(manifest(),rows,now=T)

    def test_missing_and_nonfinite_and_version(self):
        rows=cohort(2500); preds=forecasts(rows)
        with self.assertRaises(ValueError): evaluate_predictions(manifest(),rows,preds[:-1],set(),lambda:self.fail('label leak'),now=T)
        for v in [{'challenger_rub':float('nan')},{'feature_sha256':B},{'challenger_sha256':B},{'city':'moscow'}]:
            modified=[{**preds[0],**v},*preds[1:]]
            with self.assertRaises(ValueError): evaluate_predictions(manifest(),rows,modified,set(),lambda:self.fail('label leak'),now=T)

    def test_absolute_target_same_population_not_auto_release(self):
        rows=cohort(2500); labels=[{'city':'spb','source':'a','offer_id':r['offer_id'],'actual_price':90} for r in rows]
        got=evaluate_predictions(manifest(),rows,forecasts(rows),set(),lambda:labels,now=T)
        self.assertTrue(got['statistical_gate_passed']);self.assertFalse(got['release_qualified'])
        self.assertAlmostEqual(got['candidate_mape'],100/90)
        labels=[{**r,'actual_price':85} for r in labels]
        got=evaluate_predictions(manifest(),rows,forecasts(rows),set(),lambda:labels,now=T)
        self.assertFalse(got['absolute_target_met']);self.assertFalse(got['statistical_gate_passed'])

    def test_freeze_artifact_hash_and_single_use(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); artifacts={k:root/k for k in ('baseline','challenger','feature_code','training_fingerprints')}
            for k,p in artifacts.items(): p.write_text(H+'\n')
            m=root/'manifest.json'
            doc=freeze_manifest(m,city='spb',training_cutoff=T-timedelta(days=1),start=T+timedelta(days=1),end=T+timedelta(days=4),artifacts=artifacts,now=T)
            self.assertEqual(verify_frozen_artifacts(doc,artifacts),{H})
            with self.assertRaises(FileExistsError): freeze_manifest(m,city='spb',training_cutoff=T-timedelta(days=1),start=T+timedelta(days=1),end=T+timedelta(days=4),artifacts=artifacts,now=T)
            p=root/'cohort'; p.write_text(''); report=root/'report'
            got=evaluate_from_files(m,p,root/'predictions-absent',root/'labels-absent',artifacts,report,now=T+timedelta(days=5))
            self.assertFalse(got['labels_opened'])
            with self.assertRaises(FileExistsError): evaluate_from_files(m,p,root/'predictions-absent',root/'labels-absent',artifacts,report,now=T+timedelta(days=5))
            artifacts['challenger'].write_text('changed')
            with self.assertRaises(ValueError): verify_frozen_artifacts(doc,artifacts)

if __name__=='__main__': unittest.main()
