import unittest
from datetime import datetime, timezone, timedelta
from ml_service.api.offer_quality import availability, outside_scope, review_reason, kind, locality_conflict


class QualityTests(unittest.TestCase):
    def test_geography(self):
        for city, latitude, longitude in [
            ('moscow',56.762455,37.143063), ('spb',55.7501,37.61),
            ('saratov',51.49,46.14), ('moscow',59.94,30.34)]:
            with self.subTest(city=city, latitude=latitude):
                self.assertTrue(outside_scope(city,latitude,longitude))
        self.assertTrue(locality_conflict('moscow','Дубна, Тверская улица, 1'))
        self.assertTrue(locality_conflict('saratov','Саратовская область, г. Энгельс, ул. Ленина'))
        self.assertTrue(locality_conflict('engels','Саратов, Лесная улица, 1'))
        self.assertFalse(locality_conflict('spb','Санкт-Петербург, проспект Энгельса, 1'))

    def test_categories(self):
        for text, expected in [('Продаётся 1/2 доли квартиры','share'),('В продаже доля квартиры','share'),
                               ('Продам комнату в общежитии','room'), ('Комната 14 м²','room'),
                               ('Продаётся на торгах','auction'), ('Возможен торг, без долей',None),
                               ('Две комнаты изолированы',None)]:
            self.assertEqual(kind(dict(description=text)), expected)
        self.assertEqual(review_reason('moscow',{},3_000_000,100),'ppm2')
        self.assertEqual(review_reason('moscow',{},8_000_000,8),'area')

    def test_ttl(self):
        now = datetime.now(timezone.utc)
        for state, checked, expected in [('observed',now,'active'),('observed',now-timedelta(hours=24),'active'),
              ('observed',now-timedelta(hours=25),'stale'),('unknown',now,'unchecked'),
              ('withdrawn',None,'withdrawn'),('observed',None,'unchecked'),
              ('observed',now+timedelta(days=1),'unchecked')]:
            self.assertEqual(availability(state,checked,now),expected)

    def test_quality_projection_is_not_trusted_after_input_or_output_change(self):
        import csv
        import os
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from ml_service.api import quality_projection as q
        from ml_service.api.valuation_catalog import Catalog
        with TemporaryDirectory() as tmp, patch.dict(os.environ, GEOESTATE_QUALITY_DIR=tmp):
            path = Path(tmp)/'enriched_listings.csv'
            with path.open('w') as f:
                w = csv.writer(f)
                w.writerow(['url','address','description','latitude','longitude','area_total','price','_scope_result'])
                w.writerow(['https://realty.yandex.ru/offer/123/','Москва, Тестовая, 1','Продам комнату',55.75,37.61,35,8000000,'ok'])
            before = Catalog(path,(), 'moscow')
            self.assertEqual(before.by_id['yandex','123'].review_reason,'room')
            q.build('moscow',path,Path(tmp))
            index = q.select('moscow',path)
            self.assertNotEqual(path,index)
            self.assertEqual(Catalog(path,(), 'moscow').by_id,before.by_id)
            original = path.read_bytes()
            path.write_bytes(original+b'\n')
            self.assertEqual(path,q.select('moscow',path))
            path.write_bytes(original)
            index.write_text('broken')
            self.assertEqual(path,q.select('moscow',path))

    def test_bad_check(self):
        from ml_service.api.offer_quality import failed_check
        for value in (False,0,'false','0'):
            self.assertTrue(failed_check({'success':value}))
        self.assertTrue(failed_check({'error':'timeout'}))
        self.assertFalse(failed_check({'success':True}))
        for invalid in ('not a date',12,{}):
            self.assertEqual(availability('observed',invalid),'unchecked')

    def test_repost_real_catalogue(self):
        from ml_service.api import quality_projection as q
        from ml_service.api.valuation_catalog import Catalog
        import csv,os
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from unittest.mock import patch
        with TemporaryDirectory() as tmp, patch.dict(os.environ,GEOESTATE_QUALITY_DIR=tmp):
            path=Path(tmp)/'enriched_listings.csv'
            base=dict(address='Москва, Тестовая улица, 12',latitude=55.75,longitude=37.61,price=9000000,
                      rooms=2,area_total=45,area_kitchen=10,area_living=25,floor=4,floors_total=9,
                      is_closed=0,is_newbuilding=0,last_checked_at='2026-12-01T10:00:00+00:00',
                      description='Продаётся квартира на тихой улице рядом с метро. Большая кухня, две комнаты, просторная прихожая и застеклённая лоджия. Удобный выезд на проспект, рядом детский сад и школа.')
            with path.open('w') as f:
                writer=csv.DictWriter(f,fieldnames=[*base,'url'])
                writer.writeheader()
                for i,changes in enumerate([{},dict(price=9200000),dict(area_kitchen=9),dict(is_newbuilding=1,price=9700000)],101):
                    writer.writerow({**base,**changes,'url':f'https://realty.yandex.ru/offer/{i}/'})
            for projected in (False,True):
                if projected:
                    q.build('moscow',path,Path(tmp))
                    self.assertNotEqual(path,q.select('moscow',path))
                cat=Catalog(path,(),'moscow')
                self.assertEqual(len(cat.by_id),4)
                result=cat.nearby('moscow',55.75,37.61,45,2,'101','yandex')
                self.assertEqual({i.offer_id for i in result.items},{'103','104'})

    def test_outside_edge_no_nearby_or_inference(self):
        from fastapi.testclient import TestClient
        from ml_service.api.main import app
        client=TestClient(app)
        for city,y,x in [('saratov',51.61362255,46.02127182),('spb',59.85927463,30.50503595),('moscow',55.69737441,37.92396582)]:
            data=dict(city=city,latitude=y,longitude=x,rooms=1)
            self.assertEqual(client.get('/api/v1/valuation-catalog/nearby',params=dict(data,area=40)).json()['items'],[])
            for endpoint in ('predict','explain'):
                res=client.post('/api/v1/'+endpoint,json=dict(data,area_total=40))
                self.assertEqual(res.status_code,422)
                self.assertIn('покрытия',res.json()['detail'])
