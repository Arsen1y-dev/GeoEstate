"""Offline, licensed-file intake for Engels; no scraping and no inferred closures."""

from collections import Counter
import csv
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import sqlite3
from stat import S_IMODE
from urllib.parse import urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from .registry import address_label, load_index, read_checked, structured_key

CITY = "engels"
ZONE = ZoneInfo("Europe/Saratov")
NO_PINS = {"latitude": "", "longitude": "", "coordinate_evidence": ""}
PACKAGE_LIMIT = 512 * 1024
ROW_LIMIT = 250
# The staged contract covers one provider URL schema end-to-end. No fallback
# to inferred localities in broad paths, regional mirror hosts or other feeds.
SOURCE, HOST = "yandex", "realty.yandex.ru"
EVIDENCE = {
    "captured": "exact_offer_capture",
    "verified": "exact_offer_active",
    "withdrawn": "exact_offer_explicitly_withdrawn",
    "unknown": "exact_offer_inconclusive",
}
NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,62}\Z")
OFFER_ID = re.compile(r"[1-9][0-9]{0,31}\Z")
STORE_NAME = "engels-intake.sqlite3"
HEAD = (
    "city", "source", "offer_id", "url", "address", "locality", "locality_evidence",
    "latitude", "longitude", "coordinate_evidence", "observation_scope",
    "price", "area_total", "rooms", "is_studio", "is_share", "is_closed",
    "parsed_at", "first_seen_at", "last_checked_at",
)
DDL = (
    "CREATE TABLE IF NOT EXISTS policy (id INTEGER PRIMARY KEY CHECK(id=1), sha TEXT NOT NULL, source TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS offers (
       offer_id TEXT PRIMARY KEY, url TEXT NOT NULL, house_guid TEXT NOT NULL, address TEXT NOT NULL,
       rooms INTEGER NOT NULL, studio INTEGER NOT NULL, area REAL NOT NULL, first_at TEXT NOT NULL
       ) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS observations (
       offer_id TEXT NOT NULL REFERENCES offers, stamped TEXT NOT NULL,
       kind TEXT NOT NULL CHECK(kind IN ('captured','verified','withdrawn','unknown')),
       price REAL, registry_sha TEXT NOT NULL, PRIMARY KEY (offer_id, stamped)
       ) WITHOUT ROWID""",
    "CREATE TABLE IF NOT EXISTS receipts (sha TEXT PRIMARY KEY, result TEXT NOT NULL) WITHOUT ROWID",
)


class Refuse(ValueError):
    """Fixed diagnostic only; a bad listing never prints its raw address."""


def parse_json(raw):
    def unique(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate_json_key")
            result[key] = value
        return result

    def prohibit(_value):
        raise ValueError("nonfinite_json")

    return json.loads(raw, object_pairs_hook=unique, parse_constant=prohibit)


def guard_store(root: Path, *, must_exist=True) -> Path:
    if (not root.is_absolute() or root.name != "engels-intake" or root.is_symlink()
            or any(p.name in {"raw", "processed", "monitoring"} for p in root.parents)
            or ".." in root.parts or root.resolve() != root or not root.is_dir()
            or root.stat().st_uid != os.getuid() or S_IMODE(root.stat().st_mode) & 0o077):
        raise ValueError("state_requires_a_private_dedicated_engels_intake_directory")
    db = root / STORE_NAME
    if (db.is_symlink() or db.exists() and
            (not db.is_file() or db.stat().st_uid != os.getuid() or S_IMODE(db.stat().st_mode) & 0o077)):
        raise ValueError("state_database_is_not_private_and_regular")
    if must_exist and not db.is_file():
        raise ValueError("missing_state_database")
    return db


def approved_policy(path, digest):
    doc = parse_json(read_checked(path, 8192, digest))
    if (not isinstance(doc, dict)
            or set(doc) != {"schema", "city", "feed_id", "source", "authority", "approval_reference"}
            or type(doc["schema"]) is not int or doc["schema"] != 1 or doc["city"] != CITY
            or not isinstance(doc["feed_id"], str) or not NAME.fullmatch(doc["feed_id"])
            or doc["source"] != SOURCE
            or doc["authority"] not in ("licensed_feed", "owner_provided")
            or not isinstance(doc["approval_reference"], str)
            or not NAME.fullmatch(doc["approval_reference"])):
        raise ValueError("unsupported_or_unapproved_feed_policy")
    return doc


def read_package(path, digest, policy):
    doc = parse_json(read_checked(path, PACKAGE_LIMIT, digest))
    if (not isinstance(doc, dict) or set(doc) != {"schema", "city", "feed_id", "source", "records"}
            or type(doc["schema"]) is not int or doc["schema"] != 1
            or any(doc[key] != policy[key] for key in ("city", "source", "feed_id"))
            or not isinstance(doc["records"], list) or not 1 <= len(doc["records"]) <= ROW_LIMIT):
        raise ValueError("wrong_feed_city_or_package_size")
    return doc["records"]


def offer_url(source, offer_id, value):
    if (not isinstance(offer_id, str) or not OFFER_ID.fullmatch(offer_id)
            or not isinstance(value, str) or len(value) > 1024
            or not value.isascii() or any(ord(c) < 33 or ord(c) == 127 for c in value)):
        raise Refuse("bad_offer_identity")
    try:
        split = urlsplit(value)
    except ValueError:
        raise Refuse("bad_offer_identity") from None
    path = f"/offer/{offer_id}"
    if (source != SOURCE or split.scheme != "https" or split.netloc != HOST
            or split.fragment or split.path not in {path, path + "/"}):
        raise Refuse("bad_offer_identity")
    return urlunsplit(("https", HOST, path + "/", "", ""))


def observed(value, now):
    if not isinstance(value, str) or len(value) > 56:
        raise Refuse("invalid_capture_time")
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        raise Refuse("invalid_capture_time") from None
    if stamp.tzinfo is None or stamp > now or now - stamp > timedelta(days=14):
        raise Refuse("invalid_capture_time")
    return stamp.astimezone(timezone.utc)


def number(value, lower, upper):
    if type(value) not in (int, float) or not lower <= value <= upper or not math.isfinite(value):
        raise Refuse("invalid_apartment_values")
    return float(value)


def exact_apartment(record, registry, day):
    if (record.get("listing_type") != "apartment" or record.get("deal") != "sale"
            or record.get("rights") != "entire" or record.get("market") != "secondary"
            or record.get("currency") != "RUB"):
        raise Refuse("unsupported_property_scope")
    address = record.get("address")
    if not isinstance(address, dict):
        raise Refuse("missing_structured_address")
    key = structured_key(address)
    row = registry.lookup(key, day) if key else None
    if row is None:
        raise Refuse("no_exact_gar_house")
    rooms, studio = record.get("rooms"), record.get("is_studio")
    if type(rooms) is not int or not 0 <= rooms <= 10 or type(studio) is not bool or studio != (rooms == 0):
        raise Refuse("invalid_rooms")
    price = number(record.get("price_rub"), 100_001, 1_000_000_000)
    area = number(record.get("area_m2"), 10, 500)
    return row, rooms, studio, price, area


def _observe(db, record, source, registry, now):
    if (not isinstance(record, dict) or record.get("city") != CITY
            or record.get("source") != source):
        raise Refuse("wrong_record_city_or_source")
    if record.get("observation_scope") not in (None, "live"):
        raise Refuse("historical_or_unsupported_observation_scope")
    if record.get("status") not in tuple(EVIDENCE):
        raise Refuse("unsupported_observation")
    kind = record["status"]
    if record.get("evidence") != EVIDENCE[kind]:
        raise Refuse("unsupported_observation_evidence")
    key = record.get("offer_id")
    url = offer_url(source, key, record.get("url"))
    house = db.execute("SELECT * FROM offers WHERE offer_id=?", (key,)).fetchone()
    stamp = observed(record.get("observed_at"), now)
    instant, day = stamp.isoformat(timespec="microseconds"), stamp.astimezone(ZONE).date()
    if not registry.current_on(day):
        raise Refuse("observation_outside_registry_window")
    price = None
    if kind in {"captured", "verified"}:
        row, rooms, studio, price, area = exact_apartment(record, registry, day)
        if house and (url, row.guid, rooms, studio, area) != (house["url"], house["house_guid"], house["rooms"], house["studio"], house["area"]):
            raise Refuse("offer_house_or_shape_changed")
    elif not house or url != house["url"]:
        raise Refuse("unseen_or_changed_offer")
    else:
        # Even an explicit closure may not contradict the original address.
        address = record.get("address")
        if address is not None:
            checked = structured_key(address)
            row = registry.lookup(checked, day) if checked else None
            if row is None or row.guid != house["house_guid"]:
                raise Refuse("offer_house_or_shape_changed")
        if record.get("price_rub") is not None:
            raise Refuse("price_without_active_confirmation")

    prior = db.execute("SELECT kind, price FROM observations WHERE offer_id=? AND stamped=?", (key, instant)).fetchone()
    if prior:
        if (prior["kind"], prior["price"]) != (kind, price):
            raise Refuse("conflicting_observation_at_same_time")
        return "duplicate_observation"
    if kind == "captured":
        if house:
            raise Refuse("capture_cannot_replace_independent_recheck")
        db.execute("INSERT INTO offers VALUES(?,?,?,?,?,?,?,?)",
                   (key, url, row.guid, address_label(row.key), rooms, studio, area, instant))
    elif not house:
        raise Refuse("recheck_requires_registered_offer")
    else:
        latest = db.execute("SELECT MAX(stamped) FROM observations WHERE offer_id=?", (key,)).fetchone()[0]
        if latest is None or instant <= latest:
            raise Refuse("out_of_order_recheck")
    db.execute("INSERT INTO observations VALUES(?,?,?,?,?)", (key, instant, kind, price, registry.sha256))
    return kind


def connect(path, *, read_only=False):
    db = sqlite3.connect(path.as_uri() + "?mode=ro" if read_only else path, uri=read_only, timeout=4)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def ingest(root, package_path, package_sha, policy_path, policy_sha, index_path, index_sha, now=None):
    now = datetime.now(timezone.utc) if now is None else now
    if now.tzinfo is None:
        raise ValueError("naive_clock")
    today = now.astimezone(ZONE).date()
    policy = approved_policy(policy_path, policy_sha)
    registry = load_index(index_path, index_sha, today)
    rows = read_package(package_path, package_sha, policy)
    db_path = guard_store(root, must_exist=False)
    if not db_path.exists():
        try:
            fd = os.open(db_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
    db_path = guard_store(root)
    from contextlib import closing
    with closing(connect(db_path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        for ddl in DDL:
            db.execute(ddl)
        init = db.execute("SELECT sha, source FROM policy WHERE id=1").fetchone()
        if init is None:
            db.execute("INSERT INTO policy VALUES(1,?,?)", (policy_sha, policy["source"]))
        elif tuple(init) != (policy_sha, policy["source"]):
            raise ValueError("state_is_bound_to_a_different_approved_policy")
        prior = db.execute("SELECT result FROM receipts WHERE sha=?", (package_sha,)).fetchone()
        if prior:
            return {**json.loads(prior["result"]), "status": "already_ingested"}
        counts = Counter()
        for row in rows:
            try:
                counts[_observe(db, row, policy["source"], registry, now)] += 1
            except Refuse as exc:
                counts[str(exc)] += 1
        result = {"city": CITY, "status": "ingested", "registry_snapshot": registry.snapshot.isoformat(),
                  "source": policy["source"], "input_records": len(rows), "counts": dict(counts)}
        db.execute("INSERT INTO receipts VALUES(?,?)", (package_sha, json.dumps(result, sort_keys=True)))
        return result


def row_to_event(offer_id, source, note):
    return {"city": CITY, "source": source, "offer_id": offer_id, "checked_at": note["stamped"],
            "is_closed": {"verified": False, "withdrawn": True}.get(note["kind"]), "price": note["price"]}


def status(root):
    from contextlib import closing
    with closing(connect(guard_store(root), read_only=True)) as db:
        counts = {row[0]: row[1] for row in db.execute("SELECT kind, COUNT(*) FROM observations GROUP BY kind")}
        return {"city": CITY, "status": "ready", "network": False, "map_pins": False, "valuation": False,
                "offers": db.execute("SELECT COUNT(*) FROM offers").fetchone()[0],
                "receipts": db.execute("SELECT COUNT(*) FROM receipts").fetchone()[0],
                "last_observed_at": db.execute("SELECT MAX(stamped) FROM observations").fetchone()[0],
                "observation_counts": counts}
