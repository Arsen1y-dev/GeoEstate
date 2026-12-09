"""Supplementary ppm2/full spatial OOF against the saved raw/full reference."""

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
    metric,
)


def run_city(city: str, output: Path):
    data = load(city)
    data["city"] = city
    group = groups6(data)
    folds = all_row_folds(group)
    feature_map, categorical = feature_sets(data)
    features = feature_map["full"]
    existing = pd.read_csv(output / f"{city}_recheck_oof.csv.gz")
    if existing.row_id.duplicated().any():
        raise ValueError(f"{city}: repeated OOF row_id in raw reference")
    if len(existing) != len(data):
        raise ValueError(f"{city}: OOF rows do not match source rows")
    reference = (
        existing.set_index("row_id")
        .loc[data.row_id, "pred_raw_full_no_context"]
        .to_numpy()
    )
    candidate = np.full(len(data), np.nan)
    timings = []
    contracts = []

    for fold_idx, (train_idx, val_idx) in enumerate(folds):
        train = data.iloc[train_idx]
        validation = data.iloc[val_idx]
        if set(train.offer_id.astype(str)) & set(validation.offer_id.astype(str)):
            raise ValueError(f"{city} fold {fold_idx}: offer IDs cross folds")
        x_train, x_val = prep(train, validation, features, categorical)
        target = train.price.to_numpy() / train.area_total.to_numpy()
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
            x_train, target, cat_features=[c for c in categorical if c in features]
        )
        timings.append(time.perf_counter() - started)
        candidate[val_idx] = model.predict(x_val) * validation.area_total.to_numpy()
        model_path = output / f"{city}_ppm2_full_no_context_fold{fold_idx}.cbm"
        model.save_model(str(model_path))
        medians = {}
        for column in features:
            if column not in categorical:
                values = pd.to_numeric(train[column], errors="coerce")
                medians[column] = (
                    float(values.median()) if values.notna().any() else 0.0
                )
        contracts.append(
            {
                "fold": fold_idx,
                "model_artifact": model_path.name,
                "model_sha256": hashlib.sha256(model_path.read_bytes()).hexdigest(),
                "numeric_imputation_medians": medians,
                "categorical_missing_value": "missing",
                "fit_seconds": timings[-1],
            }
        )

    if np.isnan(candidate).any():
        raise ValueError(f"{city}: candidate OOF does not cover every listing")
    fold_by_row = np.full(len(data), -1)
    for i, (_, val_idx) in enumerate(folds):
        fold_by_row[val_idx] = i
    paired = pd.DataFrame(
        {
            "city": city,
            "row_id": data.row_id,
            "source_row_idx": data.source_row_idx,
            "offer_id": data.offer_id,
            "fold": fold_by_row,
            "h3_res6": group.to_numpy(),
            "y_true": data.price.to_numpy(),
            "pred_ppm2_full_no_context": candidate,
            "pred_raw_full_no_context": reference,
        }
    )
    paired.to_csv(
        output / f"{city}_ppm2_full_vs_raw_full_oof.csv.gz",
        index=False,
        compression="gzip",
    )
    y = data.price.to_numpy()
    summary = {
        "city": city,
        "assessment": "supplementary repeated spatial OOF on the same saved data; not independent",
        "folds": FOLDS,
        "n": len(data),
        "candidate": {
            "name": "ppm2_full_no_context",
            "target": "price / area_total",
            "features": features,
            "metrics": metric(y, candidate),
            "fold_fit_seconds": timings,
            "fold_fit_seconds_total": float(sum(timings)),
            "fold_contracts": contracts,
        },
        "reference": {
            "name": "raw_full_no_context",
            "target": "price",
            "metrics": metric(y, reference),
            "reused_existing_oof": True,
            "no_reference_retraining": True,
        },
        "paired_candidate_vs_reference": cluster_bootstrap(
            y, candidate, reference, group.to_numpy()
        ),
        "input_csv_sha256": hashlib.sha256(
            (ROOT / "data/processed" / city / "enriched_listings.csv").read_bytes()
        ).hexdigest(),
        "model_config": {
            "iterations": ITERATIONS,
            "depth": DEPTH,
            "learning_rate": LEARNING_RATE,
            "thread_count": THREADS,
            "seed": SEED,
        },
    }
    (output / f"{city}_ppm2_full_vs_raw_full_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        city,
        json.dumps(
            {
                "ppm2_full": summary["candidate"]["metrics"],
                "raw_full": summary["reference"]["metrics"],
                "paired": summary["paired_candidate_vs_reference"],
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    return summary


def main():
    output = ROOT / "thesis/experiments/results/recheck"
    results = [run_city(city, output) for city in CITIES]
    (output / "all_cities_ppm2_full_vs_raw_full_summary.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    pd.DataFrame(
        [
            {
                "city": x["city"],
                "model": x["candidate"]["name"],
                **x["candidate"]["metrics"],
            }
            for x in results
        ]
        + [
            {
                "city": x["city"],
                "model": x["reference"]["name"],
                **x["reference"]["metrics"],
            }
            for x in results
        ]
    ).to_csv(output / "ppm2_full_vs_raw_full_metrics.csv", index=False)


if __name__ == "__main__":
    main()
