import os
import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from concurrent.futures import ThreadPoolExecutor
from unittest import TestCase
from unittest.mock import patch
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ml_service.api import market_analytics as m, analytics_response_cache as cache, market_districts as districts

class ExactResponseTests(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)/'data'
        self.cache=Path(tmp.name)/'cache'
        for target in (patch.object(m,'ROOT',self.root),patch.object(m,'_cache',{}),
                       patch.dict(os.environ, {'GEOESTATE_ANALYTICS_CACHE_DIR':str(self.cache),
                                               'GEOESTATE_ANALYTICS_RESPONSE_CACHE':'1','GEOESTATE_ENABLE_ENGELS':'1'})):
            target.start();self.addCleanup(target.stop)
        self.csv=self.root/'processed/moscow/enriched_listings.csv'
        self.csv.parent.mkdir(parents=True)
        self.stamp=(datetime.now(timezone.utc)-timedelta(days=2)).isoformat()
        with self.csv.open('w') as f:
            writer=csv.writer(f)
            writer.writerow(('source','offer_id','area_total','is_share','latitude','longitude','first_seen_at','parsed_at','last_checked_at','closed_at','is_closed','price'))
            writer.writerows(('yandex',i,50,0,55.74,37.48,self.stamp,self.stamp,self.stamp,'',0,price) for i,price in ((1,8e6),(2,9e6),(3,7e6)))
        app=FastAPI();app.include_router(m.router);self.client=TestClient(app)
    def get(self,city='moscow',scope=None,period=7):
        params={'city':city,'period':period}
        if scope is not None:params['observation_scope']=scope
        response=self.client.get('/api/v1/market-analytics',params=params)
        self.assertEqual(response.status_code,200,response.text)
        return response.json()
    def test_exact_response_survives_city_index_restart(self):
        baseline=self.get()
        m._cache.clear()
        with patch.object(m,'_calculate_market_analytics',side_effect=AssertionError('cache must hit')):
            self.assertEqual(self.get(),baseline)
        self.assertFalse(m._cache)
    def test_same_size_rewrite_with_restored_mtime_invalidates(self):
        before=self.get()
        stat=self.csv.stat()
        text=self.csv.read_text().replace('9000000.0','6000000.0')
        self.csv.write_text(text);os.utime(self.csv,ns=(stat.st_atime_ns,stat.st_mtime_ns))
        after=self.get()
        self.assertNotEqual(before['cities'][0]['median_ppm2'],after['cities'][0]['median_ppm2'])
    def test_each_source_and_day_in_fingerprint(self):
        original=m._response_fingerprint('moscow',7,None)
        for folder in ('processed','raw'):
            for fn in ('price_history.jsonl','actuality_state.jsonl'):
                path=self.root/folder/'spb'/fn;path.parent.mkdir(parents=True,exist_ok=True)
                path.write_text('{}\n')
                self.assertNotEqual(m._response_fingerprint('moscow',7,None),original)
                path.unlink()
        self.assertNotEqual(m._response_fingerprint('moscow',14,None),original)
        self.assertNotEqual(m._response_fingerprint('spb',7,None),original)
        class Tomorrow(datetime):
            @classmethod
            def now(cls,tz=None):return datetime.now(tz)+timedelta(days=1)
        with patch.object(m,'datetime',Tomorrow):
            self.assertNotEqual(m._response_fingerprint('moscow',7,None),original)
        self.assertNotEqual(m._response_fingerprint('engels',7,'historical_only'),m._response_fingerprint('engels',7,'live'))
        with patch.dict(os.environ, {'GEOESTATE_ENABLE_ENGELS':'0'}):
            response=self.client.get('/api/v1/market-analytics',params={'city':'engels','period':7})
            self.assertEqual(response.status_code,503)
    def test_monitoring_changes_visible_without_catalog_update(self):
        before=self.get()
        path=self.root/'monitoring/runs.jsonl';path.parent.mkdir()
        path.write_text(json.dumps({'run':'cycle','finished_at':datetime.now(timezone.utc).isoformat(),
                                   'collection':[{'city':'moscow','status':'completed','success':12}],
                                   'actuality':[{'city':'moscow','checked':84}]})+'\n')
        after=self.get()
        self.assertNotEqual(before['end'],after['end'])
        self.assertEqual(after['cities'][0]['monitoring']['new_cards'],12)
        self.assertEqual(after['cities'][0]['series'][-1]['count'],0)
    def test_geography_invalidates_index_and_response(self):
        base=self.root.parent/'boundaries';base.mkdir()
        for city in m.LEGACY_CITIES:
            (base/f'{city}.geojson').write_bytes((districts.ROOT/f'{city}.geojson').read_bytes())
        with patch.object(districts,'ROOT',base):
            self.get()
            original=m._cache['moscow'][1]
            p=base/'moscow.geojson'
            p.write_text(p.read_text()+'\n')
            self.get()
            self.assertIsNot(m._cache['moscow'][1],original)
        m.quality.district_index.cache_clear()
    def test_no_persistence_when_source_changes_or_unavailable(self):
        orig=m._calculate_market_analytics
        def producer(*args):
            result=orig(*args);self.csv.write_text(self.csv.read_text()+'\n')
            return result
        with patch.object(m,'_calculate_market_analytics',side_effect=producer):
            self.get()
        loc=cache.location(self.root,'moscow',7,None)
        self.assertFalse(loc[0].exists())
        with patch.object(m,'_calculate_market_analytics',return_value={'cities':[{'city':'moscow','available':False}]}):
            self.get()
        self.assertFalse(loc[0].exists())
    def test_corruption_and_private_permissions_recompute(self):
        self.get();path,_=cache.location(self.root,'moscow',7,None)
        path.write_text('broken')
        self.get()
        self.assertIsNotNone(cache.read(path,m._response_fingerprint('moscow',7,None)))
        path.chmod(0o644)
        with patch.object(m,'_calculate_market_analytics',wraps=m._calculate_market_analytics) as call:
            self.get()
            call.assert_called_once()
        self.assertEqual(path.stat().st_mode & 0o777,0o600)
    def test_fixed_slots_and_same_key_concurrency(self):
        self.cache.mkdir(mode=0o700,exist_ok=True)
        calls=[]
        path=cache.location(self.root,'moscow',7,None)
        def run():
            return cache.exact_response(path,lambda:'mock-signature',lambda:(calls.append(1) or {'x':1}),lambda _:True)
        with ThreadPoolExecutor(5) as pool:
            self.assertEqual(list(pool.map(lambda _:run(), range(10))),[{'x':1}]*10)
        self.assertEqual(calls,[1])
        for city in ('moscow','spb','saratov','engels'):
            for period in range(7,91):
                filename,slot=cache.location(self.root,city,period,None)
                cache.write(filename,str(period),{'x':period},lambda:str(period))
        self.assertLessEqual(len(list(self.cache.glob('response-*.json'))),cache.SLOTS)
