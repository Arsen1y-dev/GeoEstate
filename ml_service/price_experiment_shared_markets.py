"""Cross-city model with train-only normalization of local price levels."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
from catboost import CatBoostRegressor

from ml_service.price_experiment import CITIES, ROOT, feature_sets, load, prep
from ml_service.price_experiment_locality import parse_address_features
from ml_service.price_experiment_recheck import SEED, cluster_bootstrap, metric

RESULTS = ROOT / "thesis/experiments/results"
OUTPUT = RESULTS / "shared_markets"
SCOPE_FEATURES = ["market", "address_locality", "address_scope"]


def market_scale(train: pd.DataFrame, query: pd.DataFrame) -> np.ndarray:
    groups = ["market", "is_newbuilding"]
    scale = train.groupby(groups)["_ppm_target"].median()
    values = pd.MultiIndex.from_frame(query[groups]).map(scale).to_numpy()
    fallback = query.market.map(
        train.groupby("market")["_ppm_target"].median()
    ).to_numpy()
    return np.where(np.isfinite(values), values, fallback)


def fit_shared(train, validation, features, categorical):
    train_features, val_features = prep(train, validation, features, categorical)
    train_scale = market_scale(train, train)
    val_scale = market_scale(train, validation)
    assert np.isfinite(train_scale).all() and np.isfinite(val_scale).all()
    model = CatBoostRegressor(
        iterations=750,
        depth=8,
        learning_rate=0.05,
        loss_function="MAE",
        thread_count=3,
        random_seed=SEED,
        verbose=False,
        allow_writing_files=False,
    )
    model.fit(train_features, train._ppm_target / train_scale, cat_features=categorical)
    return model.predict(val_features) * val_scale * validation.area_total.to_numpy()


def load_market(city):
    data = load(city).set_index("row_id")
    prior = pd.read_csv(RESULTS / f"recheck/{city}_recheck_oof.csv.gz").set_index(
        "row_id"
    )
    assert len(data) == len(prior) and data.index.is_unique and prior.index.is_unique
    data = data.loc[prior.index]
    assert np.allclose(data.price, prior.y_true, atol=0.01, rtol=0)
    locality = data.address.map(lambda value: parse_address_features(value, city))
    data["market"] = city
    data["address_locality"] = locality.str[0]
    data["address_scope"] = locality.str[1]
    columns, cats = feature_sets(data)
    features = columns["full_context"] + SCOPE_FEATURES
    metadata = prior[["city", "fold", "h3_res6", "y_true", "pred_ppm2_full_context"]]
    return (
        data[features + ["_ppm_target"]].join(metadata),
        features,
        cats + SCOPE_FEATURES,
    )


def main():
    OUTPUT.mkdir(exist_ok=True)
    by_city = [load_market(city) for city in CITIES]
    data = pd.concat([frame for frame, _, _ in by_city], verify_integrity=True)
    features = list(dict.fromkeys(col for _, cols, _ in by_city for col in cols))
    cats = list(
        dict.fromkeys(col for _, _, cols in by_city for col in cols if col in features)
    )
    data["pred_shared_markets"] = np.nan
    for fold in sorted(data.fold.unique()):
        valid = data.fold.eq(fold)
        validation = data.loc[valid]
        train = data.loc[~valid]
        stage = OUTPUT / f"fold{fold + 1}.csv.gz"
        if stage.exists():
            saved = pd.read_csv(stage).set_index("row_id")
            if not np.array_equal(saved.index, validation.index):
                raise ValueError(f"{stage} contains a different data snapshot")
            pred = saved.pred_shared_markets.to_numpy()
        else:
            pred = fit_shared(train, validation, features, cats)
            pd.DataFrame(
                {"row_id": validation.index, "pred_shared_markets": pred}
            ).to_csv(stage, index=False, compression="gzip")
        data.loc[valid, "pred_shared_markets"] = pred
        print(
            f"fold {fold + 1}: {metric(validation.y_true, pred)['MAPE_pct']:.2f}%",
            flush=True,
        )
    assert np.isfinite(data.pred_shared_markets).all()
    for city, city_data in data.groupby("city"):
        actual = city_data.y_true.to_numpy()
        baseline = city_data.pred_ppm2_full_context.to_numpy()
        predicted = city_data.pred_shared_markets.to_numpy()
        summary = {
            "city": city,
            "baseline": metric(actual, baseline),
            "shared_model": metric(actual, predicted),
            "paired": cluster_bootstrap(
                actual, predicted, baseline, city_data.h3_res6.to_numpy()
            ),
        }
        city_data[["city", "fold", "h3_res6", "y_true", "pred_shared_markets"]].to_csv(
            OUTPUT / f"{city}_predictions.csv.gz", compression="gzip"
        )
        (OUTPUT / f"{city}_summary.json").write_text(json.dumps(summary, indent=2))
        print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()
