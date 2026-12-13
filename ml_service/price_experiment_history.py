"""Replay checks before each held-out listing. Run price_experiment_dashboard first."""

import json

import numpy as np
import pandas as pd

from ml_service.price_experiment_dashboard import CITIES, DATA, OUTPUT, ROOT
from ml_service.price_experiment_recheck import cluster_bootstrap, metric
from ml_service.price_history import COLUMNS, PriceIndex, read_offers
from parser.schema import parse_iso_datetime

RESULTS = DATA.parent / "price_history"


def replay(city, split, data, scheme, predictions):
    train = data.loc[split[f"{scheme}_role"].eq("train")]
    test = data.loc[split[f"{scheme}_role"].eq("test")]
    rows = predictions.loc[test.index].copy()
    if not rows.city.eq(city).all() or not np.allclose(rows.price, test.price, rtol=0, atol=0.01):
        raise ValueError(f"{city}: stale predictions")
    for key in ("exact_key", "property_geo", "property_address"):
        if set(split.loc[train.index, key].dropna()) & set(split.loc[test.index, key].dropna()):
            raise ValueError(f"{city}: overlap on {key}")
    if scheme == "temporal":
        train_times = pd.to_datetime(train.parsed_at, utc=True, format="mixed")
        check_times = pd.to_datetime(train.last_checked_at, utc=True, format="mixed")
        start = pd.to_datetime(test.parsed_at, utc=True, format="mixed").min()
        if max(train_times.max(), check_times.max()) >= start:
            raise ValueError(f"{city}: train snapshot includes future observations")
    if scheme == "spatial" and set(rows.h3_res6.dropna()) & set(split.loc[train.index, "h3_res6"].dropna()):
        raise ValueError(f"{city}: spatial blocks overlap")
    index = PriceIndex(city, train)
    for folder in ("raw", "processed"):
        for name in ("actuality_state", "price_history"):
            path = ROOT / "data" / folder / city / f"{name}.jsonl"
            if path.exists():
                with path.open() as stream:
                    for line in stream:
                        if line.strip():
                            index.observe_record(json.loads(line))
    for model in ("blend", "quick"):
        observations = []
        for row in test.itertuples():
            when = parse_iso_datetime(row.parsed_at)
            if not when:
                raise ValueError("Missing query time")
            floor = row.floor if model == "blend" else None
            observations.append(
                index.lookup(row.latitude, row.longitude, row.area_total, row.rooms, when, floor)
            )
        rows["n"] = [obs.count for obs in observations]
        rows[f"{model}_repriced"] = [obs.repriced for obs in observations]
        rows[f"{model}_updated_median"] = [obs.initial != obs.latest for obs in observations]
        for suffix, refresh in (("initial", False), ("updated", True)):
            rows[f"{model}_{suffix}"] = [
                obs.adjust(value, model == "quick", index.bounds["min_price"], refresh=refresh)
                for obs, value in zip(observations, rows[model], strict=True)
            ]
    return rows


def results(rows):
    scores = {
        "supported": int(rows.n.gt(0).sum()),
    }
    groups = (rows.city + ":" + rows.h3_res6.fillna("missing")).to_numpy()
    for model in ("blend", "quick"):
        scores[f"{model}_repriced"] = int(rows[f"{model}_repriced"].gt(0).sum())
        scores[f"{model}_updated_median"] = int(rows[f"{model}_updated_median"].sum())
        initial, updated = f"{model}_initial", f"{model}_updated"
        for col in (model, initial, updated):
            scores[col] = metric(rows.price, rows[col])
        for reference in (model, initial):
            scores[f"gain_over_{reference}"] = cluster_bootstrap(
                rows.price.to_numpy(),
                rows[updated].to_numpy(),
                rows[reference].to_numpy(),
                groups,
                reps=5000,
            )
    return scores


def main():
    RESULTS.mkdir(exist_ok=True)
    schemes = ("temporal", "spatial")
    predictions = {s: pd.read_csv(OUTPUT / f"{s}.csv.gz", index_col="row_id") for s in schemes}
    batches = {s: [] for s in schemes}
    for city in CITIES:
        old = read_offers(ROOT / "data/processed" / city / "enriched_listings.csv")
        old["row_id"] = city + ":" + old.offer_id + ":" + old.groupby("offer_id").cumcount().astype(str)
        new = pd.read_csv(
            DATA / f"{city}_new.csv.gz",
            dtype={"offer_id": str},
            usecols=lambda c: c in COLUMNS or c == "row_id",
            low_memory=False,
        )
        split = pd.read_csv(
            DATA / f"{city}_split.csv.gz", dtype={"offer_id": str}, index_col="row_id", low_memory=False
        )
        data = pd.concat([old, new]).set_index("row_id").loc[split.index]
        if not data.offer_id.equals(split.offer_id) or not data.index.is_unique:
            raise ValueError(f"{city}: input snapshot changed")
        for scheme in schemes:
            rows = replay(city, split, data, scheme, predictions[scheme])
            batches[scheme].append(rows)
            print(city, scheme, len(rows), int(rows.n.gt(0).sum()), flush=True)
    report = {}
    for scheme in schemes:
        rows = pd.concat(batches[scheme])
        if not rows.index.sort_values().equals(predictions[scheme].index.sort_values()):
            raise ValueError(f"{scheme}: incomplete replay")
        rows.to_csv(RESULTS / f"{scheme}.csv.gz")
        report[scheme] = {}
        subsets = [("all", rows), *rows.groupby("city")]
        if rows.n.gt(0).any():
            subsets.extend([("supported", rows[rows.n.gt(0)]), ("unsupported", rows[rows.n.eq(0)])])
        for label, group in subsets:
            scores = results(group)
            report[scheme][label] = scores
            print(
                scheme,
                label,
                {
                    k: round(v["MAPE_pct"], 4)
                    for k, v in scores.items()
                    if isinstance(v, dict) and "MAPE_pct" in v
                },
            )
    (RESULTS / "metrics.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
