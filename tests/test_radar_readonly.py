import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from ml_service.api import radar_readonly as radar


class RadarObservationTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)
        forecasts, root = folder / 'forecasts', folder / 'data'
        self.raw = root / 'raw' / 'moscow'
        self.processed = root / 'processed' / 'moscow'
        for path in (forecasts, self.raw, self.processed):
            path.mkdir(parents=True)
        for name, value in (('ROOT', root), ('FORECASTS', forecasts), ('_cache', {}), ('_saved_cache', {c: {} for c in radar.BBOX})):
            patcher = patch.object(radar, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.initial = '2026-11-18T19:00:00+00:00'
        good = ('yandex','72','moscow','Тестовый адрес, 12',2,45,7e6,15e6,'https://realty.yandex.ru/offer/72',0,self.initial,self.initial)
        another = ('avito','72','moscow','Другой адрес, 16',0,35,6e6,14e6,'https://www.avito.ru/moskva/kvartiry/real_72',0,self.initial,self.initial)
        no_initial = ('yandex','73','moscow','Без даты сбора',1,41,9e6,15e6,'https://realty.yandex.ru/offer/73',0,'','2026-12-10T00:00:00Z')
        with (forecasts / 'undervalued_anomalies_moscow.csv').open('w', newline='') as file:
            writer=csv.writer(file)
            writer.writerows([('source','offer_id','city','address','rooms','area_total','price','predicted_price','url','is_closed','first_seen_at','last_checked_at'),good,another,no_initial])
        with (self.processed / 'enriched_listings.csv').open('w', newline='') as file:
            writer=csv.writer(file)
            writer.writerows([('source','offer_id','address','price','is_closed','first_seen_at','last_checked_at','parsed_at','publication_date','latitude','longitude'),
                              ('yandex','72',good[3],7e6,0,self.initial,self.initial,self.initial,'2 ноября',55.74,37.48),
                              ('avito','72',another[3],6e6,0,self.initial,self.initial,self.initial,'сегодня','',''),
                              ('yandex','73',no_initial[3],9e6,0,'','2026-12-10T00:00:00Z','','2026-11-05','','')])
        fixture=FastAPI()
        fixture.include_router(radar.router)
        self.client=TestClient(fixture)

    def write(self, records, name='actuality_state', folder=None):
        (Path(folder or self.raw) / f'{name}.jsonl').write_text('\n'.join(json.dumps(r) for r in records) + '\n')

    def event(self, stamp, price, source='yandex', offer='72', city='moscow', closed=0):
        return {'source':source,'offer_id':offer,'city':city,'checked_at':stamp,'price':price,'is_closed':closed}

    def request(self, suffix='', expected=200, **query):
        response=self.client.get('/api/v1/offer-radar' + suffix, params={'city':'moscow',**query})
        self.assertEqual(response.status_code,expected,response.text)
        return response.json()

    def test_versioned_opt_in_keeps_legacy_items_and_filters(self):
        old = self.request()
        with patch.object(radar.versioned_radar, 'project', side_effect=lambda city, full, shown: (shown, {
                'scope':'saved_forecast_shortlist','basis':'legacy_saved_forecast','market_complete':False,
                'shortlist_count':len(full),'matched_count':0,'state':'unavailable'})) as project:
            self.assertEqual(self.request(), old)
            project.assert_not_called()
            updated = self.request(include_versioned='true')
            project.assert_called_once()
            self.assertEqual(updated.pop('versioned_forecasts')['scope'], 'saved_forecast_shortlist')
            self.assertEqual(updated, old)

    def test_publication_capture_recheck_and_exact_coordinates_are_independent(self):
        details={f"{item['source']}:{item['offer_id']}":item for item in self.request()['items']}
        known=details['yandex:72']
        self.assertEqual(known['published_on'],'2026-11-02')
        self.assertEqual(known['publication_precision'],'reconstructed')
        self.assertEqual(known['publication_label'],'2 ноября')
        self.assertEqual(known['first_seen_at'], self.initial)
        self.assertEqual(known['snapshot_at'], self.initial)
        self.assertIsNone(known['last_recheck_at'])
        self.assertEqual((known['latitude'],known['longitude']),(55.74,37.48))
        self.assertIsNone(details['yandex:73']['last_recheck_at'])
        self.assertEqual(details['yandex:73']['publication_precision'],'reported')
        self.assertIsNone(details['avito:72']['published_on'])
        self.assertIsNone(details['avito:72']['latitude'])
        self.assertEqual(details['avito:72']['rooms'],0)

    def test_two_different_days_show_history_and_last_drop(self):
        self.write([self.event('2026-12-07T08:00:00Z',6.5e6), self.event('2026-12-07T10:00:00Z',6.4e6),
                    self.event('2026-12-09T14:00:00Z',6.4e6), self.event('2026-12-09T14:00:00Z',2e6,city='spb')])
        history=self.request('/yandex/72')['history']
        self.assertEqual([x['day'] for x in history],['2026-11-18','2026-12-07','2026-12-09'])
        self.assertEqual([x['price'] for x in history],[7e6,6.4e6,6.4e6])
        item=next(i for i in self.request()['items'] if (i['source'],i['offer_id'])==('yandex','72'))
        self.assertEqual(item['actual_price'],6.4e6)
        self.assertEqual(item['predicted_price'],15e6)
        self.assertAlmostEqual(item['price_drop_pct'], 100 * .6/7, places=4)
        self.assertEqual(item['last_recheck_at'],'2026-12-09T14:00:00+00:00')
        self.assertEqual(len(self.request('/avito/72')['history']),1)

    def test_timestamp_conflict_cannot_be_overwritten_by_duplicate(self):
        self.write([self.event('2026-12-10T12:00:00Z',8e6), self.event('2026-12-10T15:00:00+03:00',6e6)], 'price_history', self.processed)
        self.write([self.event('2026-12-10T12:00:00+00:00',8e6)])
        history=self.request('/yandex/72')['history']
        self.assertEqual([point['price'] for point in history],[7e6])
        row=next(i for i in self.request()['items'] if (i['source'],i['offer_id'])==('yandex','72'))
        self.assertIsNone(row['price_drop_pct'])
        self.assertEqual(row['actual_price'],7e6)

    def test_unavailable_unknown_and_close_are_not_transactions(self):
        self.write([self.event('2026-12-08T19:00:00Z',5e6,closed=1)])
        result=self.request()
        self.assertEqual(result['closed_count'],1)
        self.assertEqual(len(self.request('/yandex/72')['history']),1)
        self.request('/yandex/999',404)
        self.request(expected=503,city='saratov')
        self.request('/yandex/unknown',422)

    def test_saved_status_has_its_own_dated_evidence_and_no_first_seen_proxy(self):
        with (self.processed / 'enriched_listings.csv').open('a', newline='') as file:
            csv.writer(file).writerow(('yandex', '99', 'Только первая фиксация', 5e6, 1, self.initial, '', '', '18 ноября', '', ''))
        self.write([self.event('2026-12-08T19:00:00Z', 6.4e6),
                    self.event('2026-12-09T12:00:00Z', None, closed=1)])
        result = self.request('/observations', offers=['yandex:72','yandex:99'])['items']
        self.assertEqual(len(result), 1)
        row = result[0]
        self.assertEqual(row['status'], 'withdrawn')
        self.assertEqual(row['status_observed_at'], '2026-12-09T12:00:00+00:00')
        self.assertEqual(row['price_observed_at'], '2026-12-08T19:00:00+00:00')

    def test_saved_newer_unknown_or_conflicted_status_does_not_assert_withdrawal(self):
        self.write([self.event('2026-12-09T12:00:00Z', None, closed=1),
                    self.event('2026-12-10T12:00:00Z', None, closed=None)])
        [unknown] = self.request('/observations', offers=['yandex:72'])['items']
        self.assertEqual(unknown['latest_price'], 7e6)
        self.assertEqual((unknown['status'], unknown['status_observed_at']), ('unknown', None))
        self.write([self.event('2026-12-09T12:00:00Z', None, closed=1),
                    self.event('2026-12-09T15:00:00+03:00', 6.4e6),
                    self.event('2026-12-09T12:00:00+00:00', None, closed=1)])
        [conflict] = self.request('/observations', offers=['yandex:72'])['items']
        self.assertEqual((conflict['status'], conflict['status_observed_at']), ('unknown', None))
        self.assertEqual(conflict['price_observed_at'], self.initial)
