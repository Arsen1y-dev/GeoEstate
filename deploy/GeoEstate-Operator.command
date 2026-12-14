#!/bin/bash
set -euo pipefail

root="$(cd -- "$(dirname -- "$0")/.." && pwd)"
port=18731
url="http://127.0.0.1:$port/"
fixture=false
open_page=true
for arg in "$@"; do
  case "$arg" in
    --fixture) fixture=true ;;
    --no-open) open_page=false ;;
    *) printf 'Неизвестный параметр. Допустимо: --fixture, --no-open\n' >&2; exit 2 ;;
  esac
done
if /usr/sbin/lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
  printf 'Порт %s уже занят. Закройте предыдущий запуск, не останавливая чужой процесс.\n' "$port" >&2
  exit 2
fi
cd "$root"
work=''
pid=''
cleanup() {
  if [[ -n "$pid" ]]; then kill "$pid" 2>/dev/null || true; fi
  if [[ -n "$work" ]]; then
    /usr/bin/ssh -F /dev/null -S "$work/control" -O exit localhost >/dev/null 2>&1 || true
    rmdir "$work" 2>/dev/null || true
  fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP

if "$fixture"; then
  PYTHONDONTWRITEBYTECODE=1 python3 -m operator_panel.server --fixture &
  pid=$!
else
  target="${GEOESTATE_OPERATOR_SSH_TARGET:-}"
  config_dir="${XDG_CONFIG_HOME:-$HOME/.config}/geoestate"
  config="$config_dir/operator-host"
  ssh_options=()
  if [[ -e "$config_dir/operator-ssh.conf" ]]; then
    if [[ ! -f "$config_dir/operator-ssh.conf" || -L "$config_dir/operator-ssh.conf" || ! -O "$config_dir/operator-ssh.conf" ]]; then
      printf 'Файл SSH-настроек должен принадлежать текущему пользователю.\n' >&2
      exit 2
    fi
    ssh_options=(-F "$config_dir/operator-ssh.conf")
  fi
  if [[ -z "$target" && -r "$config" ]]; then
    IFS= read -r target < "$config" || true
  fi
  if [[ ! "$target" =~ ^([a-zA-Z0-9._][a-zA-Z0-9._-]*@)?[a-zA-Z0-9][a-zA-Z0-9._-]*$ ]]; then
    printf 'Укажите существующий SSH-алиас в ~/.config/geoestate/operator-host или GEOESTATE_OPERATOR_SSH_TARGET.\nДля локальной проверки: %s --fixture\n' "$0" >&2
    exit 2
  fi
  work="$(mktemp -d /tmp/geoestate-operator.XXXXXX)"
  /usr/bin/ssh ${ssh_options[@]+"${ssh_options[@]}"} -M -S "$work/control" -f -N -T     -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=8     -o ControlPersist=no -o ForwardAgent=no -o ForwardX11=no -o PermitLocalCommand=no     -o ClearAllForwardings=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=2     -- "$target"
  # Add only this one loopback forward to the established verified session.
  /usr/bin/ssh -F /dev/null -S "$work/control" -O forward     -o ExitOnForwardFailure=yes -L "127.0.0.1:$port:127.0.0.1:$port" localhost
fi
ready=false
for attempt in {1..15}; do
  if "$fixture" && ! kill -0 "$pid" 2>/dev/null; then break; fi
  if data="$(/usr/bin/curl --noproxy '*' -fsS --max-time 1 "${url}api/status" 2>/dev/null)"; then
    if [[ "$data" == *'"schema":1,'* && "$data" == *'"fixture":'* ]]; then
      ready=true
      break
    fi
  fi
  sleep 0.3
done
if ! "$ready"; then
  printf 'Локальная панель не отвечает. Проверьте службу на сервере и существующий SSH-доступ.\n' >&2
  exit 1
fi
printf 'Панель: %s\nДля закрытия туннеля или локальной панели нажмите Control+C.\n' "$url"
if "$open_page"; then /usr/bin/open "$url"; fi
if "$fixture"; then wait "$pid"; else
  while /usr/bin/ssh -F /dev/null -S "$work/control" -O check localhost >/dev/null 2>&1; do sleep 3; done
fi
