#!/usr/bin/env python3
"""Strict address-index release check against the pinned district polygons.

Coordinates are WGS84 lon/lat; an address/area/metro must lie strictly inside
exactly one district feature. Points on edges, in holes, in overlapping districts
or without valid data are excluded from suggestions, not deleted from raw data.
Stdlib only: identical check on developer, CI and VPS without new dependencies.
The optional filter operation writes rejected rows to a private, external directory.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import hashlib
import json
from math import floor, isfinite
import os
from pathlib import Path
import tempfile

CITIES = {"moscow": 132, "spb": 18, "saratov": 6}
KINDS = {"address", "area", "metro"}
BANDS = 500


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def point(value):
    return (isinstance(value, (list, tuple)) and len(value) == 2
            and all(type(v) in (float, int) and isfinite(v) for v in value)
            and -180 <= value[0] <= 180 and -90 <= value[1] <= 90)


class Ring:
    def __init__(self, coords):
        if len(coords) < 4 or coords[0] != coords[-1] or not all(point(v) for v in coords):
            raise ValueError("invalid closed ring")
        self.bands = defaultdict(list)
        for (x1, y1), (x2, y2) in zip(coords, coords[1:]):
            lo, hi = sorted((floor(y1 * BANDS), floor(y2 * BANDS)))
            for key in range(lo, hi + 1):
                self.bands[key].append((x1, y1, x2, y2))

    def relation(self, x, y):
        """Return 1 inside, 0 outside, -1 boundary (strict exclusion)."""
        inside = False
        for x1, y1, x2, y2 in self.bands.get(floor(y * BANDS), ()):
            if (min(x1, x2) <= x <= max(x1, x2)
                    and min(y1, y2) <= y <= max(y1, y2)):
                dx, dy = x2 - x1, y2 - y1
                cross = (x - x1) * dy - (y - y1) * dx
                if abs(cross) <= 1e-12 * (abs(dx) + abs(dy)):
                    return -1
            if (y1 > y) != (y2 > y) and x < x1 + (y-y1)*(x2-x1)/(y2-y1):
                inside = not inside
        return int(inside)


class Districts:
    def __init__(self, raw, city, count):
        features = raw["features"]
        if raw["type"] != "FeatureCollection" or raw["city"] != city or len(features) != count:
            raise ValueError("unexpected district collection")
        self.polygons = []
        seen = set()
        for feature in features:
            district = feature["id"]
            if not isinstance(district, str) or district in seen:
                raise ValueError("missing/duplicate district ID")
            seen.add(district)
            shape = feature["geometry"]
            polygons = (shape["coordinates"] if shape["type"] == "MultiPolygon"
                        else [shape["coordinates"]] if shape["type"] == "Polygon" else [])
            if not polygons or any(not p for p in polygons):
                raise ValueError("invalid district geometry")
            for polygon in polygons:
                shell = polygon[0]
                bounds = (min(p[0] for p in shell), min(p[1] for p in shell),
                          max(p[0] for p in shell), max(p[1] for p in shell))
                self.polygons.append((district, bounds, [Ring(ring) for ring in polygon]))

    def reason(self, lon, lat):
        found = set()
        edge = False
        for district, (left, bottom, right, top), rings in self.polygons:
            if not (left <= lon <= right and bottom <= lat <= top):
                continue
            shell = rings[0].relation(lon, lat)
            if shell == -1:
                edge = True
                continue
            if not shell:
                continue
            holes = [r.relation(lon, lat) for r in rings[1:]]
            if -1 in holes:
                edge = True
            elif 1 not in holes:
                found.add(district)
        if edge:
            return "boundary"
        if len(found) > 1:
            return "overlap"
        if not found:
            return "outside"
        return None


def row_reason(index, row):
    if (not isinstance(row, list) or len(row) != 4 or not isinstance(row[0], str)
            or not row[0].strip() or not isinstance(row[3], str) or row[3] not in KINDS
            or not point((row[2], row[1]))):
        return "invalid"
    return index.reason(row[2], row[1])


def scan(boundaries: Path, locations: Path, presets: Path | None = None):
    if {p.stem for p in locations.glob("*.json")} != set(CITIES):
        raise ValueError("unexpected/missing location index (no unvalidated city permitted)")
    default = read(presets) if presets else None
    if default is not None and (not isinstance(default, dict) or set(default) != set(CITIES) | {"engels"}
                                or default["engels"] != []):
        raise ValueError("unexpected preset city (Engels has no validated geometry)")
    for city, count in CITIES.items():
        polygon = boundaries / (city + ".geojson")
        source = locations / (city + ".json")
        checker = Districts(read(polygon), city, count)
        rows = read(source)
        if not isinstance(rows, list) or not rows:
            raise ValueError("empty or invalid location index")
        accepted, rejected = [], []
        for row in rows:
            reason = row_reason(checker, row)
            if reason:
                rejected.append({"reason": reason, "row": row})
            else:
                accepted.append(row)
        if default is not None:
            rows = default[city]
            if not isinstance(rows, list) or not rows or any(row_reason(checker, [p["name"], p["lat"], p["lon"], "area"]) for p in rows):
                raise ValueError("invalid/out-of-district preset: " + city)
        yield city, source, polygon, accepted, rejected


def verify(boundaries: Path, locations: Path, presets: Path | None = None, identical_to: Path | None = None):
    records = {}
    for city, source, polygon, accepted, rejected in scan(boundaries, locations, presets):
        if rejected or not accepted:
            raise ValueError(f"{city}: {len(rejected)} invalid/outside/ambiguous points")
        if identical_to and digest(identical_to / source.name) != digest(source):
            raise ValueError(f"{city}: built index differs from validated source")
        records[city] = {"count": len(accepted), "index_sha256": digest(source),
                         "boundaries_sha256": digest(polygon)}
    return records


def write_json(path, value):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as f:
        name = f.name
        json.dump(value, f, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        f.write("\n")
    try:
        # Preserve readable web assets and private quarantine file permissions.
        os.chmod(name, 0o644 if path.exists() and path.stat().st_mode & 0o044 else 0o600)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def filter_indexes(boundaries, locations, quarantine):
    # Reject accidental publication of rejected data anywhere inside the checkout.
    checkout = Path(__file__).resolve().parents[2]
    if quarantine.resolve().is_relative_to(checkout):
        raise ValueError("quarantine must be outside the repository")
    quarantine.mkdir(mode=0o700, parents=True, exist_ok=False)
    rows = list(scan(boundaries, locations))
    # Write all recoverable rejects and source identities before touching any index.
    for city, source, polygon, accepted, rejected in rows:
        if not accepted:
            raise ValueError(f"{city}: no accepted points")
        write_json(quarantine / (city + ".json"), {
            "city": city, "source_sha256": digest(source), "boundaries_sha256": digest(polygon),
            "accepted": len(accepted), "rejected": rejected})
        print(city, len(accepted), len(rejected))
    for city, source, polygon, accepted, rejected in rows:
        write_json(source, accepted)
    return verify(boundaries, locations)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--boundaries", type=Path, required=True)
    parser.add_argument("--locations", type=Path, required=True)
    parser.add_argument("--presets", type=Path)
    parser.add_argument("--identical-to", type=Path)
    parser.add_argument("--filter-into", type=Path)
    args = parser.parse_args()
    if args.filter_into and (args.presets or args.identical_to):
        parser.error("check presets and package after filtering")
    result = (filter_indexes(args.boundaries, args.locations, args.filter_into) if args.filter_into
              else verify(args.boundaries, args.locations, args.presets, args.identical_to))
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
