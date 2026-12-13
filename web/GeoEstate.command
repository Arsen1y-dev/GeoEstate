#!/bin/zsh
set -eu
unsetopt BG_NICE
cd "${0:A:h}/.."
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

umask 077
exec > >(tee web/GeoEstate-launch.log) 2>&1
print "Запуск GeoEstate · $(date)"
print "Оставьте это окно открытым. Дашборд откроется после загрузки моделей."
if [[ ! -x .venv_ml/bin/python || ! -x web/node_modules/.bin/vite ]]; then
  print -u2 "Нужны окружение .venv_ml и установленные зависимости web."
  exit 1
fi

for port in 8000 3000; do
  if lsof -nP -iTCP:$port -sTCP:LISTEN >/dev/null; then
    print -u2 "Порт $port уже занят. Проверьте, не запущен ли GeoEstate."
    exit 1
  fi
done

.venv_ml/bin/python -m uvicorn ml_service.api.main:app --host 127.0.0.1 --port 8000 &
api_pid=$!
trap 'kill "$api_pid" 2>/dev/null || true' EXIT
trap 'exit 130' INT TERM HUP

print "Загружаются модели GeoEstate…"
for attempt in {1..120}; do
  if ! kill -0 "$api_pid" 2>/dev/null; then
    print -u2 "Не удалось запустить API. Проверьте сообщения выше."
    exit 1
  fi
  if curl -fs --noproxy 127.0.0.1 --max-time 1 http://127.0.0.1:8000/health >/dev/null; then
    cd web
    print "API готов. Адрес дашборда — http://127.0.0.1:3000/"
    print "Для остановки нажмите Control+C."
    VITE_API_BASE_URL='' ./node_modules/.bin/vite --host 127.0.0.1 --port 3000 --strictPort --open
    exit 0
  fi
  sleep 1
done
print -u2 "Сервис оценки не ответил за две минуты."
exit 1
