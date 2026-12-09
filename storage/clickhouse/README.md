# ClickHouse OLAP Storage

Аналитическое хранилище на базе СУБД **ClickHouse** для высокопроизводительного пространственного анализа рынка недвижимости и агрегации полигонов Uber H3.

---

## 1. Архитектура хранилища

- **Образ:** `clickhouse/clickhouse-server:24.3-alpine`
- **Порты:**
  - `8123` — HTTP REST API (для Python ETL загрузчиков, FastAPI и дашбордов)
  - `9000` — Native TCP protocol
- **База данных:** `real_estate`
- **Таблицы:**
  - `real_estate.raw_listings` — исходные спарсенные объекты (`ReplacingMergeTree(parsed_at)`)
  - `real_estate.enriched_listings` — гео-обогащенные объявления со всеми H3-индексами, расстояниями до POI и качеством локации (`ReplacingMergeTree(created_at)`)
  - `real_estate.h3_hex_analytics` — агрегированные показатели по гексагонам (res 8, res 9) с полигонами GeoJSON (`ReplacingMergeTree(updated_at)`)
- **Представления (Views):**
  - `real_estate.v_h3_res8_hotspots` — сводная статистика стоимости и инфраструктуры по гексагонам
  - `real_estate.v_undervalued_candidates` — предварительный радар недооцененных лотов (дисконт > 20% к медиане района)

---

## 2. Быстрый запуск через Docker

```bash
# 1. Перейдите в директорию хранилища
cd storage/clickhouse

# 2. Запустите контейнер ClickHouse
docker compose up -d

# 3. Проверьте статус готовности
docker compose ps
curl http://localhost:8123/ping
# Ответ: Ok.
```

---

## 3. Загрузка данных (ETL)

Для загрузки подготовленных датасетов запустите:

```bash
# Загрузка в живой ClickHouse
python3 storage/clickhouse/loader.py

# Или проверка структуры без отправки в БД (dry-run)
python3 storage/clickhouse/loader.py --dry-run
```

---

## 4. Нативные пространственные функции ClickHouse

ClickHouse «из коробки» поддерживает модуль Uber H3:
- `geoToH3(lon, lat, res)` — конвертация долготы и широты в H3-индекс
- `h3ToGeo(h3Index)` — получение центроида ячейки
- `h3Distance(h3_1, h3_2)` — расчет топологического расстояния в сетке ячеек
- `h3CellAreaM2(h3Index)` — площадь ячейки в квадратных метрах

Примеры запросов находятся в файле `storage/clickhouse/queries.sql`.
