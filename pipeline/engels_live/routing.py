"""Route locally saved Saratov conflicts to private address review, never live inventory."""
from contextlib import closing
from datetime import datetime, timezone
from functools import lru_cache
import json
import math
from pathlib import Path
import sqlite3

from parser.city_scope import confirmed_address_city, conflicts_with_saratov
from pipeline.engels_archive.verify import url_identity
from .registry import address_key, load_index, private_output_parent


@lru_cache(maxsize=1)
def _registry(path, digest, day):
    return load_index(path, digest, day)


def _records(raw):
    for folder in (raw / "saratov", *sorted((raw / "batches").glob("*/saratov"))):
        for name in ("details.jsonl", "details_out_of_region.jsonl"):
            path = folder / name
            if path.is_file() and not path.is_symlink():
                yield path


def route(root: Path, raw: Path, now: datetime):
    db = root / "routing.sqlite3"
    private_output_parent(db)
    if not db.exists():
        db.touch(mode=0o600, exist_ok=False)
    if db.is_symlink() or db.stat().st_mode & 0o077:
        raise PermissionError("private routing database required")
    digest = (root / "routing.sha256").read_text().strip()
    day = now.astimezone(timezone.utc).date()
    try:
        index = _registry(root / "approved-index.json", digest, day)
    except ValueError as exc:
        if str(exc) != "stale_or_future_index":
            raise
        index = None
    archived = {(r["source"], str(r["offer_id"])) for r in
                map(json.loads, (raw / "engels/exclusions.jsonl").read_text().splitlines())}
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, version TEXT);
        CREATE TABLE IF NOT EXISTS captures(
          source TEXT, offer_id TEXT, observed TEXT, address TEXT, price REAL,
          house TEXT, archived INTEGER, PRIMARY KEY(source,offer_id,observed,address,price)
        ) WITHOUT ROWID;
        CREATE VIEW IF NOT EXISTS review AS SELECT source,offer_id,
          min(observed) first_seen,max(observed) last_seen,count(*) observations,
          CASE WHEN count(DISTINCT house)=1 AND min(house)<>'' THEN max(house) END gar_guid,
          max(archived) archived FROM captures GROUP BY source,offer_id;
        """)
        before = conn.execute("SELECT count(*) FROM captures").fetchone()[0]
        changed = 0
        for path in _records(raw):
            s = path.stat()
            version = f"{s.st_ino}:{s.st_ctime_ns}:{s.st_size}:{digest}:{index is not None}"
            name = str(path.relative_to(raw))
            if conn.execute("SELECT version FROM files WHERE path=?", (name,)).fetchone() == (version,):
                continue
            changed += 1
            with path.open(encoding="utf-8") as entries:
                for line in entries:
                    if not line.strip():
                        continue
                    r = json.loads(line)
                    address = r.get("address") or ""
                    identity = url_identity(r)
                    if not identity or not conflicts_with_saratov(address, r.get("url")):
                        continue
                    try:
                        dt = datetime.fromisoformat(r["parsed_at"])
                        price = float(r.get("price") or 0)
                    except (KeyError, ValueError, TypeError):
                        continue
                    if not dt.tzinfo or dt > now or not math.isfinite(price):
                        continue
                    house = None
                    if index and confirmed_address_city(address) == "engels":
                        key = address_key(address, "Энгельс")
                        house = index.lookup(key, day) if key else None
                        if house and not house.valid_from <= dt.date() < house.valid_until:
                            house = None
                    conn.execute("""INSERT INTO captures VALUES(?,?,?,?,?,?,?)
                      ON CONFLICT DO UPDATE SET house=excluded.house,archived=excluded.archived""",
                      (*identity, dt.astimezone(timezone.utc).isoformat(), address, price,
                       house.guid if house else "", identity in archived))
            conn.execute("INSERT OR REPLACE INTO files VALUES(?,?)", (name,version))
        total, matched, extra = conn.execute(
            "SELECT count(*),count(gar_guid),count(*) FILTER(WHERE archived=0) FROM review").fetchone()
        return dict(routed=total, routed_gar=matched, outside_archive=extra, files_read=changed,
                    added_events=conn.execute("SELECT count(*) FROM captures").fetchone()[0]-before,
                    registry_current=index is not None)
