import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from ml_service.api.inference import RealEstateInferenceEngine
from ml_service.api.schemas import ApartmentFeatureInput
from ml_service.price_features import (
    LOG_PPM,
    contributions_rub,
    housing_grade,
    location_features,
    price_rub,
)
from pipeline.feature_engineering.spatial_metrics import SpatialMetricsEngine


class PriceTransformTests(unittest.TestCase):
    def test_price_units_and_floor(self):
        logged = np.log([110_000.0, 125_000.0])
        prices = price_rub(logged, np.array([15.0, 60.0]), 2_000_000.0, LOG_PPM)
        np.testing.assert_allclose(prices, [2_000_000.0, 7_500_000.0])
        self.assertEqual(price_rub(5_000_000.0, 45, 1_000_000, "price"), 5_000_000.0)
        with self.assertRaises(ValueError):
            price_rub(5.0, 60, 1.0, "unknown")

    def test_decomposition_preserves_rubles(self):
        base = np.log(100_000.0)
        for area, values in ((50.0, [0.1, -0.1]), (60.0, [0.01, 0.05]), (15.0, [-0.3, 0.2])):
            expected, weights = contributions_rub(base, values, 1, area, 50.0, 2_000_000.0)
            self.assertAlmostEqual(expected, 5_000_000.0)
            self.assertAlmostEqual(
                expected + sum(weights), price_rub(base + sum(values), area, 2_000_000.0, LOG_PPM)
            )

    def test_location_features_in_batch_and_online(self):
        engine = SpatialMetricsEngine(
            {
                "schools": pd.DataFrame(
                    {
                        "lat": [55.750 + n * 0.001 for n in range(5)],
                        "lon": [37.6] * 5,
                    }
                )
            }
        )
        data = pd.DataFrame({"latitude": [np.nan, 55.75], "longitude": [37.61, 37.6]}, index=[3, 5])
        batch = location_features(data, engine)
        pd.testing.assert_frame_equal(batch.loc[[5]], location_features(data.loc[[5]], engine))
        self.assertTrue(batch.loc[3].isna().all())
        self.assertEqual(batch.loc[5, "osm_schools_count_350m"], 4)
        self.assertEqual(housing_grade(" БИЗНЕС "), 4)
        self.assertEqual(housing_grade(None), 0)


class PriceServingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.object(RealEstateInferenceEngine, "_preload_h3_from_clickhouse", return_value=0):
            cls.engine = RealEstateInferenceEngine()

    def test_quick_and_detailed_models(self):
        for city, latitude, longitude in [
            ("moscow", 55.7314, 37.5815),
            ("spb", 59.9664, 30.3115),
            ("saratov", 51.5245, 46.0489),
        ]:
            for mode in ("quick", "detailed"):
                with self.subTest(city=city, mode=mode):
                    details = (
                        {}
                        if mode == "quick"
                        else {"housing_class": "Комфорт", "building_year": 2017, "floor": 8}
                    )
                    inp = ApartmentFeatureInput(
                        city=city,
                        latitude=latitude,
                        longitude=longitude,
                        rooms=2,
                        area_total=62.0,
                        **details,
                    )
                    prediction = self.engine.predict(inp)
                    explanation = self.engine.explain(inp)
                    self.assertEqual(prediction.input_mode, mode)
                    self.assertEqual(prediction.predicted_price, explanation.predicted_price)
                    self.assertEqual(
                        round(prediction.predicted_price / 62), prediction.predicted_price_per_m2
                    )
                    values = {x.feature_name: x for x in explanation.shap_contributions}
                    self.assertIn("latitude", values)
                    self.assertIn("osm_schools_count_2500m", values)
                    self.assertNotIn("price", values)
                    if mode == "quick":
                        self.assertNotIn("building_year", values)
                    else:
                        self.assertEqual(values["housing_grade"].feature_value, 2)
                    total = explanation.base_value_rub + sum(x.shap_value_rub for x in values.values())
                    self.assertEqual(total, prediction.predicted_price)

    def test_price_adjustment_is_visible_and_additive(self):
        from ml_service.price_history import LocalPrices

        for details in ({}, {"floor": 3}):
            inp = ApartmentFeatureInput(
                city="moscow", latitude=55.751, longitude=37.62, rooms=2, area_total=53, **details
            )
            with patch.object(self.engine, "_local_prices", return_value=LocalPrices()):
                baseline = self.engine.predict(inp)
            analogs = LocalPrices(4, 2, 16_000_000, 15_000_000)
            with patch.object(self.engine, "_local_prices", return_value=analogs):
                pred = self.engine.predict(inp)
                explanation = self.engine.explain(inp)
            self.assertEqual(pred.comparable_count, 4)
            self.assertEqual(pred.repriced_count, 2)
            self.assertEqual(pred.predicted_price, baseline.predicted_price + pred.comparable_adjustment_rub)
            self.assertEqual(pred.predicted_price, explanation.predicted_price)
            values = {x.feature_name: x.shap_value_rub for x in explanation.shap_contributions}
            self.assertEqual(values["local_comparables"], pred.comparable_adjustment_rub)
            self.assertEqual(sum(values.values()) + explanation.base_value_rub, pred.predicted_price)
