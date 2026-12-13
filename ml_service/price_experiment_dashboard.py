"""Compare the previous calculator and the two serving paths on frozen December splits.

Run from the project root with python -m ml_service.price_experiment_dashboard.
The split manifests and incoming listings live outside git under thesis/experiments/dec13.
"""

import json

import numpy as np
import pandas as pd
from catboost import CatBoostRegressor

from ml_service.price_experiment import CITIES, ROOT, feature_sets, load, prep
from ml_service.price_experiment_recheck import cluster_bootstrap, metric
from ml_service.price_features import (
    LOG_PPM,
    housing_grade,
    load_spatial_engine,
    location_features,
    price_rub,
)
from ml_service.trainer import (
    BASELINE_CATEGORICAL_BINARY_FEATURES,
    CITY_OUTLIER_BOUNDS,
    NLP_REGEX_FEATURES,
    fit_price_model,
    fit_quick_model,
)

DATA = ROOT / "thesis" / "experiments" / "dec13" / "data"
OUTPUT = DATA.parent / "dashboard_models"


def previous_short_form(x, y):
    """Apply the old UI and Pydantic defaults to every held-out apartment."""
    short = y.copy()
    for col in BASELINE_CATEGORICAL_BINARY_FEATURES + NLP_REGEX_FEATURES:
        if col in short:
            short[col] = 0
    short["is_studio"] = (short.rooms == 0).astype(int)
    short["area_living"] = (short.area_total * 0.6).round(1)
    for col in ("area_kitchen", "ceiling_height"):
        short[col] = x[col].median()
    return short.assign(
        floor=5,
        floors_total=12,
        building_year=2012,
        building_age=14,
        floor_relative=0.4167,
        is_first_floor=0,
        is_last_floor=0,
    )


def compare(city, scheme, data, split, previous, cats, current):
    roles = split[f"{scheme}_role"]
    train = data.loc[roles.eq("train")]
    test = data.loc[roles.eq("test")]
    groups = split.h3_res6.fillna("missing")
    if scheme == "spatial" and set(groups.loc[train.index]) & set(groups.loc[test.index]):
        raise ValueError(f"{city}: overlap between spatial blocks")
    if scheme == "temporal":
        times = pd.to_datetime(split.parsed_at, utc=True, format="mixed")
        if times.isna().any() or times.loc[train.index].max() >= times.loc[test.index].min():
            raise ValueError(f"{city}: chronological split violated")
    for key in ("exact_key", "property_address", "property_geo"):
        if set(split.loc[train.index, key].dropna()) & set(split.loc[test.index, key].dropna()):
            raise ValueError(f"{city}: duplicate in train and test for {key}")
    minimum = CITY_OUTLIER_BOUNDS[city]["min_price"]
    x, y = prep(train, test, previous, cats)
    old = CatBoostRegressor(
        iterations=900,
        depth=7,
        learning_rate=0.04,
        loss_function="MAE",
        random_seed=42,
        thread_count=4,
        verbose=False,
        allow_writing_files=False,
    )
    old.fit(x, train.price, cat_features=cats)
    rows = test[["price"]].assign(city=city, h3_res6=groups.loc[test.index])
    rows["raw"] = np.maximum(minimum, old.predict(y))
    rows["old_quick"] = np.maximum(minimum, old.predict(previous_short_form(x, y)))
    x, y = prep(train, test, current, [])
    detailed = fit_price_model(x, train.price)
    quick = fit_quick_model(x.assign(price=train.price))
    rows["blend"] = price_rub(detailed.predict(y), test.area_total, minimum, LOG_PPM)
    rows["quick"] = price_rub(quick.predict(y[quick.feature_names_]), test.area_total, minimum, LOG_PPM)
    return rows


def summarize(rows):
    results = {}
    groups = (rows.city + ":" + rows.h3_res6.fillna("missing")).to_numpy()
    truth = rows.price.to_numpy()
    for mode, before, after in (("detailed", "raw", "blend"), ("quick", "old_quick", "quick")):
        old, new = rows[before].to_numpy(), rows[after].to_numpy()
        if not np.isfinite([truth, old, new]).all() or np.min([truth, old, new]) <= 0:
            raise ValueError("Invalid benchmark price")
        results[mode] = {
            "previous": metric(truth, old),
            "updated": metric(truth, new),
            **cluster_bootstrap(truth, new, old, groups, reps=5000),
        }
    return results


def main():
    OUTPUT.mkdir(exist_ok=True)
    by_scheme = {"spatial": [], "temporal": []}
    for city in CITIES:
        old = load(city)
        fields, cats = feature_sets(old)
        previous = fields["full"]
        data = pd.concat([old, pd.read_csv(DATA / f"{city}_new.csv.gz", low_memory=False)])
        data = data.set_index("row_id", verify_integrity=True)
        split = pd.read_csv(DATA / f"{city}_split.csv.gz", low_memory=False).set_index(
            "row_id", verify_integrity=True
        )
        if set(split.index) != set(data.index):
            raise ValueError(f"{city}: inconsistent split manifest")
        data = data.loc[split.index]
        engine = load_spatial_engine(ROOT / "data" / "geo_osm", city)
        extra = location_features(data, engine)
        data = data.join(extra).assign(housing_grade=data.housing_class.map(housing_grade))
        current = [c for c in previous if c not in cats] + [
            "latitude",
            "longitude",
            "housing_grade",
            *extra.columns,
        ]
        for scheme, frames in by_scheme.items():
            frames.append(
                compare(city, scheme, data, split, previous, [c for c in previous if c in cats], current)
            )
    report = {}
    for scheme, frames in by_scheme.items():
        rows = pd.concat(frames, verify_integrity=True)
        rows.to_csv(OUTPUT / f"{scheme}.csv.gz")
        report[scheme] = {city: summarize(group) for city, group in rows.groupby("city")}
        report[scheme]["pooled"] = summarize(rows)
    (OUTPUT / "metrics.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
