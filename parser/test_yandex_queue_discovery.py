import fcntl
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from selenium.common.exceptions import WebDriverException

from parser import yandex_queue_discovery as discover


class Browser:
    title = "Каталог"
    current_url = ""

    def __init__(self, result, redirect=None):
        self.result = result
        self.redirect = redirect
        self.urls = []
        self.reads = 0

    def get(self, url):
        self.current_url = self.redirect or url
        self.urls.append(url)
        if isinstance(self.result, Exception):
            raise self.result

    def execute_script(self, _):
        self.reads += 1
        return self.result


class YandexQueueTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.raw = Path(temp.name)
        for city in discover.CITIES:
            (self.raw / city).mkdir()

    @staticmethod
    def keys(_raw, city):
        return {"yandex:4"} if city == "moscow" else set()

    def queue(self, city="moscow"):
        return self.raw / city / discover.QUEUE

    def test_one_sorted_narrow_page_per_city_and_city_local_dedup(self):
        initial = b"https://realty.yandex.ru/offer/1?tracked=1"
        self.queue().write_bytes(initial)
        older = self.raw / "moscow" / "yandex_links.txt"
        older.write_bytes(b"https://realty.yandex.ru/offer/2/\n")
        browser = Browser({"status":200, "paths":["/offer/1", "/offer/2/", "/offer/3/", "/offer/3",
            "/offer/4/", "/offer/5/", "/offer/6/", "/offer/7.txt", "/not/offer/8/", "/offer/9/other/"]})
        with patch.object(discover, "sleep") as pause:
            rows = discover._sweep(browser, self.raw, 2, self.keys)
        self.assertEqual(pause.call_count, 2)
        self.assertEqual(browser.reads, 3)
        self.assertEqual(browser.urls, [discover._catalog(city) for city in discover.CITIES])
        self.assertTrue(all(u.endswith("?sort=DATE_DESC") for u in browser.urls))
        self.assertEqual((rows[0]["new"],rows[0]["duplicates"],rows[0]["found"],rows[0]["deferred"]), (2,4,7,1))
        self.assertEqual(rows[0]["geography"], "pending_detail_check")
        self.assertEqual(self.queue().read_bytes(), initial + b"\nhttps://realty.yandex.ru/offer/3/\nhttps://realty.yandex.ru/offer/5/\n")
        self.assertEqual(older.read_bytes(), b"https://realty.yandex.ru/offer/2/\n")
        for city in ("spb", "saratov"):
            self.assertIn(b"/offer/1/", self.queue(city).read_bytes())

    def test_auth_captcha_429_redirect_wrong_city_missing_response_and_errors_fail_closed(self):
        cases = [
            (Browser({"status":429, "paths":["/offer/1"]}), "blocked"),
            (Browser({"status":403, "paths":["/offer/1"]}), "blocked"),
            (Browser({"status":401, "paths":["/offer/1"]}), "blocked"),
            (Browser({"status":200, "paths":["/offer/1"], "preview":"Проверка безопасности"}), "blocked"),
            (Browser(None,"https://yandex.ru/showcaptcha"), "blocked"),
            (Browser({"status":200, "paths":["/offer/1"]}, "https://passport.yandex.ru/auth"), "unavailable"),
            (Browser({"status":200, "paths":["/offer/1"]}, "https://example.test/"), "unavailable"),
            (Browser({"status":200, "paths":["/offer/1"]}, "https://realty.yandex.ru/saratov/kupit/kvartira/?sort=DATE_DESC"), "unavailable"),
            (Browser({"status":None, "paths":["/offer/1"]}), "unavailable"),
            (Browser(WebDriverException()), "failed"),
            (Browser(None), "unavailable"),
        ]
        for browser, status in cases:
            with self.subTest(status=status, current=browser.redirect):
                rows = discover._sweep(browser, self.raw, 2, self.keys)
                self.assertEqual([row["status"] for row in rows], [status, "deferred_source", "deferred_source"])
                self.assertEqual(len(browser.urls), 1)
                self.assertFalse(any(self.queue(city).exists() for city in discover.CITIES))
                if browser.redirect and browser.redirect.startswith(("https://passport", "https://example", "https://yandex.ru/showcaptcha")):
                    self.assertEqual(browser.reads, 0)

    def test_offline_plan_and_access_gate_do_not_create_files(self):
        with patch("sys.argv", ["discover", "--dry-run", "--max-new-per-city", "12"]), patch("builtins.print") as emit:
            self.assertEqual(discover.main(), 0)
        data = [json.loads(call.args[0]) for call in emit.call_args_list]
        self.assertEqual([row["city"] for row in data], list(discover.CITIES))
        self.assertTrue(all(row["status"] == "plan_no_network" for row in data))
        with patch("sys.argv", ["discover", "--apply"]), patch.object(discover,"_profile_locked",return_value=False), patch("builtins.print"):
            self.assertEqual(discover.main(), 2)
        self.assertFalse(any(p.is_file() for p in self.raw.rglob("*")))

    def test_existing_city_lock_blocks_before_navigation(self):
        browser = Browser({"status":200, "paths":["/offer/11"]})
        with (self.raw/"moscow"/".collector.lock").open("a") as owner:
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(discover._discover(browser,self.raw,"moscow",2,self.keys)["status"], "locked")
        self.assertEqual(browser.urls, [])
        self.assertFalse(self.queue().exists())

    def test_replace_failure_or_noncooperating_writer_preserves_queue(self):
        old = b"https://realty.yandex.ru/offer/1/\n"
        self.queue().write_bytes(old)
        browser = Browser({"status":200, "paths":["/offer/2"]})
        with patch.object(discover.os,"replace",side_effect=OSError):
            with self.assertRaises(OSError):
                discover._discover(browser,self.raw,"moscow",2,self.keys)
        self.assertEqual(self.queue().read_bytes(), old)
        self.assertEqual({p.name for p in self.queue().parent.iterdir()}, {discover.QUEUE, ".collector.lock"})
        later = old + b"https://realty.yandex.ru/offer/3/\n"
        self.queue().write_bytes(later)
        with self.assertRaises(RuntimeError):
            discover._publish(self.queue(), old, ["https://realty.yandex.ru/offer/2/"])
        self.assertEqual(self.queue().read_bytes(), later)

    def test_auto_refresh_obeys_hourly_grace_on_empty_result(self):
        from contextlib import nullcontext
        from parser import collection_cycle as cycle

        driver = Browser({"status":200, "paths":[]})
        with (
            patch.object(cycle,"create_standard_driver",return_value=nullcontext(driver)),
            patch.object(cycle,"_queue_attempts",{}),
            patch.object(cycle,"_saved_keys",side_effect=self.keys),
            patch.object(cycle,"time",return_value=5000) as now,
            patch.object(cycle,"sleep"),

        ):
            self.assertEqual(len(cycle.collect_yandex_cycle(self.raw,self.raw/"batches/one",6,lambda:False)),3)
            now.return_value = 8599
            cycle.collect_yandex_cycle(self.raw,self.raw/"batches/two",6,lambda:False)
            self.assertEqual(len(driver.urls), 3)
            now.return_value = 8600
            cycle.collect_yandex_cycle(self.raw,self.raw/"batches/three",6,lambda:False)
            self.assertEqual(len(driver.urls), 6)

    def test_only_real_block_writes_one_discovery_event_and_no_faked_run(self):
        from contextlib import nullcontext
        from sys import executable
        from parser import chrome_driver, collection_cycle, run_monitoring

        for status, expected in ((401, ["yandex"]), (429, ["yandex"]), (502, None)):
            browser = Browser({"status":status, "paths":["/offer/1"]})
            with (
                patch("sys.argv",["discovery","--apply"]),
                patch.object(discover,"_profile_locked",return_value=True),
                patch.multiple(run_monitoring, RAW=self.raw, MONITORING=self.raw),
                patch.object(run_monitoring,"_recent_blocks",return_value=set()),
                patch.object(run_monitoring,"_append") as write,
                patch.object(chrome_driver,"resolve_chromedriver_path",return_value=executable),
                patch.object(collection_cycle,"create_standard_driver",return_value=nullcontext(browser)),
            ):
                self.assertEqual(discover.main(),2)
            write.assert_called_once()
            event=write.call_args.args[0]
            self.assertEqual(event["kind"],"link_discovery")
            self.assertEqual(event.get("blocked_sources"),expected)
            self.assertNotIn("actuality",event)
            self.assertNotIn("collection",event)
            self.assertEqual(len(browser.urls),1)

    def test_existing_source_cooldown_does_not_open_browser_or_append_event(self):
        from sys import executable
        from parser import chrome_driver, collection_cycle, run_monitoring
        with (
            patch("sys.argv",["discovery","--apply"]),
            patch("builtins.print"),
            patch.object(discover,"_profile_locked",return_value=True),
            patch.multiple(run_monitoring, RAW=self.raw, MONITORING=self.raw),
            patch.object(run_monitoring,"_recent_blocks",return_value={"yandex"}),
            patch.object(run_monitoring,"_append") as write,
            patch.object(chrome_driver,"resolve_chromedriver_path",return_value=executable),
            patch.object(collection_cycle,"create_standard_driver") as launch,
        ):
            self.assertEqual(discover.main(),2)
        launch.assert_not_called()
        write.assert_not_called()

    def test_low_watermark_is_per_city_and_transient_errors_leave_card_budgets(self):
        from parser import collection_cycle as cycle

        counts = {"moscow":150, "spb":8, "saratov":1}
        def refresh(config, *_args):
            if config.slug == "saratov":
                counts[config.slug] += 5
                return {"city":config.slug,"status":"ok","new":5}
            return {"city":config.slug,"status":"temporary_error","new":0}

        with (
            patch.object(cycle,"_queue_attempts",{}),
            patch.object(cycle,"_prepare_city",side_effect=lambda _raw,_batch,city,_limit: counts[city]),
            patch.object(cycle,"_refresh_queue",side_effect=refresh) as discovery,
            patch.object(cycle,"_ScheduledCollector") as collector,
        ):
            collector.return_value.collect.return_value = {"success":1, "captcha_stopped":False}
            rows = cycle.collect_yandex_cycle(self.raw,self.raw/"batches/one",6,lambda:False)
        self.assertEqual([call.args[0].slug for call in discovery.call_args_list], ["spb","saratov"])
        self.assertEqual([row["pending_before"] for row in rows], [150,8,6])
        self.assertEqual([call.kwargs["limit"] for call in collector.return_value.collect.call_args_list], [6,6,6])

    def test_journal_restarts_keep_per_city_minimum_and_shared_source_block(self):
        from datetime import datetime, timezone
        from parser import collection_cycle as cycle, run_monitoring

        def event(at, body, block=False):
            return json.dumps({"finished_at":datetime.fromtimestamp(at,timezone.utc).isoformat(),
                **body, **({"blocked_sources":["yandex"]} if block else {})})

        (self.raw/"runs.jsonl").write_text("\n".join([
            '["incomplete"]',
            event(2000,{"kind":"link_discovery","discovery":[{"city":"moscow","status":"ok","new":3}]}),
            event(3500,{"collection":[{"city":"spb","link_discovery":{"city":"spb","status":"temporary_error",
                     "attempted_at":datetime.fromtimestamp(3000,timezone.utc).isoformat()}}]}),
            event(4500,{"kind":"link_discovery","discovery":[{"city":"saratov","status":"blocked"}]}, True),
        ])+"\n")
        times = {}
        with patch.object(run_monitoring,"MONITORING",self.raw):
            blocked = run_monitoring._recent_blocks(datetime.fromtimestamp(5000,timezone.utc),times)
        self.assertEqual(times, {"moscow":2000,"spb":3000,"saratov":4500})
        self.assertEqual(blocked,{"yandex"})
        with (
            patch.object(cycle,"_queue_attempts",{}),
            patch.object(cycle,"_prepare_city",return_value=0),
            patch.object(cycle,"_refresh_queue",return_value={"status":"ok","new":0}) as discover_soon,
            patch.object(cycle,"time",return_value=5599) as now,
            patch.dict("os.environ",{"GEOESTATE_LINK_REFILL_SECONDS":"1"}),
        ):
            cycle.collect_yandex_cycle(self.raw,self.raw/"batches/one",6,lambda:False,times)
            discover_soon.assert_not_called()
            now.return_value = 5600
            cycle.collect_yandex_cycle(self.raw,self.raw/"batches/two",6,lambda:False,times)
            self.assertEqual([call.args[0].slug for call in discover_soon.call_args_list], ["moscow"])

    def test_real_catalog_block_stops_remaining_cities_before_details(self):
        from parser import collection_cycle as cycle
        with (
            patch.object(cycle,"_queue_attempts",{}),
            patch.object(cycle,"_prepare_city",return_value=1),
            patch.object(cycle,"_refresh_queue",return_value={"status":"blocked","new":0}) as discover_once,
            patch.object(cycle,"_ScheduledCollector") as collector,
        ):
            rows = cycle.collect_yandex_cycle(self.raw,self.raw/"batches/one",6,lambda:False)
        discover_once.assert_called_once()
        collector.assert_not_called()
        self.assertEqual([row["status"] for row in rows], ["blocked","deferred_source_blocked","deferred_source_blocked"])
        self.assertTrue(rows[0]["captcha_stopped"])

    def test_scheduled_run_retains_reserved_actuality_after_refill(self):
        from argparse import Namespace
        from parser import collection_cycle as cycle, run_monitoring

        arguments = Namespace(continuous=True, collect_only=False, actuality_only=False,
                              collect_per_city=6, check_per_source=25,
                              check_per_city={"moscow":12,"spb":8,"saratov":4})
        with (
            patch.multiple(run_monitoring, RAW=self.raw, ROOT=self.raw, MONITORING=self.raw),
            patch.object(run_monitoring,"_recent_blocks",return_value=set()),
            patch.object(run_monitoring,"_append"),
            patch.object(run_monitoring,"_run_actuality") as recheck,
            patch.object(cycle,"collect_yandex_cycle",return_value=[{"city":"moscow","success":1}]),
        ):
            self.assertEqual(run_monitoring._run_once(arguments, lambda:False), (False, True))
        self.assertEqual(recheck.call_args.kwargs["city_batch_sizes"], {"moscow":12,"spb":8,"saratov":4})
