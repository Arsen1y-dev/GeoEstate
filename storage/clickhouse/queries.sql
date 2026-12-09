-- ====================================================================
-- Набор аналитических SQL-запросов к ClickHouse
-- Для дипломной работы (раздел 3: Пространственный анализ, жизненный цикл и OLAP-запросы)
-- ====================================================================

-- 1. Проверка состояния таблиц и количества записей
SELECT 'raw_listings' AS table_name, count() AS rows_count FROM real_estate.raw_listings FINAL
UNION ALL
SELECT 'enriched_listings', count() FROM real_estate.enriched_listings FINAL
UNION ALL
SELECT 'price_history', count() FROM real_estate.price_history FINAL
UNION ALL
SELECT 'h3_hex_analytics', count() FROM real_estate.h3_hex_analytics FINAL;


-- 2. Пространственный анализ: расчет H3-индекса на лету через нативную функцию ClickHouse geoToH3
SELECT
    city,
    offer_id,
    latitude,
    longitude,
    h3_res8 AS stored_h3,
    lower(hex(geoToH3(longitude, latitude, 8))) AS ch_native_h3,
    price_per_m2,
    urban_quality_index,
    is_closed
FROM real_estate.enriched_listings FINAL
LIMIT 10;


-- 3. Топ-10 самых престижных локаций (по медианной стоимости за м² в гексагоне res 8)
SELECT
    city,
    h3_res8,
    count() AS offers_count,
    countIf(is_closed = 1) AS closed_count,
    round(countIf(is_closed = 1) / greatest(count(), 1) * 100.0, 2) AS closed_share_pct,
    round(quantile(0.50)(price_per_m2), 0) AS median_sqm_price,
    round(avg(price_per_m2), 0) AS mean_sqm_price,
    round(avg(dist_metro_m), 0) AS avg_metro_dist,
    round(avg(urban_quality_index), 2) AS avg_urban_index
FROM real_estate.enriched_listings FINAL
GROUP BY city, h3_res8
HAVING offers_count >= 5
ORDER BY median_sqm_price DESC
LIMIT 10;


-- 4. Топ-10 районов с наивысшим индексом городской инфраструктуры и доступной ценой
SELECT
    city,
    h3_res8,
    count() AS offers_count,
    round(avg(urban_quality_index), 1) AS urban_index,
    round(quantile(0.50)(price_per_m2), 0) AS median_sqm_price,
    round(avg(dist_parks_m), 0) AS avg_park_dist,
    round(avg(count_schools_1000m), 1) AS avg_schools_nearby
FROM real_estate.enriched_listings FINAL
GROUP BY city, h3_res8
HAVING offers_count >= 5 AND urban_index >= 45.0
ORDER BY median_sqm_price ASC
LIMIT 10;


-- 5. Поиск активных аномально недооцененных квартир (инвестиционный радар)
SELECT
    offer_id,
    city,
    source,
    address,
    round(price, 0) AS price_rub,
    price_old,
    price_change_pct,
    round(price_per_m2, 0) AS sqm_price,
    median_sqm_price,
    discount_pct,
    urban_quality_index,
    dist_metro_m,
    is_closed,
    days_on_market,
    url
FROM real_estate.v_undervalued_candidates
WHERE discount_pct >= 25.0
  AND is_closed = 0
ORDER BY discount_pct DESC
LIMIT 15;


-- 6. Анализ ликвидности и вымывания экспозиции по городам и H3-гексагонам
SELECT
    city,
    resolution,
    slice_type,
    count() AS hexagons_count,
    sum(listings_count) AS total_listings,
    round(avg(closed_share_pct), 2) AS avg_liquidity_pct,
    round(quantile(0.50)(median_days_on_market), 1) AS median_dom_days
FROM real_estate.h3_hex_analytics FINAL
GROUP BY city, resolution, slice_type
ORDER BY city, resolution, slice_type;


-- 7. История изменения цен по наиболее волатильным лотам
SELECT
    city,
    source,
    offer_id,
    count() AS snapshots_count,
    min(price) AS min_price,
    max(price) AS max_price,
    max(is_closed) AS ever_closed,
    min(checked_at) AS first_snapshot,
    max(checked_at) AS latest_snapshot
FROM real_estate.price_history FINAL
GROUP BY city, source, offer_id
HAVING snapshots_count > 1
ORDER BY snapshots_count DESC, latest_snapshot DESC
LIMIT 20;
