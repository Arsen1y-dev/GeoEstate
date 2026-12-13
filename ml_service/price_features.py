"""Shared features for training and serving apartment valuations."""

from pathlib import Path

import numpy as np
import pandas as pd

from pipeline.feature_engineering.spatial_metrics import (
    SpatialMetricsEngine,
    latlon_to_cartesian_meters,
)

# Регионально-адаптивные границы фильтрации выбросов (определены по 1%–99% квантилям регионов)
CITY_OUTLIER_BOUNDS = {
    "moscow": {
        "min_price": 2_000_000.0,
        "max_price": 300_000_000.0,
        "min_area": 15.0,
        "max_area": 350.0,
        "min_ppm2": 80_000.0,
        "max_ppm2": 2_500_000.0,
    },
    "spb": {
        "min_price": 1_000_000.0,
        "max_price": 200_000_000.0,
        "min_area": 14.0,
        "max_area": 350.0,
        "min_ppm2": 45_000.0,
        "max_ppm2": 1_500_000.0,
    },
    "saratov": {
        "min_price": 400_000.0,
        "max_price": 60_000_000.0,
        "min_area": 14.0,
        "max_area": 300.0,
        "min_ppm2": 20_000.0,
        "max_ppm2": 600_000.0,
    },
}

LOG_PPM = "log_price_per_m2"
RADII = (350, 2500, 5000)
LAYERS = ("metro", "schools", "parks", "malls", "healthcare")
CLASSES = {"эконом": 1, "комфорт": 2, "комфорт+": 3, "бизнес": 4, "элитный": 5}


def load_spatial_engine(directory: Path, city: str) -> SpatialMetricsEngine:
    return SpatialMetricsEngine(
        {
            kind: pd.read_csv(path, usecols=["lat", "lon"])
            for kind in LAYERS
            if (path := directory / f"{city}_{kind}.csv").exists()
        }
    )


def location_features(frame: pd.DataFrame, engine: SpatialMetricsEngine) -> pd.DataFrame:
    coords = frame[["latitude", "longitude"]].to_numpy(dtype=float)
    valid = np.isfinite(coords).all(axis=1)
    points = latlon_to_cartesian_meters(*coords[valid].T, engine.ref_lat, engine.ref_lon)
    result = pd.DataFrame(index=frame.index)
    for layer in LAYERS:
        tree = engine.trees.get(layer)
        if tree is None or tree.n < 5:
            continue
        for radius in RADII:
            result.loc[valid, f"osm_{layer}_count_{radius}m"] = tree.query_ball_point(
                points, radius, return_length=True
            )
        result.loc[valid, f"osm_{layer}_fifth_m"] = tree.query(points, k=[5])[0].ravel()
    return result


def housing_grade(value) -> int:
    return CLASSES.get(str(value).strip().lower(), 0)


def price_rub(raw, area, minimum: float, target: str):
    if target == LOG_PPM:
        raw = np.exp(raw) * area
    elif target != "price":
        raise ValueError(f"Unknown price target: {target}")
    return np.maximum(minimum, raw)


def contributions_rub(log_base, values, area_index, area, reference_area, minimum):
    """Allocate the total ruble change proportionally to additive log contributions."""
    changes = np.asarray(values, dtype=float).copy()
    changes[area_index] += np.log(area / reference_area)
    base = float(price_rub(log_base, reference_area, minimum, LOG_PPM))
    delta = changes.sum()
    if abs(delta) < 1e-10:
        slope = base if base > minimum else 0.0
    else:
        end = price_rub(log_base + delta, reference_area, minimum, LOG_PPM)
        slope = (end - base) / delta
    return base, changes * slope
