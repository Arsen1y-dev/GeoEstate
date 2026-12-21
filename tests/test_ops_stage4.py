import json, http.client, unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import urlencode
from operator_panel.admin import AdminServer, Sessions, make_credential
from operator_panel.state import Inputs, demo_snapshot, get_snapshot
from pipeline.airflow_ops.orchestration.data_quality import audit
from pipeline.airflow_ops.orchestration.operational_summary import summarize

NOW=datetime(2026,12,21,15,tzinfo=timezone.utc)

def row():
    return {'run':'test','started_at':(NOW-timedelta(minutes=2)).isoformat(),'finished_at':(NOW-timedelta(minutes=1)).isoformat(),
      'collection':[{'city':c,'source':'yandex','status':'empty_queue','pending_before':0} for c in ('moscow','spb','saratov','engels')],
      'actuality':[{'city':c,'source':'yandex','status':'completed','checked':4,'confirmed_active':3,'confirmed_removed':1,'unknown':0} for c in ('moscow','spb','saratov','engels')],
      'engels':{'city':'engels','source':'approved_file','network':False,'status':'awaiting_approved_feed','pending_before':0,'routed':1849,'routed_gar':1351}}

class FourCity(unittest.TestCase):
    def test_native_four_city_and_separate_approved_file(self):
        with TemporaryDirectory() as d:
            p=Path(d);j=p/'runs.jsonl';j.write_text(json.dumps(row())+'\n')
            snapshot=get_snapshot(Inputs(j,p/'marker',p,p),NOW)
            city=snapshot['cities'][-1];self.assertEqual(city['pipeline']['actuality']['confirmed'],4);self.assertEqual(city['approved_feed']['status'],'awaiting_approved_feed');self.assertEqual(city['pipeline']['details']['accepted'],0)
            extra={**row(),'kind':'engels_feed','run':'feed-only'};extra.pop('collection');extra.pop('actuality');j.write_text(json.dumps(row())+'\n'+json.dumps(extra)+'\n');quality=audit(j,now=NOW);self.assertEqual(quality['journal']['engels_feed_runs'],1);self.assertEqual(quality['journal']['monitoring_runs'],1);self.assertEqual(quality['status'],'ok');self.assertEqual(quality['cities']['engels']['actuality']['confirmed'],4)
            summary=summarize(quality,NOW,NOW-timedelta(minutes=1),'success');self.assertEqual(summary['status'],'ok');self.assertEqual(summary['cities']['engels']['confirmed_rechecks'],4)
    def test_no_sensitive_fields(self):
        with TemporaryDirectory() as d:
            p=Path(d); (p/'operations.json').write_text(json.dumps({'observed_at':NOW.isoformat(),'services':{'qwen':{'state':'active','memory_bytes':11,'secret':'CANARY'}},'airflow':{'generated_at':NOW.isoformat(),'quality_checked_at':NOW.isoformat(),'status':'ok','cities':{'engels':{'quality':'ok','accepted_cards':3}}}}))
            r=get_snapshot(Inputs(p/'runs',p/'marker',p,p),NOW);self.assertNotIn('CANARY',json.dumps(r));self.assertEqual(r['system']['operations']['services']['qwen']['memory_bytes'],11)

class Admin(unittest.TestCase):
    def test_session_timeout_logout_and_limit(self):
        t=[0];s=Sessions(make_credential('example long passphrase'),clock=lambda:t[0]);token,code=s.login('example long passphrase');self.assertEqual(code,303); self.assertTrue(s.authorized(token));t[0]+=1800;self.assertFalse(s.authorized(token));token,_=s.login('example long passphrase');s.logout(token);self.assertFalse(s.authorized(token));
        for _ in range(4):s.login('wrong')
        self.assertEqual(s.login('example long passphrase')[1],429)

    def test_authentication_and_transport_gate(self):
        srv=AdminServer(0,demo_snapshot,'https://example.test',make_credential('example long passphrase'));th=Thread(target=srv.serve_forever);th.start();self.addCleanup(srv.server_close);self.addCleanup(th.join);self.addCleanup(srv.shutdown)
        def req(path,method='GET',body=None,**headers):
            c=http.client.HTTPConnection('127.0.0.1',srv.server_address[1],timeout=5)
            try:
                c.request(method,path,body=body,headers={'Host':'example.test','X-GeoEstate-Scheme':'https',**headers});r=c.getresponse();return r.status,dict(r.getheaders()),r.read()
            finally:c.close()
        self.assertEqual(req('/admin/api/status')[0],401);self.assertEqual(req('/admin/api/status',**{'X-GeoEstate-Scheme':'http'})[0],403)
        self.assertEqual(req('/admin/',**{'Sec-Fetch-Site':'cross-site','Sec-Fetch-Mode':'navigate','Sec-Fetch-Dest':'document'})[0],303);self.assertEqual(req('/admin/api/status',**{'Sec-Fetch-Site':'cross-site','Sec-Fetch-Mode':'navigate','Sec-Fetch-Dest':'document'})[0],403);self.assertEqual(req('/admin/')[0],303);self.assertEqual(req('/admin/login')[0],200)
        form=urlencode({'password':'example long passphrase'});h={'Origin':'https://example.test','Content-Type':'application/x-www-form-urlencoded'}
        self.assertEqual(req('/admin/login','POST',form,**{**h,'Origin':'https://evil.test'})[0],403)
        code,headers,_=req('/admin/login','POST',form,**h);self.assertEqual(code,303);cookie=headers['Set-Cookie'];self.assertIn('Secure; HttpOnly; SameSite=Strict',cookie);cookie=cookie.split(';')[0]
        self.assertEqual(req('/admin/api/status',Cookie=cookie)[0],200);self.assertEqual(req('/api/status',Cookie=cookie)[0],404)
        self.assertEqual(req('/admin/logout','POST','',Cookie=cookie,Origin='https://evil.test')[0],403);self.assertEqual(req('/admin/logout','POST','',Cookie=cookie,Origin='https://example.test')[0],303);self.assertEqual(req('/admin/api/status',Cookie=cookie)[0],401)
