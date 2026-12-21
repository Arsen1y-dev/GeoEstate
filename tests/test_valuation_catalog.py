import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from ml_service.api import main, valuation_catalog as catalog


SAMPLE = {
    'address': 'Москва, Тестовая улица, 12', 'latitude': '55.7501', 'longitude': '37.6100',
    'area_total': '45', 'rooms': '2', 'floor': '4', 'building_year': '2001', 'floors_total': '9',
    'building_type': 'кирпичный', 'is_share': '0', 'is_closed': '0', 'price': '6800000',
    'last_checked_at': '2026-12-01T10:00:00+00:00',
}


def row(oid, **overrides):
    return {**SAMPLE, 'url': f'https://realty.yandex.ru/offer/{oid}/', **overrides}


class ValuationCatalogTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.client = TestClient(main.app)
        self.root_patch = patch.object(catalog, 'ROOT', self.root)
        self.cache_patch = patch.object(catalog, '_cache', {})
        self.root_patch.start()
        self.cache_patch.start()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.root_patch.stop)
        self.addCleanup(self.cache_patch.stop)

    def write(self, city, rows):
        p = self.root / 'processed' / city / 'enriched_listings.csv'
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open('w') as f:
            writer = csv.DictWriter(f, fieldnames=sorted({k for row in rows for k in row}))
            writer.writeheader()
            writer.writerows(rows)
        return p.parent

    def request(self, route, **params):
        return self.client.get('/api/v1/valuation-catalog/' + route, params={'city': 'moscow', **params})

    def test_house_facts_only_when_unambiguous_and_address_exact(self):
        self.write('moscow', [row(100), row(101, building_year='2003', floors_total='9')])
        self.assertEqual(self.request('building', address='Москва, Тестовая улица, 12').json(), {'floors_total': 9, 'building_type': 'brick'})
        self.assertEqual(self.request('building', address='Москва, Тестовая улица, 12с1').json(), {})

    def test_local_import_cross_city_and_latest_observation(self):
        p = self.write('spb', [row(200, address='Санкт-Петербург, Тестовая улица, 12', latitude='59.9343', longitude='30.3351', rooms='0')])
        (p / 'actuality_state.jsonl').write_text(json.dumps({'offer_id': '200', 'source': 'yandex',
            'is_closed': True, 'price': 5500000, 'last_checked_at': '2026-12-04T10:00:00+00:00'}) + '\n')
        r = self.request('listing', url='https://realty.yandex.ru/offer/200/?from=ignored')
        self.assertEqual(r.status_code, 200)
        obj = r.json()
        self.assertEqual((obj['city'], obj['price'], obj['status'], obj['rooms'], obj['observed_at']),
            ('spb', 5500000, 'withdrawn', 0, '2026-12-04T10:00:00+00:00'))
        self.assertEqual(obj['url'], 'https://realty.yandex.ru/offer/200/')

    def test_link_not_recognized_or_missing_data(self):
        self.assertEqual(self.request('listing', url='https://example.com/not-a-listing').status_code, 422)
        self.assertEqual(self.request('listing', url='https://realty.yandex.ru/offer/999/').status_code, 503)
        for city in ('moscow','spb','saratov'):
            self.write(city, [row(100)])
        self.assertEqual(self.request('listing', url='https://realty.yandex.ru/offer/999/').status_code, 404)

    def test_nearby_excludes_source_crosspost_stale_closed_shares_and_distant(self):
        self.write('moscow', [row(101), row(102, url='https://www.avito.ru/moskva/kvartiry/flat_102'),
            row(103, address='Москва, Тестовая улица, 13', latitude='55.7508', area_total='46'),
            row(104, address='Москва, Тестовая улица, 14', is_closed='1'),
            row(105, address='Москва, Тестовая улица, 15', is_share='1'),
            row(106, address='Москва, Тестовая улица, 16', latitude='55.95'),
            row(107, address='Москва, Тестовая улица, 17', last_checked_at=''),
            row(108, address='Москва, Тестовая улица, 18', rooms='1')])
        r = self.request('nearby', latitude='55.7501', longitude='37.6100', area='45', rooms='2', exclude_id='101', exclude_source='yandex')
        self.assertEqual(r.status_code, 200)
        self.assertEqual([x['offer_id'] for x in r.json()['items']], ['103'])
        self.assertEqual(r.json()['items'][0]['observed_at'], SAMPLE['last_checked_at'])
        self.assertGreater(r.json()['items'][0]['distance_km'], 0)

    def test_nearby_lists_the_five_closest_matching_apartments(self):
        rows = [row(i, address=f'Москва, Тестовая улица, {i}', latitude=f'{55.75 + distance:.5f}', area_total=str(area))
                for i, distance, area in [(101, .006, 45), (102, .001, 52), (103, .002, 45), (104, .003, 45),
                                          (105, .004, 45), (106, .005, 45), (107, .0001, 80)]]
        self.write('moscow', rows)
        response = self.request('nearby', latitude='55.75000', longitude='37.6100', area='45', rooms='2')
        self.assertEqual(response.status_code, 200)
        items = response.json()['items']
        self.assertEqual([x['offer_id'] for x in items], ['102', '103', '104', '105', '106'])
        self.assertEqual([x['distance_km'] for x in items], sorted(x['distance_km'] for x in items))
        self.assertEqual((items[0]['area_total'], items[0]['price'], items[0]['observed_at']),
            (52, 6800000, SAMPLE['last_checked_at']))
