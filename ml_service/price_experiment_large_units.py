"""Spatial OOF specialist for large apartments, blended into frozen development ensembles."""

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

OUTPUT = ROOT / "thesis/experiments/results/large_units"
ITERATIONS = 900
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


def selected_baseline(city, row_ids):
    if city == "moscow":
        locality = (
            pd.read_csv(
                ROOT
                / "thesis/experiments/results/locality_depth8/moscow_locality_depth8_oof.csv.gz"
            )
            .set_index("row_id")
            .loc[row_ids]
        )
        comps = (
            pd.read_csv(
                ROOT
                / "thesis/experiments/results/comparables/moscow_predictions.csv.gz"
            )
            .set_index("row_id")
            .loc[row_ids]
        )
        return (
            locality.pred_catboost_mae_ppm2_locality.to_numpy()
            + comps.pred_context_comparables.to_numpy()
        ) / 2
    if city == "spb":
        locality = (
            pd.read_csv(
                ROOT
                / "thesis/experiments/results/locality_depth8/spb_locality_depth8_oof.csv.gz"
            )
            .set_index("row_id")
            .loc[row_ids]
        )
        structured = (
            pd.read_csv(
                ROOT
                / "thesis/experiments/results/recheck/spb_structured_challenger_oof.csv.gz"
            )
            .set_index("row_id")
            .loc[row_ids]
        )
        return (
            locality.pred_catboost_mae_ppm2_locality.to_numpy()
            + structured.pred_structured_full_context.to_numpy()
        ) / 2
    text = (
        pd.read_csv(
            ROOT / "thesis/experiments/results/text_features/saratov_predictions.csv.gz"
        )
        .set_index("row_id")
        .loc[row_ids]
    )
    specialists = (
        pd.read_csv(
            ROOT / "thesis/experiments/results/specialists/saratov_predictions.csv.gz"
        )
        .set_index("row_id")
        .loc[row_ids]
    )
    return (
        text.pred_context_text.to_numpy()
        + specialists.pred_context_specialists.to_numpy()
    ) / 2


def run_city(city):
    data = load(city)
    locality = data.address.map(lambda value: parse_address_features(value, city))
    data["address_locality"] = locality.map(lambda value: value[0])
    data["address_scope"] = locality.map(lambda value: value[1])
    large = pd.to_numeric(data.rooms, errors="coerce").fillna(-1).to_numpy() >= 3
    group = groups6(data)
    folds = all_row_folds(group)
    baseline = selected_baseline(city, data.row_id)
    target_folds = (
        pd.read_csv(
            ROOT / "thesis/experiments/results/recheck" / f"{city}_recheck_oof.csv.gz"
        )
        .set_index("row_id")
        .loc[data.row_id]
    )
    fold_id = np.full(len(data), -1)
    for i, (_, val) in enumerate(folds):
        fold_id[val] = i
    if not np.array_equal(target_folds.fold.to_numpy(), fold_id):
        raise ValueError(
            f"{city}: frozen candidate OOF does not match the fixed spatial folds"
        )
    feature_map, base_categories = feature_sets(data)
    features = feature_map["full_context"] + ["address_locality", "address_scope"]
    categorical = list(
        dict.fromkeys(base_categories + ["address_locality", "address_scope"])
    )
    specialist = np.full(len(data), np.nan)
    fit_seconds = []
    fold_manifest = []
    OUTPUT.mkdir(parents=True, exist_ok=True)

    for fold_idx, (train_idx, validation_idx) in enumerate(folds):
        train = data.iloc[train_idx]
        validation = data.iloc[validation_idx]
        train_large = (
            pd.to_numeric(train.rooms, errors="coerce").fillna(-1).to_numpy() >= 3
        )
        validation_large = (
            pd.to_numeric(validation.rooms, errors="coerce").fillna(-1).to_numpy() >= 3
        )
        if set(train.offer_id.astype(str)) & set(validation.offer_id.astype(str)):
            raise ValueError(f"{city} fold {fold_idx}: offer_id crosses H3 blocks")
        tr = train.loc[train_large]
        va = validation.loc[validation_large]
        if len(tr) < 500 or len(va) == 0:
            raise ValueError(f"{city} fold {fold_idx}: too few >=3-room listings")
        x_train, x_val = prep(tr, va, features, categorical)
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
            tr.price.to_numpy() / tr.area_total.to_numpy(),
            cat_features=[c for c in categorical if c in features],
        )
        elapsed = time.perf_counter() - started
        fit_seconds.append(elapsed)
        pred = model.predict(x_val) * va.area_total.to_numpy()
        specialist[validation_idx[validation_large]] = pred
        artifact = OUTPUT / f"{city}_rooms3plus_fold{fold_idx}.cbm"
        model.save_model(str(artifact))
        medians = {}
        for col in features:
            if col not in categorical:
                values = pd.to_numeric(tr[col], errors="coerce")
                medians[col] = float(values.median()) if values.notna().any() else 0.0
        fold_manifest.append(
            {
                "fold": fold_idx,
                "train_row_ids": train.row_id.tolist(),
                "validation_row_ids": validation.row_id.tolist(),
                "validation_h3_res6": sorted(group.iloc[validation_idx].unique()),
                "large_train_n": len(tr),
                "large_validation_n": len(va),
                "artifact": artifact.name,
                "artifact_sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
                "fit_seconds": elapsed,
                "numeric_imputation_medians": medians,
            }
        )

    candidate = baseline.copy()
    candidate[large] = specialist[large]
    actual = data.price.to_numpy()
    summary = {
        "city": city,
        "assessment": "same three development spatial folds; independent confirmation is untouched",
        "selection_baseline": "frozen development top-two blend from accuracy_target/frozen_selection.json",
        "n": len(data),
        "large_unit_rule": "rooms >= 3",
        "large_n": int(large.sum()),
        "features": features,
        "config": {
            "iterations": ITERATIONS,
            "depth": DEPTH,
            "learning_rate": LEARNING_RATE,
            "target": "price / area_total",
            "loss_function": "MAE",
            "thread_count": THREADS,
            "seed": SEED,
        },
        "baseline_overall": metric(actual, baseline),
        "candidate_overall": metric(actual, candidate),
        "baseline_rooms3plus": metric(actual[large], baseline[large]),
        "candidate_rooms3plus": metric(actual[large], candidate[large]),
        "paired_candidate_mape_gain_percentage_points": cluster_bootstrap(
            actual, candidate, baseline, group.to_numpy()
        ),
        "fit_seconds_by_fold": fit_seconds,
        "folds": fold_manifest,
    }
    frame = pd.DataFrame(
        {
            "city": city,
            "row_id": data.row_id,
            "source_row_idx": data.source_row_idx,
            "offer_id": data.offer_id,
            "fold": fold_id,
            "h3_res6": group.to_numpy(),
            "y_true": actual,
            "rooms": data.rooms,
            "rooms3plus": large,
            "pred_frozen_selected_blend": baseline,
            "pred_rooms3plus_specialist_blend": candidate,
            "pred_specialist_raw": specialist,
            "address_locality": data.address_locality,
        }
    )
    frame.to_csv(
        OUTPUT / f"{city}_rooms3plus_oof.csv.gz", index=False, compression="gzip"
    )
    (OUTPUT / f"{city}_rooms3plus_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        city,
        json.dumps(
            {
                k: summary[k]
                for k in (
                    "baseline_overall",
                    "candidate_overall",
                    "baseline_rooms3plus",
                    "candidate_rooms3plus",
                    "paired_candidate_mape_gain_percentage_points",
                )
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    return summary


def main():
    summaries = [run_city(city) for city in CITIES]
    (OUTPUT / "all_cities_rooms3plus_summary.json").write_text(
        json.dumps(summaries, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    rows = []
    for item in summaries:
        for name, key in (
            ("baseline", "baseline_overall"),
            ("rooms3plus_challenger", "candidate_overall"),
        ):
            rows.append({"city": item["city"], "model": name, **item[key]})
    pd.DataFrame(rows).to_csv(OUTPUT / "rooms3plus_metrics.csv", index=False)


if __name__ == "__main__":
    main()
