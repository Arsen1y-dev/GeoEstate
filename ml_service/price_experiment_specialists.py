"""Spatial validation of separate CatBoost models for new and existing housing."""

from __future__ import annotations

import argparse
import json

import numpy as np
import pandas as pd
from catboost import CatBoostRegressor

from ml_service.price_experiment import CITIES, ROOT, feature_sets, groups6, load, prep
from ml_service.price_experiment_recheck import (
    SEED,
    all_row_folds,
    cluster_bootstrap,
    metric,
)
from ml_service.trainer import _coerce_binary_series

RECHECK = ROOT / "thesis/experiments/results/recheck"
OUTPUT = ROOT / "thesis/experiments/results/specialists"


def predict_specialists(train, validation):
    feature_map, categories = feature_sets(train)
    columns = feature_map["full_context"]
    categories = [col for col in categories if col in columns]
    train_segments = _coerce_binary_series(train.is_newbuilding)
    validation_segments = _coerce_binary_series(validation.is_newbuilding)
    predictions = np.full(len(validation), np.nan)
    for segment in (0, 1):
        in_train = train_segments.eq(segment)
        in_validation = validation_segments.eq(segment)
        if not in_validation.any():
            continue
        if in_train.sum() < 500:
            in_train = train_segments.notna()
        tr = train.loc[in_train]
        va = validation.loc[in_validation]
        train_features, val_features = prep(tr, va, columns, categories)
        model = CatBoostRegressor(
            iterations=700,
            depth=7,
            learning_rate=0.05,
            loss_function="MAE",
            random_seed=SEED,
            thread_count=2,
            verbose=False,
            allow_writing_files=False,
        )
        model.fit(train_features, tr._ppm_target, cat_features=categories)
        predictions[in_validation.to_numpy()] = (
            model.predict(val_features) * va.area_total.to_numpy()
        )
    return predictions


def run_city(city: str) -> dict:
    data = load(city)
    groups = groups6(data)
    saved = pd.read_csv(RECHECK / f"{city}_recheck_oof.csv.gz").set_index("row_id")
    prior = saved.loc[data.row_id]
    assert len(prior) == len(saved) == len(data) and prior.index.is_unique
    assert np.allclose(prior.y_true, data.price, rtol=0, atol=0.01)
    specialists = np.full(len(data), np.nan)
    for fold, (train_idx, validation_idx) in enumerate(all_row_folds(groups)):
        assert (prior.fold.iloc[validation_idx] == fold).all()
        specialists[validation_idx] = predict_specialists(
            data.iloc[train_idx], data.iloc[validation_idx]
        )
        print(f"{city} fold {fold + 1} finished", flush=True)
    assert np.isfinite(specialists).all()
    baseline = prior.pred_ppm2_full_context.to_numpy()
    blend = (specialists + baseline) / 2
    actual = data.price.to_numpy()
    summary = {
        "city": city,
        "baseline": metric(actual, baseline),
        "specialists": metric(actual, specialists),
        "equal_blend": metric(actual, blend),
        "paired": cluster_bootstrap(actual, blend, baseline, groups.to_numpy()),
    }
    prior.assign(
        pred_context_specialists=specialists,
        pred_context_specialists_blend=blend,
    ).to_csv(OUTPUT / f"{city}_predictions.csv.gz", compression="gzip")
    (OUTPUT / f"{city}_summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary), flush=True)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cities", choices=CITIES, nargs="+", default=CITIES)
    args = parser.parse_args()
    OUTPUT.mkdir(exist_ok=True)
    for city in args.cities:
        run_city(city)


if __name__ == "__main__":
    main()
