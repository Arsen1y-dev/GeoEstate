import json,tempfile,unittest
from pathlib import Path
from batch_verified import run_city,save,payload,digest

def row(oid='1',**kw):
 return dict(city='saratov',source='yandex',offer_id=oid,rooms=2,area_total=45,latitude=51.53,longitude=46.02,floor=2,floors_total=5,valuation_fields={'area_kitchen':9,'building_year':1980},snapshot_status='observed',is_closed=False,actual_price=3000000,predicted_price=4000000,**kw)

def answer(body):
 return dict(status='success',model_version='1'*64,snapshot_version='2'*64,preprocessing_version='3'*64,calculation_id=digest(body),predicted_price=4100000,predicted_price_per_m2=91000,confidence_interval={'low':3000000,'high':5000000},input_mode='detailed',comparable_count=5)

class BatchTests(unittest.TestCase):
 def fake(self,items):
  return lambda path,body=None: {'items':items,'total_found':len(items)} if body is None else answer(body)
 def test_valid_sample(self):
  rows=[row('2'),row('1')];m,r,s=run_city('saratov',self.fake(rows),limit=1,pause=0)
  self.assertEqual(r[0]['offer_id'],'1');self.assertEqual(m['counts']['not_selected'],1);self.assertEqual(r[0]['feature_sha256'],digest(r[0]['features']));self.assertTrue(m['limited']);self.assertTrue(m['candidate_only'])
  with tempfile.TemporaryDirectory() as d:
   p=save(Path(d),m,r,s);self.assertEqual(json.loads((p/'records.json').read_text()),r)
   self.assertEqual((p/'records.json').stat().st_mode&0o777,0o600)
   with self.assertRaises(FileExistsError):save(Path(d),m,r,s)
 def test_duplicates(self):
  with self.assertRaisesRegex(ValueError,'duplicate'): run_city('saratov',self.fake([row(),row()]),pause=0)
 def test_conflict(self):
  bad=row('2');bad['valuation_fields']={'area_living':40,'area_kitchen':9}
  m,r,s=run_city('saratov',self.fake([row(),bad]),pause=0)
  self.assertEqual(m['counts']['areas_conflict'],1);self.assertEqual(len(s),1)
 def test_no_provenance(self):
  def api(p,b=None):
   if b is None:return {'items':[row()],'total_found':1}
   a=answer(b);a['model_version']=None;return a
  with self.assertRaisesRegex(ValueError,'provenance'):run_city('saratov',api,pause=0)
 def test_drift(self):
  def api(p,b=None):
   if b is None:return {'items':[row(),row('2')],'total_found':2}
   a=answer(b)
   if p=='explain':a['predicted_price']+=1
   return a
  with self.assertRaisesRegex(ValueError,'replay_disagreement'):run_city('saratov',api,pause=0)
 def test_unknown(self):
  bad=row('2');bad['snapshot_status']='unknown'
  m,r,s=run_city('saratov',self.fake([row(),bad]),pause=0);self.assertEqual(m['counts']['not_observed'],1)
 def test_no_private_fields(self):
  bad=row();bad['valuation_fields']={'seller_phone':'private'}
  with self.assertRaisesRegex(ValueError,'unexpected_property'):payload(bad)
if __name__=='__main__':unittest.main()
