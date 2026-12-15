"""GeoEstate Engels intake CLI. Only reviewed local snapshots; never a network request."""

import argparse
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

from .exports import CHECK_LIMIT, due, export
from .intake import PACKAGE_LIMIT, ROW_LIMIT, SOURCE, ingest, status
from .registry import MAX_SNAPSHOT_AGE


def add_path(parser, name):
    parser.add_argument("--" + name, type=Path, required=True)


def add_pinned(parser, name):
    add_path(parser, name)
    parser.add_argument("--" + name + "-sha256", required=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    choices = parser.add_subparsers(dest="action", required=True)
    choices.add_parser("plan", help="Describe immutable safety limits; no state/database writes")
    incoming = choices.add_parser("ingest", help="Validate and commit one approved source package")
    show = choices.add_parser("status", help="Read aggregates from the existing private database")
    queue = choices.add_parser("due", help="Write an isolated, bounded recheck work list without fetching")
    handoff = choices.add_parser("export", help="Write a new private staging directory; no deployment")
    for item in (incoming, show, queue, handoff):
        add_path(item, "state")
    for name in ("package", "policy", "index"):
        add_pinned(incoming, name)
    add_pinned(handoff, "index")
    add_path(queue, "out")
    add_path(handoff, "out")
    queue.add_argument("--limit", type=int, default=25)
    args = parser.parse_args()
    if args.action == "plan":
        print(json.dumps({"city": "engels", "network": False, "writes_live_site": False, "map_pins": False,
                          "valuation": False, "source_schema": SOURCE, "rows_per_package": ROW_LIMIT, "max_package_bytes": PACKAGE_LIMIT,
                          "max_registry_age_days": MAX_SNAPSHOT_AGE, "max_due": CHECK_LIMIT}))
        return 0
    os.umask(0o077)
    try:
        if args.action == "ingest":
            result = ingest(args.state, args.package, args.package_sha256, args.policy, args.policy_sha256,
                            args.index, args.index_sha256)
        elif args.action == "status":
            result = status(args.state)
        elif args.action == "due":
            result = due(args.state, args.out, args.limit)
        else:
            result = export(args.state, args.out, args.index, args.index_sha256)
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as exc:
        # Keep applicant-supplied raw data out of monitoring logs.
        safe = str(exc)
        print(json.dumps({"city": "engels", "status": "refused",
                          "reason": safe if re.fullmatch(r"[a-z_]{8,90}", safe) else type(exc).__name__}), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

