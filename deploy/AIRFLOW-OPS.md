# GeoEstate: Airflow для операций, не для сбора

Независимый штатный монитор продолжает открывать объявления и обновлять курсор сам. Airflow не запускает сбор ссылок, карточек, перепроверку, обучение, обработку CAPTCHA или внешние запросы. Старый контейнер `geoestate-airflow` и его DAG в этот релиз не входят.

Один DAG `geoestate_data_operations` ежедневно в 03:20 по Саратову:

1. `nightly_quality` проверяет ограниченный хвост журнала, отсутствие устаревших/ошибочных стадий и записывает приватный отчёт с причиной. Нездоровое состояние считается ошибкой задачи, а не исправляется автоматически.
2. `operational_summary` запускается после любого исхода первой задачи и сверяет дату отчёта с реальным началом конкретного запуска. Атомарно заменяет короткую сводку трёх городов. При свежем неуспешном отчёте записывает degraded; при пропавшем, битом или старом отчёте — unknown. В обоих случаях задача завершается ошибкой, поэтому DAG остаётся неуспешным. Не подставляет вчерашний отчёт вместо сегодняшнего. Сводка не доказывает, что только что собранные объявления уже перепроверены.

Сводка показывает суммарное число принятых карточек, подтверждённых и неясных перепроверок за окно отчёта, а также время последних наблюдений по стадиям. Независимые числа остаются видны при degraded, отсутствующие поля — null, а не ноль.

Ни SMTP, ни веб-интерфейс, ни сеть, ни Docker socket, ни архив, ни секреты проекта процессу не доступны. Нет автоматического повторного парсинга, исторического прогона или повторов при ошибке. Airflow хранит собственные метаданные в отдельной SQLite, запускает не больше одной задачи одновременно, ограничен 1 ГиБ и половиной CPU; превышение лимита видно в статистике контейнера. Host swap не меняется. Логи запуска ограничены 3 файлами по 2 МБ; локальные логи задач/SQLite не применяют автоматическое удаление. Проверять их объём при плановом обслуживании, не чистить во время работающего scheduler.

## Проверка, установка и откат

Работать в новом каталоге `/opt/geoestate-airflow-ops`, не использовать существующий Compose GeoEstate. Из точной сверенной ревизии копировать только `pipeline/airflow_ops/{compose.yml,dags,orchestration}`; каталоги и код принадлежат root. Проверить существующий локальный Airflow image ID, версию 2.10.4 и Python 3.11 офлайн в изолированном контейнере; назначить отдельный локальный тег (никакой загрузки из реестра). Перед продом прогнать Compose render, DAG import и два шага на синтетическом журнале с временной SQLite и синтетическими отчётами, без подключения рабочего ввода. Проверить фактический пик RAM и отсутствие событий OOM; не увеличивать лимит, если это нарушает запас production.

Создать отдельные root-only каталоги для входа и приватные `state` и `reports` с правами 0700 и владельцем 50000:0. Для ввода использовать hard link существующего `data/monitoring/runs.jsonl` на том же разделе (исходные права не меняются) и передавать в контейнер только этот файл `ro`. Проверить идентичность inode источника, не выдавать volume на весь каталог. При ротации inode администратор заменяет hard link и пересоздаёт только scheduler: существующий bind будет видеть прежний inode, а отчёт корректно отметит устаревание.

Сохранить отдельный приватный `--env-file` с четырьмя путями/локальным образом, без ключей:

- `GEOESTATE_OPS_IMAGE`: отдельный проверенный локальный тег.
- `GEOESTATE_OPS_JOURNAL`: проверенный путь к входному обычному файлу.
- `GEOESTATE_OPS_STATE` и `GEOESTATE_OPS_REPORTS`: отдельные абсолютные приватные каталоги.

Проверить render: только сервис scheduler, сеть none, ноль портов, исходники ro, журнал ro, два отдельных rw-каталога. Команды для согласованной установки:

```sh
cd /opt/geoestate-airflow-ops
docker compose --env-file /etc/geoestate-airflow-ops.env -p geoestate-airflow-ops -f compose.yml config
docker compose --env-file /etc/geoestate-airflow-ops.env -p geoestate-airflow-ops -f compose.yml up -d --no-deps --no-build --pull never scheduler
docker compose --env-file /etc/geoestate-airflow-ops.env -p geoestate-airflow-ops -f compose.yml logs --tail 40 scheduler
```

Сверить `docker inspect` и cgroup: RAM 1 ГиБ, swap 0 у этого контейнера, запуск scheduler без UI и внутреннего сервера логов, отдельные bind mounts, другие контейнеры не перезапущены. После явного согласования ручной проверки выполнить один `airflow dags trigger geoestate_data_operations` в отдельном контейнере scheduler через `docker exec geoestate-airflow-ops`, не поднимать дополнительные workers; штатное расписание от этого не меняется.

Откат: `docker compose --env-file /etc/geoestate-airflow-ops.env -p geoestate-airflow-ops -f compose.yml stop scheduler`. Не трогать старый контейнер, Nginx, исходный журнал, очередь, архив, данные модели или серверную базу. Отчёты и SQLite остаются для диагностики.

Для безопасного чтения отчёта владельцем VPS используйте через SSH только файл <GEOESTATE_OPS_REPORTS>/operational-summary.json; не публикуйте его, журнал или директорию отчётов в Nginx.

Лимит повышен только для нового контейнера: первый VPS-пилот при 512 МиБ показал OOM при одновременной работе планировщика и одной задачи. Отдельный fixture без этого перекрытия пиков проблему не выявил.

Владелец отдельно попросил оставить новому Airflow 1 ГиБ запаса (тот же лимит без дополнительного swap); остальные контейнеры, host swap и тариф не изменяются.

### Snapshot age versus live monitoring

The currently deployed nightly DAG is active and unpaused, at 03:20 Saratov (23:20 UTC the previous day). It is deliberately not a live operational counter. A manual report at 15:34 UTC on December 21, 2026 was still being displayed by fresh five-minute facts snapshots at 19:07 UTC. This was schedule/cached-report semantics, not proof of a stalled scheduler; the scheduled run on December 20 had failed its data quality task and published degraded. Preserve the existing daily resource budget, rather than automatically retrying or increasing frequency on a busy VPS. The operator now reports exact age, quality checked/generated times, accounting window, expected daily 03:20 and next deadline (03:40 Saratov, 20-minute grace). A check older than two hours is historical, not a live queue count, but only a missing report or one older than the most recent required scheduled start is overdue. Invalid/future timestamps are unknown, not current success. This is snapshot freshness, not proof whether a manual or scheduled DAG ran.
