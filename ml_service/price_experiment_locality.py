"""Paired spatial OOF challenger adding address-derived locality categories.

Reuses the exact three validation folds and the stored ppm2_full_context OOF
predictions as its paired baseline. It trains only the augmented challenger;
the raw/reference baseline is never retrained.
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

RESULTS = ROOT / "thesis/experiments/results/recheck"
TARGET_CITIES = ("spb", "saratov")
SEED = 314159
FOLDS = 3
ITERATIONS = 900
DEPTH = 7
LEARNING_RATE = 0.04
THREADS = 5
BOOTSTRAP_REPS = 1000

REGION_HINTS = {
    "spb": (
        "ленинградск",
        "мурино",
        "бугры",
        "кудрово",
        "сертолово",
        "новоселье",
        "всеволож",
        "шушары",
        "парголово",
        "янин",
        "девяткино",
        "колтуши",
        "сестрорецк",
        "пушкин",
    ),
    "saratov": (
        "саратовская обл",
        "энгельс",
        "балаково",
        "вольск",
        "маркс",
        "балашов",
        "жирновск",
        "ер",
    ),
    "moscow": (
        "московск",
        "химки",
        "люберцы",
        "мытищи",
        "балашиха",
        "котельники",
        "подольск",
        "реутов",
        "пушкино",
        "красногорск",
        "корол",
        "щелково",
        "сапроново",
        "зеленоград",
        "троицк",
        "щербинка",
    ),
}
REGION_PREFIX = re.compile(
    r"^(?:московская\s+обл(?:асть)?\.?|ленинградская\s+обл(?:асть)?\.?|саратовская\s+обл(?:асть)?\.?)$",
    re.IGNORECASE,
)
PREFIXES = (
    "городской округ ",
    "городское поселение ",
    "поселок городского типа ",
    "посёлок городского типа ",
    "г.п. ",
    "пгт ",
    "город ",
    "г. ",
    "поселок ",
    "посёлок ",
    "п. ",
    "деревня ",
    "дер. ",
    "д. ",
    "село ",
    "с. ",
    "район ",
    "р-н ",
)
STREET_START = re.compile(
    r"^(?:ул\.?|улица|проспект|пр-т|переулок|пер\.?|шоссе|ш\.?|набережная|наб\.?|бульвар|б-р)\b",
    re.IGNORECASE,
)


def norm_token(text: str) -> str:
    s = (
        unicodedata.normalize("NFKC", str(text or ""))
        .casefold()
        .replace("ё", "е")
        .strip()
    )
    s = re.sub(r"[«»\"'`]+", "", s)
    s = re.sub(r"\s+", " ", s).strip(" ,.;")
    changed = True
    while changed:
        changed = False
        for prefix in PREFIXES:
            if s.startswith(prefix):
                s = s[len(prefix) :].strip(" ,.;")
                changed = True
                break
    return s


def parse_address_features(address: object, city: str) -> tuple[str, str]:
    if not isinstance(address, str) or not address.strip():
        return "unknown", "other_unknown"
    parts = [x.strip() for x in address.split(",") if x.strip()]
    first = norm_token(parts[0]) if parts else ""
    core_names = {
        "spb": ("санкт-петербург", "санкт петербург"),
        "saratov": ("саратов",),
        "moscow": ("москва",),
    }[city]
    if any(first == x or first.startswith(x + " ") for x in core_names):
        return "core_city", "core_city"

    # When address begins with an oblast name, take the following locality token.
    if (
        parts
        and REGION_PREFIX.match(parts[0].casefold().replace("ё", "е"))
        and len(parts) > 1
    ):
        place = norm_token(parts[1])
    else:
        place = first
    if not place or STREET_START.match(place):
        return "unknown", "other_unknown"
    hints = REGION_HINTS[city]
    is_region = any(hint in first or hint in place for hint in hints)
    if city == "saratov" and first == "саратовская область":
        is_region = True
    if is_region:
        return place or "oblast_unspecified", "oblast_agglomeration"
    return place, "other_unknown"


def metric(y: np.ndarray, pred: np.ndarray) -> dict:
    y = np.asarray(y, dtype=float)
    pred = np.maximum(np.asarray(pred, dtype=float), 1.0)
    ape = np.abs(pred - y) / y * 100.0
    signed = (pred - y) / y * 100.0
    return {
        "n": len(y),
        "MAE": float(mean_absolute_error(y, pred)),
        "RMSE": float(mean_squared_error(y, pred) ** 0.5),
        "MAPE_pct": float(ape.mean()),
        "MedAPE_pct": float(np.median(ape)),
        "P90_APE_pct": float(np.quantile(ape, 0.90)),
        "signed_bias_pct": float(signed.mean()),
        "APE_over_30_pct": float(np.mean(ape > 30) * 100),
        "within_20pct_pct": float(np.mean(ape <= 20) * 100),
        "R2": float(r2_score(y, pred)),
    }


def paired_cluster_bootstrap(y, challenger, baseline, h3_groups):
    y = np.asarray(y, dtype=float)
    challenger = np.asarray(challenger, dtype=float)
    baseline = np.asarray(baseline, dtype=float)
    groups = np.asarray(h3_groups, dtype=str)
    uniq, inv = np.unique(groups, return_inverse=True)
    # Positive gain means the locality challenger has lower APE than baseline.
    delta = (np.abs(y - baseline) / y - np.abs(y - challenger) / y) * 100
    g_delta = np.bincount(inv, weights=delta, minlength=len(uniq))
    g_count = np.bincount(inv, minlength=len(uniq))
    rng = np.random.default_rng(SEED)
    samples = rng.integers(0, len(uniq), size=(BOOTSTRAP_REPS, len(uniq)))
    boot = g_delta[samples].sum(axis=1) / g_count[samples].sum(axis=1)
    return {
        "mean_gain_percentage_points": float(delta.mean()),
        "h3_res6_cluster_bootstrap_95_ci": [
            float(np.percentile(boot, 2.5)),
            float(np.percentile(boot, 97.5)),
        ],
        "bootstrap_replicates": BOOTSTRAP_REPS,
        "cluster_count": len(uniq),
        "positive_means_locality_model_lower_ape": True,
    }


def segment_bias(frame, col, min_n=100):
    rows = []
    for label, g in frame.groupby(col, dropna=False, observed=True):
        if len(g) < min_n:
            continue
        for key, pred_col in [
            ("baseline", "pred_baseline"),
            ("locality", "pred_locality"),
        ]:
            e = (g[pred_col] - g.y_true) / g.y_true * 100
            ae = e.abs()
            rows.append(
                {
                    "segment": str(label),
                    "model": key,
                    "n": len(g),
                    "MAPE_pct": float(ae.mean()),
                    "MedAPE_pct": float(ae.median()),
                    "P90_APE_pct": float(ae.quantile(0.9)),
                    "signed_bias_pct": float(e.mean()),
                    "APE_over_30_pct": float((ae > 30).mean() * 100),
                }
            )
    return rows


def run_city(city: str, output: Path):
    data = load(city)
    data["city"] = city
    locality = data.address.map(lambda x: parse_address_features(x, city))
    data["address_locality"] = locality.map(lambda z: z[0])
    data["address_scope"] = locality.map(lambda z: z[1])
    if not data.row_id.is_unique:
        raise ValueError(f"{city}: row_id not unique after same loader")

    oof_path = output / f"{city}_recheck_oof.csv.gz"
    manifest_path = output / f"{city}_recheck_split_manifest.json"
    base = pd.read_csv(oof_path, low_memory=False)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if base.row_id.duplicated().any():
        raise ValueError(f"{city}: duplicate baseline row_id")
    if set(data.row_id) != set(base.row_id):
        raise ValueError(f"{city}: loader and baseline OOF row_id sets differ")
    data_idx = data.set_index("row_id", drop=False)
    if not np.allclose(
        data_idx.loc[base.row_id, "price"].to_numpy(float),
        base.y_true.to_numpy(float),
        rtol=1e-8,
        atol=1,
    ):
        raise ValueError(f"{city}: baseline y_true differs from loaded data")

    features, categorical = feature_sets(data)
    cols = list(features["full_context"]) + ["address_locality", "address_scope"]
    cats = list(dict.fromkeys(categorical + ["address_locality", "address_scope"]))
    pred_by_id = {}
    fold_meta = []
    for fold in manifest["folds"]:
        fold_idx = int(fold["fold"])
        val_ids = set(fold["validation_row_ids"])
        if len(val_ids) != len(fold["validation_row_ids"]):
            raise ValueError(f"{city} fold {fold_idx}: duplicate validation row IDs")
        missing = val_ids - set(data.row_id)
        if missing:
            raise ValueError(
                f"{city} fold {fold_idx}: {len(missing)} IDs absent from loader"
            )
        val = data[data.row_id.isin(val_ids)].copy()
        tr = data[~data.row_id.isin(val_ids)].copy()
        if len(val) != len(base[(base.fold == fold_idx)]):
            raise ValueError(
                f"{city} fold {fold_idx}: baseline and manifest validation sizes differ"
            )
        x_train, x_val = prep(tr, val, cols, cats)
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
            tr._ppm_target.to_numpy(),
            cat_features=[c for c in cats if c in cols],
        )
        elapsed = time.perf_counter() - started
        pred_price = model.predict(x_val) * val.area_total.to_numpy(float)
        for rid, p in zip(val.row_id, pred_price):
            if rid in pred_by_id:
                raise ValueError(
                    f"{city}: row assigned to multiple validation folds: {rid}"
                )
            pred_by_id[rid] = float(p)
        fold_meta.append(
            {
                "fold": fold_idx,
                "n_train": len(tr),
                "n_validation": len(val),
                "validation_h3_res6": fold["validation_h3_res6"],
                "fit_seconds": elapsed,
            }
        )
        print(
            f"[{city}] fold {fold_idx + 1}/{len(manifest['folds'])} done in {elapsed:.1f}s",
            flush=True,
        )
    if set(pred_by_id) != set(base.row_id):
        raise ValueError(
            f"{city}: locality OOF does not cover exactly the baseline row IDs"
        )

    joined = base[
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
    joined["pred_locality_full_context"] = joined.row_id.map(pred_by_id)
    joined["pred_baseline"] = joined.pred_ppm2_full_context
    joined["pred_locality"] = joined.pred_locality_full_context
    joined["address_locality"] = joined.row_id.map(data_idx.address_locality)
    joined["address_scope"] = joined.row_id.map(data_idx.address_scope)
    joined["is_newbuilding"] = joined.row_id.map(data_idx.is_newbuilding)
    joined["area_total"] = joined.row_id.map(data_idx.area_total)
    if joined[["pred_locality", "pred_baseline"]].isna().any().any():
        raise ValueError(f"{city}: missing predictions after row_id join")
    y = joined.y_true.to_numpy(float)
    baseline_pred = joined.pred_baseline.to_numpy(float)
    locality_pred = joined.pred_locality.to_numpy(float)
    groups = joined.h3_res6.astype(str).to_numpy()
    m_base = metric(y, baseline_pred)
    m_local = metric(y, locality_pred)
    summary = {
        "city": city,
        "experiment": "ppm2_full_context plus address_locality and address_scope",
        "baseline": "stored pred_ppm2_full_context; baseline models not retrained",
        "row_join": {
            "n_oof": len(joined),
            "source_row_id_unique": bool(joined.row_id.is_unique),
            "row_id_sets_equal": True,
            "source_row_idx_preserved": True,
        },
        "model_config": {
            "iterations": ITERATIONS,
            "depth": DEPTH,
            "learning_rate": LEARNING_RATE,
            "loss_function": "MAE",
            "thread_count": THREADS,
            "seed": SEED,
            "fold_count": FOLDS,
            "fold_source": "stored recheck split manifest",
        },
        "locality_normalization": {
            "derived_from": "address first municipality token only; no full address/raw text features",
            "features": ["address_locality", "address_scope"],
            "scope_values": sorted(joined.address_scope.dropna().unique().tolist()),
            "locality_unique_count": int(joined.address_locality.nunique()),
        },
        "baseline_oof": m_base,
        "locality_oof": m_local,
        "paired_cluster_bootstrap": paired_cluster_bootstrap(
            y, locality_pred, baseline_pred, groups
        ),
        "folds": fold_meta,
        "segment_bias": {
            "address_scope": segment_bias(joined, "address_scope", min_n=100),
            "address_locality_min_250": segment_bias(
                joined, "address_locality", min_n=250
            ),
            "newbuild": segment_bias(
                joined.assign(
                    newbuild_group=np.where(
                        pd.to_numeric(joined.is_newbuilding, errors="coerce").fillna(0)
                        == 1,
                        "newbuild",
                        "secondary_or_other",
                    )
                ),
                "newbuild_group",
                min_n=100,
            ),
        },
        "predictions_path": f"{city}_locality_challenger_oof.csv.gz",
    }
    prediction_cols = [
        "city",
        "row_id",
        "source_row_idx",
        "offer_id",
        "fold",
        "h3_res6",
        "y_true",
        "pred_ppm2_full_context",
        "pred_locality_full_context",
        "address_locality",
        "address_scope",
        "is_newbuilding",
    ]
    joined[prediction_cols].to_csv(
        output / f"{city}_locality_challenger_oof.csv.gz",
        index=False,
        compression="gzip",
    )
    (output / f"{city}_locality_challenger_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return summary


def md_segment(rows, city):
    out = [
        f"### {city}: bias по сегментам",
        "",
        "Signed bias = mean `(prediction − actual) / actual`; positive means overprediction.",
        "",
        "| Сегмент | n | Baseline MAPE | Locality MAPE | Δ MAPE | Baseline bias | Locality bias | Baseline APE>30 | Locality APE>30 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    grouped = {}
    for r in rows:
        grouped.setdefault(r["segment"], {})[r["model"]] = r
    for segment, g in sorted(grouped.items()):
        if "baseline" not in g or "locality" not in g:
            continue
        b, c = g["baseline"], g["locality"]
        out.append(
            f"| {segment} | {b['n']:,} | {b['MAPE_pct']:.2f}% | {c['MAPE_pct']:.2f}% | {c['MAPE_pct'] - b['MAPE_pct']:+.2f} pp | {b['signed_bias_pct']:+.2f}% | {c['signed_bias_pct']:+.2f}% | {b['APE_over_30_pct']:.2f}% | {c['APE_over_30_pct']:.2f}% |"
        )
    return "\n".join(out)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--city",
        choices=TARGET_CITIES,
        action="append",
        help="repeat to select; default runs both cities",
    )
    p.add_argument("--output", type=Path, default=RESULTS)
    args = p.parse_args()
    cities = args.city or list(TARGET_CITIES)
    summaries = [run_city(city, args.output) for city in cities]
    report = [
        "# Locality-feature challenger: spatial OOF",
        "",
        "Only the `ppm2_full_context + address_locality + address_scope` challenger was trained. The stored `pred_ppm2_full_context` is the paired baseline; no raw model or baseline model was retrained.",
        "The same three H3 res6 validation folds and train/validation rows were loaded from each saved recheck manifest. Source population and OOF rows were matched by row_id; source_row_idx remains present in output. Hyperparameters match recheck: 900 trees, depth 7, learning rate 0.04, MAE, five threads, seed 314159.",
        "Address features are only a normalized locality token and a coarse core/oblast/agglomeration/other group. No raw address, description, or free text was supplied to CatBoost.",
        "",
        "## Overall paired results",
        "",
        "| City | n | Baseline MAPE | Locality MAPE | Gain (baseline − challenger) | H3 cluster bootstrap 95% CI | Baseline bias | Locality bias | Baseline APE>30 | Locality APE>30 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for s in summaries:
        ci = s["paired_cluster_bootstrap"]["h3_res6_cluster_bootstrap_95_ci"]
        gain = s["paired_cluster_bootstrap"]["mean_gain_percentage_points"]
        report.append(
            f"| {s['city']} | {s['baseline_oof']['n']:,} | {s['baseline_oof']['MAPE_pct']:.4f}% | {s['locality_oof']['MAPE_pct']:.4f}% | {gain:+.4f} pp | [{ci[0]:+.4f}, {ci[1]:+.4f}] | {s['baseline_oof']['signed_bias_pct']:+.3f}% | {s['locality_oof']['signed_bias_pct']:+.3f}% | {s['baseline_oof']['APE_over_30_pct']:.2f}% | {s['locality_oof']['APE_over_30_pct']:.2f}% |"
        )
        report.extend(
            [
                "",
                md_segment(s["segment_bias"]["address_scope"], s["city"]),
                "",
                md_segment(s["segment_bias"]["address_locality_min_250"], s["city"]),
                "",
                md_segment(s["segment_bias"]["newbuild"], s["city"]),
                "",
            ]
        )
    report += [
        "## Interpretation",
        "",
        "The clustered interval is paired by H3 res6 block: a positive gain favors locality features. This is a fixed-fold experiment on the existing saved listings, not a new independent temporal holdout. Locality parsing is a deterministic address-prefix heuristic and should be audited by the supplied segment counts before production use.",
        "Per-city JSON and paired predictions are saved as `*_locality_challenger_summary.json` and `*_locality_challenger_oof.csv.gz`.",
        "",
    ]
    path = args.output / "locality_challenger_report.md"
    path.write_text("\n".join(report), encoding="utf-8")
    print(f"wrote {path}")


if __name__ == "__main__":
    main()
