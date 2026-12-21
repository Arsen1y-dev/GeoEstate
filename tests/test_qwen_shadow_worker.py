import json
from datetime import datetime,timezone
from pathlib import Path
import tempfile
import subprocess
import unittest
from unittest.mock import patch, MagicMock
from tooling import qwen_shadow_worker as w

NOW=datetime(2026,12,21,15,32,tzinfo=timezone.utc)
START='2026-12-21T15:11:23+00:00';END='2026-12-21T15:21:00+00:00';RUN='20261221T151123Z'
MODEL='a'*64
class ShadowTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
  self.batch=self.root/f'data/raw/batches/yandex_{RUN}/spb/details.jsonl';self.batch.parent.mkdir(parents=True)
  self.journal=self.root/'data/monitoring/runs.jsonl';self.journal.parent.mkdir()
  self.state=self.root/'private'
  self.row={'city':'spb','source':'yandex','offer_id':'123456789','is_closed':False,'parsed_at':'2026-12-21T15:15:00+00:00','title':'Продается квартира','description':'Не доля. Иван Иванов ул. Пушкина 55, +79991234567, https://private.test/12345, user@example.com', 'address':'privacy','seller_name':'privacy'}
  self.event={'run':RUN,'started_at':START,'finished_at':END,'batch':f'data/raw/batches/yandex_{RUN}','collection':[{'city':'spb','source':'yandex','status':'completed','success':1,'errors':0,'captcha_stopped':False}]}
  self.write()
 def write(self,rows=None,event=None):
  self.batch.write_text(''.join(json.dumps(r)+'\n' for r in (rows if rows is not None else [self.row])))
  self.journal.write_text(json.dumps(event if event is not None else self.event)+'\n')
 def run_worker(self,fn=lambda pid,text:('share',False),check=lambda:True,model=lambda:(123,MODEL),now=NOW):
  return w.run(self.root,self.state,MODEL,now=now,resource_check=check,model_check=model,generate=fn)
 def test_no_raw_pii_and_finite_cues(self):
  s=w.cues(self.row);self.assertIsNotNone(s)
  for item in ('Иван','Пушкина','7999','private','12345','example','privacy','http'):
   self.assertNotIn(item,s)
  allowed={phrase for _,_,phrase in w.RULES}|{'извлечён булев флаг доли'}
  self.assertTrue(set(s.splitlines())<=allowed)
 def test_ordinary_flat_not_selected(self):
  self.row['description']='Теплая квартира с балконом';self.write();self.assertEqual(w.cues(self.row),None)
  self.assertEqual(self.run_worker(),'no_approved_samples')
 def test_strict_label(self):
  self.assertEqual(w.parse_label('whole'),('whole',False));self.assertEqual(w.parse_label(' unknown '),('unknown',True))
  for text in ['whole_flat','share.','<think>share</think>','whole\nshare','{"label":"whole"}',None]:self.assertEqual(w.parse_label(text),('unknown',True))
 def test_approved_native_and_no_source_mutation(self):
  before=(self.batch.read_bytes(),self.journal.read_bytes());called=[]
  def fake(pid,snippet):called.append(snippet);return 'whole',False
  self.assertEqual(self.run_worker(fake),'advisory');self.assertEqual(len(called),1)
  data=json.loads((self.state/'observations.json').read_text());self.assertEqual(len(data),1);r=data[0]
  self.assertEqual(set(r),{'day','identity_hash','model_id_hash','policy','status','label','abstention','confidence'})
  self.assertEqual(len(r['identity_hash']),64);self.assertIsNone(r['confidence']);self.assertNotIn('123456789',json.dumps(data));self.assertNotIn('Пушкина',json.dumps(data))
  self.assertEqual(before,(self.batch.read_bytes(),self.journal.read_bytes()));self.assertEqual((self.state/'observations.json').stat().st_mode & 0o777,0o600)
  self.assertEqual(self.run_worker(fake),'daily_budget');self.assertEqual(len(called),1)
 def test_resource_guard(self):
  self.assertEqual(self.run_worker(check=lambda:False),'resource_guard');self.assertFalse((self.state/'observations.json').exists())
 def test_model_identity_mismatch(self):
  self.assertEqual(self.run_worker(model=lambda:(1,'b'*64)),'model_identity_mismatch');self.assertFalse((self.state/'observations.json').exists())
 def test_failure_consumes_daily_attempt(self):
  def err(*a):raise TimeoutError()
  self.assertEqual(self.run_worker(err),'inference_failed');self.assertEqual(self.run_worker(),'daily_budget')
  self.assertEqual(json.loads((self.state/'observations.json').read_text())[0]['abstention'],True)
 def test_duplicate_identity_next_day(self):
  self.assertEqual(self.run_worker(),'advisory');self.assertEqual(self.run_worker(now=datetime(2026,12,22,10,tzinfo=timezone.utc)),'no_approved_samples')
 def test_reject_cross_city_count_dup_future_partial(self):
  for rows,event in [([{**self.row,'city':'moscow'}],self.event),([self.row,{**self.row}],{**self.event,'collection':[{**self.event['collection'][0],'success':2}]}),([{**self.row,'parsed_at':'2026-12-22T00:00:00+00:00'}],self.event),([self.row],{**self.event,'finished_at':'2026-12-22T00:00:00+00:00'}),([self.row],{**self.event,'batch':'../../secret'})]:
   self.write(rows,event);self.assertEqual(list(w.batch_candidates(self.root,NOW)),[])
  self.write();self.batch.write_bytes(self.batch.read_bytes().rstrip(b'\n'));self.assertEqual(list(w.batch_candidates(self.root,NOW)),[])
 def test_no_logged_completed_event(self):
  self.journal.write_text(json.dumps(self.event));self.assertEqual(list(w.batch_candidates(self.root,NOW)),[])
 def test_second_guard_checks_after_model_probe(self):
  checks=iter((True,False));self.assertEqual(self.run_worker(check=lambda:next(checks)),'resource_guard');self.assertFalse((self.state/'observations.json').exists())
 def test_midflight_pressure_terminates_only_client(self):
  proc=MagicMock();proc.__enter__.return_value=proc;proc.poll.return_value=None
  proc.communicate.side_effect=[subprocess.TimeoutExpired('curl',10),(b'',b'')]
  with patch.object(w.subprocess,'Popen',return_value=proc),patch.object(w,'resources_ok',return_value=False):
   with self.assertRaisesRegex(ValueError,'resource pressure'):
    w.guarded_completion(['curl'],b'fixed prompts',30)
  proc.terminate.assert_called_once();proc.kill.assert_not_called()
 def test_no_symlink_input(self):
  original=self.batch.with_name('other.jsonl');self.batch.rename(original);self.batch.symlink_to(original)
  self.assertEqual(list(w.batch_candidates(self.root,NOW)),[])
if __name__=='__main__':unittest.main()
