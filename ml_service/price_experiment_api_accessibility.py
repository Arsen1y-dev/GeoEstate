"""Check whether multiscale POI accessibility improves the API-compatible raw model.

Uses only latitude/longitude plus the existing raw/full/no-context feature set.
It is a repeated three-fold spatial development assessment, not confirmation.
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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ml_service.price_experiment import ROOT, feature_sets, groups6, load, prep
from ml_service.price_experiment_confirm import load_split
from ml_service.price_experiment_multiscale_poi import LAYERS, RADII_M, accessibility
from ml_service.price_experiment_recheck import (
    DEPTH,
    ITERATIONS,
    LEARNING_RATE,
    SEED,
    all_row_folds,
    cluster_bootstrap,
    metric,
)

CITY = "moscow"
OUTPUT = ROOT / "thesis" / "experiments" / "results" / "api_accessibility"
BASELINE_OOF = ROOT / "thesis" / "experiments" / "results" / "recheck" / "moscow_recheck_oof.csv.gz"


def _validate_reference(data: pd.DataFrame, reference: pd.DataFrame, folds) -> None:
    required = {"row_id", "fold", "h3_res6", "y_true", "pred_raw_full_no_context"}
    missing = required - set(reference.columns)
    if missing:
        raise ValueError(f"Reference OOF missing columns: {sorted(missing)}")
    if reference.row_id.duplicated().any():
        raise ValueError("Reference OOF row_id is not unique")
    reference = reference.set_index("row_id").loc[data.row_id]
    if not np.allclose(reference.y_true.to_numpy(float), data.price.to_numpy(float), rtol=0, atol=0.01):
        raise ValueError("Raw reference y_true does not match loaded raw price target")
    groups = groups6(data)
    for fold, (_, validation_idx) in enumerate(folds):
        if not (reference.fold.to_numpy()[validation_idx] == fold).all():
            raise ValueError(f"Baseline fold assignment differs at fold {fold}")
        if not (reference.h3_res6.to_numpy()[validation_idx] == groups.to_numpy()[validation_idx]).all():
            raise ValueError(f"Baseline H3 membership differs at fold {fold}")


def _fold_contract(data: pd.DataFrame, features: list[str], categories: list[str], fold: int,
                   train_idx: np.ndarray, validation_idx: np.ndarray) -> dict:
    train = data.iloc[train_idx]
    medians = {}
    for column in features:
        if column in categories:
            continue
        values = pd.to_numeric(train[column], errors="coerce")
        medians[column] = float(values.median()) if values.notna().any() else 0.0
    return {
        "fold": fold,
        "train_rows": len(train_idx),
        "validation_rows": len(validation_idx),
        "train_h3_res6_count": int(groups6(train).nunique()),
        "validation_h3_res6": sorted(groups6(data.iloc[validation_idx]).unique().tolist()),
        "numeric_imputation_medians_train_only": medians,
    }


def _detailed_metric(y: np.ndarray, prediction: np.ndarray) -> dict:
    result = metric(y, prediction)
    relative = (np.asarray(prediction, dtype=float) - np.asarray(y, dtype=float)) / np.asarray(y, dtype=float)
    result["APE_p90_pct"] = float(np.quantile(np.abs(relative), 0.9) * 100)
    result["signed_bias_pct"] = float(np.mean(relative) * 100)
    return result


def run() -> dict:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    data = load(CITY)
    groups = groups6(data)
    folds = all_row_folds(groups)
    reference = pd.read_csv(BASELINE_OOF)
    _validate_reference(data, reference, folds)
    reference = reference.set_index("row_id").loc[data.row_id].reset_index()

    extra, hashes = accessibility(data, CITY)
    if not extra.columns.tolist():
        raise RuntimeError("No multiscale POI accessibility columns were generated")
    features_by_set, categories = feature_sets(data)
    base_features = features_by_set["full"]
    features = list(dict.fromkeys(base_features + extra.columns.tolist()))
    categories = [column for column in categories if column in features]
    data = data.join(extra)

    raw_features_from_reference = json.loads(
        (ROOT / "thesis" / "experiments" / "results" / "recheck" / "moscow_ppm2_full_vs_raw_full_summary.json").read_text()
    )["candidate"]["features"]
    if base_features != raw_features_from_reference:
        raise ValueError("Current full feature set differs from saved raw_full_no_context contract")

    y = data.price.to_numpy(float)
    baseline = reference.pred_raw_full_no_context.to_numpy(float)
    predictions = np.full(len(data), np.nan)
    fold_contracts = []
    fold_fit_seconds = []
    previous_summary_path = OUTPUT / "moscow_api_accessibility_summary.json"
    previous_fit_seconds = []
    if previous_summary_path.exists():
        try:
            previous_fit_seconds = json.loads(previous_summary_path.read_text()).get("fold_fit_seconds", [])
        except json.JSONDecodeError:
            previous_fit_seconds = []
    fingerprint = hashlib.sha256(
        pd.util.hash_pandas_object(data[features + ["row_id", "price"]], index=False).to_numpy().tobytes()
        + json.dumps(hashes, sort_keys=True).encode()
        + json.dumps({"features": features, "model": [ITERATIONS, DEPTH, LEARNING_RATE, SEED]}, sort_keys=True).encode()
    ).hexdigest()

    for fold, (train_idx, validation_idx) in enumerate(folds):
        train = data.iloc[train_idx]
        validation = data.iloc[validation_idx]
        model_path = OUTPUT / f"moscow_raw_full_api_accessibility_fold{fold}.cbm"
        prediction_path = OUTPUT / f"moscow_raw_full_api_accessibility_fold{fold}.npz"
        if prediction_path.exists() and model_path.exists():
            with np.load(prediction_path) as saved:
                np.testing.assert_array_equal(saved["validation_indices"], validation_idx)
                pred = saved["prediction"]
            model = CatBoostRegressor()
            model.load_model(str(model_path))
            elapsed = None
        else:
            x_train, x_val = prep(train, validation, features, categories)
            model = CatBoostRegressor(
                iterations=ITERATIONS,
                depth=DEPTH,
                learning_rate=LEARNING_RATE,
                loss_function="MAE",
                thread_count=5,
                random_seed=SEED,
                verbose=False,
                allow_writing_files=False,
            )
            started = time.perf_counter()
            model.fit(x_train, train.price.to_numpy(float), cat_features=categories)
            elapsed = time.perf_counter() - started
            pred = model.predict(x_val)
            model.save_model(str(model_path))
            tmp_path = prediction_path.with_suffix(".tmp.npz")
            np.savez(tmp_path, validation_indices=validation_idx, prediction=pred)
            tmp_path.replace(prediction_path)
        predictions[validation_idx] = pred
        fold_fit_seconds.append(
            elapsed if elapsed is not None else (previous_fit_seconds[fold] if fold < len(previous_fit_seconds) else None)
        )
        fold_contracts.append(_fold_contract(data, features, categories, fold, train_idx, validation_idx))
        print(
            f"Moscow fold {fold + 1}/3: baseline MAPE="
            f"{_detailed_metric(y[validation_idx], baseline[validation_idx])['MAPE_pct']:.3f}% ; candidate="
            f"{_detailed_metric(y[validation_idx], pred)['MAPE_pct']:.3f}% ; fit_s={elapsed}",
            flush=True,
        )

    if not np.isfinite(predictions).all():
        raise RuntimeError("Incomplete OOF prediction vector")
    summary = {
        "city": CITY,
        "assessment": "repeated fixed three spatial development folds; no confirmation data used",
        "baseline_source": str(BASELINE_OOF.relative_to(ROOT)),
        "baseline_model": {
            "name": "raw_full_no_context",
            "target": "price",
            "configuration": {"iterations": ITERATIONS, "depth": DEPTH, "learning_rate": LEARNING_RATE,
                              "loss_function": "MAE", "thread_count": 5, "seed": SEED},
            "metrics": _detailed_metric(y, baseline),
        },
        "candidate": {
            "name": "raw_full_no_context_plus_multiscale_accessibility",
            "target": "price",
            "configuration": {"iterations": ITERATIONS, "depth": DEPTH, "learning_rate": LEARNING_RATE,
                              "loss_function": "MAE", "thread_count": 5, "seed": SEED},
            "metrics": _detailed_metric(y, predictions),
            "equal_blend_with_baseline": _detailed_metric(y, (predictions + baseline) / 2),
        },
        "paired_candidate_vs_baseline": cluster_bootstrap(
            y, predictions, baseline, groups.astype(str).to_numpy()
        ),
        "features": features,
        "features_added": extra.columns.tolist(),
        "baseline_feature_contract_matches": True,
        "api_coordinate_coverage_pct": float(data[["latitude", "longitude"]].notna().all(axis=1).mean() * 100),
        "feature_nonmissing_pct": {column: float(extra[column].notna().mean() * 100) for column in extra},
        "api_accessibility_assessment": {
            "request_inputs": ["latitude", "longitude"],
            "request_input_fields_exist": True,
            "coordinates_have_schema_defaults": True,
            "accurate_listing_coordinates_required_for_valid_accessibility": True,
            "multiscale_metrics_currently_computed_by_api": False,
            "derivation": "local OSM point layers, counts within 350/2500/5000m and fifth-nearest POI distance",
            "layers": list(LAYERS),
            "radii_m": list(RADII_M),
        },
        "poi_input_sha256": hashes,
        "input_csv_sha256": hashlib.sha256((ROOT / "data/processed/moscow/enriched_listings.csv").read_bytes()).hexdigest(),
        "feature_fingerprint": fingerprint,
        "fold_fit_seconds": fold_fit_seconds,
        "fold_contracts": fold_contracts,
    }
    output = reference[["city", "row_id", "source_row_idx", "offer_id", "fold", "h3_res6", "y_true"]].copy()
    output["pred_raw_full_no_context"] = baseline
    output["pred_raw_full_api_accessibility"] = predictions
    for column in extra.columns:
        output[column] = extra[column].to_numpy()
    output.to_csv(OUTPUT / "moscow_api_accessibility_oof.csv.gz", index=False, compression="gzip")
    (OUTPUT / "moscow_api_accessibility_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    (OUTPUT / "moscow_api_accessibility_contract.json").write_text(json.dumps({
        "features": features,
        "categorical_features": categories,
        "base_feature_set": "feature_sets(data)['full'] exactly matched to saved raw_full_no_context feature contract",
        "added_features": extra.columns.tolist(),
        "model": summary["candidate"]["configuration"],
        "training_only_imputation": True,
        "folds": fold_contracts,
        "poi_input_sha256": hashes,
        "feature_fingerprint": fingerprint,
    }, indent=2) + "\n")
    readme = [
        "# Moscow API accessibility experiment",
        "",
        "Repeated fixed three-fold H3 res6 OOF comparison on saved development rows. The baseline is the archived `raw_full_no_context` prediction, not a retrained or production model. The candidate uses the exact same raw-price target, `feature_sets(data)['full']`, 900/depth7/lr0.04/MAE configuration, and adds only multiscale accessibility features derived from API latitude/longitude and frozen local OSM point layers. No confirmation data was read.",
        "",
        f"- Baseline metrics: MAPE {summary['baseline_model']['metrics']['MAPE_pct']:.3f}%, MAE ₽{summary['baseline_model']['metrics']['MAE']:,.0f}, RMSE ₽{summary['baseline_model']['metrics']['RMSE']:,.0f}, p90 APE {summary['baseline_model']['metrics']['APE_p90_pct']:.2f}%, bias {summary['baseline_model']['metrics']['signed_bias_pct']:+.2f}%, within ±20% {summary['baseline_model']['metrics']['within_20pct_pct']:.2f}%.",
        f"- Candidate metrics: MAPE {summary['candidate']['metrics']['MAPE_pct']:.3f}%, MAE ₽{summary['candidate']['metrics']['MAE']:,.0f}, RMSE ₽{summary['candidate']['metrics']['RMSE']:,.0f}, p90 APE {summary['candidate']['metrics']['APE_p90_pct']:.2f}%, bias {summary['candidate']['metrics']['signed_bias_pct']:+.2f}%, within ±20% {summary['candidate']['metrics']['within_20pct_pct']:.2f}%.",
        f"- Paired MAPE gain (positive means candidate improves): {summary['paired_candidate_vs_baseline']['candidate_mape_gain_percentage_points']:+.3f} pp",
        f"- H3 res6 cluster bootstrap 95% CI: [{summary['paired_candidate_vs_baseline']['h3_res6_cluster_bootstrap_95_ci'][0]:+.3f}, {summary['paired_candidate_vs_baseline']['h3_res6_cluster_bootstrap_95_ci'][1]:+.3f}] pp",
        "",
        "## API availability",
        "",
        f"The API request schema has `latitude` and `longitude`; both are present for {summary['api_coordinate_coverage_pct']:.1f}% of this development sample. API inference already loads the same city OSM layers, and computes its existing 1 km POI counts/distances, but does not compute this experiment's 350/2500/5000 m count radii or fifth-nearest distances. The schema also supplies default coordinates when callers omit them, so useful accessibility values require accurate listing coordinates rather than those defaults. These features are derivable from coordinates and OSM layers after adding equivalent feature computation; this experiment does not change API code.",
        "",
        "Added features: " + ", ".join(extra.columns.tolist()) + ".",
        "",
        "Artifacts: `moscow_api_accessibility_oof.csv.gz` includes row IDs, folds, H3, actual/raw baseline and candidate prices, and the added features; `moscow_api_accessibility_summary.json` records metrics and hashes; `moscow_api_accessibility_contract.json` records fields, fold medians, config and input hashes. This is a repeat development assessment, not an independent holdout.",
    ]
    (OUTPUT / "README.md").write_text("\n".join(readme) + "\n", encoding="utf-8")
    print(json.dumps({
        "baseline": summary["baseline_model"]["metrics"],
        "candidate": summary["candidate"]["metrics"],
        "paired": summary["paired_candidate_vs_baseline"],
        "features_added": summary["features_added"],
        "fold_fit_seconds": fold_fit_seconds,
    }, indent=2), flush=True)
    return summary


def run_confirmation() -> dict:
    """Evaluate the frozen raw baseline/candidate pair on Moscow's fixed split."""
    OUTPUT.mkdir(parents=True, exist_ok=True)
    manifest_path = ROOT / "thesis" / "experiments" / "results" / "accuracy_target" / "confirmation_split.json"
    manifest = json.loads(manifest_path.read_text())
    spec = manifest["cities"][CITY]
    train, validation, validation_groups = load_split(CITY, spec)
    if len(validation) != 16_605 or len(train) != 66_418:
        raise ValueError(f"Unexpected frozen split sizes: train={len(train)}, validation={len(validation)}")

    train_extra, train_hashes = accessibility(train, CITY)
    validation_extra, validation_hashes = accessibility(validation, CITY)
    if train_hashes != validation_hashes:
        raise ValueError("Training and validation accessibility use different OSM snapshots")
    fields, categories = feature_sets(train)
    base_features = fields["full"]
    if len(base_features) != 63:
        raise ValueError(f"Expected 63 raw baseline fields, found {len(base_features)}")
    features = list(dict.fromkeys(base_features + train_extra.columns.tolist()))
    categories = [column for column in categories if column in features]
    train_model_data = train.join(train_extra)
    validation_model_data = validation.join(validation_extra)

    # Freeze: both models use identical target, folds, optimizer, seed, and budget;
    # only the candidate appends the predeclared 20 multiscale accessibility fields.
    config = {
        "target": "price",
        "iterations": ITERATIONS,
        "depth": DEPTH,
        "learning_rate": LEARNING_RATE,
        "loss_function": "MAE",
        "thread_count": 5,
        "seed": SEED,
    }
    y = validation.price.to_numpy(float)
    group_values = validation_groups.astype(str).to_numpy()
    model_outputs = {}
    predictions = {}
    timings = {}
    feature_specs = {
        "baseline": base_features,
        "accessibility": features,
    }
    for label, model_features in feature_specs.items():
        x_train, x_validation = prep(
            train_model_data, validation_model_data, model_features, categories
        )
        fitted = CatBoostRegressor(
            iterations=ITERATIONS,
            depth=DEPTH,
            learning_rate=LEARNING_RATE,
            loss_function="MAE",
            thread_count=5,
            random_seed=SEED,
            verbose=False,
            allow_writing_files=False,
        )
        started = time.perf_counter()
        fitted.fit(x_train, train.price.to_numpy(float), cat_features=categories)
        timings[label] = time.perf_counter() - started
        prediction = fitted.predict(x_validation)
        predictions[label] = prediction
        model_path = OUTPUT / f"moscow_confirmation_raw_{label}.cbm"
        fitted.save_model(str(model_path))
        model_outputs[label] = {
            "artifact": model_path.name,
            "sha256": hashlib.sha256(model_path.read_bytes()).hexdigest(),
            "feature_count": len(model_features),
            "features": model_features,
        }
        print(f"Moscow confirmation {label}: MAPE={_detailed_metric(y, prediction)['MAPE_pct']:.3f}%", flush=True)

    baseline_prediction = predictions["baseline"]
    candidate_prediction = predictions["accessibility"]
    summary = {
        "city": CITY,
        "assessment": "frozen paired evaluation on existing second spatial split; no selection on validation prices",
        "split_source": "thesis/experiments/results/accuracy_target/confirmation_split.json",
        "split_target_mape_pct": manifest.get("target_pooled_mape_pct"),
        "training_rows": len(train),
        "validation_rows": len(validation),
        "validation_h3_res6_count": int(validation_groups.nunique()),
        "input_csv_sha256": spec["data_sha256"],
        "poi_input_sha256": train_hashes,
        "frozen_from_development": {
            "candidate_name": "raw_full_no_context_plus_multiscale_accessibility",
            "development_candidate_mape_pct": 17.811522927847957,
            "development_baseline_mape_pct": 18.97867479034666,
            "features_added": train_extra.columns.tolist(),
            "configuration": config,
        },
        "models": model_outputs,
        "baseline_metrics": _detailed_metric(y, baseline_prediction),
        "candidate_metrics": _detailed_metric(y, candidate_prediction),
        "paired_candidate_vs_baseline": cluster_bootstrap(
            y, candidate_prediction, baseline_prediction, group_values
        ),
        "fit_seconds": timings,
        "train_only_imputation": True,
    }
    output = pd.DataFrame({
        "city": CITY,
        "row_id": validation.index.astype(str),
        "offer_id": validation.offer_id.astype(str).to_numpy(),
        "h3_res6": group_values,
        "y_true": y,
        "pred_raw_full_no_context": baseline_prediction,
        "pred_raw_full_api_accessibility": candidate_prediction,
    })
    for column in validation_extra.columns:
        output[column] = validation_extra[column].to_numpy()
    output.to_csv(OUTPUT / "moscow_api_accessibility_confirmation_oof.csv.gz", index=False, compression="gzip")
    (OUTPUT / "moscow_api_accessibility_confirmation_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    (OUTPUT / "moscow_api_accessibility_confirmation_contract.json").write_text(json.dumps({
        "split_spec": {key: value for key, value in spec.items() if key != "validation_h3_res6"},
        "configuration": config,
        "feature_sets": model_outputs,
        "categorical_features": categories,
        "train_only_numeric_imputation": True,
        "poi_input_sha256": train_hashes,
        "artifacts": [
            "moscow_api_accessibility_confirmation_oof.csv.gz",
            "moscow_api_accessibility_confirmation_summary.json",
        ],
    }, indent=2) + "\n")
    readme = [
        "# Frozen Moscow accessibility confirmation",
        "",
        "A predeclared paired check on the existing second spatial split (66,418 training rows; 16,605 validation rows). The candidate definition and hyperparameters were frozen from the three-fold development result before fitting these models. Validation prices were used only to calculate final metrics and the paired interval; no candidate, feature, or hyperparameter selection was done on this split. This is a second spatial split of the same snapshot, not a new-date or new-source evaluation.",
        "",
        f"- Raw 63-feature baseline MAPE: {summary['baseline_metrics']['MAPE_pct']:.3f}%",
        f"- Raw baseline MAE: ₽{summary['baseline_metrics']['MAE']:,.0f}; RMSE: ₽{summary['baseline_metrics']['RMSE']:,.0f}; p90 APE: {summary['baseline_metrics']['APE_p90_pct']:.2f}%; within ±20%: {summary['baseline_metrics']['within_20pct_pct']:.2f}%.",
        f"- Raw + 20 accessibility candidate MAPE: {summary['candidate_metrics']['MAPE_pct']:.3f}%",
        f"- Candidate MAE: ₽{summary['candidate_metrics']['MAE']:,.0f}; RMSE: ₽{summary['candidate_metrics']['RMSE']:,.0f}; p90 APE: {summary['candidate_metrics']['APE_p90_pct']:.2f}%; within ±20%: {summary['candidate_metrics']['within_20pct_pct']:.2f}%.",
        f"- Paired MAPE gain (positive means candidate improves): {summary['paired_candidate_vs_baseline']['candidate_mape_gain_percentage_points']:+.3f} pp; H3 res6 95% CI [{summary['paired_candidate_vs_baseline']['h3_res6_cluster_bootstrap_95_ci'][0]:+.3f}, {summary['paired_candidate_vs_baseline']['h3_res6_cluster_bootstrap_95_ci'][1]:+.3f}] pp.",
        "",
        "Both models use raw `price` target, the same fixed training rows, train-only numeric imputation, 900 iterations, depth 7, learning rate 0.04, MAE, seed 314159, and five threads. The only difference is the candidate's 20 multiscale features computed from the same five city OSM layers and coordinates. No API or production artifacts were modified.",
        "",
        "Prediction CSV, summaries, model contracts, and two fitted CatBoost files are stored beside this README.",
    ]
    (OUTPUT / "confirmation_README.md").write_text("\n".join(readme) + "\n", encoding="utf-8")
    print(json.dumps({
        "baseline_metrics": summary["baseline_metrics"],
        "candidate_metrics": summary["candidate_metrics"],
        "paired": summary["paired_candidate_vs_baseline"],
        "fit_seconds": timings,
    }, indent=2), flush=True)
    return summary


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirmation", action="store_true", help="Run the frozen Moscow spatial confirmation split")
    args = parser.parse_args()
    run_confirmation() if args.confirmation else run()
