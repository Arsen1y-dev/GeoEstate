"""Engels admission, capability and API isolation; no live collection or model assets."""

import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import h3
from fastapi.testclient import TestClient

from ml_service.api import main, market_analytics, market_city, market_map, radar_readonly, research_evidence, valuation_catalog
from ml_service.api.schemas import ModelInfoResponse

DAY = '2024-06-07T20:30:00Z'  # 8 June in Engels (+04), still 7 June Moscow (+03).
EARLIER = '2024-06-07T19:00:00Z'  # 7 June locally.
COLUMNS = ('city', 'source', 'offer_id', 'address', 'url', 'price', 'area_total', 'rooms', 'latitude', 'longitude',
           'is_closed', 'parsed_at', 'building_year', 'floors_total', 'locality', 'locality_evidence', 'coordinate_evidence',
           'observation_scope', 'last_checked_at', 'is_share')


def listing(number, city='engels', **values):
    return {'city': city, 'source': 'yandex', 'offer_id': number, 'address': f'Тестовая улица, {number}',
            'url': f'https://realty.yandex.ru/offer/{number}/', 'price': 3_000_000, 'area_total': 40, 'rooms': 2,
            'latitude': 51.49, 'longitude': 46.14, 'is_closed': 0, 'parsed_at': EARLIER,
            'building_year': 2001, 'floors_total': 9, **values}


def event(number, price, **fields):
    return {'offer_id': str(number), 'source': 'yandex', 'city': 'engels', 'price': price, 'is_closed': False,
            'checked_at': DAY, **fields}


class EngelsMarketContract(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.boundary = self.root / 'verified-wgs84-synthetic-test-only.geojson'
        for module in (valuation_catalog, market_map, market_analytics, radar_readonly):
            self.use(patch.object(module, 'ROOT', self.root))
            self.use(patch.object(module, '_cache', {}))
        self.use(patch.object(market_city, 'ENGELS_BOUNDARY', self.boundary))
        self.use(patch.object(radar_readonly, 'FORECASTS', self.root / 'models'))
        self.use(patch.object(radar_readonly, '_saved_cache', {c: {} for c in market_map.BBOX}))
        self.use(patch.object(research_evidence, 'ARTIFACTS', self.root / 'models'))
        self.use(patch.dict('os.environ', {'GEOESTATE_ENABLE_ENGELS': '1', 'GEOESTATE_ANALYTICS_CACHE_DIR': ''}))
        self.client = TestClient(main.app)  # Do not run lifespan or load any models.
        self.addCleanup(self.client.close)
        self.write_rows('saratov', [listing(10, 'saratov', price=8_000_000, latitude=51.53, longitude=46.02), listing(99, 'saratov', price=9_000_000, latitude=51.53, longitude=46.02)])
        self.data = [
            listing(10, locality='Энгельс', locality_evidence='gar_settlement', coordinate_evidence='gar_address_point'),
            listing(11, address='Энгельс, Тестовая улица, 11'),  # Free text and regional point are not proof.
            listing(12, 'saratov', locality='Энгельс', locality_evidence='gar_settlement'),
            listing(13, locality='г. Энгельс', locality_evidence='marketplace_structured_settlement'),  # No map point.
            listing(14, locality='Энгельсский район', locality_evidence='gar_settlement'),
            listing(15, locality='Энгельс', locality_evidence='gar_settlement', url='https://realty.yandex.ru/offer/115/'),
        ]

    def use(self, context):
        result = context.start()
        self.addCleanup(context.stop)
        return result

    def write_rows(self, city, rows):
        path = self.root / 'processed' / city / 'enriched_listings.csv'
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('w', newline='', encoding='utf-8') as file:
            csv_out = csv.DictWriter(file, fieldnames=COLUMNS)
            csv_out.writeheader()
            csv_out.writerows(rows)

    def write_events(self, rows):
        path = self.root / 'raw' / 'engels' / 'actuality_state.jsonl'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(''.join(json.dumps(row)+'\n' for row in rows), encoding='utf-8')

    def request(self, path, status=200, **query):
        response = self.client.get('/api/v1/' + path, params={'city': 'engels', **query})
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def legacy_info(self):
        engine = self.use(patch.object(main, 'inference_engine')).get_model_info
        result = ModelInfoResponse(model_type='CatBoost', trained_city='saratov', n_train_samples=42,
            validation_strategy='Fixture', metrics={'fixture': 1}, features_count=2, h3_resolutions=[7, 8, 9],
            cities={city: {'trained_city': city} for city in market_city.LEGACY_CITIES})
        engine.return_value = result
        return result

    def test_feature_default_does_not_read_or_expose_engels_even_if_data_exist(self):
        self.write_rows('engels', self.data)
        legacy = self.legacy_info()
        with patch.dict('os.environ', {'GEOESTATE_ENABLE_ENGELS': '0'}):
            info = self.request('model-info')
            self.assertEqual(info['city'], 'engels')
            self.assertEqual((info['forecast_supported'], info['market_supported'], info['trained_city']), (False, False, None))
            self.assertEqual(self.client.get('/api/v1/model-info').json(), legacy.model_dump())
            self.request('market-map/layers', 503)
            self.request('market-analytics', 503)
            self.request('offer-radar/observations', 503, offers='yandex:10')

    def test_activation_requires_admitted_dated_city_data_and_still_has_no_model(self):
        legacy = self.legacy_info()
        self.assertEqual(self.client.get('/api/v1/model-info').json(), legacy.model_dump())
        self.write_rows('engels', [self.data[1]])
        self.assertFalse(self.request('model-info')['market_supported'])
        self.assertEqual(self.client.get('/api/v1/model-info').json(), legacy.model_dump())
        self.write_rows('engels', self.data)
        public = self.client.get('/api/v1/model-info').json()
        expected = {**legacy.model_dump(), 'cities': {**legacy.cities, 'engels': self.request('model-info')}}
        self.assertEqual(public, expected)
        self.assertTrue(public['cities']['engels']['market_supported'])
        self.assertTrue(public['cities']['engels']['map_supported'])
        self.assertFalse(public['cities']['engels']['forecast_supported'])
        self.assertEqual(self.request('model-info', city='saratov'), legacy.model_dump())
        self.assertNotIn('engels', legacy.cities)  # Never mutates the engine metadata.

    def test_live_and_archive_are_separate_with_verified_observation_list(self):
        tag = dict(locality='Энгельс', locality_evidence='gar_settlement')
        self.write_rows('engels', self.data + [
            listing(101, parsed_at=DAY, **tag, observation_scope='historical_only'),
            listing(102, parsed_at=DAY, is_closed=True, **tag),
            listing(103, parsed_at='2999-12-31T12:00:00Z', **tag),
        ])
        info = self.request('model-info')
        for flag in ('live_market_supported', 'archival_market_supported', 'map_supported'):
            self.assertTrue(info[flag])
        self.use(patch.object(valuation_catalog, 'time', return_value=valuation_catalog._timestamp(DAY) + 60))
        result = self.request('valuation-catalog/engels-observations', limit=1)
        found, = result['items']
        self.assertEqual((result['total'], found['offer_id'], found['price']), (2, '10', 3_000_000))
        alternate = self.request('valuation-catalog/engels-observations', limit=1, offset=1)
        self.assertEqual(alternate['items'][0]['offer_id'], '13')
        self.assertIsNone(alternate['items'][0]['latitude'])
        self.request('valuation-catalog/engels-observations', 422, limit=51)
        live = self.request('market-analytics', observation_scope='live')
        self.write_events([event(10, 25000000, checked_at='2024-06-19T10:00:00Z', is_closed='unknown')])
        uncertain = self.request('valuation-catalog/listing', url=self.data[0]['url'])
        self.assertEqual((uncertain['status'], uncertain['price']), ('unknown', 3_000_000))
        self.assertEqual(uncertain['observed_at'], found['observed_at'])
        newest, = self.request('valuation-catalog/engels-observations')['items']
        self.assertEqual(newest['offer_id'], '13')
        with patch.object(valuation_catalog, 'time', return_value=valuation_catalog._timestamp(DAY) + 86401):
            self.assertEqual(self.request('valuation-catalog/engels-observations')['items'], [])
            self.assertTrue(self.request('model-info')['live_market_supported'])
        self.assertEqual(live['observation_scope'], 'live')
        self.assertEqual((live['end'], live['cities'][0]['unique_offers']), ('2024-06-08', 3))
        self.assertEqual(self.request('market-analytics', observation_scope='historical_only')['observation_scope'],
                         'historical_only')
        with patch.dict('os.environ', {'GEOESTATE_ENABLE_ENGELS':'0'}):
            self.request('valuation-catalog/engels-observations', 503)

    def test_engels_observation_address_exact_verified_house_and_no_point(self):
        gar = dict(locality='Энгельс', locality_evidence='gar_settlement')
        point = dict(coordinate_evidence='gar_address_point')
        self.write_rows('engels', [
            listing(101, parsed_at=DAY, **gar, **point, address='Энгельс, Берёзовая улица, 10'),
            listing(102, parsed_at=DAY, **gar, address='Энгельс, Берёзовая улица, 10 корпус 2'),
            listing(103, parsed_at=EARLIER, **gar, address='Энгельс, Берёзовая улица, 10'),
            listing(104, parsed_at=DAY, address='Энгельс, Берёзовая улица, 10', locality='Энгельс',
                    locality_evidence='marketplace_structured_settlement'),
            listing(105, parsed_at=DAY, **gar, address='Энгельс, Берёзовая улица, 10, кв. 4'),
            listing(106, parsed_at=DAY, **gar, address='Саратов, Берёзовая улица, 10'),
            listing(107, parsed_at=DAY, **gar, address='Энгельс, Берёзовая улица, 100'),
            listing(108, parsed_at=DAY, **gar, address='Энгельс, Берёзовая улица, 10', observation_scope='historical_only'),
            listing(109, parsed_at=DAY, **gar, address='Энгельс, Берёзовая улица, 10', is_closed=True),
            listing(110, parsed_at=DAY, **gar, address='Энгельс, Берёзовая улица, 10', is_share=True),
        ])
        self.use(patch.object(valuation_catalog, 'time', return_value=valuation_catalog._timestamp(DAY) + 23*3600))
        result = self.request('valuation-catalog/engels-observations', address='ул. Березовая, д. 10')
        self.assertEqual(result['total'], 1)
        self.assertEqual([(r['city'], r['offer_id'], r['latitude'], r['longitude']) for r in result['items']],
                         [('engels', '101', None, None)])
        self.assertEqual(self.request('valuation-catalog/engels-observations',
            address='Энгельс, Березовая улица, 10, к. 2')['items'][0]['offer_id'], '102')
        self.assertEqual(self.request('valuation-catalog/engels-observations', address='ул Берёзовая, 107'),
                         {'items': [], 'total': 0})
        self.request('valuation-catalog/engels-observations', 422, address='Саратов, Березовая ул., 10')
        self.request('valuation-catalog/engels-observations', 422, address='Берёзовая')
        with patch.dict('os.environ', {'GEOESTATE_ENABLE_ENGELS':'0'}):
            self.request('valuation-catalog/engels-observations', 503, address='ул. Березовая, 10')

    def test_withdrawal_and_updated_price_survive_unknown_and_future_events(self):
        self.write_rows('engels', self.data)
        self.write_events([
            event(10, 2_900_000, checked_at='2024-06-09T10:00:00Z'),
            event(10, None, checked_at='2024-06-10T10:00:00Z', is_closed=True),
            event(10, None, checked_at='2024-06-11T10:00:00Z', is_closed='unknown'),
            event(10, 12_000_000, checked_at='2999-06-18T10:00:00Z'),
        ])
        snapshot = self.request('valuation-catalog/listing', url=self.data[0]['url'])
        self.assertEqual((snapshot['status'], snapshot['price']), ('withdrawn', 2_900_000))
        favorite, = self.request('offer-radar/observations', offers='yandex:10')['items']
        self.assertEqual((favorite['status'], favorite['latest_price']), ('withdrawn', 2_900_000))
        report = self.request('price-history/10')
        self.assertNotIn('2999', json.dumps(report))

    def test_predict_explain_shortlist_and_live_check_reject_before_engine(self):
        with patch.object(main, 'get_engine', side_effect=AssertionError('Do not call an engine')), \
                patch.object(radar_readonly, '_data', side_effect=AssertionError('Do not read forecast exports')):
            for endpoint in ('predict', 'explain'):
                for city in ('engels', ' Энгельс '):
                    ans = self.client.post('/api/v1/'+endpoint, json={'city': city})
                    self.assertEqual(ans.status_code, 503)
                    self.assertIn('нет проверенной модели', ans.json()['detail'])
                self.assertEqual(self.client.post('/api/v1/'+endpoint, json={'city': 'unknown'}).status_code, 422)
            self.request('anomalies', 503)
            self.request('offer-radar', 503)
            res = self.client.post('/api/v1/check-actuality', json={'city': 'engels', 'offer_id': '10'})
            self.assertEqual(res.status_code, 503)
            self.assertIn('не включена', res.json()['detail'])

    def test_no_catalog_or_admin_district_substitution_and_scoped_map(self):
        self.request('valuation-catalog/listing', 503, url=self.data[0]['url'])
        self.write_rows('engels', self.data)
        self.assertEqual(self.request('valuation-catalog/listing', url=self.data[0]['url'])['price'], 3_000_000)
        self.assertIsNone(self.request('valuation-catalog/listing', url=self.data[3]['url'])['latitude'])
        for number in (11, 12, 14, 15, 99, 115):
            self.request('valuation-catalog/listing', 404, url=f'https://realty.yandex.ru/offer/{number}/')
        self.assertEqual(self.request('valuation-catalog/building', address='Тестовая улица, 10')['building_year'], 2001)
        self.assertEqual(self.request('valuation-catalog/building', address='Энгельс, Тестовая улица, 11'), {})
        for path in ('market-map/district-boundaries', 'market-map/districts', 'market-map/city-boundary'):
            self.request(path, 404)
        cell = h3.latlng_to_cell(51.49, 46.14, 8)
        shapes = self.request('market-map/layers')
        self.assertEqual((shapes['city'], shapes['listings_count'], shapes['total_hexagons']), ('engels', 1, 1))
        self.assertEqual(shapes['features'][0]['id'], cell)
        self.assertIsNone(shapes['features'][0]['properties']['change_pct'])
        self.assertEqual(self.request('h3-layers')['city'], 'engels')
        self.request('h3-layers', 422, resolution=7)
        self.assertEqual([x['offer_id'] for x in self.request(f'market-map/areas/{cell}')['items']], ['10'])
        self.assertEqual([x['offer_id'] for x in self.request('valuation-catalog/nearby', latitude=51.49,
                         longitude=46.14, rooms=2, area=40)['items']], ['10'])
        self.assertEqual(self.request('valuation-catalog/listing', city='saratov', url=self.data[0]['url'])['price'], 8_000_000)

    def test_history_does_not_copy_other_city_unknown_city_or_unverified_keys(self):
        self.write_rows('engels', self.data)
        self.write_events([event(10, 2_500_000), event(10, 1_000_000, city='saratov', checked_at='2024-06-10T00:00:00Z'),
            event(10, 1_100_000, city='', checked_at='2024-06-11T00:00:00Z'),
            event(11, 100_000), event(99, 100_000), event(27, 100_000)])
        items = self.request('offer-radar/observations', offers=['yandex:10', 'yandex:11', 'yandex:99', 'yandex:27'])['items']
        self.assertEqual([(i['offer_id'],i['latest_price']) for i in items], [('10', 2_500_000)])
        history = self.request('offer-radar/yandex/10')['history']
        self.assertEqual([(i['day'], i['price']) for i in history], [('2024-06-07', 3_000_000), ('2024-06-08', 2_500_000)])
        self.assertEqual([i['price'] for i in self.request('price-history/10')['history']], [3_000_000, 2_500_000])
        self.request('offer-radar/yandex/99', 404)
        self.request('price-history/99', 404)
        self.request('price-history/10', 422, source='invalid')
        self.write_rows('engels', self.data + [listing(10, source='avito', url='https://www.avito.ru/engels/kvartiry/flat_10',
                        locality='Энгельс', locality_evidence='gar_settlement')])
        self.request('price-history/10', 409)
        self.assertEqual(len(self.request('price-history/10', source='avito')['history']), 1)

    def test_analytics_does_not_load_or_move_legacy_window(self):
        before = self.request('market-analytics', city='saratov')
        self.write_rows('engels', self.data)
        self.write_events([event(10, 2_500_000), event(10, 1_000_000, city='saratov', checked_at='2024-06-20T00:00:00Z')])
        selected = self.request('market-analytics')
        self.assertEqual([c['city'] for c in selected['cities']], ['engels'])
        self.assertEqual(selected['end'], '2024-06-08')
        self.assertEqual(selected['cities'][0]['unique_offers'], 2)
        self.assertEqual(selected['selected']['distribution_count'], 2)
        self.assertEqual(len(selected['selected']['zones']), 1)  # The city-only row contributes, without a fake point.
        self.assertEqual(self.request('market-analytics', city='saratov'), before)
        self.assertEqual([c['city'] for c in before['cities']], list(market_city.LEGACY_CITIES))
        self.assertEqual([c['city'] for c in self.client.get('/api/v1/research-evidence').json()['cities']], list(market_city.LEGACY_CITIES))
        evidence, = self.request('research-evidence')['cities']
        self.assertEqual((evidence['city'], evidence['available'], evidence['methods']), ('engels', False, []))

    def test_city_outline_needs_provenance_and_does_not_activate_districts(self):
        # Geometry below is synthetic and injected only in this test, never a shipped city border.
        self.write_rows('engels', [listing(11), listing(12, longitude=46.10), listing(13,'saratov')])
        ring = [[46.13, 51.48], [46.16, 51.48], [46.16, 51.51], [46.13, 51.51], [46.13, 51.48]]
        payload = {'type':'FeatureCollection', 'city':'engels', 'scope':'city_proper', 'provenance':{'verification':'approximate'},
                   'features':[{'type':'Feature','geometry':{'type':'Polygon','coordinates':[ring]}}]}
        self.boundary.write_text(json.dumps(payload))
        self.request('market-map/city-boundary', 404)
        self.request('valuation-catalog/listing', 404, url='https://realty.yandex.ru/offer/11/')
        payload['provenance']['verification'] = 'official_wgs84_verified'
        self.boundary.write_text(json.dumps(payload))
        self.assertEqual(self.request('market-map/city-boundary'), payload)
        self.assertEqual(self.request('valuation-catalog/listing', url='https://realty.yandex.ru/offer/11/')['longitude'], 46.14)
        for id in (12, 13):
            self.request('valuation-catalog/listing', 404, url=f'https://realty.yandex.ru/offer/{id}/')
        self.request('market-map/districts', 404)
        self.boundary.unlink()
        self.request('valuation-catalog/listing', 404, url='https://realty.yandex.ru/offer/11/')

    def test_analytics_with_only_rejected_rows_reports_unavailable(self):
        self.write_rows('engels', self.data[1:3])
        response = self.request('market-analytics')
        self.assertFalse(response['cities'][0]['available'])
        self.assertIsNone(response['end'])
        self.assertIsNone(response['selected'])

    def test_archived_gar_prices_are_aggregate_only_for_all_historical_statuses(self):
        legacy = self.legacy_info()
        live = self.request('market-analytics', city='saratov')
        tag = dict(locality='Энгельс', locality_evidence='gar_settlement', observation_scope='historical_only')
        archived = [
            listing(101, parsed_at=EARLIER, price=3_000_000, is_closed='', **tag),
            listing(102, parsed_at=EARLIER, price=4_000_000, is_closed=True, **tag),
            listing(103, parsed_at=EARLIER, price=5_000_000, is_closed=False,
                    coordinate_evidence='gar_address_point', **tag),
            listing(104, parsed_at=DAY, price=5_000_000, is_closed='', **tag),
            listing(105, parsed_at='', price=5_000_000, last_checked_at=DAY, **tag),
            listing(106, parsed_at='2999-12-31T12:00:00Z', price=5_000_000, **tag),
            listing(107, parsed_at=DAY, price=0, **tag),
            listing(108, parsed_at=DAY, price=7_000_000, **{**tag, 'locality_evidence':'marketplace_structured_settlement'}),
            listing(109, parsed_at=DAY, price=7_000_000, **{**tag, 'locality':'Энгельсский район'}),
        ]
        self.write_rows('engels', archived)
        self.write_events([event(101, 2_500_000), event(102, None, is_closed=True)])
        info = self.request('model-info')
        self.assertEqual(self.client.get('/api/v1/model-info').json()['cities']['engels'], info)
        self.assertEqual(self.request('model-info', city='saratov'), legacy.model_dump())
        self.assertEqual((info['market_supported'], info['archival_market_supported'], info['forecast_supported'],
                          info['map_supported'], info['availability_evaluated']), (True, True, False, False, False))
        self.assertEqual((info['archival_price_observations'], info['archival_first_day'], info['archival_last_day']),
                         (4, '2024-06-07', '2024-06-08'))
        report = self.request('market-analytics')
        self.assertEqual(report['observation_scope'], 'historical_only')
        self.assertFalse(report['availability_evaluated'])
        self.assertEqual(self.request('market-analytics', city='saratov'), live)
        stats, = report['cities']
        self.assertEqual((stats['price_observations'], stats['unique_offers'], stats['observed_days']), (4, 4, 2))
        self.assertEqual([(r['day'],r['count'],r['median_ppm2']) for r in stats['series'] if r['covered']],
                         [('2024-06-07', 3, 100000.0), ('2024-06-08', 1, None)])
        for metric in ('latest_offer_count', 'appeared', 'withdrawn', 'paired_count', 'decreased_count',
                       'decrease_pct', 'median_decrease_pct'):
            self.assertIsNone(stats[metric])
        self.assertTrue(all(d['appeared'] is None and d['withdrawn'] is None for d in stats['series']))
        self.assertEqual(report['selected']['distribution_count'], 4)
        self.assertEqual(report['selected']['zones'], [])
        self.assertNotIn('Тестовая улица', json.dumps(report, ensure_ascii=False))
        self.assertNotIn('realty.yandex', json.dumps(report, ensure_ascii=False))
        self.assertEqual(self.request('market-map/layers')['features'], [])
        self.assertEqual(self.request('offer-radar/observations', offers=['yandex:101','yandex:102'])['items'], [])
        self.request('offer-radar/yandex/101', 404)
        self.request('price-history/101', 404)
        self.request('valuation-catalog/listing', 404, url=archived[0]['url'])
        self.assertEqual(self.request('valuation-catalog/building', address=archived[2]['address']), {})
        with patch.dict('os.environ', {'GEOESTATE_ENABLE_ENGELS':'0'}):
            self.assertFalse(self.request('model-info')['archival_market_supported'])
            self.assertNotIn('engels', self.client.get('/api/v1/model-info').json()['cities'])
            self.request('market-analytics', 503)

    def test_archive_uses_capture_window_deduplicates_and_does_not_change_live_key(self):
        tag = dict(locality='Энгельс', locality_evidence='gar_settlement', observation_scope='historical_only')
        self.write_rows('engels', self.data + [
            listing(10, price=100, parsed_at=DAY, is_closed=True, **tag),
            listing(101, price=2_000_000, parsed_at='2024-06-06T15:00:00Z', **tag),
            listing(101, price=3_000_000, parsed_at='2024-06-06T16:00:00Z', **tag),
            listing(101, price=3_000_000, parsed_at='2024-06-06T16:00:00Z', **tag),
            listing(102, price=4_000_000, parsed_at='2024-06-06T16:00:00Z', **tag),
            listing(102, price=5_000_000, parsed_at='2024-06-06T16:00:00Z', **tag),
            listing(103, price=5_000_000, parsed_at='2024-06-26T16:00:00Z', **tag),
        ])
        self.write_events([event(10, 100, is_closed=True, observation_scope='historical_only')])
        self.assertEqual(self.request('market-analytics', period=7)['cities'][0]['price_observations'], 1)
        full = self.request('market-analytics', period=30)['cities'][0]
        self.assertEqual((full['price_observations'], full['unique_offers']), (3, 3))
        self.assertEqual(self.request('valuation-catalog/listing', url=self.data[0]['url'])['price'], 3_000_000)
        fav, = self.request('offer-radar/observations', offers='yandex:10')['items']
        self.assertEqual((fav['status'], fav['latest_price']), ('observed', 3_000_000))
