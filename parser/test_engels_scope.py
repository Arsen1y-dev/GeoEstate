import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from parser.city_scope import can_collect_engels, confirmed_address_city, conflicts_with_saratov
from parser.config import CITIES_CONFIG, PREVIEW_CITIES_CONFIG
from parser.details_collector import DetailsCollector
from parser.harvest_agglomerations import SATELLITES_CONFIG
from parser.schema import RealEstateOffer
from parser.segments_generator import generate_saratov_segments


URL = 'https://realty.yandex.ru/offer/123456789/'


class EngelsScopeTest(TestCase):
    def test_exact_address_component_and_known_conflicting_city(self):
        self.assertEqual(confirmed_address_city('Саратовская область, г. Энгельс, улица Тестовая, 12'), 'engels')
        self.assertEqual(confirmed_address_city('Россия; город САРАТОВ; улица Энгельса'), 'saratov')
        self.assertEqual(confirmed_address_city('Г. Москва, Энгельсский переулок'), 'moscow')
        self.assertEqual(confirmed_address_city('Санкт-Петербург, Кузнецовская улица'), 'spb')
        for address in ('Энгельсский район, улица Тестовая', 'улица Энгельса, 2',
                        'Саратов, Энгельс, улица Тестовая', 'Энгельс, село Генеральское, 1',
                        'Балаково, Энгельс', 'р.п. Приволжский, Энгельс', 'Энгельс-2'):
            with self.subTest(address=address):
                self.assertIsNone(confirmed_address_city(address))

    def test_structured_locality_adds_proof_only_when_unambiguous(self):
        self.assertEqual(confirmed_address_city('улица Щорса, 10', source_locality='г. Энгельс'), 'engels')
        self.assertIsNone(confirmed_address_city('улица Щорса, 10', source_locality='Энгельсский район'))
        self.assertIsNone(confirmed_address_city('г. Саратов, улица Щорса, 10', source_locality='Энгельс'))
        self.assertIsNone(confirmed_address_city('г. Энгельс, улица Щорса, 10', source_locality='село Генеральское'))

    def test_future_ingest_needs_source_address_and_verified_boundary(self):
        address = 'Саратовская область, Энгельс, улица Тестовая'
        self.assertTrue(can_collect_engels('yandex', URL, address, inside_verified_boundary=True))
        self.assertFalse(can_collect_engels('yandex', URL, address))
        self.assertFalse(can_collect_engels('yandex', URL, address, inside_verified_boundary=1))
        self.assertFalse(can_collect_engels('avito', URL, address, inside_verified_boundary=True))
        self.assertFalse(can_collect_engels('yandex', URL, 'Энгельсский район', inside_verified_boundary=True))
        self.assertFalse(can_collect_engels('yandex', URL, 'Саратов', inside_verified_boundary=True))
        for url in ('https://realty.yandex.ru/engels/kupit/kvartira/', URL.replace('https','http'),
                    'https://evil.local/offer/123456789/', 'https://realty.yandex.ru@evil.local/offer/123456789/',
                    'https://realty.yandex.ru/offer/123456789/garbage'):
            with self.subTest(url=url):
                self.assertFalse(can_collect_engels('yandex', url, address, inside_verified_boundary=True))

    def test_new_explicit_engels_is_not_written_as_saratov(self):
        self.assertTrue(conflicts_with_saratov('Саратов, Энгельс, улица Тестовая', URL))
        self.assertTrue(conflicts_with_saratov(None, 'https://www.avito.ru/engels/kvartiry/test_123456789'))
        self.assertFalse(conflicts_with_saratov('г. Саратов, улица Энгельса, 1', URL))
        self.assertFalse(conflicts_with_saratov(None, 'https://www.avito.ru.evil/engels/kvartiry/test_123456789'))
        with TemporaryDirectory() as work, patch('parser.details_collector.TelegramNotifier'):
            out = Path(work)
            collector = DetailsCollector(replace(CITIES_CONFIG['saratov'], output_dir=out), strict_region=False)
            urls = [URL.replace('123456789', str(key)) for key in (101, 102, 103)]
            offers = [
                RealEstateOffer(offer_id='101', source='yandex', url=urls[0], city='saratov', title='Квартира',
                                address='Саратовская область, г. Энгельс, улица Тестовая, 1', area_total=44),
                RealEstateOffer(offer_id='102', source='yandex', url=urls[1], city='saratov', title='Квартира',
                                address='Саратов', area_total=43),
                RealEstateOffer(offer_id='103', source='yandex', url=urls[2], city='saratov', title='',
                                address='г. Энгельс'),
            ]
            with (patch.object(collector, 'load_pending_links', return_value=urls),
                  patch.object(collector, '_create_session_driver', return_value=Mock()),
                  patch.object(collector, '_handle_captcha_if_needed', return_value=(False, False)),
                  patch.object(collector.extractors['yandex'], 'extract', side_effect=offers),
                  patch('parser.details_collector.time.sleep')):
                result = collector.collect(should_stop=lambda: False)
            written = [json.loads(row) for row in (out / 'details.jsonl').read_text().splitlines()]
            rejected = [json.loads(row) for row in (out / 'details_out_of_region.jsonl').read_text().splitlines()]
            self.assertEqual((result['success'], result['out_of_region'], result['closed_skipped']), (1, 2, 0))
            self.assertEqual([row['offer_id'] for row in written], ['102'])
            self.assertEqual([row['offer_id'] for row in rejected], ['101', '103'])
            self.assertFalse((out / 'details_closed_skipped.jsonl').exists())

    def test_existing_city_bounds_and_preview_never_registers_a_live_source(self):
        self.assertEqual(set(CITIES_CONFIG), {'moscow', 'spb', 'saratov'})
        with patch('parser.details_collector.TelegramNotifier') as notify:
            with self.assertRaisesRegex(ValueError, 'сбор отключён'):
                DetailsCollector(PREVIEW_CITIES_CONFIG['engels'])
            notify.assert_not_called()
        for city, coordinates in [('moscow', (55.75, 37.61)), ('spb', (59.93, 30.32)), ('saratov', (51.53, 46.03))]:
            with self.subTest(city=city), patch('parser.details_collector.TelegramNotifier'):
                collector = DetailsCollector(CITIES_CONFIG[city])
                self.assertTrue(collector._is_within_region(SimpleNamespace(latitude=coordinates[0], longitude=coordinates[1],
                                                                          address=None, url=URL)))
                self.assertFalse(collector._is_within_region(SimpleNamespace(latitude=42.0, longitude=30.0,
                                                                           address=None, url=URL)))
        root = str(Path(__file__).resolve().parents[1])
        with TemporaryDirectory() as work:
            subprocess.run([sys.executable, '-c', 'import parser.config'], check=True, cwd=work,
                           env={**os.environ, 'PYTHONPATH': root, 'PYTHONDONTWRITEBYTECODE': '1'})
            self.assertFalse((Path(work) / 'data/raw/engels').exists())
        self.assertTrue(generate_saratov_segments())
        self.assertTrue(all('/saratov/' in url for url in generate_saratov_segments()))
        self.assertEqual([slug for slug, _ in SATELLITES_CONFIG['saratov']['satellites']],
                         ['pugachyov', 'rtishtchevo', 'volsk', 'marks', 'balakovo'])


class EngelsQueueTest(TestCase):
    def test_conflicting_batch_excludes_same_id_from_both_paths(self):
        from parser.actuality_cycle import run_actuality_cycle
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "saratov"
            folder.mkdir()
            def card(i, city):
                return json.dumps(dict(city="saratov", address=city + ", улица Энгельса, 1",
                    offer_id=str(i), source="yandex", price=4000000,
                    url=f"https://realty.yandex.ru/offer/{i}/")) + "\n"
            base = folder / "details.jsonl"
            base.write_text(card(1,"Саратов")+card(2,"Саратов")+card(3,"Энгельс"))
            def check(expected):
                for source in ("yandex", None):
                    seen = []
                    def fetch(row):
                        seen.append(row["offer_id"])
                        return {"status":"active","price":4000000}
                    run_actuality_cycle(cities=["saratov"],raw_root=root,
                        only_source=source,fetcher=fetch,dry_run=True)
                    self.assertCountEqual(seen, expected)
            check(["1","2"])
            batch = root / "batches/new/saratov/details.jsonl"
            batch.parent.mkdir(parents=True)
            batch.write_text(card(2,"Энгельс"))
            check(["1"])
            with batch.open("a") as out:
                out.write(card(1,"Энгельс"))
            check([])

    def test_settlements_are_not_engels(self):
        for village in ("Прибрежное", "Приволжский", "Генеральское"):
            with self.subTest(village=village):
                self.assertIsNone(confirmed_address_city(f"Энгельс, {village}, Центральная, 1"))
                self.assertIsNone(confirmed_address_city(village, source_locality="Энгельс"))

    def test_feed_capture_due_and_recheck_excluded_from_all_saratov_queues(self):
        from pipeline.engels_live import test_intake
        from pipeline.engels_live.monitor import tick
        from parser.actuality_cycle import run_actuality_cycle
        from parser.collection_cycle import _prepare_city
        f = test_intake.IntakeTest()
        f.setUp()
        self.addCleanup(f.doCleanups)
        feed = f.root / "engels-feed"
        feed.mkdir(mode=0o700)
        self.assertEqual(tick(feed)["status"], "awaiting_approved_feed")
        f.policy.rename(feed / "policy.json")
        f.index.rename(feed / "approved-index.json")
        test_intake.dump(feed / "pins.json", {"policy_sha256": f.policy_sha, "index_sha256": f.index_sha})
        def deliver(row):
            package, sha = f.bundle([row])
            package.rename(feed / "inbox" / f"20261216000000-{sha}.ready")
            return tick(feed, f.now)

        row = f.row("934")
        self.assertEqual(deliver(row)["success"], 1)
        due = feed / "engels-due.json"
        self.assertEqual(json.loads(due.read_text())["candidates"][0]["offer_id"], "934")
        changed = f.row("934", "verified", hours=2, price_rub=4_010_000)
        self.assertEqual(deliver(changed)["checked"], 1)
        self.assertEqual(json.loads(due.read_text())["candidates"], [])
        self.assertEqual(deliver(changed)["checked"], 0)
        self.assertEqual(tick(feed)["offers"], 1)
        raw = f.root / "raw"
        sar = raw / "saratov"
        sar.mkdir(parents=True)
        (raw / "engels").mkdir()
        (raw / "engels/exclusions.jsonl").write_text('{"source":"yandex","offer_id":"936"}\n')
        rows = [dict(offer_id=i, source="yandex", url=f"https://realty.yandex.ru/offer/{i}/",
                     address="Саратов", city="saratov", price=4_190_000) for i in ("934","935","936")]
        (sar / "yandex_links.txt").write_text("".join(r["url"] + "\n" for r in rows))
        selected = f.root / "selected"
        self.assertEqual(_prepare_city(raw, selected, "saratov", 6), 1)
        self.assertEqual((selected / "yandex_links.txt").read_text().strip(), rows[1]["url"])
        (sar / "details.jsonl").write_text("".join(json.dumps(r)+"\n" for r in rows))
        for source in ("yandex", None):
            seen = []
            def fetch(card):
                seen.append(card["offer_id"])
                return {"status": "active", "price": 4_190_000}
            run_actuality_cycle(cities=["saratov"], raw_root=raw, only_source=source,
                                fetcher=fetch, dry_run=True)
            self.assertEqual(seen, ["935"])
