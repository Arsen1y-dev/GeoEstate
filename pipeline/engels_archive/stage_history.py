"""Private staging only. Input directories must be preselected Engels snapshots.
No active inventory, coordinates or GAR approvals are derived from this store.
"""

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path


def stage(db: Path, folder: Path, origin: str):
    if origin not in ("local", "server"):
        raise ValueError(origin)
    if not db.exists():
        db.touch(mode=0o600, exist_ok=False)
    if db.stat().st_mode & 0o077:
        raise PermissionError("Use a private database")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS archive_events(
            source TEXT, offer_id TEXT, kind TEXT, payload TEXT,
            from_local INTEGER, from_server INTEGER,
            PRIMARY KEY(source, offer_id, kind, payload)) WITHOUT ROWID""")
        for kind in ("details", "actuality_state", "price_history"):
            with (folder / (kind + ".jsonl")).open(encoding="utf-8") as rows:
                for line in rows:
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    source = str(row.get("source") or "").strip().lower()
                    oid = str(row.get("offer_id") or "").strip()
                    if not source or not oid or row.get("city") != "engels":
                        raise ValueError("Expected an identified Engels record")
                    row.update(source=source, offer_id=oid)
                    payload = json.dumps(
                        row, sort_keys=True, ensure_ascii=False, allow_nan=False
                    )
                    conn.execute(
                        """INSERT INTO archive_events VALUES(?,?,?,?,?,?)
                        ON CONFLICT(source,offer_id,kind,payload) DO UPDATE SET
                        from_local=max(from_local,excluded.from_local),
                        from_server=max(from_server,excluded.from_server)""",
                        (
                            source,
                            oid,
                            kind,
                            payload,
                            origin == "local",
                            origin == "server",
                        ),
                    )
        return dict(
            conn.execute("SELECT kind,count(*) FROM archive_events GROUP BY kind")
        )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("database", type=Path)
    cli.add_argument("folder", type=Path)
    cli.add_argument("origin", choices=("local", "server"))
    args = cli.parse_args()
    print(stage(args.database, args.folder, args.origin))
