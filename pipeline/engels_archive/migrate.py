"""Build a new private historical snapshot from two raw roots. Never write into a live tree."""

import argparse
import csv
import json
import math
import os
from collections import Counter, defaultdict
from datetime import date
from itertools import combinations
from pathlib import Path

from parser.city_scope import confirmed_address_city, conflicts_with_saratov

from .merge import FIELDS, dt, selected
from .stage_history import stage
from .verify import load_types, parse_address, registry_index, url_identity


def identity(row):
    return row["source"], str(row["offer_id"])


def lines(root, kind):
    for pattern in ("saratov", "batches/*/saratov", "engels"):
        for file in sorted(root.glob(f"{pattern}/{kind}.jsonl")):
            with file.open(encoding="utf-8") as rows:
                for line in rows:
                    if line.strip():
                        yield file.parent.name, json.loads(line)


def dump(path, rows):
    with path.open("x", encoding="utf-8") as stream:
        for row in rows:
            print(
                json.dumps(row, ensure_ascii=False, allow_nan=False, sort_keys=True),
                file=stream,
            )


def verified(rows, hits, ambiguous):
    keys = set()
    for row in rows:
        if url_identity(row) != identity(row):
            return None, "identity_conflict"
        address = row.get("address") or ""
        if confirmed_address_city(address) != "engels":
            return None, "locality_not_explicit"
        if row["source"] == "avito" and "/engels/" not in row["url"].split("?")[0]:
            return None, "url_conflict"
        keys.add(parse_address(address))
    if len(keys) != 1 or not all(keys):
        return None, "address_unparsed_or_conflicting"
    matches = hits.get(keys.pop(), ())
    if len(matches) != 1:
        return None, "no_unique_gar_house"
    house, since = next(iter(matches))
    if house in ambiguous or any(
        not dt(r.get("parsed_at")) or dt(r["parsed_at"]).date() < since for r in rows
    ):
        return None, "registry_version_conflict"
    return house, None


def spread(points):
    def metres(a, b):
        lat1, lon1 = map(math.radians, a)
        lat2, lon2 = map(math.radians, b)
        h = (
            math.sin((lat1 - lat2) / 2) ** 2
            + math.cos(lat1) * math.cos(lat2) * math.sin((lon1 - lon2) / 2) ** 2
        )
        return 12742000 * math.asin(math.sqrt(min(1, h)))

    return max((metres(a, b) for a, b in combinations(points, 2)), default=0)


def migrate(local, server, gar, snapshot, output):
    raw = output / "data/raw/engels"
    processed = output / "data/processed/engels"
    if output.exists():
        raise FileExistsError("Build into a fresh path, never overwrite a release")
    roots = {"local": local, "server": server}
    cards = defaultdict(list)
    candidates = defaultdict(set)
    labels = {}
    points = defaultdict(set)
    for origin, root in roots.items():
        if not (root / "saratov/details.jsonl").is_file():
            raise ValueError(f"Missing {origin} details")
        for folder, row in lines(root, "details"):
            key = identity(row)
            address = row.get("address") or ""
            if folder == "engels" or conflicts_with_saratov(address, row.get("url")):
                candidates[origin].add(key)
            # Old Engels imports sometimes injected the city from a URL. Require originals.
            if folder != "engels":
                cards[key].append((origin, row))
            if (
                (addr := parse_address(address))
                and row.get("latitude")
                and row.get("longitude")
            ):
                labels[addr] = address
                points[addr].add((float(row["latitude"]), float(row["longitude"])))
    keys = set.union(*candidates.values())
    house_types = load_types(
        gar / "AS_ADDHOUSE_TYPES.xml", gar / "AS_HOUSE_TYPES.xml", snapshot
    )
    hits, ambiguous = registry_index(
        gar / "AS_ADDR_OBJ.xml",
        gar / "AS_ADM_HIERARCHY.xml",
        gar / "AS_HOUSES.xml",
        snapshot,
        set(points)
        | {
            parse_address(row["address"])
            for key in keys
            for _, row in cards[key]
            if parse_address(row.get("address") or "")
        },
        *house_types,
    )
    raw.mkdir(parents=True)
    processed.mkdir(parents=True)
    confirmed, reviews, approved = {}, [], []
    conflicts, quality = {}, Counter()
    for addr, coords in points.items():
        matches = hits.get(addr, ())
        if len(matches) == 1 and (distance := spread(coords)) > 100:
            house = next(iter(matches))[0]
            conflicts[house] = {
                "gar_house_id": house,
                "address": labels[addr],
                "spread_m": round(distance, 1),
                "coordinates": sorted(coords),
            }
    for key in sorted(keys):
        rows = [r for _, r in cards[key]]
        house, reason = verified(rows, hits, ambiguous)
        if reason:
            reviews.append(
                {
                    "source": key[0],
                    "offer_id": key[1],
                    "reason": reason,
                    "addresses": sorted({r.get("address") or "" for r in rows}),
                }
            )
            continue
        _, row = max(
            cards[key], key=lambda item: (dt(item[1]["parsed_at"]), item[0] == "server")
        )
        confirmed[key] = dict(
            row,
            city="engels",
            locality="Энгельс",
            locality_evidence="gar_settlement",
            gar_house_id=house,
            gar_snapshot=snapshot.isoformat(),
            observation_scope="historical_only",
            coordinate_evidence="",
            first_seen_at=min((r["parsed_at"] for r in rows), key=dt),
        )
        flat = {k: "" if v is None else str(v) for k, v in row.items()}
        selected_row, reason = selected(flat, row, flat)
        if reason:
            quality[reason] += 1
        else:
            approved.append(selected_row)
    # Collapse identical advertised flats in aggregates only. Retain every original ID and event.
    aliases = []
    unique = {}
    for item in sorted(approved, key=lambda x: dt(x["parsed_at"]), reverse=True):
        row = confirmed[identity(item)]
        fingerprint = tuple(
            row.get(k)
            for k in (
                "gar_house_id",
                "rooms",
                "area_total",
                "floor",
                "price",
                "description",
            )
        )
        if not row.get("description") or not row.get("floor"):
            fingerprint = identity(item)
        if fingerprint in unique:
            aliases.append(
                {
                    "source": item["source"],
                    "offer_id": item["offer_id"],
                    "canonical_source": unique[fingerprint]["source"],
                    "canonical_offer_id": unique[fingerprint]["offer_id"],
                }
            )
        else:
            unique[fingerprint] = item
    approved = list(unique.values())
    dump(raw / "duplicates.jsonl", aliases)
    if not approved:
        raise ValueError("Empty verified market")
    dump(
        raw / "exclusions.jsonl",
        ({"source": s, "offer_id": i} for s, i in sorted(keys)),
    )
    dump(raw / "review.jsonl", reviews)
    dump(raw / "coordinate_conflicts.jsonl", conflicts.values())
    dump(raw / "details.jsonl", confirmed.values())
    dump(
        raw / "address_index.jsonl",
        (
            {"gar_house_id": h, "address": a}
            for h, a in sorted(
                {(r["gar_house_id"], r["address"]) for r in confirmed.values()}
            )
        ),
    )
    with (processed / "enriched_listings.csv").open(
        "x", newline="", encoding="utf-8"
    ) as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(approved)
    history = {}
    for kind in ("actuality_state", "price_history", "actuality_reconcile"):
        events = {}
        for origin, root in roots.items():
            for _, row in lines(root, kind):
                key = identity(row)
                if key not in confirmed:
                    continue
                when = dt(row.get("checked_at") or row.get("last_checked_at"))
                if not when:
                    raise ValueError(f"Undated {kind} event")
                events[when, key] = dict(
                    row, city="engels", observation_scope="historical_only"
                )
        dump(raw / f"{kind}.jsonl", (events[k] for k in sorted(events)))
        history[kind] = len(events)
    # Keep original variants by origin, including older details, for forensic recovery.
    for origin, root in roots.items():
        staging = output / "private" / origin
        staging.mkdir(parents=True)
        for kind in ("details", "actuality_state", "price_history"):
            dump(
                staging / f"{kind}.jsonl",
                (
                    dict(row, city="engels")
                    for folder, row in lines(root, kind)
                    if identity(row) in confirmed
                    and (folder != "engels" or kind != "details")
                ),
            )
        stage(raw / "archive.db", staging, origin)
    stats = {
        "candidates": {k: len(v) for k, v in candidates.items()},
        "overlap": len(set.intersection(*candidates.values())),
        "unique": len(keys),
        "confirmed": len(confirmed),
        "houses": len({r["gar_house_id"] for r in confirmed.values()}),
        "reviews": dict(Counter(r["reason"] for r in reviews)),
        "conflicts": len(conflicts),
        "duplicates": len(aliases),
        "cleaned": len(approved),
        "excluded_from_analytics": dict(quality),
        "history": history,
        "snapshot": snapshot.isoformat(),
    }
    (raw / "migration.json").write_text(json.dumps(stats, indent=2, sort_keys=True))
    return stats


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("local", "server", "gar", "output"):
        cli.add_argument("--" + name, type=Path, required=True)
    cli.add_argument("--snapshot", type=date.fromisoformat, required=True)
    print(json.dumps(migrate(**vars(cli.parse_args())), indent=2))
