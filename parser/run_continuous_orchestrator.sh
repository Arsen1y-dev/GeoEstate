#!/usr/bin/env bash
# Скрипт непрерывного сбора всех 9 комбинаций (Город + Сайт)
set -e

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_ROOT"

PYTHON_BIN="$PROJECT_ROOT/.venv/bin/python"

echo "=========================================================="
echo "  Ожидание завершения текущего сбора по Санкт-Петербургу..."
echo "=========================================================="

while pgrep -f "parser.links_collector --city spb" > /dev/null; do
    sleep 3
done

echo "Текущий процесс завершен!"

# Фиксация свежесобранных ссылок Яндекса по Санкт-Петербургу
if [ -f data/raw/spb/links.txt ]; then
    cp data/raw/spb/links.txt data/raw/spb/yandex_links.txt
    SPB_COUNT=$(wc -l < data/raw/spb/yandex_links.txt)
    echo "Зафиксировано $SPB_COUNT свежих ссылок Яндекс по СПб в data/raw/spb/yandex_links.txt"
fi

# Запуск последовательного сбора всех невыполненных комбинаций
echo "=========================================================="
echo "  Запуск сквозного оркестратора по всем источникам и городам"
echo "=========================================================="
"$PYTHON_BIN" -m parser.orchestrate_all_combinations --headless
