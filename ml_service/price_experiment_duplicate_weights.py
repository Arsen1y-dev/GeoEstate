"""Moscow spatial OOF test of train-only weighting for repeated listing signatures."""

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
from ml_service.price_experiment import feature_sets, groups6, load, prep
from ml_service.price_experiment_recheck import SEED, all_row_folds, cluster_bootstrap

CITY = "moscow"
OUTPUT = ROOT / "thesis/experiments/results/duplicate_weights_moscow"
ITERATIONS = 900
DEPTH = 7
LEARNING_RATE = 0.04
THREADS = 3


def strict_signature(frame: pd.DataFrame) -> pd.Series:
    address = (
        frame.address.fillna("")
        .astype(str)
        .str.casefold()
        .str.replace("ё", "е", regex=False)
        .str.replace(r"\s+", " ", regex=True)
        .str.strip()
    )
    floor = pd.to_numeric(frame.floor, errors="coerce")
    rooms = pd.to_numeric(frame.rooms, errors="coerce")
    area = pd.to_numeric(frame.area_total, errors="coerce")
    valid = (
        address.ne("")
        & floor.notna()
        & rooms.notna()
        & area.notna()
        & frame.price.notna()
        & address.str.contains(r",\s*(?:д\.?\s*)?\d+[\da-zа-я/-]*$", regex=True)
    )
    area_rounded = area.round(1).map(
        lambda value: f"{value:.1f}" if pd.notna(value) else ""
    )
    signature = (
        address
        + "|floor="
        + floor.map(lambda x: f"{x:g}").fillna("")
        + "|rooms="
        + rooms.map(lambda x: f"{x:g}").fillna("")
        + "|area="
        + area_rounded.fillna("")
    )
    return signature.where(valid, "__unique__" + frame.row_id.astype(str))


def regression_metrics(y, pred):
    y = np.asarray(y, dtype=float)
    pred = np.maximum(np.asarray(pred, dtype=float), 1.0)
    ape = np.abs(pred - y) / y * 100
    return {
        "n": len(y),
        "MAPE_pct": float(ape.mean()),
        "MAE": float(np.mean(np.abs(pred - y))),
        "APE_p90_pct": float(np.percentile(ape, 90)),
        "signed_bias_pct": float(np.mean((pred - y) / y) * 100),
    }


def main():
    data = load(CITY)
    signature = strict_signature(data)
    data["_strict_signature"] = signature.to_numpy()
    counts = signature.value_counts()
    repeated = counts[counts > 1]
    print(
        "signature audit",
        json.dumps(
            {
                "rows": len(data),
                "repeated_signature_groups": len(repeated),
                "rows_in_repeated_groups": int(repeated.sum()),
                "rows_with_missing_signature_parts": int(
                    signature.str.startswith("__unique__").sum()
                ),
                "max_group_size": int(repeated.max()) if len(repeated) else 1,
            }
        ),
        flush=True,
    )
    group = groups6(data)
    folds = all_row_folds(group)
    baseline_path = (
        ROOT / "thesis/experiments/results/recheck/moscow_recheck_oof.csv.gz"
    )
    prior = pd.read_csv(baseline_path).set_index("row_id").loc[data.row_id]
    baseline = prior.pred_ppm2_full_context.to_numpy()
    fold_id = np.full(len(data), -1)
    for i, (_, val) in enumerate(folds):
        fold_id[val] = i
    if not np.array_equal(prior.fold.to_numpy(), fold_id):
        raise ValueError("Stored baseline and fixed H3 folds are misaligned")
    if not np.allclose(prior.y_true.to_numpy(), data.price.to_numpy()):
        raise ValueError("Stored baseline and source targets are misaligned")

    fields, categorical = feature_sets(data)
    features = fields["full_context"]
    candidate = np.full(len(data), np.nan)
    fit_times = []
    fold_details = []
    OUTPUT.mkdir(parents=True, exist_ok=True)

    for fold_idx, (train_idx, validation_idx) in enumerate(folds):
        train = data.iloc[train_idx]
        validation = data.iloc[validation_idx]
        train_sig = signature.iloc[train_idx].reset_index(drop=True)
        signature_counts = train_sig.value_counts()
        row_counts = train_sig.map(signature_counts).to_numpy(dtype=float)
        weights = np.where(row_counts > 1, 1.0 / np.sqrt(row_counts), 1.0)
        weights /= weights.mean()
        x_train, x_val = prep(train, validation, features, categorical)
        y_train_ppm2 = train.price.to_numpy() / train.area_total.to_numpy()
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
            y_train_ppm2,
            cat_features=[c for c in categorical if c in features],
            sample_weight=weights,
        )
        elapsed = time.perf_counter() - started
        fit_times.append(elapsed)
        pred = model.predict(x_val) * validation.area_total.to_numpy()
        candidate[validation_idx] = pred
        artifact = OUTPUT / f"moscow_duplicate_weighted_fold{fold_idx}.cbm"
        model.save_model(str(artifact))
        validation_sig_counts = signature.iloc[validation_idx].value_counts()
        val_repeated = (
            signature.iloc[validation_idx].map(validation_sig_counts).to_numpy() > 1
        )
        medians = {}
        for col in features:
            if col not in categorical:
                numeric = pd.to_numeric(train[col], errors="coerce")
                medians[col] = float(numeric.median()) if numeric.notna().any() else 0.0
        fold_details.append(
            {
                "fold": fold_idx,
                "train_n": len(train),
                "validation_n": len(validation),
                "training_repeated_signature_groups": int((signature_counts > 1).sum()),
                "training_rows_in_repeated_groups": int(
                    signature_counts[signature_counts > 1].sum()
                ),
                "train_weight_mean_after_normalization": float(weights.mean()),
                "train_weight_min": float(weights.min()),
                "train_weight_max": float(weights.max()),
                "validation_rows_with_repeated_signature_within_validation": int(
                    val_repeated.sum()
                ),
                "model_artifact": artifact.name,
                "model_sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
                "fit_seconds": elapsed,
                "numeric_imputation_medians": medians,
            }
        )
        print(f"Moscow fold {fold_idx + 1} finished", flush=True)

    if not np.isfinite(candidate).all():
        raise ValueError("Incomplete OOF predictions")
    actual = data.price.to_numpy()
    summary = {
        "city": CITY,
        "assessment": "same three development H3 res6 OOF folds; no confirmation data opened",
        "signature": "normalized exact address + floor + rooms + area rounded to 0.1; does not assert physical identity",
        "weight_rule": "within each training fold only: 1/sqrt(training signature multiplicity), singles weight 1; normalize train-fold mean weight to 1; no rows removed",
        "config": {
            "iterations": ITERATIONS,
            "depth": DEPTH,
            "learning_rate": LEARNING_RATE,
            "loss_function": "MAE",
            "target": "price / area_total",
            "thread_count": THREADS,
            "seed": SEED,
        },
        "feature_columns": features,
        "baseline": regression_metrics(actual, baseline),
        "candidate": regression_metrics(actual, candidate),
        "development_slices": {
            "repeated_signature_rows": {
                "n": int((signature.map(counts).to_numpy() > 1).sum()),
                "baseline": regression_metrics(
                    actual[signature.map(counts).to_numpy() > 1],
                    baseline[signature.map(counts).to_numpy() > 1],
                ),
                "candidate": regression_metrics(
                    actual[signature.map(counts).to_numpy() > 1],
                    candidate[signature.map(counts).to_numpy() > 1],
                ),
            },
            "single_or_ineligible_rows": {
                "n": int((signature.map(counts).to_numpy() == 1).sum()),
                "baseline": regression_metrics(
                    actual[signature.map(counts).to_numpy() == 1],
                    baseline[signature.map(counts).to_numpy() == 1],
                ),
                "candidate": regression_metrics(
                    actual[signature.map(counts).to_numpy() == 1],
                    candidate[signature.map(counts).to_numpy() == 1],
                ),
            },
        },
        "paired_candidate_mape_gain_percentage_points": cluster_bootstrap(
            actual, candidate, baseline, group.to_numpy()
        ),
        "fit_seconds_by_fold": fit_times,
        "fold_details": fold_details,
        "baseline_oof_source": str(baseline_path),
        "input_csv_sha256": hashlib.sha256(
            (ROOT / "data/processed/moscow/enriched_listings.csv").read_bytes()
        ).hexdigest(),
        "strict_signature_audit_all_rows": {
            "repeated_signature_groups": len(repeated),
            "rows_in_repeated_groups": int(repeated.sum()),
            "rows_with_missing_signature_parts": int(
                signature.str.startswith("__unique__").sum()
            ),
            "max_group_size": int(repeated.max()) if len(repeated) else 1,
        },
    }
    frame = pd.DataFrame(
        {
            "city": CITY,
            "row_id": data.row_id,
            "source_row_idx": data.source_row_idx,
            "offer_id": data.offer_id,
            "fold": fold_id,
            "h3_res6": group.to_numpy(),
            "y_true": actual,
            "strict_signature_repeated": signature.map(counts).to_numpy() > 1,
            "pred_saved_ppm2_full_context": baseline,
            "pred_duplicate_weighted": candidate,
        }
    )
    frame.to_csv(
        OUTPUT / "moscow_duplicate_weighted_oof.csv.gz", index=False, compression="gzip"
    )
    (OUTPUT / "moscow_duplicate_weighted_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "baseline": summary["baseline"],
                "candidate": summary["candidate"],
                "paired": summary["paired_candidate_mape_gain_percentage_points"],
                "signature_audit": summary["strict_signature_audit_all_rows"],
            },
            ensure_ascii=False,
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
