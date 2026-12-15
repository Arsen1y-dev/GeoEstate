"""Read-only proof of one isolated Engels intake → recheck; not a deployment."""
from datetime import datetime, timedelta, timezone
import csv
import io
import os
from stat import S_IMODE

from .cycle import OUT_NAME, _check_members
from .exports import OPEN_RECHECK
from .intake import CITY, EVIDENCE, PACKAGE_LIMIT, SOURCE, number, observed, offer_url, parse_json
from .registry import private_output_parent, read_checked

MAX_MEMBER = 8 * 1024 * 1024
IDENTITY = ("address", "url", "area_total", "rooms", "is_studio", "locality_evidence")
CATALOG_PATH = "processed/engels/enriched_listings.csv"
ACTUALITY_PATH = "raw/engels/actuality_state.jsonl"


def _private_dir(path):
    s = path.stat()
    if not path.is_dir() or path.resolve() != path or s.st_uid != os.getuid() or S_IMODE(s.st_mode) & 0o077:
        raise ValueError("release_evidence_requires_a_private_directory")


def _sealed(cycle, sha, package):
    private_output_parent(cycle)
    if cycle.name != OUT_NAME:
        raise ValueError("wrong_private_cycle_output_name")
    _private_dir(cycle)
    result = parse_json(read_checked(cycle / "CYCLE.json", 65_536, sha))
    if (not isinstance(result, dict) or result.get("schema") != 1
            or result.get("city") != CITY or result.get("source") != SOURCE or result.get("status") != "staged_private"
            or result.get("deployed") is not False or result.get("network") is not False):
        raise ValueError("unreviewable_cycle_scope")
    stage = cycle / "engels-staging"
    _private_dir(stage)
    ready = parse_json(read_checked(stage / "READY.json", 65_536, result["ready_sha256"]))
    if (not isinstance(ready, dict) or not isinstance(ready.get("members"), list)
            or any(not isinstance(m, dict) or type(m.get("bytes")) is not int
                   or not 0 <= m["bytes"] <= MAX_MEMBER for m in ready["members"])
            or ready.get("valuation") is not False or ready.get("map_pins") is not False):
        raise ValueError("unreviewable_member_scope")
    _check_members(stage, ready)
    hashes = {m["path"]: m["sha256"] for m in ready["members"]}
    catalog = {}
    for row in csv.DictReader(io.StringIO(read_checked(stage / CATALOG_PATH, MAX_MEMBER,
                                                       hashes[CATALOG_PATH]).decode("utf-8"))):
        key = row["offer_id"]
        if (key in catalog or row["city"] != CITY or row["source"] != SOURCE
                or row["observation_scope"] != "city_market" or row["locality_evidence"] != "gar_settlement"
                or row["locality"] != "Энгельс" or row["latitude"] or row["longitude"]
                or row["coordinate_evidence"] or offer_url(SOURCE, key, row["url"]) != row["url"]):
            raise ValueError("unreviewable_catalog_origin")
        catalog[key] = row
    events = {}
    for line in read_checked(stage / ACTUALITY_PATH, MAX_MEMBER, hashes[ACTUALITY_PATH]).splitlines():
        event = parse_json(line)
        key = event["offer_id"]
        if (key not in catalog or event["city"] != CITY or event["source"] != SOURCE
                or type(event["is_closed"]) not in (bool, type(None))):
            raise ValueError("unreviewable_event_origin")
        events.setdefault(key, []).append(event)
    doc = parse_json(read_checked(package, PACKAGE_LIMIT, result["package_sha256"]))
    if (not isinstance(doc, dict) or doc.get("city") != CITY or doc.get("source") != SOURCE
            or not isinstance(doc.get("records"), list)):
        raise ValueError("unreviewable_package_origin")
    return result, catalog, events, doc["records"]


def _typed_package(records, expected, now):
    selected = {}
    for row in records:
        if (not isinstance(row, dict) or row.get("status") != expected or row.get("evidence") != EVIDENCE[expected]
                or row.get("city") != CITY or row.get("source") != SOURCE
                or row.get("observation_scope") != "live"):
            continue
        key = row["offer_id"]
        try:
            url = offer_url(SOURCE, key, row["url"])
            stamp = observed(row["observed_at"], now)
            price = number(row["price_rub"], 100_001, 1_000_000_000)
        except ValueError:
            continue
        if key in selected:
            raise ValueError("repeat_offer_in_release_evidence")
        selected[key] = (url, stamp, price)
    return selected


def release_check(capture_cycle, capture_sha, capture_package, recheck_cycle, recheck_sha, recheck_package, now=None):
    now = datetime.now(timezone.utc) if now is None else now
    soon, before, _, first_input = _sealed(capture_cycle, capture_sha, capture_package)
    later, after, events, second_input = _sealed(recheck_cycle, recheck_sha, recheck_package)
    if (soon["package_sha256"] == later["package_sha256"]
            or any(soon[key] != later[key] for key in ("policy_sha256", "registry_sha256"))
            or not before.keys() <= after.keys()):
        raise ValueError("release_cycles_are_not_an_isolated_pair")
    initial = _typed_package(first_input, "captured", now)
    second = _typed_package(second_input, "verified", now)
    confirmed = 0
    for key in initial.keys() & second.keys() & before.keys():
        url, first, price = initial[key]
        later_url, last, current = second[key]
        kept = before[key]
        updated = after[key]
        state = events.get(key, [])
        if (url == later_url == kept["url"] and str(price) == kept["price"]
                and observed(kept["first_seen_at"], now) == first == observed(updated["first_seen_at"], now)
                and all(kept[field] == updated[field] for field in IDENTITY)
                and last - first >= OPEN_RECHECK and now - last <= timedelta(hours=24)
                and state and state[-1]["is_closed"] is False and state[-1]["price"] == current
                and observed(state[-1]["checked_at"], now) == last):
            confirmed += 1
    return {"city": CITY, "status": "paired_stage_verified" if confirmed else "no_confirmed_same_offer",
            "same_offer_confirmed": confirmed, "writes": False, "network": False, "deployed": False,
            "live_source_verified": False}
