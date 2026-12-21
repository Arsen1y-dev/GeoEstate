import http.client
import json
import socket
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from operator_panel.server import OperatorServer, SnapshotCache
from operator_panel.state import Inputs, demo_snapshot, get_snapshot


NOW = datetime(2026, 12, 14, 17, 0, tzinfo=timezone.utc)
SECRET = "OP_PRIVATE_CANARY"


def cycle(age, **value):
    end = NOW - timedelta(minutes=age)
    return {"started_at": (end - timedelta(minutes=4)).isoformat(), "finished_at": end.isoformat(), **value}


class ProjectionTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.inputs = Inputs(self.root / "runs.jsonl", self.root / "access", self.root, self.root,
                             self.root / "proc", self.root / "cgroup")

    def snapshot(self, *rows, suffix=b""):
        self.inputs.journal.write_bytes(b"".join(json.dumps(row).encode() + b"\n" for row in rows) + suffix)
        return get_snapshot(self.inputs, NOW)

    def test_pipeline_uses_independent_times_and_exact_queue_measurement(self):
        payload = self.snapshot(
            cycle(4, collection=[{"source":"yandex","city":"moscow","status":"completed","pending_before":50,
                                  "success":6,"out_of_region":3,"errors":1,"private":SECRET}],
                  actuality=[{"source":"yandex","city":"moscow","status":"completed","checked":8,
                              "confirmed_active":5,"confirmed_removed":2,"unknown":1}]),
            cycle(1, kind="link_discovery", discovery=[{"city":"moscow","status":"ok","new":9,"duplicates":12}]),
        )
        moscow, spb, saratov, engels = payload["cities"]
        self.assertEqual(engels["mode"], "unknown")
        self.assertEqual(payload["source"]["last_cycle_at"],"2026-12-14T16:56:00+00:00")
        self.assertEqual(moscow["queue"],{"pending_before":50,"measured_at":"2026-12-14T16:52:00+00:00","status":"ready"})
        link, details, check = [moscow["pipeline"][step] for step in ("links","details","actuality")]
        self.assertEqual((link["new"], details["accepted"], details["out_of_region"], check["confirmed"], check["checked"]), (9,6,3,7,8))
        self.assertEqual((spb["queue"]["status"],saratov["mode"]), ("unknown","unknown"))
        self.assertNotIn(SECRET, json.dumps(payload))

    def test_block_pause_staleness_and_verified_clear_are_distinct(self):
        before = cycle(45, collection=[{"city":"saratov","source":"yandex","status":"completed","pending_before":7,"success":3}])
        latest = cycle(4, collection=[{"city":"moscow","source":"yandex","status":"empty_queue","pending_before":0},
                                     {"city":"spb","source":"yandex","status":"stopped","pending_before":17}])
        payload = self.snapshot(before, latest)
        self.assertEqual([row["mode"] for row in payload["cities"]], ["empty_queue","paused","stale","unknown"])
        block = cycle(2, kind="link_discovery", discovery=[{"city":"moscow","status":"blocked","new":0}], blocked_sources=["yandex"])
        blocked = self.snapshot(before, latest, block)
        self.assertTrue(blocked["source"]["source_blocked"])
        self.assertIsNone(blocked["cities"][0]["pipeline"]["links"]["new"])
        self.assertEqual([row["mode"] for row in blocked["cities"]], ["blocked"]*4)
        self.inputs.access_marker.write_text((NOW-timedelta(seconds=30)).isoformat())
        self.assertFalse(self.snapshot(before,latest,block)["source"]["source_blocked"])
        self.assertTrue(cycle(4)["finished_at"] < cycle(2)["finished_at"])

    def test_engels_is_separate_from_browser_and_only_exports_aggregates(self):
        row = dict(city="engels", source="approved_file", network=False, status="awaiting_approved_feed", pending_before=0, policy=SECRET)
        result = self.snapshot(cycle(1, engels=row, blocked_sources=["yandex"]))
        feed = result["cities"][-1]
        self.assertEqual((feed["id"], feed["mode"], feed["approved_feed"]["status"], feed["approved_feed"]["pending_before"]),
                         ("engels", "blocked", "awaiting_approved_feed", 0))
        self.assertIsNone(feed["pipeline"]["details"]["accepted"])
        self.assertIsNone(feed["pipeline"]["actuality"]["confirmed"])
        self.assertNotIn(SECRET, json.dumps(result))
        self.assertIsNone(result["source"]["last_cycle_at"])
        self.assertTrue(self.snapshot(cycle(31, engels=row))["cities"][-1]["approved_feed"]["stale"])
        self.assertFalse(feed["approved_feed"]["stale"])

    def test_bad_times_or_counters_do_not_suggest_success_or_fake_zero(self):
        future_start = {**cycle(10, collection=[{"city":"spb","source":"yandex","pending_before":0}]),
                        "started_at":(NOW+timedelta(hours=1)).isoformat()}
        invalid_totals = cycle(6, actuality=[{"city":"spb","source":"yandex","status":"completed","checked":8,
                                             "confirmed_active":5,"confirmed_removed":2,"unknown":8}])
        incomplete = json.dumps(cycle(1, blocked_sources=["yandex"], collection={"status":"failed"})).encode()
        snapshot = self.snapshot(future_start, invalid_totals, suffix=incomplete)
        self.assertIsNone(snapshot["cities"][1]["queue"]["pending_before"])
        self.assertIsNone(snapshot["cities"][1]["pipeline"]["actuality"]["confirmed"])
        self.assertFalse(snapshot["source"]["source_blocked"])
        self.assertEqual(snapshot["cities"][1]["mode"],"failed")
        failed = self.snapshot(cycle(2, collection={"status":"failed","error":SECRET}, actuality=[]))
        self.assertEqual(failed["source"]["cycle_status"],"failed")
        self.assertNotIn(SECRET, json.dumps(failed))

    def test_operational_files_are_bounded_and_only_verified_markers_count(self):
        self.inputs.journal.write_bytes(b"x" * (2**20+37) + b"\n" +
            json.dumps(cycle(2,collection=[{"source":"yandex","city":"moscow","pending_before":4,"status":"completed"}])).encode()+b"\n")
        backup = self.root / "verified-backup.json"
        backup.write_text(json.dumps({"status":"verified","verified_at":NOW.isoformat(),"file":SECRET}))
        self.assertEqual(get_snapshot(self.inputs,NOW)["system"]["verified_backup"]["status"],"unknown")
        backup.write_text(json.dumps({"status":"verified","verified_at":NOW.isoformat(),"verification_sha256":"a"*64,"file":SECRET}))
        (self.root / "active-release.json").write_text(json.dumps({"status":"observed","observed_at":NOW.isoformat(),
            "monitoring":"b"*40,"api":SECRET,"dashboard":"c"*12}))
        self.inputs.proc.mkdir()
        (self.inputs.proc/"pressure").mkdir()
        (self.inputs.proc/"meminfo").write_text("MemTotal:        8192 kB\nMemAvailable:    4096 kB\n")
        (self.inputs.proc/"pressure"/"memory").write_text("some avg10=0.07 avg60=0.00 total=57\n")
        self.inputs.monitor_cgroup.mkdir()
        (self.inputs.monitor_cgroup/"memory.current").write_text("1000\n")
        (self.inputs.monitor_cgroup/"memory.max").write_text("1200\n")
        (self.inputs.monitor_cgroup/"memory.stat").write_text("anon 480\nfile 320\n")
        state = get_snapshot(self.inputs,NOW)
        system = state["system"]
        self.assertEqual(state["cities"][0]["queue"]["pending_before"],4)
        self.assertEqual(system["verified_backup"]["status"],"verified")
        self.assertEqual(system["memory"]["pressure_some_avg10"], .07)
        self.assertEqual(system["memory"]["monitor_limit_bytes"], 1200)
        self.assertEqual(system["memory"]["monitor_anon_bytes"], 480)
        self.assertEqual(system["memory"]["available_bytes"], 4096*1024)
        self.assertIsNone(system["release"]["api"])
        self.assertNotIn(SECRET, json.dumps(state))


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.s = OperatorServer(0, demo_snapshot)
        self.port = self.s.server_address[1]
        self.assertEqual(self.s.server_address[0],"127.0.0.1")
        self.t = Thread(target=self.s.serve_forever, kwargs={"poll_interval":.03})
        self.t.start()
        self.addCleanup(self.s.server_close)
        self.addCleanup(self.t.join)
        self.addCleanup(self.s.shutdown)

    def request(self, method="GET", path="/api/status", **headers):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=1)
        try:
            conn.request(method, path, headers=headers)
            r = conn.getresponse()
            return r.status, dict(r.getheaders()), r.read()
        finally:
            conn.close()

    def test_only_exact_loopback_routes_and_no_web_injection(self):
        code, headers, body = self.request()
        self.assertEqual(code,200)
        self.assertNotIn("Access-Control-Allow-Origin",headers)
        self.assertEqual(headers["Cache-Control"],"no-store")
        self.assertEqual(headers["X-Frame-Options"],"DENY")
        self.assertIn("frame-ancestors 'none'",headers["Content-Security-Policy"])
        self.assertTrue(json.loads(body)["fixture"])
        self.assertEqual(self.request(path="/")[0],200)
        for path in ("/api/status?x=1", "/../etc/passwd", "/runs.jsonl","/active-release.json","/operator_panel/state.py"):
            self.assertEqual(self.request(path=path)[0],404, path)

    def test_wrong_host_foreign_origin_and_proxy_are_denied(self):
        for headers in ({"Host":"wrong.test"}, {"Host":"localhost:9999"}, {"Origin":"https://example.test"},
                        {"X-Forwarded-For":"127.0.0.1"}, {"Sec-Fetch-Site":"cross-site"}):
            self.assertEqual(self.request(**headers)[0],403, headers)
        with socket.create_connection(("127.0.0.1",self.port),timeout=1) as sock:
            sock.sendall(f"GET /api/status HTTP/1.1\r\nHost: localhost:{self.port}\r\nHost: 127.0.0.1:{self.port}\r\n\r\n".encode())
            self.assertIn(b"403",sock.recv(128).split(b"\r\n")[0])

    def test_non_get_is_never_an_action(self):
        for method in ("HEAD","POST","OPTIONS","DELETE","PATCH","PUT","CONNECT","TRACE"):
            code, headers, _ = self.request(method)
            self.assertEqual((code, headers.get("Allow")), (405,"GET"), method)

    def test_cache_reuses_one_projection_for_refreshing_clients(self):
        invocations = []
        cache = SnapshotCache(lambda: invocations.append(1) or {"city":"moscow"})
        self.assertEqual(cache.get(),cache.get())
        self.assertEqual(len(invocations),1)
