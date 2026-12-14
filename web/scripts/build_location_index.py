"""Export public location suggestions from the local listings and metro layers."""

from __future__ import annotations

import csv
import json
import re
from collections import defaultdict
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[2]
CITIES = ("moscow", "spb", "saratov", "engels")
HOUSE = re.compile(
    r"^(?:(?:д(?:ом)?|вл|владение)\.?\s*)?\d+[\dА-Яа-я/\s-]*$", re.IGNORECASE
)
ENGELS = re.compile(r"^(?:(?:город|г\.?)\s*)?Энгельс$", re.IGNORECASE)
DISTRICT = re.compile(r"\b(?:район|микрорайон|мкр\.?)\b", re.IGNORECASE)


def point(lat, lon):
    try:
        lat, lon = float(lat), float(lon)
    except (ValueError, TypeError):
        return None
    return (lat, lon) if 45 <= lat <= 62 and 26 <= lon <= 53 else None


def build(city):
    groups = defaultdict(list)
    source = ROOT / f"data/processed/{city}/enriched_listings.csv"
    with source.open() as file:
        for row in csv.DictReader(file):
            coords = point(row["latitude"], row["longitude"])
            address = row["address"].strip()
            parts = [part.strip() for part in address.split(",") if part.strip()]
            if not coords or not parts:
                continue
            # This index never borrows rows from the former Saratov source.
            engels = any(ENGELS.fullmatch(part) for part in parts)
            if city == "engels" and not engels:
                continue
            if (
                len(parts) >= 3
                and HOUSE.fullmatch(parts[-1])
                and not re.search(
                    r"\b(?:кв\.|квартира\s+\d+|комната\s+\d+)", address, re.IGNORECASE
                )
            ):
                groups[("address", ", ".join(parts))].append(coords)
            first = parts[0]
            if (
                len(parts) >= 3
                and re.fullmatch(r"[а-яёА-ЯЁ\s-]{3,48}", first)
                and not re.search(
                    r"область|улица|район|переулок|проспект", first, re.IGNORECASE
                )
            ):
                groups[("area", first)].append(coords)
            for part in parts[:-1]:
                if DISTRICT.search(part) and len(part.split()) > 1:
                    label = part if part == first else f"{first}, {part}"
                    groups[("area", label)].append(coords)
    stations = ROOT / f"data/geo_osm/{city}_metro.csv"
    if stations.exists():
        with stations.open() as file:
            for row in csv.DictReader(file):
                coords = point(row["lat"], row["lon"])
                if coords and row["name"].strip():
                    groups[("metro", row["name"].strip())].append(coords)
    output = []
    for (kind, label), coords in sorted(groups.items()):
        if kind == "area" and len(coords) < 8:
            continue
        lat, lon = (round(median(axis), 6) for axis in zip(*coords, strict=True))
        output.append([label, lat, lon, kind])
    return output


def main():
    directory = ROOT / "web/public/locations"
    directory.mkdir(exist_ok=True, parents=True)
    for city in CITIES:
        if city == "engels" and not (ROOT / "data/processed/engels/enriched_listings.csv").is_file():
            print("engels: no dedicated catalogue; not publishing a generated index")
            continue
        data = build(city)
        (directory / f"{city}.json").write_text(
            json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        )
        counts = {
            kind: sum(row[3] == kind for row in data)
            for kind in ("address", "area", "metro")
        }
        print(city, counts)


if __name__ == "__main__":
    main()
