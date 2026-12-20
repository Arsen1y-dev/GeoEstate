"""Rebuild Saratov-only catalog, anomaly shortlist and H3 summaries in a separate tree."""

import argparse
import csv
import json
from pathlib import Path
from urllib.parse import urlsplit

import pandas as pd

from parser.city_scope import confirmed_address_city
from pipeline.feature_engineering.spatial_metrics import SpatialMetricsEngine

from .verify import url_identity

CATALOG = Path("data/processed/saratov/enriched_listings.csv")
RADAR = Path("ml_service/models/undervalued_anomalies_saratov.csv")


def eligible(row, exclusions):
    key = row["source"], row["offer_id"]
    return (
        row["city"] == "saratov"
        and key not in exclusions
        and url_identity(row) == key
        and confirmed_address_city(row["address"]) == "saratov"
        and (
            row["source"] != "avito"
            or urlsplit(row["url"]).path.startswith("/saratov/")
        )
    )


def build(root, exclusions, output):
    with exclusions.open(encoding="utf-8") as f:
        banned = {(r["source"], str(r["offer_id"])) for r in map(json.loads, f)}
    if not banned or output.exists():
        raise ValueError("Require exclusions and a new output directory")
    catalog = set()
    counts = {}
    for relative in (CATALOG, RADAR):
        target = output / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        kept = total = 0
        with (
            (root / relative).open(encoding="utf-8", newline="") as src,
            target.open("x", encoding="utf-8", newline="") as dst,
        ):
            rows = csv.DictReader(src)
            writer = csv.DictWriter(dst, fieldnames=rows.fieldnames)
            writer.writeheader()
            for row in rows:
                total += 1
                key = row["source"], row["offer_id"]
                if not eligible(row, banned) or (
                    relative == RADAR and key not in catalog
                ):
                    continue
                writer.writerow(row)
                catalog.add(key)
                kept += 1
        counts[relative.name] = {"total": total, "retained": kept}
    if not catalog:
        raise ValueError("Empty catalog")
    frame = pd.read_csv(output / CATALOG, dtype={"offer_id": str})
    engine = SpatialMetricsEngine({})
    for res in (7, 8, 9):
        stats = engine.aggregate_h3_statistics(frame, resolution=res)
        if int(stats["ID_count"].sum()) != len(frame):
            raise ValueError("Incomplete H3 coverage")
        stats.to_csv(
            output / CATALOG.parent / f"h3_res{res}_analytics.csv", index=False
        )
        counts[f"h3_res{res}"] = len(stats)
    return counts


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "exclusions", "output"):
        cli.add_argument("--" + name, type=Path, required=True)
    print(json.dumps(build(**vars(cli.parse_args()))))
