"""Leakage-aware price-model experiment isolated from production models."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from catboost import CatBoostRegressor
from scipy.spatial import cKDTree
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ml_service.trainer import (
    BASELINE_CATEGORICAL_BINARY_FEATURES,
    BASELINE_NUMERICAL_FEATURES,
    CITY_OUTLIER_BOUNDS,
    GEO_SPATIAL_FEATURES,
    H3_CATEGORICAL_FEATURES,
    LEGACY_RUS_TO_ENG,
    NLP_REGEX_FEATURES,
    _coerce_binary_series,
)

CITIES = ("moscow", "spb", "saratov")
SEED = 271828
OUTER_SHARE = 0.20
DEV_SPLITS = 3
ITERATIONS = 80
THREADS = 5


def load(city):
    p = ROOT / "data/processed" / city / "enriched_listings.csv"
    d = pd.read_csv(p, low_memory=False)
    d.insert(0, "source_row_idx", np.arange(len(d), dtype=np.int64))
    d = d.rename(
        columns={k: v for k, v in LEGACY_RUS_TO_ENG.items() if k in d and v not in d}
    )
    d = d.loc[:, ~d.columns.duplicated()].copy()
    if "offer_id" not in d:
        raise ValueError(f"{p}: offer_id missing")
    d["row_id"] = (
        city
        + ":"
        + d.offer_id.astype(str)
        + ":"
        + d.groupby("offer_id", dropna=False).cumcount().astype(str)
    )
    for c in [
        "price",
        "area_total",
        *BASELINE_NUMERICAL_FEATURES,
        *GEO_SPATIAL_FEATURES,
        "latitude",
        "longitude",
    ]:
        if c in d:
            d[c] = pd.to_numeric(d[c], errors="coerce")
    for c in [*BASELINE_CATEGORICAL_BINARY_FEATURES, *NLP_REGEX_FEATURES]:
        if c in d:
            d[c] = _coerce_binary_series(d[c])
    if "is_share" in d:
        d = d[_coerce_binary_series(d.is_share) == 0].copy()
    b = CITY_OUTLIER_BOUNDS[city]
    ppm = d.price / d.area_total.replace(0, np.nan)
    m = (
        d.price.between(b["min_price"], b["max_price"])
        & d.area_total.between(b["min_area"], b["max_area"])
        & ppm.between(b["min_ppm2"], b["max_ppm2"])
    )
    d = d[m].copy().reset_index(drop=True)
    d["_ppm_target"] = d.price / d.area_total
    for c in H3_CATEGORICAL_FEATURES:
        if c not in d:
            d[c] = "missing"
        d[c] = d[c].fillna("missing").astype(str)
    return d


def groups6(d):
    import h3

    def f(x):
        try:
            return (
                h3.cell_to_parent(str(x), 6) if h3.is_valid_cell(str(x)) else "missing"
            )
        except (h3.H3BaseException, ValueError, TypeError):
            return "missing"

    g = d.h3_res8.map(f)
    if g.nunique() < 5:
        raise ValueError("Need >=5 valid H3 res6 blocks")
    return g


def splits(d):
    g = groups6(d)
    ordered = sorted(
        g.unique(), key=lambda x: hashlib.sha256(f"{SEED}:{x}".encode()).hexdigest()
    )
    outer_groups = set(ordered[: max(1, round(len(ordered) * OUTER_SHARE))])
    outer = np.flatnonzero(g.isin(outer_groups))
    dev = np.flatnonzero(~g.isin(outer_groups))
    dg = sorted(
        set(g.iloc[dev]),
        key=lambda x: hashlib.sha256(f"dev:{SEED}:{x}".encode()).hexdigest(),
    )
    parts = np.array_split(np.asarray(dg, dtype=object), DEV_SPLITS)
    folds = []
    for p in parts:
        va = np.flatnonzero(g.isin(p).to_numpy() & np.isin(np.arange(len(d)), dev))
        tr = np.flatnonzero(
            np.isin(np.arange(len(d)), dev) & ~np.isin(np.arange(len(d)), va)
        )
        folds.append((tr, va))
    return dev, outer, folds, g, outer_groups


def metric(y, p):
    y = np.asarray(y)
    p = np.maximum(np.asarray(p), 1.0)
    return {
        "n": len(y),
        "MAE": float(mean_absolute_error(y, p)),
        "RMSE": float(mean_squared_error(y, p) ** 0.5),
        "MAPE_pct": float(np.mean(np.abs(y - p) / y) * 100),
        "R2": float(r2_score(y, p)),
    }


def feature_sets(d):
    tab = [
        c
        for c in BASELINE_NUMERICAL_FEATURES + BASELINE_CATEGORICAL_BINARY_FEATURES
        if c in d
    ]
    geo = [c for c in GEO_SPATIAL_FEATURES + H3_CATEGORICAL_FEATURES if c in d]
    text = [c for c in NLP_REGEX_FEATURES if c in d]
    context = [
        c
        for c in [
            "latitude",
            "longitude",
            "housing_class",
            "developer",
            "residential_complex",
            "completion_term",
        ]
        if c in d
    ]
    ban = {
        "price",
        "price_old",
        "price_per_m2",
        "_ppm_target",
        "offer_id",
        "row_id",
        "is_closed",
        "days_on_market",
        "closed_at",
        "first_seen_at",
        "last_checked_at",
        "parsed_at",
        "publication_date",
        "price_change_pct",
        "address",
        "url",
        "description",
        "title",
        "seller_name",
        "seller_type",
        "views_count",
        "photos_count",
        "completeness_score",
    }
    sets = {
        "tab": tab,
        "tab_geo": tab + geo,
        "tab_text": tab + text,
        "full": tab + geo + text,
        "full_context": tab + geo + text + context,
    }
    sets = {
        k: list(dict.fromkeys(c for c in v if c not in ban)) for k, v in sets.items()
    }
    cats = [
        c
        for c in H3_CATEGORICAL_FEATURES
        + ["housing_class", "developer", "residential_complex", "completion_term"]
        if c in d
    ]
    return sets, cats


def prep(tr, te, cols, cats):
    a = tr[cols].copy()
    b = te[cols].copy()
    for c in cols:
        if c in cats:
            a[c] = a[c].fillna("missing").astype(str)
            b[c] = b[c].fillna("missing").astype(str)
        else:
            med = pd.to_numeric(a[c], errors="coerce").median()
            med = med if np.isfinite(med) else 0.0
            a[c] = pd.to_numeric(a[c], errors="coerce").fillna(med)
            b[c] = pd.to_numeric(b[c], errors="coerce").fillna(med)
    return a, b


def fit(tr, te, cols, cats, mode, save=None, iterations=ITERATIONS, learning_rate=0.06):
    x, z = prep(tr, te, cols, cats)
    y = (
        tr.price.to_numpy()
        if mode == "raw"
        else np.log(tr.price.to_numpy())
        if mode == "log"
        else tr._ppm_target.to_numpy()
    )
    model = CatBoostRegressor(
        iterations=iterations,
        depth=7,
        learning_rate=learning_rate,
        loss_function="MAE",
        thread_count=THREADS,
        verbose=False,
        random_seed=SEED,
        allow_writing_files=False,
    )
    model.fit(x, y, cat_features=[c for c in cats if c in cols])
    raw = model.predict(z)
    p = (
        np.exp(np.clip(raw, 10, 22))
        if mode == "log"
        else raw * te.area_total.to_numpy()
        if mode == "ppm2"
        else raw
    )
    if save:
        model.save_model(str(save))
    return p, model


def nearest_median(tr, te, k=20):
    # Local comparable baseline: nearest training listings only, coordinate conversion to local km.
    def coords(d):
        lat = pd.to_numeric(d.latitude, errors="coerce").to_numpy()
        lon = pd.to_numeric(d.longitude, errors="coerce").to_numpy()
        # Both datasets use the same train-derived longitude scale.
        train_latitude = pd.to_numeric(tr.latitude, errors="coerce").median()
        return np.c_[lat * 111.32, lon * 111.32 * np.cos(np.deg2rad(train_latitude))]

    a = coords(tr)
    b = coords(te)
    ok = np.isfinite(a).all(1) & np.isfinite(tr._ppm_target.to_numpy())
    if ok.sum() < 1:
        return (
            np.full(len(te), float(tr._ppm_target.median())) * te.area_total.to_numpy()
        )
    tree = cKDTree(a[ok])
    vals = tr._ppm_target.to_numpy()[ok]
    ppm = np.full(len(te), float(np.median(vals)))
    valid = np.isfinite(b).all(1)
    if valid.any():
        _, ix = tree.query(b[valid], k=min(k, ok.sum()))
        ix = np.asarray(ix)
        ix = ix[:, None] if ix.ndim == 1 else ix
        ppm[valid] = np.median(vals[ix], axis=1)
    return ppm * te.area_total.to_numpy()


def records(d, idx, g, split, fold, model, pred):
    s = d.iloc[idx]
    out = pd.DataFrame(
        {
            "city": s.city if "city" in s else "",
            "row_id": s.row_id.to_numpy(),
            "source_row_idx": s.source_row_idx.to_numpy(),
            "offer_id": s.offer_id.to_numpy(),
            "split": split,
            "fold": fold,
            "model": model,
            "y_true": s.price.to_numpy(),
            "y_pred": pred,
            "h3_res6": g.iloc[idx].to_numpy(),
        }
    )
    for c in [
        "latitude",
        "longitude",
        "address",
        "rooms",
        "area_total",
        "residential_complex",
        "housing_class",
        "is_newbuilding",
        "building_year",
        "dist_center_km",
        "source",
    ]:
        if c in s:
            out[c] = s[c].to_numpy()
    return out


def run_city(city, out):
    d = load(city)
    dev, outer, folds, g, outer_groups = splits(d)
    sets, cats = feature_sets(d)
    d["city"] = city
    # Ensure duplicate offer identifiers cannot straddle development and outer partitions.
    overlap = set(d.iloc[dev].offer_id.astype(str)) & set(
        d.iloc[outer].offer_id.astype(str)
    )
    if overlap:
        raise ValueError(
            f"{city}: {len(overlap)} offer_id values cross development/outer splits"
        )
    out.mkdir(parents=True, exist_ok=True)
    manifest = {
        "city": city,
        "seed": SEED,
        "outer_row_ids": d.iloc[outer].row_id.tolist(),
        "development_row_ids": d.iloc[dev].row_id.tolist(),
        "outer_h3_res6": sorted(outer_groups),
        "folds": [
            {
                "fold": i,
                "train_row_ids": d.iloc[a].row_id.tolist(),
                "validation_row_ids": d.iloc[b].row_id.tolist(),
                "validation_h3_res6": sorted(g.iloc[b].unique()),
            }
            for i, (a, b) in enumerate(folds)
        ],
    }
    (out / f"{city}_split_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
    )
    specs = [
        (f"CatBoost_{m}_{s}", s, m)
        for s in ["tab", "tab_geo", "tab_text", "full", "full_context"]
        for m in ["raw"]
    ] + [(f"CatBoost_{m}_full", "full", m) for m in ["log", "ppm2"]]
    allrec = []
    summary = {
        "city": city,
        "rows_after_filters": len(d),
        "dev_n": len(dev),
        "outer_n": len(outer),
        "outer_share": len(outer) / len(d),
        "h3_res6_blocks": int(g.nunique()),
        "iterations": ITERATIONS,
        "thread_count": THREADS,
        "seed": SEED,
        "models": {},
    }
    for name, fs, mode in specs:
        oo = np.full(len(d), np.nan)
        for fi, (tr, va) in enumerate(folds):
            p, _ = fit(d.iloc[tr], d.iloc[va], sets[fs], cats, mode)
            oo[va] = p
            allrec.append(records(d, va, g, "development_oof", fi, name, p))
        summary["models"][name] = {
            "development_oof": metric(d.price.iloc[dev], oo[dev]),
            "features": sets[fs],
        }
    # training-only nearest-neighbor local price/m2 baseline, cross-fit on identical dev folds
    oo = np.full(len(d), np.nan)
    for fi, (tr, va) in enumerate(folds):
        p = nearest_median(d.iloc[tr], d.iloc[va])
        oo[va] = p
        allrec.append(
            records(d, va, g, "development_oof", fi, "Nearest20_training_only_ppm2", p)
        )
    summary["models"]["Nearest20_training_only_ppm2"] = {
        "development_oof": metric(d.price.iloc[dev], oo[dev]),
        "features": ["latitude", "longitude", "area_total"],
    }
    # Freeze selection using only development OOF MAPE; now and only now fit selected model on dev and inspect outer once.
    selected = min(
        summary["models"],
        key=lambda n: summary["models"][n]["development_oof"]["MAPE_pct"],
    )
    summary["selected_model_by_development_oof_mape"] = selected
    if selected == "Nearest20_training_only_ppm2":
        pred = nearest_median(d.iloc[dev], d.iloc[outer])
        cols = []
        mode = "nearest20"
    else:
        _, fs, mode = next(x for x in specs if x[0] == selected)
        cols = sets[fs]
        pmodel = out / f"{city}_selected_model.cbm"
        pred, _model = fit(d.iloc[dev], d.iloc[outer], cols, cats, mode, pmodel)
    summary["models"][selected]["outer_holdout_once"] = metric(
        d.price.iloc[outer], pred
    )
    allrec.append(records(d, outer, g, "outer_holdout_once", -1, selected, pred))
    # Preregistered outer references: fixed raw/full experimental budget and production trainer budget.
    if selected == "CatBoost_raw_full":
        ref80 = pred
    else:
        ref80, _ = fit(
            d.iloc[dev],
            d.iloc[outer],
            sets["full"],
            cats,
            "raw",
            out / f"{city}_raw_full_reference_80.cbm",
            ITERATIONS,
            0.06,
        )
    summary["models"]["CatBoost_raw_full_reference_80"] = {
        "outer_holdout_reference": metric(d.price.iloc[outer], ref80),
        "iterations": ITERATIONS,
        "features": sets["full"],
    }
    allrec.append(
        records(
            d,
            outer,
            g,
            "outer_holdout_reference",
            -1,
            "CatBoost_raw_full_reference_80",
            ref80,
        )
    )
    prod900, _ = fit(
        d.iloc[dev],
        d.iloc[outer],
        sets["full"],
        cats,
        "raw",
        out / f"{city}_production_config_reference_900.cbm",
        900,
        0.04,
    )
    summary["models"]["CatBoost_production_config_reference_900"] = {
        "outer_holdout_reference": metric(d.price.iloc[outer], prod900),
        "iterations": 900,
        "features": sets["full"],
    }
    allrec.append(
        records(
            d,
            outer,
            g,
            "outer_holdout_reference",
            -1,
            "CatBoost_production_config_reference_900",
            prod900,
        )
    )
    yt = d.price.iloc[outer].to_numpy()
    groups_outer = g.iloc[outer].to_numpy()
    rng = np.random.default_rng(SEED)
    uniq = np.unique(groups_outer)
    deltas = []
    for _ in range(500):
        sampled = rng.choice(uniq, size=len(uniq), replace=True)
        ii = np.concatenate([np.flatnonzero(groups_outer == grp) for grp in sampled])
        deltas.append(
            float(
                np.mean(
                    np.abs(yt[ii] - ref80[ii]) / yt[ii]
                    - np.abs(yt[ii] - pred[ii]) / yt[ii]
                )
                * 100
            )
        )
    summary["paired_outer_mape_gain_selected_vs_raw_full_80"] = {
        "percentage_points_positive_means_selected_better": float(
            np.mean(np.abs(yt - ref80) / yt - np.abs(yt - pred) / yt) * 100
        ),
        "h3_res6_cluster_bootstrap_95_ci": [
            float(np.percentile(deltas, 2.5)),
            float(np.percentile(deltas, 97.5)),
        ],
        "bootstrap_replicates": 500,
    }
    numeric = [c for c in cols if c not in cats]
    medians = {
        c: float(pd.to_numeric(d.iloc[dev][c], errors="coerce").median())
        if pd.to_numeric(d.iloc[dev][c], errors="coerce").notna().any()
        else 0.0
        for c in numeric
    }
    model_file = out / f"{city}_selected_model.cbm"
    contract = {
        "city": city,
        "selected_model": selected,
        "feature_columns": cols,
        "categorical_columns": [c for c in cats if c in cols],
        "numeric_imputation_medians": medians,
        "categorical_missing_value": "missing",
        "target_transform": mode,
        "prediction_transform": "exp(clipped log price)"
        if mode == "log"
        else "ppm2 * area_total"
        if mode == "ppm2"
        else "identity",
        "iterations": ITERATIONS,
        "seed": SEED,
        "selection": "minimum development OOF MAPE",
        "outer_used_once_for_selected_model": True,
        "source_csv": str(ROOT / "data/processed" / city / "enriched_listings.csv"),
        "model_artifact": model_file.name if model_file.exists() else None,
        "model_sha256": hashlib.sha256(model_file.read_bytes()).hexdigest()
        if model_file.exists()
        else None,
    }
    (out / f"{city}_prediction_contract.json").write_text(
        json.dumps(contract, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    pd.concat(allrec, ignore_index=True).to_csv(
        out / f"{city}_predictions.csv.gz", index=False, compression="gzip"
    )
    (out / f"{city}_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        city,
        "selected",
        selected,
        "dev",
        summary["models"][selected]["development_oof"],
        "outer",
        summary["models"][selected]["outer_holdout_once"],
        flush=True,
    )
    return summary


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cities", nargs="+", default=CITIES, choices=CITIES)
    ap.add_argument("--output", type=Path, default=ROOT / "thesis/experiments/results")
    a = ap.parse_args()
    ss = []
    for city in a.cities:
        ss.append(run_city(city, a.output))
    (a.output / "all_cities_summary.json").write_text(
        json.dumps(ss, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    rows = []
    for s in ss:
        for name, model_metrics in s["models"].items():
            for split, values in model_metrics.items():
                if isinstance(values, dict) and "MAPE_pct" in values:
                    rows.append(
                        {"city": s["city"], "model": name, "split": split, **values}
                    )
    pd.DataFrame(rows).to_csv(a.output / "metrics.csv", index=False)


if __name__ == "__main__":
    main()
