# GeoEstate

Дашборд рынка недвижимости, оценка стоимости квартир и мониторинг объявлений для Москвы, Санкт-Петербурга и Саратова.

- `web/` — React и Vite
- `ml_service/` — FastAPI, модели CatBoost и объяснения прогнозов
- `parser/` — сбор объявлений и перепроверка актуальности
- `pipeline/` и `storage/` — Airflow, подготовка данных и ClickHouse

Архитектура и форматы данных описаны в [PROJECT.md](PROJECT.md).

## Развёртывание

Поместите рабочие данные в `data/`. Каталоги `raw/`, `processed/` и `geo_osm/` содержат объявления и геоданные. В `monitoring/` можно восстановить сохранённые контрольные точки. Контейнеры используют общую группу `2000` для записи в `data/` и `ml_service/models/`. Добавьте этой группе права записи и установите пароль Airflow в `.env` по образцу `.env.example`.

```bash
docker compose -f docker-compose.yml -f compose.vps.yml up -d --build clickhouse ml_service airflow
docker compose -f docker-compose.yml -f compose.vps.yml up -d --build monitoring
```

Для фронтенда выполните `npm ci` и `npm run build` в `web/`. Поместите содержимое `web/dist/` в `/var/www/geoestate` и подключите [конфигурацию Nginx](deploy/nginx.geoestate.conf).

Airflow и внутренний API слушают локальные порты VPS. Для доступа к Airflow используйте SSH-туннель к порту 8080. Дневной DAG при первом развёртывании поставлен на паузу. Контейнер `monitoring` выполняет сбор и перепроверку по очереди и хранит контрольную точку в `data/monitoring/`.

На VPS сбор и перепроверка используют Chromium с окном и отдельным профилем. Если Яндекс запросит ручную проверку, откройте окно через SSH-туннель к порту 16081 по адресу `http://127.0.0.1:16081/vnc.html?autoconnect=true&resize=scale`. На прохождение отводится пять минут.

Для автоматического восстановления установите `deploy/geoestate-watchdog.sh` как `/usr/local/sbin/geoestate-watchdog` с правами 755, а файлы `geoestate-watchdog.service` и `geoestate-watchdog.timer` поместите в `/etc/systemd/system/`. Выполните `systemctl daemon-reload` и `systemctl enable --now geoestate-watchdog.timer`. При плановом обслуживании остановите таймер. События восстановления доступны через `journalctl -u geoestate-watchdog.service`.
