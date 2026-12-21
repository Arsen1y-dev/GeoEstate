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
            writer.writerows([('source','offer_id','address','price','is_closed','first_seen_at','last_checked_at','parsed_at','publication_date','latitude','longitude','rooms','area_total','floor','floors_total'),
                              ('yandex','72',good[3],7e6,0,self.initial,self.initial,self.initial,'2 ноября',55.74,37.48,2,45,3,9),
                              ('avito','72',another[3],6e6,0,self.initial,self.initial,self.initial,'сегодня','','',0,35,'',''),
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
            # Legacy route stays untouched; display route labels historical estimates.
            self.assertEqual([{k:v for k,v in row.items() if k not in ('forecast_basis','legacy_saved_estimate')} for row in updated['items']], old['items'])
            self.assertTrue(all(row['forecast_basis']=='historical_unverified' for row in updated['items']))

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

    def test_six_audit_regressions_do_not_copy_forecast_imputations(self):
        names = ('Авиационная, 77','Мичуринский проспект, 29','Дыбенко, 22К5',
                 'Тихоокеанская, 1к1','Международная, 9','Больничный проезд, 7')
        # Forecast contains model inputs; actual source values are missing.
        forecast = radar.FORECASTS/'undervalued_anomalies_moscow.csv'
        catalog = self.processed/'enriched_listings.csv'
        ts = self.initial
        cases = [(2,25,18,2,25,''),(2,8,12,2,'',12),(1,3,9,'',3,9),
                 (1,4,9,'',4,9),(2,4,10,2,4,''),(2,6,10,2,6,'')]
        with forecast.open('w',newline='') as f, catalog.open('w',newline='') as c:
            fw,cw=csv.writer(f),csv.writer(c)
            fw.writerow(('source','offer_id','city','address','rooms','area_total','floor','floors_total','price','predicted_price','url','is_closed','first_seen_at','last_checked_at'))
            cw.writerow(('source','offer_id','address','price','is_closed','parsed_at','last_checked_at','latitude','longitude','rooms','area_total','floor','floors_total'))
            for n,(name,case) in enumerate(zip(names,cases),100):
                r,f,t,actual_r,actual_f,actual_t=case
                fw.writerow(('yandex',n,'moscow',name,r,45,f,t,7e6,15e6,f'https://realty.yandex.ru/offer/{n}',int(n==105),ts,ts))
                cw.writerow(('yandex',n,name,7e6,int(n==105),ts,ts,55.74,37.48,actual_r,45,actual_f,actual_t))
        result=self.request(min_undervalued_pct=0)
        rows={int(row['offer_id']):row for row in result['items']}
        self.assertEqual(len(rows),6)
        for n,case in enumerate(cases,100):
            for field,value in zip(('rooms','floor','floors_total'),case[3:]):
                self.assertEqual(rows[n][field],value if value!='' else None,(n,field))
        self.assertEqual(rows[100]['floor'],25)
        self.assertIsNone(rows[100]['floors_total'])
        self.assertEqual(rows[105]['availability'],'withdrawn')
        self.assertEqual(result['active_count'],0)
        self.assertEqual(result['availability_counts']['withdrawn'],1)
        available=self.request(min_undervalued_pct=0,include_versioned=True,include_archive=False)
        self.assertNotIn('105',{row['offer_id'] for row in available['items']})
        self.assertEqual(available['closed_count'],0)
        self.assertEqual(len(self.request('/yandex/105')['history']),0)  # preserved route; withdrawn not price observation
        self.assertEqual(result['availability_counts']['unchecked'],5)

    def test_versioned_filter_uses_same_price_as_display(self):
        old=self.request(min_undervalued_pct=15)
        def project(city, full, shown):
            items=[]
            for row in shown:
                if row['source']=='yandex' and row['offer_id']=='72':
                    row=dict(row,versioned_forecast={'state':'matched','predicted_price':7e6,'undervalued_pct':0.})
                items.append(row)
            return items, {}
        with patch.object(radar.versioned_radar,'project',side_effect=project):
            actual=self.request(include_versioned=True,min_undervalued_pct=15)
            self.assertNotIn(('yandex','72'),[(x['source'],x['offer_id']) for x in actual['items']])
            all_items=self.request(include_versioned=True,min_undervalued_pct=0)
        match=next(x for x in all_items['items'] if (x['source'],x['offer_id'])==('yandex','72'))
        self.assertEqual(match['predicted_price'],7e6)
        self.assertEqual(match['undervalued_pct'],0)
        self.assertEqual(match['legacy_saved_estimate']['predicted_price'],15e6)
        self.assertEqual(self.request(min_undervalued_pct=15),old)
