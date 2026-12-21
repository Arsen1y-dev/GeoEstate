# Закрытая панель GeoEstate

Панель содержит только агрегаты мониторинга. Это отдельная служба на **127.0.0.1:18731**, не маршрут веб-дашборда GeoEstate. Не добавляйте маршрут или порт в Nginx, публичный firewall или Compose. Вне сервера доступ только через SSH. Панель ничего не записывает в архивы, не обращается к Docker API и не управляет процессами.

## Mac

1. Для тестовой сводки: `deploy/GeoEstate-Operator.command --fixture`. Синтетические данные явно помечены. Сценарий открывает страницу и держит процесс до Control+C.
2. Для сервера положите **одну строку** с уже разрешённым SSH-алиасом в `~/.config/geoestate/operator-host` (вне репозитория) или передайте `GEOESTATE_OPERATOR_SSH_TARGET`. Затем запустите `deploy/GeoEstate-Operator.command` двойным кликом. Он использует существующую конфигурацию и ключи OpenSSH; пароли не спрашивает и не сохраняет.
3. Браузер открывает `http://127.0.0.1:18731/`. Не закрывайте окно терминала, пока смотрите панель. При изменении ключа или первом неизвестном хосте соединение не открывается. Проверять ключ у администратора, не отключать `StrictHostKeyChecking`.

Если нужен отдельный разрешённый SSH-маршрут, задайте его в файле `~/.config/geoestate/operator-ssh.conf` с правами 0600. Тогда сценарий использует его вместо общей SSH-конфигурации и по-прежнему проверяет ключ хоста. Не добавляйте ключи и данные соединения в Git.

Без сценария можно открыть локальный SSH-forward на тот же порт: `ssh -o StrictHostKeyChecking=yes -o ExitOnForwardFailure=yes -N -L 127.0.0.1:18731:127.0.0.1:18731 <существующий-алиас>`. Не заменяйте адрес в браузере публичным IP.

## Установка на VPS: отдельный операторский процесс

Только после согласованной установки. Используйте непривилегированного системного пользователя `geoestate-operator`, без root или группы Docker. Копируйте только каталог `operator_panel` в отдельную папку `/opt/geoestate-operator` с кодом, принадлежащим root. Обслуживаемый код и архивы основной GeoEstate не требуют изменений. Unit `deploy/geoestate-operator.service` предполагает этот каталог и Python 3.11+.

Создайте каталоги `/var/lib/geoestate-operator` и `/var/lib/geoestate-operator/input` с читаемым для службы доступом, но **без права записи**. У службы нет доступа к каталогу архива, профилю браузера, локальным секретам и каталогу резервных копий. Для журнала добавьте hard link существующего `data/monitoring/runs.jsonl` как `/var/lib/geoestate-operator/input/runs.jsonl` на том же разделе. Штатный писатель открывает журнал на дозапись, чтение не блокирует его. Если журнал когда-либо изменят на новый inode, администратор должен атомарно заменить входную ссылку: панель не восстановит её сама, старое время будет отмечено просрочкой. Не используйте символическую ссылку: вход является только обычным файлом. Если hard link невозможен, предоставьте регулярную read-only копию журнала с подтверждённым временем обновления. Не открывайте приложению весь каталог мониторинга.

При явной авторизованной ручной разблокировке можно обновить отдельную копию отметки Яндекса `input/access-confirmed-at` из существующего штатного маркера времени. Панель не создаёт такую отметку и не снимает блокировку в службе. Без маркера она консервативно показывает ограничение по последнему наблюдению, пока не истечёт окно.

Хост измеряется по `/proc/meminfo`, `/proc/pressure/memory` и свободному месту `statvfs` раздела `/`. Память **конкретного** процесса мониторинга берётся из cgroup v2: в необязательном `/etc/geoestate-operator.env` задайте `GEOESTATE_OPERATOR_MONITOR_CGROUP` абсолютным путём к **активной** cgroup мониторинга, проверенным администратором. После смены контейнера перепроверьте путь. Если его нет, панель не смешивает общую память хоста с лимитом процесса. `memory.current` включает файловый кэш; количество OOM-завершений относится к текущей cgroup.

Два необязательных файла публикует только доверенный администратор, атомарно после проверки:

- `/var/lib/geoestate-operator/verified-backup.json`: `{"status":"verified","verified_at":"<ISO8601 с часовым поясом>","verification_sha256":"<64 строчные hex-цифры>"}`. Заполняйте после проверки записанного манифеста и его содержимого, не по дате каталога. Это время проверки, не время создания копии. Хеш не показывается в браузере.
- `/var/lib/geoestate-operator/active-release.json`: `{"status":"observed","observed_at":"<ISO8601 с часовым поясом>","monitoring":"<commit>","api":"<commit>","dashboard":"<commit>"}`. Это отметка фактической сверки запущенных версий, не текущий HEAD рабочей копии. Неизвестную ревизию оставьте пустой; время сверки показывает возраст сведений.

Проверьте unit, привязку только к loopback, отклонение неправильного Host и любых методов кроме GET. Из внешней сети порта быть не должно. Проверьте обычный мониторинг отдельно: служба панели не ставит команды в очередь, не включает и не перезапускает браузер.

## Как читать числа

Остаток измерен **до сбора** в последнем цикле города. В журнале нет точного остатка после цикла. Если замер старше 30 минут, число маркируется устаревшим; отсутствие записи не превращается в ноль. Порог просрочки цикла 30 минут учитывает штатную паузу после неуспешного прохода.

Ссылки, принятые карточки и подтверждённые перепроверки взяты из последней записи каждой стадии. Времена могут различаться; это не конверсия одной партии. Из перепроверок подтверждёнными считаются только активные и снятые карточки, а не неясные результаты. Объекты вне региона не относятся к принятым. Ручной поиск ссылок не считается штатным циклом. В журнале читается не больше 1 МиБ последних записей; конфиденциальные строки и личные данные отбрасываются перед формированием JSON.

## Локальная проверка

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p test_operator_panel.py
deploy/GeoEstate-Operator.command --fixture --no-open
```

Команда с тестовыми данными никогда не читает рабочий журнал или резервные копии.

Для браузерного сценария задайте `PLAYWRIGHT_MODULE` и при необходимости `CHROME_EXECUTABLE`; запустите `node tests/check_operator_browser.cjs` при открытом локальном тестовом запуске. `BROWSER_ENGINE=webkit` проверяет WebKit. Сценарий блокирует внешние запросы, проверяет 390 и 1440 px, обе темы, клавиатуру, ошибку и повторное получение сводки.

## Stage 4 (pilot, separate from SSH-only listener)

**Do not expose HTTP or port 18732.** The existing SSH launcher and private listener 18731 are unchanged. Install `operator_panel/admin.py` alongside the existing operator module, keep both loopback only. Generate a credential interactively on the server (`umask 077; python3 -m operator_panel.admin --make-credential > /etc/geoestate-admin-credential.json`) in a fresh root-controlled shell; do not put the password or hash into Git, chat, logs or command-line arguments. The unit loads it through systemd `LoadCredential`. Set `/etc/geoestate-admin.env` with `GEOESTATE_ADMIN_ORIGIN=https://<actual certificate name or IP>`; create as root. The admin service is disabled until HTTPS, auth and rollback have been tested. Include `nginx.geoestate-admin.inc` only in the HTTPS server. Port 80 `/admin/` must not proxy to either backend. The login accepts only same-origin HTTPS POST, uses PBKDF2-SHA256 600k iterations, secure HttpOnly SameSite strict cookie, 30 min idle / 8h max and 5 attempts/minute globally. In-memory sessions invalidate on restart. The browser only sees read-only aggregate data, logout invalidates session, auth events log outcome only. This is a one-account admin, not a user-management system.

## Stage 4 (telemetry)

`geoestate-ops-facts.py` is a root-only publisher, not a web server. Install root-owned in `/opt/geoestate-operator/geoestate-ops-facts.py`, `geoestate-ops-facts.service` and timer under `/etc/systemd/system`, test service once and inspect the resulting aggregate `operations.json` (readable to the operator service). Then enable timer if appropriate. It publishes only allowlisted status/cgroup counters and bounded Airflow report; stale snapshots are marked. No Docker socket or operation rights are granted to web service. Preserve existing verified-backup and active-release facts until the backup manifest and actual deployed revision have independently been verified. Never mark an image tag as a source commit if lineage is unknown. A successful journal quality check is not proof of sustainable Engels intake: separately displayed approved_file status is independent of native collection/recheck counters.

Airflow is deployed in `/opt/geoestate-airflow-ops`, not the legacy DAG under `pipeline/airflow`. The `airflow_ops` directory in this patch is a copy of the active deployment's standalone source; install only the two modified `orchestration` modules after confirming their old SHA and preserving originals. Keep `dags/`, `compose.yml`, state database, report directory and journal bind mount untouched. Confirm next scheduled DAG run or use approved manual trigger; do not replace the DB. `tests/test_ops_stage4.py` covers four-city and separate feed parsing + logout/gates/timeouts. All code delivery remains staged until review on target.
