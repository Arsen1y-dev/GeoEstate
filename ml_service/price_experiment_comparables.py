"""Check whether training-only prices of comparable listings improve spatial OOF."""

from __future__ import annotations

import argparse
import hashlib
import json

import numpy as np
import pandas as pd
from scipy.spatial import cKDTree

from ml_service.price_experiment import CITIES, ROOT, feature_sets, groups6, load
from ml_service.price_experiment_recheck import (
    SEED,
    all_row_folds,
    cluster_bootstrap,
    fit_predict,
    metric,
)

RECHECK = ROOT / "thesis/experiments/results/recheck"
OUTPUT = ROOT / "thesis/experiments/results/comparables"
FEATURES = ["comparable_ppm2_median", "comparable_radius_km"]


def comparable_features(reference: pd.DataFrame, query: pd.DataFrame) -> pd.DataFrame:
    """Compare within listing type, taking location and floor area into account."""
    longitude_scale = 111.32 * np.cos(np.deg2rad(reference.latitude.median()))

    def coordinates(frame: pd.DataFrame) -> np.ndarray:
        return np.column_stack(
            (
                frame.latitude.to_numpy() * 111.32,
                frame.longitude.to_numpy() * longitude_scale,
                np.log(frame.area_total.to_numpy()) * 4.0,
            )
        )

    reference_coords = coordinates(reference)
    query_coords = coordinates(query)
    usable_reference = np.isfinite(reference_coords).all(axis=1)
    usable_query = np.isfinite(query_coords).all(axis=1)
    reference_ppm2 = reference["_ppm_target"].to_numpy()
    values = np.full((len(query), len(FEATURES)), np.nan)

    for newbuilding in (0, 1):
        pool = usable_reference & reference.is_newbuilding.eq(newbuilding).to_numpy()
        if pool.sum() < 24:
            pool = usable_reference
        selected = usable_query & query.is_newbuilding.eq(newbuilding).to_numpy()
        if not pool.any() or not selected.any():
            continue
        tree = cKDTree(reference_coords[pool])
        _, neighbors = tree.query(
            query_coords[selected], k=list(range(1, min(24, pool.sum()) + 1))
        )
        values[selected, 0] = np.median(reference_ppm2[pool][neighbors], axis=1)
        nearest_geo = reference_coords[pool][neighbors[:, -1], :2]
        values[selected, 1] = np.linalg.norm(
            nearest_geo - query_coords[selected, :2], axis=1
        )

    return pd.DataFrame(values, index=query.index, columns=FEATURES)


def crossfit_comparables(data: pd.DataFrame, groups: pd.Series) -> pd.DataFrame:
    """Exclude the entire spatial group when making a training row's features."""
    ordered = sorted(
        groups.unique(),
        key=lambda group: hashlib.sha256(
            f"{SEED}:comparable:{group}".encode()
        ).hexdigest(),
    )
    inner_parts = np.array_split(np.asarray(ordered), 4)
    crossfit = []
    for blocks in inner_parts:
        query = groups.isin(blocks)
        crossfit.append(comparable_features(data.loc[~query], data.loc[query]))
    return pd.concat(crossfit, verify_integrity=True).loc[data.index]


def run_city(city: str) -> dict:
    data = load(city)
    groups = groups6(data)
    saved = pd.read_csv(RECHECK / f"{city}_recheck_oof.csv.gz").set_index("row_id")
    prior = saved.loc[data.row_id]
    assert len(prior) == len(saved) == len(data)
    assert np.allclose(prior.y_true, data.price, rtol=0, atol=0.01)
    added = np.full(len(data), np.nan)
    feature_sets_by_name, categorical = feature_sets(data)
    columns = feature_sets_by_name["full_context"] + FEATURES

    for fold, (train_idx, val_idx) in enumerate(all_row_folds(groups)):
        assert (prior.fold.iloc[val_idx] == fold).all()
        train, validation = data.iloc[train_idx], data.iloc[val_idx]
        train_with_analogs = train.join(
            crossfit_comparables(train, groups.iloc[train_idx])
        )
        validation_with_analogs = validation.join(
            comparable_features(train, validation)
        )
        added[val_idx], _, duration = fit_predict(
            train_with_analogs, validation_with_analogs, columns, categorical, "ppm2"
        )
        print(f"{city} fold {fold + 1}: {duration:.1f} s", flush=True)

    assert np.isfinite(added).all()
    reference = prior.pred_ppm2_full_context.to_numpy()
    actual = data.price.to_numpy()
    comparison = {
        "city": city,
        "baseline": metric(actual, reference),
        "comparables": metric(actual, added),
        "paired": cluster_bootstrap(actual, added, reference, groups.to_numpy()),
    }
    prior.assign(pred_context_comparables=added).to_csv(
        OUTPUT / f"{city}_predictions.csv.gz", compression="gzip"
    )
    (OUTPUT / f"{city}_summary.json").write_text(json.dumps(comparison, indent=2))
    print(json.dumps(comparison), flush=True)
    return comparison


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cities", choices=CITIES, nargs="+", default=CITIES)
    args = parser.parse_args()
    OUTPUT.mkdir(exist_ok=True)
    for city in args.cities:
        run_city(city)


if __name__ == "__main__":
    main()
