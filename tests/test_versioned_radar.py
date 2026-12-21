from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import json

from deploy.valuation import batch_verified as producer
from ml_service.api import versioned_radar as overlay
from ml_service.api.radar_payload import digest, payload

CITY = 'saratov'
OLD = 'a'*64
MODEL = 'b'*64
PREP = 'c'*64
SNAPSHOT = 'd'*64
CALC = 'e'*64
PRICE = 5_000_000
def source_row(i='42',**kw):
    return {'city':CITY,'source':'yandex','offer_id':i,'rooms':2,'area_total':40.,'latitude':51.53,'longitude':46.03,'floor':3,'floors_total':9,
            'valuation_fields':{'area_living':19.,'area_kitchen':10.,'is_apartments':False},'predicted_price':PRICE,'actual_price':4_000_000,
            'snapshot_status':'observed','is_closed':False,'review_reason':None,'last_recheck_at':'2026-01-01T10:00:00+00:00',
            'price_observed_at':'2026-01-01T10:00:00+00:00', 'undervalued_pct':20.,**kw}
def prediction():
    return dict(status='success',model_version=MODEL,preprocessing_version=PREP,snapshot_version=SNAPSHOT,calculation_id=CALC,
                predicted_price=3_500_000.,predicted_price_per_m2=87500.,confidence_interval={'lower_bound':3000000.,'upper_bound':4000000.,'confidence_level_pct':68.,'relative_margin_pct':18.5},
                comparable_count=2,input_mode='detailed')
def versions(city):
    return {'preprocessing_version':PREP,'snapshot_version':SNAPSHOT,'models':{'detailed':MODEL}}

class BatchOverlay(TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.rows=[source_row(),source_row('43',snapshot_status='withdrawn',is_closed=True)]
        def api(path, body=None):
            return {'items':self.rows,'total_found':len(self.rows)} if path.startswith('offer-radar?') else prediction()
        self.manifest,self.records,self.excluded=producer.run_city(CITY,api_call=api,limit=None,pause=0)
        self.directory=producer.save(self.root,self.manifest,self.records,self.excluded)
    def project(self,rows=None,shown=None,active=versions):
        rows=self.rows if rows is None else rows
        return overlay.project(CITY,rows,rows if shown is None else shown,root=self.root,versions=active)
    def test_producer_consumer_payload_hash_same(self):
        for row in [source_row(),source_row('1',valuation_fields={'area_kitchen':7,'is_apartments':False}),source_row('2',rooms=0,valuation_fields={})]:
            self.assertEqual(payload(row),producer.payload(row))
            self.assertEqual(digest(payload(row)),producer.digest(producer.payload(row)))
    def test_quick_payload_matches_calculator_neutral_fields(self):
        row=source_row(floor=None,floors_total=None,valuation_fields={'has_furniture':False})
        self.assertEqual(payload(row),{'city':CITY,'rooms':2,'area_total':40.,'latitude':51.53,'longitude':46.03,'is_studio':False})
        self.assertEqual(payload(row),producer.payload(row))
        self.assertIn('description',payload(source_row(floor=3,floors_total=None,valuation_fields={})))
        for bad in [source_row(rooms=None),source_row(observed_fields=True,observed_area=None),
                    source_row(observed_fields=True,observed_area=40,floor_conflict=True)]:
            for fn in (payload, producer.payload):
                with self.assertRaises(ValueError): fn(bad)

    def test_side_by_side_negative_discount_does_not_change_old_ranking_or_price(self):
        originals=deepcopy(self.rows)
        projected,meta=self.project()
        self.assertEqual(self.rows,originals)
        self.assertEqual(projected[0]['predicted_price'],PRICE)
        self.assertEqual(projected[0]['undervalued_pct'],20.)
        self.assertEqual(projected[0]['actual_price'],4_000_000)
        self.assertEqual(projected[0]['versioned_forecast']['state'],'matched')
        self.assertEqual(projected[0]['versioned_forecast']['predicted_price'],3_500_000)
        self.assertEqual(projected[0]['versioned_forecast']['undervalued_pct'],-14.2857)
        self.assertNotIn('features',projected[0]['versioned_forecast'])
        self.assertEqual(projected[1]['versioned_forecast'],{'state':'ineligible'})
        self.assertTrue(meta['source_snapshot_matches']);self.assertFalse(meta['market_complete'])
        self.assertEqual((meta['matched_count'],meta['shortlist_count'],meta['batch_recalculated']),(1,2,1))
    def test_changed_source_reports_individual_matches_without_full_market_claim(self):
        rows=self.rows+[source_row('101'),source_row('42',source='cian')]
        projected,meta=self.project(rows,shown=rows[2:])
        self.assertFalse(meta['source_snapshot_matches']);self.assertEqual(meta['matched_count'],1)
        self.assertEqual(meta['missing_count'],2);self.assertEqual(meta['shortlist_count'],4)
        self.assertTrue(all(x['versioned_forecast']=={'state':'missing'} for x in projected))
    def test_every_identity_price_time_feature_and_version_drift_fails_closed(self):
        for change in ({'actual_price':4.1e6},{'price_observed_at':'2026-01-02T10:00:00+00:00'},{'last_recheck_at':'2026-01-02T10:00:00+00:00'},
                       {'valuation_fields':{'area_living':18.}}, {'predicted_price':PRICE+1}):
            rows=[dict(self.rows[0],**change),self.rows[1]]
            result,meta=self.project(rows)
            self.assertEqual(result[0]['versioned_forecast'],{'state':'stale'},change)
            self.assertEqual(meta['matched_count'],0)
        projected,meta=self.project(active=lambda city:{**versions(city),'snapshot_version':OLD})
        self.assertEqual(projected[0]['versioned_forecast'],{'state':'stale'})
        self.assertEqual(meta['state'],'stale')
    def assert_rejected(self,manifest,records=None,excluded=None):
        with self.assertRaises((ValueError,TypeError)):
            overlay.validate_snapshot(CITY,manifest,self.records if records is None else records,self.excluded if excluded is None else excluded)
    def test_limited_count_duplicate_hash_provenance_and_invalid_bounds_rejected(self):
        for bad in ({'limited':True},{'scope':'full market'},{'counts':{**self.manifest['counts'],'not_selected':1}}, {'records_sha256':OLD}):
            self.assert_rejected({**self.manifest,**bad})
        for change in ({'city':'moscow'},{'feature_sha256':OLD},{'model_version':OLD}, {'confidence_interval':{'lower_bound':4e6,'upper_bound':5e6,'confidence_level_pct':68.}}, {'estimated_price':None,'predicted_price':float('inf')}):
            bad=[{**self.records[0],**change}]
            try: manifest={**self.manifest,'records_sha256':digest(bad)}
            except ValueError: continue
            self.assert_rejected(manifest,records=bad)
        self.assert_rejected(self.manifest,excluded=[dict(self.excluded[0],offer_id='42')])
    def test_byte_tampering_invalidates_cached_file(self):
        self.project()
        f=self.directory/'records.json'
        f.write_bytes(f.read_bytes()+b'\n')
        rows,meta=self.project()
        self.assertEqual(rows,self.rows);self.assertEqual(meta['state'],'unavailable')
    def test_default_opt_in_disabled_does_not_need_files_or_engine(self):
        with patch.dict('os.environ',{'GEOESTATE_RADAR_BATCH_ROOT':''}):
            rows,meta=overlay.project(CITY,self.rows,self.rows)
        self.assertEqual(rows,self.rows);self.assertEqual(meta['state'],'unavailable')
