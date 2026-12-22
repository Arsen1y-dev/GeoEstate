"""Read only bounded operational inputs and emit a small, allowlisted snapshot."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import stat
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path

CITY_IDS = ("moscow", "spb", "saratov", "engels")
CYCLE_LATE = timedelta(minutes=30)
# Airflow runs its bounded 24-hour quality audit daily; not a current queue reading.
AIRFLOW_HISTORICAL_AFTER = timedelta(hours=2)
AIRFLOW_REPORT_ZONE = ZoneInfo("Europe/Saratov")
AIRFLOW_REPORT_GRACE = timedelta(minutes=20)
BLOCK_WINDOW = timedelta(hours=24)
JOURNAL_BYTES = 1024 * 1024
JOURNAL_LINES = 512
ROW_BYTES = 64 * 1024
MARKER_BYTES = 4096
ACTIVE = {"ok", "completed"}
BLOCKED = {"blocked", "deferred_source_blocked"}
PAUSED = {"stopped", "locked", "skipped_locked", "deferred_browser_cleanup", "browser_cleanup_failed", "paused"}
STATUSES = ACTIVE | BLOCKED | PAUSED | {
    "empty_queue", "awaiting_approved_feed", "waiting_for_delivery", "staged_private", "already_staged", "no_eligible_observations", "unknown", "failed", "temporary_error", "no_confirmed_cards", "unavailable", "deferred_source", "inconsistent",
}


@dataclass(frozen=True)
class Inputs:
    journal: Path
    access_marker: Path
    facts: Path
    disk: Path
    proc: Path = Path("/proc")
    monitor_cgroup: Path | None = None


def timestamp(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 48:
        return None
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.astimezone(timezone.utc) if parsed.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def iso(value):
    return value.isoformat(timespec="seconds") if value is not None else None


def count(value):
    return value if type(value) is int and 0 <= value <= 10**15 else None


def status(value):
    return value if isinstance(value, str) and value in STATUSES else "unknown"


def items(value):
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def fields(row, *names):
    return {key: count(row.get(key)) for key in names}


def _bounded(path: Path, limit: int, *, tail: bool = False):
    try:
        # Nonblocking open plus fstat prevents a malformed FIFO/device from
        # turning a metric into an indefinitely waiting HTTP request.
        flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                return b"", False
            if tail and info.st_size > limit:
                stream.seek(info.st_size - limit - 1)
                before = stream.read(1)
                return stream.read(limit), before != b"\n"
            content = stream.read(limit + 1)
            return (content[:limit] if tail else b"", False) if len(content) > limit else (content, False)
    except OSError:
        return b"", False


def _text(path, limit=MARKER_BYTES):
    raw, _ = _bounded(path, limit)
    return raw.decode("ascii", "ignore").strip()


def _json(raw):
    try:
        value = json.loads(raw)
        return value if isinstance(value, dict) else {}
    except (ValueError, UnicodeError, RecursionError):
        return {}


def _runs(path, now):
    raw, trim_front = _bounded(path, JOURNAL_BYTES, tail=True)
    records = raw.split(b"\n")
    if trim_front:
        records = records[1:]
    result = []
    # The trailing part is not committed until the writer appends a newline.
    for line in records[-JOURNAL_LINES - 1:-1]:
        event = _json(line) if 0 < len(line) <= ROW_BYTES else {}
        at = timestamp(event.get("finished_at"))
        started = timestamp(event.get("started_at"))
        if started is not None and at is not None and started <= at <= now:
            result.append((at, event))
    return sorted(result, key=lambda x: x[0])


def _links(row, finished):
    at = timestamp(row.get("attempted_at"))
    if at is None or at > finished:
        at = finished
    state = status(row.get("status"))
    stats = dict(fields(row, "found", "new", "duplicates", "rejected", "deferred"))
    if state != "ok":
        # A blocked or unrecognized page is an attempt, not a measured zero.
        stats.update(found=None, new=None, duplicates=None, deferred=None)
    return {"at": iso(at), "status": state, **stats}


def _details(row, finished):
    return {"at": iso(finished), "status": "blocked" if row.get("captcha_stopped") is True else status(row.get("status")),
            "accepted": 0 if row.get("status") == "empty_queue" and row.get("pending_before") == 0 else count(row.get("success")), **fields(row, "out_of_region", "closed_skipped", "errors")}


def _actuality(row, finished, last_confirmed=None):
    numbers = fields(row, "checked", "confirmed_active", "confirmed_removed", "unknown")
    active, removed, checked, unknown = (numbers[key] for key in ("confirmed_active", "confirmed_removed", "checked", "unknown"))
    complete = None not in (active, removed, checked, unknown)
    valid = complete and active + removed + unknown == checked
    confirmed = active + removed if valid else None
    state = "blocked" if row.get("stopped_on_block") is True else "inconsistent" if complete and not valid else status(row.get("status"))
    return {"at": iso(finished), "status": state,
            "confirmed": confirmed, "last_confirmed_at": iso(finished) if confirmed else last_confirmed, **numbers}


def _blank(id):
    return {"id": id, "mode": "unknown", "queue": {"pending_before": None, "measured_at": None, "status": "unknown"},
            "last_cycle_at": None, "approved_feed": None, "pipeline": {"links": _links({}, None), "details": _details({}, None),
                                                "actuality": _actuality({}, None)}}


def _pipeline(events, now, access):
    cities = {city: _blank(city) for city in CITY_IDS}
    last_cycle = last_block = global_pause = global_failure = None
    for finished, event in events:
        pilot = event.get("kind") == "link_discovery"
        sources = event.get("blocked_sources")
        collection = event.get("collection")
        actuality = event.get("actuality")
        reported_block = isinstance(sources, list) and "yandex" in sources
        recorded_block = (any(row.get("source") == "yandex" and row.get("captcha_stopped") is True
                              for row in items(collection))
                          or any(row.get("source") == "yandex" and row.get("stopped_on_block") is True
                                 for row in items(actuality)))
        if (reported_block or recorded_block) and (access is None or finished >= access):
            last_block = finished
        if pilot:
            for row in items(event.get("discovery")):
                id = row.get("city")
                if isinstance(id, str) and id in cities and status(row.get("status")) != "deferred_source":
                    record = _links(row, finished)
                    prev = cities[id]["pipeline"]["links"]["at"]
                    if prev is None or record["at"] >= prev:
                        cities[id]["pipeline"]["links"] = record
            continue

        # Approved-file intake is an independent stage, never substitute it for native Yandex.
        feed = event.get("engels")
        if isinstance(feed, dict) and feed.get("city") == "engels" and feed.get("source") == "approved_file":
            cities["engels"]["approved_feed"] = {"at": iso(finished), "status": status(feed.get("status")), "stale": now - finished > CYCLE_LATE,
                **fields(feed, "pending_before", "success", "checked", "offers", "due", "routed", "routed_gar", "outside_archive", "added_events")}
        if not isinstance(collection, (dict, list)) and not isinstance(actuality, list):
            continue
        last_cycle = finished
        global_pause = global_failure = None
        if ((isinstance(collection, dict) and status(collection.get("status")) == "failed")
                or any(status(row.get("status")) == "failed" and "city" not in row for row in items(actuality))):
            global_failure = finished
        if ((isinstance(collection, dict) and status(collection.get("status")) in PAUSED)
                or any(status(row.get("status")) in PAUSED and "city" not in row for row in items(actuality))):
            global_pause = finished
        if isinstance(collection, dict) and status(collection.get("status")) in BLOCKED:
            if access is None or finished >= access:
                # The event proves a deferral, not when the original block happened.
                global_pause = finished
        started = timestamp(event.get("started_at"))
        measured = started if started is not None and started <= finished else finished
        for row in items(collection):
            id = row.get("city")
            if not isinstance(id, str) or id not in cities or row.get("source") != "yandex":
                continue
            city = cities[id]
            city["last_cycle_at"] = iso(finished)
            city["pipeline"]["details"] = _details(row, finished)
            discovery = row.get("link_discovery")
            if isinstance(discovery, dict):
                record = _links(discovery, finished)
                prev = city["pipeline"]["links"]["at"]
                if prev is None or record["at"] >= prev:
                    city["pipeline"]["links"] = record
            pending = count(row.get("pending_before"))
            if pending is not None:
                city["queue"] = {"pending_before": pending, "measured_at": iso(measured),
                                 "status": "stale" if now - measured > CYCLE_LATE else "empty" if pending == 0 else "ready"}
        for row in items(actuality):
            id = row.get("city")
            if not isinstance(id, str) or id not in cities or row.get("source") != "yandex":
                continue
            city = cities[id]
            city["last_cycle_at"] = iso(finished)
            last_confirmed = city["pipeline"]["actuality"]["last_confirmed_at"]
            city["pipeline"]["actuality"] = _actuality(row, finished, last_confirmed)

    blocked_until = last_block + BLOCK_WINDOW if last_block is not None else None
    blocked = blocked_until is not None and blocked_until > now
    cycle_state = ("unknown" if last_cycle is None else "stale" if now - last_cycle > CYCLE_LATE
                   else "failed" if global_failure else "paused" if global_pause else "current")
    source = {"last_cycle_at": iso(last_cycle), "cycle_status": cycle_state, "source_blocked": blocked,
              "blocked_until": iso(blocked_until) if blocked else None}
    for city in cities.values():
        cycle = timestamp(city["last_cycle_at"])
        details = city["pipeline"]["details"]
        actual = city["pipeline"]["actuality"]
        paused = any(s["status"] in PAUSED and s["at"] == city["last_cycle_at"] for s in (details, actual))
        if blocked:
            mode = "blocked"
        elif cycle_state in {"paused", "failed"}:
            mode = cycle_state
        elif cycle is None:
            mode = "unknown"
        elif now - cycle > CYCLE_LATE:
            mode = "stale"
        elif paused:
            mode = "paused"
        elif any(s["status"] in {"failed", "inconsistent"} and s["at"] == city["last_cycle_at"] for s in (details, actual)):
            mode = "failed"
        elif city["queue"]["status"] == "empty":
            mode = "empty_queue"
        else:
            mode = "current"
        city["mode"] = mode
    return source, list(cities.values())


def _disk(path):
    try:
        total, _, free = shutil.disk_usage(path)
        return {"free_bytes": free, "total_bytes": total}
    except OSError:
        return {"free_bytes": None, "total_bytes": None}


def _scalar(path):
    raw = _text(path, 64)
    return int(raw) if re.fullmatch(r"[0-9]{1,15}", raw) else None


def _memory(inputs):
    values = {}
    for row in _text(inputs.proc / "meminfo", 8192).splitlines():
        if match := re.fullmatch(r"(MemTotal|MemAvailable|SwapTotal|SwapFree): +([0-9]{1,12}) kB", row):
            values[match[1]] = int(match[2]) * 1024
    pressure = None
    for row in _text(inputs.proc / "pressure" / "memory", 1024).splitlines():
        if match := re.match(r"^some avg10=([0-9.]+) ", row):
            try:
                raw = float(match[1])
                pressure = raw if math.isfinite(raw) and 0 <= raw <= 100 else None
            except ValueError:
                pass
    cgroup = inputs.monitor_cgroup
    limit_text = _text(cgroup / "memory.max", 64) if cgroup else ""
    limit = int(limit_text) if re.fullmatch(r"[0-9]{1,15}", limit_text) else None
    stats = {}
    if cgroup:
        for path, names in (("memory.stat", ("anon", "file")), ("memory.events", ("oom_kill",))):
            for line in _text(cgroup / path, 8192).splitlines():
                key, _, raw = line.partition(" ")
                if key in names and re.fullmatch(r"[0-9]{1,15}", raw):
                    stats[key] = int(raw)
    return {"total_bytes": values.get("MemTotal"), "available_bytes": values.get("MemAvailable"),
            "swap_total_bytes": values.get("SwapTotal"), "swap_used_bytes": values["SwapTotal"]-values["SwapFree"] if values.get("SwapTotal", -1) >= values.get("SwapFree", 0) and "SwapFree" in values else None,
            "pressure_some_avg10": pressure, "monitor_used_bytes": _scalar(cgroup / "memory.current") if cgroup else None,
            "monitor_limit_bytes": limit, "monitor_anon_bytes": stats.get("anon"), "monitor_file_bytes": stats.get("file"),
            "monitor_swap_bytes": _scalar(cgroup / "memory.swap.current") if cgroup else None,
            "monitor_oom_kill": stats.get("oom_kill"),
            "monitor_limit_status": "bounded" if limit is not None else "unlimited" if limit_text == "max" else "unknown"}


def _verified(path, now):
    data = _json(_bounded(path, MARKER_BYTES)[0])
    at = timestamp(data.get("verified_at"))
    proof = data.get("verification_sha256")
    if (data.get("status") != "verified" or at is None or at > now
            or not isinstance(proof, str) or not re.fullmatch(r"[0-9a-f]{64}", proof)):
        return {"verified_at": None, "status": "unknown"}
    return {"verified_at": iso(at), "status": "verified"}


def _release(path, now):
    data = _json(_bounded(path, MARKER_BYTES)[0])
    at = timestamp(data.get("observed_at"))
    valid = data.get("status") == "observed" and at is not None and at <= now
    values = {key: data.get(key) if valid and isinstance(data.get(key), str)
              and re.fullmatch(r"[0-9a-f]{12,40}", data[key]) else None for key in ("monitoring", "dashboard", "api")}
    return {"observed_at": iso(at) if any(values.values()) else None, **values}


def _airflow_schedule(now, checked):
    """Daily 03:20 Saratov DAG; age and missed deadline are separate facts."""
    local = now.astimezone(AIRFLOW_REPORT_ZONE)
    scheduled = local.replace(hour=3, minute=20, second=0, microsecond=0)
    # While the current 03:20 run is in its grace period, require yesterday's.
    required = scheduled if local >= scheduled + AIRFLOW_REPORT_GRACE else scheduled - timedelta(days=1)
    next_deadline = (required + timedelta(days=1) + AIRFLOW_REPORT_GRACE).astimezone(timezone.utc)
    overdue = checked is None or checked < required
    return {"stale": overdue, "overdue": overdue,
            "historical": checked is None or now-checked > AIRFLOW_HISTORICAL_AFTER,
            "age_seconds": int((now-checked).total_seconds()) if checked is not None else None,
            "expected_interval_hours": 24, "expected_local_time": "03:20 Саратов",
            "required_since": iso(required.astimezone(timezone.utc)),
            "next_deadline_at": iso(next_deadline)}


def _ops_facts(path, now):
    data = _json(_bounded(path, MARKER_BYTES)[0])
    at = timestamp(data.get("observed_at"))
    if at is None or at > now:
        return {"observed_at": None, "stale": True, "services": {}, "airflow": {"status": "unknown", **_airflow_schedule(now,None)}, "tls": {}}
    services = {}
    for key in ("monitoring", "api", "clickhouse", "airflow", "qwen"):
        row = data.get("services", {}).get(key) if isinstance(data.get("services"), dict) else None
        if not isinstance(row, dict): continue
        state = row.get("state")
        services[key] = {"state": state if state in ("running", "active", "inactive", "failed", "exited", "restarting") else "unknown",
                         **fields(row, "memory_bytes", "memory_limit_bytes", "swap_bytes", "oom_kill", "cpu_quota_us")}
    a = data.get("airflow") if isinstance(data.get("airflow"), dict) else {}
    checked = timestamp(a.get("quality_checked_at"))
    generated = timestamp(a.get("generated_at"))
    valid = checked is not None and generated is not None and checked <= generated <= now
    cities = {}
    for key in CITY_IDS:
        row = a.get("cities", {}).get(key) if isinstance(a.get("cities"), dict) else None
        if not valid or not isinstance(row, dict): continue
        quality = row.get("quality")
        cities[key] = {"quality": quality if quality in ("ok", "unhealthy", "error") else "unknown",
                       **fields(row,"accepted_cards","confirmed_rechecks","unknown_rechecks")}
    airflow = {"generated_at": iso(generated) if valid else None, "quality_checked_at": iso(checked) if valid else None,
               **_airflow_schedule(now,checked if valid else None),
               "window_hours": count(a.get("window_hours")) if valid else None,
               "status": a.get("status") if valid and a.get("status") in ("ok", "degraded", "unknown") else "unknown",
               "cities": cities}
    t = data.get("tls") if isinstance(data.get("tls"), dict) else {}
    expiry = timestamp(t.get("expires_at"))
    tls = {"status": t.get("status") if t.get("status") in ("verified", "unavailable", "unknown") else "unknown", "expires_at": iso(expiry)}
    return {"observed_at": iso(at), "stale": now-at > timedelta(minutes=10), "services": services, "airflow": airflow, "tls": tls}


def _traffic(events, now):
    """Count recorded native pipeline events, not estimates of total supply.

    Repeated run/city rows and repeated discovery timestamps count once.
    Missing metrics remain unknown, and a bounded journal may cover only
    part of the requested interval. Approved-file intake remains separate.
    """
    records = {city: {"links": {}, "details": {}, "checks": {}} for city in CITY_IDS}
    for finished, event in events:
        run = event.get("run")
        run = run if isinstance(run, str) and run else (event.get("started_at"), finished)
        pilot = event.get("kind") == "link_discovery"
        for row in items(event.get("discovery") if pilot else event.get("collection")):
            city = row.get("city")
            if city not in CITY_IDS or (not pilot and row.get("source") != "yandex"):
                continue
            if not pilot:
                records[city]["details"][run] = (finished, _details(row, finished)["accepted"])
            discovery = row if pilot else row.get("link_discovery")
            if not isinstance(discovery, dict) or status(discovery.get("status")) == "deferred_source":
                continue
            at = timestamp(discovery.get("attempted_at"))
            if at is None or at > finished:
                at = finished
            records[city]["links"][at] = _links(discovery, finished)
        for row in items(event.get("actuality")):
            city = row.get("city")
            if city in CITY_IDS and row.get("source") == "yandex":
                records[city]["checks"][run] = (finished, _actuality(row, finished)["confirmed"])
    result = {}
    for city, record in records.items():
        attempts = sorted(record["links"].items())
        successful = [(at, row) for at, row in attempts if row["status"] == "ok" and row["new"] is not None]
        last = attempts[-1][1] if attempts else None
        reason = "no_telemetry"
        if last:
            if last["status"] != "ok" or last["new"] is None:
                reason = "no_success"
            elif last["new"] > 0:
                reason = "new_links"
            elif last["found"] == 0:
                reason = "no_candidates"
            elif last["found"] and last["duplicates"] == last["found"] and last["deferred"] == 0:
                reason = "all_known"
            else:
                reason = "no_new_confirmed"
        summary = {"last_attempt_at": iso(attempts[-1][0]) if attempts else None,
                   "last_success_at": iso(successful[-1][0]) if successful else None,
                   "reason": reason, "windows": {}}
        for hours in (6, 24):
            start = now - timedelta(hours=hours)
            links = [row for at, row in attempts if start < at <= now]
            def totals(values):
                known = [value for value in values if value is not None]
                return (sum(known) if known else None, len(values)-len(known))
            new, missing_links = totals([row["new"] for row in links])
            accepted, missing_details = totals([value for at, value in record["details"].values() if start < at <= now])
            confirmed, missing_checks = totals([value for at, value in record["checks"].values() if start < at <= now])
            summary["windows"][str(hours)] = {"journal_reaches_start": bool(events and events[0][0] <= start),
                "attempts": len(links), "successful_polls": sum(row["status"] == "ok" and row["new"] is not None for row in links),
                "new_links": new, "accepted_cards": accepted, "confirmed_rechecks": confirmed,
                "missing_links": missing_links, "missing_cards": missing_details, "missing_rechecks": missing_checks}
        result[city] = summary
    return result


def get_snapshot(inputs: Inputs, now=None):
    now = now or datetime.now(timezone.utc)
    access = timestamp(_text(inputs.access_marker))
    access = access if access is not None and access <= now else None
    events = _runs(inputs.journal, now)
    source, cities = _pipeline(events, now, access)
    traffic = _traffic(events, now)
    for city in cities:
        city["traffic"] = traffic[city["id"]]
    return {"schema": 1, "fixture": False, "generated_at": iso(now), "source": source, "cities": cities,
            "system": {"disk": _disk(inputs.disk), "memory": _memory(inputs),
                       "verified_backup": _verified(inputs.facts / "verified-backup.json", now),
                       "operations": _ops_facts(inputs.facts / "operations.json", now),
                       "release": _release(inputs.facts / "active-release.json", now)}}


def demo_snapshot(now=None):
    now = now or datetime.now(timezone.utc)
    finish = now - timedelta(minutes=4)
    start = finish - timedelta(minutes=5)
    previous = now - timedelta(minutes=44)
    older = [(previous, {"started_at": iso(previous), "collection": [
        {"city": "saratov", "source": "yandex", "pending_before": 2, "status": "completed", "success": 2}],
        "actuality": [{"city": "saratov", "source": "yandex", "status": "completed", "checked": 4,
                       "confirmed_active": 3, "confirmed_removed": 1, "unknown": 0}]})]
    rows = [{"city": "moscow", "source": "yandex", "pending_before": 29, "status": "completed", "success": 6,
             "out_of_region": 1, "closed_skipped": 0, "errors": 0,
             "link_discovery": {"attempted_at": iso(start), "status": "ok", "new": 9, "found": 27, "duplicates": 18,
                                "rejected": 0, "deferred": 0}},
            {"city": "spb", "source": "yandex", "pending_before": 0, "status": "empty_queue",
             "link_discovery": {"attempted_at": iso(start), "status": "no_confirmed_cards"}}]
    jobs = [{"city": "moscow", "source": "yandex", "checked": 12, "confirmed_active": 9,
             "confirmed_removed": 2, "unknown": 1, "status": "completed"},
            {"city": "spb", "source": "yandex", "checked": 8, "confirmed_active": 7,
             "confirmed_removed": 1, "unknown": 0, "status": "completed"}]
    source, cities = _pipeline(older + [(finish, {"started_at": iso(start), "collection": rows, "actuality": jobs})], now, None)
    return {"schema": 1, "fixture": True, "generated_at": iso(now), "source": source, "cities": cities, "system": {
        "disk": {"total_bytes": 60 * 2**30, "free_bytes": 24 * 2**30 + 2**29},
        "memory": {"total_bytes": 8 * 2**30, "available_bytes": 2 * 2**30 + 2**29, "pressure_some_avg10": .07,
                   "monitor_used_bytes": 1150 * 2**20, "monitor_limit_bytes": 2800 * 2**20, "monitor_limit_status": "bounded",
                   "monitor_anon_bytes": 640 * 2**20, "monitor_file_bytes": 460 * 2**20, "monitor_swap_bytes": 0, "monitor_oom_kill": 0},
        "verified_backup": {"verified_at": iso(now - timedelta(hours=3)), "status": "verified"},
        "release": {"observed_at": iso(now - timedelta(hours=3)), "monitoring": "0123456789ab",
                    "api": "abcdef012345", "dashboard": "6789abcdef01"},
    }}
