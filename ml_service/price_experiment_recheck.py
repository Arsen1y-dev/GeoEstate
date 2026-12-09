"""Repeated all-row spatial OOF comparison with matched CatBoost budgets.

This reuses the saved listing data, so it is a repeat spatial assessment, not an
independent holdout. It does not update or write production model artifacts.
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
from catboost import CatBoostRegressor
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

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

SEED = 314159
FOLDS = 3
ITERATIONS = 900
DEPTH = 7
LEARNING_RATE = 0.04


def metric(y: np.ndarray, p: np.ndarray) -> dict:
    y = np.asarray(y)
    p = np.maximum(np.asarray(p), 1.0)
    return {
        "n": len(y),
        "MAE": float(mean_absolute_error(y, p)),
        "RMSE": float(mean_squared_error(y, p) ** 0.5),
        "MAPE_pct": float(np.mean(np.abs(y - p) / y) * 100),
        "within_20pct_pct": float(np.mean(np.abs(y - p) / y <= 0.20) * 100),
        "R2": float(r2_score(y, p)),
    }


def all_row_folds(group: pd.Series):
    ordered = sorted(
        group.unique(),
        key=lambda x: hashlib.sha256(f"{SEED}:{x}".encode()).hexdigest(),
    )
    parts = np.array_split(np.asarray(ordered, dtype=object), FOLDS)
    indices = np.arange(len(group))
    result = []
    for part in parts:
        val_mask = group.isin(part).to_numpy()
        train = indices[~val_mask]
        val = indices[val_mask]
        if not len(train) or not len(val):
            raise ValueError("Empty spatial train/validation fold")
        result.append((train, val))
    return result


def fit_predict(train, validation, features, categorical, target):
    x_train, x_val = prep(train, validation, features, categorical)
    y = (
        train.price.to_numpy() / train.area_total.to_numpy()
        if target == "ppm2"
        else train.price.to_numpy()
    )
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
    model.fit(x_train, y, cat_features=[c for c in categorical if c in features])
    elapsed = time.perf_counter() - started
    pred = model.predict(x_val)
    if target == "ppm2":
        pred = pred * validation.area_total.to_numpy()
    return pred, model, elapsed


def cluster_bootstrap(y, pred_candidate, pred_reference, groups, reps=1000):
    rng = np.random.default_rng(SEED)
    unique, inverse = np.unique(groups, return_inverse=True)
    # Positive means the ppm2/context candidate has lower MAPE.
    row_delta = (np.abs(y - pred_reference) / y - np.abs(y - pred_candidate) / y) * 100
    group_delta = np.bincount(inverse, weights=row_delta, minlength=len(unique))
    group_counts = np.bincount(inverse, minlength=len(unique))
    sampled = rng.integers(0, len(unique), size=(reps, len(unique)))
    delta = group_delta[sampled].sum(axis=1) / group_counts[sampled].sum(axis=1)
    return {
        "candidate_mape_gain_percentage_points": float(np.mean(row_delta)),
        "h3_res6_cluster_bootstrap_95_ci": [
            float(np.percentile(delta, 2.5)),
            float(np.percentile(delta, 97.5)),
        ],
        "bootstrap_replicates": reps,
    }


def run_city(city: str, output: Path):
    data = load(city)
    data["city"] = city
    group = groups6(data)
    folds = all_row_folds(group)
    features, categorical = feature_sets(data)
    specs = [
        ("ppm2_full_context", features["full_context"], "ppm2"),
        ("raw_full_no_context", features["full"], "raw"),
    ]
    predictions = {name: np.full(len(data), np.nan) for name, _, _ in specs}
    durations = {name: [] for name, _, _ in specs}
    output.mkdir(parents=True, exist_ok=True)
    fold_rows = []
    manifest = {
        "city": city,
        "seed": SEED,
        "fold_count": FOLDS,
        "grouping": "entire H3 res6 blocks; all rows assigned to exactly one validation fold",
        "folds": [],
    }

    for fold_idx, (train_idx, val_idx) in enumerate(folds):
        train = data.iloc[train_idx]
        validation = data.iloc[val_idx]
        train_offers = set(train.offer_id.astype(str))
        val_offers = set(validation.offer_id.astype(str))
        overlap = train_offers & val_offers
        if overlap:
            raise ValueError(f"{city} fold {fold_idx}: offer IDs cross spatial split")
        fold_manifest = {
            "fold": fold_idx,
            "train_row_ids": train.row_id.tolist(),
            "validation_row_ids": validation.row_id.tolist(),
            "validation_h3_res6": sorted(group.iloc[val_idx].unique()),
            "models": {},
        }
        manifest["folds"].append(fold_manifest)
        fold_predictions = {}
        for name, columns, target in specs:
            model_path = output / f"{city}_{name}_fold{fold_idx}.cbm"
            if model_path.exists():
                # Resume inference from a completed fold model after a serialization-only failure.
                model = CatBoostRegressor()
                model.load_model(str(model_path))
                _, x_val = prep(train, validation, columns, categorical)
                raw = model.predict(x_val)
                pred = (
                    raw * validation.area_total.to_numpy() if target == "ppm2" else raw
                )
                elapsed = None
            else:
                pred, model, elapsed = fit_predict(
                    train, validation, columns, categorical, target
                )
                model.save_model(str(model_path))
            predictions[name][val_idx] = pred
            durations[name].append(elapsed)
            fold_predictions[name] = pred
            medians = {}
            for col in columns:
                if col not in categorical:
                    values = pd.to_numeric(train[col], errors="coerce")
                    medians[col] = (
                        float(values.median()) if values.notna().any() else 0.0
                    )
            fold_manifest["models"][name] = {
                "artifact": model_path.name,
                "artifact_sha256": hashlib.sha256(model_path.read_bytes()).hexdigest(),
                "numeric_imputation_medians": medians,
                "categorical_missing_value": "missing",
                "fit_seconds": elapsed,
            }
        fold_rows.append(
            pd.DataFrame(
                {
                    "city": city,
                    "row_id": validation.row_id.to_numpy(),
                    "source_row_idx": validation.source_row_idx.to_numpy(),
                    "offer_id": validation.offer_id.to_numpy(),
                    "fold": fold_idx,
                    "h3_res6": group.iloc[val_idx].to_numpy(),
                    "y_true": validation.price.to_numpy(),
                    "pred_ppm2_full_context": fold_predictions["ppm2_full_context"],
                    "pred_raw_full_no_context": fold_predictions["raw_full_no_context"],
                }
            )
        )

    y = data.price.to_numpy()
    candidate = predictions["ppm2_full_context"]
    reference = predictions["raw_full_no_context"]
    if np.isnan(candidate).any() or np.isnan(reference).any():
        raise ValueError("OOF predictions do not cover every listing exactly once")
    summary = {
        "city": city,
        "assessment": "repeated spatial OOF on the same saved data; not an independent holdout",
        "n": len(data),
        "h3_res6_blocks": int(group.nunique()),
        "fold_count": FOLDS,
        "fold_assignment": "deterministic SHA256 ordering of H3 res6 groups",
        "model_config": {
            "iterations": ITERATIONS,
            "depth": DEPTH,
            "learning_rate": LEARNING_RATE,
            "loss_function": "MAE",
            "thread_count": THREADS,
            "seed": SEED,
        },
        "models": {
            "ppm2_full_context": {
                "target": "price / area_total; prediction multiplied by area_total",
                "features": features["full_context"],
                "overall_oof": metric(y, candidate),
                "fold_fit_seconds": durations["ppm2_full_context"],
                "fold_fit_seconds_total": float(
                    sum(x for x in durations["ppm2_full_context"] if x is not None)
                )
                if all(x is not None for x in durations["ppm2_full_context"])
                else None,
                "fold_fit_seconds_recorded": durations["ppm2_full_context"],
            },
            "raw_full_no_context": {
                "target": "price",
                "features": features["full"],
                "overall_oof": metric(y, reference),
                "fold_fit_seconds": durations["raw_full_no_context"],
                "fold_fit_seconds_total": float(
                    sum(x for x in durations["raw_full_no_context"] if x is not None)
                )
                if all(x is not None for x in durations["raw_full_no_context"])
                else None,
                "fold_fit_seconds_recorded": durations["raw_full_no_context"],
            },
        },
        "paired_candidate_vs_reference": cluster_bootstrap(
            y, candidate, reference, group.to_numpy()
        ),
    }
    manifest_path = output / f"{city}_recheck_split_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    pd.concat(fold_rows, ignore_index=True).to_csv(
        output / f"{city}_recheck_oof.csv.gz", index=False, compression="gzip"
    )
    data_path = ROOT / "data/processed" / city / "enriched_listings.csv"
    for name, columns, target in specs:
        summary["models"][name]["contract"] = {
            "features": columns,
            "categorical_features": [c for c in categorical if c in columns],
            "target": target,
            "transform": "multiply prediction by area_total"
            if target == "ppm2"
            else "none",
        }
    summary["input_csv_sha256"] = hashlib.sha256(data_path.read_bytes()).hexdigest()
    (output / f"{city}_recheck_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        city,
        json.dumps(
            {
                "ppm2_full_context": summary["models"]["ppm2_full_context"][
                    "overall_oof"
                ],
                "raw_full_no_context": summary["models"]["raw_full_no_context"][
                    "overall_oof"
                ],
                "paired": summary["paired_candidate_vs_reference"],
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    return summary


def main():
    output = ROOT / "thesis/experiments/results/recheck"
    summaries = [run_city(city, output) for city in CITIES]
    (output / "all_cities_recheck_summary.json").write_text(
        json.dumps(summaries, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    rows = []
    for item in summaries:
        for name, values in item["models"].items():
            rows.append({"city": item["city"], "model": name, **values["overall_oof"]})
    pd.DataFrame(rows).to_csv(output / "recheck_metrics.csv", index=False)


if __name__ == "__main__":
    main()
