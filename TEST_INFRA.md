# Test Infrastructure (`TEST_INFRA.md`)

## Overview
This project uses an opaque-box, requirement-driven **4-Tier E2E Test Suite** built strictly on Python's standard library **`unittest`** framework (zero dependency on `pytest`, which is not installed in `.venv` or `.venv_ml`), paired with Node/Vite frontend build verification and optional live Docker Compose stack verification.

## Test Runner & Entrypoints
- **Primary Python interpreter**: `.venv_ml/bin/python` (Python 3.12 with `pandas`, `numpy`, `pydantic`, `fastapi`, `httpx`, `catboost`, `lightgbm`, `h3`, `scipy`, `shap`, `scikit-learn`, `pyyaml`).
- **E2E Runner**: `tests/e2e/run_e2e.py`
  - List all discovered tests without executing them:
    ```bash
    .venv_ml/bin/python tests/e2e/run_e2e.py --list
    ```
  - Run a specific tier (`1`, `2`, `3`, `4`, or `all`):
    ```bash
    .venv_ml/bin/python tests/e2e/run_e2e.py --tier 1
    .venv_ml/bin/python tests/e2e/run_e2e.py --tier 2
    .venv_ml/bin/python tests/e2e/run_e2e.py --tier 3
    .venv_ml/bin/python tests/e2e/run_e2e.py --tier 4
    .venv_ml/bin/python tests/e2e/run_e2e.py --tier all
    ```
  - Run with live Docker Compose service checks (`http://localhost:8000`, `http://localhost:8123`, `http://localhost:8080`):
    ```bash
    .venv_ml/bin/python tests/e2e/run_e2e.py --tier all --live-docker
    ```
    *(Or set `E2E_LIVE_DOCKER=1`. Without `--live-docker`, live-Docker-only integration checks gracefully skip or validate via FastAPI `TestClient` + static contract checks, while Tier 4 live stack tests explicitly probe running services when `--live-docker` is enabled.)*
- **Existing Unit Tests**:
  - Parser unit tests (uses `.venv/bin/python` or `.venv_ml/bin/python` where `bs4`/`selenium` exist):
    ```bash
    .venv/bin/python -m unittest parser/test_extractors_and_audit.py
    ```
  - ML API smoke tests:
    ```bash
    .venv_ml/bin/python ml_service/api/test_api.py
    ```
- **Frontend Build Check**:
  ```bash
  cd web && npm run build
  ```

## Test Directory Layout
```
tests/
└── e2e/
    ├── __init__.py
    ├── helpers.py                   # Shared fixtures, temp dirs, FastAPI TestClient, contract helpers
    ├── run_e2e.py                   # CLI runner (--tier 1|2|3|4|all, --list, --live-docker, --verbose)
    ├── test_tier1_features.py       # Tier 1: Feature Coverage (60 tests across F1–F17)
    ├── test_tier2_boundaries.py     # Tier 2: Boundary & Corner Cases (60 tests)
    ├── test_tier3_cross_feature.py  # Tier 3: Cross-Feature Pairwise Interactions (24 tests)
    └── test_tier4_scenarios.py      # Tier 4: Real-World Application Scenarios (14 tests)
```

## Tier Coverage Summary
| Tier | File | Count | Focus |
|---|---|---|---|
| Tier 1 | `test_tier1_features.py` | 60 | Core contracts for F1–F17 (Schema, Headless Chrome, Actuality, 3-City OSM/Enricher, H3 Liquidity, ClickHouse DDL & Loader, 3-City ML, FastAPI, Airflow DAG, Docker Compose, Web UI) |
| Tier 2 | `test_tier2_boundaries.py` | 60 | Edge values (`days_on_market=0`, price drop/rise/unchanged, `is_closed=1` retention, invalid cities, `slice=all/active/closed`, `min_listings` extremes, PSI/KS zero vs drift, `crawl_enabled=false/true`, malformed payloads) |
| Tier 3 | `test_tier3_cross_feature.py` | 24 | Pairwise end-to-end contracts (Parser ↔ Enricher, Enricher ↔ ClickHouse Loader, Loader ↔ `price_history`, Trainer ↔ FastAPI, Actuality ↔ PriceHistory ↔ Anomalies, SpatialMetrics ↔ H3 API ↔ Web UI, Airflow ↔ AuditInspector ↔ PSI/KS ↔ `/reload`) |
| Tier 4 | `test_tier4_scenarios.py` | 14 | Full workflows across Moscow, SPb, and Saratov + investor radar lifecycle + analyst H3 liquidity slicing + MLOps drift & reload + live Docker stack & Airflow `:8080` verification |

## Data Safety & Isolation Guarantees
1. **Zero mutation of production/diploma datasets**: Tests NEVER write to, delete, or overwrite `data/raw/`, `data/processed/`, `data/geo_osm/`, `ml_service/models/`, or `legacy/`.
2. **Isolated temp directories**: All file-producing tests (enrichment, CSV/JSONL parsing, `price_history` writes, mini training, ClickHouse dry-run SQL generation, actuality reconciliation) execute inside `tempfile.TemporaryDirectory()` and clean up automatically.
3. **Environment-aware execution**:
   - Local host `.venv_ml` does not include `airflow` or `selenium`; Airflow DAG contract tests validate both raw Python AST/YAML/Dockerfile contracts and runtime DAG topology/callables cleanly without requiring an Airflow daemon locally, while `--live-docker` exercises the real Airflow Webserver (`localhost:8080`), ClickHouse (`localhost:8123`), and FastAPI (`localhost:8000`).
   - Web UI TypeScript (`tsc`) and Vite bundle (`vite build`) contracts are verified in-process via subprocess when `npm` is available (and static/contract checks run unconditionally).
