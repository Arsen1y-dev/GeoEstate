"""Read-only, aggregate audit of Engels queue, journal and saved native records.

Does not start the parser, resolve a source URL, validate external permissions,
or turn native observations into market data. Counts are not unique unless
explicitly labelled as such. All files remain in place.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit

MAX_FILE = 32 * 1024 * 1024
MAX_BULK = 64 * 1024 * 1024
MAX_BATCH_DIRS = 4096
MAX_ROWS = 100_000
ID = re.compile(r"[0-9]{1,32}\Z")
CATALOG_STATES = {"ok", "blocked", "unavailable", "temporary_error", "failed",
                  "no_confirmed_cards", "stopped", "deferred_source"}
COLLECTION_STATES = {"completed", "empty_queue", "stopped", "blocked", "failed",
                     "deferred_source_blocked", "browser_cleanup_failed", "skipped_locked"}
FEED_STATES = {"awaiting_approved_feed", "waiting_for_delivery", "staged_private",
               "already_staged", "no_eligible_observations", "failed"}
CHECK_FIELDS = ("checked", "confirmed_active", "confirmed_removed", "unknown")
DISCOVERY_FIELDS = ("found", "new", "duplicates", "rejected", "deferred")


def _stamp(value):
    try:
        d = datetime.fromisoformat(value)
        return d.astimezone(timezone.utc) if d.tzinfo is not None else None
    except (ValueError, TypeError, OverflowError):
        return None


def _iso(value):
    return value.isoformat() if value is not None else None


def _number(row, key):
    value = row.get(key)
    return value if type(value) is int and value >= 0 else None


def _name(row, states):
    value = row.get("status")
    return value if isinstance(value, str) and value in states else "unrecognized"


def _read(path, limit=MAX_FILE, optional=False):
    """Snapshot only a regular file, skip any concurrently appended tail bytes."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except FileNotFoundError:
        if optional:
            return b"", False
        raise
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError("file_budget_or_type")
        raw = f.read(info.st_size)
        if len(raw) != info.st_size:
            raise ValueError("file_changed_during_read")
    # JSONL writer appends a newline as its final committed byte.
    partial = bool(raw and not raw.endswith(b"\n"))
    return raw[:raw.rfind(b"\n") + 1] if partial else raw, partial


def _rows(path, budget, optional=False):
    data, partial = _read(path, min(MAX_FILE, budget[0]), optional=optional)
    budget[0] -= len(data)
    if partial:
        budget[1] += 1
    for i, line in enumerate(data.splitlines()):
        if i >= MAX_ROWS:
            raise ValueError("row_budget")
        try:
            row = json.loads(line)
            if not isinstance(row, dict):
                raise ValueError()
        except (ValueError, UnicodeError, RecursionError):
            budget[1] += 1
            continue
        yield row


def _offer_id(row):
    oid = str(row.get("offer_id") or "")
    return oid if row.get("source") == "yandex" and ID.fullmatch(oid) else None


def _events(root, now, since, budget):
    rows = []
    seen = set()
    for event in _rows(root / "monitoring/runs.jsonl", budget):
        start, end = _stamp(event.get("started_at")), _stamp(event.get("finished_at"))
        run = event.get("run")
        if not end or not start or start > end or end > now or not isinstance(run, str):
            budget[1] += 1
            continue
        if start < since:
            continue
        if run in seen:
            budget[1] += 1
            continue
        seen.add(run)
        collection, actuality = event.get("collection"), event.get("actuality")
        if not isinstance(collection, list) or not isinstance(actuality, list):
            continue
        col = [r for r in collection if isinstance(r, dict) and r.get("city") == "engels"
               and r.get("source") == "yandex"]
        checks = [r for r in actuality if isinstance(r, dict) and r.get("city") == "engels"
                  and r.get("source") == "yandex"]
        if len(col) > 1 or len(checks) > 1:
            budget[1] += 1
            continue
        if col or checks:
            rows.append((end, start, col[0] if col else {}, checks[0] if checks else {}, event.get("engels")))
    return sorted(rows, key=lambda x: x[0])


def _cycle_summary(events, now):
    cstates, fstates, dstates = Counter(), Counter(), Counter()
    col_counts, check_counts, discovery_counts = Counter(), Counter(), Counter()
    unknown_collection, unknown_check, unknown_discovery = 0, 0, 0
    last_queue = last_discovery = last_feed = None
    for end, start, col, check, feed in events:
        if col:
            cstate = _name(col, COLLECTION_STATES)
            cstates[cstate] += 1
            pending = _number(col, "pending_before")
            if pending is not None:
                last_queue = {"measured_at": _iso(start), "pending_before": pending, "status": cstate,
                              "stale": now - start > timedelta(minutes=45)}
            accepted = _number(col, "success")
            if pending == 0 and cstate == "empty_queue":
                accepted = 0
            if accepted is None:
                unknown_collection += 1
            else:
                col_counts["accepted"] += accepted
                for field in ("out_of_region", "closed_skipped", "errors"):
                    value = _number(col, field)
                    if value is not None:
                        col_counts[field] += value
            discovery = col.get("link_discovery")
            if isinstance(discovery, dict):
                dstate = _name(discovery, CATALOG_STATES)
                dstates[dstate] += 1
                attempted = _stamp(discovery.get("attempted_at"))
                nums = {k: _number(discovery, k) for k in DISCOVERY_FIELDS}
                valid = dstate == "ok" and None not in nums.values() and nums["found"] == nums["new"] + nums["duplicates"] + nums["deferred"]
                if valid:
                    discovery_counts.update(nums)
                elif dstate == "ok":
                    unknown_discovery += 1
                last_discovery = {"attempted_at": _iso(attempted), "status": dstate,
                                  "counts": nums if valid else None}
        if check:
            nums = {k: _number(check, k) for k in CHECK_FIELDS}
            if None in nums.values() or nums["checked"] != nums["confirmed_active"] + nums["confirmed_removed"] + nums["unknown"]:
                unknown_check += 1
            else:
                check_counts.update(nums)
        if isinstance(feed, dict) and feed.get("city") == "engels" and feed.get("source") == "approved_file" and feed.get("network") is False:
            fstate = _name(feed, FEED_STATES)
            fstates[fstate] += 1
            last_feed = {"observed_at": _iso(end), "status": fstate, "pending_before": _number(feed, "pending_before"),
                         "stale": now - end > timedelta(minutes=45)}
    # Empty queue is a native collection result, not a proof of an empty market.
    return {"cycles_observed": len(events), "native_collection_statuses": dict(cstates),
            "native_collection_operations": dict(col_counts), "native_collection_unmeasured": unknown_collection,
            "native_recheck_operations": dict(check_counts), "native_recheck_unmeasured": unknown_check,
            "native_discovery_statuses": dict(dstates), "native_discovery_operations": dict(discovery_counts),
            "native_discovery_unmeasured": unknown_discovery,
            "approved_file_statuses": dict(fstates), "last_queue": last_queue,
            "last_discovery": last_discovery, "last_approved_file": last_feed,
            "last_cycle_at": _iso(events[-1][0]) if events else None}


def _inventory(root, now, since, budget):
    raw = root / "raw"
    home = raw / "engels"
    directories = sorted((raw / "batches").glob("*/engels"))
    if len(directories) > MAX_BATCH_DIRS:
        raise ValueError("batch_budget")
    archive, seen, first = set(), set(), {}
    observations = 0
    archive_present = (home / "details.jsonl").is_file()
    queue_present = any((home / n).is_file() for n in ("yandex_monitoring_links.txt", "yandex_links.txt"))
    for row in _rows(home / "details.jsonl", budget, optional=True):
        if oid := _offer_id(row):
            archive.add(oid)
    seen.update(archive)
    outcome_keys = {"details_closed_skipped.jsonl": set(), "details_out_of_region.jsonl": set()}
    for folder in [home, *directories]:
        if folder != home:
            for row in _rows(folder / "details.jsonl", budget, optional=True):
                if not (oid := _offer_id(row)):
                    continue
                seen.add(oid)
                observed = _stamp(row.get("parsed_at"))
                if row.get("city") != "engels" or not observed or observed > now:
                    budget[1] += 1
                    continue
                observations += 1
                first[oid] = min(first.get(oid, observed), observed)
        for name, keys in outcome_keys.items():
            for row in _rows(folder / name, budget, optional=True):
                if oid := _offer_id(row):
                    keys.add(oid)
    for keys in outcome_keys.values():
        seen.update(keys)
    new = set(first) - archive
    later = set()
    last_observed = None
    for row in _rows(home / "actuality_state.jsonl", budget, optional=True):
        oid = _offer_id(row)
        checked = _stamp(row.get("last_checked_at"))
        if oid in new and checked is not None and first[oid] < checked <= now and type(row.get("is_closed")) is bool:
            later.add(oid)
            last_observed = max(last_observed or checked, checked)
    queue = set()
    for name in ("yandex_monitoring_links.txt", "yandex_links.txt"):
        data, partial = _read(home / name, min(MAX_FILE, budget[0]), optional=True)
        budget[0] -= len(data)
        budget[1] += int(partial)
        for line in data.splitlines():
            try:
                url = urlsplit(line.decode().strip())
                m = re.fullmatch(r"/offer/([0-9]{1,32})/?", url.path)
                if url.scheme == "https" and url.netloc == "realty.yandex.ru" and m:
                    queue.add(m.group(1))
            except (ValueError, UnicodeError):
                budget[1] += 1
    return {"archive_native_yandex_unique_ids": len(archive),
            "saved_batch_observations": observations, "saved_batch_unique_ids": len(first),
            "saved_batch_unique_new_over_archive": len(new),
            "window_new_batch_unique_over_archive": sum(first[oid] >= since for oid in new),
            "archive_input_present": archive_present, "queue_input_present": queue_present,
            "saved_new_ids_with_later_native_state": len(later),
            "last_later_native_state_at": _iso(last_observed),
            "native_queue_unique_ids": len(queue),
            "native_queue_without_saved_or_rejected": len(queue - seen),
            "native_queue_out_of_region_ids": len(queue & outcome_keys["details_out_of_region.jsonl"])}


def report(root, hours=24, now=None):
    if not 1 <= hours <= 168:
        raise ValueError("hours_out_of_range")
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(hours=hours)
    budget = [MAX_BULK, 0]
    events = _events(root, now, since, budget)
    summary = _cycle_summary(events, now)
    inv = _inventory(root, now, since, budget)
    feed = root / "engels-feed"
    flags = {name: (feed / name).is_file() and not (feed / name).is_symlink()
             for name in ("pins.json", "policy.json", "approved-index.json")}
    inbox = feed / "inbox"
    native = inv["native_queue_without_saved_or_rejected"]
    reason = "unknown"
    if budget[1] == 0 and inv["archive_input_present"] and inv["queue_input_present"] and native == 0 and summary["last_queue"] and summary["last_queue"]["status"] == "empty_queue" and not summary["last_queue"]["stale"]:
        reason = "all_queued_ids_saved_or_rejected" if inv["native_queue_unique_ids"] else "no_native_queue_ids"
    return {"city": "engels", "observed_at": _iso(now), "window_start": _iso(since),
            "journal_and_inventory_invalid_or_partial": budget[1], "complete_read": budget[1] == 0,
            "summary": summary, "inventory": inv, "native_empty_queue_reason": reason,
            "approved_file_configuration": "configured_not_validated" if all(flags.values()) else "not_configured",
            "approved_file_ready_packages": sum(1 for p in inbox.glob("*.ready") if p.is_file()),
            "approved_file_delivered_packages": sum(1 for p in inbox.glob("*.done") if p.is_file()),
            "source_use_verified": False, "market_coverage_verified": False, "model_ready": False,
            "writes": False, "network": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--hours", type=int, default=24)
    args = parser.parse_args()
    try:
        print(json.dumps(report(args.data_root, args.hours), sort_keys=True, ensure_ascii=False))
    except (OSError, ValueError, TypeError):
        print(json.dumps({"city": "engels", "status": "unavailable_or_budget_exceeded", "writes": False, "network": False}))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
