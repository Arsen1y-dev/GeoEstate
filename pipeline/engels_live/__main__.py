"""GeoEstate Engels intake CLI. Only reviewed local snapshots; never a network request."""

import argparse
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

from .cycle import handoff
from .exports import CHECK_LIMIT, due, export
from .intake import PACKAGE_LIMIT, ROW_LIMIT, SOURCE, ingest, status
from .registry import MAX_SNAPSHOT_AGE
from .release_check import release_check
from .yandex_pilot import plan as yandex_plan, prepare as yandex_prepare


def add_path(parser, name):
    parser.add_argument("--" + name, type=Path, required=True)


def add_pinned(parser, name):
    add_path(parser, name)
    parser.add_argument("--" + name + "-sha256", required=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    choices = parser.add_subparsers(dest="action", required=True)
    choices.add_parser("plan", help="Describe immutable safety limits; no state/database writes")
    choices.add_parser("yandex-plan", help="Show the one-city Yandex pilot; no network or writes")
    pilot = choices.add_parser("yandex-prepare", help="Validate pinned, independently supplied Yandex public views")
    release = choices.add_parser("release-check", help="Read only: verify paired private capture and recheck stages")
    for name in ("capture-cycle", "recheck-cycle"):
        add_pinned(release, name)
    for name in ("capture-package", "recheck-package"):
        add_path(release, name)
    incoming = choices.add_parser("ingest", help="Validate and commit one approved source package")
    show = choices.add_parser("status", help="Read aggregates from the existing private database")
    queue = choices.add_parser("due", help="Write an isolated, bounded recheck work list without fetching")
    projection = choices.add_parser("export", help="Write a new private staging directory; no deployment")
    cycle = choices.add_parser("handoff", help="Consume one approved local package and verify a private staged cycle")
    for item in (incoming, show, queue, projection, cycle, pilot):
        add_path(item, "state")
    for name in ("package", "policy", "index"):
        add_pinned(incoming, name)
        add_pinned(cycle, name)
    add_pinned(projection, "index")
    for name in ("snapshot", "policy", "index"):
        add_pinned(pilot, name)
    for output in (queue, projection, cycle, pilot):
        add_path(output, "out")
    queue.add_argument("--limit", type=int, default=25)
    args = parser.parse_args()
    if args.action == "yandex-plan":
        print(json.dumps(yandex_plan(), sort_keys=True))
        return 0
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
        elif args.action == "handoff":
            result = handoff(args.state, args.package, args.package_sha256, args.policy, args.policy_sha256,
                             args.index, args.index_sha256, args.out)
        elif args.action == "yandex-prepare":
            result = yandex_prepare(args.snapshot, args.snapshot_sha256, args.state, args.policy, args.policy_sha256,
                                    args.index, args.index_sha256, args.out)
        elif args.action == "release-check":
            result = release_check(args.capture_cycle, args.capture_cycle_sha256, args.capture_package,
                                   args.recheck_cycle, args.recheck_cycle_sha256, args.recheck_package)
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
    return 3 if result.get("status") in {"source_blocked_no_package", "no_confirmed_same_offer"} else 0


if __name__ == "__main__":
    raise SystemExit(main())
