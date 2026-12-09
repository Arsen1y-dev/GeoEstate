"""Controlled spatial OOF study optimizing percentage error by weighted MAE."""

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
from ml_service.price_experiment import (
    CITIES,
    THREADS,
    feature_sets,
    groups6,
    load,
    prep,
)
from ml_service.price_experiment_recheck import (
    DEPTH,
    FOLDS,
    ITERATIONS,
    LEARNING_RATE,
    SEED,
    all_row_folds,
    cluster_bootstrap,
)

OUTPUT = ROOT / "thesis/experiments/results/weighted_ape"


def regression_metrics(actual, predicted):
    actual = np.asarray(actual, dtype=float)
    predicted = np.maximum(np.asarray(predicted, dtype=float), 1.0)
    ape = np.abs(predicted - actual) / actual * 100
    return {
        "n": len(actual),
        "MAE": float(np.mean(np.abs(predicted - actual))),
        "MAPE_pct": float(np.mean(ape)),
        "APE_p90_pct": float(np.percentile(ape, 90)),
        "signed_bias_pct": float(np.mean((predicted - actual) / actual) * 100),
    }


def fit_model(train, validation, features, categorical, kind):
    x_train, x_val = prep(train, validation, features, categorical)
    if kind == "weighted_ppm2":
        y = train.price.to_numpy() / train.area_total.to_numpy()
        weights = 1.0 / y
        weights = weights / weights.mean()
        model_target = y
    else:
        model_target = train.price.to_numpy()
        weights = None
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
        model_target,
        cat_features=[c for c in categorical if c in features],
        sample_weight=weights,
    )
    fit_seconds = time.perf_counter() - started
    pred = model.predict(x_val)
    if kind == "weighted_ppm2":
        pred = pred * validation.area_total.to_numpy()
    return pred, model, fit_seconds, weights


def run_city(city):
    data = load(city)
    group = groups6(data)
    folds = all_row_folds(group)
    features, categorical = feature_sets(data)
    context_features = features["full_context"]
    baseline_path = (
        ROOT / "thesis/experiments/results/recheck" / f"{city}_recheck_oof.csv.gz"
    )
    baseline = pd.read_csv(baseline_path)
    if baseline.row_id.duplicated().any() or set(baseline.row_id) != set(data.row_id):
        raise ValueError(
            f"{city}: saved baseline OOF does not match the current filtered rows"
        )
    baseline_pred = (
        baseline.set_index("row_id")
        .loc[data.row_id, "pred_ppm2_full_context"]
        .to_numpy()
    )
    aligned_baseline = baseline.set_index("row_id").loc[data.row_id]
    if not np.allclose(aligned_baseline.y_true.to_numpy(), data.price.to_numpy()):
        raise ValueError(
            f"{city}: saved baseline targets do not align with source rows"
        )
    fold_by_row = np.full(len(data), -1)
    for fold_idx, (_, val_idx) in enumerate(folds):
        fold_by_row[val_idx] = fold_idx
    if not np.array_equal(aligned_baseline.fold.to_numpy(), fold_by_row):
        raise ValueError(f"{city}: saved baseline fold assignment differs")

    names = ("weighted_ppm2_full_context", "raw_full_context")
    predictions = {name: np.full(len(data), np.nan) for name in names}
    training_times = {name: [] for name in names}
    weight_summaries = []
    fold_artifacts = []
    OUTPUT.mkdir(parents=True, exist_ok=True)

    for fold_idx, (train_idx, val_idx) in enumerate(folds):
        train = data.iloc[train_idx]
        validation = data.iloc[val_idx]
        if set(train.offer_id.astype(str)) & set(validation.offer_id.astype(str)):
            raise ValueError(f"{city} fold {fold_idx}: offer_id crosses spatial folds")
        fold_manifest = {
            "fold": fold_idx,
            "train_row_ids": train.row_id.tolist(),
            "validation_row_ids": validation.row_id.tolist(),
            "validation_h3_res6": sorted(group.iloc[val_idx].unique()),
            "models": {},
        }
        for name, kind in zip(names, ("weighted_ppm2", "raw_price"), strict=True):
            pred, model, elapsed, weights = fit_model(
                train, validation, context_features, categorical, kind
            )
            predictions[name][val_idx] = pred
            training_times[name].append(elapsed)
            artifact = OUTPUT / f"{city}_{name}_fold{fold_idx}.cbm"
            model.save_model(str(artifact))
            medians = {}
            for col in context_features:
                if col not in categorical:
                    numeric = pd.to_numeric(train[col], errors="coerce")
                    medians[col] = (
                        float(numeric.median()) if numeric.notna().any() else 0.0
                    )
            fold_manifest["models"][name] = {
                "artifact": artifact.name,
                "artifact_sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
                "numeric_imputation_medians": medians,
                "categorical_missing_value": "missing",
                "fit_seconds": elapsed,
            }
            if kind == "weighted_ppm2":
                weight_summaries.append(
                    {
                        "fold": fold_idx,
                        "min_normalized_weight": float(weights.min()),
                        "mean_normalized_weight": float(weights.mean()),
                        "max_normalized_weight": float(weights.max()),
                    }
                )
        fold_artifacts.append(fold_manifest)

    actual = data.price.to_numpy()
    y_ppm = actual / data.area_total.to_numpy()
    metrics = {
        "saved_unweighted_ppm2_full_context": regression_metrics(actual, baseline_pred),
        "weighted_ppm2_full_context": regression_metrics(
            actual, predictions["weighted_ppm2_full_context"]
        ),
        "raw_price_full_context": regression_metrics(
            actual, predictions["raw_full_context"]
        ),
    }
    pairs = {
        "weighted_vs_saved_unweighted_baseline": cluster_bootstrap(
            actual,
            predictions["weighted_ppm2_full_context"],
            baseline_pred,
            group.to_numpy(),
        ),
        "weighted_vs_raw_price_full_context": cluster_bootstrap(
            actual,
            predictions["weighted_ppm2_full_context"],
            predictions["raw_full_context"],
            group.to_numpy(),
        ),
    }
    # Cluster helper returns candidate-vs-reference gain; positive means weighted is better.
    summary = {
        "city": city,
        "assessment": "same all-row H3 res6 spatial OOF folds as saved recheck; no independent holdout",
        "n": len(data),
        "fold_count": FOLDS,
        "h3_res6_blocks": int(group.nunique()),
        "model_config": {
            "iterations": ITERATIONS,
            "depth": DEPTH,
            "learning_rate": LEARNING_RATE,
            "loss_function": "MAE",
            "thread_count": THREADS,
            "seed": SEED,
        },
        "features": context_features,
        "weighted_objective": "MAE on price/m2 with sample_weight = (1/target_ppm2) / mean(1/target_ppm2) per train fold; proportional to absolute relative price error",
        "fold_weight_summary": weight_summaries,
        "metrics": metrics,
        "paired_h3_res6_cluster_bootstrap": pairs,
        "bootstrap_replicates": 1000,
        "fit_seconds": {
            name: {"per_fold": times, "total": float(sum(times))}
            for name, times in training_times.items()
        },
        "folds": fold_artifacts,
        "baseline_oof_source": str(baseline_path),
        "input_csv_sha256": hashlib.sha256(
            (ROOT / "data/processed" / city / "enriched_listings.csv").read_bytes()
        ).hexdigest(),
    }
    output_csv = pd.DataFrame(
        {
            "city": city,
            "row_id": data.row_id,
            "source_row_idx": data.source_row_idx,
            "offer_id": data.offer_id,
            "fold": np.full(len(data), -1, dtype=int),
            "h3_res6": group.to_numpy(),
            "y_true": actual,
            "target_ppm2": y_ppm,
            "pred_saved_unweighted_ppm2_full_context": baseline_pred,
            "pred_weighted_ppm2_full_context": predictions[
                "weighted_ppm2_full_context"
            ],
            "pred_raw_price_full_context": predictions["raw_full_context"],
        }
    )
    fold_by_row = np.full(len(data), -1)
    for i, (_, val_idx) in enumerate(folds):
        fold_by_row[val_idx] = i
    output_csv["fold"] = fold_by_row
    output_csv.to_csv(
        OUTPUT / f"{city}_weighted_ape_oof.csv.gz", index=False, compression="gzip"
    )
    (OUTPUT / f"{city}_weighted_ape_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return summary


def main():
    summaries = []
    for city in CITIES:
        summary = run_city(city)
        summaries.append(summary)
        print(
            city,
            json.dumps(
                {
                    "metrics": summary["metrics"],
                    "paired": summary["paired_h3_res6_cluster_bootstrap"],
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
    (OUTPUT / "all_cities_weighted_ape_summary.json").write_text(
        json.dumps(summaries, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    rows = [
        {"city": item["city"], "model": name, **values}
        for item in summaries
        for name, values in item["metrics"].items()
    ]
    pd.DataFrame(rows).to_csv(OUTPUT / "weighted_ape_metrics.csv", index=False)


if __name__ == "__main__":
    main()
