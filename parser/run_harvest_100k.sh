#!/usr/bin/env bash
# Фоновый запуск сбора 100 000+ ссылок
set -e

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_ROOT"

PYTHON_BIN="$PROJECT_ROOT/.venv/bin/python"

echo "=========================================================="
echo "  СТАРТ МАССОВОГО ДОБОРА БАЗЫ ДО 100 000+ ССЫЛОК"
echo "  Интерпретатор: $PYTHON_BIN"
echo "=========================================================="

"$PYTHON_BIN" -m parser.harvest_100k --headless
