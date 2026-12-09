"""Estimate and test training-only price calibration by class and predicted band."""

from __future__ import annotations

import json
from itertools import pairwise

import numpy as np
import pandas as pd
from catboost import CatBoostRegressor

from ml_service.price_experiment import ROOT, feature_sets, groups6, load, prep
from ml_service.price_experiment_confirm import add_locality
from ml_service.price_experiment_recheck import all_row_folds, cluster_bootstrap, metric

RESULTS = ROOT / "thesis/experiments/results"
CATEGORIES = ("Элитный", "Бизнес")
PRICE_BANDS = (35e6, 55e6, 85e6, 120e6)


def coefficient(actual, forecast):
    ratio = actual / forecast
    order = np.argsort(ratio)
    weights = 1 / ratio[order]
    median = ratio[order[np.searchsorted(weights.cumsum(), weights.sum() / 2)]]
    return 1 + np.clip(median - 1, -0.15, 0.15) * len(actual) / (len(actual) + 300)


def main():
    data = add_locality(load("moscow"), "moscow")
    groups = groups6(data)
    output = RESULTS / "premium"
    baseline_source = pd.read_csv(output / "moscow_oof.csv.gz").set_index("row_id")
    prior = baseline_source.loc[data.row_id]
    assert len(prior) == len(data) and prior.index.is_unique
    assert np.allclose(prior.y_true, data.price, rtol=0, atol=0.01)
    baseline = prior.reference.to_numpy()
    candidate = baseline.copy()
    fields, categorical = feature_sets(data)
    locality = ["address_locality", "address_scope"]
    features = fields["full_context"] + locality
    categories = [name for name in categorical + locality if name in features]
    adjustments = []
    for fold, (train_idx, validation_idx) in enumerate(all_row_folds(groups)):
        assert (prior.fold.iloc[validation_idx] == fold).all()
        train, validation = data.iloc[train_idx], data.iloc[validation_idx]
        x_train, _ = prep(train, validation, features, categories)
        model = CatBoostRegressor()
        artifact = (
            RESULTS
            / "locality_depth8"
            / f"moscow_catboost_mae_ppm2_locality_fold{fold}.cbm"
        )
        model.load_model(str(artifact))
        assert model.feature_names_ == features
        fit_forecast = (
            model.predict(x_train, thread_count=3) * train.area_total.to_numpy()
        )
        chosen = baseline[validation_idx]
        for kind in CATEGORIES:
            for low, high in pairwise(PRICE_BANDS):
                fit_rows = (
                    (train.housing_class.eq(kind).to_numpy())
                    & (fit_forecast >= low)
                    & (fit_forecast < high)
                )
                if fit_rows.sum() < 60:
                    continue
                scale = coefficient(
                    train.price.to_numpy()[fit_rows], fit_forecast[fit_rows]
                )
                rows = (
                    (validation.housing_class.eq(kind).to_numpy())
                    & (chosen >= low)
                    & (chosen < high)
                )
                candidate[validation_idx[rows]] = chosen[rows] * scale
                adjustments.append(
                    {
                        "fold": fold,
                        "class": kind,
                        "min_pred": low,
                        "max_pred": high,
                        "train_n": int(fit_rows.sum()),
                        "scale": scale,
                    }
                )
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
        "adjustments": adjustments,
    }
    prior.assign(pred_calibrated=candidate).to_csv(
        output / "moscow_calibrated_oof.csv.gz", compression="gzip"
    )
    (output / "moscow_calibrated_summary.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False)
    )
    print(json.dumps(result["all"]), flush=True)
    print(json.dumps(result["40_to_80_million"]), flush=True)


if __name__ == "__main__":
    main()
