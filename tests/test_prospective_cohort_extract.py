import json,tempfile,unittest,sys,hashlib
from datetime import datetime,timezone,timedelta
from pathlib import Path
from unittest.mock import patch
# Isolated research scripts live in ml_service and are executable as scripts.
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'ml_service'))
import prospective_cohort_extract as e
import prospective_cohort_finalize as f

UTC=timezone.utc;START=datetime(2026,12,22,tzinfo=UTC);END=START+timedelta(days=3)
ASOF=END+timedelta(minutes=30);H='a'*64;B='b'*64

def cell(*_):return format((1<<59)|(7<<52)|1,'015x')
def raw(obj):return json.dumps(obj,ensure_ascii=False,separators=(',',':')).encode()

def geometry(path):
    fs=[]
    for i in range(18):
        x=30+i*.1;y=59
        ring=[[x,y],[x+.09,y],[x+.09,y+.09],[x,y+.09],[x,y]]
        fs.append({'id':str(i),'geometry':{'type':'Polygon','coordinates':[ring]}})
    path.write_bytes(raw({'city':'spb','type':'FeatureCollection','features':fs}))
    return e.digest(path.read_bytes())

def card(i=1,**updates):
    timestamp=(START+timedelta(minutes=5)).isoformat()
    r={'source':'yandex','offer_id':str(i),'city':'spb','parsed_at':timestamp,'first_seen_at':timestamp,
       'last_checked_at':(START+timedelta(minutes=4)).isoformat(),'is_closed':False,'is_share':False,
       'address':f'Санкт-Петербург, улица Тест, {i}','title':'2-комнатная квартира',
       'description':'Обычная квартира, тест','latitude':59.04,'longitude':30.04,'rooms':2,
       'area_total':50.0+i/10,'building_type':'кирпичный','price':123456.78,'price_old':5,
       'raw_parameters':{'secret':'never export'},'seller_name':'Never Export'}
    return {**r,**updates}

def fixture(folder,rows,*,n=None,finish=None,stage_status='completed'):
    root=Path(folder);(root/'monitoring').mkdir();run='20261222T000000Z'
    rel=f'raw/batches/yandex_{run}/spb/details.jsonl';p=root/rel;p.parent.mkdir(parents=True)
    p.write_bytes(b'\n'.join(x if isinstance(x,bytes) else raw(x) for x in rows)+b'\n')
    r={'run':run,'started_at':START.isoformat(),'finished_at':(finish or START+timedelta(minutes=10)).isoformat(),
       'batch':f'data/raw/batches/yandex_{run}','collection':[{'city':'spb','source':'yandex','status':stage_status,'success':len(rows) if n is None else n,'captcha_stopped':False}]}
    (root/'monitoring/runs.jsonl').write_bytes(raw(r)+b'\n'); g=root/'geo.json';sha=geometry(g)
    return root,g,sha,rel

class ExtractTest(unittest.TestCase):
    def test_selective_decoder_never_decodes_prices(self):
        real=json.loads
        def checked(value,*a,**kw):
            if isinstance(value,str) and value in ('99999999','87654321','"PRIVATE"'):self.fail('unselected value decoded')
            return real(value,*a,**kw)
        line=b'{"price":99999999,"nested":{"price":87654321,"private":"PRIVATE"},"city":"spb","area_total":50.0}'
        with patch.object(e.json,'loads',side_effect=checked):
            self.assertEqual(e.selected_json(line,{'city','area_total'}),{'city':'spb','area_total':50})

    def test_strict_malformed_and_duplicate_keys(self):
        for bad in [b'{"city":"spb","price":NaN}',b'{"city":"spb","price":123,}',b'{"price":01}',b'{"price":1,"price":2}',b'{"other":[{"x":"bad\\q"}]}',b'{}{}']:
            with self.assertRaises((ValueError,UnicodeDecodeError)):e.selected_json(bad,{'city'})

    def test_snapshot_cross_city_future_malformed_quality(self):
        with tempfile.TemporaryDirectory() as d:
            root,g,sha,_=fixture(d,[card(),card(2,city='saratov'),card(3,longitude=40.),card(4,address='Мурино, дом 4'),card(5,parsed_at=(END+timedelta(days=1)).isoformat()),b'{"broken":',card(6,title='Продам комнату',is_share=False),card(7,first_seen_at=(START-timedelta(days=1)).isoformat()),card(8,last_checked_at=(START+timedelta(minutes=9)).isoformat())])
            result=[];e.snapshot(root,g,sha,START,END,ASOF,cell,result.append)
            cs=[x for x in result if x.get('kind')=='candidate'];counts=result[-1]['counts']
            self.assertEqual(len(cs),2);self.assertEqual({x['offer_id'] for x in cs},{'1','6'});self.assertEqual(counts['not_in_city'],2)
            self.assertEqual(counts['unverified_locality'],1);self.assertEqual(counts['outside_capture_window'],1)
            self.assertEqual(counts['malformed_record'],1);self.assertEqual(counts['unverified_provenance'],2)
            self.assertEqual(cs[1]['pre_exclusion'],'non_whole_flat');self.assertFalse(any(e.FORBIDDEN&set(x) for x in cs))
            self.assertTrue(all(set(x['features'])==set(e.FEATURES) for x in cs));self.assertNotIn('Never Export',json.dumps(cs))
            self.assertNotIn('улица Тест',json.dumps(cs,ensure_ascii=False));self.assertNotIn('123456.78',json.dumps(cs))

    def test_incomplete_positive_run_never_used(self):
        with tempfile.TemporaryDirectory() as d:
            root,g,sha,_=fixture(d,[card()],finish=ASOF+timedelta(minutes=1))
            result=[];e.snapshot(root,g,sha,START,END,ASOF,cell,result.append)
            self.assertEqual(len(result),2)
        with tempfile.TemporaryDirectory() as d:
            root,g,sha,_=fixture(d,[card()],stage_status='blocked')
            result=[];e.snapshot(root,g,sha,START,END,ASOF,cell,result.append)
            self.assertEqual(result[-1]['counts'],{'unqualified_positive_run_records':1})

    def test_receipt_mismatch_and_changed_geometry(self):
        with tempfile.TemporaryDirectory() as d:
            root,g,sha,_=fixture(d,[card()],n=2)
            with self.assertRaises(ValueError):e.snapshot(root,g,sha,START,END,ASOF,cell,lambda _:None)
            with self.assertRaises(ValueError):e.Geometry(g,B)

    def test_safe_paths(self):
        with tempfile.TemporaryDirectory() as d:
            root,g,sha,rel=fixture(d,[card()])
            self.assertEqual(e.safe_file(root,rel),root/rel)
            with self.assertRaises(ValueError):e.safe_file(root,'raw/batches/../private.jsonl')
            p=root/rel;p.unlink();p.symlink_to(g)
            with self.assertRaises(ValueError):e.safe_file(root,rel)

    def test_feature_hash_and_unknown_category(self):
        fields,h,unknown=e.feature_projection(card(building_type='Private person name'))
        self.assertEqual(fields['building_type'],'unknown');self.assertEqual(unknown,1);self.assertEqual(len(h),64)
        # Changing a label or dynamic history cannot influence hash.
        self.assertEqual(e.feature_projection(card(price=999999,days_on_market=80))[1],e.feature_projection(card())[1])

class FinalizeTest(unittest.TestCase):
    def make_snapshot(self,d,rows):
        root,g,sha,_=fixture(d,rows);result=[];e.snapshot(root,g,sha,START,END,ASOF,cell,result.append)
        p=root/'snapshot';f.dump_jsonl(p,result)
        m={'city':'spb','start':START.isoformat(),'end_exclusive':END.isoformat(),'scope_geometry_sha256':sha,'h3_resolution':7,'_sha256':H}
        return p,m,result

    @staticmethod
    def project(x):return None,e.digest(json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode())

    def test_dup_and_missing_permission(self):
        with tempfile.TemporaryDirectory() as d:
            p,m,_=self.make_snapshot(d,[card(),card(),card(2,area_total=50.1),card(3)])
            cohort,features,custody,receipt=f.inspect_snapshot(p,m,None,self.project,set(),{'yandex'},ASOF,block_fn=cell)
            self.assertEqual(len(cohort),3);self.assertEqual(len(features),2);self.assertEqual(len(custody),2)
            self.assertEqual(receipt['counts']['duplicate_listing_id'],1);self.assertEqual(receipt['counts']['duplicate_property_current_window'],1)
            cohort,features,custody,receipt=f.inspect_snapshot(p,m,None,self.project,set(),set(),ASOF,block_fn=cell)
            self.assertEqual(len(features),2);self.assertEqual(receipt['counts']['unconfirmed_source_authorization'],3)
            self.assertEqual(receipt['counts']['research_feature_eligible'],2);self.assertEqual(receipt['counts']['release_source_authorized_eligible'],0);self.assertEqual(receipt['counts']['release_eligible'],0)

    def test_training_proxy_and_changed_receipt(self):
        with tempfile.TemporaryDirectory() as d:
            p,m,result=self.make_snapshot(d,[card(),card(2)])
            row=next(x for x in result if x.get('kind')=='candidate')
            cohort,features,custody,receipt=f.inspect_snapshot(p,m,None,self.project,{row['property_fingerprints'][0]},{'yandex'},ASOF,block_fn=cell)
            self.assertEqual(len(features),1);self.assertEqual(receipt['counts']['property_overlap_training'],1)
            old={**receipt,'as_of':(ASOF-timedelta(minutes=1)).isoformat()}; old['batches']={**old['batches']}
            key=next(iter(old['batches']));old['batches'][key]={**old['batches'][key],'batch_sha256':B}
            with self.assertRaises(ValueError):f.inspect_snapshot(p,m,old,self.project,set(),{'yandex'},ASOF,block_fn=cell)

    def test_tampered_projection_or_target_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p,m,result=self.make_snapshot(d,[card()]);candidate=next(r for r in result if r.get('kind')=='candidate')
            candidate['features']['price']=1
            p.unlink();f.dump_jsonl(p,result)
            with self.assertRaises(ValueError):f.inspect_snapshot(p,m,None,self.project,set(),{'yandex'},ASOF,block_fn=cell)
            del candidate['features']['price'];candidate['feature_sha256']=B
            p.unlink();f.dump_jsonl(p,result)
            with self.assertRaises(ValueError):f.inspect_snapshot(p,m,None,self.project,set(),{'yandex'},ASOF,block_fn=cell)

    def test_h3_cell_mismatch_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p,m,_=self.make_snapshot(d,[card()])
            with self.assertRaises(ValueError):f.inspect_snapshot(p,m,None,self.project,set(),{'yandex'},ASOF,block_fn=lambda *_:'wrong')

    def test_source_policy_time_and_status(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'policy';manifest={'start':START.isoformat(),'end_exclusive':END.isoformat()}
            doc={'status':'authorized_existing_data_use','scope':'geoestate_research_asking_price_evaluation','valid_from':START.isoformat(),'valid_until':END.isoformat(),'reviewed_at':START.isoformat(),'authorization_reference_sha256':H,'sources':['yandex']}
            p.write_text(json.dumps(doc));self.assertEqual(f.source_policy(p,manifest,ASOF)[0],{'yandex'})
            for change in ({'valid_from':END.isoformat()},{'valid_until':'invalid'},{'authorization_reference_sha256':'invalid'},{'status':'assumed'}):
                p.write_text(json.dumps({**doc,**change}))
                with self.assertRaises(ValueError):f.source_policy(p,manifest,ASOF)

    def test_local_label_plan_requires_complete_predictions_and_qualified_final_receipt(self):
        from release_validation import freeze_manifest,sha256
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);fr=root/'frozen';fr.mkdir();final=root/'final';final.mkdir()
            files=f.frozen_paths(fr)
            for k,p in files.items():p.write_text(H+'\n')
            manifest=freeze_manifest(fr/'manifest.json',city='spb',training_cutoff=START-timedelta(days=2),start=START,end=END,
                artifacts=files,now=START-timedelta(days=1),scope_geometry_sha256=B)
            cohort=[];custody=[];preds=[];rel='raw/batches/yandex_20261222T000000Z/spb/details.jsonl'
            for i in range(2500):
                k={'city':'spb','source':'yandex','offer_id':str(i),'captured_at':(START+timedelta(days=i%3,minutes=1)).isoformat()}
                p=e.digest(str(i).encode());h=e.digest(('feature'+str(i)).encode())
                cohort.append({**k,'property_fingerprint':p,'feature_sha256':h,'scope_geometry_sha256':B,'eligible':True,'h3_block':format((1<<59)|(7<<52)|(i%100),'015x')})
                custody.append({**k,'batch_path':rel,'batch_sha256':B,'line':i+1,'row_sha256':p})
                preds.append({**k,'feature_sha256':h,'baseline_sha256':manifest['artifacts_sha256']['baseline'],'challenger_sha256':manifest['artifacts_sha256']['challenger'],'baseline_rub':100,'challenger_rub':99})
            f.dump_jsonl(final/'cohort.jsonl',cohort);f.dump_jsonl(final/'custody.jsonl',custody);f.dump_jsonl(final/'features.jsonl',[])
            receipt={'purpose':'private_research','final_window_snapshot':True,'manifest_sha256':sha256(fr/'manifest.json'),'source_policy_sha256':None,
                     'batches':{rel:{'batch_sha256':B}},'outputs_sha256':{k:sha256(final/k) for k in ('cohort.jsonl','custody.jsonl','features.jsonl')}}
            (final/'receipt.json').write_text(json.dumps(receipt));prediction=root/'prediction.jsonl';plan=root/'plan'
            f.dump_jsonl(prediction,preds[:-1]);now=END+timedelta(days=2)
            with self.assertRaises(ValueError):f.prepare_label_plan(fr,final,prediction,plan,now)
            self.assertFalse(plan.exists());prediction.unlink();f.dump_jsonl(prediction,preds)
            result=f.prepare_label_plan(fr,final,prediction,plan,now)
            self.assertFalse(result['labels_opened']);self.assertFalse(result['release_qualified']);self.assertTrue(result['qualified'])
            self.assertEqual(len(json.loads(plan.read_text())['records']),2500)
            with self.assertRaises(FileExistsError):f.prepare_label_plan(fr,final,prediction,plan,now)

class SeparateLabelTest(unittest.TestCase):
    def plan(self,root,rel,rows):
        data=(root/rel).read_bytes();lines=data.splitlines();refs=[]
        for i,row in enumerate(rows,1):refs.append({'source':'yandex','offer_id':row['offer_id'],'captured_at':row['parsed_at'],
              'batch_path':rel,'batch_sha256':e.digest(data),'line':i,'row_sha256':e.digest(lines[i-1])})
        return {'qualified':True,'purpose':'private_research','release_qualified':False,'city':'spb','start':START.isoformat(),'end_exclusive':END.isoformat(),
                'manifest_sha256':H,'cohort_sha256':H,'predictions_sha256':H,'receipt_sha256':H,'records':refs}

    def test_labels_only_after_whole_qualified_original_batch(self):
        with tempfile.TemporaryDirectory() as d:
            rows=[card(i) for i in range(2500)];root,g,sha,rel=fixture(d,rows);plan=self.plan(root,rel,rows);emitted=[]
            for invalid in [{**plan,'qualified':False},{**plan,'records':plan['records'][:-1]}]:
                with self.assertRaises(ValueError):e.extract_labels(root,invalid,ASOF,emitted.append)
            with self.assertRaises(ValueError):e.extract_labels(root,plan,START,emitted.append)
            self.assertEqual(emitted,[])
            e.extract_labels(root,plan,ASOF,emitted.append);self.assertEqual(len(emitted),2500)
            self.assertEqual(emitted[0],{'city':'spb','source':'yandex','offer_id':'0','actual_price':123456.78})

    def test_changed_batch_aborts_before_any_price_decode(self):
        with tempfile.TemporaryDirectory() as d:
            rows=[card(i) for i in range(2500)];root,g,sha,rel=fixture(d,rows);plan=self.plan(root,rel,rows)
            with (root/rel).open('ab') as out:out.write(b'\n')
            real=e.selected_json
            def guarded(line,keys):
                if 'price' in keys:self.fail('price opened after changed receipt')
                return real(line,keys)
            with patch.object(e,'selected_json',side_effect=guarded):
                with self.assertRaises(ValueError):e.extract_labels(root,plan,ASOF,lambda _:self.fail('label emitted'))

if __name__=='__main__':unittest.main()
