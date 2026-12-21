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

class Infrastructure(unittest.TestCase):
    def test_https_public_routes_match_http_and_keep_admin_private(self):
        root=Path(__file__).resolve().parents[1]
        http=(root/'deploy/nginx.geoestate.conf').read_text()
        https=(root/'deploy/https/geoestate-admin-tls.conf.example').read_text()
        # Every public route, method limit and fallthrough remains identical.
        self.assertEqual(http[http.index("    location / {"):],https[https.index("    location / {"):])
        self.assertNotIn("geoestate-admin.inc",http)
        self.assertIn("location ^~ /admin/ { return 404; }",http)
        self.assertIn("include /etc/nginx/geoestate-admin.inc;",https)
        admin=(root/'deploy/nginx.geoestate-admin.inc').read_text()
        self.assertIn("location ^~ /admin/ {",admin)
        self.assertIn("proxy_set_header X-GeoEstate-Scheme $scheme;",admin)
        self.assertIn("root /var/www/geoestate;",https)

    def test_api_release_stage_scopes_archive_to_api_only(self):
        import hashlib, io, tarfile
        from deploy.release.prepare_api_overlay import prepare
        with TemporaryDirectory() as d:
            root=Path(d); bundle=root/'bundle';bundle.mkdir()
            (bundle/'dist.tar.gz').write_bytes(b'validated separately')
            (bundle/'BUILD.txt').write_text('commit='+'a'*40+'\n')
            def artifact(extra=None):
                rows=['ml_service/api/main.py','ml_service/api/schemas.py','ml_service/api/inference.py']
                if extra: rows.append(extra)
                with tarfile.open(bundle/'api.tar.gz','w:gz') as out:
                    for name in rows:
                        f=tarfile.TarInfo(name);f.size=1;out.addfile(f,io.BytesIO(b'x'))
                (bundle/'SHA256SUMS').write_text(''.join(hashlib.sha256((bundle/name).read_bytes()).hexdigest()+'  '+name+'\n' for name in ('dist.tar.gz','api.tar.gz','BUILD.txt')))
            artifact()
            release=root/'candidate';prepare(bundle,release)
            overlay=json.loads((release/'api-overlay.yml').read_text())
            self.assertEqual(list(overlay['services']),['ml_service'])
            self.assertEqual(overlay['services']['ml_service']['volumes'][0]['target'],'/app/ml_service/api')
            self.assertTrue(overlay['services']['ml_service']['volumes'][0]['read_only'])
            self.assertEqual((release/'api/main.py').read_bytes(),b'x')
            with self.assertRaises(FileExistsError):prepare(bundle,release)
            self.assertEqual((release/'api/main.py').read_bytes(),b'x')
            for n,path in enumerate(('data/price_history.json','ml_service/api/../../models/private.py','ml_service/api/private.cbm')):
                artifact(path)
                with self.assertRaises(ValueError):prepare(bundle,root/f'bad{n}')
            artifact(); (bundle/'api.tar.gz').write_bytes(b'not matching')
            with self.assertRaises(ValueError):prepare(bundle,root/'corrupt')
            self.assertFalse((root/'corrupt').exists())

    def test_airflow_freshness_independent_of_facts_timer(self):
        with TemporaryDirectory() as d:
            p=Path(d)
            def read(checked,generated=NOW):
                (p/'operations.json').write_text(json.dumps({
                    'observed_at':NOW.isoformat(),
                    'airflow':{'quality_checked_at':checked.isoformat(),
                               'generated_at':generated.isoformat(),
                               'status':'ok','window_hours':24,
                               'cities':{'engels':{'quality':'ok','accepted_cards':3}}}}))
                return get_snapshot(Inputs(p/'runs',p/'marker',p,p),NOW)['system']['operations']
            self.assertFalse(read(NOW-timedelta(hours=2))['airflow']['stale'])
            old=read(NOW-timedelta(hours=3))
            self.assertFalse(old['stale'])
            self.assertFalse(old['airflow']['stale'])
            self.assertTrue(old['airflow']['historical'])
            self.assertEqual(old['airflow']['age_seconds'],10800)
            overdue=read(NOW-timedelta(days=1))
            self.assertTrue(overdue['airflow']['overdue'])
            self.assertEqual(old['airflow']['window_hours'],24)
            self.assertEqual(old['airflow']['cities']['engels']['accepted_cards'],3)
            future=read(NOW+timedelta(seconds=1))
            self.assertTrue(future['airflow']['stale'])
            self.assertEqual(future['airflow']['status'],'unknown')
            self.assertFalse(future['airflow']['cities'])
            missing=read(NOW,NOW-timedelta(seconds=1))
            self.assertTrue(missing['airflow']['stale'])
            self.assertIsNone(missing['airflow']['quality_checked_at'])

    def test_daily_airflow_grace_and_manual_report(self):
        from operator_panel.state import _airflow_schedule
        old=datetime(2026,12,21,15,34,tzinfo=timezone.utc)
        deadline=datetime(2026,12,21,23,40,tzinfo=timezone.utc)
        waiting=_airflow_schedule(deadline-timedelta(seconds=1),old)
        self.assertTrue(waiting['historical']);self.assertFalse(waiting['overdue'])
        self.assertEqual(waiting['next_deadline_at'],deadline.isoformat())
        self.assertTrue(_airflow_schedule(deadline,old)['overdue'])
        updated=datetime(2026,12,21,23,21,tzinfo=timezone.utc)
        self.assertFalse(_airflow_schedule(deadline,updated)['overdue'])
        self.assertTrue(_airflow_schedule(deadline,None)['overdue'])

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
