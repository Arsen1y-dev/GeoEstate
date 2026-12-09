"""Unit-тесты схемы, маппинга, фильтрации ссылок и межсайтового аудита полноты."""

import unittest

from parser.audit_inspector import AuditInspector
from parser.details_collector import _is_captcha_or_block, detect_source, extract_offer_key, is_valid_offer_url
from parser.extractors.avito import AvitoExtractor
from parser.extractors.base import BaseExtractor
from parser.extractors.cian import CianExtractor
from parser.extractors.yandex import YandexExtractor
from parser.fix_addresses import apply_cache, collect_local_and_missing, is_office_placeholder
from parser.schema import RealEstateOffer, describes_fractional_sale


class DummyExtractor(BaseExtractor):
    def extract(self, driver, url: str):
        return None


class MockCianDriver:
    def __init__(self, offer_data):
        self.offer_data = offer_data

    def find_elements(self, by, value):
        return []

    def execute_script(self, script):
        return self.offer_data


class TestParserCompleteness(unittest.TestCase):
    def setUp(self):
        self.ext = DummyExtractor("moscow", 55.7558, 37.6176)

    def test_fractional_sale_in_description(self):
        self.assertTrue(describes_fractional_sale("Продаются 46/100 доли в трехкомнатной квартире."))
        for description in ("Без детских долей.", "Не продаётся 1/2 доля.",
                            "Продаются 2/2 доли.", "Квартира целиком. В собственности 1/2 доли.", None):
            self.assertFalse(describes_fractional_sale(description))

    def test_url_validation_and_keys(self):
        self.assertTrue(is_valid_offer_url("https://realty.yandex.ru/offer/1001166535369304602/"))
        self.assertTrue(is_valid_offer_url("https://www.avito.ru/balashiha/kvartiry/2-k._kvartira_372_m_55_et._8331266108"))
        self.assertFalse(is_valid_offer_url("https://www.avito.ru/vidnoe/kvartiry/prodam/vtorichka/street/prospekt_leninskogo_komsomola/1898-ASgBAgECA"))
        self.assertTrue(is_valid_offer_url("https://spb.cian.ru/sale/flat/270932301/"))

        self.assertEqual(detect_source("https://spb.cian.ru/sale/flat/270932301/"), "cian")
        self.assertEqual(extract_offer_key("https://spb.cian.ru/sale/flat/270932301/"), "cian:270932301")
        self.assertEqual(extract_offer_key("https://www.avito.ru/moskva/kvartiry/1-k._183_m_8423452449"), "avito:8423452449")

    def test_elevator_false_when_no(self):
        offer = {"offer_id": "1", "url": "https://avito.ru/1_123456", "source": "avito", "city": "moscow", "title": "2-к. кв."}
        raw = {"пассажирский лифт": "нет", "грузовой лифт": "нет", "тип комнат": "изолированные"}
        mapped = {k for k, v in raw.items() if self.ext.map_spec_pair(offer, k, v)}
        res = self.ext.finalize_offer(offer, raw, mapped)
        self.assertFalse(res.has_elevator)
        self.assertEqual(res.elevator_passenger_count, 0)
        self.assertEqual(res.elevator_cargo_count, 0)
        self.assertEqual(res.room_type, "изолированные")
        self.assertEqual(res.completeness_score, 1.0)

    def test_metro_cleaning_and_share_detection(self):
        offer = {
            "offer_id": "2",
            "url": "https://www.avito.ru/vidnoe/kvartiry/dolya_2-k._kvartira_60_m_33_et._8409514775",
            "source": "avito",
            "city": "moscow",
            "title": "Доля: 2-к. квартира, 60 м², 3/3 эт.",
            "price": 3000000.0,
            "area_total": 60.0,
            "metro_station": "Раменки 10 мин.",
        }
        res = self.ext.finalize_offer(offer, {}, set())
        self.assertTrue(res.is_share)
        self.assertEqual(res.metro_station, "Раменки")
        self.assertEqual(res.metro_time_min, 10)

    def test_audit_inspector_multisource_and_pollution(self):
        o1 = RealEstateOffer(
            offer_id="1", url="https://realty.yandex.ru/offer/1/", source="yandex", city="moscow",
            price=10_000_000, area_total=40.0, latitude=55.7, longitude=37.6, is_newbuilding=False,
            description="Хорошая квартира", raw_parameters={"а": "1", "б": "2"}, unmapped_parameters={"б": "2"},
            page_specs_count=2, mapped_specs_count=1, completeness_score=0.5,
        )
        o2 = RealEstateOffer(
            offer_id="2", url="https://www.avito.ru/moskva/kvartiry/1_222222", source="avito", city="moscow",
            price=12_000_000, area_total=45.0, latitude=55.71, longitude=37.61, is_newbuilding=True,
            description="Выберите профессионального помощника в сделках с недвижимостью",
            raw_parameters={"а": "1"}, unmapped_parameters={}, page_specs_count=1, mapped_specs_count=1, completeness_score=1.0,
        )
        rep = AuditInspector.inspect([o1, o2])
        self.assertEqual(rep.total_offers, 2)
        self.assertEqual(rep.polluted_descriptions_count, 1)
        self.assertIn("yandex", rep.source_stats)
        self.assertIn("avito", rep.source_stats)
        md = rep.to_markdown()
        self.assertIn("Сравнение по площадкам", md)
        self.assertIn("Сравнение по типам квартир", md)
        self.assertIn("вторичка", rep.segment_stats)
        self.assertIn("новостройка", rep.segment_stats)

    def test_extended_spec_mappings_and_empty_completeness(self):
        offer = {
            "offer_id": "3",
            "url": "https://realty.yandex.ru/offer/3/",
            "source": "yandex",
            "city": "moscow",
            "title": "2-к. апартаменты",
        }
        raw = {
            "апартаменты": "Апартаменты",
            "300 квартир": "300 квартир",
            "несколько санузлов": "Несколько санузлов",
            "17 м² 12 м²": "17 м² 12 м²",
            "корпус, строение": "Корпус 2",
            "дополнительно": "гардеробная",
            "онлайн показ": "онлайн показ",
            "объявление снято или устарело": "Объявление снято или устарело",
        }
        mapped = {k for k, v in raw.items() if self.ext.map_spec_pair(offer, k, v)}
        res = self.ext.finalize_offer(offer, raw, mapped)
        self.assertTrue(res.is_apartments)
        self.assertEqual(res.flats_in_building, 300)
        self.assertEqual(res.bathroom_type, "несколько")
        self.assertEqual(res.room_areas, "17 м² 12 м²")
        self.assertEqual(res.building_corpus, "Корпус 2")
        self.assertIn("гардеробная", res.additional_features)
        self.assertIn("онлайн показ", res.additional_features)
        self.assertTrue(res.is_closed)
        self.assertEqual(res.completeness_score, 1.0)
        self.assertEqual(res.unmapped_parameters, {})

        empty_offer = {
            "offer_id": "4",
            "url": "https://www.avito.ru/moskva/kvartiry/1_444444",
            "source": "avito",
            "city": "moscow",
        }
        empty_res = self.ext.finalize_offer(empty_offer, {}, set())
        self.assertEqual(empty_res.page_specs_count, 0)
        self.assertEqual(empty_res.completeness_score, 0.0)

    def test_cian_extractor_structured_data(self):
        cian_ext = CianExtractor("spb", 59.9311, 30.3609)
        sample_data = {
            "pageHelmetData": {"title": "Продается 2-комн. кв., 54 м²"},
            "offer": {
                "roomsCount": 2,
                "priceTotalRur": 14_500_000,
                "totalArea": 54.0,
                "areaParts": {"livingArea": 30.5, "kitchenArea": 11.0},
                "floorNumber": 7,
                "building": {
                    "floorsCount": 16,
                    "buildYear": 2019,
                    "ceilingHeight": 2.8,
                    "materialType": "monolithBrick",
                    "hasGarbageChute": False,
                },
                "passengerLiftsCount": 1,
                "cargoLiftsCount": 1,
                "repairType": "euro",
                "windowsViewType": "yardAndStreet",
                "balconiesCount": 1,
                "loggiasCount": 0,
                "separateWcsCount": 1,
                "combinedWcsCount": 0,
                "bargainTerms": {"mortgageAllowed": True, "saleType": "free"},
                "newbuilding": {"name": "ЖК Нева"},
                "geo": {
                    "coordinates": {"lat": 59.94, "lng": 30.35},
                    "address": [{"fullName": "Санкт-Петербург"}, {"fullName": "ул. Морская, 5"}],
                    "undergrounds": [{"name": "Василеостровская", "travelTime": 8, "travelType": "walk"}],
                },
                "description": "Светлая квартира с евроремонтом.",
                "photos": [{"id": 1}, {"id": 2, "isCianLayout": True}],
                "isByHomeowner": True,
                "publicationDate": 1700000000,
            },
            "bti": {"houseData": {"seriesName": "Индивидуальный проект", "entrances": 4, "flatCount": 320, "isEmergency": False}},
            "priceInfo": {"pricePerSquareValue": 268518.5},
            "agent": {"name": "Иван"},
            "stats": {"totalViewsFormattedString": "125 просмотров"},
            "features": [{"features": [{"label": "Высота потолков", "value": "2,8 м"}]}],
            "factoids": [{"title": "Год постройки", "value": "2019"}],
        }
        driver = MockCianDriver(sample_data)
        res = cian_ext.extract(driver, "https://spb.cian.ru/sale/flat/270932301/")
        self.assertIsNotNone(res)
        self.assertEqual(res.source, "cian")
        self.assertEqual(res.offer_id, "270932301")
        self.assertEqual(res.building_type, "кирпично-монолитный")
        self.assertEqual(res.renovation, "евроремонт")
        self.assertEqual(res.windows_view, "во двор и на улицу")
        self.assertEqual(res.bathroom_type, "раздельный")
        self.assertEqual(res.balcony_type, "Балкон")
        self.assertEqual(res.metro_station, "Василеостровская")
        self.assertEqual(res.metro_time_min, 8)
        self.assertEqual(res.metro_transport_type, "пешком")
        self.assertEqual(res.residential_complex, "ЖК Нева")
        self.assertTrue(res.has_floor_plan)
        self.assertEqual(res.photos_count, 2)
        self.assertEqual(res.views_count, 125)
        self.assertEqual(res.flats_in_building, 320)
        self.assertEqual(res.completeness_score, 1.0)

    def test_phone_mapping_avito_district_metro_and_cian_captcha(self):
        offer = {"offer_id": "5", "url": "https://realty.yandex.ru/offer/5/", "source": "yandex", "city": "saratov"}
        self.assertTrue(self.ext.map_spec_pair(offer, "телефон", "Телефон"))
        self.assertIn("Телефон", offer["additional_features"])
        self.assertTrue(self.ext.map_spec_pair(offer, "мебели нет", "Мебели нет"))
        self.assertFalse(offer["has_furniture"])
        self.assertTrue(self.ext.map_spec_pair(offer, "первичная продажа вторички", "Первичная продажа вторички"))
        self.assertEqual(offer["sale_method"], "Первичная продажа вторички")
        self.assertFalse(offer["is_newbuilding"])
        self.assertTrue(self.ext.map_spec_pair(offer, "две лоджии", "Две лоджии"))
        self.assertEqual(offer["balcony_type"], "Две лоджии")
        self.assertTrue(self.ext.map_spec_pair(offer, "в 2-к квартире", "1 комната"))
        self.assertEqual(offer["rooms"], 1)
        self.assertTrue(self.ext.map_spec_pair(offer, "запланирован снос", "да"))
        self.assertTrue(offer["house_emergency"])
        self.assertIn("запланирован снос", offer["additional_features"])
        self.assertTrue(self.ext.map_spec_pair(offer, "14 м² каждая комната", "14 м² каждая комната"))
        self.assertEqual(offer["room_areas"], "14 м² каждая комната")
        self.assertTrue(self.ext.map_spec_pair(offer, "на полу ламинат", "На полу ламинат"))
        self.assertIn("На полу ламинат", offer["additional_features"])
        self.assertTrue(self.ext.map_spec_pair(offer, "в доме", "2 этажа"))
        self.assertEqual(offer["floors_total"], 2)
        self.assertTrue(self.ext.map_spec_pair(offer, "реконструкция в 1963 г.", "Реконструкция в 1963 г."))
        self.assertIn("Реконструкция в 1963 г.", offer["additional_features"])
        self.assertTrue(self.ext.map_spec_pair(offer, "комфорт+", "Комфорт+"))
        self.assertEqual(offer["housing_class"], "Комфорт+")
        self.assertTrue(self.ext.map_spec_pair(offer, "сигнализация", "Сигнализация"))
        self.assertIn("Сигнализация", offer["additional_features"])

        avito_ext = AvitoExtractor("spb", 59.9311, 30.3609)
        st, tm, tr = avito_ext.extract_metro_from_refs([{"content": "р-н Красносельский"}])
        self.assertIsNone(st)
        self.assertIsNone(tm)
        st2, tm2, tr2 = avito_ext.extract_metro_from_refs([
            {"content": "р-н Выборгский"},
            {"content": "Проспект Просвещения", "colors": ["#0066CC"], "afterWithIcon": {"text": "16–20 мин.", "iconName": "walk"}},
        ])
        self.assertEqual(st2, "Проспект Просвещения")
        self.assertEqual(tm2, 18)
        self.assertEqual(tr2, "пешком")

        class CaptchaDriver:
            current_url = "https://spb.cian.ru/xpvnsulc/?back_location=https%3A%2F%2Fspb.cian.ru%2Fsale%2Fflat%2F1%2F"
            title = ""

            def execute_script(self, script):
                return "Мы хотим убедиться, что имеем дело именно с вами, а не с ботом."

        self.assertTrue(_is_captcha_or_block(CaptchaDriver(), "cian"))

    def test_yandex_ignores_organization_json_ld_address(self):
        ext = YandexExtractor("spb", 59.93, 30.31)
        payloads = [
            '{"@type":"Organization","name":"Яндекс Недвижимость","address":{"addressLocality":"Москва","streetAddress":"Садовническая ул., 82, с2"}}',
            '{"@type":"Apartment","name":"2-к. кв.","address":{"addressLocality":"Кудрово","streetAddress":"Каштановая аллея, 3"}}',
        ]

        class MockJsonLdDriver:
            def execute_script(self, script):
                return payloads

        data, _ = ext.parse_json_ld(MockJsonLdDriver())
        self.assertEqual(data["address"], "Кудрово, Каштановая аллея, 3")
        self.assertEqual(data["title"], "2-к. кв.")

    def test_fix_addresses_offline_resolution_and_backup_apply(self):
        import csv
        import json
        import tempfile
        from pathlib import Path

        self.assertTrue(is_office_placeholder("Москва, Садовническая ул., 82, с2"))
        self.assertFalse(is_office_placeholder("Москва, Садовническая набережная, 7"))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            spb_dir = root / "spb"
            spb_dir.mkdir(parents=True)
            fieldnames = list(RealEstateOffer.model_fields.keys())
            o1 = RealEstateOffer(
                offer_id="1", url="https://realty.yandex.ru/offer/1/", source="yandex", city="spb",
                address="Кудрово, Каштановая аллея, 3", latitude=59.91612, longitude=30.51228,
            ).to_flat_dict()
            o2 = RealEstateOffer(
                offer_id="2", url="https://realty.yandex.ru/offer/2/", source="yandex", city="spb",
                address="Москва, Садовническая ул., 82, с2", latitude=59.91612, longitude=30.51228,
                metro_station="р-н Красносельский",
            ).to_flat_dict()

            (spb_dir / "details.jsonl").write_text(
                "\n".join(json.dumps(r, ensure_ascii=False) for r in (o1, o2)) + "\n", encoding="utf-8"
            )
            with open(spb_dir / "details.csv", "w", encoding="utf-8", newline="") as f:
                w = csv.DictWriter(f, fieldnames=fieldnames)
                w.writeheader()
                w.writerow(o1)
                w.writerow(o2)

            cache_p = root / "address_fix_cache.json"
            cache, missing = collect_local_and_missing(root, cache_p)
            self.assertEqual(len(missing), 0)
            cache_p.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")

            apply_cache(root, cache_p, ["spb"])
            updated = [json.loads(l) for l in (spb_dir / "details.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
            self.assertEqual(len(updated), 2)
            self.assertEqual(updated[1]["address"], "Кудрово, Каштановая аллея, 3")
            self.assertIsNone(updated[1]["metro_station"])
            self.assertTrue(any(p.name.startswith("details.backup_addrfix_") for p in spb_dir.iterdir()))

    def test_developer_names_do_not_collide_with_balcony_or_yard(self):
        ext = YandexExtractor("moscow", 55.7558, 37.6176)

        cases = [
            ("застройщик", "Застройщик СЗ «Суплекс Технолоджис»", "СЗ «Суплекс Технолоджис»"),
            (
                "Застройщики Фонд развития территорий, Urban Group",
                "Застройщики Фонд развития территорий, Urban Group",
                "Фонд развития территорий, Urban Group",
            ),
            (
                "Застройщики Стройпромавтоматика, ГрадоСтройПроект, ЖИЛСОЦСТРОЙ",
                "Застройщики Стройпромавтоматика, ГрадоСтройПроект, ЖИЛСОЦСТРОЙ",
                "Стройпромавтоматика, ГрадоСтройПроект, ЖИЛСОЦСТРОЙ",
            ),
            ("застройщик", "Застройщик Петродворцовая резиденция", "Петродворцовая резиденция"),
            ("застройщик", "Застройщик ГК «ТЕРРИТОРИЯ»", "ГК «ТЕРРИТОРИЯ»"),
        ]
        for lbl, val, expected_dev in cases:
            offer_dict = {}
            self.assertTrue(ext.map_spec_pair(offer_dict, lbl, val))
            self.assertEqual(offer_dict.get("developer"), expected_dev)
            self.assertIsNone(offer_dict.get("balcony_type"))
            self.assertIsNone(offer_dict.get("yard_type"))
            self.assertIsNone(offer_dict.get("building_series"))

        # Реальные характеристики балкона, двора, техники и нормализации
        normal = {}
        self.assertTrue(ext.map_spec_pair(normal, "балкон", "балкон, лоджия"))
        self.assertTrue(ext.map_spec_pair(normal, "двор", "закрытая территория"))
        self.assertTrue(ext.map_spec_pair(normal, "техника", "Встроенной техники нет"))
        self.assertTrue(ext.map_spec_pair(normal, "ремонт", "косметический"))
        self.assertTrue(ext.map_spec_pair(normal, "способ продажи", "ДДУ по ФЗ 214"))
        self.assertTrue(ext.map_spec_pair(normal, "срок сдачи", "Комфорт Срок сдачи 2 кв. 2027 Есть сданные"))
        self.assertEqual(normal.get("balcony_type"), "Балкон и лоджия")
        self.assertEqual(normal.get("yard_type"), "Закрытая территория")
        self.assertFalse(normal.get("has_appliances"))
        self.assertEqual(normal.get("renovation"), "косметический ремонт")
        self.assertEqual(normal.get("sale_method"), "214 ФЗ")
        self.assertEqual(normal.get("completion_term"), "2 кв. 2027")

        # Консистентность floor > floors_total и округления area_living
        fin = ext.finalize_offer(
            {
                "offer_id": "99",
                "url": "https://realty.yandex.ru/offer/99/",
                "source": "yandex",
                "city": "moscow",
                "floor": 38,
                "floors_total": 37,
                "area_total": 459.27,
                "area_living": 459.3,
                "description": "Квартира на 38-м этаже 41 этажного дома.",
            },
            {"общая": "459,3 м²"},
            {"общая"},
        )
        self.assertEqual(fin.floors_total, 41)
        self.assertEqual(fin.area_living, 459.27)

        # Защита от опечатки площади ("3 м²" у 3-комн. квартиры), но сохранение реальной 6.1 м² студии
        typo_fin = ext.finalize_offer(
            {
                "offer_id": "100",
                "url": "https://realty.yandex.ru/offer/100/",
                "source": "yandex",
                "city": "moscow",
                "rooms": 3,
                "price": 14500000.0,
                "area_total": 3.0,
                "area_kitchen": 12.0,
            },
            {"общая": "3 м²"},
            {"общая"},
        )
        self.assertIsNone(typo_fin.area_total)
        self.assertIsNone(typo_fin.price_per_m2)

        studio_fin = ext.finalize_offer(
            {
                "offer_id": "101",
                "url": "https://realty.yandex.ru/offer/101/",
                "source": "yandex",
                "city": "spb",
                "rooms": 0,
                "price": 2650000.0,
                "area_total": 6.1,
            },
            {"общая": "6,1 м²"},
            {"общая"},
        )
        self.assertEqual(studio_fin.area_total, 6.1)
        self.assertIsNotNone(studio_fin.price_per_m2)

        # Новые юридические и комнатные поля Циан
        cian_specs = {}
        self.assertTrue(ext.map_spec_pair(cian_specs, "несовершеннолетние собственники", "Нет"))
        self.assertTrue(ext.map_spec_pair(cian_specs, "материнский капитал при покупке", "Не использовался"))
        self.assertTrue(ext.map_spec_pair(cian_specs, "перепланировка", "Не было"))
        self.assertTrue(ext.map_spec_pair(cian_specs, "комнат в квартире", "4"))
        self.assertTrue(ext.map_spec_pair(cian_specs, "комнат в продажу", "1"))
        self.assertEqual(cian_specs.get("rooms"), 4)
        self.assertTrue(cian_specs.get("is_share"))
        self.assertIn("перепланировка: Не было", cian_specs.get("additional_features", ""))

    def test_telegram_notifier_dotenv_and_captcha_alert(self):
        import io
        import json
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from parser.telegram_notifier import TelegramNotifier

        with tempfile.TemporaryDirectory() as td:
            empty_env = Path(td) / ".env"
            with patch.dict("os.environ", {}, clear=True):
                disabled = TelegramNotifier(env_path=empty_env)
                self.assertFalse(disabled.enabled)
                self.assertFalse(disabled.notify_captcha("Москва", "avito", "https://avito.ru/1"))

            env_file = Path(td) / ".env"
            env_file.write_text(
                "# comment\nTELEGRAM_BOT_TOKEN=123:TESTTOKEN\nTELEGRAM_CHAT_ID=987654321\n",
                encoding="utf-8",
            )
            with patch.dict("os.environ", {}, clear=True):
                notifier = TelegramNotifier(env_path=env_file)
                self.assertTrue(notifier.enabled)
                self.assertEqual(notifier.bot_token, "123:TESTTOKEN")
                self.assertEqual(notifier.chat_id, "987654321")

                captured = []

                class _FakeResp(io.BytesIO):
                    def __enter__(self):
                        return self
                    def __exit__(self, *args):
                        return False

                def fake_urlopen(req, timeout=10):
                    captured.append((req.full_url, req.data, req.headers))
                    return _FakeResp(json.dumps({"ok": True, "result": {}}).encode("utf-8"))

                class _FakeDriver:
                    def get_screenshot_as_png(self):
                        return b"\x89PNG\r\n\x1a\nFAKEPNG"

                with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                    ok_photo = notifier.notify_captcha(
                        city="Санкт-Петербург",
                        source="cian",
                        url="https://spb.cian.ru/sale/flat/1/",
                        timeout_sec=300,
                        headless=False,
                        driver=_FakeDriver(),
                    )
                    ok_res = notifier.notify_captcha_resolved("Санкт-Петербург", "cian")

                self.assertTrue(ok_photo)
                self.assertTrue(ok_res)
                self.assertIn("/sendPhoto", captured[0][0])
                self.assertIn(b"FAKEPNG", captured[0][1])
                self.assertIn("/sendMessage", captured[1][0])

    def test_avito_url_region_prefilter(self):
        from parser.details_collector import is_avito_url_in_region

        self.assertTrue(is_avito_url_in_region("https://www.avito.ru/saratov/kvartiry/1-k_1234567", "saratov"))
        self.assertTrue(is_avito_url_in_region("https://www.avito.ru/engels/kvartiry/1-k_1234567", "saratov"))
        self.assertFalse(is_avito_url_in_region("https://www.avito.ru/lipetsk/kvartiry/1-k_1234567", "saratov"))
        self.assertFalse(is_avito_url_in_region("https://www.avito.ru/penzenskaya_oblast_zarechnyy/kvartiry/1-k_1234567", "saratov"))

        self.assertTrue(is_avito_url_in_region("https://www.avito.ru/sankt-peterburg/kvartiry/1-k_1234567", "spb"))
        self.assertTrue(is_avito_url_in_region("https://www.avito.ru/leningradskaya_oblast_kirovsk/kvartiry/1-k_1234567", "spb"))
        self.assertFalse(is_avito_url_in_region("https://www.avito.ru/vologda/kvartiry/1-k_1234567", "spb"))
        self.assertFalse(is_avito_url_in_region("https://www.avito.ru/petrozavodsk/kvartiry/1-k_1234567", "spb"))

        self.assertTrue(is_avito_url_in_region("https://www.avito.ru/moskva/kvartiry/1-k_1234567", "moscow"))
        self.assertTrue(is_avito_url_in_region("https://realty.yandex.ru/offer/1234567/", "saratov"))

    def test_avito_page_load_diagnostics_and_retry_on_details_and_links(self):
        from unittest.mock import patch
        from parser.avito_links_collector import AvitoLinksCollector
        from parser.config import CITIES_CONFIG, ParserSettings
        from parser.details_collector import DetailsCollector
        from parser.extractors.avito import (
            AVITO_RELOAD_DELAY_SEC,
            diagnose_avito_page_load,
        )

        offer_url = "https://www.avito.ru/saratov/kvartiry/1-k._kvartira_35_m_59_et._8446790781"
        listing_url = "https://www.avito.ru/saratov/kvartiry/prodam/vtorichka?p=1"

        class _ProbeDriver:
            def __init__(self, current_url, title, probe):
                self.current_url = current_url
                self.title = title
                self._probe = probe

            def execute_script(self, script):
                if "slice(0, 600)" in script:
                    return self._probe.get("bodyHead", "")
                return self._probe

        ok_probe = {
            "readyState": "complete",
            "bodyHead": "1-к. квартира, 35 м², 5/9 эт. Цена 3 500 000 ₽ Саратов",
            "bodyLen": 1200,
            "hasH1": True,
            "h1Text": "1-к. квартира, 35 м², 5/9 эт.",
            "hasBuyerItem": True,
            "buyerItemId": "8446790781",
            "hasParams": True,
            "hasListingItems": False,
            "hasEmptyListing": False,
        }
        self.assertIsNone(diagnose_avito_page_load(_ProbeDriver(offer_url, "1-к. квартира", ok_probe), offer_url))

        # Виджет "что-то пошло не так" на валидной странице с buyerItem не должен вызывать ложный рефреш
        widget_err_probe = dict(ok_probe, bodyHead="1-к. квартира ... Что-то пошло не так при загрузке карты")
        self.assertIsNone(diagnose_avito_page_load(_ProbeDriver(offer_url, "1-к. квартира", widget_err_probe), offer_url))

        # Ошибка браузера / пустая страница / редирект / ошибка сервера
        self.assertEqual(
            diagnose_avito_page_load(_ProbeDriver("chrome-error://chromewebdata/", "", ok_probe), offer_url),
            "invalid_or_error_url",
        )
        broken_probe = dict(ok_probe, hasBuyerItem=False, hasParams=False, hasH1=False, bodyHead="Что-то пошло не так. Попробуйте обновить страницу")
        self.assertEqual(
            diagnose_avito_page_load(_ProbeDriver(offer_url, "Ошибка", broken_probe), offer_url),
            "page_error_marker",
        )
        self.assertEqual(
            diagnose_avito_page_load(_ProbeDriver("https://www.avito.ru/", "Авито", dict(ok_probe, hasBuyerItem=False, hasParams=False)), offer_url),
            "unexpected_redirect",
        )
        self.assertEqual(
            diagnose_avito_page_load(_ProbeDriver(offer_url, "Авито", dict(ok_probe, readyState="loading", hasBuyerItem=False, hasParams=False, hasH1=False, bodyLen=0)), offer_url),
            "document_still_loading",
        )
        # 404 и капча возвращают None (обрабатываются своей логикой, без перезагрузок)
        self.assertIsNone(
            diagnose_avito_page_load(_ProbeDriver(offer_url, "Страница не найдена — 404", dict(ok_probe, hasBuyerItem=False, hasParams=False)), offer_url)
        )
        self.assertIsNone(
            diagnose_avito_page_load(_ProbeDriver(offer_url, "Доступ ограничен", dict(ok_probe, hasBuyerItem=False, hasParams=False)), offer_url)
        )

        # Тест 1: DetailsCollector перезагружает неполную карточку через 3 сек (refresh) и успешно сохраняет со 2-й попытки
        class _SeqDriver:
            def __init__(self, steps):
                self.steps = steps
                self.idx = -1
                self.actions = []
                self.current_url = ""
                self.title = ""
                self._probe = {}
                self.page_source = ""

            def _advance(self, action):
                self.actions.append(action)
                self.idx += 1
                step = self.steps[min(self.idx, len(self.steps) - 1)]
                if step.get("raise_exc"):
                    raise step["raise_exc"]
                self.current_url = step["url"]
                self.title = step["title"]
                self._probe = step["probe"]
                self.page_source = step.get("page_source", "")

            def get(self, url):
                self._advance(("get", url))

            def refresh(self):
                self._advance(("refresh", self.current_url))

            def execute_script(self, script):
                if "slice(0, 600)" in script:
                    return self._probe.get("bodyHead", "")
                return self._probe

        incomplete_offer = RealEstateOffer(
            offer_id="8446790781", url=offer_url, source="avito", city="saratov",
            title="1-к. квартира", price=None, area_total=None, page_specs_count=0,
        )
        full_offer = RealEstateOffer(
            offer_id="8446790781", url=offer_url, source="avito", city="saratov",
            title="1-к. квартира, 35 м²", price=3_500_000.0, area_total=35.0,
            page_specs_count=15, mapped_specs_count=15, completeness_score=1.0,
        )

        class _SeqExtractor(BaseExtractor):
            def __init__(self, outputs):
                super().__init__("saratov", 51.53, 46.03)
                self.outputs = list(outputs)

            def extract(self, driver, url):
                return self.outputs.pop(0)

        collector = DetailsCollector(
            CITIES_CONFIG["saratov"],
            settings=ParserSettings(headless=True, delay_min=0.1, delay_max=0.1),
            source_filter="avito",
        )

        # Кейс A: попытка 0 неполная -> через 3 сек refresh -> попытка 1 успешна
        drv_a = _SeqDriver([
            {"url": offer_url, "title": "1-к. квартира", "probe": ok_probe},
            {"url": offer_url, "title": "1-к. квартира", "probe": ok_probe},
        ])
        sleeps_a = []
        with patch("parser.details_collector.time.sleep", side_effect=sleeps_a.append):
            offer_a, cap_a, issue_a = collector._load_and_extract_avito_offer(
                drv_a, _SeqExtractor([incomplete_offer, full_offer]), offer_url
            )
        self.assertIsNotNone(offer_a)
        self.assertEqual(offer_a.price, 3_500_000.0)
        self.assertFalse(cap_a)
        self.assertIsNone(issue_a)
        self.assertEqual([a[0] for a in drv_a.actions], ["get", "refresh"])
        self.assertEqual(sleeps_a.count(AVITO_RELOAD_DELAY_SEC), 1)

        # Кейс B: попытка 0 ошибка сети -> через 3 сек get -> попытка 1 редирект на главную -> через 3 сек get -> попытка 2 успешна
        drv_b = _SeqDriver([
            {"raise_exc": RuntimeError("net::ERR_CONNECTION_RESET")},
            {"url": "https://www.avito.ru/", "title": "Авито", "probe": dict(ok_probe, hasBuyerItem=False, hasParams=False)},
            {"url": offer_url, "title": "1-к. квартира", "probe": ok_probe},
        ])
        sleeps_b = []
        with patch("parser.details_collector.time.sleep", side_effect=sleeps_b.append):
            offer_b, cap_b, issue_b = collector._load_and_extract_avito_offer(
                drv_b, _SeqExtractor([full_offer]), offer_url
            )
        self.assertIsNotNone(offer_b)
        self.assertEqual(offer_b.area_total, 35.0)
        self.assertFalse(cap_b)
        self.assertIsNone(issue_b)
        self.assertEqual([a[0] for a in drv_b.actions], ["get", "get", "get"])
        self.assertEqual(sleeps_b.count(AVITO_RELOAD_DELAY_SEC), 2)

        # Кейс C: надпись "Страница не загрузилась из-за проблем с ..." и >2 перезагрузок (восстановление на 4-й перезагрузке)
        avito_conn_err = dict(
            ok_probe,
            hasBuyerItem=False,
            hasParams=False,
            hasH1=True,
            bodyHead="Страница не загрузилась из-за проблем с соединением. Попробуйте обновить",
        )
        self.assertEqual(
            diagnose_avito_page_load(_ProbeDriver(offer_url, "Авито", avito_conn_err), offer_url),
            "page_error_marker",
        )
        drv_c1 = _SeqDriver([
            {"url": offer_url, "title": "Авито", "probe": avito_conn_err},
            {"url": offer_url, "title": "Авито", "probe": avito_conn_err},
            {"url": offer_url, "title": "Авито", "probe": avito_conn_err},
            {"url": offer_url, "title": "Авито", "probe": avito_conn_err},
            {"url": offer_url, "title": "1-к. квартира", "probe": ok_probe},
        ])
        sleeps_c1 = []
        with patch("parser.details_collector.time.sleep", side_effect=sleeps_c1.append):
            offer_c1, cap_c1, issue_c1 = collector._load_and_extract_avito_offer(
                drv_c1, _SeqExtractor([full_offer]), offer_url
            )
        self.assertIsNotNone(offer_c1)
        self.assertFalse(cap_c1)
        self.assertIsNone(issue_c1)
        self.assertEqual([a[0] for a in drv_c1.actions], ["get", "refresh", "refresh", "refresh", "refresh"])
        self.assertEqual(sleeps_c1.count(AVITO_RELOAD_DELAY_SEC), 4)

        # Кейс C2: все 6 попыток (исходная + 5 перезагрузок через 3 сек) дают 502 Bad Gateway
        err_502 = dict(ok_probe, hasBuyerItem=False, hasParams=False, hasH1=False, bodyHead="502 Bad Gateway")
        drv_c = _SeqDriver([{"url": offer_url, "title": "502 Bad Gateway", "probe": err_502}])
        sleeps_c = []
        with patch("parser.details_collector.time.sleep", side_effect=sleeps_c.append):
            offer_c, cap_c, issue_c = collector._load_and_extract_avito_offer(
                drv_c, _SeqExtractor([]), offer_url
            )
        self.assertIsNone(offer_c)
        self.assertFalse(cap_c)
        self.assertEqual(issue_c, "page_error_marker")
        self.assertEqual([a[0] for a in drv_c.actions], ["get", "refresh", "refresh", "refresh", "refresh", "refresh"])
        self.assertEqual(sleeps_c.count(AVITO_RELOAD_DELAY_SEC), 5)

        # Кейс D: явный 404 НЕ тратит перезагрузки и паузы по 3 сек
        drv_d = _SeqDriver([
            {"url": offer_url, "title": "Страница не найдена — 404", "probe": dict(ok_probe, hasBuyerItem=False, hasParams=False)},
        ])
        sleeps_d = []
        with patch("parser.details_collector.time.sleep", side_effect=sleeps_d.append):
            offer_d, cap_d, issue_d = collector._load_and_extract_avito_offer(
                drv_d, _SeqExtractor([None]), offer_url
            )
        self.assertIsNone(offer_d)
        self.assertFalse(cap_d)
        self.assertIsNone(issue_d)
        self.assertEqual([a[0] for a in drv_d.actions], ["get"])
        self.assertEqual(sleeps_d.count(AVITO_RELOAD_DELAY_SEC), 0)

        # Кейс E: AvitoLinksCollector — 2 неудачные попытки, на 2-й перезагрузке (через 3 сек + 3 сек) выдача загрузилась
        empty_broken_listing = dict(ok_probe, hasBuyerItem=False, hasParams=False, hasH1=False, bodyLen=10, bodyHead="", hasListingItems=False)
        ok_listing = dict(ok_probe, hasBuyerItem=False, hasParams=False, hasListingItems=True, bodyHead="Купить квартиру в Саратове")
        drv_e = _SeqDriver([
            {"url": listing_url, "title": "Авито", "probe": empty_broken_listing},
            {"url": listing_url, "title": "Ошибка", "probe": broken_probe},
            {"url": listing_url, "title": "Квартиры в Саратове", "probe": ok_listing},
        ])
        links_collector = AvitoLinksCollector("saratov", settings=ParserSettings(headless=True, delay_min=0.1, delay_max=0.1))
        sleeps_e = []
        with (
            patch("parser.avito_links_collector.time.sleep", side_effect=sleeps_e.append),
            patch.object(links_collector, "_handle_captcha", return_value=False),
            patch.object(links_collector, "_extract_offer_links", return_value={offer_url}),
        ):
            extracted_links, links_issue = links_collector._load_and_extract_page_links(drv_e, listing_url)
        self.assertEqual(extracted_links, {offer_url})
        self.assertIsNone(links_issue)
        self.assertEqual([a[0] for a in drv_e.actions], ["get", "refresh", "refresh"])
        self.assertEqual(sleeps_e.count(AVITO_RELOAD_DELAY_SEC), 2)

    def test_details_collector_jsonl_resume_and_csv_migration(self):
        import csv
        import json
        import tempfile
        from pathlib import Path
        from parser.config import CityConfig
        from parser.details_collector import DetailsCollector

        fieldnames = list(RealEstateOffer.model_fields.keys())
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            cfg = CityConfig(
                name="Тест",
                slug="moscow",
                center_lat=55.7558,
                center_lng=37.6176,
                base_urls=[],
                output_dir=out_dir,
            )
            sample = RealEstateOffer(
                offer_id="900001",
                url="https://realty.yandex.ru/offer/900001/",
                source="yandex",
                city="moscow",
                title="1-к. кв., 40 м²",
                price=12_000_000.0,
                area_total=40.0,
            ).to_flat_dict()
            (out_dir / "details.jsonl").write_text(
                json.dumps(sample, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

            collector = DetailsCollector(cfg)
            # 1. При отсутствии details.csv ключи должны считываться из details.jsonl, а CSV восстанавливаться
            self.assertIn("yandex:900001", collector.get_processed_keys())
            write_header = collector._ensure_csv_schema_compatible(fieldnames)
            self.assertFalse(write_header)
            self.assertTrue(collector.csv_file.exists())
            with open(collector.csv_file, "r", encoding="utf-8", newline="") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["offer_id"], "900001")

            # 2. При устаревшем заголовке CSV создаётся backup и строки сохраняются в обновлённом CSV
            with open(collector.csv_file, "w", encoding="utf-8", newline="") as f:
                w = csv.DictWriter(f, fieldnames=["offer_id", "url", "source", "city"])
                w.writeheader()
                w.writerow({"offer_id": "900001", "url": sample["url"], "source": "yandex", "city": "moscow"})

            write_header2 = collector._ensure_csv_schema_compatible(fieldnames)
            self.assertFalse(write_header2)
            self.assertTrue(any(p.name.startswith("details.backup_") for p in out_dir.iterdir()))
            with open(collector.csv_file, "r", encoding="utf-8", newline="") as f:
                rows2 = list(csv.DictReader(f))
            self.assertEqual(len(rows2), 1)
            self.assertEqual(rows2[0]["offer_id"], "900001")


if __name__ == "__main__":
    unittest.main()
