# Комплексный аудит программной системы GeoEstate AI и материалов ВКР

**Тема ВКР:** «Разработка распределенной программной системы интеллектуальной оценки и пространственного анализа рынка недвижимости на основе мультимодальных данных»  
**Дата аудита:** 2026-11-25  
**Контур проверки:** весь репозиторий `/Users/arseniy/Desktop/Диплом` (`parser/`, `pipeline/`, `storage/`, `ml_service/`, `web/`, `data/`, `notebooks/`, `thesis/`, `docker-compose.yml`, `TODO.md`, `DIPLOMA_MASTER_PLAN.md`)

---

## 1. Резюме аудита и матрица готовности (До vs После)

В ходе технического аудита была проведена сквозная ревизия кодовой базы, накопленных сырых и обработанных датасетов, схем хранения ClickHouse, моделей машинного обучения, DAG-пайплайна Apache Airflow, клиентского интерфейса React 19 и пояснительной записки ВКР.

Главный вывод исходного обследования состоял в наличии **критического разрыва между сбором и аналитикой**: в `data/raw/` уже было накоплено свыше 118 тыс. актуальных карточек по трём городам, тогда как `data/processed/` и `ml_service/models/` опирались на устаревший legacy-снимок Москвы (`10 441` строка), геослой `data/geo_osm/` в 11 из 14 файлов содержал синтетические точки `seed_*`, инференс для СПб и Саратова использовал эвристическое масштабирование (`0.62` и `0.26`) от московской модели, DAG Airflow состоял из заглушек, а закрытые лоты не имели сквозного трекинга и истории цен.

По итогам выполнения этапов **R1, R2, R3** ключевые выявленные дефекты **полностью устранены в коде, данных, моделях и работающем Docker-стеке**, а оставшиеся задачи по доведению текста ВКР и защите систематизированы в разделе 4.

| № | Подсистема | Состояние ДО аудита | Состояние ПОСЛЕ аудита и доработок | Готовность |
|---|---|---|---|---|
| **1** | **Сырые данные и парсер** (`data/raw/`, `parser/`) | 77 полей, закрытые 404/редирект-карточки пропускались в `details_closed_skipped.jsonl`, не было `actuality_checker`, в `chrome_driver.py` отсутствовала поддержка системного Chromium Docker `arm64`, 26 дублей Циан в СПб | Расширена схема `RealEstateOffer` (**82 поля** с `first_seen_at`, `last_checked_at`, `closed_at`, `days_on_market`, `price_change_pct`), добавлен `parser/actuality_checker.py` (3 режима), поддержка `CHROME_BIN`/`CHROMEDRIVER_PATH` + `--skip-if-locked`, **161 693** уник. ссылки и **124 792** сырых JSONL-строки | **95%** *(остался опц. добор Авито `--no-headless`)* |
| **2** | **OSM и Feature Engineering** (`data/geo_osm/`, `data/processed/`, `pipeline/feature_engineering/`) | 11/14 OSM-файлов — синтетика `seed_*`, в `spb_parks.csv` 2 точки; в `data/processed/` лишь `10 441` (Мск legacy), `316` (СПб), `4 596` (Саратов) в двух несовместимых схемах | Загружены **26 902 реальных POI OSM** (`nwr` + `out center;`, **`seed = 0`** по всем 14 файлам); единая схема (`143`/`141` колонка); переобогащены **122 385** объектов (Мск `84 748`, СПб `31 893`, Саратов `5 744`), `0` дублей, сохранены все `5 724` закрытых лота, расчёт `liquidity_pct` и срезов H3 | **92%** *(NLP-правила по 3 городам готовы; эмбеддинги RuBERT по 122k — в P1)* |
| **3** | **ClickHouse OLAP** (`storage/clickhouse/`) | Отсутствовали `price_history`, lifecycle-поля в `enriched_listings`, срезы `all/active/closed` и ликвидность в `h3_hex_analytics`; `loader.py` молча падал на английских колонках и возвращал `0` без БД | Добавлена `real_estate.price_history`, поля жизненного цикла, срезы `slice_type` и views с `FINAL`; `loader.py` поддерживает обе схемы, GeoJSON-кольца и строгий код ошибки. В живом ClickHouse загружено **122 385** лотов, **122 385** срезов `price_history` и **47 279** H3-полигонов | **100%** |
| **4** | **ML-ядро и FastAPI** (`ml_service/`) | Только Москва (`10 077` лотов, `MAPE = 30.65%`); для СПб/Саратова — костыль `price_scale`; `/anomalies` игнорировал `city`; не было LightGBM, `/check-actuality` и `/price-history` | Обучены 3 независимые модели (`116 565` лотов с сохранением `is_closed=1`) + бенчмарк **LightGBM**: `CatBoost Spatial` `MAPE = 19.35%` (Мск), `19.90%` (СПб), `15.64%` (Саратов); сгенерированы 3-городские SHAP-графики; убран `price_scale`; реализованы `/check-actuality`, `/price-history/{id}`, H3 slices и честный `/model-info` | **95%** *(единый RuBERT на 122k — в P1)* |
| **5** | **Apache Airflow и Docker** (`pipeline/airflow/`, `docker-compose.yml`) | Нерабочий прототип DAG с заглушками `validate_raw` и `check_drift`, `days_ago(1)`, только `moscow`, без `--headless`, без сервиса `airflow` в `docker-compose.yml` | Рабочий стек `geoestate` (`clickhouse`, `ml_service`, `airflow standalone` на `localhost:8080` с headless Chromium `arm64`); `TaskGroup` 3 города, `AuditInspector`, `ShortCircuitOperator` (PSI + KS-тест), проверка актуальности; **10/10** тестов и **2 сквозных прогона DAG = `success`** | **100%** |
| **6** | **Веб-дашборд** (`web/`) | Не было фильтрации/бейджей проданных, кнопки live-проверки и графика `price_history` в `AnomaliesRadar`; не было метрики ликвидности и срезов в `H3Map`; захардкоженные цифры в `AboutThesis` и `Navbar` | Реализованы `Скрывать проданные / Показать архив (N)`, бейдж `СНЯТО / ПРОДАНО`, `days_on_market`, `Проверить актуальность`, график `Recharts` `price_history`, метрика `Ликвидность` и селектор `all/active/closed` в `H3Map`, динамические метрики 3 городов в `AboutThesis` и `Navbar` (`tsc && vite build` = `0`) | **95%** *(P2: вынос в Docker-контейнер с nginx)* |
| **7** | **Ноутбуки и материалы ВКР** (`notebooks/`, `thesis/`) | 1 невыполненный ноутбук (Москва `10k`); LaTeX-текст 21 стр. без рисунков/SHAP и с устаревшими цифрами; `thesis/docx/` и `thesis/defense/` пусты | Создан и выполнен 2-й ноутбук `02_multicity_lifecycle_and_drift.ipynb` (14 ячеек, 3 графика); в `thesis/latex/images/` добавлены 6 графиков SHAP; обновлены `main.tex`, `chapter2..4.tex`, `appendices.tex` (`main.pdf` вырос с 21 до **32 стр.**) | **55%** *(требуется расширение до 55–70 стр., скриншоты UI/Airflow, `.docx` и слайды)* |

---

## 2. Детальный аудит по подсистемам

### 2.1. Сырые данные (`data/raw/`) и подсистема парсинга (`parser/`)

1. **Актуальный объём собранной базы (зафиксировано `2026-11-25T18:18`):**
   - `data/raw/multisource_status.json`: **161 693** уникальные ссылки (`92.4%` от целевой планки `175 000`):
     - **Москва и МО:** `97 196` ссылок (`yandex`: `89 681`, `avito`: `7 515`);
     - **Санкт-Петербург и ЛО:** `57 156` ссылок (`yandex`: `53 520`, `avito`: `2 820`, `cian`: `816`);
     - **Саратов и область:** `7 341` ссылка (`yandex`: `5 666`, `avito`: `1 675`).
   - Объём детальных выгрузок (`details.jsonl`): **124 792** строки (`moscow`: `85 439`, `spb`: `33 604`, `saratov`: `5 749`), фоновые коллекторы продолжают добор по ценовой сетке Яндекса.
2. **Расширение схемы и защита от потери данных (`parser/schema.py`, `extractors/yandex.py`, `details_collector.py`):**
   - Модель `RealEstateOffer` расширена с 77 до **82 полей**: добавлены `first_seen_at`, `last_checked_at`, `closed_at`, `days_on_market`, `price_change_pct` с автоматическим бэкфиллом при чтении исторических 77-польных записей.
   - Закрытые и удалённые объявления (404 / редирект со страницы `/offer/` / маркеры «снято», «удалено», «устарело») больше не отбрасываются при повторной проверке — сохраняются все ранее собранные характеристики и цена, выставляется `is_closed = True` и фиксируется `closed_at`.
   - `parser/chrome_driver.py` поддерживает переменные окружения `CHROME_BIN` и `CHROMEDRIVER_PATH` (критично для `linux/arm64` внутри Docker-контейнера Airflow) с сохранением локального `ChromeDriverManager` для macOS.
   - `LinksCollector._handle_captcha()` в `--headless` завершается без бесполезного 180-секундного простоя, а `DetailsCollector.collect(..., skip_if_locked=True)` корректно обходит конфликт блокировок `.collector.lock`.
3. **Модуль контроля актуальности (`parser/actuality_checker.py`):**
   - `reconcile_links_actuality()` — сверяет активные `offer_id` со свежими ссылками (`yandex_links.txt` / `all_links.txt`) с защитой от частично дописанных строк `details.jsonl` и фиксацией кандидатов на выбытие.
   - `run_priority_actuality_batch()` — приоритетно перепроверяет кандидатов из `undervalued_anomalies_{city}.csv` и давно не проверявшиеся карточки, фиксируя изменения цены в `price_history.jsonl`.
   - `check_single_offer_actuality()` — живая проверка одного URL для API и UI (HTTP JSON-LD + опциональный headless Selenium fallback).
   - **Покрытие тестами:** `parser/test_extractors_and_audit.py` + `parser/test_lifecycle_and_actuality.py` — **21/21 тест OK**.

---

### 2.2. Геоданные OpenStreetMap (`data/geo_osm/`), `data/processed/` и Feature Engineering (`pipeline/feature_engineering/`)

1. **Ликвидация синтетических геослоёв (`osm_fetcher.py`):**
   - Исходные 14 CSV сохранены в `data/geo_osm/backups_v1/`.
   - Расширены ограничивающие рамки `CITY_BBOXES` до границ агломераций (включая Химки, Одинцово, Подольск, Мурино, Кудрово, Гатчину, Энгельс) и переписаны Overpass-запросы с `node[...]` на `nwr[...]` + `out center;` с 4 зеркалами (`overpass-api.de`, `overpass.kumi.systems`, `overpass.private.coffee`, `maps.mail.ru`).
   - Итого загружено **26 902 реальных объекта инфраструктуры** (`seed = 0` во всех 14 файлах):
     - **Москва:** `17 420` POI (`metro`: 259, `schools`: 3 035, `parks`: 2 029, `malls`: 7 642, `healthcare`: 4 455);
     - **Санкт-Петербург:** `8 355` POI (`metro`: 71, `schools`: 1 218, `parks`: 1 733 вместо прежних 2, `malls`: 3 193, `healthcare`: 2 140);
     - **Саратов:** `1 127` POI (`schools`: 218, `parks`: 155, `malls`: 458, `healthcare`: 296; метро отсутствует).
2. **Унифицированное обогащение 3 городов (`enricher.py`, `spatial_metrics.py`, `nlp_extractor.py`):**
   - Прежние версии файлов `data/processed/{city}/*.csv` зарезервированы в `backups_v1/`.
   - Убран ошибочный приоритет `legacy/`-файла Москвы в `resolve_default_input_path()`; добавлены потоковое чтение `details.jsonl`, дедупликация по `(source, offer_id)` (устранены 26 дублей Циан в СПб), унифицированный расчёт производных числовых, one-hot и 17 доменных NLP-признаков, а также бэкфилл lifecycle-полей без удаления закрытых сделок.
   - В `spatial_metrics.py` добавлен расчёт ликвидности (`active_count`, `closed_count`, `liquidity_pct`, `median_days_on_market`, `avg_days_on_market`) и поддержка срезов `all` / `active` / `closed` для H3 Res 7, 8, 9.
   - **Фактический объём обогащённых данных (после прогона Airflow DAG):**

| Город | Всего строк (`processed`) | Колонок | Активных (`is_closed=0`) | Закрытых (`is_closed=1`, доля) | Дубли `(source, offer_id)` | Медиана `₽/м²` (P10–P90) | Гексагоны H3 (`Res 7 / 8 / 9`) |
|---|---:|---:|---:|---:|---:|---:|---|
| **Москва** | `84 748` | `143` | `80 717` | `4 031` (`4.76%`) | `0` | `397 222` (`172.6k–814.0k`) | `1 439 / 3 693 / 9 688` |
| **Санкт-Петербург** | `31 893` | `143` | `31 257` | `636` (`1.99%`) | `0` | `263 488` (`167.7k–502.5k`) | `484 / 1 309 / 3 567` |
| **Саратов** | `5 744` | `141` | `4 687` | `1 057` (`18.40%`) | `0` | `106 152` (`68.3k–152.9k`) | `95 / 292 / 920` |
| **Итого** | **`122 385`** | — | **`116 661`** | **`5 724` (`4.68%`)** | **`0`** | — | **`2 018 / 5 294 / 14 175`** |

3. **Нюанс по `days_on_market` и `RuBERT-tiny2`:**
   - Для первичного исторического снимка `first_seen_at == last_checked_at == parsed_at`, поэтому стартовая медиана `days_on_market` равна `0.0` дней — счётчик экспозиции начнёт расти по мере ежедневных прогонов `actuality_checker` (`03:00 UTC`).
   - 17 регулярных NLP-тегов расчитаны на всех `122 385` лотах; нейросетевой контур `RuBERT-tiny2` (`8` SVD-компонент `nlp_emb_0..7`) пока остаётся просчитанным только на старом московском файле `enriched_listings_v2_nlp.csv` (`10 441` строк) и вынесен в приоритизированный план доработок (P1).
   - **Покрытие тестами:** `tests/test_enricher_and_spatial.py` — **8/8 тестов OK**.

---

### 2.3. Хранилище ClickHouse OLAP (`storage/clickhouse/`)

1. **Модернизация DDL (`init_db.sql`, `schema.sql`, `queries.sql`):**
   - Создана таблица `real_estate.price_history` (`offer_id`, `city`, `source`, `price`, `is_closed`, `checked_at`) на движке `ReplacingMergeTree(checked_at) ORDER BY (city, source, offer_id, checked_at)`.
   - В `enriched_listings` добавлены `source`, `is_share`, `is_closed`, `price_old`, `price_change_pct`, `first_seen_at`, `last_checked_at`, `closed_at`, `days_on_market`, `parsed_at`, `h3_res7`, `area_kitchen`, `ceiling_height`, `floor`, `floors_total`, `is_newbuilding`, `is_studio`, `is_apartments`, `is_penthouse`, ключ сортировки изменён на `(city, source, offer_id)` для идемпотентного обновления жизненного цикла.
   - В `h3_hex_analytics` добавлены `slice_type` (`all`/`active`/`closed`), `active_count`, `closed_count`, `closed_share_pct`, `avg_days_on_market`, `median_days_on_market`, ключ `(resolution, slice_type, city, h3_index)`.
   - Вьюхи `v_h3_res8_hotspots` и `v_undervalued_candidates` переведены на чтение `FROM real_estate.enriched_listings FINAL`.
2. **Загрузчик `storage/clickhouse/loader.py` и проверка в живом контейнере:**
   - Поддерживает как единую английскую схему, так и legacy-русскую, корректно преобразует кортежи границ H3 в GeoJSON-кольца `[[lon, lat], ...]`, фиксирует новые срезы `price_history` при изменении цены и завершается с ненулевым кодом ошибки при недоступности БД без `--dry-run`.
   - **Прямая проверка живого ClickHouse (`http://localhost:8123`, `FINAL`):**
     - `real_estate.enriched_listings`: Москва `84 748` (`4 031` closed), СПб `31 893` (`636` closed), Саратов `5 744` (`1 057` closed) — итого **122 385** записей.
     - `real_estate.price_history`: Москва `84 748`, СПб `31 893`, Саратов `5 744` — итого **122 385** срезов.
     - `real_estate.h3_hex_analytics`: Москва (`all=14 820`, `active=14 673`, `closed=3 000`), СПб (`all=5 360`, `active=5 313`, `closed=891`), Саратов (`all=1 307`, `active=1 243`, `closed=672`) — итого **47 279** полигональных записей.

---

### 2.4. ML-ядро и FastAPI микросервис (`ml_service/`)

1. **Результаты 3-городского обучения на 5-fold Spatial Block CV (`ml_service/trainer.py`, `ml_service/models/evaluation_metrics.json`):**
   - Модели обучены с регионально-адаптивными порогами фильтрации выбросов и **без исключения закрытых сделок** (`is_closed = 1`) — всего **116 565** валидных объектов из снимка M2 (`79 697` Мск, `31 140` СПб, `5 728` Саратов), для Саратова корректно исключены признаки метро (`61` фича против `63` в Мск и СПб).
   - **Сводная таблица качества на 5-fold Spatial Block CV (H3 Res 6 блоки):**

| Город ($N_{\text{train}}$, active / closed) | Модель | MAE, ₽ | RMSE, ₽ | MAPE, % | 95% ДИ MAPE (OOF) | $R^2$ |
|---|---|---:|---:|---:|---:|---:|
| **Москва** ($79\,697$: $75\,712 / 3\,985$) | `Ridge_Baseline_Tabular` | `9 183 785` | `30 559 730` | `33.32%` | — | `-0.8719` |
| | `RandomForest_Tabular` | `6 467 634` | `13 208 112` | `22.05%` | — | `0.7449` |
| | `CatBoost_Tabular` | `6 043 626` | `12 440 131` | `20.79%` | — | `0.7749` |
| | `LightGBM_Spatial_H3_OSM` | `7 022 757` | `14 959 505` | `20.35%` | `[20.92, 21.14]` | `0.7002` |
| | **`CatBoost_Spatial_H3_OSM`** | **`5 939 736`** | **`12 571 099`** | **`19.35%`** | **`[19.10, 19.32]`** | **`0.7758`** |
| **Санкт-Петербург** ($31\,140$: $30\,516 / 624$) | `Ridge_Baseline_Tabular` | `6 094 434` | `27 434 492` | `34.54%` | — | `-2.5042` |
| | `RandomForest_Tabular` | `3 691 437` | `8 687 461` | `20.46%` | — | `0.6764` |
| | `CatBoost_Tabular` | `3 496 581` | `8 164 573` | `20.04%` | — | `0.7301` |
| | `LightGBM_Spatial_H3_OSM` | `4 289 508` | `9 389 861` | `22.18%` | `[21.98, 22.33]` | `0.6497` |
| | **`CatBoost_Spatial_H3_OSM`** | **`3 630 082`** | **`8 212 848`** | **`19.90%`** | **`[19.83, 20.18]`** | **`0.7279`** |
| **Саратов** ($5\,728$: $4\,675 / 1\,053$) | `Ridge_Baseline_Tabular` | `1 302 293` | `2 506 343` | `21.51%` | — | `0.5128` |
| | `RandomForest_Tabular` | `1 037 771` | `1 702 005` | `17.60%` | — | `0.7553` |
| | `CatBoost_Tabular` | `989 251` | `1 642 719` | `16.74%` | — | `0.7731` |
| | `LightGBM_Spatial_H3_OSM` | `1 098 522` | `1 907 575` | `16.83%` | `[16.56, 17.32]` | `0.7066` |
| | **`CatBoost_Spatial_H3_OSM`** | **`968 506`** | **`1 665 225`** | **`15.64%`** | **`[15.14, 15.96]`** | **`0.7676`** |

   - **Slice-based Error Analysis и вклад признаков:** ошибка `CatBoost Spatial` на закрытых сделках стабильна и близка к активным (`20.43%` vs `19.14%` Мск; `20.28%` vs `20.00%` СПб; `14.88%` vs `15.71%` Саратов). Суммарный вклад 17 регулярных NLP-признаков составил `6.06%` (Мск), `6.45%` (СПб), `6.74%` (Саратов).
   - **Примечание по OOF CI:** `MAPE_mean_pct` вычисляется как среднее по 5 пространственным фолдам, а `MAPE_ci95` — бутстрепом по объединённым out-of-fold предсказаниям (`oof_preds`), что объясняет небольшие отличия весов фолдов (например, для `LightGBM` Москвы `20.35%` по фолдам против `[20.92, 21.14]` по всем объектам).
   - **Инвестиционные аномалии (`15% <= discount <= 65%`, `Z >= 1.0`, `is_share = 0`):** Москва — `3 292` (`3 136` active / `156` closed); СПб — `721` (`696` / `25`); Саратов — `170` (`125` / `45`).
2. **FastAPI сервис (`ml_service/api/`):**
   - Загружает 3 реальные модели `catboost_spatial_{city}.cbm`, 3 `TreeExplainer` и 3 региональных `SpatialMetricsEngine`; эвристика `price_scale` удалена полностью.
   - Новые и обновлённые эндпоинты: `POST /api/v1/check-actuality`, `GET /api/v1/price-history/{offer_id}`, `GET /api/v1/h3-layers` (`resolution` 7/8/9, `slice=all|active|closed`, `liquidity_pct`), `GET /api/v1/anomalies` (`city`, `include_closed`, `price_history`), `GET /api/v1/model-info?city=...`, `POST /api/v1/reload`.
   - **Проверка:** `ml_service/api/test_api.py` и `tests/test_clickhouse_and_ml.py` (**6/6 OK**), `GET http://localhost:8000/health` → `{"status":"healthy","model_loaded":true,"explainer_loaded":true,"loaded_cities":["moscow","saratov","spb"]}`.

---

### 2.5. Apache Airflow и Docker Compose (`pipeline/airflow/`, `docker-compose.yml`)

1. **Топология DAG (`real_estate_spatial_etl_ml_pipeline`):**
   - Актуальный синтаксис Airflow 2.10: `start_date=datetime(2026, 1, 1)`, `schedule="0 3 * * *"`, `Param` (`crawl_enabled`, `cities`, `crawl_max_pages`, `crawl_limit`, `actuality_batch_size`, `force_retrain`, `psi_threshold`, `ks_alpha`).
   - Отдельные `TaskGroup` для `moscow`, `spb`, `saratov`: `crawl_yandex_listings` (`--headless --skip-if-locked`) → `check_actuality_and_lifecycle` → `validate_raw_data` (потоковый `AuditInspector`) → `enrich_features_h3_osm` → `load_to_clickhouse_olap` (`--host clickhouse`) → `check_model_drift` (`ShortCircuitOperator`) → `retrain_catboost_model` → `reload_ml_api` (`http://ml_service:8000/api/v1/reload`, timeout `180s`).
2. **Мониторинг дрейфа `price_per_m2` (PSI + 2-sample KS-test):**
   - На текущем корпусе при временном разбиении 50/50 по `first_seen_at`/`parsed_at` получены стабильные значения (подтверждено и в Airflow, и в ноутбуке 02):
     - **Москва (`42 372` vs `42 373`):** $\text{PSI} = 0.0630$, $D_{\text{KS}} = 0.0852$ ($p = 3.79\times 10^{-134}$) → `drift_detected = False`;
     - **Санкт-Петербург (`15 946` vs `15 946`):** $\text{PSI} = 0.0654$, $D_{\text{KS}} = 0.0539$ ($p = 1.35\times 10^{-20}$) → `drift_detected = False`;
     - **Саратов (`2 871` vs `2 871`):** $\text{PSI} = 0.0451$, $D_{\text{KS}} = 0.0613$ ($p = 4.10\times 10^{-5}$) → `drift_detected = False`.
   - Защита от ложных срабатываний `min_ks_effect_size = 0.10` не даёт сверхбольшим выборкам провоцировать лишние переобучения при стабильном рынке.
3. **Интеграция в Docker Compose (`geoestate`):**
   - `pipeline/airflow/Dockerfile` на `apache/airflow:2.10.4-python3.11` содержит `Chromium 156.0.8078.108` и `ChromeDriver 156.0.8078.108` для `linux/arm64`; все 3 сервиса (`clickhouse`, `ml_service`, `airflow` на `localhost:8080`) находятся в статусе `healthy`.
   - Выполнены **два сквозных прогона DAG до статуса `success`**: полный по 3 городам (включая живой скрапинг 44 карточек СПб со 100% полнотой в контейнере Chromium) и ручной параметризованный прогон через REST API (`crawl_enabled=false`, `cities=["saratov"]`).
   - **Тесты:** `tests/test_airflow_dag.py` — **10/10 OK**.

---

### 2.6. Веб-дашборд (`web/`)

- **`AnomaliesRadar.tsx`:** проданные/снятые лоты скрыты по умолчанию (`hideSold = true`); добавлен переключатель `Скрывать проданные / Показать архив (N)`, бейдж `СНЯТО / ПРОДАНО`, срок экспозиции `days_on_market`, зачеркнутая прежняя цена `price_old` и процент изменения; в боковой панели — кнопка `Проверить актуальность` (`POST /api/v1/check-actuality`), статус/дата последней проверки и мини-график динамики цены `price_history` (`Recharts AreaChart`).
- **`H3Map.tsx`:** добавлена цветовая метрика `Ликвидность (доля проданных)` (`liquidity_pct`), легенда/тултип/инспектор с числом активных и закрытых лотов, а также селектор среза данных `Все (рынок) / Только активные / Архив проданных` (`all`/`active`/`closed`).
- **`AboutThesis.tsx`, `GeoEstateContext.tsx`, `Navbar.tsx`, `api.ts`:** динамическая отрисовка метрик 3 городов (CatBoost vs LightGBM, feature importance, slice errors), актуальные счётчики в шапке и поддержка `VITE_API_BASE_URL`.
- **Сборка:** `cd web && npx tsc --noEmit && npm run build` — **Exit 0** (0 ошибок TypeScript/Vite).

---

### 2.7. Ноутбуки (`notebooks/`) и материалы ВКР (`thesis/`)

- **`notebooks/`:**
  - `01_multimodal_spatial_cv_and_xai.ipynb` сохранён (фиксирует пилотный эксперимент Москвы 10k с RuBERT-tiny2; ячейки не имеют сохранённых outputs).
  - Создан и выполнен **`02_multicity_lifecycle_and_drift.ipynb`** (14 ячеек, 3 встроенных графика `matplotlib`, 0 ошибок): анализ 122 385 объектов 3 городов, H3-ликвидности (`4.23%` Мск, `3.11%` СПб, `19.95%` Саратов на плотных гексагонах $\ge 5$ лотов), эффекта смещения выжившего (`-1.14%`, `-5.56%`, `-4.12%` для закрытых сделок), 5-модельного бенчмарка с LightGBM и расчёта PSI/KS-дрейфа.
- **`thesis/latex/` и `thesis/docx/`:**
  - Создана папка `thesis/latex/images/` с 6 актуальными графиками `TreeSHAP` по 3 городам.
  - Актуализированы `main.tex`, `chapter2.tex`, `chapter3.tex`, `chapter4.tex`, `appendices.tex`; пересобран `thesis/latex/main.pdf` (**32 стр.** против 21 стр. до аудита).
  - Выявленные остаточные недочёты в `thesis/`: объём текста (~32 стр. при норме СГУ КНиИТ 55–70 стр. без приложений), отсутствие живых скриншотов UI/Airflow, ошибка кодировки `T1` в `thesis.bib` на кириллической фразе `Дата обращения` внутри `english`-записей, 65 предупреждений `Overfull \hbox`, пустые директории `thesis/docx/` и `thesis/defense/`.

---

## 3. Сводка реализованных ключевых улучшений (R1, R2, R3)

1. **R1 (Airflow + Docker):** превращён прототип DAG в промышленный мультигородской пайплайн с `TaskGroup` (`moscow`, `spb`, `saratov`), потоковым `AuditInspector`, `ShortCircuitOperator` (PSI + KS-тест по `price_per_m2`), headless Chromium `linux/arm64` в `docker-compose.yml` (`localhost:8080`), неблокирующей защитой `.collector.lock` и двумя успешными сквозными прогонами.
2. **R2 (Аудит и ключевые улучшения 3 городов):** ликвидирована синтетика OSM (`26 902` реальных `nwr` POI, `seed = 0`), преодолен разрыв `raw ↔ processed` (`15 353 → 122 385` лотов в единой схеме, `0` дублей), убран `price_scale`-хак в `ml_service`, обучены 3 региональные модели CatBoost + бенчмарк LightGBM (`MAPE`: `19.35%` Мск, `19.90%` СПб, `15.64%` Саратов), динамически подключены метрики в React-дашборде, обновлён `thesis/latex/` и выполнен ноутбук 02.
3. **R3 (Lifecycle & Price History):** введён сквозной запрет удаления проданных/снятых квартир (`5 724` архивных лота сохранены в датасетах, ClickHouse и ML-обучении), создана таблица `real_estate.price_history` (`122 385` срезов), реализованы `parser/actuality_checker.py`, эндпоинты `POST /api/v1/check-actuality`, `GET /api/v1/price-history/{id}`, срезы H3 `all/active/closed` и метрика ликвидности `liquidity_pct`, а также полный UX архива, живой перепроверки и графика истории цен в `AnomaliesRadar.tsx` и `H3Map.tsx`.

---

## 4. Приоритизированный план доработок для полноценной защиты ВКР (P0 / P1 / P2)

### Приоритет P0 — Критично для сдачи и защиты ВКР
1. **Расширение пояснительной записки `thesis/latex/` до 55–70 страниц (без приложений):**
   - **Глава 1:** добавить сравнительный анализ промышленных аналогов (Циан.Оценка, Домклик, СберИндекс, Zillow Zestimate) в виде сводной таблицы, расширенный литературный обзор методов GBDT / Spatial CV / XAI и формальную постановку функциональных и нефункциональных требований к системе.
   - **Глава 2:** добавить векторную схему архитектуры системы (TikZ) и ER-диаграмму таблиц ClickHouse (`raw_listings`, `enriched_listings`, `price_history`, `h3_hex_analytics`).
   - **Приложения (`appendices.tex`):** добавить фрагменты листингов ключевых модулей (`minted` — `spatial_metrics.py`, `trainer.py`, `real_estate_etl_ml_dag.py`, `init_db.sql`) по аналогии с эталоном из `legacy/real-estate-analytics-dashboard/report/`.
2. **Живые скриншоты веб-интерфейса и Airflow в `thesis/latex/images/`:**
   - Снять и вставить через `\screenshot` экраны: `ValuationCalculator` (прогноз + TreeSHAP), `H3Map` (слой ликвидности и срез `all/active/closed`), `AnomaliesRadar` (переключатель архива, кнопка «Проверить актуальность», график `price_history`), `AboutThesis` (3 города) и граф DAG в Apache Airflow (`localhost:8080`).
3. **Финальная типографика и чистая сборка PDF:**
   - Исправить ошибку `Command \CYRD unavailable in encoding T1` в `thesis/latex/thesis.bib` (заменить `note = {Дата обращения: ...}` у записей `language = {english}` на `urldate` или явное `\foreignlanguage{russian}{...}`), а также сократить `65` предупреждений `Overfull \hbox` (заменой длинных `\texttt{...}` на `\srce{...}`).
4. **Экспорт в `.docx` (`thesis/docx/`) и материалы защиты (`thesis/defense/`):**
   - Сконвертировать/подготовить итоговый файл пояснительной записки в `thesis/docx/` (для нормоконтроля и проверки на заимствования).
   - Создать презентацию в LaTeX Beamer (`thesis/defense/slides/`), текст доклада (`speech.md`) и пошаговый сценарий живой демонстрации системы (`docker compose`, Airflow `:8080`, React UI `:3000`).

### Приоритет P1 — Важно для научной глубины и воспроизводимости
1. **Масштабирование эмбеддингов `RuBERT-tiny2` на полный корпус 122k объектов (`pipeline/feature_engineering/run_nlp_enrichment.py`):**
   - Прогнать `cointegrated/rubert-tiny2` + `TruncatedSVD` (`nlp_emb_0..7`) на новых 3-городских датасетах (`84.7k` Мск, `31.9k` СПб, `5.7k` Саратов) и зафиксировать ablation-прирост от нейросетевых эмбеддингов поверх 17 регулярных правил на полном масштабе.
2. **Накопление многодневной динамики `days_on_market` и `price_history`:**
   - Провести серию регулярных ежедневных запусков DAG (`03:00 UTC` / `actuality_checker`) на протяжении 5–10 дней без `dry_run` (после завершения фонового хостового парсера), чтобы в базе и на графиках `AnomaliesRadar.tsx` накопились реальные многоточечные кривые снижения/роста цен и ненулевые сроки экспозиции.
3. **Обновление `notebooks/01_multimodal_spatial_cv_and_xai.ipynb`:**
   - Перевести первый ноутбук с legacy-файла (`10 441` строка) на сохранённый прогон с outputs или чётко разграничить его как «Пилотный эксперимент RuBERT-tiny2 ($N=10\,077$)» с выполненными ячейками.

### Приоритет P2 — Развитие и инженерная полировка
1. **Добор объявлений Авито в оконном режиме (`--no-headless`) или через резидентные прокси:** `804` целевых лота в Саратове, `1 626` в СПб и `6 175` в Москве для увеличения межплатформенного баланса источников (сейчас `>99%` базы составляет Яндекс.Недвижимость).
2. **Контейнеризация фронтенда `web/` в `docker-compose.yml`:** добавить Dockerfile с `nginx` (проксирующим `/api/` и `/health` на `ml_service:8000`) для развёртывания всей системы одной командой `docker compose up` на порту `3000`/`80`.
3. **Завершение текущей фоновой волны парсинга:** дождаться завершения `price_grid` (`161 693 / 175 000`) и импортировать резервные карточки СПб из `moscow/details_out_of_region.jsonl`, после чего выполнить плановый перезапуск обогащения через Airflow DAG.
