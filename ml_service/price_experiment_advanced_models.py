"""Fixed-budget MAPE-objective nonlinear model comparison on saved spatial OOF folds."""

from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pandas as pd
from catboost import CatBoostRegressor

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ml_service.price_experiment import (
    CITIES,
    feature_sets,
    groups6,
    load,
    prep,
)
from ml_service.price_experiment_recheck import SEED, all_row_folds, cluster_bootstrap

OUTPUT = ROOT / "thesis/experiments/results/advanced_models"
ITERATIONS = 1400
DEPTH = 8
LEARNING_RATE = 0.035
LIGHTGBM_LEAVES = 63
LIGHTGBM_LEARNING_RATE = 0.03


def metrics(y, prediction):
    y = np.asarray(y, dtype=float)
    prediction = np.maximum(np.asarray(prediction, dtype=float), 1.0)
    ape = np.abs(prediction - y) / y * 100
    return {
        "n": len(y),
        "MAPE_pct": float(np.mean(ape)),
        "MAE": float(np.mean(np.abs(prediction - y))),
        "APE_p90_pct": float(np.percentile(ape, 90)),
        "signed_bias_pct": float(np.mean((prediction - y) / y) * 100),
    }


def catboost_fit(train, validation, features, categorical):
    x_train, x_val = prep(train, validation, features, categorical)
    model = CatBoostRegressor(
        iterations=ITERATIONS,
        depth=DEPTH,
        learning_rate=LEARNING_RATE,
        loss_function="MAPE",
        thread_count=3,
        random_seed=SEED,
        verbose=False,
        allow_writing_files=False,
    )
    started = time.perf_counter()
    model.fit(
        x_train,
        train.price.to_numpy(),
        cat_features=[c for c in categorical if c in features],
    )
    elapsed = time.perf_counter() - started
    return np.maximum(model.predict(x_val), 1.0), model, elapsed


def lightgbm_frames(train, validation, features, categorical):
    x_train, x_val = prep(train, validation, features, categorical)
    for col in categorical:
        if col not in features:
            continue
        values = x_train[col].astype(str)
        categories = sorted(values.unique())
        if "__UNSEEN__" not in categories:
            categories.append("__UNSEEN__")
        x_train[col] = pd.Categorical(values, categories=categories)
        val_values = x_val[col].astype(str)
        x_val[col] = pd.Categorical(
            val_values.where(val_values.isin(categories), "__UNSEEN__"),
            categories=categories,
        )
    return x_train, x_val


def lightgbm_fit(train, validation, features, categorical):
    x_train, x_val = lightgbm_frames(train, validation, features, categorical)
    model = lgb.LGBMRegressor(
        objective="mape",
        metric="mape",
        n_estimators=ITERATIONS,
        learning_rate=LIGHTGBM_LEARNING_RATE,
        num_leaves=LIGHTGBM_LEAVES,
        max_depth=-1,
        min_child_samples=40,
        subsample=0.85,
        subsample_freq=1,
        colsample_bytree=0.9,
        reg_lambda=1.0,
        max_bin=127,
        random_state=SEED,
        n_jobs=3,
        verbosity=-1,
    )
    started = time.perf_counter()
    model.fit(
        x_train,
        train.price.to_numpy(),
        categorical_feature=[c for c in categorical if c in features],
    )
    elapsed = time.perf_counter() - started
    return np.maximum(model.predict(x_val), 1.0), model, elapsed


def fold_manifest(data, group, folds):
    return [
        {
            "fold": i,
            "train_row_ids": data.iloc[train].row_id.tolist(),
            "validation_row_ids": data.iloc[val].row_id.tolist(),
            "validation_h3_res6": sorted(group.iloc[val].unique()),
        }
        for i, (train, val) in enumerate(folds)
    ]


def run_city(city):
    data = load(city)
    group = groups6(data)
    folds = all_row_folds(group)
    feature_map, categorical = feature_sets(data)
    features = feature_map["full_context"]
    baseline_path = (
        ROOT
        / "thesis/experiments/results/weighted_ape"
        / f"{city}_weighted_ape_oof.csv.gz"
    )
    baseline = pd.read_csv(baseline_path).set_index("row_id").loc[data.row_id]
    if not np.allclose(baseline.y_true.to_numpy(), data.price.to_numpy()):
        raise ValueError(f"{city}: baseline target rows are misaligned")
    baseline_fold = baseline.fold.to_numpy()
    expected_fold = np.full(len(data), -1)
    for i, (_, val) in enumerate(folds):
        expected_fold[val] = i
    if not np.array_equal(baseline_fold, expected_fold):
        raise ValueError(f"{city}: baseline uses different spatial folds")
    prior_oof = pd.read_csv(
        ROOT / "thesis/experiments/results/recheck" / f"{city}_recheck_oof.csv.gz"
    ).set_index("row_id").loc[data.row_id]
    baseline_ppm2 = prior_oof.pred_ppm2_full_context.to_numpy()

    names = ("catboost_mape_d8_1400", "lightgbm_mape_1400")
    predictions = {name: np.full(len(data), np.nan) for name in names}
    seconds = {name: [] for name in names}
    models_manifest = []
    OUTPUT.mkdir(parents=True, exist_ok=True)

    for fold_idx, (train_idx, val_idx) in enumerate(folds):
        train = data.iloc[train_idx]
        validation = data.iloc[val_idx]
        if set(train.offer_id.astype(str)) & set(validation.offer_id.astype(str)):
            raise ValueError(f"{city} fold {fold_idx}: offer IDs cross spatial split")
        fold_item = {"fold": fold_idx, "models": {}}
        for name, trainer in ((names[0], catboost_fit), (names[1], lightgbm_fit)):
            pred, model, elapsed = trainer(train, validation, features, categorical)
            predictions[name][val_idx] = pred
            seconds[name].append(elapsed)
            artifact = OUTPUT / f"{city}_{name}_fold{fold_idx}.cbm"
            if name == names[0]:
                model.save_model(str(artifact))
            else:
                artifact = OUTPUT / f"{city}_{name}_fold{fold_idx}.txt"
                model.booster_.save_model(str(artifact))
            medians = {}
            for col in features:
                if col not in categorical:
                    numeric = pd.to_numeric(train[col], errors="coerce")
                    medians[col] = (
                        float(numeric.median()) if numeric.notna().any() else 0.0
                    )
            fold_item["models"][name] = {
                "artifact": artifact.name,
                "artifact_sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
                "fit_seconds": elapsed,
                "numeric_imputation_medians": medians,
                "categorical_features": [c for c in categorical if c in features],
                "categorical_unseen_value": "__UNSEEN__",
            }
        models_manifest.append(fold_item)

    if any(np.isnan(p).any() for p in predictions.values()):
        raise ValueError(f"{city}: missing OOF predictions")
    actual = data.price.to_numpy()
    group_arr = group.to_numpy()
    all_metrics = {
        "saved_ppm2_full_context_baseline": metrics(actual, baseline_ppm2),
        "saved_raw_price_full_context": metrics(
            actual, baseline.pred_raw_price_full_context.to_numpy()
        ),
        names[0]: metrics(actual, predictions[names[0]]),
        names[1]: metrics(actual, predictions[names[1]]),
    }
    pairs = {
        name: cluster_bootstrap(
            actual,
            predictions[name],
            baseline_ppm2,
            group_arr,
        )
        for name in names
    }
    pairs[f"{names[0]}_vs_{names[1]}"] = cluster_bootstrap(
        actual, predictions[names[0]], predictions[names[1]], group_arr
    )
    fold_id = expected_fold
    out = pd.DataFrame(
        {
            "city": city,
            "row_id": data.row_id,
            "source_row_idx": data.source_row_idx,
            "offer_id": data.offer_id,
            "fold": fold_id,
            "h3_res6": group_arr,
            "y_true": actual,
            "pred_saved_raw_full_context": baseline.pred_raw_price_full_context.to_numpy(),
            "pred_saved_ppm2_full_context": baseline_ppm2,
            "pred_catboost_mape_d8_1400": predictions[names[0]],
            "pred_lightgbm_mape_1400": predictions[names[1]],
        }
    )
    out.to_csv(
        OUTPUT / f"{city}_advanced_models_oof.csv.gz", index=False, compression="gzip"
    )
    source_path = ROOT / "data/processed" / city / "enriched_listings.csv"
    summary = {
        "city": city,
        "assessment": "exploratory all-row spatial OOF on the same saved data; not an independent holdout",
        "n": len(data),
        "features": features,
        "model_config": {
            "catboost": {
                "iterations": ITERATIONS,
                "depth": DEPTH,
                "learning_rate": LEARNING_RATE,
                "loss_function": "MAPE",
                "thread_count": 3,
                "seed": SEED,
            },
            "lightgbm": {
                "n_estimators": ITERATIONS,
                "objective": "mape",
                "learning_rate": LIGHTGBM_LEARNING_RATE,
                "num_leaves": LIGHTGBM_LEAVES,
                "thread_count": 3,
                "seed": SEED,
            },
        },
        "metrics": all_metrics,
        "paired_h3_res6_cluster_bootstrap": pairs,
        "bootstrap_replicates": 1000,
        "fit_seconds": seconds,
        "fold_manifest": fold_manifest(data, group, folds),
        "fitted_fold_models": models_manifest,
        "input_csv_sha256": hashlib.sha256(source_path.read_bytes()).hexdigest(),
    }
    (OUTPUT / f"{city}_advanced_models_summary.json").write_text(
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
    pooled_rows = []
    for model in (
        "saved_ppm2_full_context_baseline",
        "catboost_mape_d8_1400",
        "lightgbm_mape_1400",
    ):
        y = np.concatenate(
            [
                pd.read_csv(
                    OUTPUT / f"{c}_advanced_models_oof.csv.gz"
                ).y_true.to_numpy()
                for c in CITIES
            ]
        )
        pred_col = {
            "saved_ppm2_full_context_baseline": "pred_saved_ppm2_full_context",
            "catboost_mape_d8_1400": "pred_catboost_mape_d8_1400",
            "lightgbm_mape_1400": "pred_lightgbm_mape_1400",
        }[model]
        p = np.concatenate(
            [
                pd.read_csv(OUTPUT / f"{c}_advanced_models_oof.csv.gz")[
                    pred_col
                ].to_numpy()
                for c in CITIES
            ]
        )
        pooled_rows.append({"model": model, **metrics(y, p)})
    (OUTPUT / "all_cities_advanced_models_summary.json").write_text(
        json.dumps(summaries, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    pd.DataFrame(
        [
            {"city": s["city"], "model": m, **v}
            for s in summaries
            for m, v in s["metrics"].items()
        ]
    ).to_csv(OUTPUT / "advanced_models_metrics.csv", index=False)
    pd.DataFrame(pooled_rows).to_csv(OUTPUT / "pooled_metrics.csv", index=False)


if __name__ == "__main__":
    main()
