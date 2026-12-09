#!/usr/bin/env python3
"""Spatial OOF challenger adding allowlisted, structured property features.

Only `ppm2_full_context + structured fields` is fitted. The stored
`pred_ppm2_full_context` is the paired baseline and is never retrained. The
feature builder is reusable: `build_structured_features(df, city)` returns only
allowlisted derived columns indexed like its input, ready for `pd.concat` with
features from other experimental branches.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import unicodedata
from pathlib import Path

import numpy as np
import pandas as pd
from catboost import CatBoostRegressor
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from ml_service.price_experiment import feature_sets, load, prep
from ml_service.price_experiment_locality import parse_address_features
from ml_service.price_experiment_recheck import (
    DEPTH,
    FOLDS,
    ITERATIONS,
    LEARNING_RATE,
    SEED,
    THREADS,
)

RESULTS = ROOT / "thesis/experiments/results/recheck"
TARGET_CITIES = ("moscow", "spb", "saratov")
BOOTSTRAP_REPS = 1000
REFERENCE_YEAR = 2026

# Explicit feature allowlist. No target, price history, IDs, source, lifecycle,
# URL/title/description/raw_parameters, or free-text content may enter CatBoost.
STRUCTURED_CATEGORICAL = (
    "address_locality",
    "address_scope",
    "renovation_cat",
    "building_type_cat",
    "building_series_cat",
    "room_type_cat",
    "floorplan_kind",
    "housing_class_cat",
    "balcony_type_cat",
    "bathroom_type_cat",
    "parking_type_cat",
    "yard_type_cat",
    "heating_cat",
    "gas_supply_cat",
    "metro_station_cat",
    "metro_transport_type_cat",
    "completion_phase",
    "occupancy_cat",
)
STRUCTURED_NUMERICAL = (
    "area_living_share",
    "area_kitchen_share",
    "area_nonliving_share",
    "area_per_room",
    "kitchen_per_room",
    "room_areas_count",
    "room_areas_sum",
    "room_areas_mean",
    "room_areas_sum_share",
    "completion_year",
    "completion_year_offset",
    "completion_quarter",
    "metro_time_min_num",
    "elevator_passenger_count_num",
    "elevator_cargo_count_num",
    "entrances_count_num",
    "flats_in_building_num",
    "rooms_per_bathroom_proxy",
)
STRUCTURED_BINARY = (
    "facility_warm_floor",
    "facility_has_internet",
    "facility_has_concierge",
    "facility_has_garbage_chute",
    "facility_house_emergency",
    "facility_has_elevator",
    "facility_yard_closed",
    "facility_is_penthouse",
    "facility_is_free_layout",
    "facility_is_studio",
    "facility_is_apartments",
    "facility_furnished",
    "facility_appliances",
)
STRUCTURED_FEATURES = STRUCTURED_CATEGORICAL + STRUCTURED_NUMERICAL + STRUCTURED_BINARY
FORBIDDEN_FEATURES = {
    "price",
    "price_old",
    "price_per_m2",
    "_ppm_target",
    "offer_id",
    "row_id",
    "source_row_idx",
    "is_closed",
    "days_on_market",
    "closed_at",
    "first_seen_at",
    "last_checked_at",
    "parsed_at",
    "publication_date",
    "price_change_pct",
    "is_share",
    "url",
    "description",
    "title",
    "seller_name",
    "seller_type",
    "views_count",
    "photos_count",
    "raw_parameters",
    "unmapped_parameters",
    "address",
}


def _norm_category(value):
    if pd.isna(value):
        return "missing"
    text = unicodedata.normalize("NFKC", str(value)).casefold().replace("ё", "е")
    text = re.sub(r"\s+", " ", text).strip(" ,.;")
    return text or "missing"


def _binary_category(value):
    if pd.isna(value) or str(value).strip().lower() in {"", "none", "nan", "null"}:
        return "missing"
    val = str(value).strip().casefold()
    if val in {"1", "true", "yes", "да"}:
        return "1"
    if val in {"0", "false", "no", "нет"}:
        return "0"
    try:
        return "1" if float(val) > 0 else "0"
    except ValueError:
        return "missing"


def _numeric(series):
    return pd.to_numeric(series, errors="coerce")


def _room_area_values(value):
    if not isinstance(value, str) or not value.strip():
        return []
    numbers = [
        float(x.replace(",", ".")) for x in re.findall(r"\d+(?:[.,]\d+)?", value)
    ]
    # Avoid interpreting room numbers or unrelated numeric labels as m².
    return [x for x in numbers if 4.0 <= x <= 80.0][:10]


def _completion_features(value):
    text = _norm_category(value)
    years = [int(y) for y in re.findall(r"\b20\d{2}\b", text)]
    year = years[0] if years else np.nan
    q_match = re.search(
        r"(?:([1-4])\s*(?:кв(?:артал)?|квартале)|(?:кв(?:артал)?|квартале)\s*([1-4]))",
        text,
    )
    quarter = int(next(x for x in q_match.groups() if x)) if q_match else np.nan
    if text == "missing":
        phase = "missing"
    elif any(x in text for x in ("сдан", "готов", "введен", "введён", "передан")):
        phase = "completed_or_ready"
    elif np.isfinite(year) and year > REFERENCE_YEAR:
        phase = "planned_future"
    elif np.isfinite(year):
        phase = "year_specified"
    else:
        phase = "other_or_unspecified"
    return phase, year, quarter


def build_structured_features(df: pd.DataFrame, city: str) -> pd.DataFrame:
    """Return only deterministic, allowlisted structured features for a city.

    Input must retain raw processed columns such as `address`, `room_areas`,
    `completion_term`, and building/facility metadata. The function does not
    read price, target, ID, description, or listing lifecycle fields.
    """
    out = pd.DataFrame(index=df.index)
    if "address" in df:
        parsed = df.address.map(lambda x: parse_address_features(x, city))
        out["address_locality"] = parsed.map(lambda x: x[0])
        out["address_scope"] = parsed.map(lambda x: x[1])
    else:
        out["address_locality"] = "unknown"
        out["address_scope"] = "other_unknown"

    category_source = {
        "renovation_cat": "renovation",
        "building_type_cat": "building_type",
        "building_series_cat": "building_series",
        "room_type_cat": "room_type",
        "housing_class_cat": "housing_class",
        "balcony_type_cat": "balcony_type",
        "bathroom_type_cat": "bathroom_type",
        "parking_type_cat": "parking_type",
        "yard_type_cat": "yard_type",
        "heating_cat": "heating",
        "gas_supply_cat": "gas_supply",
        "metro_station_cat": "metro_station",
        "metro_transport_type_cat": "metro_transport_type",
    }
    for dest, source in category_source.items():
        out[dest] = df[source].map(_norm_category) if source in df else "missing"
    free_layout = pd.to_numeric(
        df.get("is_free_layout", pd.Series(np.nan, index=df.index)), errors="coerce"
    )
    studio = pd.to_numeric(
        df.get("is_studio", pd.Series(np.nan, index=df.index)), errors="coerce"
    )
    out["floorplan_kind"] = np.select(
        [free_layout.eq(1), studio.eq(1)],
        ["free_layout", "studio"],
        default=out.room_type_cat,
    )
    out["occupancy_cat"] = np.select(
        [
            pd.to_numeric(
                df.get("is_apartments", pd.Series(np.nan, index=df.index)),
                errors="coerce",
            ).eq(1),
            pd.to_numeric(
                df.get("is_apartments", pd.Series(np.nan, index=df.index)),
                errors="coerce",
            ).eq(0),
        ],
        ["apartments", "residential"],
        default="unknown",
    )

    room_n = _numeric(df.get("rooms", pd.Series(np.nan, index=df.index)))
    total = _numeric(df.get("area_total", pd.Series(np.nan, index=df.index)))
    living = _numeric(df.get("area_living", pd.Series(np.nan, index=df.index)))
    kitchen = _numeric(df.get("area_kitchen", pd.Series(np.nan, index=df.index)))
    denom = total.where(total > 0)
    safe_rooms = room_n.where(room_n > 0)
    out["area_living_share"] = living / denom
    out["area_kitchen_share"] = kitchen / denom
    out["area_nonliving_share"] = (total - living) / denom
    out["area_per_room"] = total / safe_rooms
    out["kitchen_per_room"] = kitchen / safe_rooms

    room_col = df["room_areas"] if "room_areas" in df else pd.Series("", index=df.index)
    parsed_rooms = room_col.map(_room_area_values)
    out["room_areas_count"] = parsed_rooms.map(len).astype(float)
    out["room_areas_sum"] = parsed_rooms.map(lambda v: sum(v) if v else np.nan)
    out["room_areas_mean"] = parsed_rooms.map(
        lambda v: float(np.mean(v)) if v else np.nan
    )
    out["room_areas_sum_share"] = out.room_areas_sum / denom

    term = (
        df["completion_term"]
        if "completion_term" in df
        else pd.Series(None, index=df.index)
    )
    completion = term.map(_completion_features)
    out["completion_phase"] = completion.map(lambda v: v[0])
    out["completion_year"] = completion.map(lambda v: v[1])
    out["completion_year_offset"] = out.completion_year - REFERENCE_YEAR
    out["completion_quarter"] = completion.map(lambda v: v[2])

    for dest, source in {
        "metro_time_min_num": "metro_time_min",
        "elevator_passenger_count_num": "elevator_passenger_count",
        "elevator_cargo_count_num": "elevator_cargo_count",
        "entrances_count_num": "entrances_count",
        "flats_in_building_num": "flats_in_building",
    }.items():
        out[dest] = _numeric(df[source]) if source in df else np.nan
    bathroom_text = out["bathroom_type_cat"]
    bathroom_count = bathroom_text.str.extract(r"(\d+)", expand=False)
    bathroom_count = pd.to_numeric(bathroom_count, errors="coerce")
    bathroom_count = bathroom_count.where(
        bathroom_count.notna(),
        np.where(bathroom_text.str.contains("несколько|много", regex=True), 2.0, 1.0),
    )
    out["rooms_per_bathroom_proxy"] = room_n / bathroom_count.replace(0, np.nan)

    for dest, source in {
        "facility_warm_floor": "warm_floor",
        "facility_has_internet": "has_internet",
        "facility_has_concierge": "has_concierge",
        "facility_has_garbage_chute": "has_garbage_chute",
        "facility_house_emergency": "house_emergency",
        "facility_has_elevator": "has_elevator",
        "facility_yard_closed": "yard_closed",
        "facility_is_penthouse": "is_penthouse",
        "facility_is_free_layout": "is_free_layout",
        "facility_is_studio": "is_studio",
        "facility_is_apartments": "is_apartments",
        "facility_furnished": "has_furniture",
        "facility_appliances": "has_appliances",
    }.items():
        out[dest] = df[source].map(_binary_category) if source in df else "missing"

    if set(out.columns) != set(STRUCTURED_FEATURES):
        raise AssertionError(
            f"Structured feature builder returned unexpected columns: {out.columns.tolist()}"
        )
    out = out.loc[:, list(STRUCTURED_FEATURES)]
    overlap = FORBIDDEN_FEATURES.intersection(out.columns)
    if overlap:
        raise AssertionError(
            f"Forbidden fields entered structured feature output: {sorted(overlap)}"
        )
    return out


def _metrics(y, pred):
    y = np.asarray(y, dtype=float)
    pred = np.asarray(pred, dtype=float)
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


def _paired_cluster_bootstrap(y, challenger, baseline, h3_groups, seed=SEED):
    y = np.asarray(y, dtype=float)
    groups = np.asarray(h3_groups, dtype=str)
    unique, inverse = np.unique(groups, return_inverse=True)
    delta = (np.abs(y - baseline) / y - np.abs(y - challenger) / y) * 100
    sums = np.bincount(inverse, weights=delta, minlength=len(unique))
    counts = np.bincount(inverse, minlength=len(unique))
    rng = np.random.default_rng(seed)
    sample_idx = rng.integers(0, len(unique), size=(BOOTSTRAP_REPS, len(unique)))
    draws = sums[sample_idx].sum(axis=1) / counts[sample_idx].sum(axis=1)
    return {
        "mean_gain_pp": float(delta.mean()),
        "h3_res6_cluster_bootstrap_95_ci": [
            float(np.percentile(draws, 2.5)),
            float(np.percentile(draws, 97.5)),
        ],
        "bootstrap_replicates": BOOTSTRAP_REPS,
        "cluster_count": len(unique),
        "positive_means_structured_model_lower_ape": True,
    }


def _segment_metrics(df, column, min_n=100):
    rows = []
    for name, grp in df.groupby(column, dropna=False, observed=True):
        if len(grp) < min_n:
            continue
        for model, pcol in [
            ("baseline", "pred_baseline"),
            ("structured", "pred_structured"),
        ]:
            signed = (grp[pcol] - grp.y_true) / grp.y_true * 100
            ape = signed.abs()
            rows.append(
                {
                    "segment": str(name),
                    "model": model,
                    "n": len(grp),
                    "MAPE_pct": float(ape.mean()),
                    "MedAPE_pct": float(ape.median()),
                    "P90_APE_pct": float(ape.quantile(0.9)),
                    "signed_bias_pct": float(signed.mean()),
                    "APE_over_30_pct": float((ape > 30).mean() * 100),
                }
            )
    return rows


def run_city(city, results):
    data = load(city)
    data["city"] = city
    extra = build_structured_features(data, city)
    data = pd.concat([data, extra], axis=1)
    if not data.row_id.is_unique:
        raise ValueError(f"{city}: duplicate row_id")
    base = pd.read_csv(results / f"{city}_recheck_oof.csv.gz", low_memory=False)
    manifest = json.loads(
        (results / f"{city}_recheck_split_manifest.json").read_text(encoding="utf-8")
    )
    if base.row_id.duplicated().any() or set(base.row_id) != set(data.row_id):
        raise ValueError(
            f"{city}: baseline row IDs do not exactly match current loader"
        )
    if base.source_row_idx.duplicated().any():
        raise ValueError(f"{city}: duplicate baseline source_row_idx")
    data_by_id = data.set_index("row_id", drop=False)
    aligned = data_by_id.loc[base.row_id]
    if not np.array_equal(
        aligned.offer_id.astype(str).to_numpy(), base.offer_id.astype(str).to_numpy()
    ):
        raise ValueError(f"{city}: row_id/offer_id mismatch")
    if not np.array_equal(
        aligned.source_row_idx.to_numpy(int), base.source_row_idx.to_numpy(int)
    ):
        raise ValueError(f"{city}: row_id/source_row_idx mismatch")
    if not np.allclose(
        aligned.price.to_numpy(float), base.y_true.to_numpy(float), rtol=1e-8, atol=1
    ):
        raise ValueError(f"{city}: baseline y_true differs from loaded data")
    feature_columns, categorical = feature_sets(data)
    model_features = feature_columns["full_context"] + list(STRUCTURED_FEATURES)
    model_categories = list(
        dict.fromkeys(
            categorical + list(STRUCTURED_CATEGORICAL) + list(STRUCTURED_BINARY)
        )
    )
    challenger_by_id = {}
    fold_info = []
    for fold in manifest["folds"]:
        fold_idx = int(fold["fold"])
        val_ids = set(fold["validation_row_ids"])
        if len(val_ids) != len(fold["validation_row_ids"]) or not val_ids.issubset(
            set(data.row_id)
        ):
            raise ValueError(f"{city}: invalid validation row IDs for fold {fold_idx}")
        valid = data[data.row_id.isin(val_ids)].copy()
        train = data[~data.row_id.isin(val_ids)].copy()
        if len(valid) != len(base[base.fold == fold_idx]):
            raise ValueError(
                f"{city} fold {fold_idx}: validation row count differs from baseline"
            )
        x_train, x_valid = prep(train, valid, model_features, model_categories)
        model = CatBoostRegressor(
            iterations=ITERATIONS,
            depth=DEPTH,
            learning_rate=LEARNING_RATE,
            loss_function="MAE",
            thread_count=min(THREADS, 3),
            random_seed=SEED,
            verbose=False,
            allow_writing_files=False,
        )
        started = time.perf_counter()
        model.fit(
            x_train,
            train._ppm_target.to_numpy(),
            cat_features=[c for c in model_categories if c in model_features],
        )
        duration = time.perf_counter() - started
        pred_price = model.predict(x_valid) * valid.area_total.to_numpy(float)
        for row_id, pred in zip(valid.row_id, pred_price):
            if row_id in challenger_by_id:
                raise ValueError(
                    f"{city}: row appears in multiple validation folds: {row_id}"
                )
            challenger_by_id[row_id] = float(pred)
        fold_info.append(
            {
                "fold": fold_idx,
                "n_train": len(train),
                "n_validation": len(valid),
                "validation_h3_res6": fold["validation_h3_res6"],
                "fit_seconds": duration,
            }
        )
        print(
            f"[{city}] fold {fold_idx + 1}/{len(manifest['folds'])} done in {duration:.1f}s",
            flush=True,
        )
    if set(challenger_by_id) != set(base.row_id):
        raise ValueError(
            f"{city}: challenger does not cover every baseline row exactly once"
        )

    predictions = base[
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
    predictions["pred_structured_full_context"] = predictions.row_id.map(
        challenger_by_id
    )
    predictions["address_locality"] = predictions.row_id.map(
        data_by_id.address_locality
    )
    predictions["address_scope"] = predictions.row_id.map(data_by_id.address_scope)
    predictions["is_newbuilding"] = predictions.row_id.map(data_by_id.is_newbuilding)
    predictions["pred_baseline"] = predictions.pred_ppm2_full_context
    predictions["pred_structured"] = predictions.pred_structured_full_context
    if predictions[["pred_baseline", "pred_structured"]].isna().any().any():
        raise ValueError(f"{city}: missing challenger predictions after row_id pairing")
    y = predictions.y_true.to_numpy(float)
    baseline = predictions.pred_baseline.to_numpy(float)
    challenger = predictions.pred_structured.to_numpy(float)
    paired = _paired_cluster_bootstrap(y, challenger, baseline, predictions.h3_res6)
    scope_frame = predictions.copy()
    scope_frame["address_scope"] = scope_frame.address_scope.fillna("other_unknown")
    scope_rows = _segment_metrics(scope_frame, "address_scope")
    locality_rows = _segment_metrics(predictions, "address_locality")
    predictions["newbuild_group"] = np.where(
        pd.to_numeric(predictions.is_newbuilding, errors="coerce").fillna(0) == 1,
        "newbuild",
        "secondary_or_other",
    )
    newbuild_rows = _segment_metrics(predictions, "newbuild_group")
    summary = {
        "city": city,
        "experiment": "ppm2_full_context plus structured allowlisted property features",
        "baseline": "stored pred_ppm2_full_context; baseline models not retrained",
        "rows": len(predictions),
        "row_join": {
            "row_id_unique": bool(predictions.row_id.is_unique),
            "source_row_idx_unique": bool(predictions.source_row_idx.is_unique),
            "offer_id_and_price_verified": True,
        },
        "feature_builder": {
            "api": "build_structured_features(df, city)",
            "columns": list(STRUCTURED_FEATURES),
            "categorical": list(STRUCTURED_CATEGORICAL + STRUCTURED_BINARY),
            "numeric": list(STRUCTURED_NUMERICAL),
            "forbidden_fields_absent": True,
            "description_used": False,
        },
        "model_config": {
            "iterations": ITERATIONS,
            "depth": DEPTH,
            "learning_rate": LEARNING_RATE,
            "loss_function": "MAE",
            "thread_count": min(THREADS, 3),
            "seed": SEED,
            "fold_count": FOLDS,
            "fold_source": "stored recheck split manifest",
        },
        "baseline_oof": _metrics(y, baseline),
        "structured_oof": _metrics(y, challenger),
        "paired_cluster_bootstrap": paired,
        "folds": fold_info,
        "segment_bias": {
            "address_scope": scope_rows,
            "address_locality_min_100": locality_rows,
            "newbuild": newbuild_rows,
        },
    }
    keep = [
        "city",
        "row_id",
        "source_row_idx",
        "offer_id",
        "fold",
        "h3_res6",
        "y_true",
        "pred_ppm2_full_context",
        "pred_structured_full_context",
        "address_locality",
        "address_scope",
        "is_newbuilding",
    ]
    predictions[keep].to_csv(
        results / f"{city}_structured_challenger_oof.csv.gz",
        index=False,
        compression="gzip",
    )
    (results / f"{city}_structured_challenger_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return summary


def _segment_table(rows, title, city):
    grouped = {}
    for row in rows:
        grouped.setdefault(row["segment"], {})[row["model"]] = row
    out = [
        f"### {city}: {title}",
        "",
        "| Сегмент | n | Baseline MAPE | Structured MAPE | Δ MAPE | Baseline bias | Structured bias | Baseline APE>30 | Structured APE>30 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for label, both in sorted(grouped.items()):
        if "baseline" not in both or "structured" not in both:
            continue
        b, c = both["baseline"], both["structured"]
        out.append(
            f"| {label} | {b['n']:,} | {b['MAPE_pct']:.2f}% | {c['MAPE_pct']:.2f}% | {c['MAPE_pct'] - b['MAPE_pct']:+.2f} pp | {b['signed_bias_pct']:+.2f}% | {c['signed_bias_pct']:+.2f}% | {b['APE_over_30_pct']:.2f}% | {c['APE_over_30_pct']:.2f}% |"
        )
    return "\n".join(out)


def _write_report(summaries, output):
    lines = [
        "# Structured-feature challenger: spatial OOF",
        "",
        "Only the `ppm2_full_context + structured allowlist` challenger was trained. Baseline `pred_ppm2_full_context` comes from saved OOF; no baseline or raw model was retrained.",
        "The same 3 spatial H3 res6 folds, training rows, labels and model budget were reused. Structured features use explicit property/building/transport/facility allowlists. No description, target, ID or lifecycle field enters the feature builder/model.",
        "",
        "## Overall paired results",
        "",
        "| City | n | Baseline MAPE | Structured MAPE | Gain (baseline − challenger) | H3 cluster bootstrap 95% CI | Baseline bias | Structured bias | Baseline APE>30 | Structured APE>30 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for s in summaries:
        ci = s["paired_cluster_bootstrap"]["h3_res6_cluster_bootstrap_95_ci"]
        gain = s["paired_cluster_bootstrap"]["mean_gain_pp"]
        lines.append(
            f"| {s['city']} | {s['rows']:,} | {s['baseline_oof']['MAPE_pct']:.4f}% | {s['structured_oof']['MAPE_pct']:.4f}% | {gain:+.4f} pp | [{ci[0]:+.4f}, {ci[1]:+.4f}] | {s['baseline_oof']['signed_bias_pct']:+.3f}% | {s['structured_oof']['signed_bias_pct']:+.3f}% | {s['baseline_oof']['APE_over_30_pct']:.2f}% | {s['structured_oof']['APE_over_30_pct']:.2f}% |"
        )
    pooled_y = sum(s["rows"] for s in summaries)
    pooled_base = (
        sum(s["baseline_oof"]["MAPE_pct"] * s["rows"] for s in summaries) / pooled_y
    )
    pooled_struct = (
        sum(s["structured_oof"]["MAPE_pct"] * s["rows"] for s in summaries) / pooled_y
    )
    lines.append(
        f"| pooled | {pooled_y:,} | {pooled_base:.4f}% | {pooled_struct:.4f}% | {pooled_base - pooled_struct:+.4f} pp | n/a | n/a | n/a | n/a | n/a |"
    )
    for s in summaries:
        city = s["city"]
        lines += [
            "",
            f"## {city}",
            "",
            _segment_table(
                s["segment_bias"]["address_scope"], "Core vs oblast/agglomeration", city
            ),
            "",
            _segment_table(
                s["segment_bias"]["address_locality"],
                "Normalized locality (n ≥ 100)",
                city,
            ),
            "",
            _segment_table(
                s["segment_bias"]["newbuild"], "Newbuild vs secondary/other", city
            ),
            "",
        ]
    lines += [
        "## Interpretation",
        "",
        "Positive paired gain favors structured features. CI is H3 res6 cluster bootstrap on the same saved spatial OOF folds; it is not an independent time-based test. Address locality is an address-prefix normalization heuristic.",
        "",
        "Per-city paired OOF and summaries are saved as `*_structured_challenger_oof.csv.gz` and `*_structured_challenger_summary.json`.",
        "",
    ]
    (output / "structured_challenger_report.md").write_text(
        "\n".join(lines), encoding="utf-8"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--city",
        choices=TARGET_CITIES,
        action="append",
        help="repeat to run selected cities; defaults to all",
    )
    parser.add_argument("--output", type=Path, default=RESULTS)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    cities = args.city or list(TARGET_CITIES)
    summaries = [run_city(city, args.output) for city in cities]
    _write_report(summaries, args.output)
    print(f"wrote {args.output / 'structured_challenger_report.md'}")


if __name__ == "__main__":
    main()
