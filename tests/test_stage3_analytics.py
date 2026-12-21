from datetime import datetime, date, timedelta, timezone
from pathlib import Path
import tempfile, json
from unittest import TestCase
from unittest.mock import patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
from ml_service.api import market_analytics as m
from ml_service.api.market_monitoring import _aggregate,summarize

class MonitoringTests(TestCase):
    def test_completed_and_missing_fields(self):
        day='2026-12-20T20:01:00+00:00'
        def run(id, city='moscow', success=2, with_link=True):
            c={'city':city,'status':'completed','success':success}
            if with_link:c['link_discovery']={'new':3}
            return {'run':id,'started_at':day,'finished_at':'2026-12-20T21:15:00+00:00',
                    'collection':[c],'actuality':[{'city':city,'checked':4,'confirmed_active':3,'confirmed_removed':1,'newly_removed':1,'price_changes':1,'unknown':0}]}
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'journal'
            fixture=[run('a'),run('a'),run('b',with_link=False),run('c',city='saratov'),run('d'),run('d',success=6),{'run':'incomplete','started_at':day}]
            p.write_text('\n'.join(map(json.dumps,fixture))+'\n{"run":"unfinished"')
            stats,latest,truncated=_aggregate(p)
            a=stats['moscow'][date(2026,12,21)]
            self.assertEqual((a['cycles'],a['new_cards'],a['new_links'],a['new_links_reported_cycles'],a['rechecked']), (2,4,3,1,8))
            self.assertEqual(a['newly_removed'],2)
            self.assertEqual(stats['saratov'][date(2026,12,21)]['cycles'],1)
            self.assertFalse(truncated)
            out=summarize(stats['moscow'],date(2026,12,21),date(2026,12,21))
            self.assertEqual(out['new_cards'],4)
            self.assertIsNone(summarize(stats['moscow'],date(2026,12,1),date(2026,12,3))['new_cards'])
    def test_same_id_pair_and_partial(self):
        today=m._market_day(datetime.now(timezone.utc).isoformat(),'moscow')
        # Construct fixture timeline directly to keep test independent of source admission.
        index=m.MarketAnalytics.__new__(m.MarketAnalytics)
        index.city='moscow';index.cached={};index.first_day=today-timedelta(days=2);index.last_day=today
        def stamp(day):
            return datetime.combine(day,datetime.min.time(),timezone.utc).replace(hour=12).isoformat()
        index.offers={}
        for i in range(3):
            o=m.Offer(50,None,stamp(today-timedelta(days=2)))
            o.observe(stamp(today-timedelta(days=2)),100,'observed')
            o.observe(stamp(today-timedelta(days=1)),90,'observed')
            o.observe(stamp(today),300,'observed')
            index.offers[('yandex',str(i))]=o
        # A fourth offer appears only today at a low price: composition changes, no pair.
        o=m.Offer(50,None,stamp(today));o.observe(stamp(today),20,'observed');index.offers[('yandex','4')]=o
        stats,_=index.aggregate(today-timedelta(days=2),today)
        self.assertEqual(stats['complete_paired_count'],3)
        self.assertAlmostEqual(stats['complete_paired_median_pct'],-10)
        self.assertEqual(stats['last_complete_price_day'],today-timedelta(days=1))
        self.assertEqual(stats['series'][-1]['partial_day'],True)
        self.assertIsNone(stats['series'][-1]['paired_previous_day_count'])
        self.assertEqual(stats['series'][-2]['paired_previous_day_count'],3)
        self.assertAlmostEqual(stats['series'][-2]['paired_previous_day_median_pct'],-10)

    def test_api_extends_calendar_without_inventing_prices(self):
        today=m._market_day(datetime.now(timezone.utc).isoformat(),'moscow')
        prior=today-timedelta(days=1)
        stamp=datetime.combine(prior,datetime.min.time(),timezone.utc).replace(hour=12).isoformat()
        index=m.MarketAnalytics.__new__(m.MarketAnalytics)
        index.city='moscow';index.cached={};index.first_day=prior;index.last_day=prior
        index.offers={}
        for i in range(3):
            o=m.Offer(50,None,stamp)
            o.observe(stamp,100,'observed')
            index.offers[('yandex',str(i))]=o
        timestamp=datetime.now(timezone.utc)-timedelta(seconds=30)
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);(root/'monitoring').mkdir()
            (root/'monitoring'/'runs.jsonl').write_text(json.dumps({
                'run':'fixture','finished_at':timestamp.isoformat(),
                'collection':[{'city':'moscow','status':'completed','success':5}],
                'actuality':[{'city':'moscow','checked':4}]
            })+'\n')
            app=FastAPI();app.include_router(m.router)
            with patch.object(m,'ROOT',root),patch.object(m,'_load',side_effect=lambda city:index if city=='moscow' else None):
                response=TestClient(app).get('/api/v1/market-analytics',params={'city':'moscow','period':7})
            self.assertEqual(response.status_code,200,response.text)
            data=response.json()
            self.assertEqual(data['end'],today.isoformat())
            c=data['cities'][0]
            self.assertEqual(c['monitoring']['new_cards'],5)
            self.assertEqual(c['series'][-1]['count'],0)
            self.assertIsNone(c['series'][-1]['median_ppm2'])
            self.assertIsNone(c['series'][-1]['appeared'])
            self.assertEqual(c['series'][-1]['monitoring']['rechecked'],4)
            self.assertTrue(c['series'][-1]['partial_day'])
