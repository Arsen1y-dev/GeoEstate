"""Re-evaluate frozen candidate choices on a second spatial split of the same snapshot."""

from __future__ import annotations

import hashlib
import json

import numpy as np
import pandas as pd
from catboost import CatBoostRegressor

from ml_service.price_experiment import ROOT, feature_sets, groups6, load, prep
from ml_service.price_experiment_comparables import (
    FEATURES as COMPARABLE_FEATURES,
)
from ml_service.price_experiment_comparables import (
    comparable_features,
    crossfit_comparables,
)
from ml_service.price_experiment_locality import parse_address_features
from ml_service.price_experiment_recheck import SEED, cluster_bootstrap, metric
from ml_service.price_experiment_shared_markets import SCOPE_FEATURES, fit_shared
from ml_service.price_experiment_specialists import predict_specialists
from ml_service.price_experiment_structured import (
    STRUCTURED_CATEGORICAL,
    STRUCTURED_FEATURES,
    build_structured_features,
)
from ml_service.price_experiment_text import remove_price_text, train_fold

OUTPUT = ROOT / "thesis/experiments/results/accuracy_target"


def model(train, validation, columns, categories, iterations=900, depth=7):
    train_features, val_features = prep(train, validation, columns, categories)
    fitted = CatBoostRegressor(
        iterations=iterations,
        depth=depth,
        learning_rate=0.04,
        loss_function="MAE",
        thread_count=3,
        random_seed=SEED,
        verbose=False,
        allow_writing_files=False,
    )
    fitted.fit(train_features, train._ppm_target, cat_features=categories)
    return fitted.predict(val_features) * validation.area_total.to_numpy()


def add_locality(frame, city):
    values = frame.address.map(lambda value: parse_address_features(value, city))
    return frame.assign(address_locality=values.str[0], address_scope=values.str[1])


def predict(city, variant, train, validation, baseline):
    sets, categories = feature_sets(train)
    fields = sets["full_context"]
    cats = [col for col in categories if col in fields]
    if variant == "full_context":
        return baseline
    if variant == "specialists":
        return (baseline + predict_specialists(train, validation)) / 2
    if variant == "comparables":
        training = train.join(crossfit_comparables(train, groups6(train)))
        testing = validation.join(comparable_features(train, validation))
        return model(training, testing, fields + COMPARABLE_FEATURES, cats)
    if variant == "description":
        training = train.assign(
            description_text=train.description.map(remove_price_text)
        )
        testing = validation.assign(
            description_text=validation.description.map(remove_price_text)
        )
        return train_fold(
            training, testing, fields, cats, OUTPUT / f"{city}_description_confirmation"
        )
    if variant == "structure":
        training = train.join(build_structured_features(train, city))
        testing = validation.join(build_structured_features(validation, city))
        return model(
            training,
            testing,
            fields + list(STRUCTURED_FEATURES),
            cats + list(STRUCTURED_CATEGORICAL),
        )
    if variant in ("locality", "locality_depth8"):
        names = ["address_locality", "address_scope"]
        extra = {"iterations": 1250, "depth": 8} if variant == "locality_depth8" else {}
        return model(
            add_locality(train, city),
            add_locality(validation, city),
            fields + names,
            cats + names,
            **extra,
        )
    raise ValueError(f"Unknown candidate: {variant}")


def load_split(city, spec):
    path = ROOT / f"data/processed/{city}/enriched_listings.csv"
    with path.open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != spec["data_sha256"]:
            raise ValueError(f"{city} snapshot changed after freezing split")
    data = load(city).set_index("row_id")
    groups = groups6(data)
    valid = groups.isin(spec["validation_h3_res6"])
    assert int(valid.sum()) == spec["validation_rows"]
    assert int((~valid).sum()) == spec["train_rows"]
    assert not set(data.loc[valid, "offer_id"]) & set(data.loc[~valid, "offer_id"])
    return data.loc[~valid], data.loc[valid], groups.loc[valid]


def shared_predictions(splits):
    trains, checks, fields, cats = [], [], [], []
    for city, (train, validation, _) in splits.items():
        catalogue, categorical = feature_sets(train)
        columns = catalogue["full_context"] + SCOPE_FEATURES
        fields.extend(columns)
        cats.extend([name for name in categorical + SCOPE_FEATURES if name in columns])
        trains.append(
            add_locality(train, city).assign(market=city)[columns + ["_ppm_target"]]
        )
        checks.append(
            add_locality(validation, city).assign(market=city)[
                columns + ["_ppm_target"]
            ]
        )
    tr = pd.concat(trains, verify_integrity=True)
    va = pd.concat(checks, verify_integrity=True)
    return pd.Series(
        fit_shared(tr, va, list(dict.fromkeys(fields)), list(dict.fromkeys(cats))),
        index=va.index,
    )


def main():
    selection_file = OUTPUT / "frozen_selection.json"
    selection = json.loads(selection_file.read_text())
    manifest = json.loads((OUTPUT / "confirmation_split.json").read_text())
    splits = {city: load_split(city, spec) for city, spec in manifest["cities"].items()}
    want_shared = any("shared_markets" in names for names in selection.values())
    shared = shared_predictions(splits) if want_shared else None
    results = []
    for city, (train, validation, groups) in splits.items():
        chosen = selection[city]
        summary_path = OUTPUT / f"{city}_confirmation.json"
        predictions_path = OUTPUT / f"{city}_confirmation_predictions.csv"
        if summary_path.exists() and predictions_path.exists():
            saved = json.loads(summary_path.read_text())
            rows = pd.read_csv(predictions_path, usecols=["row_id", "price", "h3_res6"])
            if (
                saved["models"] == chosen
                and np.array_equal(rows.row_id, validation.index)
                and np.array_equal(rows.h3_res6, groups)
                and np.allclose(rows.price, validation.price, rtol=0, atol=0.01)
            ):
                results.append(saved)
                print(f"{city}: reused verified confirmation", flush=True)
                continue
            raise ValueError(f"{city} confirmation does not match the frozen split")
        fields, categories = feature_sets(train)
        baseline = model(train, validation, fields["full_context"], categories)
        predictions = [
            shared.loc[validation.index].to_numpy()
            if name == "shared_markets"
            else predict(city, name, train, validation, baseline)
            for name in chosen
        ]
        candidate = np.mean(predictions, axis=0)
        actual = validation.price.to_numpy()
        if not np.isfinite(candidate).all():
            raise ValueError(f"{city} generated non-finite confirmation predictions")
        summary = {
            "city": city,
            "models": chosen,
            "baseline": metric(actual, baseline),
            "candidate": metric(actual, candidate),
            "paired": cluster_bootstrap(actual, candidate, baseline, groups.to_numpy()),
        }
        pd.DataFrame(
            {
                "price": actual,
                "baseline": baseline,
                "candidate": candidate,
                "h3_res6": groups,
            },
            index=validation.index,
        ).to_csv(predictions_path)
        summary_path.write_text(json.dumps(summary, indent=2))
        results.append(summary)
        print(json.dumps(summary), flush=True)
    (OUTPUT / "confirmation.json").write_text(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
