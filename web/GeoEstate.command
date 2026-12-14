#!/bin/zsh
set -eu
unsetopt BG_NICE
cd "${0:A:h}/.."
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

umask 077
exec > >(tee "${GEOESTATE_LAUNCH_LOG:-web/GeoEstate-launch.log}") 2>&1
print "Запуск GeoEstate · $(date)"
print "Оставьте это окно открытым. Дашборд может открыться до загрузки моделей."
if [[ ! -x web/node_modules/.bin/vite ]]; then
  print -u2 "Нужны установленные зависимости web."
  exit 1
fi

for port in 8000 3000; do
  if lsof -nP -iTCP:$port -sTCP:LISTEN >/dev/null; then
    print -u2 "Порт $port уже занят. Проверьте, не запущен ли GeoEstate."
    exit 1
  fi
done

api_pid=''
web_pid=''
trap '[[ -z "$api_pid" ]] || kill "$api_pid" 2>/dev/null || true; [[ -z "$web_pid" ]] || kill "$web_pid" 2>/dev/null || true' EXIT
trap 'exit 130' INT TERM HUP

if [[ -x .venv_ml/bin/python ]]; then
  print "Загружаются модели GeoEstate…"
  .venv_ml/bin/python -m uvicorn ml_service.api.main:app --host 127.0.0.1 --port 8000 &
  api_pid=$!
else
  print -u2 "Нет окружения .venv_ml. Дашборд будет доступен без сервиса оценки."
fi

cd web
open_browser=()
[[ "${GEOESTATE_NO_OPEN:-}" == 1 ]] || open_browser=(--open)
print "Адрес дашборда — http://127.0.0.1:3000/. Для остановки нажмите Control+C."
VITE_API_BASE_URL='' ./node_modules/.bin/vite --host 127.0.0.1 --port 3000 --strictPort "${open_browser[@]}" &
web_pid=$!
wait "$web_pid"
