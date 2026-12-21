"""Cross-city fixture checks; no production files or future labels."""
from datetime import timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests.test_prospective_cohort_extract import (
    e, f, START, END, ASOF, H, card, raw,
)

CITY_CASES = {
    'moscow': ('Москва', 'Дубна', 132, 7),
    'saratov': ('Саратов', 'Балаково', 6, 9),
}


def fixture(root, city, rows):
    root=Path(root);(root/'monitoring').mkdir()
    run='20261222T000000Z';rel=e.batch_ref(run,city)
    p=root/rel;p.parent.mkdir(parents=True)
    p.write_bytes(b'\n'.join(raw(x) for x in rows)+b'\n')
    entry={'run':run,'started_at':START.isoformat(),'finished_at':(START+timedelta(minutes=10)).isoformat(),
           'batch':f'data/raw/batches/yandex_{run}',
           'collection':[{'city':city,'source':'yandex','status':'completed','success':len(rows),'captcha_stopped':False}]}
    (root/'monitoring/runs.jsonl').write_bytes(raw(entry)+b'\n')
    features=[]
    for i in range(CITY_CASES[city][2]):
        x=30+i*.1;y=59
        ring=[[x,y],[x+.09,y],[x+.09,y+.09],[x,y+.09],[x,y]]
        features.append({'id':str(i),'geometry':{'type':'Polygon','coordinates':[ring]}})
    g=root/'geo.json';g.write_bytes(raw({'city':city,'type':'FeatureCollection','features':features}))
    return root,g,e.digest(g.read_bytes()),rel


def project(row):
    return None,e.digest(json.dumps(row,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode())


def cell(lat,lon,res):
    return format((1<<59)|(res<<52)|1,'015x')


class RegionalCohortTests(unittest.TestCase):
    def test_selected_city_geometry_law_and_custody(self):
        for city,(name,foreign,count,resolution) in CITY_CASES.items():
            with self.subTest(city=city), tempfile.TemporaryDirectory() as d:
                c=lambda i,**kw:card(i,**{'city':city,'address':f'{name}, Тест, {i}',**kw})
                rows=[c(1),c(2,city='spb'),c(3,address=f'{name}, {foreign}, 3'),
                      c(4,longitude=29.9),c(5,longitude=30.),c(6,address=f'{name}, Энгельс, 6'),
                      c(7,title='Продам комнату')]
                root,g,sha,rel=fixture(d,city,rows)
                records=[]
                e.snapshot(root,g,sha,START,END,ASOF,cell,records.append,city=city)
                self.assertEqual(records[0]['city'],city)
                self.assertEqual(records[0]['h3_resolution'],resolution)
                self.assertEqual(records[-1]['counts']['not_in_city'],3)
                self.assertEqual(records[-1]['counts']['unverified_locality'],2)
                candidates=[r for r in records if r.get('kind')=='candidate']
                self.assertEqual([r['offer_id'] for r in candidates],['1','7'])
                self.assertEqual(candidates[1]['pre_exclusion'],'non_whole_flat')
                self.assertTrue(all(r['city']==city and '/'+city+'/' in r['batch_path'] for r in candidates))
                self.assertNotIn('123456.78',json.dumps(records))
                self.assertNotIn('Never Export',json.dumps(records))
                self.assertNotIn('Тест',json.dumps(records,ensure_ascii=False))
                geo=e.Geometry(g,sha,city=city)
                path=root/'snapshot';f.dump_jsonl(path,records)
                m={'city':city,'start':START.isoformat(),'end_exclusive':END.isoformat(),
                   'scope_geometry_sha256':sha,'h3_resolution':resolution,'_sha256':H}
                _,eligible,_,receipt=f.inspect_snapshot(path,m,None,project,set(),set(),ASOF,block_fn=cell,geometry=geo)
                self.assertEqual(len(eligible),1)
                self.assertEqual(receipt['counts']['release_eligible'],0)
                with self.assertRaises(ValueError):e.Geometry(g,sha,city='spb')
                with self.assertRaises(ValueError):e.safe_file(root,rel,'spb')
                with self.assertRaises(ValueError):f.inspect_snapshot(path,{**m,'city':'spb','h3_resolution':7},None,project,set(),set(),ASOF,block_fn=cell)
                with self.assertRaises(ValueError):f.inspect_snapshot(path,{**m,'h3_resolution':8},None,project,set(),set(),ASOF,block_fn=cell)
                receipt_record=next(r for r in records if r['kind']=='batch_receipt')
                receipt_record['batch_path']=rel.replace('/'+city+'/','/spb/')
                path.unlink();f.dump_jsonl(path,records)
                with self.assertRaises(ValueError):f.inspect_snapshot(path,m,None,project,set(),set(),ASOF,block_fn=cell)

    def test_other_city_label_plan_refused_before_any_price(self):
        for city,(name,_,_,_) in CITY_CASES.items():
            with self.subTest(city=city), tempfile.TemporaryDirectory() as d:
                rows=[card(i,city=city,address=f'{name}, Тест, {i}') for i in range(2500)]
                root,g,sha,rel=fixture(d,city,rows)
                data=(root/rel).read_bytes();lines=data.splitlines()
                refs=[dict(city=city,source='yandex',offer_id=r['offer_id'],captured_at=r['parsed_at'],
                           batch_path=rel,batch_sha256=e.digest(data),line=i+1,row_sha256=e.digest(lines[i]))
                      for i,r in enumerate(rows)]
                plan={'city':city,'qualified':True,'purpose':'private_research','release_qualified':False,
                      'start':START.isoformat(),'end_exclusive':END.isoformat(),'manifest_sha256':H,
                      'cohort_sha256':H,'predictions_sha256':H,'receipt_sha256':H,'records':refs}
                real=e.selected_json
                def guard(line,keys):
                    if 'price' in keys:self.fail('decoded a price from a failed plan')
                    return real(line,keys)
                refs[-1]['batch_path']=rel.replace('/'+city+'/','/spb/')
                with patch.object(e,'selected_json',side_effect=guard):
                    with self.assertRaises(ValueError):e.extract_labels(root,plan,ASOF,lambda _:self.fail('emitted label'))
                refs[-1]['batch_path']=rel
                with self.assertRaises(ValueError):e.extract_labels(root,plan,START,lambda _:self.fail('emitted label'))
                labels=[]
                e.extract_labels(root,plan,ASOF,labels.append)
                self.assertEqual(len(labels),2500)
                self.assertTrue(all(r['city']==city for r in labels))

    def test_city_manifest_geometry_is_mandatory(self):
        from release_validation import freeze_manifest,independent_window_preflight
        for city,(_,_,_,resolution) in CITY_CASES.items():
            with self.subTest(city=city), tempfile.TemporaryDirectory() as d:
                root=Path(d);artifacts={k:root/k for k in ('baseline','challenger','feature_code','training_fingerprints')}
                for path in artifacts.values():path.write_text(H+'\n')
                destination=root/'manifest'
                args=dict(city=city,training_cutoff=START-timedelta(days=2),start=START,end=END,
                          artifacts=artifacts,now=START-timedelta(days=1))
                with self.assertRaises(ValueError):freeze_manifest(destination,**args)
                m=freeze_manifest(destination,scope_geometry_sha256=H,**args)
                self.assertEqual(m['h3_resolution'],resolution)
                self.assertFalse(independent_window_preflight(m,[],now=ASOF)[1]['qualified'])
                forged=dict(m);del forged['scope_geometry_sha256']
                with self.assertRaises(ValueError):independent_window_preflight(forged,[],now=ASOF)

    def test_engels_rejects_generic_geometry(self):
        with self.assertRaises(ValueError):e.city_scope('engels')
        with self.assertRaises(ValueError):e.batch_ref('20261222T000000Z','engels')


if __name__=='__main__':unittest.main()
