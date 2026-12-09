# Project: Интеллектуальная оценка и пространственный анализ рынка недвижимости (ВКР)

## Architecture
```
[Источники: Яндекс.Недвижимость, Авито, Циан, OSM Overpass]
                       │
                       ▼
       [1. parser/ (Selenium Stealth + Headless Chromium)]
         - schema.py (77+ полей + Lifecycle fields)
         - actuality_checker.py (сверка ссылок, батч-чекер, live check)
         - audit_inspector.py (валидация полноты)
                       │
                       ▼
       [2. pipeline/feature_engineering/ (H3 + OSM + NLP)]
         - osm_fetcher.py (nwr + агломерационные BBOX)
         - enricher.py (единая схема 3 городов, сохранение is_closed)
         - spatial_metrics.py (cKDTree, Q(h), H3 liquidity + slices)
                       │
                       ▼
       [3. storage/clickhouse/ (OLAP БД)]
         - enriched_listings (+ lifecycle & price_old)
         - price_history (история изменений цен)
         - h3_hex_analytics (+ slices all/active/closed & liquidity)
                       │
         ┌─────────────┴─────────────┐
         ▼                           ▼
[4. ml_service/ (FastAPI)]    [5. web/ (React 19 + Vite + TS)]
  - CatBoost + LightGBM 3 города  - AnomaliesRadar (архив, live check, график цены)
  - TreeSHAP + Spatial CV         - H3Map (ликвидность, срез all/active/closed)
  - /check-actuality, /reload     - AboutThesis (динамические метрики 3 городов)
         ▲
         │
[6. pipeline/airflow/ + docker-compose.yml]
  - TaskGroup (moscow, spb, saratov)
  - AuditInspector + ShortCircuitOperator (PSI + KS-тест)
  - Airflow standalone (localhost:8080) + headless Chromium
```

## Feature Inventory
Every feature from `ORIGINAL_REQUEST.md` (R1, R2, R3) and Survey (Phase 0) is listed and assigned to a milestone:

| # | Feature | Description | Milestone | Source |
|---|---------|-------------|-----------|--------|
| F1 | Lifecycle-поля в схеме парсера | Поля `first_seen_at`, `last_checked_at`, `closed_at`, `days_on_market`, `price_change_pct` в `RealEstateOffer` (`parser/schema.py`), без удаления закрытых лотов | M1 | R3.1 |
| F2 | Headless Chromium/ChromeDriver в Docker | Поддержка `CHROME_BIN` и `CHROMEDRIVER_PATH` в `parser/chrome_driver.py` для `linux/arm64` контейнеров с fallback на macOS | M1 | R1 |
| F3 | Сохранение закрытых карточек и lock-безопасность | Сохранение `is_closed=True` карточек (404/редирект/снято) в `details_collector.py` / `yandex.py` с сохранением признаков и цен; безопасная работа с `.collector.lock` | M1 | R3.1, Survey |
| F4 | Модуль проверки актуальности (`actuality_checker.py`) | (а) сверка активных `offer_id` со свежими ссылками; (б) приоритетный батч-чекер (радар + старые `last_checked_at`); (в) живая проверка одного URL для UI с фиксацией смены цены (`price_old`, `price_change_pct`) | M1 | R3.2, R3.3 |
| F5 | Реальные OSM POI для 3 агломераций | Расширение `CITY_BBOXES` (Мск, СПб, Саратов с пригородами) и Overpass-запросы `nwr` + `out center;` в `osm_fetcher.py` с сохранением бэкапов в `data/geo_osm/` | M2 | R2, Survey |
| F6 | Унифицированное гео- и NLP-обогащение 3 городов | Исправление `resolve_default_input_path()` в `enricher.py` (`data/raw/<city>/details.jsonl`), дедупликация СПб, единая схема (производные и бинарные фичи + NLP без хардкода Москвы), сохранение `is_closed`, бэкапы и пересчёт `data/processed/{moscow,spb,saratov}` | M2 | R2, R3.1 |
| F7 | Ликвидность H3 и срезы данных в `spatial_metrics.py` | Расчёт `active_count`, `closed_count`, `closed_share_pct`, `median_days_on_market`, `avg_days_on_market` и срезов `all`/`active`/`closed` в `aggregate_h3_statistics()` | M2 | R3.3, R3.4 |
| F8 | Схема ClickHouse: Lifecycle и `price_history` | Таблица `real_estate.price_history`, поля жизненного цикла в `enriched_listings` и `raw_listings`, метрики ликвидности и `slice_type` в `h3_hex_analytics`, обновление `init_db.sql`/`schema.sql`/`queries.sql` | M3 | R3.1, R3.3 |
| F9 | Загрузчик ClickHouse (единая схема + `price_history`) | Поддержка английской и legacy-русской схем, валидный `boundary_geojson`, запись срезов `price_history` при изменении цены, строгий код ошибки при недоступном ClickHouse без `--dry-run` | M3 | R2, R3, Survey |
| F10 | Обучение ML-моделей по 3 городам (CatBoost + LightGBM) | Параметризация `trainer.py` по `--city`, региональные пороги цен (Мск/СПб/Саратов), сохранение `is_closed=1` в обучении, Spatial Block CV (MAE, MAPE, R²), LightGBM бенчмарк, генерация SHAP и актуальных `undervalued_anomalies_{city}.csv` | M3 | R2, R3.3 |
| F11 | Мультигородской ML API + `/check-actuality` + H3 slices | Загрузка реальных per-city моделей и POI (удаление `price_scale`-хака), city-aware `/anomalies` с `is_closed`/`price_history`, `/h3-layers` с `slice` и ликвидностью, `POST /api/v1/check-actuality`, `GET /api/v1/price-history/{offer_id}`, честный `/model-info` | M3 | R2, R3.2, R3.3 |
| F12 | Рабочий Airflow DAG (`real_estate_etl_ml_dag.py`) | `start_date=datetime(2026, 1, 1)`, `schedule="0 3 * * *"`, параметризация краулинга, `TaskGroup` по 3 городам, `--headless`, проверка актуальности, `AuditInspector` вместо заглушки, `ShortCircuitOperator` с PSI + KS-тестом по `price_per_m2`, `--host clickhouse`, `http://ml_service:8000/api/v1/reload` | M4 | R1, R3.2 |
| F13 | Docker Compose стек с сервисом `airflow` (headless Chromium) | `pipeline/airflow/Dockerfile` (`arm64`, Chromium+ChromeDriver+зависимости), сервис `airflow standalone` на `:8080` в `docker-compose.yml`, общие volumes для `data/` и `ml_service/models/`, проверка поднятия стека и сквозного прогона DAG | M4 | R1 |
| F14 | UX фильтрации проданных, live-чекер и график цен в `AnomaliesRadar.tsx` | Скрытие проданных по умолчанию, кнопка «Скрывать проданные / Показать архив (N)», бейдж `СНЯТО / ПРОДАНО` и `days_on_market`, кнопка «Проверить актуальность», статус/дата проверки, Recharts мини-график `price_history` | M5 | R3.2, R3.3, R3.4 |
| F15 | Слой ликвидности и срез данных в `H3Map.tsx` | Метрика раскраски «Ликвидность / доля проданных лотов» (`liquidity`), легенда/тултип/инспектор, селектор среза «Все (рынок) / Только активные / Архив проданных» (`all`/`active`/`closed`) | M5 | R3.3, R3.4 |
| F16 | Аудит-исправления фронтенда (`AboutThesis`, `Navbar`, `api.ts`) | Динамическая отрисовка `modelInfo` (метрики 3 городов, SHAP features, slices) в `AboutThesis.tsx`, актуальные счётчики в `GeoEstateContext.tsx`/`Navbar.tsx`, поддержка `VITE_API_BASE_URL` | M5 | R2, Survey |
| F17 | Комплексный отчёт-аудит ВКР, ноутбуки, `thesis/` и `TODO.md` | Письменный `AUDIT_REPORT.md` с оценкой готовности и приоритетами доработки ВКР, обновление `notebooks/`, обновление `thesis/latex/` (метрики 3 городов, LightGBM, SHAP-графики, описание Airflow/Lifecycle), актуализация `TODO.md` и `DIPLOMA_MASTER_PLAN.md` | M6 | R2 |
| F18 | Opaque-box E2E-тесты (Tiers 1–4) и Tier 5 Adversarial Hardening | Автоматические E2E-тесты всех фич, границ, комбинаций и сценариев + финальная проверка Docker Compose стека и adversarial покрытие | E2E Track + Final | Verification |

## Milestones
| # | Name | Scope | Dependencies | Status |
|---|------|-------|-------------|--------|
| M1 | Parser Lifecycle & Headless Support | `parser/schema.py`, `chrome_driver.py`, `details_collector.py`, `extractors/yandex.py`, `actuality_checker.py`, parser tests | none | WORKER_DONE (`6479de7a-d479-4d7f-94be-6890911bca33`, 21/21 tests OK) |
| M2 | Feature Engineering, OSM & 3-City Data Enrichment | `pipeline/feature_engineering/*.py`, `data/geo_osm/` (with backups), `data/processed/{moscow,spb,saratov}` (with backups) | none (follows Interface Contracts) | WORKER_DONE (`ab21cfdb-49d8-41f7-a8d6-94512528521f`, 8/8 tests OK, 119.5k rows) |
| M3 | ClickHouse Lifecycle Storage & Multi-City ML Service | `storage/clickhouse/*.sql`, `loader.py`, `ml_service/trainer.py`, `ml_service/api/*`, `ml_service/models/*` | M1, M2 | WORKER_DONE (`dea42b4f-c898-4717-8472-2a2a61ac03c4`, 3-city models + 6/6 tests OK) |
| M4 | Airflow DAG & Docker Compose Stack | `pipeline/airflow/dags/real_estate_etl_ml_dag.py`, `pipeline/airflow/Dockerfile`, `docker-compose.yml`, DAG tests | M1, M2, M3 | WORKER_DONE (`45c5d180-7ecb-43f2-a990-3a8a0d8d6d1b`, 10/10 tests + live stack + 2 green DAG runs) |
| M5 | Web Dashboard Lifecycle, Liquidity & Audit Fixes | `web/src/types.ts`, `api.ts`, `AnomaliesRadar.tsx`, `H3Map.tsx`, `AboutThesis.tsx`, `GeoEstateContext.tsx`, `Navbar.tsx` | none (follows Interface Contracts) | WORKER_DONE (`f428084c-85ad-41ee-89c6-d38c95e80e8b`, `tsc`+`vite build` OK) |
| M6 | Comprehensive Audit Report, Notebooks, Thesis & TODO | `AUDIT_REPORT.md`, `TODO.md`, `DIPLOMA_MASTER_PLAN.md`, `notebooks/*`, `thesis/latex/*` | M2, M3, M4, M5 | WORKER_DONE (`f7d22a7f-916c-4b76-b78c-071f5451c66f`, PDF 32pp, NB02 OK) |
| E2E | E2E Testing Track (Tiers 1–4) | `TEST_INFRA.md`, `tests/e2e/*`, `TEST_READY.md` | none (runs in parallel) | TEST_READY (`acf88141-ebec-4d9b-9f3d-3d5a48282bba`, 158 tests) |
| Final | Final Verification & Adversarial Hardening | Phase 1: 100% E2E Tiers 1–4 + live Docker Compose + Airflow DAG run; Phase 2: Tier 5 adversarial coverage | M1–M6, E2E | IN_PROGRESS (2 Reviewers, 2 Challengers, 1 Auditor) |

## Interface Contracts

### 1. Lifecycle & Price History Data Schema (M1 ↔ M2 ↔ M3 ↔ M4)
All datasets (`RealEstateOffer`, `enriched_listings.csv`, ClickHouse `enriched_listings`) use unified English snake_case column names (with legacy Russian fallback reader in `loader.py` and `trainer.py`):
- Core identifiers: `offer_id: str`, `source: str` (`yandex` | `avito` | `cian`), `city: str` (`moscow` | `spb` | `saratov`), `url: str`, `title: str`, `address: str`
- Price & Lifecycle fields:
  - `price: float`
  - `price_old: Optional[float]` (previous price when changed or discounted)
  - `price_change_pct: Optional[float]` (`((price - price_old) / price_old) * 100` when `price_old > 0`)
  - `price_per_m2: Optional[float]`
  - `is_closed: int | bool` (`0`/`False` active, `1`/`True` sold/removed — NEVER deleted!)
  - `first_seen_at: str` (UTC ISO timestamp; defaults to `parsed_at` for historical rows)
  - `last_checked_at: str` (UTC ISO timestamp; defaults to `parsed_at`)
  - `closed_at: Optional[str]` (UTC ISO timestamp if `is_closed == 1`, else `None`)
  - `days_on_market: int` (integer days between `first_seen_at` and `closed_at` if closed, else `last_checked_at`; `>= 0`)
- ClickHouse `real_estate.price_history` table:
  - `offer_id String`, `city LowCardinality(String)`, `source LowCardinality(String)`, `price Float64`, `is_closed UInt8`, `checked_at DateTime64(3, 'UTC')`
  - Engine: `ReplacingMergeTree(checked_at) ORDER BY (city, source, offer_id, checked_at)`

### 2. Derived & Spatial Columns in `enriched_listings.csv` (M2 ↔ M3)
- Derived numeric/binary columns generated by `enricher.py` for all 3 cities:
  - `building_age`, `floor_relative`, `is_first_floor`, `is_last_floor`, `has_passenger_elevator`, `has_freight_elevator`
  - One-hot/binary groups: `bathroom_separate`, `bathroom_combined`, `windows_street`, `windows_yard`, `renovation_none`, `renovation_cosmetic`, `renovation_euro`, `renovation_designer`, `building_panel`, `building_brick`, `building_monolith`, `yard_closed`, `parking_underground`, `deal_direct`, `sale_free`
  - Spatial: `h3_res8`, `h3_res9`, `dist_center_km`, `dist_metro_m` (nullable/0 if city has no metro like Saratov, handled consistently via `has_metro` or city feature list), `count_metro_1000m`, `dist_school_m`, `count_schools_1000m`, `dist_park_m`, `count_parks_1000m`, `dist_mall_m`, `count_malls_1000m`, `dist_clinic_m`, `count_clinics_1000m`, `urban_quality_index`
  - NLP regex flags: `nlp_view_park_water`, `nlp_view_city_center`, `nlp_has_balcony_loggia`, `nlp_has_parking`, `nlp_renov_designer`, `nlp_renov_euro`, `nlp_renov_needs_repair`, `nlp_security_concierge`, `nlp_deal_mortgage`, `nlp_deal_urgent` (and all 17 `DOMAIN_PATTERNS` columns).

### 3. `parser/actuality_checker.py` ↔ `ml_service` & `Airflow` (M1 ↔ M3, M4)
- `reconcile_links_actuality(city: str, source: str = "yandex", dry_run: bool = False) -> dict`
- `run_priority_actuality_batch(city: str, batch_size: int = 50, headless: bool = True, skip_if_locked: bool = True) -> dict`
- `check_single_offer_actuality(offer_id: str, city: str, url: str = "", source: str = "yandex", headless: bool = True) -> dict`
  - Returns dict with keys: `offer_id`, `city`, `source`, `url`, `checked_at`, `is_closed` (`bool`), `status` (`"active" | "closed" | "unknown"`), `price` (`Optional[float]`), `price_old` (`Optional[float]`), `price_change_pct` (`Optional[float]`), `days_on_market` (`Optional[int]`), `closed_at` (`Optional[str]`), `price_changed` (`bool`), `check_method` (`"selenium" | "http" | "cached"`), `message` (`str`).

### 4. FastAPI ↔ React Web UI Contracts (M3 ↔ M5)
- `GET /api/v1/anomalies?limit=200&min_undervalued_pct=15.0&city=moscow&include_closed=true`
  - Response: `{ total_found: int, active_count: int, closed_count: int, items: AnomalyListingItem[] }`
  - Each `AnomalyListingItem` includes: `offer_id`, `city`, `source`, `address`, `url`, `rooms`, `area_total`, `floor`, `floors_total`, `actual_price`, `predicted_price`, `undervalued_rub`, `undervalued_pct`, `anomaly_z_score`, `h3_res8`, `dist_metro_m`, `urban_quality_index`, `is_closed: bool`, `first_seen_at: str`, `last_checked_at: str`, `closed_at: Optional[str]`, `days_on_market: int`, `price_old: Optional[float]`, `price_change_pct: Optional[float]`, `price_history: List[{ price: float, checked_at: str, is_closed: bool }]`.
- `POST /api/v1/check-actuality`
  - Request JSON: `{ offer_id: str, city: str = "moscow", url?: str, source?: str }`
  - Response JSON: `{ offer_id, city, source, is_closed: bool, status: str, actual_price: Optional[float], price_old: Optional[float], price_change_pct: Optional[float], first_seen_at: Optional[str], last_checked_at: str, closed_at: Optional[str], days_on_market: int, price_changed: bool, price_history: List[{ price: float, checked_at: str, is_closed: bool }], message: str }`
- `GET /api/v1/price-history/{offer_id}?city=moscow`
  - Response JSON: `{ offer_id: str, city: str, history: List[{ price: float, checked_at: str, is_closed: bool }] }`
- `GET /api/v1/h3-layers?resolution=8&min_listings=1&city=moscow&slice=all` (`slice` in `"all" | "active" | "closed"`)
  - Response: GeoJSON FeatureCollection with `properties` containing: `h3_index`, `city`, `resolution`, `slice`, `listings_count`, `active_count`, `closed_count`, `liquidity_pct` (float `0..100`, % of closed listings = `closed_count / total_count * 100`), `median_days_on_market`, `price_per_m2_median`, `price_per_m2_mean`, `urban_quality_index_mean`, `centroid_lat`, `centroid_lon`.
- `GET /api/v1/model-info?city=moscow`
  - Returns honest active model info + `cities: Record<string, CityModelSummary>` (sample counts, MAE, MAPE, RMSE, R², LightGBM comparison, top features, slice error analysis) so `AboutThesis.tsx` & `Navbar.tsx` display live 3-city statistics.
- `POST /api/v1/reload`
  - Hot-reloads models, processed datasets, anomalies, and H3 layers from disk/ClickHouse.

## Code Layout
- `parser/` — Selenium/ChromeDriver, Pydantic schema (`schema.py`), audit (`audit_inspector.py`), collectors, `actuality_checker.py`, unit tests.
- `pipeline/feature_engineering/` — OSM Overpass (`osm_fetcher.py`), H3 + KDTree + liquidity (`spatial_metrics.py`), NLP (`nlp_extractor.py`), orchestrator (`enricher.py`).
- `pipeline/airflow/` — `Dockerfile`, `dags/real_estate_etl_ml_dag.py`.
- `storage/clickhouse/` — `init_db.sql`, `schema.sql`, `queries.sql`, `loader.py`.
- `ml_service/` — `trainer.py`, `models/`, `api/main.py`, `api/inference.py`, `api/schemas.py`, `api/test_api.py`, `Dockerfile`, `requirements.txt`.
- `web/` — React 19 + TypeScript + Vite + Tailwind CSS (`src/types.ts`, `src/api.ts`, `src/context/GeoEstateContext.tsx`, `src/components/*`).
- `tests/` — New unit/integration tests and E2E test suite (`tests/e2e/`).
- `data/` — Raw & processed datasets (**NEVER delete existing files; always backup before regenerating**).
- `legacy/` — Archived 2nd/3rd-year coursework (**READ-ONLY, NEVER modify**).
- `thesis/` & `notebooks/` — LaTeX thesis, figures, Jupyter notebooks, plus root `AUDIT_REPORT.md`, `TODO.md`, `DIPLOMA_MASTER_PLAN.md`.
