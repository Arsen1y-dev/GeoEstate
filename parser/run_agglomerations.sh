#!/usr/bin/env bash
# Запуск сбора агломераций Яндекс.Недвижимости до 100 000+ ссылок
set -e

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_ROOT"

PYTHON_BIN="$PROJECT_ROOT/.venv/bin/python"

echo "=========================================================="
echo "  СТАРТ ДОБОРА АГЛОМЕРАЦИЙ ЯНДЕКСА ДО 100 000+ ССЫЛОК"
echo "  Интерпретатор: $PYTHON_BIN"
echo "=========================================================="

"$PYTHON_BIN" -m parser.harvest_agglomerations --headless
