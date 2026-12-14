import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from h3 import latlng_to_cell

from ml_service.api import market_map, valuation_catalog


class MarketMapTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        for module in (market_map, valuation_catalog):
            patcher = patch.object(module, 'ROOT', folder)
            patcher.start()
            self.addCleanup(patcher.stop)
            cache = patch.object(module, '_cache', {})
            cache.start()
            self.addCleanup(cache.stop)
        processed = folder / 'processed' / 'moscow'
        raw = folder / 'raw' / 'moscow'
        processed.mkdir(parents=True)
        raw.mkdir(parents=True)
        self.lat, self.lon = 55.75, 37.61
        self.cell = latlng_to_cell(self.lat, self.lon, 8)
        with (processed / 'enriched_listings.csv').open('w', newline='') as file:
            writer = csv.writer(file)
            writer.writerow(('url','address','latitude','longitude','is_closed','last_checked_at','price','rooms','area_total','floor','is_share'))
            for i, (price, rooms, area, closed, share) in enumerate(((8e6, 0, 40, 0, 0), (12e6, 2, 60, 0, 0), (14e6, 2, 60, 0, 0), (15e6, 2, 60, 0, 0), (18e6, 3, 60, 1, 0), (2e6, 2, 50, 0, 1)), 1):
                writer.writerow((f'https://realty.yandex.ru/offer/{i}', f'Улица Тестовая, {i}', self.lat, self.lon, closed, '2026-12-10T00:00:00Z', price, rooms, area, 2, share))
        with (raw / 'price_history.jsonl').open('w') as file:
            def row(i, stamp, price, closed=0, source='yandex'):
                file.write(json.dumps(dict(source=source, offer_id=str(i), checked_at=f'2026-12-{stamp:02d}T00:00:00Z', price=price, is_closed=closed)) + '\n')
            for i, initial, final in [(2, 10e6, 12e6), (4, 20e6, 15e6)]:
                row(i, 3, initial)
                row(i, 10, final)
            row(1, 9, 6e6)  # Too little time between the two observations.
            row(5, 3, 20e6)
            row(5, 10, 18e6, 1)  # Withdrawn is not an ending asking price.
            row(2, 3, 3e6, source='avito')  # Same number, but not the same marketplace.
        # A regular check can confirm the same price without writing a price-change event.
        with (processed / 'actuality_state.jsonl').open('w') as file:
            for i, stamp, price in ((3, 3, 14e6), (3, 10, 14e6)):
                file.write(json.dumps(dict(city='moscow', source='yandex', offer_id=str(i),
                    last_checked_at=f'2026-12-{stamp:02d}T00:00:00Z', price=price, is_closed=0)) + '\n')
        fixture = FastAPI()
        fixture.include_router(market_map.router)
        self.client = TestClient(fixture)

    def get(self, endpoint, expected=200, **filters):
        response = self.client.get('/api/v1/market-map/' + endpoint, params={'city':'moscow','resolution':8, **filters})
        self.assertEqual(response.status_code, expected, response.text)
        return response.json()

    def test_map_and_visible_listings_match_price_area_rooms(self):
        filters = dict(min_price=13e6, max_price=17e6, min_area=55, max_area=65, rooms=2)
        layers = self.get('layers', **filters)
        p = layers['features'][0]['properties']
        self.assertEqual(p['listings_count'], 2)
        self.assertAlmostEqual(p['median_price_per_m2'], (14e6 + 15e6)/120)
        area = self.get('areas/' + self.cell, **filters, limit=1, offset=1)
        self.assertEqual(area['total'], p['listings_count'])
        self.assertEqual(len(area['items']), 1)
        self.assertEqual(area['items'][0]['status'], 'observed')
        self.assertEqual(area['items'][0]['area_total'], 60)

    def test_observed_paired_window_with_sample_suppression(self):
        all_layers = self.get('layers', period=7)
        self.assertEqual(all_layers['period_start'][:10], '2026-12-03')
        self.assertEqual(all_layers['period_end'][:10], '2026-12-10')
        p = all_layers['features'][0]['properties']
        self.assertEqual(p['paired_count'], 3)
        self.assertEqual(p['change_pct'], 0)
        self.assertEqual(p['listings_count'], 5)
        q = self.get('layers', period=30)['features'][0]['properties']
        self.assertEqual(q['paired_count'], 0)
        self.assertIsNone(q['change_pct'])
        small = self.get('layers', period=7, min_price=13e6)['features'][0]['properties']
        self.assertEqual(small['paired_count'], 2)
        self.assertIsNone(small['change_pct'])

    def test_no_pair_from_same_calendar_date_or_outside_window(self):
        from datetime import datetime, timezone
        start = datetime(2026, 12, 3, tzinfo=timezone.utc)
        end = datetime(2026, 12, 10, tzinfo=timezone.utc)
        local = market_map._market('moscow')
        entry = local.cells[8][self.cell][0]
        key = (entry.source, entry.offer_id)
        earlier = datetime(2026, 12, 2, tzinfo=timezone.utc)
        morning = datetime(2026, 12, 9, 0, tzinfo=timezone.utc)
        evening = datetime(2026, 12, 9, 23, tzinfo=timezone.utc)
        self.assertEqual(market_map._paired_changes([entry], {key: ((earlier, 1), (morning, 2), (evening, 3))}, start, end), [])

    def test_coverage_slice_and_missing(self):
        studios = self.get('layers', rooms=0)
        self.assertEqual(studios['features'][0]['properties']['listings_count'], 1)
        self.assertEqual(self.get('layers', slice='closed')['listings_count'], 1)
        self.assertEqual(self.get('layers', max_area=20)['features'], [])
        self.assertEqual(self.get('layers', min_listings=10)['listings_count'], 0)
        self.get('layers', 422, min_price=16e6, max_price=12e6)
        self.get('areas/not-a-cell', 422)
        self.get('layers', 503, city='spb')
