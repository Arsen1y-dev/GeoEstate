#!/usr/bin/env bash
# Запуск сбора Авито по ультра-плотным квантилям в оконном режиме (non-headless)
set -e

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_ROOT"

PYTHON_BIN="$PROJECT_ROOT/.venv/bin/python"

echo "=========================================================="
echo "  СТАРТ СБОРА АВИТО (УЛЬТРА-КВАНТИЛИ + ИНТЕРАКТИВНОЕ ОКНО)"
echo "  Интерпретатор: $PYTHON_BIN"
echo "=========================================================="

"$PYTHON_BIN" -m parser.avito_links_collector --city all
