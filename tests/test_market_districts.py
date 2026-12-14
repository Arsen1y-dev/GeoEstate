import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from ml_service.api import district_snapshot as snapshot, market_analytics, market_districts as districts, valuation_catalog
from ml_service.api.market_districts import DistrictObservations, boundaries, router
from ml_service.api.market_map import Filters


def offer(x=1, rooms=2, area=50, share=False):
    return SimpleNamespace(longitude=x, latitude=1, area_total=area, rooms=rooms, is_share=share)


def make_events(*entries):
    return SimpleNamespace(events={f"{day}T08:00:00+00:00": (price, status) for day,price,status in entries})


class DistrictTests(unittest.TestCase):
    def setUp(self):
        self.by_id = {
            ('yandex','1'):offer(), ('avito','1'):offer(), ('cian','2'):offer(),
            ('yandex','old'):offer(), ('yandex','area'):offer(rooms=3,area=40),
            ('yandex','two-ended'):offer(x=2), ('yandex','unknown'):offer(x=3),
            ('yandex','share'):offer(share=True),
        }
        def history(previous, current, status='observed'):
            return make_events(('2026-12-07',previous,'observed'), ('2026-12-11',current,'observed'),
                ('2026-12-12', None if status == 'withdrawn' else current,status))
        self.history=SimpleNamespace(last_day=date(2026,12,12),offers={
            ('yandex','1'):history(10_000_000,9_000_000),
            ('avito','1'):history(12_000_000,12_000_000,'withdrawn'),
            ('cian','2'):history(10_000_000,11_000_000),
            ('yandex','old'):make_events(('2026-11-28',2_000_000,'observed')),
            ('yandex','area'):history(22_000_000,23_000_000),
            ('yandex','two-ended'):history(9_000_000,8_000_000),
            ('yandex','unknown'):history(9_000_000,8_000_000),
            ('yandex','share'):history(3_000_000,2_000_000),
        })
        shape=SimpleNamespace(locate=lambda x,y:{1:'A',2:'B'}.get(x),ids=['A','B','unobserved'])
        self.projection = DistrictObservations('moscow',shape,SimpleNamespace(by_id=self.by_id),self.history)

    def test_denominators_identifiers_and_period(self):
        x=self.projection.report(Filters('moscow',8,'all',rooms=2),7)
        a,b,empty=x['districts']
        # One source-local ID can appear on both Yandex and Avito; distinct pairs both count.
        self.assertEqual((a['listings_count'],a['paired_count'],a['median_price_per_m2'],a['change_pct']),
                         (3,3,220000,0))
        self.assertEqual(x['period_start'],'2026-12-06')
        self.assertEqual(x['period_end'],'2026-12-12')
        # A real unchanged median can be 0%. Missing or weak samples never impersonate 0.
        self.assertEqual((b['listings_count'],b['paired_count'],b['median_price_per_m2'],b['change_pct']),
                         (1,1,None,None))
        self.assertEqual((empty['listings_count'],empty['observed_at'],empty['median_price_per_m2'],empty['change_pct']),
                         (0,None,None,None))
        self.assertEqual(x['listings_count'],4)

    def test_latest_observed_price_and_status_with_shared_filters(self):
        x=self.projection.report(Filters('moscow',9,'closed',min_price=11_999_999,max_price=12_000_000,rooms=2),7)
        a,b,_=x['districts']
        self.assertEqual((a['listings_count'],b['listings_count']),(1,0))
        self.assertEqual(a['observed_at'],'2026-12-11T08:00:00+00:00')  # not the withdrawal date
        y=self.projection.report(Filters('moscow',8,'active',rooms=2),7)
        self.assertEqual(y['districts'][0]['listings_count'],2)
        self.assertEqual(y['period_start'],x['period_start'])
        self.assertEqual(y['period_end'],x['period_end'])
        q=self.projection.report(Filters('moscow',8,'all',min_area=45,rooms=2),7)
        self.assertEqual(q['listings_count'],4)
        later=self.projection.report(Filters('moscow',8,'all',rooms=2),30)
        self.assertEqual(later['districts'][0]['listings_count'],4)
        self.assertEqual(later['districts'][0]['paired_count'],3)

    def test_each_of_156_representative_points_is_in_its_own_geometry(self):
        for city,n in {'moscow':132,'spb':18,'saratov':6}.items():
            layer=boundaries(city)
            self.assertEqual(len(layer.ids),n)
            for feature in layer.payload['features']:
                lat,lon=feature['properties']['point']
                self.assertEqual(layer.locate(lon,lat),feature['id'])
        self.assertIsNone(boundaries('saratov').locate(0,0))

    def test_read_only_api_errors_are_not_empty_observations(self):
        app=FastAPI();app.include_router(router);client=TestClient(app)
        with patch.multiple(districts, _indexes={}, _analytics=lambda city: None), \
                patch.dict(os.environ, {'GEOESTATE_DISTRICT_CACHE_DIR': ''}):
            data=client.get('/api/v1/market-map/districts?city=spb')
            self.assertEqual(data.status_code,503)
        self.assertEqual(client.get('/api/v1/market-map/districts?city=spb&min_area=90&max_area=25').status_code,422)
        self.assertEqual(client.get('/api/v1/market-map/district-boundaries?city=unknown').status_code,422)
        self.assertEqual(client.post('/api/v1/market-map/districts?city=spb').status_code,405)


class DistrictIndexTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name)
        root = home / 'data'
        self.data = root / 'processed/saratov/enriched_listings.csv'
        self.data.parent.mkdir(parents=True)
        self.logs = self.data.with_name('price_history.jsonl')
        self.geometry = home / 'saratov.geojson'
        self.geometry.write_bytes((districts.ROOT / 'saratov.geojson').read_bytes())
        lat, lon = json.loads(self.geometry.read_text())['features'][0]['properties']['point']
        self.data.write_text(
            'url,source,offer_id,address,latitude,longitude,rooms,area_total,is_closed,price,parsed_at\n' +
            ''.join(f'https://realty.yandex.ru/offer/{i}/,yandex,{i},Secret,{lat},{lon},2,50,0,5000000,2026-12-01T22:00:00Z\n'
                    for i in range(1, 4)))
        for module in (market_analytics, valuation_catalog):
            self.enterContext(patch.multiple(module, ROOT=root, _cache={}))
        self.enterContext(patch.multiple(districts, DATA_ROOT=root, ROOT=home, _indexes={}))
        self.enterContext(patch.dict(os.environ, {'GEOESTATE_DISTRICT_CACHE_DIR': str(home / 'cache')}))
        self.index = snapshot.cache_file('saratov', root)
        self.params = Filters('saratov', 8, 'all')

    def body(self):
        return districts.district_stats(self.params, 7).body

    def test_byte_equivalence_privacy_and_read_only_fallback(self):
        source = self.data.read_bytes()
        first = self.body()
        self.assertEqual(json.loads(first)['listings_count'], 3)
        self.assertNotIn(b'Secret', self.index.read_bytes())
        self.assertNotIn(b'yandex', self.index.read_bytes())
        districts._indexes.clear()
        with patch.object(districts, '_analytics', side_effect=AssertionError('unexpected full read')):
            self.assertEqual(self.body(), first)
        districts._indexes.clear()
        with patch.dict(os.environ, {'GEOESTATE_DISTRICT_CACHE_DIR': str(self.index)}):
            self.assertEqual(self.body(), first)  # cache directory is actually a file
        self.assertEqual(self.data.read_bytes(), source)

    def test_same_size_edit_and_optional_log_invalidate_even_with_mtime_restored(self):
        first = self.body()
        stat = self.data.stat()
        self.data.write_bytes(self.data.read_bytes().replace(b'5000000', b'6000000'))
        os.utime(self.data, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        updated = self.body()
        self.assertNotEqual(first, updated)
        self.assertIn(b'120000.0', updated)
        self.logs.write_text('{"source":"yandex","offer_id":"1","is_closed":false,'
                             '"checked_at":"2026-12-09T12:00:00Z","price":6100000}\n')
        self.assertEqual(json.loads(self.body())['listings_count'], 1)
        self.logs.unlink()
        self.assertEqual(self.body(), updated)
        self.data.unlink()
        with self.assertRaises(HTTPException) as unavailable:
            self.body()
        self.assertEqual(unavailable.exception.status_code, 503)

    def test_corruption_geometry_version_and_format_are_not_hits(self):
        first = self.body()
        with patch.object(districts, '_analytics', wraps=districts._analytics) as fallback:
            self.index.write_bytes(self.index.read_bytes()[:-1])
            districts._indexes.clear()
            self.assertEqual(self.body(), first)
            self.geometry.write_bytes(self.geometry.read_bytes() + b'\n')
            self.assertEqual(self.body(), first)
            version = self.index.read_bytes()[:32]
            snapshot.store(self.index, version, {'end': '2026-12-02', 'rows': {'unknown': []}})
            districts._indexes.clear()
            self.assertEqual(self.body(), first)
            districts._indexes.clear()
            with patch.object(snapshot, 'SCHEMA', b'next'):
                self.assertEqual(self.body(), first)
            self.assertEqual(fallback.call_count, 4)

    def test_concurrent_first_reads_and_source_changes_during_build(self):
        read = districts._analytics
        def replace_once(city):
            result = read(city)
            if b'5000000' in self.data.read_bytes():
                self.data.write_bytes(self.data.read_bytes().replace(b'5000000', b'7000000'))
            return result
        with patch.object(districts, '_analytics', side_effect=replace_once) as fallback:
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda _: self.body(), range(8)))
            self.assertEqual(fallback.call_count, 2)
        self.assertEqual(len(set(results)), 1)
        self.assertIn(b'140000.0', results[0])
        self.assertEqual(list(self.index.parent.iterdir()), [self.index])
