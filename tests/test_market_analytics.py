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
