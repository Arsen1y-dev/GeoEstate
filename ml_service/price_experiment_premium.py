"""Test a Moscow premium-price model with an inference-time price gate."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
from catboost import CatBoostRegressor

from ml_service.price_experiment import ROOT, feature_sets, groups6, load, prep
from ml_service.price_experiment_confirm import add_locality
from ml_service.price_experiment_recheck import (
    SEED,
    all_row_folds,
    cluster_bootstrap,
    metric,
)

RESULTS = ROOT / "thesis/experiments/results"


def main():
    data = add_locality(load("moscow"), "moscow")
    groups = groups6(data)
    stored = (
        pd.read_csv(RESULTS / "recheck/moscow_recheck_oof.csv.gz")
        .set_index("row_id")
        .loc[data.row_id]
    )
    assert len(stored) == len(data) and stored.index.is_unique
    assert np.allclose(stored.y_true, data.price, rtol=0, atol=0.01)
    baseline = stored.pred_ppm2_full_context.to_numpy()
    depth = (
        pd.read_csv(RESULTS / "locality_depth8/moscow_locality_depth8_oof.csv.gz")
        .set_index("row_id")
        .loc[data.row_id]
    )
    comparables = (
        pd.read_csv(RESULTS / "comparables/moscow_predictions.csv.gz")
        .set_index("row_id")
        .loc[data.row_id]
    )
    for prior in (depth, comparables):
        assert np.array_equal(prior.fold, stored.fold)
        assert np.allclose(prior.y_true, data.price, rtol=0, atol=0.01)
    baseline = (
        depth.pred_catboost_mae_ppm2_locality.to_numpy()
        + comparables.pred_context_comparables.to_numpy()
    ) / 2
    fields, categorical = feature_sets(data)
    locality = ["address_locality", "address_scope"]
    features = fields["full_context"] + locality
    categories = [name for name in categorical + locality if name in features]
    candidate = np.full(len(data), np.nan)
    output = RESULTS / "premium"
    output.mkdir(exist_ok=True)
    for fold, (train_idx, validation_idx) in enumerate(all_row_folds(groups)):
        assert (stored.fold.iloc[validation_idx] == fold).all()
        train, validation = data.iloc[train_idx], data.iloc[validation_idx]
        x_train, x_val = prep(train, validation, features, categories)
        weights = 1 + 2 * np.clip((train.price.to_numpy() - 25e6) / 35e6, 0, 1)
        model = CatBoostRegressor(
            iterations=720,
            depth=8,
            learning_rate=0.05,
            loss_function="MAE",
            random_seed=SEED,
            thread_count=3,
            verbose=False,
            allow_writing_files=False,
        )
        model.fit(
            x_train, train._ppm_target, cat_features=categories, sample_weight=weights
        )
        specialist = model.predict(x_val) * validation.area_total.to_numpy()
        reference = baseline[validation_idx]
        weight = 0.65 * np.clip((reference - 25e6) / 20e6, 0, 1)
        candidate[validation_idx] = reference + weight * (specialist - reference)
        print(f"fold {fold + 1} complete", flush=True)
    assert np.isfinite(candidate).all()
    actual = data.price.to_numpy()
    premium = (actual >= 40e6) & (actual < 80e6)
    result = {
        "all": {
            "baseline": metric(actual, baseline),
            "candidate": metric(actual, candidate),
        },
        "40_to_80_million": {
            "baseline": metric(actual[premium], baseline[premium]),
            "candidate": metric(actual[premium], candidate[premium]),
        },
        "paired": cluster_bootstrap(actual, candidate, baseline, groups.to_numpy()),
    }
    stored.assign(pred_premium=candidate, reference=baseline).to_csv(
        output / "moscow_oof.csv.gz", compression="gzip"
    )
    (output / "moscow_summary.json").write_text(json.dumps(result, indent=2))
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
