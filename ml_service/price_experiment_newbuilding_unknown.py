#!/usr/bin/env python3
"""Test whether preserving raw `is_newbuilding` missingness helps Moscow OOF."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
from catboost import CatBoostRegressor
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ml_service.price_experiment import feature_sets, load, prep
from ml_service.price_experiment_recheck import (
    DEPTH,
    FOLDS,
    ITERATIONS,
    LEARNING_RATE,
    SEED,
    THREADS,
    cluster_bootstrap,
)

BASE_RESULTS = ROOT / "thesis/experiments/results/recheck"
OUTPUT = ROOT / "thesis/experiments/results/newbuilding_unknown"
CITY = "moscow"


def _raw_status(value: object) -> tuple[object, str]:
    if value is None or pd.isna(value):
        return None, "unknown"
    if isinstance(value, str):
        low = value.strip().casefold()
        if low in {"", "none", "nan", "null"}:
            return None, "unknown"
        if low in {"true", "1", "yes", "да"}:
            return True, "true"
        if low in {"false", "0", "no", "нет"}:
            return False, "false"
    return bool(value), "true" if bool(value) else "false"


def _metrics(y: np.ndarray, pred: np.ndarray) -> dict:
    y = np.asarray(y, dtype=float)
    pred = np.maximum(np.asarray(pred, dtype=float), 1.0)
    ape = np.abs(pred - y) / y * 100
    signed = (pred - y) / y * 100
    return {
        "n": len(y),
        "MAE": float(mean_absolute_error(y, pred)),
        "RMSE": float(mean_squared_error(y, pred) ** 0.5),
        "MAPE_pct": float(ape.mean()),
        "MedAPE_pct": float(np.median(ape)),
        "P90_APE_pct": float(np.quantile(ape, 0.9)),
        "signed_bias_pct": float(signed.mean()),
        "APE_over_30_pct": float((ape > 30).mean() * 100),
        "within_20pct_pct": float((ape <= 20).mean() * 100),
        "R2": float(r2_score(y, pred)),
    }


def _join_raw_status(data: pd.DataFrame, raw_path: Path) -> dict:
    raw_by_key = {}
    duplicates = []
    with raw_path.open(encoding="utf-8") as source_file:
        for line_num, line in enumerate(source_file, 1):
            if not line.strip():
                continue
            row = json.loads(line)
            key = (
                str(row.get("source") or "yandex").casefold(),
                str(row.get("offer_id") or ""),
            )
            if not key[1]:
                raise ValueError(f"Raw row {line_num} has no offer_id")
            if key in raw_by_key:
                duplicates.append(key)
            raw_by_key[key] = row
    if duplicates:
        raise ValueError(f"Raw source/offer_id keys are not unique: {duplicates[:3]}")

    statuses = []
    raw_values = []
    missing_keys = []
    for row in data.itertuples(index=False):
        key = (str(row.source).casefold(), str(row.offer_id))
        raw = raw_by_key.get(key)
        if raw is None:
            missing_keys.append(key)
            continue
        raw_value, status = _raw_status(raw.get("is_newbuilding"))
        statuses.append((row.row_id, raw_value, status, raw))
        raw_values.append(raw_value)
    if missing_keys:
        raise ValueError(
            f"No raw is_newbuilding match for {len(missing_keys)} model rows; first={missing_keys[:3]}"
        )
    if len(statuses) != len(data):
        raise ValueError(f"Raw join row count mismatch: {len(statuses)} != {len(data)}")

    lookup = {row_id: (value, status, raw) for row_id, value, status, raw in statuses}
    result = data.copy()
    result["raw_is_newbuilding"] = result.row_id.map(lambda row_id: lookup[row_id][0])
    result["is_newbuilding_status"] = result.row_id.map(
        lambda row_id: lookup[row_id][1]
    )
    # Processed legacy schema coerced unknown to zero; confirm this is the state tested.
    processed = pd.to_numeric(result["is_newbuilding"], errors="coerce")
    raw_numeric = result["is_newbuilding_status"].map(
        {"true": 1.0, "false": 0.0, "unknown": 0.0}
    )
    if not np.array_equal(processed.fillna(-999).to_numpy(), raw_numeric.to_numpy()):
        raise ValueError(
            "Processed is_newbuilding differs from expected legacy unknown->false coercion"
        )
    return result


def run() -> dict:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    data = _join_raw_status(load(CITY), ROOT / "data/raw" / CITY / "details.jsonl")
    baseline_path = BASE_RESULTS / f"{CITY}_recheck_oof.csv.gz"
    manifest_path = BASE_RESULTS / f"{CITY}_recheck_split_manifest.json"
    base = pd.read_csv(baseline_path, low_memory=False)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    if not data.row_id.is_unique or not base.row_id.is_unique:
        raise ValueError("row_id must be unique in both processed and baseline frames")
    data_ids = set(data.row_id.astype(str))
    base_ids = set(base.row_id.astype(str))
    if data_ids != base_ids:
        raise ValueError(
            f"Frozen baseline rows differ: data={len(data_ids)}, baseline={len(base_ids)}"
        )
    by_id = data.set_index(data.row_id.astype(str), drop=False)
    aligned = by_id.loc[base.row_id.astype(str)]
    if not np.array_equal(
        aligned.source_row_idx.to_numpy(int), base.source_row_idx.to_numpy(int)
    ):
        raise ValueError("source_row_idx mismatch against archived OOF")
    if not np.array_equal(
        aligned.offer_id.astype(str).to_numpy(), base.offer_id.astype(str).to_numpy()
    ):
        raise ValueError("offer_id mismatch against archived OOF")
    if not np.allclose(
        aligned.price.to_numpy(float), base.y_true.to_numpy(float), rtol=0, atol=0.01
    ):
        raise ValueError("Target prices mismatch against archived OOF")

    folds = manifest["folds"]
    if len(folds) != FOLDS:
        raise ValueError(f"Expected {FOLDS} frozen folds, found {len(folds)}")
    for fold in folds:
        fold_idx = int(fold["fold"])
        val_ids = set(map(str, fold["validation_row_ids"]))
        train_ids = set(map(str, fold["train_row_ids"]))
        base_fold_ids = set(base.loc[base.fold == fold_idx, "row_id"].astype(str))
        if val_ids != base_fold_ids:
            raise ValueError(
                f"Fold {fold_idx}: manifest validation IDs do not match archived OOF"
            )
        if train_ids & val_ids or train_ids | val_ids != data_ids:
            raise ValueError(
                f"Fold {fold_idx}: manifest train/validation partition is invalid"
            )

    feature_map, base_categories = feature_sets(data)
    features = list(feature_map["full_context"]) + ["is_newbuilding_status"]
    categories = list(
        dict.fromkeys(
            [c for c in base_categories if c in features] + ["is_newbuilding_status"]
        )
    )
    challenger = {}
    fold_info = []

    print(
        f"[start] Moscow: {len(data):,} rows, raw-status join exact, "
        f"status_counts={data.is_newbuilding_status.value_counts().to_dict()}, "
        f"folds={FOLDS}, iterations={ITERATIONS}, depth={DEPTH}, threads={THREADS}",
        flush=True,
    )
    for fold in folds:
        fold_idx = int(fold["fold"])
        train_ids = set(map(str, fold["train_row_ids"]))
        val_ids = set(map(str, fold["validation_row_ids"]))
        train = data[data.row_id.astype(str).isin(train_ids)].copy()
        valid = data[data.row_id.astype(str).isin(val_ids)].copy()
        if len(train) != len(train_ids) or len(valid) != len(val_ids):
            raise ValueError(
                f"Fold {fold_idx}: train/validation row count does not match manifest"
            )
        x_train, x_valid = prep(train, valid, features, categories)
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
        model.fit(x_train, train._ppm_target.to_numpy(), cat_features=categories)
        elapsed = time.perf_counter() - started
        pred_price = model.predict(x_valid) * valid.area_total.to_numpy(float)
        for row_id, pred in zip(valid.row_id.astype(str), pred_price):
            if row_id in challenger:
                raise ValueError(f"Duplicate validation prediction for row_id={row_id}")
            challenger[row_id] = float(pred)
        model_path = OUTPUT / f"moscow_newbuilding_unknown_fold{fold_idx}.cbm"
        model.save_model(str(model_path))
        fold_info.append(
            {
                "fold": fold_idx,
                "n_train": len(train),
                "n_validation": len(valid),
                "validation_h3_res6": fold["validation_h3_res6"],
                "fit_seconds": elapsed,
                "checkpoint": str(model_path.relative_to(ROOT)),
            }
        )
        print(
            f"[moscow] fold {fold_idx + 1}/{FOLDS} done in {elapsed:.1f}s", flush=True
        )

    if set(challenger) != data_ids:
        raise ValueError(
            "Challenger predictions do not cover every frozen row exactly once"
        )

    paired = base[
        [
            "city",
            "row_id",
            "source_row_idx",
            "offer_id",
            "fold",
            "h3_res6",
            "y_true",
            "pred_ppm2_full_context",
        ]
    ].copy()
    paired["newbuilding_status"] = paired.row_id.astype(str).map(
        by_id.is_newbuilding_status
    )
    paired["raw_is_newbuilding"] = paired.row_id.astype(str).map(
        by_id.raw_is_newbuilding
    )
    paired["pred_newbuilding_unknown"] = paired.row_id.astype(str).map(challenger)
    if paired.pred_newbuilding_unknown.isna().any():
        raise ValueError("Missing challenger predictions after exact row_id pairing")
    y = paired.y_true.to_numpy(float)
    baseline_pred = paired.pred_ppm2_full_context.to_numpy(float)
    new_pred = paired.pred_newbuilding_unknown.to_numpy(float)
    paired_result = {
        "baseline_full_context": _metrics(y, baseline_pred),
        "newbuilding_status_challenger": _metrics(y, new_pred),
        "h3_res6_cluster_bootstrap_gain_pp": cluster_bootstrap(
            y, new_pred, baseline_pred, paired.h3_res6.astype(str).to_numpy()
        ),
    }
    by_status = {}
    for status, rows in paired.groupby("newbuilding_status", observed=True):
        by_status[str(status)] = {
            "n": len(rows),
            "baseline": _metrics(rows.y_true, rows.pred_ppm2_full_context),
            "challenger": _metrics(rows.y_true, rows.pred_newbuilding_unknown),
        }
    out_oof = OUTPUT / "moscow_newbuilding_unknown_oof.csv.gz"
    paired.to_csv(out_oof, index=False, compression="gzip")
    summary = {
        "city": CITY,
        "experiment": "full_context plus raw three-state is_newbuilding categorical",
        "assessment": "paired all-row spatial OOF on archived folds; not independent holdout",
        "raw_join": {
            "key": ["city", "source", "offer_id"],
            "source_offer_id_unique": True,
            "matched_model_rows": len(data),
            "source_row_idx_and_offer_id_verified_against_baseline": True,
            "price_verified_against_baseline": True,
            "raw_status_counts": data.is_newbuilding_status.value_counts().to_dict(),
            "processed_unknown_was_zero": True,
        },
        "baseline_oof_source": str(baseline_path.relative_to(ROOT)),
        "split_manifest_source": str(manifest_path.relative_to(ROOT)),
        "model_config": {
            "iterations": ITERATIONS,
            "depth": DEPTH,
            "learning_rate": LEARNING_RATE,
            "loss_function": "MAE",
            "thread_count": THREADS,
            "seed": SEED,
            "fold_count": FOLDS,
        },
        "added_feature": {
            "name": "is_newbuilding_status",
            "levels": ["unknown", "false", "true"],
            "derived_from": "raw details is_newbuilding before processed null-to-zero coercion",
        },
        "paired_metrics": paired_result,
        "metrics_by_raw_status": by_status,
        "folds": fold_info,
        "oof_artifact": str(out_oof.relative_to(ROOT)),
    }
    summary_path = OUTPUT / "moscow_newbuilding_unknown_summary.json"
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    report_lines = [
        "# Moscow: preserve raw `is_newbuilding` unknown state",
        "",
        "The challenger adds only a three-state categorical derived from raw JSONL (`unknown` / `false` / `true`) to `ppm2_full_context`. The stored archived baseline OOF is used for pairing and is not retrained.",
        "",
        f"- Exact raw join and frozen OOF checks: {len(data):,} rows, source/offer_id; row_id, source_row_idx, offer_id, target price and fold assignment verified.",
        f"- Raw status counts after the same model filters: `{json.dumps(summary['raw_join']['raw_status_counts'], ensure_ascii=False)}`.",
        f"- Baseline MAPE: {paired_result['baseline_full_context']['MAPE_pct']:.4f}%; challenger: {paired_result['newbuilding_status_challenger']['MAPE_pct']:.4f}%; gain (baseline minus challenger): {paired_result['h3_res6_cluster_bootstrap_gain_pp']['candidate_mape_gain_percentage_points']:+.4f} pp.",
        f"- H3 res6 paired cluster bootstrap 95% CI: `{paired_result['h3_res6_cluster_bootstrap_gain_pp']['h3_res6_cluster_bootstrap_95_ci']}` pp.",
        "",
        "## Metrics by raw three-state value",
        "",
        "| Raw state | n | Baseline MAPE | Challenger MAPE | Δ MAPE | Baseline bias | Challenger bias |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for status, values in by_status.items():
        b, c = values["baseline"], values["challenger"]
        report_lines.append(
            f"| {status} | {values['n']:,} | {b['MAPE_pct']:.2f}% | {c['MAPE_pct']:.2f}% | {c['MAPE_pct'] - b['MAPE_pct']:+.2f} pp | {b['signed_bias_pct']:+.2f}% | {c['signed_bias_pct']:+.2f}% |"
        )
    report_lines += ["", "## Fold training", ""]
    report_lines += [
        f"- Fold {f['fold']}: train {f['n_train']:,}, validation {f['n_validation']:,}, fit {f['fit_seconds']:.1f}s; checkpoint `{f['checkpoint']}`."
        for f in fold_info
    ]
    report_lines += [
        "",
        "This is repeated spatial OOF on the same saved snapshot, not an independent time holdout.",
        "",
    ]
    (OUTPUT / "report.md").write_text("\n".join(report_lines), encoding="utf-8")
    print(f"[done] wrote {summary_path.relative_to(ROOT)}", flush=True)
    return summary


if __name__ == "__main__":
    run()
