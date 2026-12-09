#!/usr/bin/env bash
# Скрипт пакетного сбора 100 000 ссылок по Москве, Санкт-Петербургу и Саратову

set -e
PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_ROOT"

PYTHON_BIN="$PROJECT_ROOT/.venv/bin/python"
if [ ! -f "$PYTHON_BIN" ]; then
    PYTHON_BIN="python3"
fi

CITY="${1:-all}"
MAX_PAGES="${2:-35}"
HEADLESS="${3:---headless}"

echo "=========================================================="
echo "  Запуск масштабного сбора ссылок (~100 000 целевых офферов)"
echo "  Город:      $CITY"
echo "  Макс. стр.: $MAX_PAGES на сегмент"
echo "  Режим:      $HEADLESS"
echo "  Интерпретатор: $PYTHON_BIN"
echo "=========================================================="

case "$CITY" in
    moscow)
        echo "--> Сбор по Москве (цель: 55 000 ссылок)"
        "$PYTHON_BIN" -m parser.links_collector --city moscow --target 55000 --max-pages "$MAX_PAGES" $HEADLESS
        ;;
    spb)
        echo "--> Сбор по Санкт-Петербургу (цель: 35 000 ссылок)"
        "$PYTHON_BIN" -m parser.links_collector --city spb --target 35000 --max-pages "$MAX_PAGES" $HEADLESS
        ;;
    saratov)
        echo "--> Сбор по Саратову (цель: 10 000 ссылок)"
        "$PYTHON_BIN" -m parser.links_collector --city saratov --target 10000 --max-pages "$MAX_PAGES" $HEADLESS
        ;;
    all)
        echo "--> 1/3: Сбор по Саратову (цель: 10 000 ссылок)..."
        "$PYTHON_BIN" -m parser.links_collector --city saratov --target 10000 --max-pages "$MAX_PAGES" $HEADLESS
        
        echo "--> 2/3: Сбор по Санкт-Петербургу (цель: 35 000 ссылок)..."
        "$PYTHON_BIN" -m parser.links_collector --city spb --target 35000 --max-pages "$MAX_PAGES" $HEADLESS
        
        echo "--> 3/3: Сбор по Москве (цель: 55 000 ссылок)..."
        "$PYTHON_BIN" -m parser.links_collector --city moscow --target 55000 --max-pages "$MAX_PAGES" $HEADLESS
        ;;
    *)
        echo "Неизвестный город: $CITY. Используйте: moscow, spb, saratov или all."
        exit 1
        ;;
esac

echo "=========================================================="
echo "  Сбор ссылок успешно завершен!"
echo "=========================================================="
