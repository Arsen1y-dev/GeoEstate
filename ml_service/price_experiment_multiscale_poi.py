"""Test additional OpenStreetMap accessibility features on fixed spatial folds."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
from catboost import CatBoostRegressor
from scipy.spatial import cKDTree

from ml_service.price_experiment import CITIES, ROOT, feature_sets, groups6, load, prep
from ml_service.price_experiment_confirm import add_locality, load_split
from ml_service.price_experiment_locality_depth8 import (
    DEPTH,
    ITERATIONS,
    LEARNING_RATE,
    metric,
)
from ml_service.price_experiment_recheck import SEED, all_row_folds, cluster_bootstrap

RESULTS = ROOT / "thesis" / "experiments" / "results"
OUTPUT = RESULTS / "multiscale_poi"
DEFAULT_POI_DIR = ROOT / "data" / "geo_osm"
LOCALITY = ["address_locality", "address_scope"]
LAYERS = ("metro", "schools", "parks", "malls", "healthcare")
RADII_M = (350, 2500, 5000)


def accessibility(
    data: pd.DataFrame, city: str, poi_dir=DEFAULT_POI_DIR
) -> tuple[pd.DataFrame, dict[str, str]]:
    extra = {}
    hashes = {}
    for kind in LAYERS:
        path = poi_dir / f"{city}_{kind}.csv"
        if not path.is_file():
            continue
        poi = pd.read_csv(path, usecols=["lat", "lon"]).dropna().drop_duplicates()
        if len(poi) < 5:
            continue
        hashes[kind] = hashlib.sha256(path.read_bytes()).hexdigest()
        scale = np.array([111_320, 111_320 * np.cos(np.deg2rad(poi.lat.median()))])
        tree = cKDTree(poi[["lat", "lon"]].to_numpy() * scale)
        coordinates = data[["latitude", "longitude"]].to_numpy() * scale
        valid = np.isfinite(coordinates).all(axis=1)
        counts = {
            f"osm_{kind}_count_{radius}m": tree.query_ball_point(
                coordinates[valid], radius, return_length=True
            )
            for radius in RADII_M
        }
        counts[f"osm_{kind}_fifth_m"] = tree.query(coordinates[valid], k=[5])[0].ravel()
        for name, values in counts.items():
            column = np.full(len(data), np.nan)
            column[valid] = values
            extra[name] = column
    return pd.DataFrame(extra, index=data.index), hashes


def fit(train, validation, features, categorical):
    x_train, x_val = prep(train, validation, features, categorical)
    model = CatBoostRegressor(
        iterations=ITERATIONS,
        depth=DEPTH,
        learning_rate=LEARNING_RATE,
        loss_function="MAE",
        random_seed=SEED,
        thread_count=3,
        verbose=False,
        allow_writing_files=False,
    )
    model.fit(x_train, train.price / train.area_total, cat_features=categorical)
    return model.predict(x_val) * validation.area_total.to_numpy(), model


def run_city(city: str, output=OUTPUT, poi_dir=DEFAULT_POI_DIR) -> None:
    data = add_locality(load(city), city)
    groups = groups6(data)
    folds = all_row_folds(groups)
    path = RESULTS / "locality_depth8" / f"{city}_locality_depth8_oof.csv.gz"
    reference = pd.read_csv(path).set_index("row_id").loc[data.row_id]
    actual = data.price.to_numpy()
    if not reference.index.is_unique or not np.allclose(
        reference.y_true, actual, rtol=0, atol=0.01
    ):
        raise ValueError(f"{city}: reference predictions are misaligned")
    extra, hashes = accessibility(data, city, poi_dir)
    fields, categorical = feature_sets(data)
    features = fields["full_context"] + LOCALITY + extra.columns.tolist()
    categorical = list(dict.fromkeys(categorical + LOCALITY))
    data = data.join(extra)
    baseline = reference.pred_catboost_mae_ppm2_locality.to_numpy()
    prediction = np.full(len(data), np.nan)
    fingerprint = hashlib.sha256(
        pd.util.hash_pandas_object(data[features + ["row_id", "price"]], index=False)
        .to_numpy()
        .tobytes()
        + json.dumps(hashes, sort_keys=True).encode()
    ).hexdigest()
    for fold, (train_idx, validation_idx) in enumerate(folds):
        train, validation = data.iloc[train_idx], data.iloc[validation_idx]
        if not (reference.fold.iloc[validation_idx] == fold).all():
            raise ValueError(f"{city}: reference uses different spatial folds")
        artifact = output / f"{city}-fold-{fold}-{fingerprint[:12]}"
        saved = artifact.with_suffix(".npz")
        if saved.exists():
            with np.load(saved) as archive:
                np.testing.assert_array_equal(archive["indices"], validation_idx)
                pred = archive["prediction"]
        else:
            pred, model = fit(train, validation, features, categorical)
            model.save_model(str(artifact.with_suffix(".cbm")))
            temp = artifact.with_suffix(".tmp.npz")
            np.savez(temp, indices=validation_idx, prediction=pred)
            temp.replace(saved)
        prediction[validation_idx] = pred
        print(
            f"{city} fold {fold + 1}: {metric(actual[validation_idx], baseline[validation_idx])['MAPE_pct']:.2f}"
            f" -> {metric(actual[validation_idx], pred)['MAPE_pct']:.2f}",
            flush=True,
        )
    if not np.isfinite(prediction).all():
        raise ValueError(f"{city}: incomplete predictions")
    summary = {
        "city": city,
        "assessment": "fixed three spatial development folds",
        "baseline": metric(actual, baseline),
        "candidate": metric(actual, prediction),
        "equal_blend": metric(actual, (prediction + baseline) / 2),
        "paired": cluster_bootstrap(actual, prediction, baseline, groups.to_numpy()),
        "features_added": extra.columns.tolist(),
        "poi_input_sha256": hashes,
        "fingerprint": fingerprint,
    }
    frame = reference[["fold", "h3_res6", "y_true"]].assign(
        locality_baseline=baseline, multiscale_poi_prediction=prediction
    )
    frame.to_csv(output / f"{city}-oof.csv.gz", compression="gzip")
    (output / f"{city}-summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, ensure_ascii=False), flush=True)


def run_confirmation(cities: list[str]) -> None:
    protocol = RESULTS / "accuracy_target"
    manifest = json.loads((protocol / "confirmation_split.json").read_text())
    ranking = json.loads((protocol / "development_ranking.json").read_text())
    current_best = {
        row["city"]: row["selected_oof"]["MAPE_pct"] for row in ranking["cities"]
    }
    eligibility = {}
    for city in cities:
        development = json.loads((OUTPUT / f"{city}-summary.json").read_text())
        gain = development["paired"]["candidate_mape_gain_percentage_points"]
        lower = development["paired"]["h3_res6_cluster_bootstrap_95_ci"][0]
        gain_over_selected = current_best[city] - development["candidate"]["MAPE_pct"]
        if gain >= 0.30 and lower > 0 and gain_over_selected >= 0.30:
            eligibility[city] = development["fingerprint"]
    if not eligibility:
        print("No candidate passed the development gate")
        return
    (OUTPUT / "confirmation-selection.json").write_text(
        json.dumps(eligibility, indent=2) + "\n"
    )

    frames = []
    summary = {}
    for city in CITIES:
        path = protocol / f"{city}_confirmation_predictions.csv"
        previous = pd.read_csv(path).set_index("row_id")
        predicted = previous.candidate.to_numpy(copy=True)
        if city in eligibility:
            training, validation, groups = load_split(city, manifest["cities"][city])
            if (
                not previous.index.equals(validation.index)
                or not np.array_equal(previous.h3_res6, groups)
                or not np.allclose(previous.price, validation.price, atol=0.01, rtol=0)
            ):
                raise ValueError(
                    f"{city}: prior confirmation does not match the fixed split"
                )
            training, validation = (
                add_locality(training, city),
                add_locality(validation, city),
            )
            train_extra, train_hashes = accessibility(training, city)
            val_extra, val_hashes = accessibility(validation, city)
            if train_hashes != val_hashes:
                raise ValueError(f"{city}: mismatched POI snapshots")
            fields, categorical = feature_sets(training)
            fields = fields["full_context"] + LOCALITY + train_extra.columns.tolist()
            categorical = list(dict.fromkeys(categorical + LOCALITY))
            predicted, model = fit(
                training.join(train_extra),
                validation.join(val_extra),
                fields,
                categorical,
            )
            model.save_model(str(OUTPUT / f"{city}-confirmation.cbm"))
        actual = previous.price.to_numpy()
        original = previous.candidate.to_numpy()
        summary[city] = {
            "previous_selection": metric(actual, original),
            "candidate_selection": metric(actual, predicted),
            "paired": cluster_bootstrap(
                actual, predicted, original, previous.h3_res6.to_numpy()
            ),
        }
        frames.append(
            previous[["price", "h3_res6"]].assign(
                city=city, previous=original, updated=predicted
            )
        )
    pooled = pd.concat(frames, verify_integrity=True)
    actual, original, updated = (
        pooled[col].to_numpy() for col in ("price", "previous", "updated")
    )
    summary["all"] = {
        "previous_selection": metric(actual, original),
        "candidate_selection": metric(actual, updated),
        "paired": cluster_bootstrap(
            actual, updated, original, (pooled.city + ":" + pooled.h3_res6).to_numpy()
        ),
    }
    pooled.to_csv(OUTPUT / "confirmation-predictions.csv.gz", compression="gzip")
    (OUTPUT / "confirmation-summary.json").write_text(
        json.dumps(summary, indent=2) + "\n"
    )
    print(json.dumps(summary, ensure_ascii=False), flush=True)


def predict_saved(city: str, listings: pd.DataFrame) -> dict[str, np.ndarray]:
    development = json.loads((OUTPUT / f"{city}-summary.json").read_text())
    training = add_locality(load(city), city)
    test = add_locality(listings, city)
    train_poi, train_hashes = accessibility(training, city)
    test_poi, test_hashes = accessibility(test, city)
    if train_hashes != test_hashes or train_hashes != development["poi_input_sha256"]:
        raise ValueError(f"{city}: POI layers changed since training")
    _, categorical = feature_sets(training)
    categorical = list(dict.fromkeys(categorical + LOCALITY))
    folds = all_row_folds(groups6(training))
    training, test = training.join(train_poi), test.join(test_poi)
    output = {"locality_depth8": [], "multiscale_poi": []}
    for fold, (train_idx, _) in enumerate(folds):
        artifacts = {
            "locality_depth8": RESULTS
            / "locality_depth8"
            / f"{city}_catboost_mae_ppm2_locality_fold{fold}.cbm",
            "multiscale_poi": OUTPUT
            / f"{city}-fold-{fold}-{development['fingerprint'][:12]}.cbm",
        }
        for name, path in artifacts.items():
            model = CatBoostRegressor().load_model(str(path))
            _, predictors = prep(
                training.iloc[train_idx], test, model.feature_names_, categorical
            )
            output[name].append(
                model.predict(predictors, thread_count=3) * test.area_total.to_numpy()
            )
    return {
        name: np.median(predictions, axis=0) for name, predictions in output.items()
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cities", choices=CITIES, nargs="+", default=["moscow"])
    parser.add_argument("--confirmation", action="store_true")
    parser.add_argument("--poi-dir", type=Path, default=DEFAULT_POI_DIR)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    if args.confirmation:
        if args.poi_dir != DEFAULT_POI_DIR or args.output != OUTPUT:
            parser.error(
                "--confirmation uses the frozen default inputs and output directory"
            )
        OUTPUT.mkdir(exist_ok=True)
        run_confirmation(args.cities)
    else:
        args.output.mkdir(exist_ok=True, parents=True)
        for city in args.cities:
            run_city(city, args.output, args.poi_dir)


if __name__ == "__main__":
    main()
