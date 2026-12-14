# Локальная проверка GeoEstate

Ниже — проверка интерфейса и API на существующих локальных данных. Она не запускает парсер, перепроверку объявлений, ClickHouse или обновление моделей.

## Запуск

```sh
GEOESTATE_NO_OPEN=1 CLICKHOUSE_HOST='' PYTHONDONTWRITEBYTECODE=1 zsh web/GeoEstate.command
```

Дашборд: `http://127.0.0.1:3000/`. Оценка становится доступна после загрузки действующих моделей. `Ctrl+C` останавливает свой запуск. Для проверки внешних браузеров и размеров открыть локальный адрес в Safari и Chrome. Проверить обе темы, шесть разделов, смену города, переходы «радар → оценка» и «радар → карта», сохранение/восстановление оценки и работу без горизонтальной прокрутки.

## Автоматические проверки

```sh
PYTHONDONTWRITEBYTECODE=1 CLICKHOUSE_HOST='' PYTHONPATH="$PWD/tests:$PWD" \
  .venv_ml/bin/python -m unittest test_dashboard_anomalies test_valuation_catalog \
  test_market_map test_radar_readonly test_market_analytics test_price_history test_price_models.PriceTransformTests

PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m unittest \
  parser.test_lifecycle_and_actuality.TestLifecycleAndActuality.test_schema_lifecycle_fields_and_legacy_compatibility \
  parser.test_lifecycle_and_actuality.TestLifecycleAndActuality.test_reconcile_links_actuality_and_partial_trailing_line \
  parser.test_extractors_and_audit.TestParserCompleteness.test_url_validation_and_keys \
  parser.test_extractors_and_audit.TestParserCompleteness.test_fractional_sale_in_description

node --test web/scripts/*.test.mjs
(cd web && npm run build -- --outDir "$(mktemp -d /tmp/geoestate-build.XXXXXX)")
```

У браузерного сценария `web/scripts/geoestate-validation.cjs` используются существующие Playwright и браузер; устанавливать их или менять профиль пользователя не нужно. Если Playwright не найден Node, передать путь к установленному пакету в `PLAYWRIGHT_MODULE`, а путь к Chrome в `CHROME_EXECUTABLE`. Сценарий перехватывает POST-расчёты и не отправляет их на сервер; проверяет граничные вводы, повреждённые ответы, независимость оценки от факторов, поздний ответ и порядок закрытия панели/полноэкранной карты.

Для сценариев редактуры и работы с ценой/адресом используйте `web/scripts/editorial-ux5-validation.cjs`, `web/scripts/valuation-ux1-validation.cjs` и `web/scripts/valuation-contrast-validation.cjs`. Они используют локальные фикстуры, отдельный профиль браузера и не отправляют запросы в живой API.

Для цепочки «Радар → Карта → Оценка → назад к тому же объявлению» запустить `node web/scripts/valuation-decision-validation.cjs` с теми же переменными браузера. На 320, 390 и 1512 px сценарий проверяет доступность действий, даты, перенос исходной цены, сохранение предупреждения после пересчёта, правку цены продавца и восстановление из истории. Фикстуры также проверяют ошибку и повторный запрос расчёта, пропуски в данных об аналогах и случай, когда только исходная оценка требует проверки. По умолчанию ответы подменены, `REAL_LOCAL=1` проверяет Малую Филёвскую на работающем локальном API. Серверные POST разрешены только для явно запрошенного прогноза и его факторов; перепроверка объявлений не запускается.

## Производительность API

```sh
PYTHONDONTWRITEBYTECODE=1 .venv_ml/bin/python tests/geoestate_read_benchmark.py --repeats 2
```

Скрипт на каждое измерение поднимает только временный HTTP-процесс на loopback, без ML lifespan. Первый запрос не прогрет в процессе, файловый кеш ОС не очищается. Второй запрос использует те же данные и маршруты. Отдельно измеряются единственный запрос карты Москвы и три параллельных городских запроса. Записываются время старта и ответов, пиковый RSS, HTTP-статус, размер и SHA-256 тела. Цифры не являются временем загрузки страницы или SLA.

На данном Mac медиана холодного запроса карты Москвы уменьшилась с 5,30 до 4,15 с; при параллельном запросе трёх городов — с 8,01 до 6,33 с. Пиковый RSS параллельного замера снизился с 224 до 214 МиБ. Тела 24 ответов до и после побайтово совпали. Аналитика и радар остаются зависимыми от размера локальных выгрузок; холодная аналитика заняла около 6,7 с.

После UX-доработки: `--profiles analytics analytics90 radar` отдельно сравнивает Москву за 30 и 90 дней и радар при пороге 15%. Для аналитики 30 дней получено 6,65 → 5,94 с, для радара 2,72 → 2,54 с холодного процесса и 60 → 13 мс при повторном запросе. Для 90 дней устойчивого выигрыша в двух прогонах не видно. Тела ответов после изменений побайтово совпадают; сбор данных и дополнительный прогрев не запускаются.

## Районы: сравнение и производный индекс

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PWD/tests:$PWD" .venv_ml/bin/python -m unittest test_market_districts
BROWSER_ENGINE=chromium node web/scripts/market-districts-validation.mjs
BROWSER_ENGINE=webkit node web/scripts/market-districts-validation.mjs
```

Браузерные проверки используют локальный адрес (`GEOESTATE_HTTP`), установленный Playwright и настоящие ответы API. Для каждого города проверяются ширины 320, 390 и 1512 px, поиск и выбор, две метки, одинаковые условия сравнения, возврат из другого раздела и города, перезагрузка, клавиша Escape и пустая выборка. Пара районов записывается по идентификаторам в текущей вкладке отдельно для города, без адресов и цен в URL. После смены вкладки браузера восстановление не гарантировано.

Для чистого замера задайте новый **пустой** каталог вне данных и используйте его в одном запуске с тремя повторами:

```sh
GEOESTATE_DISTRICT_CACHE_DIR="$(mktemp -d /tmp/geoestate-districts.XXXXXX)" PYTHONDONTWRITEBYTECODE=1 \
  .venv_ml/bin/python tests/geoestate_read_benchmark.py --repeats 3 --profiles districts_moscow districts_spb districts_saratov
```

Для каждого города первый `cold` включает построение индекса, последующие `cold` — проверку индекса в новом процессе, `warm` — повторный GET в этом же процессе. Сверяйте HTTP-код и SHA-256 тела. Не сравнивайте время построения и чтения как одну и ту же операцию. Изменение CSV, истории цен, журнала статусов, геометрии или версии алгоритма требует повторной проверки; при несовпадении контрольных сумм индекс строится заново по запросу. Пока новый срез обрабатывается, ответ по старому не подставляется. При повторном изменении источника во время расчёта возможен HTTP 503.

Без переменной окружения используются `~/Library/Caches/GeoEstate/districts` на Mac и `$XDG_CACHE_HOME/GeoEstate/districts` (обычно `~/.cache/GeoEstate/districts`) на Linux. Один заменяемый файл на город и корень данных. Запись через временный файл в том же каталоге, без изменения исходных выгрузок, загрузки сериализованного кода или переноса кэша между машинами. При недоступной записи возможен расчёт в памяти. Пустая строка `GEOESTATE_DISTRICT_CACHE_DIR=''` отключает сохранение на диск.
