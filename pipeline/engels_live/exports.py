"""Private, read-only handoff. No output is installed into the working GeoEstate."""

from contextlib import closing
import csv
import errno
import hashlib
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from stat import S_IMODE
from tempfile import NamedTemporaryFile

from .intake import CITY, HEAD, NO_PINS, ZONE, connect, guard_store, row_to_event
from .registry import address_key, load_index

CHECK_LIMIT = 50
OPEN_RECHECK = timedelta(hours=24)
UNKNOWN_RECHECK = timedelta(hours=6)
CLOSED_RECHECK = timedelta(days=7)


def _file(path):
    return os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600),
                     "w", encoding="utf-8", newline="")


def _line(stream, item):
    stream.write(json.dumps(item, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n")


def _finish(stream):
    stream.flush()
    os.fsync(stream.fileno())



def _private_target(output: Path, basename: str) -> Path:
    parent = output.parent
    if (not output.is_absolute() or output.name != basename or output.resolve() != output
            or any(p.name in {"raw", "processed", "monitoring"} for p in output.parents)
            or not parent.is_dir() or parent.stat().st_uid != os.getuid()
            or S_IMODE(parent.stat().st_mode) & 0o077):
        raise ValueError("target_requires_a_new_file_in_a_dedicated_private_location")
    return parent


def _sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    except OSError as exc:
        if exc.errno not in {errno.EINVAL, errno.ENOTSUP}:  # Some filesystem types do not sync directories.
            raise
    finally:
        os.close(fd)


def _atomic_json(path, payload):
    """Fsync complete bytes before revealing the name without overwriting it."""
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, prefix=".pending-", delete=False) as f:
        candidate = Path(f.name)
        try:
            _line(f, payload)
            _finish(f)
            f.close()
            os.link(candidate, path)  # atomic create; fails if target already exists
            _sync_dir(path.parent)
        finally:
            candidate.unlink()


def _fingerprint(path, root):
    with path.open("rb") as stream:
        return {"path": path.relative_to(root).as_posix(), "bytes": os.fstat(stream.fileno()).st_size,
                "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}


def due(root, output, limit, now=None):
    """Emit a bounded local work list to be used by a separately authorized feed."""
    _private_target(output, "engels-due.json")
    if not 1 <= limit <= CHECK_LIMIT:
        raise ValueError("invalid_due_limit")
    now = datetime.now(timezone.utc) if now is None else now
    ordered = []
    with closing(connect(guard_store(root), read_only=True)) as db:
        source = db.execute("SELECT source FROM policy WHERE id=1").fetchone()[0]
        rows = db.execute("""
            SELECT l.offer_id, l.url, o.kind, o.stamped FROM offers l JOIN observations o ON
            o.offer_id=l.offer_id AND o.stamped=(SELECT MAX(i.stamped) FROM observations i WHERE i.offer_id=l.offer_id)
            WHERE (o.kind='unknown' AND o.stamped<=?) OR (o.kind='withdrawn' AND o.stamped<=?)
            OR (o.kind IN ('captured','verified') AND o.stamped<=?) ORDER BY o.stamped, o.offer_id LIMIT ?""",
            (*( (now-value).astimezone(timezone.utc).isoformat(timespec="microseconds")
                for value in (UNKNOWN_RECHECK, CLOSED_RECHECK, OPEN_RECHECK)), limit))
        for row in rows:
            ordered.append({"city": CITY, "source": source, "offer_id": row["offer_id"], "url": row["url"],
                            "last_observed_at": row["stamped"], "last_observation": row["kind"]})
    _atomic_json(output, {"schema": 1, "city": CITY, "purpose": "private_read_only_recheck_request", "candidates": ordered})
    return {"city": CITY, "status": "private_worklist", "candidates": len(ordered), "network": False}


def export(root, output: Path, index_path, index_sha, now=None):
    """Stage exact GAR market rows and observations, but never a map/forecast."""
    now = datetime.now(timezone.utc) if now is None else now
    today = now.astimezone(ZONE).date()
    index = load_index(index_path, index_sha, today)
    _private_target(output, "engels-staging")
    db_path = guard_store(root)
    output.mkdir(mode=0o700, exist_ok=False)
    processed, raw = output / "processed" / CITY, output / "raw" / CITY
    processed.mkdir(mode=0o700, parents=True)
    raw.mkdir(mode=0o700, parents=True)
    kept = omitted = rechecks = changes = 0
    with (closing(connect(db_path, read_only=True)) as db,
          _file(processed / "enriched_listings.csv") as catalog,
          _file(raw / "actuality_state.jsonl") as state,
          _file(raw / "price_history.jsonl") as prices):
        db.execute("BEGIN")
        source = db.execute("SELECT source FROM policy WHERE id=1").fetchone()[0]
        writer = csv.DictWriter(catalog, fieldnames=HEAD)
        writer.writeheader()
        for row in db.execute("SELECT * FROM offers ORDER BY offer_id"):
            key = address_key(row["address"], "Энгельс")
            house = index.lookup(key, today) if key else None
            if house is None or house.guid != row["house_guid"]:
                omitted += 1
                continue
            notes = db.execute(
                "SELECT * FROM observations WHERE offer_id=? ORDER BY stamped", (row["offer_id"],))
            first = next(notes)
            if first["kind"] != "captured" or first["stamped"] != row["first_at"]:
                raise RuntimeError("invalid_offer_provenance")
            writer.writerow({
                "city": CITY, "source": source, "offer_id": row["offer_id"], "url": row["url"],
                "address": row["address"], "locality": "Энгельс", "locality_evidence": "gar_settlement",
                "observation_scope": "city_market", "price": first["price"], **NO_PINS,
                "area_total": row["area"], "rooms": row["rooms"], "is_studio": bool(row["studio"]), "is_share": False,
                "is_closed": False, "parsed_at": first["stamped"], "first_seen_at": first["stamped"], "last_checked_at": "",
            })
            kept += 1
            previous = first["price"]
            for note in notes:
                event = row_to_event(row["offer_id"], source, note)
                _line(state, event)
                rechecks += 1
                if note["kind"] == "verified":
                    if note["price"] != previous:
                        _line(prices, event)
                        changes += 1
                    previous = note["price"]
        for file in (catalog, state, prices):
            _finish(file)
    result = {"city": CITY, "source": source, "status": "staged_private", "catalog_offers": kept,
              "excluded_by_current_gar": omitted, "recheck_events": rechecks, "price_changes": changes,
              "registry_snapshot": index.snapshot.isoformat(), "map_pins": False, "valuation": False}
    members = [processed / "enriched_listings.csv", raw / "actuality_state.jsonl", raw / "price_history.jsonl"]
    for directory in (processed, raw, processed.parent, raw.parent, output):
        _sync_dir(directory)
    # Last operation; never expose an empty/truncated success marker.
    _atomic_json(output / "READY.json", {"schema": 1, **result, "members": [_fingerprint(p, output) for p in members]})
    _sync_dir(output.parent)
    return result

