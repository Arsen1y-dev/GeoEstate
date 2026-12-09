"""
Spatial metrics and Uber H3 hexagonal grid feature engineering.
Computes H3 indices, distances to nearest POIs via KD-Trees,
POI catchment density, and integral Urban Quality Index Q(h).
"""

import numpy as np
import pandas as pd
import h3
from scipy.spatial import cKDTree
from typing import Any, Dict, List, Optional, Tuple
import logging

logger = logging.getLogger(__name__)

EARTH_RADIUS_M = 6371000.0


def latlon_to_cartesian_meters(lat_deg: np.ndarray, lon_deg: np.ndarray, ref_lat: float, ref_lon: float) -> np.ndarray:
    """
    Projects latitude/longitude (in degrees) to local metric coordinates (x, y in meters)
    using equirectangular projection centered at (ref_lat, ref_lon).
    Fast and accurate for metropolitan scale (< 100km).
    """
    lat_rad = np.radians(lat_deg)
    lon_rad = np.radians(lon_deg)
    ref_lat_rad = np.radians(ref_lat)
    ref_lon_rad = np.radians(ref_lon)

    x = EARTH_RADIUS_M * (lon_rad - ref_lon_rad) * np.cos(ref_lat_rad)
    y = EARTH_RADIUS_M * (lat_rad - ref_lat_rad)
    return np.column_stack([x, y])


class SpatialMetricsEngine:
    def __init__(self, poi_data: Dict[str, pd.DataFrame]):
        """
        :param poi_data: Dictionary mapping category name (e.g. 'metro', 'schools', 'parks', 'malls', 'healthcare')
                         to a DataFrame with columns ['lat', 'lon'].
        """
        self.poi_data = poi_data
        self.trees: Dict[str, cKDTree] = {}
        self.ref_lat: float = 55.75
        self.ref_lon: float = 37.61
        self._init_trees()

    def _init_trees(self):
        # Determine center point across all available POIs
        all_lats, all_lons = [], []
        for df in self.poi_data.values():
            if not df.empty and "lat" in df.columns and "lon" in df.columns:
                all_lats.extend(df["lat"].dropna().values)
                all_lons.extend(df["lon"].dropna().values)

        if all_lats:
            self.ref_lat = float(np.median(all_lats))
            self.ref_lon = float(np.median(all_lons))

        for cat, df in self.poi_data.items():
            if df.empty or "lat" not in df.columns or "lon" not in df.columns:
                continue
            clean_df = df.dropna(subset=["lat", "lon"])
            coords_m = latlon_to_cartesian_meters(
                clean_df["lat"].values, clean_df["lon"].values, self.ref_lat, self.ref_lon
            )
            self.trees[cat] = cKDTree(coords_m)
            logger.info(f"Initialized spatial index for {cat}: {len(coords_m)} POI points")

    def assign_h3_indices(
        self,
        df: pd.DataFrame,
        lat_col: str = "Широта",
        lon_col: str = "Долгота",
        resolutions: Tuple[int, ...] = (8, 9),
    ) -> pd.DataFrame:
        """
        Assigns H3 hexagon IDs at resolution 8 (~460m) and resolution 9 (~174m) by default.
        """
        df = df.copy()

        def _get_h3(lat, lon, res):
            try:
                if pd.isna(lat) or pd.isna(lon):
                    return None
                return h3.latlng_to_cell(float(lat), float(lon), res)
            except Exception:
                return None

        for res in resolutions:
            df[f"h3_res{res}"] = [_get_h3(lat, lon, res) for lat, lon in zip(df[lat_col], df[lon_col])]
        return df

    def compute_poi_distances_and_counts(
        self,
        df: pd.DataFrame,
        lat_col: str = "Широта",
        lon_col: str = "Долгота",
        radius_m: float = 1000.0
    ) -> pd.DataFrame:
        """
        For each point in df, computes:
          - dist_{cat}_m: Distance in meters to nearest POI in each category.
          - count_{cat}_{radius}m: Number of POIs within catchment radius.
        """
        df = df.copy()
        valid_mask = df[lat_col].notna() & df[lon_col].notna()

        lats = df.loc[valid_mask, lat_col].astype(float).values
        lons = df.loc[valid_mask, lon_col].astype(float).values

        if len(lats) == 0:
            return df

        points_m = latlon_to_cartesian_meters(lats, lons, self.ref_lat, self.ref_lon)

        for cat, tree in self.trees.items():
            dist_col = f"dist_{cat}_m"
            count_col = f"count_{cat}_{int(radius_m)}m"

            df[dist_col] = np.nan
            df[count_col] = 0

            # 1. Nearest neighbor distance
            distances, _ = tree.query(points_m, k=1)
            df.loc[valid_mask, dist_col] = distances

            # 2. Count within radius
            counts = tree.query_ball_point(points_m, r=radius_m, return_length=True)
            df.loc[valid_mask, count_col] = counts

        return df

    def compute_urban_quality_index(
        self,
        df: pd.DataFrame,
        weights: Optional[Dict[str, float]] = None
    ) -> pd.DataFrame:
        """
        Computes the integral Location Quality Index Q(h) in [0, 100]:
        Q(h) = sum(w_k * phi_k) * 100
        where phi_k considers proximity (exponential decay) and local availability.
        """
        df = df.copy()
        if weights is None:
            # Default weights if category is present
            weights = {
                "metro": 0.35,
                "schools": 0.20,
                "parks": 0.15,
                "malls": 0.15,
                "healthcare": 0.15
            }

        # Reference distance decay (meters)
        ref_distances = {
            "metro": 1200.0,
            "schools": 800.0,
            "parks": 900.0,
            "malls": 1000.0,
            "healthcare": 1000.0
        }

        # Normalize weights to available categories
        active_cats = [cat for cat in weights if f"dist_{cat}_m" in df.columns]
        if not active_cats:
            df["urban_quality_index"] = np.nan
            return df

        total_w = sum(weights[c] for c in active_cats)
        norm_weights = {c: weights[c] / total_w for c in active_cats}

        score = np.zeros(len(df))
        for cat in active_cats:
            dist = df[f"dist_{cat}_m"].fillna(10000.0).values
            count = df[f"count_{cat}_1000m"].fillna(0).values if f"count_{cat}_1000m" in df.columns else 0

            ref_d = ref_distances.get(cat, 1000.0)
            # Proximity factor [0, 1]
            f_dist = np.exp(-dist / ref_d)
            # Density factor [0, 1]
            f_density = 1.0 - np.exp(-count / 3.0)

            phi = 0.6 * f_dist + 0.4 * f_density
            score += norm_weights[cat] * phi

        df["urban_quality_index"] = np.round(score * 100.0, 2)
        return df

    @staticmethod
    def _coerce_is_closed(series: pd.Series) -> pd.Series:
        """Normalizes boolean/int/string is_closed column to 0/1 integer Series."""
        if pd.api.types.is_bool_dtype(series):
            return series.astype(int)
        if pd.api.types.is_numeric_dtype(series):
            return (series.fillna(0).astype(float) > 0).astype(int)
        return (
            series.fillna("")
            .astype(str)
            .str.strip()
            .str.lower()
            .isin({"1", "true", "yes", "да"})
            .astype(int)
        )

    def aggregate_h3_statistics(
        self,
        df: pd.DataFrame,
        h3_col: Optional[str] = None,
        price_col: str = "price_per_m2",
        resolution: int = 8,
        slice_type: str = "all",
    ) -> pd.DataFrame:
        """
        Aggregates stats per H3 hexagon including market liquidity (closed share) and lifecycle metrics.
        Supports slice_type in ('all', 'active', 'closed') and both English and legacy Russian schemas.
        """
        slice_norm = (slice_type or "all").strip().lower()
        if slice_norm not in ("all", "active", "closed"):
            raise ValueError(f"Unsupported slice_type '{slice_type}'. Must be 'all', 'active', or 'closed'.")

        target_h3_col = h3_col or f"h3_res{resolution}"
        work_df = df.copy()

        # Compute H3 column on the fly if requested resolution is missing but coordinates exist
        if target_h3_col not in work_df.columns:
            lat_c = "latitude" if "latitude" in work_df.columns else ("lat" if "lat" in work_df.columns else "Широта")
            lon_c = "longitude" if "longitude" in work_df.columns else ("lon" if "lon" in work_df.columns else "Долгота")
            if lat_c in work_df.columns and lon_c in work_df.columns:
                res_num = int(target_h3_col.replace("h3_res", "")) if target_h3_col.startswith("h3_res") else resolution
                work_df = self.assign_h3_indices(work_df, lat_col=lat_c, lon_col=lon_c, resolutions=(res_num,))
            else:
                return pd.DataFrame()

        valid_df = work_df.dropna(subset=[target_h3_col]).copy()
        valid_df = valid_df[valid_df[target_h3_col].astype(str).str.strip() != ""]
        if valid_df.empty:
            return pd.DataFrame()

        # Ensure standard ID column for counting
        if "ID" not in valid_df.columns:
            if "offer_id" in valid_df.columns:
                valid_df["ID"] = valid_df["offer_id"]
            else:
                valid_df["ID"] = np.arange(len(valid_df))

        # Resolve price per m2 column
        actual_price_col = price_col
        if actual_price_col not in valid_df.columns:
            if "price_per_m2" in valid_df.columns:
                actual_price_col = "price_per_m2"
            elif "Цена за м²" in valid_df.columns:
                actual_price_col = "Цена за м²"
            elif "price" in valid_df.columns and "area_total" in valid_df.columns:
                valid_df["price_per_m2"] = pd.to_numeric(valid_df["price"], errors="coerce") / pd.to_numeric(
                    valid_df["area_total"], errors="coerce"
                ).replace(0, np.nan)
                actual_price_col = "price_per_m2"

        if actual_price_col in valid_df.columns:
            valid_df[actual_price_col] = pd.to_numeric(valid_df[actual_price_col], errors="coerce")

        # Lifecycle fields: is_closed & days_on_market
        if "is_closed" in valid_df.columns:
            valid_df["is_closed_int"] = self._coerce_is_closed(valid_df["is_closed"])
        else:
            valid_df["is_closed_int"] = 0

        if "days_on_market" in valid_df.columns:
            valid_df["dom_num"] = pd.to_numeric(valid_df["days_on_market"], errors="coerce").fillna(0.0)
        else:
            valid_df["dom_num"] = 0.0

        # Compute full-hex liquidity stats across ALL listings in each hexagon before slicing
        hex_pop = (
            valid_df.groupby(target_h3_col)
            .agg(
                total_in_hex=("is_closed_int", "count"),
                closed_count=("is_closed_int", "sum"),
            )
            .reset_index()
        )
        hex_pop["closed_count"] = hex_pop["closed_count"].astype(int)
        hex_pop["active_count"] = (hex_pop["total_in_hex"] - hex_pop["closed_count"]).astype(int)
        hex_pop["liquidity_pct"] = np.round(
            hex_pop["closed_count"] / np.maximum(hex_pop["total_in_hex"], 1) * 100.0, 2
        )

        # Filter slice for price/quality/DOM aggregation
        if slice_norm == "active":
            slice_df = valid_df[valid_df["is_closed_int"] == 0].copy()
        elif slice_norm == "closed":
            slice_df = valid_df[valid_df["is_closed_int"] == 1].copy()
        else:
            slice_df = valid_df

        if slice_df.empty:
            return pd.DataFrame()

        agg_dict: Dict[str, Any] = {
            "ID": "count",
            "dom_num": ["median", "mean"],
        }
        if actual_price_col in slice_df.columns:
            agg_dict[actual_price_col] = ["median", "mean", "std"]
        if "urban_quality_index" in slice_df.columns:
            slice_df["urban_quality_index"] = pd.to_numeric(slice_df["urban_quality_index"], errors="coerce")
            agg_dict["urban_quality_index"] = "mean"

        h3_stats = slice_df.groupby(target_h3_col).agg(agg_dict)
        h3_stats.columns = ["_".join(c).strip("_") for c in h3_stats.columns]
        h3_stats = h3_stats.reset_index()

        # Rename standardized columns
        h3_stats["listings_count"] = h3_stats["ID_count"].astype(int)
        h3_stats["median_days_on_market"] = np.round(h3_stats["dom_num_median"].fillna(0.0), 1)
        h3_stats["avg_days_on_market"] = np.round(h3_stats["dom_num_mean"].fillna(0.0), 1)
        h3_stats = h3_stats.drop(columns=["dom_num_median", "dom_num_mean"])

        if f"{actual_price_col}_median" in h3_stats.columns:
            h3_stats["price_per_m2_median"] = h3_stats[f"{actual_price_col}_median"]
            h3_stats["price_per_m2_mean"] = h3_stats[f"{actual_price_col}_mean"]
            h3_stats["price_per_m2_std"] = h3_stats[f"{actual_price_col}_std"].fillna(0.0)
            # Legacy Russian compatibility columns
            h3_stats["Цена за м²_median"] = h3_stats["price_per_m2_median"]
            h3_stats["Цена за м²_mean"] = h3_stats["price_per_m2_mean"]
            h3_stats["Цена за м²_std"] = h3_stats["price_per_m2_std"]
        else:
            h3_stats["price_per_m2_median"] = 0.0
            h3_stats["price_per_m2_mean"] = 0.0
            h3_stats["price_per_m2_std"] = 0.0

        if "urban_quality_index_mean" not in h3_stats.columns:
            h3_stats["urban_quality_index_mean"] = 0.0
        else:
            h3_stats["urban_quality_index_mean"] = np.round(h3_stats["urban_quality_index_mean"].fillna(0.0), 2)

        # Merge full-hex liquidity columns
        h3_stats = h3_stats.merge(
            hex_pop[[target_h3_col, "active_count", "closed_count", "liquidity_pct"]],
            on=target_h3_col,
            how="left",
        )
        h3_stats["slice_type"] = slice_norm

        # Calculate centroid & boundary polygon for each cell
        centroids_lat, centroids_lon, boundaries = [], [], []
        for cell in h3_stats[target_h3_col]:
            try:
                lat, lon = h3.cell_to_latlng(cell)
                boundary = h3.cell_to_boundary(cell)  # list of (lat, lng) tuples
                centroids_lat.append(lat)
                centroids_lon.append(lon)
                boundaries.append(boundary)
            except Exception:
                centroids_lat.append(None)
                centroids_lon.append(None)
                boundaries.append(None)

        h3_stats["centroid_lat"] = centroids_lat
        h3_stats["centroid_lon"] = centroids_lon
        h3_stats["boundary"] = boundaries

        return h3_stats
