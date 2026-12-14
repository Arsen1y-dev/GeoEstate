"""Expose only attributable per-city validation numbers from saved local training reports."""

import json
from datetime import date
from pathlib import Path

from fastapi import APIRouter

from .market_city import City, ENGELS, LEGACY_CITIES
from .valuation_catalog import _number

ARTIFACTS = Path(__file__).resolve().parents[1] / 'models'
router = APIRouter(prefix='/api/v1/research-evidence', tags=['Research evidence'])
METHODS = ('Ridge_Baseline_Tabular', 'RandomForest_Tabular', 'CatBoost_Tabular',
           'LightGBM_Spatial_H3_OSM', 'CatBoost_Quick', 'CatBoost_Spatial_H3_OSM')


def _daily(value):
    try:
        return date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _city_evidence(city):
    path = ARTIFACTS / f'evaluation_metrics_{city}.json'
    unavailable = {'city': city, 'available': False, 'n_samples': None, 'validation': None,
                   'target': None, 'period_start': None, 'period_end': None, 'methods': []}
    if city == ENGELS:
        return unavailable  # No verified validation run; an artifact filename is not a release gate.
    try:
        with path.open(encoding='utf-8') as file:
            artifact = json.load(file)
    except (OSError, ValueError):
        return unavailable
    if not isinstance(artifact, dict) or artifact.get('trained_city') != city:
        return unavailable
    validation = artifact.get('validation_strategy')
    metrics = artifact.get('spatial_cross_validation_results')
    if not isinstance(validation, str) or not validation.strip() or not isinstance(metrics, dict):
        return unavailable
    rows = []
    for key in METHODS:
        row = metrics.get(key)
        if not isinstance(row, dict):
            continue
        values = {'mae': _number(row.get('MAE_mean'), 0, 1e11), 'rmse': _number(row.get('RMSE_mean'), 0, 1e11),
                  'mape': _number(row.get('MAPE_mean_pct'), 0, 1e6), 'r2': _number(row.get('R2_mean'), -1e6, 1)}
        if any(value is not None for value in values.values()):
            rows.append({'key': key, **values})
    start, end = _daily(artifact.get('validation_period_start')), _daily(artifact.get('validation_period_end'))
    return {'city': city, 'available': bool(rows), 'validation': validation[:230],
            'target': artifact.get('target') if isinstance(artifact.get('target'), str) else None,
            'n_samples': _number(artifact.get('n_samples'), 1, 1e9, True), 'period_start': start, 'period_end': end, 'methods': rows}


@router.get('')
def research_evidence(city: City | None = None):
    return {'cities': [_city_evidence(key) for key in ((city,) if city else LEGACY_CITIES)]}
