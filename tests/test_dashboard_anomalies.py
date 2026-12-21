import unittest
from unittest.mock import patch

import pandas as pd
from fastapi.testclient import TestClient

from ml_service.api import main, radar_readonly
from types import SimpleNamespace
from ml_service.api.inference import RealEstateInferenceEngine


class DashboardAnomaliesTests(unittest.TestCase):
    def test_api_keeps_studio_distinct_from_unknown_rooms(self):
        engine = RealEstateInferenceEngine.__new__(RealEstateInferenceEngine)
        sample = {
            'address': 'Тестовый адрес', 'area_total': 25.0, 'price': 5_000_000,
            'predicted_price': 10_000_000, 'undervalued_pct': 50.0,
        }
        engine.anomalies_by_city = {'moscow': pd.DataFrame([
            {**sample, 'offer_id': 'studio', 'rooms': 0},
            {**sample, 'offer_id': 'unknown', 'rooms': None},
            {**sample, 'offer_id': 'two', 'rooms': 2},
        ])}
        engine.live_offer_overrides = {}
        eligible = {('yandex', key): {'address': 'Москва, Тестовый адрес', 'latitude': 55.75, 'longitude': 37.61, 'area_total': 25.0} for key in ('studio', 'two')}
        with patch.object(engine, '_build_offer_price_history', return_value=[]), patch.object(main, 'inference_engine', engine), patch.object(radar_readonly, '_data', return_value=SimpleNamespace(items=eligible)):
            # Do not enter the model-loading lifespan: the fixture supplies the in-memory engine.
            response = TestClient(main.app).get('/api/v1/anomalies?city=moscow')
        self.assertEqual(response.status_code, 200)
        rooms = {item['offer_id']: item['rooms'] for item in response.json()['items']}
        self.assertEqual(rooms, {'studio': 0, 'two': 2})
        self.assertEqual(response.json()['total_found'], 2)
