# E2E Test Suite Ready (`TEST_READY.md`)

**Status:** READY FOR VERIFICATION
**Framework:** Python `unittest` (stdlib — no `pytest` dependency)
**Interpreter:** `.venv_ml/bin/python`
**Runner:** `tests/e2e/run_e2e.py`
**Infrastructure Doc:** `TEST_INFRA.md`

## Discovered Test Counts (158 Total)
| Tier | File | Test Count | Focus |
|---|---|---|---|
| Tier 1 | `tests/e2e/test_tier1_features.py` | 60 | Feature Coverage across F1–F17 (G1–G10, 6 tests/group) |
| Tier 2 | `tests/e2e/test_tier2_boundaries.py` | 60 | Boundary, Corner Cases & Error Handling (G1–G10, 6 tests/group) |
| Tier 3 | `tests/e2e/test_tier3_cross_feature.py` | 24 | Cross-Feature Pairwise Interactions across Parser/Enricher/ClickHouse/ML/FastAPI/Airflow/Web |
| Tier 4 | `tests/e2e/test_tier4_scenarios.py` | 14 | End-to-End Application Scenarios (Moscow, SPb, Saratov, MLOps, Live Docker, Build & Thesis) |
| **Total** | **`tests/e2e/`** | **158** | Exceeds minimum threshold `11*10 + max(5, 10/2) = 115` |

## Commands
- **Syntax & Discovery Check:**
  ```bash
  .venv_ml/bin/python tests/e2e/run_e2e.py --tier all --list
  ```
- **Run by Tier (In-Process / Static / Contract Mode):**
  ```bash
  .venv_ml/bin/python tests/e2e/run_e2e.py --tier 1
  .venv_ml/bin/python tests/e2e/run_e2e.py --tier 2
  .venv_ml/bin/python tests/e2e/run_e2e.py --tier 3
  .venv_ml/bin/python tests/e2e/run_e2e.py --tier 4
  .venv_ml/bin/python tests/e2e/run_e2e.py --tier all
  ```
- **Run Against Live Docker Compose Stack (`localhost:8000`, `:8123`, `:8080`):**
  ```bash
  .venv_ml/bin/python tests/e2e/run_e2e.py --tier all --live-docker
  ```

## Verification Summary at R2 Contract Sync
- `py_compile` passed cleanly on all 7 files in `tests/e2e/`.
- `unittest.TestLoader().discover('tests/e2e', pattern='test_tier*.py')` discovered all **158** tests (`60 + 60 + 24 + 14`) with zero import errors.
- `run_e2e.py --tier all --list` exited `0` listing all **158** tests.
- In-process / contract verification after R2 contract sync:
  - Tier 1 (`--tier 1`): **60/60 OK** (`220.498s`)
  - Tier 2 (`--tier 2`): **60/60 OK** (`191.626s`)
  - Tier 3 (`--tier 3`): **24/24 OK** (`225.586s`)
  - Tier 4 (`--tier 4`): **11/11 OK** (`181.541s`, 3 `--live-docker` tests skipped in in-process mode; live Airflow `:8080/api/v1/dags` Basic Auth `admin:admin` verified HTTP 200 and live Docker Tier 4 full pass pending `geoestate-ml-service` rebuild by `worker_r2_parser_ml`).
- Zero modifications made to `parser/`, `pipeline/`, `storage/`, `ml_service/`, `web/`, `data/`, or `legacy/`.
