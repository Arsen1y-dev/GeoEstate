import unittest
from ml_service.api.valuation_catalog import valuation_fields
from ml_service.api.schemas import ApartmentFeatureInput

class Features(unittest.TestCase):
    def test_selective(self):
        data=valuation_fields(dict(seller_name='x',seller_phone='x',description='x',price=1,area_kitchen='8.5',area_living='20.5',building_year='2000.0',building_type='кирпичный',elevator_passenger_count='0',is_apartments='false'),40)
        self.assertEqual(data,dict(building_year=2000,area_living=20.5,area_kitchen=8.5,building_type='brick',has_passenger_elevator=False,is_apartments=False))
        self.assertFalse(valuation_fields(dict(area_living=30,area_kitchen=15,housing_class='x',ceiling_height=99),40))
    def test_invalid(self):
        for bad in [dict(floor=4,floors_total=3),dict(area_total=35,area_living=30,area_kitchen=10)]:
            with self.assertRaises(ValueError):ApartmentFeatureInput(**bad)
        ApartmentFeatureInput(floor=15)
        ApartmentFeatureInput(floor=9,floors_total=9)
