"""Depth-8 CatBoost MAE challenger with address-derived locality on fixed spatial OOF folds."""

from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
from catboost import CatBoostRegressor

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ml_service.price_experiment import CITIES, feature_sets, groups6, load, prep
from ml_service.price_experiment_locality import parse_address_features
from ml_service.price_experiment_recheck import SEED, all_row_folds, cluster_bootstrap

OUTPUT = ROOT / "thesis/experiments/results/locality_depth8"
ITERATIONS = 1250
DEPTH = 8
LEARNING_RATE = 0.04
THREADS = 3


def metric(y, p):
    y = np.asarray(y, dtype=float)
    p = np.maximum(np.asarray(p, dtype=float), 1.0)
    ape = np.abs(p - y) / y * 100
    return {
        "n": len(y),
        "MAPE_pct": float(ape.mean()),
        "MAE": float(np.mean(np.abs(p - y))),
        "APE_p90_pct": float(np.percentile(ape, 90)),
        "signed_bias_pct": float(np.mean((p - y) / y) * 100),
    }


def run_city(city):
    data = load(city)
    locality = data.address.map(lambda value: parse_address_features(value, city))
    data["address_locality"] = locality.map(lambda value: value[0])
    data["address_scope"] = locality.map(lambda value: value[1])
    group = groups6(data)
    folds = all_row_folds(group)
    base_path = (
        ROOT / "thesis/experiments/results/recheck" / f"{city}_recheck_oof.csv.gz"
    )
    base = pd.read_csv(base_path).set_index("row_id").loc[data.row_id]
    if not np.allclose(base.y_true.to_numpy(), data.price.to_numpy()):
        raise ValueError(f"{city}: OOF baseline actual values do not match")
    expected_fold = np.full(len(data), -1)
    for i, (_, val) in enumerate(folds):
        expected_fold[val] = i
    if not np.array_equal(base.fold.to_numpy(), expected_fold):
        raise ValueError(f"{city}: baseline does not use the fixed spatial folds")

    feature_map, base_categories = feature_sets(data)
    features = feature_map["full_context"] + ["address_locality", "address_scope"]
    categorical = list(
        dict.fromkeys(base_categories + ["address_locality", "address_scope"])
    )
    baseline = base.pred_ppm2_full_context.to_numpy()
    prediction = np.full(len(data), np.nan)
    fold_info = []
    fit_times = []
    OUTPUT.mkdir(parents=True, exist_ok=True)

    for fold_idx, (train_idx, validation_idx) in enumerate(folds):
        train = data.iloc[train_idx]
        validation = data.iloc[validation_idx]
        if set(train.offer_id.astype(str)) & set(validation.offer_id.astype(str)):
            raise ValueError(f"{city} fold {fold_idx}: offer_id crosses spatial blocks")
        x_train, x_val = prep(train, validation, features, categorical)
        target_ppm2 = train.price.to_numpy() / train.area_total.to_numpy()
        model = CatBoostRegressor(
            iterations=ITERATIONS,
            depth=DEPTH,
            learning_rate=LEARNING_RATE,
            loss_function="MAE",
            thread_count=THREADS,
            random_seed=SEED,
            verbose=False,
            allow_writing_files=False,
        )
        started = time.perf_counter()
        model.fit(
            x_train,
            target_ppm2,
            cat_features=[col for col in categorical if col in features],
        )
        fit_seconds = time.perf_counter() - started
        fit_times.append(fit_seconds)
        pred = model.predict(x_val) * validation.area_total.to_numpy()
        prediction[validation_idx] = pred
        artifact = OUTPUT / f"{city}_catboost_mae_ppm2_locality_fold{fold_idx}.cbm"
        model.save_model(str(artifact))
        medians = {}
        for col in features:
            if col not in categorical:
                values = pd.to_numeric(train[col], errors="coerce")
                medians[col] = float(values.median()) if values.notna().any() else 0.0
        fold_info.append(
            {
                "fold": fold_idx,
                "train_row_ids": train.row_id.tolist(),
                "validation_row_ids": validation.row_id.tolist(),
                "validation_h3_res6": sorted(group.iloc[validation_idx].unique()),
                "model_artifact": artifact.name,
                "model_sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
                "fit_seconds": fit_seconds,
                "numeric_imputation_medians": medians,
                "categorical_missing_value": "missing",
            }
        )

    if np.isnan(prediction).any():
        raise ValueError(f"{city}: incomplete OOF predictions")
    actual = data.price.to_numpy()
    summary = {
        "city": city,
        "assessment": "fixed three-fold spatial OOF on the same saved listings; not an independent holdout",
        "n": len(data),
        "h3_res6_blocks": int(group.nunique()),
        "features": features,
        "feature_addition": ["address_locality", "address_scope"],
        "locality_categories": {
            k: int(v) for k, v in data.address_locality.value_counts().items()
        },
        "baseline": metric(actual, baseline),
        "candidate": metric(actual, prediction),
        "paired_candidate_mape_gain_percentage_points": cluster_bootstrap(
            actual, prediction, baseline, group.to_numpy()
        ),
        "config": {
            "iterations": ITERATIONS,
            "depth": DEPTH,
            "learning_rate": LEARNING_RATE,
            "target": "price / area_total",
            "loss_function": "MAE",
            "thread_count": THREADS,
            "seed": SEED,
        },
        "fit_seconds_by_fold": fit_times,
        "folds": fold_info,
        "baseline_source": str(base_path),
        "input_csv_sha256": hashlib.sha256(
            (ROOT / "data/processed" / city / "enriched_listings.csv").read_bytes()
        ).hexdigest(),
    }
    frame = pd.DataFrame(
        {
            "city": city,
            "row_id": data.row_id,
            "source_row_idx": data.source_row_idx,
            "offer_id": data.offer_id,
            "fold": expected_fold,
            "h3_res6": group.to_numpy(),
            "y_true": actual,
            "pred_saved_ppm2_full_context": baseline,
            "pred_catboost_mae_ppm2_locality": prediction,
            "address_locality": data.address_locality,
            "address_scope": data.address_scope,
        }
    )
    frame.to_csv(
        OUTPUT / f"{city}_locality_depth8_oof.csv.gz", index=False, compression="gzip"
    )
    (OUTPUT / f"{city}_locality_depth8_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        city,
        json.dumps(
            {
                "baseline": summary["baseline"],
                "candidate": summary["candidate"],
                "paired": summary["paired_candidate_mape_gain_percentage_points"],
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    return summary


def main():
    summaries = [run_city(city) for city in CITIES]
    (OUTPUT / "all_cities_locality_depth8_summary.json").write_text(
        json.dumps(summaries, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    rows = [
        {"city": item["city"], "model": label, **item[key]}
        for item in summaries
        for key, label in (
            ("baseline", "saved_ppm2_full_context"),
            ("candidate", "catboost_mae_ppm2_locality_depth8"),
        )
    ]
    pd.DataFrame(rows).to_csv(OUTPUT / "locality_depth8_metrics.csv", index=False)


if __name__ == "__main__":
    main()
