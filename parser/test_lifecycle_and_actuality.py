"""Unit-тесты жизненного цикла объявлений, headless Docker ChromeDriver и модуля проверки актуальности."""

from __future__ import annotations

import csv
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from parser.actuality_checker import (
    check_single_offer_actuality,
    reconcile_links_actuality,
    run_priority_actuality_batch,
)
from parser.chrome_driver import (
    build_chrome_options,
    create_driver,
    resolve_chrome_binary,
    resolve_chromedriver_path,
)
from parser.config import CityConfig, ParserSettings
from parser.details_collector import DetailsCollector, merge_rechecked_offer
from parser.extractors.yandex import YandexExtractor, is_yandex_closed_page
from parser.links_collector import LinksCollector
from parser.schema import (
    RealEstateOffer,
    compute_days_on_market,
    compute_price_change_pct,
)


class TestLifecycleAndActuality(unittest.TestCase):
    def test_schema_lifecycle_fields_and_legacy_compatibility(self):
        # Имитация legacy 77-полевого словаря без lifecycle-полей и со строкой raw_parameters
        legacy_payload = {
            "offer_id": "1001",
            "url": "https://realty.yandex.ru/offer/1001/",
            "source": "yandex",
            "city": "moscow",
            "title": "2-комн. кв., 55 м²",
            "parsed_at": "2026-11-01T10:00:00+00:00",
            "price": 15_000_000.0,
            "price_old": 16_000_000.0,
            "area_total": 55.0,
            "is_closed": False,
            "raw_parameters": json.dumps({"этаж": "5 из 12"}, ensure_ascii=False),
            "unmapped_parameters": "{}",
        }
        offer = RealEstateOffer(**legacy_payload)
        self.assertEqual(offer.first_seen_at, "2026-11-01T10:00:00+00:00")
        self.assertEqual(offer.last_checked_at, "2026-11-01T10:00:00+00:00")
        self.assertIsNone(offer.closed_at)
        self.assertEqual(offer.days_on_market, 0)
        self.assertEqual(offer.price_change_pct, -6.25)
        self.assertEqual(offer.raw_parameters, {"этаж": "5 из 12"})

        # Закрытие через sync_lifecycle считает days_on_market и ставит closed_at
        offer.sync_lifecycle(checked_at="2026-11-11T12:00:00+00:00", is_closed=True)
        self.assertTrue(offer.is_closed)
        self.assertEqual(offer.closed_at, "2026-11-11T12:00:00+00:00")
        self.assertEqual(offer.days_on_market, 10)

        # Повторная проверка уже закрытого лота сохраняет исходный closed_at
        offer.sync_lifecycle(checked_at="2026-11-20T12:00:00+00:00", is_closed=True)
        self.assertEqual(offer.closed_at, "2026-11-11T12:00:00+00:00")
        self.assertEqual(offer.days_on_market, 10)

        # Round-trip to_flat_dict -> RealEstateOffer
        flat = offer.to_flat_dict()
        self.assertIn("first_seen_at", flat)
        self.assertIn("price_change_pct", flat)
        restored = RealEstateOffer(**flat)
        self.assertEqual(restored.days_on_market, 10)
        self.assertEqual(restored.price_change_pct, -6.25)

        # Проверка граничных случаев хелперов
        self.assertEqual(
            compute_days_on_market("2026-11-10T00:00:00Z", "2026-11-05T00:00:00Z"),
            0,
        )
        self.assertIsNone(compute_price_change_pct(10_000_000.0, 0.0))
        self.assertIsNone(compute_price_change_pct(10_000_000.0, None))
        self.assertIsNone(compute_price_change_pct(float("nan"), 10_000_000.0))

    def test_chrome_driver_env_and_docker_headless_options(self):
        with patch.dict(
            os.environ,
            {
                "CHROME_BIN": "/usr/bin/chromium",
                "CHROMEDRIVER_PATH": "/usr/bin/chromedriver",
            },
            clear=False,
        ):
            self.assertEqual(resolve_chrome_binary(), "/usr/bin/chromium")
            self.assertEqual(resolve_chromedriver_path(), "/usr/bin/chromedriver")
            opts = build_chrome_options(headless=True)
            self.assertEqual(opts.binary_location, "/usr/bin/chromium")
            self.assertIn("--headless=new", opts.arguments)
            self.assertIn("--no-sandbox", opts.arguments)
            self.assertIn("--disable-dev-shm-usage", opts.arguments)

            mock_driver = MagicMock()
            with (
                patch("parser.chrome_driver.Service") as mock_service_cls,
                patch("parser.chrome_driver.webdriver.Chrome", return_value=mock_driver) as mock_chrome_cls,
                patch("parser.chrome_driver.ChromeDriverManager") as mock_wdm,
            ):
                drv = create_driver(headless=True)
                self.assertIs(drv, mock_driver)
                mock_service_cls.assert_called_once_with(executable_path="/usr/bin/chromedriver")
                mock_wdm.assert_not_called()
                mock_chrome_cls.assert_called_once()

        # Fallback на системные пути, когда env-переменные пусты
        with patch.dict(os.environ, {"CHROME_BIN": "", "CHROMEDRIVER_PATH": ""}, clear=False):
            with patch("parser.chrome_driver.os.path.exists", side_effect=lambda p: p in ("/usr/bin/chromium-browser", "/usr/bin/chromedriver")):
                self.assertEqual(resolve_chrome_binary(), "/usr/bin/chromium-browser")
                self.assertEqual(resolve_chromedriver_path(), "/usr/bin/chromedriver")

            # Fallback на ChromeDriverManager, когда нет ни env, ни системных бинарников
            with patch("parser.chrome_driver.os.path.exists", return_value=False):
                self.assertIsNone(resolve_chrome_binary())
                self.assertIsNone(resolve_chromedriver_path())
                mock_driver = MagicMock()
                with (
                    patch("parser.chrome_driver.ChromeDriverManager") as mock_wdm,
                    patch("parser.chrome_driver.Service") as mock_service_cls,
                    patch("parser.chrome_driver.webdriver.Chrome", return_value=mock_driver),
                ):
                    mock_wdm.return_value.install.return_value = "/tmp/cached_chromedriver"
                    create_driver(headless=True)
                    mock_wdm.return_value.install.assert_called_once()
                    mock_service_cls.assert_called_once_with("/tmp/cached_chromedriver")

    def test_links_collector_headless_captcha_fail_fast(self):
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            cfg = CityConfig(
                name="Тест",
                slug="moscow",
                center_lat=55.75,
                center_lng=37.61,
                base_urls=["https://realty.yandex.ru/moskva/kupit/kvartira/"],
                output_dir=out_dir,
            )
            collector = LinksCollector(
                cfg,
                settings=ParserSettings(headless=True, delay_min=0.0, delay_max=0.0),
            )

            class _CaptchaDriver:
                current_url = "https://realty.yandex.ru/showcaptcha?retpath=..."
                title = "Вы не робот?"
                page_source = "Подтвердите, что запросы отправляли вы"

                def get(self, url):
                    pass

                def find_elements(self, by, value):
                    return []

                def quit(self):
                    pass

            with (
                patch("parser.links_collector.create_driver", return_value=_CaptchaDriver()),
                patch("parser.links_collector.time.sleep") as mock_sleep,
            ):
                links = collector.collect(max_pages=2)
                self.assertEqual(links, set())
                self.assertTrue(collector._captcha_aborted)
                # Ни одного ожидания по 2 сек из 180-секундного цикла быть не должно
                sleep_args = [call.args[0] for call in mock_sleep.call_args_list]
                self.assertNotIn(2, sleep_args)
                stats = json.loads((out_dir / "links_stats.json").read_text(encoding="utf-8"))
                self.assertTrue(stats["captcha_stopped"])

    def test_yandex_extractor_and_merge_preserve_closed_listings(self):
        ext = YandexExtractor("moscow", 55.7558, 37.6176)
        existing = RealEstateOffer(
            offer_id="555001",
            url="https://realty.yandex.ru/offer/555001/",
            source="yandex",
            city="moscow",
            title="2-комн. кв., 60 м²",
            parsed_at="2026-11-01T10:00:00+00:00",
            first_seen_at="2026-11-01T10:00:00+00:00",
            price=18_500_000.0,
            area_total=60.0,
            rooms=2,
            floor=7,
            floors_total=16,
            address="Москва, ул. Тверская, 10",
            latitude=55.76,
            longitude=37.60,
        )

        # 1. Редирект на страницу поиска -> сохраняем все старые признаки и цену, ставим is_closed=True
        class _RedirectDriver:
            current_url = "https://realty.yandex.ru/moskva/kupit/kvartira/"
            title = "Купить квартиру в Москве"
            page_source = "<html><body>Каталог</body></html>"

            def find_elements(self, by, value):
                return []

        closed_offer = ext.extract(_RedirectDriver(), existing.url, existing_offer=existing)
        self.assertIsNotNone(closed_offer)
        self.assertTrue(closed_offer.is_closed)
        self.assertIsNotNone(closed_offer.closed_at)
        self.assertEqual(closed_offer.price, 18_500_000.0)
        self.assertEqual(closed_offer.area_total, 60.0)
        self.assertEqual(closed_offer.address, "Москва, ул. Тверская, 10")
        self.assertGreaterEqual(closed_offer.days_on_market, 1)

        # 2. Страница карточки с маркером "объявление снято" / "устарело" / "объявление удалено"
        self.assertTrue(is_yandex_closed_page("https://realty.yandex.ru/offer/555001/", "Объявление снято", "")[0])
        self.assertTrue(is_yandex_closed_page("https://realty.yandex.ru/offer/555001/", "", "Это объявление удалено")[0])
        self.assertTrue(is_yandex_closed_page("https://realty.yandex.ru/offer/555001/", "", "Объявление устарело")[0])

        # 3. Изменение цены в merge_rechecked_offer
        fresh = RealEstateOffer(
            offer_id="555001",
            url="https://realty.yandex.ru/offer/555001/",
            source="yandex",
            city="moscow",
            price=16_650_000.0,
            area_total=60.0,
        )
        updated, price_changed = merge_rechecked_offer(
            existing,
            fresh_offer=fresh,
            checked_at="2026-11-16T10:00:00+00:00",
        )
        self.assertTrue(price_changed)
        self.assertFalse(updated.is_closed)
        self.assertEqual(updated.price, 16_650_000.0)
        self.assertEqual(updated.price_old, 18_500_000.0)
        self.assertEqual(updated.price_change_pct, -10.0)
        self.assertEqual(updated.days_on_market, 15)
        self.assertEqual(updated.price_per_m2, round(16_650_000.0 / 60.0, 2))

    def test_details_collector_skip_if_locked(self):
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            links_file = out_dir / "yandex_links.txt"
            links_file.write_text("https://realty.yandex.ru/offer/123456789012345/\n", encoding="utf-8")

            cfg = CityConfig(
                name="Тест",
                slug="moscow",
                center_lat=55.75,
                center_lng=37.61,
                base_urls=[],
                output_dir=out_dir,
            )
            collector = DetailsCollector(cfg, settings=ParserSettings(headless=True))

            lock_path = out_dir / ".collector.lock"
            with open(lock_path, "w", encoding="utf-8") as lf:
                fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                try:
                    res = collector.collect(limit=1, skip_if_locked=True)
                    self.assertEqual(res["status"], "skipped_locked")
                    with self.assertRaises(RuntimeError):
                        collector.collect(limit=1, skip_if_locked=False)
                finally:
                    fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

    def test_reconcile_links_actuality_and_partial_trailing_line(self):
        with tempfile.TemporaryDirectory() as td:
            raw_dir = Path(td)
            o1 = RealEstateOffer(
                offer_id="101",
                url="https://realty.yandex.ru/offer/101/",
                source="yandex",
                city="saratov",
                price=5_000_000.0,
                area_total=45.0,
                is_closed=False,
            ).to_flat_dict()
            o2 = RealEstateOffer(
                offer_id="102",
                url="https://realty.yandex.ru/offer/102/",
                source="yandex",
                city="saratov",
                price=6_000_000.0,
                area_total=52.0,
                is_closed=False,
            ).to_flat_dict()
            o3 = RealEstateOffer(
                offer_id="103",
                url="https://realty.yandex.ru/offer/103/",
                source="yandex",
                city="saratov",
                price=4_000_000.0,
                area_total=38.0,
                is_closed=True,
            ).to_flat_dict()

            # Добавляем неполную последнюю строку (как при живой дозаписи хостовым процессом)
            (raw_dir / "details.jsonl").write_text(
                "\n".join(json.dumps(r, ensure_ascii=False) for r in (o1, o2, o3))
                + '\n{"offer_id": "999", "partial_trun',
                encoding="utf-8",
            )
            (raw_dir / "yandex_links.txt").write_text(
                "https://realty.yandex.ru/offer/101/\n",
                encoding="utf-8",
            )

            dry = reconcile_links_actuality("saratov", source="yandex", dry_run=True, raw_dir=raw_dir)
            self.assertEqual(dry["status"], "ok")
            self.assertEqual(dry["active_known_offers"], 2)
            self.assertEqual(dry["already_closed_offers"], 1)
            self.assertEqual(dry["matched_active_count"], 1)
            self.assertEqual(dry["missing_candidate_count"], 1)
            self.assertEqual(dry["missing_offer_ids"], ["102"])
            self.assertFalse((raw_dir / "actuality_reconcile.jsonl").exists())

            written = reconcile_links_actuality("saratov", source="yandex", dry_run=False, raw_dir=raw_dir)
            self.assertTrue((raw_dir / "actuality_reconcile.jsonl").exists())
            self.assertEqual(written["missing_offer_ids"], ["102"])
            # Ни одно объявление в details.jsonl не удалено
            lines = (raw_dir / "details.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 4)

    def test_run_priority_actuality_batch_priority_price_change_closed_and_lock(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw_dir = root / "raw"
            models_dir = root / "models"
            raw_dir.mkdir(parents=True)
            models_dir.mkdir(parents=True)

            # 3 активных объявления с разной свежестью + 1 уже закрытое
            o_recent = RealEstateOffer(
                offer_id="1",
                url="https://realty.yandex.ru/offer/1/",
                source="yandex",
                city="spb",
                parsed_at="2026-11-24T10:00:00+00:00",
                last_checked_at="2026-11-24T10:00:00+00:00",
                price=10_000_000.0,
                area_total=40.0,
            ).to_flat_dict()
            o_stale = RealEstateOffer(
                offer_id="2",
                url="https://realty.yandex.ru/offer/2/",
                source="yandex",
                city="spb",
                parsed_at="2026-11-10T10:00:00+00:00",
                last_checked_at="2026-11-10T10:00:00+00:00",
                price=12_000_000.0,
                area_total=50.0,
            ).to_flat_dict()
            o_anom = RealEstateOffer(
                offer_id="3",
                url="https://realty.yandex.ru/offer/3/",
                source="yandex",
                city="spb",
                parsed_at="2026-11-23T10:00:00+00:00",
                last_checked_at="2026-11-23T10:00:00+00:00",
                price=9_000_000.0,
                area_total=45.0,
            ).to_flat_dict()
            o_already_closed = RealEstateOffer(
                offer_id="4",
                url="https://realty.yandex.ru/offer/4/",
                source="yandex",
                city="spb",
                parsed_at="2026-11-01T10:00:00+00:00",
                is_closed=True,
                closed_at="2026-11-05T10:00:00+00:00",
                price=8_000_000.0,
                area_total=35.0,
            ).to_flat_dict()

            (raw_dir / "details.jsonl").write_text(
                "\n".join(json.dumps(r, ensure_ascii=False) for r in (o_recent, o_stale, o_anom, o_already_closed)) + "\n",
                encoding="utf-8",
            )

            # Инвест-радар выделяет offer_id=3 как аномалию -> он должен пойти первым несмотря на более свежую дату
            with open(models_dir / "undervalued_anomalies_spb.csv", "w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=["offer_id", "undervalued_pct"])
                writer.writeheader()
                writer.writerow({"offer_id": "3", "undervalued_pct": "28.5"})

            checked_order = []

            def fake_fetcher(rec):
                oid = rec["offer_id"]
                checked_order.append(oid)
                if oid == "3":
                    # У аномалии изменилась цена
                    return {"status": "active", "price": 8_100_000.0, "check_method": "http"}
                if oid == "2":
                    # Самая старая карточка снята с продажи
                    return {"status": "closed", "price": None, "check_method": "http"}
                return {"status": "active", "price": 10_000_000.0, "check_method": "http"}

            # batch_size=2 должен выбрать [3 (аномалия), 2 (самая старая)]
            res = run_priority_actuality_batch(
                city="spb",
                batch_size=2,
                skip_if_locked=True,
                dry_run=False,
                raw_dir=raw_dir,
                models_dir=models_dir,
                fetcher=fake_fetcher,
            )
            self.assertEqual(res["status"], "completed")
            self.assertEqual(checked_order, ["3", "2"])
            self.assertEqual(res["price_changed_count"], 1)
            self.assertEqual(res["closed_count"], 1)

            # Проверяем, что все 4 объекта остались на месте (закрытые не удаляются!)
            updated_rows = {
                row["offer_id"]: row
                for row in (json.loads(l) for l in (raw_dir / "details.jsonl").read_text(encoding="utf-8").splitlines() if l.strip())
            }
            self.assertEqual(set(updated_rows.keys()), {"1", "2", "3", "4"})
            self.assertEqual(updated_rows["3"]["price"], 8_100_000.0)
            self.assertEqual(updated_rows["3"]["price_old"], 9_000_000.0)
            self.assertEqual(updated_rows["3"]["price_change_pct"], -10.0)
            self.assertTrue(updated_rows["2"]["is_closed"])
            self.assertEqual(updated_rows["2"]["price"], 12_000_000.0)
            self.assertGreaterEqual(updated_rows["2"]["days_on_market"], 1)

            # Проверяем записи price_history.jsonl
            ph_rows = [
                json.loads(l)
                for l in (raw_dir / "price_history.jsonl").read_text(encoding="utf-8").splitlines()
                if l.strip()
            ]
            self.assertEqual(len(ph_rows), 2)
            self.assertEqual(ph_rows[0]["offer_id"], "3")
            self.assertEqual(ph_rows[0]["price"], 8_100_000.0)
            self.assertEqual(ph_rows[0]["is_closed"], 0)
            self.assertEqual(ph_rows[1]["offer_id"], "2")
            self.assertEqual(ph_rows[1]["price"], 12_000_000.0)
            self.assertEqual(ph_rows[1]["is_closed"], 1)

            # Проверка пропуска при активной блокировке .collector.lock
            with open(raw_dir / ".collector.lock", "w", encoding="utf-8") as lf:
                fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                try:
                    locked_res = run_priority_actuality_batch(
                        city="spb",
                        batch_size=2,
                        skip_if_locked=True,
                        raw_dir=raw_dir,
                        models_dir=models_dir,
                        fetcher=fake_fetcher,
                    )
                    self.assertEqual(locked_res["status"], "skipped_locked")
                finally:
                    fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

    def test_check_single_offer_actuality_http_paths_and_cli(self):
        with tempfile.TemporaryDirectory() as td:
            raw_dir = Path(td)
            existing = RealEstateOffer(
                offer_id="777",
                url="https://realty.yandex.ru/offer/777/",
                source="yandex",
                city="moscow",
                parsed_at="2026-11-10T00:00:00+00:00",
                price=20_000_000.0,
                area_total=65.0,
            ).to_flat_dict()
            (raw_dir / "details.jsonl").write_text(json.dumps(existing, ensure_ascii=False) + "\n", encoding="utf-8")

            # 1. Активное объявление с изменившейся ценой через JSON-LD HTTP
            class _FakeResp:
                def __init__(self, status_code, url, text):
                    self.status_code = status_code
                    self.url = url
                    self.text = text

            html_active = (
                '<html><head><title>Квартира</title>'
                '<script type="application/ld+json">{"@type":"Apartment","offers":{"price":19000000}}</script>'
                '</head><body></body></html>'
            )
            with patch("parser.actuality_checker.requests.get", return_value=_FakeResp(200, "https://realty.yandex.ru/offer/777/", html_active)):
                res_active = check_single_offer_actuality("777", "moscow", raw_dir=raw_dir, use_selenium=False)
                self.assertEqual(res_active["status"], "active")
                self.assertFalse(res_active["is_closed"])
                self.assertTrue(res_active["price_changed"])
                self.assertEqual(res_active["price"], 19_000_000.0)
                self.assertEqual(res_active["price_old"], 20_000_000.0)
                self.assertEqual(res_active["price_change_pct"], -5.0)
                self.assertEqual(res_active["check_method"], "http")
                self.assertGreaterEqual(res_active["days_on_market"], 1)

            # 2. Снятое объявление (HTTP 404 / редирект / маркер снятия)
            with patch("parser.actuality_checker.requests.get", return_value=_FakeResp(404, "https://realty.yandex.ru/offer/777/", "Не найдено")):
                res_closed = check_single_offer_actuality("777", "moscow", raw_dir=raw_dir, use_selenium=False)
                self.assertEqual(res_closed["status"], "closed")
                self.assertTrue(res_closed["is_closed"])
                self.assertIsNotNone(res_closed["closed_at"])
                self.assertEqual(res_closed["price"], 20_000_000.0)

            # 3. Блокировка капчей -> честный unknown без фейкового изменения цены
            with patch(
                "parser.actuality_checker.requests.get",
                return_value=_FakeResp(200, "https://realty.yandex.ru/showcaptcha", "Подтвердите, что запросы отправляли вы"),
            ):
                res_unknown = check_single_offer_actuality("777", "moscow", raw_dir=raw_dir, use_selenium=False)
                self.assertEqual(res_unknown["status"], "unknown")
                self.assertFalse(res_unknown["is_closed"])
                self.assertFalse(res_unknown["price_changed"])
                self.assertEqual(res_unknown["price"], 20_000_000.0)
                self.assertIn("капча", res_unknown["message"].lower())

            # 4. Редирект на SmartCaptcha без /offer/ в URL и с HTML без bs4 -> НИКОГДА не is_closed=True
            for cap_url, cap_html in (
                ("https://realty.yandex.ru/showcaptcha?retpath=https%3A%2F%2Frealty.yandex.ru%2Foffer%2F777%2F", "<html><body>SmartCaptcha</body></html>"),
                ("https://sso.passport.yandex.ru/smartcaptcha?next=1", "<html><body>Вы не робот?</body></html>"),
                ("https://www.avito.ru/blocked", "<html><body>Доступ ограничен</body></html>"),
            ):
                with patch(
                    "parser.actuality_checker.requests.get",
                    return_value=_FakeResp(200, cap_url, cap_html),
                ):
                    res_cap = check_single_offer_actuality("777", "moscow", raw_dir=raw_dir, use_selenium=False)
                    self.assertEqual(res_cap["status"], "unknown")
                    self.assertFalse(res_cap["is_closed"])

            # 5. Работа _extract_price_from_html и импорт actuality_checker без selenium и bs4
            with patch.dict(sys.modules, {"selenium": None, "bs4": None}):
                from parser.actuality_checker import _extract_price_from_html

                extracted = _extract_price_from_html(html_active)
                self.assertEqual(extracted, 19_000_000.0)
                self.assertEqual(
                    _extract_price_from_html(html_active, prefer_json_ld=True),
                    extracted,
                )
                with patch("parser.actuality_checker.requests.get", return_value=_FakeResp(200, "https://realty.yandex.ru/offer/777/", html_active)):
                    res_no_bs4 = check_single_offer_actuality("777", "moscow", raw_dir=raw_dir, use_selenium=False)
                    self.assertEqual(res_no_bs4["status"], "active")
                    self.assertEqual(res_no_bs4["price"], 19_000_000.0)

        # Проверка CLI --help
        proc = subprocess.run(
            [sys.executable, "-m", "parser.actuality_checker", "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertIn("--mode", proc.stdout)

    def test_http_rate_limit_redirects_never_mark_closed(self):
        from parser.actuality_checker import _check_via_http

        class _FakeResp:
            def __init__(self, status_code, url, text):
                self.status_code = status_code
                self.url = url
                self.text = text

        for code in (401, 403, 429, 503):
            with self.subTest(status_code=code):
                fake = _FakeResp(
                    code,
                    f"https://realty.yandex.ru/error-{code}",
                    f"<html><title>HTTP {code}</title><body>Temporarily blocked</body></html>",
                )
                with patch("parser.actuality_checker.requests.get", return_value=fake):
                    res = _check_via_http("https://realty.yandex.ru/offer/12345/", source="yandex")
                self.assertEqual(res["status"], "unknown")
                self.assertTrue(res["needs_selenium"])

    def test_http_monitoring_does_not_follow_redirect_away_from_exact_card(self):
        from types import SimpleNamespace
        from unittest.mock import Mock

        from parser.actuality_checker import _check_via_http

        url = "https://realty.yandex.ru/offer/12345/"
        session = Mock()
        session.get.return_value = SimpleNamespace(status_code=302, url=url, text="")
        result = _check_via_http(url, "yandex", session=session, require_same_offer=True)
        self.assertEqual(result["status"], "unknown")
        self.assertTrue(result["needs_selenium"])
        self.assertFalse(session.get.call_args.kwargs["allow_redirects"])

        session.get.reset_mock()
        result = _check_via_http(
            "https://example.com/offer/12345/", "yandex",
            session=session, require_same_offer=True,
        )
        self.assertEqual(result["status"], "unknown")
        session.get.assert_not_called()

    def test_priority_batch_details_csv_fallback_coerces_empty_fields(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw_dir = root / "raw"
            models_dir = root / "models"
            raw_dir.mkdir(parents=True)
            models_dir.mkdir(parents=True)

            offer = RealEstateOffer(
                offer_id="csv_901",
                url="https://realty.yandex.ru/offer/csv_901/",
                source="yandex",
                city="saratov",
                price=5_000_000.0,
                area_total=45.0,
                raw_parameters={"Этаж": "4"},
            )
            flat = offer.to_flat_dict()
            # Явно имитируем строковые артефакты CSV (пустые строки, nan, none, null)
            flat["price_change_pct"] = ""
            flat["is_newbuilding"] = "nan"
            flat["rooms"] = "none"
            flat["latitude"] = "null"

            with open(raw_dir / "details.csv", "w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=list(RealEstateOffer.model_fields.keys()))
                writer.writeheader()
                writer.writerow(flat)

            res = run_priority_actuality_batch(
                city="saratov",
                batch_size=5,
                raw_dir=raw_dir,
                models_dir=models_dir,
                fetcher=lambda rec: {"status": "active", "price": 4_750_000.0, "check_method": "http"},
            )
            self.assertEqual(res["status"], "completed")
            self.assertEqual(res["price_changed_count"], 1)
            self.assertEqual(res["results"][0]["price_old"], 5_000_000.0)
            self.assertEqual(res["results"][0]["price"], 4_750_000.0)


if __name__ == "__main__":
    unittest.main()
