import os
from concurrent.futures import ThreadPoolExecutor
import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from ml_service.api import market_analytics as analytics, radar_readonly as radar, research_evidence as evidence


class MarketAnalyticsTests(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory();self.addCleanup(tmp.cleanup)
        folder=Path(tmp.name)
        self.data=folder/'data';self.reports=folder/'reports';self.reports.mkdir()
        for module, name, value in ((analytics,'ROOT',self.data),(analytics,'_cache',{}),(radar,'ROOT',self.data),
                                    (radar,'_saved_cache',{key:{} for key in analytics.BBOX}),(evidence,'ARTIFACTS',self.reports)):
            p=patch.object(module,name,value);p.start();self.addCleanup(p.stop)
        app=FastAPI()
        for module in (analytics, radar, evidence): app.include_router(module.router)
        self.client=TestClient(app)

    def entries(self,city,rows):
        path=self.data/'processed'/city;path.mkdir(parents=True,exist_ok=True)
        with (path/'enriched_listings.csv').open('w',newline='') as file:
            writer=csv.writer(file)
            writer.writerow(('source','offer_id','area_total','is_share','latitude','longitude','first_seen_at','parsed_at','last_checked_at','closed_at','is_closed','price'))
            writer.writerows(rows)

    def logs(self,city,events):
        path=self.data/'raw'/city;path.mkdir(parents=True,exist_ok=True)
        (path/'actuality_state.jsonl').write_text('\n'.join(json.dumps(dict(city=city,source='yandex',offer_id=str(i),last_checked_at=stamp,price=price,is_closed=closed))
                for i,stamp,price,closed in events)+'\n')

    def market(self,city='moscow',expected=200):
        response=self.client.get('/api/v1/market-analytics',params={'city':city,'period':7})
        self.assertEqual(response.status_code,expected,response.text);return response.json()

    def test_calendar_window_coverage_and_paired_denominator(self):
        snapshot='2026-12-03T22:30:00Z'  # 4 December in Moscow, not December 3 UTC.
        self.entries('moscow',[('yandex',i,50,0,55.74,37.48,snapshot,snapshot,snapshot,'',0,price) for i,price in ((1,8e6),(2,9e6),(3,7e6))])
        self.entries('spb',[('yandex',1,50,0,59.94,30.34,'2026-12-06T09:00:00Z','2026-12-06T09:00:00Z','','',0,5e6)])
        self.logs('moscow',[(1,'2026-12-08T10:00:00Z',7e6,0),(1,'2026-12-08T14:00:00Z',6e6,0),
                             (2,'2026-12-08T10:00:00Z',9e6,0),(3,'2026-12-10T12:00:00Z',None,1)])
        result=self.market();self.assertEqual((result['start'],result['end']),('2026-12-04','2026-12-10'))
        moscow,spb,saratov=result['cities'];daily={row['day']:row for row in moscow['series']}
        self.assertEqual(daily['2026-12-04']['count'],3)
        self.assertEqual(daily['2026-12-08']['count'],2)
        self.assertIsNone(daily['2026-12-08']['median_ppm2'])
        self.assertIsNone(daily['2026-12-05']['withdrawn'])
        self.assertEqual((moscow['appeared'],moscow['withdrawn'],moscow['paired_count'],moscow['decreased_count']), (3,1,2,1))
        self.assertEqual(moscow['decrease_pct'],50)
        self.assertEqual(moscow['median_decrease_pct'],25)
        self.assertEqual([row['day'] for row in spb['series']],list(daily))
        self.assertFalse(saratov['available'])
        self.assertEqual(result['selected']['distribution_count'],2)
        self.assertEqual(sum(bucket['count'] for bucket in result['selected']['distribution']),2)

    def test_explicit_transition_after_reappearance(self):
        initial='2026-11-20T12:00:00Z';self.entries('moscow',[('yandex',1,50,0,55.74,37.48,initial,initial,'','',0,8e6)])
        self.logs('moscow',[(1,'2026-11-27T09:00:00Z',None,1),(1,'2026-12-06T09:00:00Z',None,1),
                             (1,'2026-12-07T09:00:00Z',8e6,0),(1,'2026-12-08T09:00:00Z',None,1),(1,'2026-12-10T09:00:00Z',None,1)])
        out=self.market()['cities'][0];series={item['day']:item for item in out['series']}
        self.assertEqual(out['withdrawn'],1)
        self.assertEqual((series['2026-12-06']['withdrawn'],series['2026-12-08']['withdrawn'],series['2026-12-10']['withdrawn']),(0,1,0))
        self.assertIsNone(out['decrease_pct'])

    def test_local_tracking_for_offer_outside_radar_shortlist(self):
        initial='2026-11-20T13:00:00Z';self.entries('moscow',[('yandex',1,50,0,55.74,37.48,initial,initial,'','',0,8e6)])
        self.logs('moscow',[(1,'2026-12-06T12:00:00Z',7e6,0),(1,'2026-12-09T12:00:00Z',None,1)])
        response=self.client.get('/api/v1/offer-radar/observations',params=[('city','moscow'),('offers','yandex:1'),('offers','avito:1')]);self.assertEqual(response.status_code,200,response.text)
        [result]=response.json()['items'];self.assertEqual((result['source'],result['offer_id'],result['latest_price'],result['status']),('yandex','1',7e6,'withdrawn'))
        self.assertEqual(result['price_observed_at'][:10],'2026-12-06')
        self.assertEqual(result['last_recheck_at'][:10],'2026-12-09')
        overflow=self.client.get('/api/v1/offer-radar/observations',params=[('city','moscow'),*[('offers',f'yandex:{i}') for i in range(1,52)]])
        self.assertEqual(overflow.status_code,422)

    def test_evidence_has_no_city_fallback_and_no_dates_created(self):
        artifact={'trained_city':'moscow','validation_strategy':'5 splits, H3 Res 6','target':'log_price_per_m2','n_samples':80,
                  'spatial_cross_validation_results':{'CatBoost_Quick':{'MAE_mean':1000,'MAPE_mean_pct':5.3,'R2_mean':.7}}}
        for city in ('moscow','spb'):
            (self.reports/f'evaluation_metrics_{city}.json').write_text(json.dumps(artifact))
        response=self.client.get('/api/v1/research-evidence').json();moscow,spb,saratov=response['cities']
        self.assertTrue(moscow['available']);self.assertEqual(moscow['methods'][0]['mae'],1000)
        self.assertIsNone(moscow['methods'][0]['rmse']);self.assertIsNone(moscow['period_start'])
        self.assertFalse(spb['available']);self.assertFalse(saratov['available'])
        self.market(expected=503)

    def log(self, folder='raw', filename='actuality_state.jsonl'):
        path = self.data / folder / 'moscow' / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def append(self, path, *rows):
        with path.open('a', encoding='utf-8') as stream:
            for offer, price, closed, day in rows:
                stream.write(json.dumps(dict(city='moscow', source='yandex', offer_id=str(offer),
                    checked_at=f'2026-12-{day:02d}T12:00:00Z', price=price, is_closed=closed)) + '\n')

    def baseline(self):
        self.entries('moscow', [('yandex', i, 50, 0, 55.74, 37.48, '',
            '2026-12-01T10:00:00Z', '', '', 0, price) for i, price in ((1, 8e6), (2, 9e6), (3, 10e6))])
        raw, prices = self.log(), self.log('processed', 'price_history.jsonl')
        self.append(raw, (1, 7e6, False, 4), (2, None, True, 6), (3, 10e6, False, 9))
        self.append(prices, (1, 8e6, False, 3), (2, 9e6, False, 3))
        return raw, prices

    def body(self, days=30):
        response = self.client.get('/api/v1/market-analytics', params={'city':'moscow','period':days})
        self.assertEqual(response.status_code, 200, response.text)
        return response.content

    def test_append_tails_are_exact_without_mutating_previous_published_index(self):
        raw, prices = self.baseline()
        self.body()
        original = analytics._load('moscow')
        before = {key: obj.events.copy() for key, obj in original.offers.items()}
        # Earlier log can conflict with later log (latest day rolls back).
        self.append(prices, (3, 9e6, False, 9), (1, 7e6, False, 4), (2, 7e6, False, 5))
        self.append(raw, (1, 6e6, False, 8), (2, None, None, 9))
        with patch.object(analytics, 'MarketAnalytics', side_effect=AssertionError('reparsed CSV')):
            fast = [self.body(n) for n in (7, 30, 90)]
        updated = analytics._load('moscow')
        self.assertIsNot(updated, original)
        self.assertEqual(before, {key: obj.events for key, obj in original.offers.items()})
        self.assertEqual(json.loads(fast[0])['end'], '2026-12-08')
        analytics._cache.clear()
        self.assertEqual(fast, [self.body(n) for n in (7, 30, 90)])

    def test_truncate_replace_and_rewrite_plus_append_do_not_reuse_prior_state(self):
        raw, _ = self.baseline()
        self.body()
        constructor = analytics.MarketAnalytics
        with patch.object(analytics, 'MarketAnalytics', wraps=constructor) as full:
            # Inode unchanged and larger, but previous bytes changed.
            raw.write_bytes(raw.read_bytes().replace(b'7000000', b'6000000'))
            self.append(raw, (2, None, True, 8))
            self.body()
            self.assertEqual(full.call_count, 1)
            raw.write_bytes(b'')
            self.body()
            self.assertEqual(full.call_count, 2)
            fresh = raw.with_suffix('.tmp')
            self.append(fresh, (2, 9e6, False, 11))
            fresh.replace(raw)
            self.assertEqual(json.loads(self.body())['end'], '2026-12-11')
            self.assertEqual(full.call_count, 3)

    def test_partial_tail_and_new_collection_require_replay(self):
        raw, _ = self.baseline()
        self.body()
        with raw.open('ab') as stream:
            stream.write(b'{"source":"yandex","offer_id":"1",')
        self.body()  # No appended complete event.
        with raw.open('ab') as stream:
            stream.write(b'"checked_at":"2026-12-13T10:00:00Z","is_closed":false,"price":7000000}\n')
        self.assertEqual(json.loads(self.body())['end'], '2026-12-13')
        self.entries('moscow', [('yandex', 2, 50, 0, 55.74, 37.48, '',
            '2026-12-02T10:00:00Z', '', '', 0, 8e6)])
        self.assertEqual(json.loads(self.body())['end'], '2026-12-06')

    def test_mid_read_changes_retry_without_publishing_partial_update(self):
        raw, _ = self.baseline()
        self.body()
        self.append(raw, (3, 11e6, False, 11))
        implementation = analytics._log_tail
        calls = 0

        def race(*args):
            nonlocal calls
            calls += 1
            result = implementation(*args)
            if calls == 1:
                self.append(raw, (3, 12e6, False, 12))
            return result

        with patch.object(analytics, '_log_tail', side_effect=race):
            current = self.body()
        self.assertEqual(calls, 2)
        self.assertEqual(json.loads(current)['end'], '2026-12-12')
        analytics._cache.clear()
        self.assertEqual(current, self.body())

    def enable_disk(self):
        cache = self.data.parent / 'analytics-cache'
        p = patch.dict(os.environ, {'GEOESTATE_ANALYTICS_CACHE_DIR': str(cache)})
        p.start()
        self.addCleanup(p.stop)
        return cache

    def test_disk_snapshot_restores_and_advances_complete_append_on_restart(self):
        self.enable_disk()
        raw, prices = self.baseline()
        expected = [self.body(n) for n in (7, 30, 90)]
        f = analytics.analytics_snapshot.cache_file('moscow', self.data)
        self.assertEqual(f.stat().st_mode & 0o777, 0o600)
        stamp = f.stat().st_mtime_ns
        analytics._cache.clear()
        with patch.object(analytics.MarketAnalytics, '__init__', side_effect=AssertionError('reparsed CSV')) as full:
            self.assertEqual(expected, [self.body(n) for n in (7, 30, 90)])
            full.assert_not_called()
        self.append(raw, (1, 6e6, False, 14))
        self.append(prices, (3, 8e6, False, 9))
        analytics._cache.clear()
        with patch.object(analytics.MarketAnalytics, '__init__', side_effect=AssertionError('reparsed CSV')) as full:
            fast = [self.body(n) for n in (7, 30, 90)]
            full.assert_not_called()
        self.assertEqual(stamp, f.stat().st_mtime_ns)
        analytics._cache.clear()
        with patch.dict(os.environ, {'GEOESTATE_ANALYTICS_CACHE_DIR': ''}):
            self.assertEqual(fast, [self.body(n) for n in (7, 30, 90)])
            self.assertEqual(json.loads(fast[0])['end'], '2026-12-14')

    def test_disk_snapshot_falls_back_on_corruption_rewrite_or_csv_replace(self):
        self.enable_disk()
        raw, _ = self.baseline()
        expected = self.body()
        f = analytics.analytics_snapshot.cache_file('moscow', self.data)
        for corruption in ('truncate', 'digest', 'version', 'symlink', 'permissions',
                           'same_inode_log_rewrite', 'replaced_log', 'partial_tail', 'csv_replace'):
            with self.subTest(corruption=corruption):
                current = f.read_bytes()
                if corruption == 'truncate':
                    f.write_bytes(current[:-5])
                elif corruption == 'digest':
                    f.write_bytes(b'0' + current[1:])
                elif corruption == 'version':
                    snap = analytics.analytics_snapshot
                    with patch.object(snap, 'algorithm', return_value='obsolete'):
                        analytics._cache.clear()
                        self.body()
                elif corruption == 'symlink':
                    target = f.with_suffix('.other')
                    f.rename(target)
                    f.symlink_to(target)
                elif corruption == 'permissions':
                    f.chmod(0o644)
                elif corruption == 'same_inode_log_rewrite':
                    raw.write_bytes(raw.read_bytes().replace(b'7000000', b'6000000'))
                    self.append(raw, (1, 6e6, False, 10))
                elif corruption == 'replaced_log':
                    fresh = raw.with_suffix('.other')
                    self.append(fresh, (2, 9e6, False, 11))
                    fresh.replace(raw)
                elif corruption == 'partial_tail':
                    with raw.open('ab') as stream:
                        stream.write(b'{"source":"yandex","offer_id":"1",')
                elif corruption == 'csv_replace':
                    self.entries('moscow', [('yandex', 2, 50, 0, 55.74, 37.48, '',
                        '2026-12-02T10:00:00Z', '', '', 0, 8e6)])
                analytics._cache.clear()
                with patch.object(analytics, "MarketAnalytics", wraps=analytics.MarketAnalytics) as full:
                    actual = self.body()
                    full.assert_called_once()
                if corruption in ('truncate', 'digest', 'version', 'symlink', 'permissions'):
                    self.assertEqual(expected, actual)

    def test_disk_snapshot_atomic_readers_and_writers(self):
        cache = self.enable_disk()
        snap = analytics.analytics_snapshot
        f = cache / 'moscow.index'
        variants = [(str(i), [[str(i), j] for j in range(2200)]) for i in range(4)]
        snap.store(f, *variants[0], lambda: True)

        def read():
            state = snap.restore(f, lambda header, chunks: (header, [row for chunk in chunks for row in chunk]))
            self.assertIn(state, variants)

        def write(state):
            snap.store(f, *state, lambda: True)
            read()

        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(write, variant) for variant in variants for _ in range(2)]
            futures += [pool.submit(read) for _ in range(16)]
            for future in futures:
                future.result()
        self.assertEqual(list(cache.iterdir()), [f])
        snap.store(f, 'wrong epoch', [], lambda: False)
        read()

    def test_disk_snapshot_is_opt_in_and_refuses_data_root(self):
        for setting in ('', str(self.data / 'cache'), 'relative'):
            with patch.dict(os.environ, {'GEOESTATE_ANALYTICS_CACHE_DIR': setting}):
                self.assertIsNone(analytics.analytics_snapshot.cache_file('moscow', self.data))
