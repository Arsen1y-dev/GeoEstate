-- ====================================================================
-- Аналитическое хранилище ClickHouse для ВКР
-- Тема: «Интеллектуальная оценка и пространственный анализ рынка недвижимости»
-- Автор: Перфилов Арсений Сергеевич
-- База данных: real_estate
-- ====================================================================

CREATE DATABASE IF NOT EXISTS real_estate;

USE real_estate;

-- --------------------------------------------------------------------
-- 1. Таблица сырых спарсенных объявлений (raw_listings)
-- Движок ReplacingMergeTree(last_checked_at) сохраняет историю и исключает потерю закрытых лотов
-- --------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS real_estate.raw_listings (
    offer_id              String,
    source                LowCardinality(String) DEFAULT 'yandex',
    city                  LowCardinality(String),
    url                   String,
    title                 String,
    price                 Nullable(Float64),
    price_old             Nullable(Float64),
    price_change_pct      Nullable(Float32),
    price_per_m2          Nullable(Float64),
    rooms                 Nullable(Int16),
    is_studio             UInt8 DEFAULT 0,
    is_apartments         UInt8 DEFAULT 0,
    is_penthouse          UInt8 DEFAULT 0,
    is_share              UInt8 DEFAULT 0,
    is_closed             UInt8 DEFAULT 0,
    area_total            Nullable(Float32),
    area_living           Nullable(Float32),
    area_kitchen          Nullable(Float32),
    floor                 Nullable(Int16),
    floors_total          Nullable(Int16),
    ceiling_height        Nullable(Float32),
    building_year         Nullable(Int32),
    building_type         LowCardinality(Nullable(String)),
    building_series       LowCardinality(Nullable(String)),
    building_corpus       Nullable(String),
    developer             LowCardinality(Nullable(String)),
    renovation            LowCardinality(Nullable(String)),
    bathroom              LowCardinality(Nullable(String)),
    balcony               LowCardinality(Nullable(String)),
    windows               LowCardinality(Nullable(String)),
    address               Nullable(String),
    latitude              Nullable(Float64),
    longitude             Nullable(Float64),
    distance_to_center_km Nullable(Float32),
    metro_station         LowCardinality(Nullable(String)),
    metro_time_min        Nullable(UInt16),
    metro_transport_type  LowCardinality(Nullable(String)),
    deal_type             LowCardinality(Nullable(String)),
    is_newbuilding        Nullable(UInt8),
    parking               LowCardinality(Nullable(String)),
    has_elevator          Nullable(UInt8),
    has_concierge         Nullable(UInt8),
    has_garbage_chute     Nullable(UInt8),
    seller_name           Nullable(String),
    seller_type           LowCardinality(Nullable(String)),
    description           Nullable(String),
    photos_count          Nullable(UInt16),
    views_count           Nullable(UInt32),
    has_floor_plan        Nullable(UInt8),
    completeness_score    Nullable(Float32),
    first_seen_at         DateTime64(3, 'UTC') DEFAULT now64(3),
    last_checked_at       DateTime64(3, 'UTC') DEFAULT now64(3),
    closed_at             Nullable(DateTime64(3, 'UTC')),
    days_on_market        UInt32 DEFAULT 0,
    parsed_at             DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(last_checked_at)
PRIMARY KEY (city, source, offer_id)
ORDER BY (city, source, offer_id)
SETTINGS index_granularity = 8192;

-- --------------------------------------------------------------------
-- 2. Таблица гео-обогащенных объявлений (enriched_listings)
-- Единая схема для 3 городов с H3 (res 7/8/9), OSM POI, NLP-флагами и полями жизненного цикла
-- --------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS real_estate.enriched_listings (
    offer_id                   String,
    source                     LowCardinality(String) DEFAULT 'yandex',
    city                       LowCardinality(String) DEFAULT 'moscow',
    address                    String DEFAULT '',
    url                        String DEFAULT '',
    price                      Float64,
    price_old                  Nullable(Float64),
    price_change_pct           Nullable(Float32),
    rooms                      Int16 DEFAULT 1,
    is_studio                  UInt8 DEFAULT 0,
    is_apartments              UInt8 DEFAULT 0,
    is_penthouse               UInt8 DEFAULT 0,
    is_share                   UInt8 DEFAULT 0,
    is_closed                  UInt8 DEFAULT 0,
    is_newbuilding             UInt8 DEFAULT 0,
    area_total                 Float32 DEFAULT 0,
    area_living                Float32 DEFAULT 0,
    area_kitchen               Float32 DEFAULT 0,
    floor                      Int16 DEFAULT 0,
    floors_total               Int16 DEFAULT 0,
    ceiling_height             Float32 DEFAULT 0,
    building_year              Int32 DEFAULT 0,
    delivery_year              Int32 DEFAULT 0,
    latitude                   Float64 DEFAULT 0,
    longitude                  Float64 DEFAULT 0,
    dist_center_km             Float32 DEFAULT 0,
    price_per_m2               Float64 DEFAULT 0,
    building_age               Int32 DEFAULT 0,

    -- Атрибуты санузла
    bathroom_other             UInt8 DEFAULT 0,
    bathroom_not_stated        UInt8 DEFAULT 0,
    bathroom_separate          UInt8 DEFAULT 0,
    bathroom_combined          UInt8 DEFAULT 0,
    bathroom_combined_separate UInt8 DEFAULT 0,

    -- Вид из окон
    windows_courtyard          UInt8 DEFAULT 0,
    windows_other              UInt8 DEFAULT 0,
    windows_street             UInt8 DEFAULT 0,
    windows_not_stated         UInt8 DEFAULT 0,

    -- Ремонт
    renovation_design          UInt8 DEFAULT 0,
    renovation_other           UInt8 DEFAULT 0,
    renovation_euro            UInt8 DEFAULT 0,
    renovation_cosmetic        UInt8 DEFAULT 0,
    renovation_needs_repair    UInt8 DEFAULT 0,

    -- Наполнение и удобства
    has_furniture              UInt8 DEFAULT 0,
    has_appliances             UInt8 DEFAULT 0,

    -- Тип конструкции дома
    building_block             UInt8 DEFAULT 0,
    building_other             UInt8 DEFAULT 0,
    building_brick             UInt8 DEFAULT 0,
    building_monolith_brick    UInt8 DEFAULT 0,
    building_monolith          UInt8 DEFAULT 0,
    building_panel             UInt8 DEFAULT 0,

    -- Лифты и двор
    has_passenger_elevator     UInt8 DEFAULT 0,
    has_freight_elevator       UInt8 DEFAULT 0,
    yard_closed                UInt8 DEFAULT 0,
    yard_playground            UInt8 DEFAULT 0,
    yard_sportsground          UInt8 DEFAULT 0,

    -- Парковка
    parking_other              UInt8 DEFAULT 0,
    parking_barrier            UInt8 DEFAULT 0,
    parking_none               UInt8 DEFAULT 0,
    parking_open               UInt8 DEFAULT 0,
    parking_underground        UInt8 DEFAULT 0,

    -- Условия сделки
    deal_mortgage              UInt8 DEFAULT 0,
    deal_other                 UInt8 DEFAULT 0,
    deal_apartments            UInt8 DEFAULT 0,
    deal_direct                UInt8 DEFAULT 0,
    sale_other                 UInt8 DEFAULT 0,
    sale_not_stated            UInt8 DEFAULT 0,
    sale_free                  UInt8 DEFAULT 0,

    -- Этажность
    floor_relative             Float32 DEFAULT 0,
    is_first_floor             UInt8 DEFAULT 0,
    is_last_floor              UInt8 DEFAULT 0,

    -- Пространственные идентификаторы Uber H3
    h3_res7                    FixedString(15) DEFAULT '',
    h3_res8                    FixedString(15) DEFAULT '',
    h3_res9                    FixedString(15) DEFAULT '',

    -- Метрики доступности POI (расстояния в метрах и плотность в радиусе 1000 м)
    dist_metro_m               Float32 DEFAULT 0,
    count_metro_1000m          UInt16 DEFAULT 0,
    dist_schools_m             Float32 DEFAULT 0,
    count_schools_1000m        UInt16 DEFAULT 0,
    dist_parks_m               Float32 DEFAULT 0,
    count_parks_1000m          UInt16 DEFAULT 0,
    dist_malls_m               Float32 DEFAULT 0,
    count_malls_1000m          UInt16 DEFAULT 0,
    dist_healthcare_m          Float32 DEFAULT 0,
    count_healthcare_1000m     UInt16 DEFAULT 0,

    -- Интегральный индекс обеспеченности инфраструктурой (0..100)
    urban_quality_index        Float32 DEFAULT 0,

    -- Жизненный цикл объявления (никогда не удаляем закрытые лоты)
    first_seen_at              DateTime64(3, 'UTC') DEFAULT now64(3),
    last_checked_at            DateTime64(3, 'UTC') DEFAULT now64(3),
    closed_at                  Nullable(DateTime64(3, 'UTC')),
    days_on_market             UInt32 DEFAULT 0,
    parsed_at                  DateTime64(3, 'UTC') DEFAULT now64(3),
    created_at                 DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(last_checked_at)
PRIMARY KEY (city, source, offer_id)
ORDER BY (city, source, offer_id)
SETTINGS index_granularity = 8192;

-- --------------------------------------------------------------------
-- 3. Таблица истории изменения цен и закрытий (price_history)
-- --------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS real_estate.price_history (
    offer_id            String,
    city                LowCardinality(String),
    source              LowCardinality(String) DEFAULT 'yandex',
    price               Float64,
    is_closed           UInt8 DEFAULT 0,
    checked_at          DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(checked_at)
PRIMARY KEY (city, source, offer_id, checked_at)
ORDER BY (city, source, offer_id, checked_at)
SETTINGS index_granularity = 8192;

-- --------------------------------------------------------------------
-- 4. Таблица агрегатов по H3-гексагонам (h3_hex_analytics)
-- Поддержка срезов all / active / closed и метрик ликвидности экспозиции
-- --------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS real_estate.h3_hex_analytics (
    h3_index                 FixedString(15),
    resolution               UInt8,
    slice_type               LowCardinality(String) DEFAULT 'all',
    city                     LowCardinality(String),
    listings_count           UInt32,
    active_count             UInt32 DEFAULT 0,
    closed_count             UInt32 DEFAULT 0,
    closed_share_pct         Float32 DEFAULT 0,
    avg_days_on_market       Float32 DEFAULT 0,
    median_days_on_market    Float32 DEFAULT 0,
    price_per_m2_median      Float64,
    price_per_m2_mean        Float64,
    price_per_m2_std         Float64,
    urban_quality_index_mean Float32,
    centroid_lat             Float64,
    centroid_lon             Float64,
    boundary_geojson         String,
    updated_at               DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(updated_at)
PRIMARY KEY (resolution, slice_type, city, h3_index)
ORDER BY (resolution, slice_type, city, h3_index)
SETTINGS index_granularity = 8192;

-- --------------------------------------------------------------------
-- 5. Аналитические представления (Views) с использованием FINAL
-- --------------------------------------------------------------------

-- Аналитический срез цен, качества среды и ликвидности по гексагонам (res 8)
CREATE OR REPLACE VIEW real_estate.v_h3_res8_hotspots AS
SELECT
    city,
    h3_res8,
    count() AS total_listings,
    countIf(is_closed = 0) AS active_listings,
    countIf(is_closed = 1) AS closed_listings,
    round(countIf(is_closed = 1) / greatest(count(), 1) * 100.0, 2) AS closed_share_pct,
    round(quantile(0.50)(days_on_market), 1) AS median_days_on_market,
    round(quantile(0.50)(price_per_m2), 2) AS median_sqm_price,
    round(avg(price_per_m2), 2) AS avg_sqm_price,
    round(avg(area_total), 1) AS avg_area,
    round(avg(urban_quality_index), 2) AS avg_quality_index,
    round(avg(dist_metro_m), 1) AS avg_dist_metro_m
FROM real_estate.enriched_listings FINAL
GROUP BY city, h3_res8
HAVING count() >= 3;

-- Поиск потенциально недооцененных лотов (с сохранением статуса закрытия и истории цены)
CREATE OR REPLACE VIEW real_estate.v_undervalued_candidates AS
SELECT
    e.offer_id,
    e.source,
    e.city,
    e.address,
    e.price,
    e.price_old,
    e.price_change_pct,
    e.area_total,
    e.price_per_m2,
    h.median_sqm_price,
    round((h.median_sqm_price - e.price_per_m2) / h.median_sqm_price * 100, 2) AS discount_pct,
    e.urban_quality_index,
    e.dist_metro_m,
    e.is_closed,
    e.first_seen_at,
    e.last_checked_at,
    e.closed_at,
    e.days_on_market,
    e.url
FROM real_estate.enriched_listings AS e FINAL
INNER JOIN real_estate.v_h3_res8_hotspots AS h
    ON e.city = h.city AND e.h3_res8 = h.h3_res8
WHERE (h.median_sqm_price - e.price_per_m2) / h.median_sqm_price >= 0.20
  AND e.area_total > 20
ORDER BY discount_pct DESC;
