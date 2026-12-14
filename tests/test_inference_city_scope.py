from unittest import TestCase
from unittest.mock import patch

from ml_service.api import inference


class InferenceCityScopeTest(TestCase):
    def setUp(self):
        self.engine = inference.RealEstateInferenceEngine.__new__(inference.RealEstateInferenceEngine)
        self.engine.models = {city: object() for city in ('moscow','spb','saratov')}
        self.engine.explainers = {city: object() for city in self.engine.models}
        self.engine.spatial_engines = {city: object() for city in self.engine.models}
        self.engine.city_metadata = {city: {'trained_city': city} for city in self.engine.models}

    def test_own_model_for_each_trained_city_and_legacy_default(self):
        for query, city in [(None, 'moscow'), ('Москва', 'moscow'), ('spb','spb'), ('Саратов','saratov')]:
            with self.subTest(query=query):
                key, model, explainer, spatial, metadata = self.engine._get_city_engine_bundle(query)
                self.assertEqual(key, city)
                self.assertIs(model, self.engine.models[city])
                self.assertIs(explainer, self.engine.explainers[city])
                self.assertIs(spatial, self.engine.spatial_engines[city])
                self.assertEqual(metadata['trained_city'], city)

    def test_recognized_untrained_city_never_falls_back_to_any_loaded_model(self):
        # The HTTP layer owns the `engels` alias; isolate the engine behavior.
        for city in ('engels', 'saratov'):
            self.engine.models.pop(city, None)
            with patch.object(inference, '_normalize_city', return_value=city), self.assertRaises(inference.ModelCityUnavailable) as caught:
                self.engine._get_city_engine_bundle(city)
            self.assertEqual(caught.exception.city, city)

    def test_partially_loaded_model_must_not_look_ready_or_fallback(self):
        self.engine.explainers.pop('spb')
        with self.assertRaises(inference.ModelCityUnavailable) as caught:
            self.engine._get_city_engine_bundle('spb')
        self.assertEqual(caught.exception.city, 'spb')
