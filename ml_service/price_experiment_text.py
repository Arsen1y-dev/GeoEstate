"""Measure the contribution of listing descriptions to spatial price validation."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from catboost import CatBoostRegressor
from sklearn.decomposition import TruncatedSVD
from sklearn.feature_extraction.text import TfidfVectorizer
from threadpoolctl import threadpool_limits

from ml_service.price_experiment import CITIES, ROOT, feature_sets, groups6, load, prep
from ml_service.price_experiment_recheck import (
    DEPTH,
    ITERATIONS,
    LEARNING_RATE,
    SEED,
    all_row_folds,
    cluster_bootstrap,
    metric,
)

RECHECK = ROOT / "thesis/experiments/results/recheck"
OUTPUT = ROOT / "thesis/experiments/results/text_features"
THREADS = 2
TEXT_FEATURES = [f"description_svd_{i}" for i in range(32)]
SENTENCES = re.compile(r"[.!?;\n]+")
PRICE_WORDS = re.compile(
    r"₽|\b(?:руб\w*|цен[ауыо]\w*|стоимост\w*|тысяч\w*|миллион\w*|млн|₽)\b",
    re.IGNORECASE,
)
NON_WORDS = re.compile(r"[^a-zа-яё]+", re.IGNORECASE)


def remove_price_text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    kept = [
        segment for segment in SENTENCES.split(value) if not PRICE_WORDS.search(segment)
    ]
    return NON_WORDS.sub(" ", " ".join(kept).casefold()).strip()


def fit_text_embedding(train: pd.Series, validation: pd.Series):
    vectorizer = TfidfVectorizer(
        ngram_range=(1, 2),
        min_df=6,
        max_df=0.98,
        max_features=22_000,
        sublinear_tf=True,
        dtype=np.float32,
    )
    svd = TruncatedSVD(n_components=len(TEXT_FEATURES), n_iter=4, random_state=SEED)
    with threadpool_limits(THREADS):
        train_matrix = vectorizer.fit_transform(train)
        validation_matrix = vectorizer.transform(validation)
        train_embedding = svd.fit_transform(train_matrix)
        validation_embedding = svd.transform(validation_matrix)
    return train_embedding, validation_embedding, vectorizer, svd


def train_fold(train, validation, columns, categories, artifact: Path):
    train_text, validation_text, vectorizer, svd = fit_text_embedding(
        train.description_text, validation.description_text
    )
    train_features, val_features = prep(train, validation, columns, categories)
    train_features[TEXT_FEATURES] = train_text
    val_features[TEXT_FEATURES] = validation_text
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
    model.fit(train_features, train._ppm_target, cat_features=categories)
    pred = model.predict(val_features) * validation.area_total.to_numpy()
    model.save_model(str(artifact.with_suffix(".cbm")))
    medians = {
        col: float(train[col].median()) if not train[col].dropna().empty else 0.0
        for col in columns
        if col not in categories
    }
    joblib.dump(
        {
            "vectorizer": vectorizer,
            "svd": svd,
            "medians": medians,
            "categoricals": categories,
        },
        artifact.with_suffix(".joblib"),
        compress=3,
    )
    return pred


def run_city(city: str) -> dict:
    data = load(city)
    groups = groups6(data)
    saved = pd.read_csv(RECHECK / f"{city}_recheck_oof.csv.gz").set_index("row_id")
    prior = saved.loc[data.row_id]
    assert len(prior) == len(saved) == len(data) and prior.index.is_unique
    assert np.allclose(prior.y_true, data.price, rtol=0, atol=0.01)
    data["description_text"] = data.description.map(remove_price_text)
    feature_map, categories = feature_sets(data)
    columns = feature_map["full_context"]
    categories = [col for col in categories if col in columns]
    predictions = np.full(len(data), np.nan)
    with (ROOT / f"data/processed/{city}/enriched_listings.csv").open("rb") as file:
        snapshot_hash = hashlib.file_digest(file, "sha256").hexdigest()
    with Path(__file__).open("rb") as file:
        script_hash = hashlib.file_digest(file, "sha256").hexdigest()
    checkpoint_key = hashlib.sha256(
        f"{snapshot_hash}:{script_hash}".encode()
    ).hexdigest()[:12]

    for fold, (train_idx, validation_idx) in enumerate(all_row_folds(groups)):
        assert (prior.fold.iloc[validation_idx] == fold).all()
        artifact = OUTPUT / f"{city}_{checkpoint_key}_fold{fold + 1}"
        path = artifact.with_suffix(".csv")
        validation = data.iloc[validation_idx]
        if path.exists():
            stored = pd.read_csv(path)
            assert np.array_equal(stored.row_id, validation.row_id)
            pred = stored.prediction.to_numpy()
        else:
            pred = train_fold(
                data.iloc[train_idx], validation, columns, categories, artifact
            )
            temporary = path.with_suffix(".tmp")
            pd.DataFrame({"row_id": validation.row_id, "prediction": pred}).to_csv(
                temporary, index=False
            )
            temporary.replace(path)
        predictions[validation_idx] = pred
        print(
            f"{city} fold {fold + 1}: {metric(validation.price, pred)['MAPE_pct']:.2f}%",
            flush=True,
        )

    assert np.isfinite(predictions).all()
    actual = data.price.to_numpy()
    summary = {
        "city": city,
        "baseline": metric(actual, prior.pred_ppm2_full_context),
        "text": metric(actual, predictions),
        "paired": cluster_bootstrap(
            actual,
            predictions,
            prior.pred_ppm2_full_context.to_numpy(),
            groups.to_numpy(),
        ),
        "input_sha256": snapshot_hash,
        "source_sha256": script_hash,
        "text_svd_dimensions": len(TEXT_FEATURES),
        "price_redaction": "Remove sentences with prices or monetary terms and strip all digits.",
    }
    prior.assign(pred_context_text=predictions).to_csv(
        OUTPUT / f"{city}_predictions.csv.gz", compression="gzip"
    )
    (OUTPUT / f"{city}_summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary), flush=True)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cities", choices=CITIES, nargs="+", default=CITIES)
    args = parser.parse_args()
    OUTPUT.mkdir(exist_ok=True)
    summaries = [run_city(city) for city in args.cities]
    (OUTPUT / "summary.json").write_text(json.dumps(summaries, indent=2))


if __name__ == "__main__":
    main()
