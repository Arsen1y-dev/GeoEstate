"""Strict, offline replay of one independently authorized Yandex city pilot.

No browser, credentials or network transport. Reuse the production parser's
Yandex paths/block conditions, not its inference or production queues.
"""
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib

from parser.yandex_queue_discovery import BLOCKED_STATUSES, BLOCK_TEXT, _offer_id

from .exports import _atomic_json, due_candidates
from .intake import (CITY, EVIDENCE, HOST, OFFER_ID, PACKAGE_LIMIT, SOURCE, ZONE, Refuse,
                     approved_policy, connect, exact_apartment, guard_store, observed, offer_url, parse_json)
from .registry import load_index, private_output_parent, read_checked

CATALOG = f"https://{HOST}/engels/kupit/kvartira/vtorichniy-rynok/"
CAP = 6  # at most one catalog + six initial views + six due rechecks
OUT_NAME = "engels-yandex-package.json"
MAX_CATALOG_PATHS = 200
CLOSURE_TEXT = {"объявление снято с публикации", "объявление снято", "объявление удалено",
                "объявление больше не актуально"}
FIELDS = {"address", "listing_type", "deal", "market", "rights", "currency",
          "price_rub", "area_m2", "rooms", "is_studio"}


def plan():
    return {"city": CITY, "source": SOURCE, "catalog_candidate": CATALOG, "network": False,
            "catalog_pages": 1, "max_initial_cards": CAP, "max_due_rechecks": CAP,
            "scheduler": False, "source_authority": "not_inferred"}


def _url(key):
    return f"https://{HOST}/offer/{key}/"


def _status(reply):
    if (not isinstance(reply, dict) or not isinstance(reply.get("url"), str)
            or len(reply["url"]) > 1024 or type(reply.get("http_status")) is not int
            or not 100 <= reply["http_status"] <= 599):
        raise ValueError("invalid_public_view")
    preview = reply.get("preview", "")
    if not isinstance(preview, str) or len(preview) > 1600:
        raise ValueError("invalid_public_view")
    # No text is returned, logged or copied into the projected package.
    if (reply["http_status"] in BLOCKED_STATUSES or "/blocked" in reply["url"].casefold()
            or any(word in f"{reply['url']}\n{preview}".casefold() for word in BLOCK_TEXT)):
        return "blocked"
    return reply["http_status"]


def _record(key, reply, stamp, phase, http, index, why):
    target = _url(key)
    try:
        offer_url(SOURCE, key, reply["url"])
    except Refuse:
        why["unconfirmed_response_identity"] += 1
        return None
    record = {"source": SOURCE, "city": CITY, "offer_id": key, "url": target,
              "observed_at": stamp.isoformat(), "observation_scope": "live"}
    notice = reply.get("offer_status_text")
    if (isinstance(notice, str) and notice.strip().casefold().rstrip(".") in CLOSURE_TEXT):
        if http not in {200, 404, 410} or reply.get("card") is not None:
            why["conflicting_offer_evidence"] += 1
            return None
        if phase != "recheck":
            why["already_withdrawn"] += 1
            return None
        kind = "withdrawn"
    elif http == 200 and (card := reply.get("card")) is not None:
        if (not isinstance(card, dict) or card.get("offer_id") != key
                or set(card) != FIELDS | {"offer_id"}):
            why["no_exact_structured_card"] += 1
            return None
        record.update({field: card[field] for field in FIELDS})
        try:
            exact_apartment(record, index, stamp.astimezone(ZONE).date())
        except Refuse as exc:
            why[str(exc)] += 1
            return None
        kind = "captured" if phase == "detail" else "verified"
    elif phase == "recheck" and http == 200 and not notice:
        kind = "unknown"
    else:
        why["no_confirmed_card"] += 1
        return None
    why[kind] += 1
    return {**record, "status": kind, "evidence": EVIDENCE[kind]}


def replay(snapshot, known, due, index, now):
    limits = {**plan(), "eligible": 0}
    if (not isinstance(snapshot, dict) or set(snapshot) != {"schema", "city", "source", "views"}
            or type(snapshot["schema"]) is not int or snapshot["schema"] != 1
            or snapshot["city"] != CITY or snapshot["source"] != SOURCE
            or not isinstance(snapshot["views"], list) or not 1 <= len(snapshot["views"]) <= 1 + 2 * CAP):
        raise ValueError("unsupported_pilot_snapshot")
    first, *later = snapshot["views"]
    if not isinstance(first, dict) or first.get("phase") != "catalog" or first.get("requested_url") != CATALOG:
        raise ValueError("expected_one_engels_catalog")
    first_http = _status(first)
    if first_http == "blocked":
        return {**limits, "status": "source_blocked_no_package"}, []
    if first_http != 200 or first["url"] != CATALOG:
        return {**limits, "status": "unconfirmed_catalog_no_package"}, []
    paths = first.get("paths")
    if not isinstance(paths, list) or len(paths) > MAX_CATALOG_PATHS:
        raise ValueError("invalid_catalog_paths")

    candidates = list(dict.fromkeys(
        key for path in paths if isinstance(path, str) and len(path) <= 42
        and (key := _offer_id(path)) and OFFER_ID.fullmatch(key) and key not in known
    ))[:CAP]
    stamp = observed(first.get("observed_at"), now)
    if now - stamp > timedelta(hours=1):
        raise ValueError("stale_pilot_views")

    result, counts, scanned, queued = [], Counter(), set(), set(candidates)
    due = set(due)
    for view in later:
        if not isinstance(view, dict):
            raise ValueError("invalid_public_view")
        phase, key = view.get("phase"), view.get("offer_id")
        if (not isinstance(phase, str) or phase not in ("detail", "recheck")
                or not isinstance(key, str) or key not in (queued if phase == "detail" else due)
                or key in scanned or view.get("requested_url") != _url(key)):
            raise ValueError("unexpected_or_duplicate_offer_view")
        checked = observed(view.get("observed_at"), now)
        if checked < stamp:
            raise ValueError("out_of_order_pilot_views")
        stamp = checked
        scanned.add(key)
        http = _status(view)
        if http == "blocked":
            return {**limits, "status": "source_blocked_no_package"}, []
        rec = _record(key, view, stamp, phase, http, index, counts)
        if rec:
            result.append(rec)
    return {**limits, "status": "prepared" if result else "no_eligible_observations",
            "catalog_candidates": len(candidates), "visited_offers": len(scanned),
            "pending_catalog": len(queued - scanned), "eligible": len(result),
            "view_counts": dict(counts)}, result


def prepare(source_path, source_sha, state, policy_path, policy_sha, index_path, index_sha, output, now=None):
    now = datetime.now(timezone.utc) if now is None else now
    if now.tzinfo is None:
        raise ValueError("naive_clock")
    private_output_parent(output)
    if output.name != OUT_NAME or output.exists():
        raise ValueError("requires_new_private_yandex_pilot_package")
    policy = approved_policy(policy_path, policy_sha)
    index = load_index(index_path, index_sha, now.astimezone(ZONE).date())
    snapshot = parse_json(read_checked(source_path, PACKAGE_LIMIT, source_sha))
    known, due = set(), set()
    db_path = guard_store(state, must_exist=False)
    if db_path.exists():
        with closing(connect(db_path, read_only=True)) as db, db:
            db.execute("BEGIN")
            stored_policy = db.execute("SELECT sha FROM policy WHERE id=1").fetchone()
            if not stored_policy or stored_policy[0] != policy_sha:
                raise ValueError("state_is_bound_to_a_different_approved_policy")
            known = {row[0] for row in db.execute("SELECT offer_id FROM offers")}
            due = {row["offer_id"] for row in due_candidates(db, CAP, now)}
    report, records = replay(snapshot, known, due, index, now)
    if not records:
        return report
    _atomic_json(output, {"schema": 1, "city": CITY, "source": SOURCE,
                         "feed_id": policy["feed_id"], "records": records})
    return {**report, "snapshot_sha256": source_sha,
            "package_sha256": hashlib.sha256(output.read_bytes()).hexdigest()}
